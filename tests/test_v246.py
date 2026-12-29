"""2.4.6: araştırma sihirbazı p–t (başlık-özet taraması, tam metinlerin bulunması, tam metin taraması, PRISMA)."""

from __future__ import annotations

from fake_source import article
from helpers import complete_topic, run_search, pass_filter


def _put(client, pid, step, data, complete=True):
    return client.put(f"/api/research/{pid}/steps/{step}", json={"data": data, "complete": complete})


def _steps(res):
    return {s["key"]: s for s in res["steps"]}


def _to_screening(client, db, fake, n=6):
    fake.reset([article(i, year=2020) for i in range(1, n + 1)] + [article(99, year=2001)])
    run_search(client)
    with db.connect() as conn:
        sid = conn.execute("SELECT id FROM searches").fetchone()["id"]
    pid = client.post("/api/research", json={"name": "Tarama"}).json()["id"]
    _put(client, pid, "type", {"kind": "review", "design": "systematic"})
    _put(client, pid, "topic", {"topic": "t", "title": "t"})
    _put(client, pid, "question", {"question": "?", "population": "P", "outcome": "O", "year_from": 2015, "year_to": 2025,
                                   "exclusion": ["Animal studies"]})
    _put(client, pid, "sources", {"types": ["existing"]})
    _put(client, pid, "search", {"sources": [{"kind": "search", "id": sid}]})
    _put(client, pid, "merge", {"roles": {}})
    pass_filter(client, pid)   # 4.1.2: h. ön eleme + i. hafif tamamlama; k–m complete_topic'te atlanır
    r = complete_topic(client, pid, "sepsis")
    assert r["current"] == "edit", r.get("detail")
    r = _put(client, pid, "edit", {}).json()
    assert r["current"] == "ta_screen", r.get("detail")
    return pid


def test_title_abstract_fulltext_and_prisma(client, db, fake):
    pid = _to_screening(client, db, fake)
    base = f"/api/research/{pid}/screen"
    s = client.get(f"{base}/ta/summary").json()
    assert s["candidates"] == 6 and s["undecided"] == 6          # yılı dışındaki eser otomatik elemede çıktı
    items = client.get(f"{base}/ta/items").json()["items"]
    assert len(items) == 6 and items[0]["abstract"]
    ids = [x["record_id"] for x in items]
    assert client.post(f"{base}/ta/decide", json={"record_ids": ids[:1], "decision": "exclude"}).status_code == 422  # neden
    client.post(f"{base}/ta/decide", json={"record_ids": ids[:2], "decision": "exclude", "reason": "off_topic"})
    client.post(f"{base}/ta/decide", json={"record_ids": [ids[2]], "decision": "maybe"})
    assert _put(client, pid, "ta_screen", {}).status_code == 422                 # karar bekleyen var
    s = client.post(f"{base}/ta/decide", json={"rest": True, "decision": "include"}).json()
    assert (s["include"], s["exclude"], s["maybe"], s["undecided"]) == (3, 2, 1, 0) and s["reasons"] == {"off_topic": 2}
    r = _put(client, pid, "ta_screen", {}).json()
    assert r["current"] == "fulltext"
    # m: tam metin: 4 aday (dahil + belirsiz); birine dosya, birine erişilemedi, kalanlar toplu erişilemedi
    rt = client.get(f"{base}/retrieval/summary").json()
    assert (rt["candidates"], rt["with_fulltext"], rt["missing"]) == (4, 0, 4)
    miss = client.get(f"{base}/retrieval/items", params={"filter": "missing"}).json()["items"]
    with db.connect() as conn:
        conn.execute("INSERT INTO fulltexts (record_id, path, kind, origin) VALUES (%s, 'test/a.txt', 'txt', 'test')",
                     (miss[0]["record_id"],))
    assert client.post(f"{base}/retrieval/decide", json={"record_ids": [miss[1]["record_id"]], "decision": "include"}).status_code == 422
    client.post(f"{base}/retrieval/decide", json={"record_ids": [miss[1]["record_id"]], "decision": "exclude", "reason": "not_retrieved"})
    assert _put(client, pid, "fulltext", {}).status_code == 422
    rt = client.post(f"{base}/retrieval/decide", json={"rest": True, "decision": "exclude", "reason": "not_retrieved"}).json()
    assert (rt["with_fulltext"], rt["not_retrieved"], rt["missing"]) == (1, 3, 0)
    r = _put(client, pid, "fulltext", {}).json()
    assert r["current"] == "ft_screen"
    # n: tam metin taraması: tek aday
    ft = client.get(f"{base}/ft/items").json()
    assert ft["total"] == 1 and ft["items"][0]["fulltexts"]
    client.post(f"{base}/ft/decide", json={"record_ids": [ft["items"][0]["record_id"]], "decision": "include"})
    r = _put(client, pid, "ft_screen", {}).json()
    assert r["current"] == "prisma"
    p = client.get(f"/api/research/{pid}/prisma").json()["prisma"]
    assert p["identified"]["total"] == 7 and p["automation_excluded"] == 1 and p["screened"] == 6
    assert (p["screen_excluded"], p["sought"], p["not_retrieved"], p["assessed"], p["included"]) == (2, 4, 3, 1, 1)
    csv = client.get(f"/api/research/{pid}/prisma.csv")
    assert csv.status_code == 200 and "Derlemeye dahil edilen" in csv.text
    r = _put(client, pid, "prisma", {}).json()
    assert _steps(r)["prisma"]["data"]["prisma"]["included"] == 1 and r["current"] == "charms"   # 4.4.1
    # tamamlanmış başlık-özet aşamasında karar değişince sonrakiler güncellenmeli
    c = client.post(f"{base}/ta/decide", json={"record_ids": [ids[3]], "decision": "exclude", "reason": "design"}).json()
    assert c["exclude"] == 3
    st = _steps(client.get(f"/api/research/{pid}").json())
    assert st["ta_screen"]["data"]["counts"]["exclude"] == 3 and st["fulltext"]["state"] == "stale"


def test_id_candidates_fetched_once_and_batched(client, db, fake, monkeypatch):
    """2.4.7: kimlik tamamlama adayları bir kez çekilir, gruplar dizinden okunur; ilerleme grup içinde de bildirilir."""
    import enrich_ids
    from db import RecordFilter
    fake.reset([article(i, pmid=str(1000 + i)) for i in range(1, 6)])
    run_search(client)
    works = db.id_candidate_works(None, RecordFilter(), ["idconv"])
    assert len(works) == 5
    assert [r["work_id"] for r in db.id_rows(works[:2])] == works[:2]
    assert db.id_candidate_works(None, RecordFilter(), ["idconv"], after=works[2]) == works[3:]
    monkeypatch.setattr(enrich_ids, "BATCH", 2)
    monkeypatch.setattr(enrich_ids, "http_get_json", lambda *a, **k: {"records": []})
    seen = []
    state = {}
    r = enrich_ids.run(db, None, RecordFilter(), ["idconv"], lambda st, d, t: seen.append((d, t)), lambda: False, state)
    assert r["works"] == 5 and state["total"] == 5 and state["cursor"] == works[-1]
    assert max(d for d, _ in seen) == 5 and all(t == 5 for _, t in seen[1:])


def test_research_duplicates_use_library_scan_when_available(client, db, fake):
    """3.1.4: kütüphane daha önce tam taranmış olsa da araştırmanın mükerrer adımı yalnızca araştırmanın havuzunu tarar
    (2.4.7'deki kütüphane artımlı modu kaldırıldı); öneriler araştırmanın havuzuna göre süzülür."""
    import time
    same = "Machine learning prediction of sepsis mortality in the intensive care unit cohort"
    au = [{"family": "Wang", "given": "L"}]
    fake.reset([article(1, title=same, doi="10.1/a", authors=au), article(2, title=same, doi=None, pmid="9", authors=au),
                article(3)])
    run_search(client)
    db.scan_duplicates_resumable(lambda *a: None, lambda: False, {})   # kütüphanenin tam taraması
    with db.connect() as conn:
        sid = conn.execute("SELECT id FROM searches ORDER BY id LIMIT 1").fetchone()["id"]
    pid = client.post("/api/research", json={"name": "Artımlı"}).json()["id"]
    _put(client, pid, "type", {"kind": "review", "design": "systematic"})
    _put(client, pid, "topic", {"topic": "t", "title": "t"})
    _put(client, pid, "question", {"question": "?", "population": "P", "outcome": "O"})
    _put(client, pid, "sources", {"types": ["existing"]})
    _put(client, pid, "search", {"sources": [{"kind": "search", "id": sid}]})
    _put(client, pid, "merge", {"roles": {}})
    pass_filter(client, pid)   # 4.1.2: h. ön eleme + i. hafif tamamlama
    assert complete_topic(client, pid, "sepsis", skip_rest=False)["current"] == "dedup"   # j. konu taraması önce
    # 4.3.1: k.'nın tam zenginleştirmesi atlanır (sahte kaynağın eklediği kayıt DOI'leri çelişen çift yapar)
    for step, subs in (("dedup", ["duplicates", "preprints"]), ("relations", ["relations"])):
        if step == "relations":
            assert _put(client, pid, "dedup", {"skipped": ["enrich_full", "citations"]}).status_code == 200
        client.post(f"/api/research/{pid}/prep/run", json={"subs": subs})
        end = time.monotonic() + 60
        while time.monotonic() < end and client.get(f"/api/research/{pid}/prep").json()["task"]:
            time.sleep(0.3)
    with db.connect() as conn:
        ev = {r["data"]["sub"]: r["data"] for r in conn.execute(
            "SELECT data FROM research_events WHERE project_id = %s AND action = 'prep_done'", (pid,))}
    assert ev["duplicates"]["mode"] == "research" and ev["relations"]["status"] == "done"
    # 2.4.10: kesin eşleşen grup otomatik bağlandı (aynı başlık, yıl, ilk yazar)
    assert ev["duplicates"]["result"]["linked"] == 1 and ev["duplicates"]["result"]["remaining"] == 0
    assert client.get(f"/api/research/{pid}/duplicates").json()["groups"] == 0


def test_research_stats_pane(client, db, fake):
    """2.4.9: araştırma ekranının sağ bölmesi: kapsamda kalan eserler ve aşama sayıları (önbellekli)."""
    pid = _to_screening(client, db, fake)
    s = client.get(f"/api/research/{pid}/stats").json()
    assert s["works"] == 7 and s["remaining"] == 6 and s["linked"] == 1
    assert s["prisma"]["automation_excluded"] == 1 and s["prisma"]["screen_undecided"] == 6
    items = client.get(f"/api/research/{pid}/screen/ta/items").json()["items"]
    client.post(f"/api/research/{pid}/screen/ta/decide", json={"record_ids": [items[0]["record_id"]], "decision": "exclude", "reason": "off_topic"})
    s = client.get(f"/api/research/{pid}/stats").json()
    assert s["remaining"] == 5 and s["prisma"]["screen_excluded"] == 1
