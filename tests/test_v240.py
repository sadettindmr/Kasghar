"""2.4.0: araştırma sihirbazı (adım sırası, tamamlama, sonraki adımların "güncellenmeli" olması, türe göre adımlar,
doğrulama, sorgu kurma)."""

from __future__ import annotations

from fake_source import article
from helpers import run_search, start_multi, wait_multi

TYPE = {"kind": "review", "design": "systematic"}
TOPIC = {"topic": "Artificial intelligence in sepsis", "title": "Machine learning for the early diagnosis of sepsis"}
QUESTION = {"question": "Can machine learning predict sepsis earlier than clinical scores?",
            "population": "Adult patients in intensive care units",
            "outcome": "Early diagnosis of sepsis", "inclusion": "Cohort\n\nCohort\nRCT", "year_from": 2020, "year_to": 2016,
            "languages": ["en", "xx"], "formats_include": ["journal_article", "bogus"],
            "designs_include": ["narrative_review", "bogus"]}
KEYWORDS = {"groups": [{"concept": "P", "terms": ["sepsis", "septic shock"]}, {"concept": "I", "terms": ["machine learning"]},
                       {"concept": "boş", "terms": []}]}


def _put(client, pid, step, data, complete=True):
    return client.put(f"/api/research/{pid}/steps/{step}", json={"data": data, "complete": complete})


def _steps(res):
    return {s["key"]: s for s in res["steps"]}


def test_build_query():
    import research
    assert research.build_query([{"terms": ["sepsis", "septic shock"]}, {"terms": ["machine learning"]}, {"terms": []}]) \
        == '(sepsis OR "septic shock") AND "machine learning"'
    assert research.quote_term('"already quoted"') == '"already quoted"' and research.quote_term("sepsi*") == "sepsi*"


def test_wizard_flow_and_stale(client, db):
    pid = client.post("/api/research", json={"name": "Deneme"}).json()["id"]
    d = client.get(f"/api/research/{pid}").json()
    st = _steps(d)
    assert d["current"] == "type" and st["type"]["accessible"] and not st["topic"]["accessible"]
    assert st["search"]["ready"] and not st["search"]["accessible"] and st["writing_original"]["ready"] and not st["writing_original"]["accessible"]   # 4.4.4
    # sıra atlanamaz
    assert _put(client, pid, "topic", TOPIC).status_code == 409
    # zorunlu alan
    assert _put(client, pid, "type", {"kind": "review"}).status_code == 422
    # taslak tamamlanmış sayılmaz
    r = _put(client, pid, "type", TYPE, complete=False).json()
    assert _steps(r)["type"]["state"] == "draft" and not _steps(r)["topic"]["accessible"]
    r = _put(client, pid, "type", TYPE).json()
    assert r["kind"] == "review" and r["current"] == "topic"
    # araştırma metinleri İngilizce olmalı (taslak kaydedilebilir)
    tr = {**TOPIC, "topic": "Sepsisin erken tanısında yapay zekâ kullanımının araştırılması"}
    assert _put(client, pid, "topic", tr).status_code == 422
    assert _put(client, pid, "topic", tr, complete=False).status_code == 200
    assert _put(client, pid, "topic", TOPIC).status_code == 200

    r = _put(client, pid, "question", QUESTION).json()
    q = _steps(r)["question"]["data"]
    assert q["inclusion"] == ["Cohort", "RCT"] and (q["year_from"], q["year_to"]) == (2016, 2020)
    assert q["languages"] == ["en"] and q["formats_include"] == ["journal_article"] and q["designs_include"] == ["narrative_review"]
    assert _put(client, pid, "sources", {"types": []}).status_code == 422
    r = _put(client, pid, "sources", {"types": ["new", "existing", "bogus"]}).json()
    assert _steps(r)["sources"]["data"]["types"] == ["new", "existing"] and r["current"] == "keywords"
    r = _put(client, pid, "keywords", KEYWORDS).json()
    kw = _steps(r)["keywords"]["data"]
    assert kw["query"] == '(sepsis OR "septic shock") AND "machine learning"' and len(kw["groups"]) == 3
    assert r["summary"]["done"] == 5 and r["summary"]["total"] == 26 and r["current"] == "search"   # 3.1.12: n hazır; 4.4.1–4.4.3: u, v, w, x, y, z hazır; 4.4.5: ü
    # aynı veriyle yeniden onay: sonrakiler etkilenmez
    r = _put(client, pid, "topic", TOPIC).json()
    assert r["stale"] == [] and _steps(r)["keywords"]["state"] == "done"
    # konu değişince sonraki tamamlanmış adımlar güncellenmeli olur ve akış orada durur
    r = _put(client, pid, "topic", {**TOPIC, "title": "A new working title for the review"}).json()
    assert r["stale"] == ["question", "keywords", "sources"]   # 3.1.5: anahtar kelimeler kaynak seçiminden önce
    st = _steps(r)
    assert st["question"]["state"] == "stale" and st["question"]["accessible"] and not st["keywords"]["accessible"]
    assert r["current"] == "question"
    assert _put(client, pid, "keywords", KEYWORDS).status_code == 409
    assert _put(client, pid, "question", QUESTION).status_code == 200
    # 3.1.5: anahtar kelimeler kaynak seçiminden önce: soru onaylanınca sıradaki odur, sonra kaynak seçimi
    assert _put(client, pid, "sources", {"types": ["new", "existing"]}).status_code == 409   # önce d onaylanmalı
    assert _put(client, pid, "keywords", KEYWORDS).status_code == 200
    r = _put(client, pid, "sources", {"types": ["new", "existing"]}).json()
    assert r["summary"]["stale"] == 0 and r["current"] == "search"
    actions = [e["action"] for e in r["events"]]
    assert actions.count("completed") == 10 and "stale" in actions and actions[-1] == "created"
    # yalnızca mevcut aramalar: anahtar kelime adımı uygulanmaz
    r = _put(client, pid, "sources", {"types": ["existing"]}).json()
    st = _steps(r)
    assert st["keywords"]["optional"] and st["keywords"]["accessible"] and st["search"]["accessible"] and r["current"] == "search"
    listed = client.get("/api/research").json()
    assert listed[0]["id"] == pid and listed[0]["done"] == 4
    assert client.delete(f"/api/research/{pid}").status_code == 200
    assert client.get(f"/api/research/{pid}").status_code == 404
    with db.connect() as conn:
        assert conn.execute("SELECT count(*) AS n FROM research_steps").fetchone()["n"] == 0


def test_kind_decides_steps_and_manual_query(client):
    pid = client.post("/api/research", json={"name": "Özgün"}).json()["id"]
    r = _put(client, pid, "type", {"kind": "original", "design": "retrospective"}).json()
    st = _steps(r)
    assert not st["ta_screen"]["applicable"] and st["refpool"]["applicable"]
    assert _put(client, pid, "type", {"kind": "original", "design": "meta"}).status_code == 422
    _put(client, pid, "topic", TOPIC)
    _put(client, pid, "question", QUESTION)
    _put(client, pid, "sources", {"types": ["new"]})
    bad = _put(client, pid, "keywords", {"manual": True, "query": '"sepsis AND (ml'})
    assert bad.status_code == 422
    r = _put(client, pid, "keywords", {"manual": True, "query": "sepsis AND ml", "groups": KEYWORDS["groups"]}).json()
    assert _steps(r)["keywords"]["data"]["query"] == "sepsis AND ml"
    assert _put(client, pid, "search", {"sources": []}).status_code == 422   # bağlı arama yok
    assert _put(client, pid, "writing_original", {}).status_code == 409      # önceki adımlar tamamlanmadı (4.4.4: araştırma makalesi hazır)
    assert client.put(f"/api/research/{pid}/steps/nope", json={"data": {}}).status_code == 404


def test_missing_years_and_similarity():
    import research
    assert research.missing_years((2016, 2024), [(2016, 2020)]) == [[2021, 2024]]
    assert research.missing_years((2016, 2024), [(None, None)]) == []
    assert research.missing_years((None, None), [(2010, None)]) == [[None, 2009]]
    assert research.missing_years((2016, 2024), [(2018, 2019), (2022, None)]) == [[2016, 2017], [2020, 2021]]
    assert research.query_similarity("sepsis AND ml", "(sepsis OR ml)") == 1.0


def _protocol(client, pid, query="sepsis"):
    _put(client, pid, "type", TYPE)
    _put(client, pid, "topic", TOPIC)
    _put(client, pid, "question", {**QUESTION, "year_from": None, "year_to": None})
    _put(client, pid, "sources", {"types": ["new", "existing"]})
    r = _put(client, pid, "keywords", {"manual": True, "query": query})
    assert r.status_code == 200, r.text


def _search_ids(db):
    with db.connect() as conn:
        return [r["id"] for r in conn.execute("SELECT id FROM searches ORDER BY id")]


def test_existing_searches_merge_and_attach(client, db, fake):
    """Mevcut aramalar araştırmaya bağlanır (yeniden arama yok), birleşim / kesişim / fark sayıları, araştırmanın
    eserleri (Kütüphane filtresi), bağlı kümeler değişince birleştirmenin güncellenmeli olması, araştırmadan başlatılan
    literatür taramasının kendiliğinden bağlanması."""
    fake.reset([article(i, doi=f"10.1/{i}") for i in (1, 2, 3, 4)])
    run_search(client)
    fake.reset([article(i, doi=f"10.1/{i}") for i in (3, 4, 5, 6)])
    run_search(client)
    a, b = _search_ids(db)
    pid = client.post("/api/research", json={"name": "Bağlama"}).json()["id"]
    _protocol(client, pid)
    assert client.get(f"/api/research/{pid}/candidates").json()["items"] == []       # tür seçilmeden öğe yok
    cand = client.get(f"/api/research/{pid}/candidates", params={"group": "search"}).json()
    assert cand["counts"]["search"] == 2 and cand["counts"]["multi"] == 0
    found = {x["key"]: x for x in cand["items"]}
    assert found[f"search:{a}"]["same_query"] and found[f"search:{a}"]["records"] == 4
    assert client.get(f"/api/research/{pid}/candidates", params={"group": "bogus"}).status_code == 422
    cov = {c["source"]: c for c in cand["coverage"]}
    assert not cov["fake"]["covered"] and cov["fake"]["linked"] == 0
    # silinmiş / bilinmeyen kümeler atlanır
    r = _put(client, pid, "search", {"sources": [{"kind": "search", "id": a}, {"kind": "search", "id": b},
                                                 {"kind": "search", "id": 999}, {"kind": "bogus", "id": 1}]})
    assert r.status_code == 200, r.text
    src = _steps(r.json())["search"]["data"]["sources"]
    assert [(x["id"], x["records"]) for x in src] == [(a, 4), (b, 4)] and r.json()["current"] == "merge"
    plan = client.get(f"/api/research/{pid}/plan").json()
    assert "fake" in plan["covered"] and "fake" not in plan["uncovered"] and plan["query"] == "sepsis"
    pv = lambda roles: client.post(f"/api/research/{pid}/merge/preview", json={"roles": roles}).json()
    u = pv({})
    assert (u["identified"], u["union_works"], u["final_works"], u["duplicates_removed"]) == (6, 6, 6, 0)
    assert {s["key"]: s["unique"] for s in u["sources"]} == {f"search:{a}": 2, f"search:{b}": 2}
    assert pv({f"search:{b}": "intersect"})["final_works"] == 2
    ex = pv({f"search:{b}": "exclude"})
    assert ex["final_works"] == 2 and ex["removed_by_exclude"] == 2
    assert _put(client, pid, "merge", {"roles": {f"search:{a}": "exclude", f"search:{b}": "exclude"}}).status_code == 422
    r = _put(client, pid, "merge", {"roles": {f"search:{b}": "exclude"}}).json()
    assert _steps(r)["merge"]["data"]["counts"]["final_works"] == 2 and r["works"] == 2
    lib = client.get("/api/records", params={"research_id": pid}).json()
    assert lib["total"] == 2
    # e değişince f güncellenmeli
    r = _put(client, pid, "search", {"sources": [{"kind": "search", "id": a}]}).json()
    assert r["stale"] == ["merge"] and r["current"] == "merge"
    # araştırmadan başlatılan literatür taraması kendiliğinden bağlanır
    _put(client, pid, "merge", {"roles": {}})
    fake.reset([article(i, doi=f"10.1/{i}") for i in (7, 8)])
    assert client.post("/api/multi/run", json={"keywords": "x", "sources": [{"id": "fake"}],
                                               "research_id": 12345}).status_code == 404
    mid = start_multi(client, research_id=pid)
    wait_multi(client, mid)
    d = client.get(f"/api/research/{pid}").json()
    st = _steps(d)
    assert [x["kind"] for x in st["search"]["data"]["sources"]] == ["search", "multi"]
    assert st["search"]["state"] == "done" and st["merge"]["state"] == "stale"
    assert any(x.get("kind") == "multi" and x.get("records") == 2 for x in st["search"]["linked"])
    assert [e["action"] for e in d["events"]][:2] == ["linked", "stale"]
