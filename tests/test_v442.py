"""4.4.2: v. Referans havuzu: s. adımında dahil edilen çalışmalar kendiliğinden havuzda; araştırmanın eserlerinden
(tam metinde ayrılan konuyla ilgili derlemeler, araştırmanın eserleri) ve Kütüphane'den kaynak ekleme (eser başına bir
kez), rol ve not, çıkarma, dışa aktarma (BibTeX…) ve biçimlendirilmiş kaynakça; tamamlamada sayılar."""

from __future__ import annotations

from fake_source import article
from helpers import run_search
from test_v441 import _put
from test_v445 import pass_rob


def _to_refpool(client, db, fake):
    from test_v246 import _to_screening
    pid = _to_screening(client, db, fake, n=4)
    base = f"/api/research/{pid}/screen"
    client.post(f"{base}/ta/decide", json={"rest": True, "decision": "include"})
    assert _put(client, pid, "ta_screen", {}).json()["current"] == "fulltext"
    miss = client.get(f"{base}/retrieval/items", params={"filter": "missing"}).json()["items"]
    with db.connect() as conn:
        for i, x in enumerate(miss):
            conn.execute("INSERT INTO fulltexts (record_id, path, kind, origin, text) VALUES (%s, %s, 'txt', 'test', 'x')",
                         (x["record_id"], f"test/r{pid}-{i}.txt"))
    assert _put(client, pid, "fulltext", {}).json()["current"] == "ft_screen"
    rids = [x["record_id"] for x in miss]
    client.post(f"{base}/ft/decide", json={"record_ids": rids[:2], "decision": "include"})
    client.post(f"{base}/ft/decide", json={"record_ids": [rids[2]], "decision": "exclude", "reason": "review_article"})
    client.post(f"{base}/ft/decide", json={"record_ids": [rids[3]], "decision": "exclude", "reason": "other"})
    assert _put(client, pid, "ft_screen", {}).json()["current"] == "prisma"
    assert _put(client, pid, "prisma", {}).json()["current"] == "charms"
    r = _put(client, pid, "charms", {})
    assert r.json()["current"] == "rob", r.text
    assert pass_rob(client, pid)["current"] == "refpool"   # 4.4.5 ü. yanlılık riski
    return pid, rids


def test_refpool_flow(client, db, fake):
    pid, rids = _to_refpool(client, db, fake)
    base = f"/api/research/{pid}/refpool"
    assert _put(client, pid, "refpool", {}).status_code == 200            # dahil edilenler yeter (2 kaynak)
    v = client.get(base).json()
    assert {x["record_id"] for x in v["included"]} == set(rids[:2])
    assert v["counts"] == {"included": 2, "refs": 0, "total": 2, "roles": {"included": 2}}
    # adaylar: tam metinde ayrılan derleme; araştırmanın eserleri havuzda olmayanlar
    rev = client.get(f"{base}/candidates", params={"source": "reviews"}).json()["items"]
    assert [x["record_id"] for x in rev] == [rids[2]]
    res = client.get(f"{base}/candidates", params={"source": "research"}).json()["items"]
    assert rids[0] not in {x["record_id"] for x in res}
    assert client.get(f"{base}/candidates", params={"source": "library", "q": "ab"}).json()["need_query"]
    # Kütüphane: araştırma dışı bir kayıt
    fake.reset([article(77, title="Septic shock definitions revisited", year=2016)])
    run_search(client)
    with db.connect() as conn:
        other = conn.execute("SELECT id FROM records WHERE doi = '10.9999/fake.77'").fetchone()["id"]
    lib = client.get(f"{base}/candidates", params={"source": "library", "q": "definitions revisited"}).json()["items"]
    assert [x["record_id"] for x in lib] == [other]
    # ekleme: dahil edilen çalışma ve aynı eser ikinci kez atlanır
    r = client.post(base, json={"record_ids": [rids[2], rids[0]], "role": "background", "origin": "reviews"}).json()
    assert r == {"added": 1, "skipped": 1}
    assert client.post(base, json={"record_ids": [other], "role": "discussion", "origin": "library"}).json()["added"] == 1
    assert client.post(base, json={"record_ids": [other], "role": "discussion"}).json() == {"added": 0, "skipped": 1}
    assert client.post(base, json={"record_ids": [other], "role": "included"}).status_code == 422
    v = client.get(base).json()
    assert v["counts"]["total"] == 4 and v["counts"]["roles"] == {"included": 2, "background": 1, "discussion": 1}
    wid = next(x["work_id"] for x in v["refs"] if x["record_id"] == other)
    assert client.put(f"{base}/{wid}", json={"role": "methods", "note": "for the definition"}).status_code == 200
    ref = next(x for x in client.get(base).json()["refs"] if x["work_id"] == wid)
    assert ref["role"] == "methods" and ref["note"] == "for the definition"
    inc_w = v["included"][0]["work_id"]
    assert client.delete(f"{base}/{inc_w}").status_code == 404             # dahil edilen çıkarılamaz
    # dışa aktarma ve kaynakça (rol süzgeciyle)
    bib = client.get(f"{base}/export", params={"format": "bibtex"})
    assert bib.status_code == 200 and bib.headers["X-Record-Count"] == "4" and bib.text.count("@") >= 4
    ris = client.get(f"{base}/export", params={"format": "ris", "role": "methods"})
    assert ris.headers["X-Record-Count"] == "1" and "definitions revisited" in ris.text.lower()
    apa = client.get(f"{base}/bibliography", params={"style": "apa", "format": "txt"})
    assert apa.status_code == 200 and apa.text.count("\r\n\r\n") >= 3
    assert client.get(f"{base}/export", params={"format": "nope"}).status_code == 422
    assert client.get(f"{base}/export", params={"role": "other"}).status_code == 404
    # çıkarma ve tamamlama
    assert client.delete(f"{base}/{wid}").status_code == 200
    r = _put(client, pid, "refpool", {"note": "n"})
    st = {s["key"]: s for s in r.json()["steps"]}["refpool"]
    assert st["state"] == "done" and st["data"]["counts"]["total"] == 3 and st["data"]["note"] == "n"
