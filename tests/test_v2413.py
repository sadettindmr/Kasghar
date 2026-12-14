"""2.4.13 arama dizini (work_search) ve 4.1.4 j. anahtar kelime taraması (B4: kavram grupları, sınıflar, kaçak
denetimi, kontrol noktası A)."""

from __future__ import annotations

from fake_source import article
from helpers import build_topic_index, run_search, pass_filter


def _put(client, pid, step, data, complete=True):
    return client.put(f"/api/research/{pid}/steps/{step}", json={"data": data, "complete": complete})


def _steps(res):
    return {s["key"]: s for s in res["steps"]}


def _items():
    return [
        article(1, title="Machine learning models for early sepsis detection", abstract="We trained gradient boosting."),
        article(2, title="Sepsis biomarkers in adults", abstract="Deep neural networks predicted mortality."),
        article(3, title="Lactate clearance in septic shock", abstract="A cohort study of pain scores.", keywords=["Artificial Intelligence"]),
        article(4, title="Fluid therapy in sepsis", abstract="Randomised trial of fluids.", container="Journal of AI in Medicine"),
        article(5, title="Antibiotic timing in sepsis", abstract="", keywords=[]),          # yalnızca başlık
        article(6, title="Sepsis AI triage in mice", abstract="An AI model in animals."),
        article(7, title="Vasopressors in sepsis", abstract="Observational data of said patients."),
    ]


def _to_topic(client, db, fake, items=None):
    fake.reset(items or _items())
    run_search(client)
    with db.connect() as conn:
        sid = conn.execute("SELECT id FROM searches").fetchone()["id"]
    pid = client.post("/api/research", json={"name": "Konu"}).json()["id"]
    _put(client, pid, "type", {"kind": "review", "design": "systematic"})
    _put(client, pid, "topic", {"topic": "t", "title": "t"})
    _put(client, pid, "question", {"question": "?", "population": "P", "outcome": "O"})
    _put(client, pid, "sources", {"types": ["existing"]})
    _put(client, pid, "search", {"sources": [{"kind": "search", "id": sid}]})
    _put(client, pid, "merge", {"roles": {}})
    r = pass_filter(client, pid)   # 4.1.2: h. ön eleme + i. hafif tamamlama; j. konu taraması hemen ardından
    assert r["current"] == "topic_screen", r.get("detail")
    return pid


def _titles(client, pid, decision):
    r = client.get(f"/api/research/{pid}/decisions", params={"stage": "topic", "decision": decision, "page_size": 50}).json()
    return {x["title"].lower() for x in r["items"]}


def test_tsquery_text():
    import textsearch as ts
    assert ts.tsquery_text("machine learning") == "'machine' <-> 'learning'"
    assert ts.tsquery_text("predict*", "AC") == "'predict':*AC"
    assert ts.tsquery_text("O'Brien's") == "'OBriens'"
    assert ts.tsquery_text("( ) &") is None


def test_keyword_rules():
    """4.1.4 j. anahtar kelime taraması (B4) kuralları: kavram grupları, sınıflar, kaçak denetimi örneklemi."""
    import pytest
    import research
    g = research.keyword_groups([{"concept": "S", "terms": ["sepsis", "Sepsis", '"septic shock"', ""]},
                                 {"concept": "Boş", "terms": []}, {"concept": "Ek", "terms": ["adult*"], "required": False}])
    assert g == [{"concept": "S", "terms": ["sepsis", "septic shock"], "required": True},
                 {"concept": "Ek", "terms": ["adult*"], "required": False}]
    c = research.keyword_criteria({}, [{"concept": "S", "terms": ["sepsis"]}])   # d. adımının grupları
    assert c["groups"][0]["terms"] == ["sepsis"] and not c["partial_ai"] and not c["keep_sparse"]
    with pytest.raises(research.StepError):
        research.keyword_criteria({"groups": [{"terms": ["x"], "required": False}]})
    with pytest.raises(research.StepError):
        research.keyword_criteria({"groups": [], "exclude_query": '"ai'})
    k = research.keyword_class
    assert k(2, 2, True, True, c) == ("full", None, False)
    assert k(1, 2, True, True, c) == ("none", "topic_nomatch", True)          # özeti var, bir grup yok
    assert k(1, 2, True, True, {**c, "partial_ai": True}) == ("partial", "review_partial", False)
    assert k(1, 2, False, False, c) == ("partial", "review_partial", False)  # özeti yok: yapay zekâ / elle
    assert k(0, 2, False, False, c) == ("sparse", "topic_sparse", True)
    assert k(0, 2, False, False, {**c, "keep_sparse": True}) == ("sparse", "review_topic", False)
    assert k(0, 2, True, False, c) == ("none", "topic_nomatch", True)        # başlıkta yalnızca isteğe bağlı grup
    steps = research.topic_waterfall(10, {"topic_nomatch": 6, "topic_sparse": 1}, c)
    assert [(x["reason"], x["remaining"]) for x in steps] == [("topic_nomatch", 4), ("topic_sparse", 3)]
    assert research.leak_size(100, 80) == 20 and research.leak_size(50, 5) == 5 and research.leak_size(2_000_000, 10**6) == 50
    assert research.leak_size(3000, 900) == 30 and research.leak_size(150, 100) == 30
    lr = research.leak_result({"sample": [1, 2], "labels": {"1": "irrelevant", "9": "relevant"}, "sig": "s"}, "s")
    assert lr["fresh"] and not lr["complete"] and lr["labels"] == {"1": "irrelevant"}
    lr = research.leak_result({"sample": [1, 2], "labels": {"1": "irrelevant", "2": "irrelevant"}, "sig": "s"}, "t")
    assert not lr["fresh"] and lr["complete"] and lr["found"] == 0 and lr["upper"] == 1.5
    assert [x["key"] for x in research.view({"kind": "review"}, {})][7:14] == ["filter", "enrich_light", "topic_screen", "dedup", "relations",
                                                                     "language", "topic_ai"]


GROUPS = [{"concept": "Sepsis", "terms": ["sepsis", "septic"]},
          {"concept": "AI", "terms": ["artificial intelligence", "AI", "machine learning", "neural network"]}]


def test_keyword_screen_classes_leak_and_checkpoint(client, db, fake):
    items = _items() + [article(8, title="Fluid balance and outcomes", abstract="", keywords=[])]   # bilgisiz
    pid = _to_topic(client, db, fake, items)
    st = client.get(f"/api/research/{pid}/topic").json()
    assert st["index"]["missing"] == 8 and st["index"]["works"] == 8 and st["task"] is None
    crit = {"groups": GROUPS, "exclude_query": "mice OR animal*"}
    assert _put(client, pid, "topic_screen", {"criteria": crit}).status_code == 422          # dizin hazır değil
    idx = build_topic_index(client, pid)
    assert idx == {"works": 8, "records": 8, "missing": 0, "indexed": 8}   # 3.1.10: eser başına
    pv = client.post(f"/api/research/{pid}/topic/preview", json={"criteria": crit}).json()
    c = pv["counts"]
    # 1 başlık, 2 özet (networks → network), 3 anahtar kelime, 6 başlık (AI; hayvan: hariç tutulur); 4 dergi adındaki AI
    # aranmaz, 7'deki "said" AI ile eşleşmez (kelime sınırı) → yok; 5 özeti yok, sepsis var → kısmi; 8 bilgisiz
    assert c["total"] == 8 and c["classes"] == {"full": 4, "partial": 1, "none": 2, "sparse": 1}, c
    assert c["reasons"] == {"topic_nomatch": 2, "topic_sparse": 1, "topic_exclude": 1} and c["included"] == 4
    assert c["review"] == {"review_partial": 1} and c["candidates"] == 3 and c["band_open"] == 1
    assert c["groups"][1] == {"concept": "AI", "required": True, "title": 2, "body": 3, "any": 4}   # 6 başlıkta ve özette
    assert {x["title"].lower() for x in pv["samples"]["partial"]} == {"antibiotic timing in sepsis"}
    assert pv["leak"]["n"] == 0 and pv["groups"] == research_groups(GROUPS)
    # terim sayıları: hiç geçmeyen ve aranamayan terim işaretlenir
    t = client.post(f"/api/research/{pid}/topic/terms",
                    json={"criteria": {"groups": [{"concept": "x", "terms": ["sepsis", "the", "zebrafish"]}]}}).json()
    assert [(x["term"], x["any"], x["searchable"], x["broad"]) for x in t["groups"][0]["terms"]] == [
        ("sepsis", 6, True, True), ("the", 0, False, False), ("zebrafish", 0, True, False)]
    # tamamlama: önce kaçak denetimi
    r = _put(client, pid, "topic_screen", {"criteria": crit, "confirm": 4})
    assert r.status_code == 422 and "Kaçak denetimi" in r.json()["detail"]
    lk = client.post(f"/api/research/{pid}/topic/leak", json={"criteria": crit}).json()
    assert lk["n"] == 3 and lk["fresh"] and {x["title"].lower() for x in lk["items"]} == {
        "fluid therapy in sepsis", "vasopressors in sepsis", "fluid balance and outcomes"}
    for x in lk["items"]:
        client.post(f"/api/research/{pid}/topic/leak/label", json={"record_id": x["id"], "label": "irrelevant"})
    rel = lk["items"][0]["id"]
    assert client.post(f"/api/research/{pid}/topic/leak/label", json={"record_id": rel, "label": "relevant"}).json()["found"] == 1
    r = _put(client, pid, "topic_screen", {"criteria": crit, "confirm": 4})
    assert r.status_code == 422 and "1 ilgili eser" in r.json()["detail"]
    client.post(f"/api/research/{pid}/topic/leak/label", json={"record_id": rel, "label": "irrelevant"})
    # ölçüt değişirse örneklem geçersiz
    r = _put(client, pid, "topic_screen", {"criteria": {**crit, "keep_sparse": True}, "confirm": 3})
    assert r.status_code == 422 and "ölçütler değişti" in r.json()["detail"]
    r = _put(client, pid, "topic_screen", {"criteria": crit, "confirm": 3})
    assert r.status_code == 422 and "4 eserin" in r.json()["detail"]                       # onay sayısı uyuşmalı
    r = _put(client, pid, "topic_screen", {"criteria": crit, "confirm": 4}).json()
    s = _steps(r)["topic_screen"]["data"]
    assert s["checkpoint"]["removed"] == 4 and s["leak"]["upper"] == 1.0 and r["current"] == "dedup"   # 4.1.2 sıra
    assert _titles(client, pid, "exclude") == {"sepsis ai triage in mice", "vasopressors in sepsis",
                                               "fluid therapy in sepsis", "fluid balance and outcomes"}
    rev = client.get(f"/api/research/{pid}/decisions", params={"stage": "topic", "review": True}).json()
    assert [x["title"].lower() for x in rev["items"]] == ["antibiotic timing in sepsis"]
    p = client.get(f"/api/research/{pid}/prisma").json()["prisma"]
    assert p["topic_excluded"] == 4 and p["screened"] == 4
    assert p["topic_reasons"] == {"topic_nomatch": 2, "topic_sparse": 1, "topic_exclude": 1}
    # kullanıcı kararı: dışlananı dahil et → sayılar güncellenir; sonraki tamamlanmış adım güncellenmeli olur
    from helpers import skip_topic_ai
    import research
    for step, subs in (("dedup", research.STEP_SUBS["dedup"]), ("relations", ["relations"]), ("language", ["lang"])):   # k–m atlanır
        assert _put(client, pid, step, {"skipped": subs}).status_code == 200
    skip_topic_ai(client, pid)                                            # 3.1.12 n. Konu benzerliği
    _put(client, pid, "edit", {})
    rid = next(x["record_id"] for x in client.get(f"/api/research/{pid}/decisions",
                                                     params={"stage": "topic", "decision": "exclude"}).json()["items"]
               if x["title"].lower() == "vasopressors in sepsis")
    c = client.post(f"/api/research/{pid}/decisions", json={"record_ids": [rid], "stage": "topic", "decision": "include"}).json()
    assert c["excluded"] == 3 and c["overridden_include"] == 1
    st = _steps(client.get(f"/api/research/{pid}").json())
    assert st["topic_screen"]["data"]["counts"]["excluded"] == 3 and st["edit"]["state"] == "stale"


def research_groups(groups):
    import research
    return research.keyword_groups(groups)


def test_gold_set_blocks_keyword_checkpoint(client, db, fake):
    pid = _to_topic(client, db, fake)
    build_topic_index(client, pid)
    from helpers import put_topic
    assert client.put(f"/api/research/{pid}/gold", json={"text": "10.9999/fake.7"}).status_code == 200   # Vasopressors
    r = put_topic(client, pid, {"groups": GROUPS})
    assert r.status_code == 422 and "Altın setteki 1 eser" in r.json()["detail"]
    r = put_topic(client, pid, {"groups": GROUPS}, keep_gold=True)
    assert r.status_code == 200, r.text
    assert "vasopressors in sepsis" not in _titles(client, pid, "exclude")


def test_index_follows_edits_and_works(client, db, fake):
    """Başlık / özet düzeltmesi kaydın dizinini eskitir; terimler eser düzeyinde birleşir (gruplar farklı kayıtlarda)."""
    items = [article(1, title="Sepsis outcomes", abstract="Plain text."),
             article(2, title="Deep learning for shock", abstract="Plain text.", doi="10.9999/other")]
    pid = _to_topic(client, db, fake, items)
    build_topic_index(client, pid)
    crit = {"groups": [{"terms": ["deep learning"]}, {"terms": ["sepsis"]}]}

    def full(c):
        return client.post(f"/api/research/{pid}/topic/preview", json={"criteria": c}).json()["counts"]["classes"]["full"]
    assert full(crit) == 0
    with db.connect() as conn:
        a, b = [r["id"] for r in conn.execute("SELECT id FROM records ORDER BY id")]
        wa = conn.execute("SELECT work_id FROM records WHERE id = %s", (a,)).fetchone()["work_id"]
        conn.execute("UPDATE records SET work_id = %s WHERE id = %s", (wa, b))   # aynı eserin iki kaydı (test)
        conn.execute("DELETE FROM works WHERE NOT EXISTS (SELECT 1 FROM records r WHERE r.work_id = works.id)")
    # 3.1.10 dizin eser başına: birleşen eserin satırı eskir, yenilenince iki kaydın metni birlikte aranır
    assert client.get(f"/api/research/{pid}/topic", params={"fresh": True}).json()["index"]["missing"] == 1
    build_topic_index(client, pid)
    assert full(crit) == 1
    fix = client.post("/api/records/edit", json={"ids": [a], "field": "abstract", "op": "set", "value": "A transformer model."})
    assert fix.status_code == 200, fix.text
    assert client.get(f"/api/research/{pid}/topic", params={"fresh": True}).json()["index"]["missing"] == 1
    build_topic_index(client, pid)
    assert full({"groups": [{"terms": ["transformer"]}]}) == 1


def test_backup_skips_search_index(db, tmp_path):
    import backup
    with db.connect() as conn:
        assert "work_search" in backup._tables(conn)
    info = backup.create(db, tmp_path / "b.zip", None, None, False, False)
    assert "work_search" not in info["tables"] and "research_pool" not in info["tables"]
