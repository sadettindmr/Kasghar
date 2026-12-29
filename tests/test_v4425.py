"""4.4.25: p. / s. taramasında ikinci (bağımsız) değerlendirici. Kör eser listesi (birincinin kararı ve yapay zekâ
önerisi yok), kararlar havuzu değiştirmez; uyum (yüzde, kappa; p.'de belirsiz = dahil) çözüm öncesi kararlarla;
uyuşmazlık çözümü (birincinin kararı kalır / ikincinin kararı uygulanır), CSV, yöntem metni, yedek / çöp kapsamı.
Ağ yok."""

from __future__ import annotations

import api_dual
import backup
import trash


def test_tables_registered():
    assert "research_reviewer2" in backup.TABLE_ORDER and "research_reviewer2" not in backup.DERIVED
    assert "research_reviewer2" in {t for t, _ in trash.RECORD_TABLES}
    assert "research_reviewer2" in {t for t, _ in trash.RESTORE_ORDER}
    assert api_dual._norm("ta", "maybe") == "include" and api_dual._norm("ft", "maybe") == "maybe"


def test_second_reviewer_flow(client, db, fake):
    from test_v246 import _to_screening
    pid = _to_screening(client, db, fake, n=3)
    base = f"/api/research/{pid}/screen/ta"
    items = client.get(f"{base}/items", params={"filter": "undecided"}).json()["items"]
    assert len(items) >= 3
    a, b, c = (x["record_id"] for x in items[:3])
    # birinci: a dahil, b hariç, c belirsiz
    client.post(f"{base}/decide", json={"record_ids": [a], "decision": "include"})
    client.post(f"{base}/decide", json={"record_ids": [b], "decision": "exclude", "reason": "other"})
    client.post(f"{base}/decide", json={"record_ids": [c], "decision": "maybe"})
    before = client.get(f"{base}/summary").json()
    # ikinci: ad zorunlu, aşama dışı 404, kör liste
    assert client.post(f"{base}/second/decide", json={"record_ids": [a], "decision": "include"}).status_code == 422
    assert client.get(f"/api/research/{pid}/screen/retrieval/second").status_code == 404
    blind = client.get(f"{base}/second/items").json()
    assert blind["total"] == len(items) and all(x["decision"] is None and x["ai"] is None for x in blind["items"])
    rv = {"reviewer": "  A.  Y. "}
    client.post(f"{base}/second/decide", json={"record_ids": [a], "decision": "include", **rv})
    client.post(f"{base}/second/decide", json={"record_ids": [b], "decision": "include", **rv})   # uyuşmazlık
    r = client.post(f"{base}/second/decide", json={"record_ids": [c], "decision": "include", **rv}).json()  # belirsiz = dahil
    assert r["reviewed"] == 3 and r["compared"] == 3 and r["conflicts"] == 1 and r["open"] == 1
    assert r["agree"] == round(2 / 3, 3) and r["reviewers"] == ["A. Y."] and r["kappa"] is not None
    assert client.get(f"{base}/summary").json() == before                         # havuz değişmedi
    dec = client.get(f"{base}/second/items", params={"filter": "decided"}).json()
    assert dec["total"] == 3 and all(x["second"]["reviewer"] == "A. Y." and x["decision"] is None for x in dec["items"])
    conf = client.get(f"{base}/second/items", params={"filter": "conflict"}).json()["items"]
    assert [x["record_id"] for x in conf] == [b] and conf[0]["decision"]["decision"] == "exclude"
    # çözüm: ikincinin kararı uygulanır (havuz değişir), uyum çözüm öncesi kararlarla kalır
    r = client.post(f"{base}/second/resolve", json={"record_id": b, "use": "r2"}).json()
    assert r["open"] == 0 and r["conflicts"] == 1 and r["resolved"] == {"r1": 0, "r2": 1} and r["agree"] == round(2 / 3, 3)
    assert client.get(f"{base}/summary").json()["include"] == before["include"] + 1
    assert client.get(f"{base}/second/items", params={"filter": "conflict"}).json()["total"] == 0
    # geri alma ve CSV
    client.post(f"{base}/second/decide", json={"record_ids": [c], "decision": "reset"})
    csv = client.get(f"{base}/second.csv").content.decode("utf-8-sig")
    assert csv.count("\n") == 1 + 2 and "reviewer 2 applied" in csv and "A. Y." in csv
    # yöntem metni
    with db.connect() as conn:
        txt = api_dual.writing_text(conn, pid)
    assert txt.startswith("Title and abstract screening: a second reviewer independently screened 2 of")
    assert "1 disagreements, 1 resolved by consensus" in txt and "blinded" in txt


def test_ft_has_no_maybe_and_no_text_without_reviewer(client, db, fake):
    from test_v246 import _to_screening
    pid = _to_screening(client, db, fake, n=3)
    assert client.post(f"/api/research/{pid}/screen/ft/second/decide",
                       json={"record_ids": [1], "decision": "maybe", "reviewer": "X"}).status_code == 422
    with db.connect() as conn:
        assert api_dual.writing_text(conn, pid) is None
