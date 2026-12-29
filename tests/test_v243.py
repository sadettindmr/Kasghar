"""2.4.3: araştırma sihirbazı (araştırmaya özel ön işlem, son düzeltmeler, eser başına karar kaydı; Kütüphane'de
elemede dışlanmayanlar süzgeci). 4.1.2: h. ön eleme (tek kural, kontrol noktası), i. hafif tamamlama, yeni sıra."""

from __future__ import annotations

from fake_source import article
from helpers import build_topic_index, put_filter, run_search, skip_topic_ai, kw_criteria, put_topic
import time

QUESTION = {"question": "?", "population": "P", "outcome": "O", "year_from": 2018, "year_to": 2022, "languages": ["en"]}


def _put(client, pid, step, data, complete=True):
    return client.put(f"/api/research/{pid}/steps/{step}", json={"data": data, "complete": complete})


def _steps(res):
    return {s["key"]: s for s in res["steps"]}


def _items():
    fake_items = [
        article(1, year=2020),                                   # dahil
        article(2, year=2010),                                   # yıl dışında
        article(3, language="de", year=2020),                    # dil
        article(4, abstract="", year=2021, title="Machine learning for sepsis in children"),  # özet yok; anahtar kelime
        article(5, year=2019, title="Machine learning sepsis cohort in neonates"),
    ]
    return fake_items


def test_screen_work_rules():
    """4.1.2 h. ön eleme tek kuralı: dil yalnızca kesin belirlenmişse, yayın türü yalnızca güvenilirse uygulanır; eserin
    yılı (C2) yayımlanmış hâlin yılı; bilgi yoksa eser kalır ve elle karar listesine düşer."""
    import research
    crit = research.screen_criteria({"include_query": "sepsis", "designs": True})
    assert "include_query" not in crit and "designs" not in crit and "abstract" not in crit
    proto = {"year_from": 2018, "year_to": 2022, "languages": ["en"], "formats_include": ["journal_article"],
             "formats_exclude": [], "exclude_preprints": True, "exclude_retracted": True}
    ok = {"year": 2020, "langs_certain": ["en"], "formats": ["Dergi makalesi"]}
    assert research.screen_work(ok, crit, proto) is None
    assert research.screen_work({**ok, "year": 2010}, crit, proto) == "year"
    assert research.screen_work({**ok, "year": None}, crit, proto) is None          # bilinmeyen yıl dışlamaz
    assert research.screen_work({**ok, "langs_certain": ["de"]}, crit, proto) == "language"
    assert research.screen_work({**ok, "langs_certain": ["de", "en"]}, crit, proto) is None   # kaynaklardan biri İngilizce
    assert research.screen_work({**ok, "langs_certain": []}, crit, proto) is None   # dil kesin değil: m. adımına kalır
    assert research.screen_work({**ok, "langs_certain": ["de"]}, {**crit, "src_language": False}, proto) is None
    assert research.screen_work({**ok, "formats": ["Editöryal"]}, crit, proto) == "format"
    assert research.screen_work({**ok, "formats": []}, crit, proto) is None          # tür güvenilir değil
    assert research.screen_work({**ok, "preprint": True}, crit, proto) == "preprint"
    assert research.screen_work({**ok, "retracted": True, "year": 2010}, crit, proto) == "retracted"   # ilk basamak
    assert research.screen_work({**ok, "notice": True}, crit, proto) == "notice"
    assert research.screen_work({**ok, "retracted": True}, crit, {**proto, "exclude_retracted": False}) is None
    assert research.screen_work({**ok, "year": 2010}, {**crit, "years": False}, proto) is None
    # sıralı basamaklar (şelale) ve elle karar gerektirenler
    steps = research.waterfall(10, {"year": 3, "preprint": 2}, crit, proto)
    assert [x["reason"] for x in steps] == ["retracted", "notice", "year", "language", "preprint", "format"]
    assert [(x["reason"], x["removed"], x["remaining"]) for x in steps][2:4] == [("year", 3, 7), ("language", 0, 7)]
    assert steps[-1]["remaining"] == 5
    assert research.review_flag({**ok, "year": None}, crit, proto) == "review_year"
    assert research.review_flag({**ok, "langs_certain": []}, crit, proto) is None   # dili olmayan m. adımına kalır
    assert research.review_flag({**ok, "formats": []}, crit, proto) == "review_format"
    assert research.review_flag({**ok, "year_spread": True}, crit, proto) == "review_year_spread"
    assert research.review_flag(ok, crit, proto) is None


def test_work_year_and_language():
    """4.1.2 eser düzeyinde yıl (C2) ve dil (C3)."""
    import research
    assert research.work_year([2021], [2019, 2021]) == (2021, True)     # yayımlanmış hâlin yılı; fark > 1 işaretlenir
    assert research.work_year([], [2019, 2020]) == (2020, False)        # yalnızca ön baskı: en geç yıl
    assert research.work_year([2020, 2021], [2020, 2021]) == (2021, False)
    assert research.work_year([], []) == (None, False)
    wl = research.work_language
    assert wl(["de"], "en", ["en"]) == ("de", "source")                 # 1) kaynak esas
    assert wl(["de", "en"]) == ("en", "source")
    assert wl([], "en") == ("en", "title")                              # 2) başlığın dili
    assert wl([], "en", ["de"]) == ("de", "abstract")                   # 3) başlık ve özet farklı: özetin dili
    assert wl([], "en", ["en", "tr"]) == ("tr", "abstract")             # 4) özette iki dil: İngilizce dışındaki
    assert wl([], None, None) == (None, None)


def _wait_task(client, pid):
    end = time.monotonic() + 60
    while time.monotonic() < end and client.get(f"/api/research/{pid}/prep").json()["task"]:
        time.sleep(0.3)


def test_filter_checkpoint_and_steps_flow(client, db, fake):
    fake.reset(_items())
    run_search(client)
    with db.connect() as conn:
        sid = conn.execute("SELECT id FROM searches").fetchone()["id"]
    pid = client.post("/api/research", json={"name": "Eleme"}).json()["id"]
    _put(client, pid, "type", {"kind": "review", "design": "systematic"})
    _put(client, pid, "topic", {"topic": "t", "title": "t"})
    _put(client, pid, "question", QUESTION)
    _put(client, pid, "sources", {"types": ["existing"]})
    _put(client, pid, "search", {"sources": [{"kind": "search", "id": sid}]})
    r = _put(client, pid, "merge", {"roles": {}}).json()
    assert r["current"] == "filter" and r["works"] == 5
    m = client.get(f"/api/research/{pid}/prep/metrics").json()
    assert m["works"] == 5 and m["no_abstract"] == 1 and m["lang_unchecked"] == 5 and m["edited"] == 0
    # h (4.1.2): Retraction Watch çalıştırılmalı ya da atlanmalı; dışlama onaylanmalı (kontrol noktası)
    bad = put_filter(client, pid, skipped=[])
    assert bad.status_code == 422 and "Atla" in bad.json()["detail"]
    assert client.post(f"/api/research/{pid}/prep/bogus").status_code == 404
    assert client.post(f"/api/research/{pid}/prep/run", json={"subs": ["lang", "duplicates"]}).status_code == 422   # farklı adımlar
    pv = client.post(f"/api/research/{pid}/screen/preview", json={"criteria": {}}).json()
    assert pv["total"] == 5 and pv["reasons"] == {"year": 1, "language": 1} and pv["excluded"] == 2
    assert [x["reason"] for x in pv["steps"]] == ["retracted", "notice", "year", "language"]
    assert pv["steps"][-1]["remaining"] == pv["included"] == 3
    assert len(pv["samples"]) == 2 and all(x["reason"] for x in pv["samples"]) and pv["gold_lost"] == []
    off = client.post(f"/api/research/{pid}/screen/preview", json={"criteria": {"src_language": False}}).json()
    assert off["reasons"] == {"year": 1}
    nocf = _put(client, pid, "filter", {"criteria": {}, "skipped": ["retraction"]})
    assert nocf.status_code == 422 and "onaylayın" in nocf.json()["detail"]
    r = put_filter(client, pid).json()
    d = _steps(r)["filter"]["data"]
    assert d["counts"]["excluded"] == 2 and d["counts"]["reasons"] == {"year": 1, "language": 1}
    assert d["checkpoint"]["removed"] == 2 and r["current"] == "enrich_light"
    snap = d["prisma_snapshot"]
    assert snap["in_pool"] == 3 and snap["excluded"] == 2
    assert {x["key"]: x["n"] for x in snap["boxes"]["removed"]["lines"]} == {"date": 1, "language": 1}

    def rows():
        with db.connect() as conn:
            return (conn.execute("SELECT count(*) AS n FROM research_pool WHERE project_id = %s", (pid,)).fetchone()["n"],
                    conn.execute("SELECT count(*) AS n FROM research_removed WHERE project_id = %s", (pid,)).fetchone()["n"])
    assert rows() == (3, 2)                                      # fiziksel çıkarma: çalışma tablosunda 3 satır
    cp = client.get(f"/api/research/{pid}/checkpoint").json()["checkpoints"]["filter"]
    assert cp["removed"] == 2 and {x["line"] for x in cp["lines"]} == {"Tarih aralığı dışında", "Dil uygun değil"}
    dec = client.get(f"/api/research/{pid}/decisions", params={"decision": "exclude"}).json()
    assert dec["total"] == 2 and {x["reason"] for x in dec["items"]} == {"year", "language"}
    # geri getirme: kullanıcının "dahil" kararı eseri çalışma tablosuna döndürür; otomatiğe dönünce "out" kalır
    rid = next(x["record_id"] for x in dec["items"] if x["reason"] == "year")
    c = client.post(f"/api/research/{pid}/decisions", json={"record_ids": [rid], "decision": "include"}).json()
    assert c["excluded"] == 1 and c["overridden_include"] == 1 and rows() == (4, 1)
    assert db.pool_count(pid) == 4
    c = client.post(f"/api/research/{pid}/decisions", json={"record_ids": [rid], "decision": "reset"}).json()
    assert c["excluded"] == 2 and rows() == (4, 1) and db.pool_count(pid) == 3   # bir sonraki onaya kadar işaretli
    r = put_filter(client, pid).json()
    assert _steps(r)["filter"]["data"]["checkpoint"]["removed"] == 2 and rows() == (3, 2)
    # i: hafif tamamlama (alt adımlar atlanır)
    assert _put(client, pid, "enrich_light", {}).status_code == 422
    r = _put(client, pid, "enrich_light", {"skipped": ["abstracts", "ids", "dedup_ids"]}).json()
    assert r["current"] == "topic_screen"
    # j: konu özelinde tarama: "neonates" / "children" geçen eserler dışlanır (4 numaranın özeti yok, başlıkta)
    build_topic_index(client, pid)
    r = put_topic(client, pid, kw_criteria("sepsis", exclude_query="neonates OR children")).json()
    counts = _steps(r)["topic_screen"]["data"]["counts"]
    assert counts["total"] == 3 and counts["classes"]["full"] == 3 and counts["reasons"] == {"topic_exclude": 2}
    assert r["current"] == "dedup"
    assert client.get("/api/records", params={"research_id": pid, "research_included": True}).json()["total"] == 1
    # k: mükerrer kayıtlar: tarama + kesinleri otomatik bağlama; kalanlar olduğu gibi
    assert _put(client, pid, "dedup", {}).status_code == 422
    client.post(f"/api/research/{pid}/prep/run", json={"step": "dedup"})
    _wait_task(client, pid)
    r = _put(client, pid, "dedup", {}).json()
    res = _steps(r)["dedup"]["data"]["results"]["duplicates"]
    assert res["linked"] == 0 and res["remaining"] == 0 and r["current"] == "relations"
    # l: ilişkili kayıtlar: tarama + kesin ilişkiler + havuzdan çıkarma (geri çekilmiş, yayımlanmış ön baskı)
    client.post(f"/api/research/{pid}/prep/run", json={"step": "relations"})
    _wait_task(client, pid)
    r = _put(client, pid, "relations", {}).json()
    res = _steps(r)["relations"]["data"]["results"]["relations"]
    assert res["excluded"] == {"retracted": 0, "preprint_published": 0} and r["current"] == "language"
    # m: dil tespiti yalnızca kaynakta dili olmayan eserlerde (burada hepsinin dili var: fastText'e iş yok); konu
    # taramasında dışlananlar girmez
    assert _put(client, pid, "language", {}).status_code == 422                 # çalıştırılmadı
    start = client.post(f"/api/research/{pid}/prep/lang").json()
    assert start["subs"] == ["lang"] and start["step"] == "language" and not start["reopened"]
    _wait_task(client, pid)
    st = client.get(f"/api/research/{pid}/prep").json()
    assert st["runs"]["lang"]["state"] == "done" and st["runs"]["lang"]["fresh"]
    lp = client.get(f"/api/research/{pid}/language/preview").json()
    assert lp["pool"] == 1 and lp["src_ok"] == 1 and lp["excluded"] == 0 and lp["uncertain"] == 0
    r = _put(client, pid, "language", {}).json()
    assert r["current"] == "topic_ai"
    r = skip_topic_ai(client, pid)
    assert r["current"] == "edit"
    # o: son düzeltmeler (taramadan önceki son adım): eksik bilgili eserler ve satır içi düzeltme
    # 3.1.4: eksik bilgi listesi yalnızca havuzdan: özeti olmayan eser konu taramasında dışlandı, listelenmez
    assert client.get(f"/api/research/{pid}/gaps", params={"kind": "no_abstract"}).json()["total"] == 0
    assert client.get(f"/api/research/{pid}/gaps", params={"kind": "bogus"}).status_code == 422
    with db.connect() as conn:   # dışlama kalkınca eser havuza döner ve listede görünür
        conn.execute("UPDATE research_decisions SET decision = 'include', decided_at = now() WHERE project_id = %s AND stage = 'topic'", (pid,))
    g = client.get(f"/api/research/{pid}/gaps", params={"kind": "no_abstract"}).json()
    assert g["total"] == 1 and g["items"][0]["title"].lower().startswith("machine learning for sepsis")
    with db.connect() as conn:
        conn.execute("UPDATE research_decisions SET decision = 'exclude', decided_at = now() WHERE project_id = %s AND stage = 'topic' AND reason = 'topic_exclude'", (pid,))
    r = _put(client, pid, "edit", {}).json()
    assert r["current"] == "ta_screen"
    d = client.get(f"/api/research/{pid}").json()
    assert "decision" in [e["action"] for e in d["events"]]
    # tamamlanmış dil adımında yeniden çalıştırma: adım taslağa döner, sonrakiler güncellenmeli
    again = client.post(f"/api/research/{pid}/prep/lang").json()
    assert again["reopened"] and again["stale"] == ["topic_ai", "edit"]
    _wait_task(client, pid)
    st = _steps(client.get(f"/api/research/{pid}").json())
    assert st["language"]["state"] == "draft" and st["edit"]["state"] == "stale"
    with db.connect() as conn:
        assert conn.execute("SELECT count(*) AS n FROM research_decisions WHERE project_id = %s", (pid,)).fetchone()["n"] == 9   # auto 5 + konu 3 + dil 1
    # yeniden başlatma: kontrol noktasında çıkarılanlar çalışma tablosuna döner
    assert client.post(f"/api/research/{pid}/restart", json={"step": "filter"}).status_code == 200
    assert rows() == (5, 0) and db.pool_count(pid) == 5


def test_scoped_duplicates(client, db, fake):
    same = "Machine learning prediction of sepsis mortality in the intensive care unit cohort"
    fake.reset([article(1, title=same, doi="10.1/a"), article(2, title=same, doi=None, pmid="9"), article(3)])
    run_search(client)
    db.scan_duplicates_resumable(lambda *a: None, lambda: False, {})
    with db.connect() as conn:
        ids = [r["id"] for r in conn.execute("SELECT id FROM records ORDER BY id")]
        pid = conn.execute("INSERT INTO research_projects (name) VALUES ('d') RETURNING id").fetchone()["id"]
        conn.execute("INSERT INTO research_records (project_id, record_id) VALUES (%s, %s), (%s, %s)",
                     (pid, ids[0], pid, ids[2]))
    assert client.get(f"/api/research/{pid}/duplicates").json()["groups"] == 0   # öneri araştırma dışında
    with db.connect() as conn:
        conn.execute("INSERT INTO research_records (project_id, record_id) VALUES (%s, %s)", (pid, ids[1]))
    assert client.get(f"/api/research/{pid}/duplicates").json()["groups"] == 1
    assert client.get("/api/duplicates/suggested", params={"research_id": pid}).json()["total"] == 1


def test_collection_source(client, db, fake):
    """Araştırma kümesi: Kütüphane'den eklenir / çıkarılır, araştırmaya kaynak olarak bağlanır; kaynak seçiminde
    seçilmeyen türdeki küme bağlanamaz."""
    fake.reset([article(i) for i in (1, 2, 3)])
    run_search(client)
    with db.connect() as conn:
        ids = [r["id"] for r in conn.execute("SELECT id FROM records ORDER BY id")]
    r = client.post("/api/collections/add", json={"name": "Seçilenler", "ids": ids[:2]}).json()
    cid = r["collection"]["id"]
    assert r["changed"] == 2 and r["collection"]["works"] == 2
    assert client.post("/api/collections/add", json={"collection_id": cid, "ids": ids[:2]}).json()["changed"] == 0
    assert client.get("/api/records", params={"collection_id": cid}).json()["total"] == 2
    assert client.post("/api/collections/add", json={"remove": True, "ids": [ids[1]]}).status_code == 422
    assert client.post("/api/collections/add", json={"collection_id": cid, "remove": True, "ids": [ids[1]]}).json()["changed"] == 1
    client.post("/api/collections/add", json={"collection_id": cid, "ids": [ids[1]]})
    assert [c["name"] for c in client.get("/api/collections").json()] == ["Seçilenler"]
    pid = client.post("/api/research", json={"name": "Küme"}).json()["id"]
    _put(client, pid, "type", {"kind": "review", "design": "systematic"})
    _put(client, pid, "topic", {"topic": "t", "title": "t"})
    _put(client, pid, "question", {**QUESTION, "year_from": None, "year_to": None, "languages": []})
    _put(client, pid, "sources", {"types": ["existing"]})
    c = client.get(f"/api/research/{pid}/candidates", params={"group": "collection"}).json()
    assert c["counts"]["collection"] == 1 and c["items"][0]["works"] == 2
    bad = _put(client, pid, "search", {"sources": [{"kind": "collection", "id": cid}]})
    assert bad.status_code == 422 and "seçilmedi" in bad.json()["detail"]
    _put(client, pid, "sources", {"types": ["collection"]})
    r = _put(client, pid, "search", {"sources": [{"kind": "collection", "id": cid}]})
    assert r.status_code == 200, r.text
    r = _put(client, pid, "merge", {"roles": {}}).json()
    assert r["works"] == 2
    assert client.delete(f"/api/collections/{cid}").status_code == 200


def test_metric_columns_written(client, db, fake):
    """2.4.4: has_abstract / cited_by kayıt yazılırken doldurulur; eski kayıtlar (NULL) açılış bakımıyla doldurulur."""
    fake.reset([article(1, cited_by=7), article(2, abstract="")])
    run_search(client)
    q = "SELECT has_abstract, cited_by FROM records ORDER BY id"
    with db.connect() as conn:
        assert [tuple(r.values()) for r in conn.execute(q)] in ([(True, 7), (False, None)], [(True, None), (False, None)])
    assert client.get("/api/records", params={"has_abstract": True}).json()["total"] == 1
