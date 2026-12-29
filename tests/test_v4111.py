"""4.1.11: dil tespitinde araçların karşılaştırması (kaynak, fastText, MillID, Lingua, en çok üç yapay zekâ modeli; eser
başına lang_votes), sabit şemalı süzgeç (düz metinden yapay zekâyla), toplu geçerli dil kararı (araştırmada m. aşaması
kararı, havuz ve PRISMA hemen güncellenir, altın set onayı, geri alma), PRISMA'da "(YZ destekli)" satırı yok."""

from __future__ import annotations

import json

import pytest
from psycopg.types.json import Jsonb

import ai
import ai_judge
import api_ai
import lang_detectors
import lang_filter
import research
from fake_source import article
from helpers import complete_topic, put_filter, run_search, wait_for

DETS = ["source", "fasttext", "millid", "lingua", "ai:m1", "ai:m2"]


# --- süzgeç (saf) ---------------------------------------------------------------------------------------------------

def test_filter_clean_and_compile():
    f = lang_filter.clean({"conditions": [
        {"type": "agree", "detectors": ["fasttext", "ai:m1", "fasttext"]},
        {"type": "conf", "detector": "ai:m1", "op": "gte", "value": 50},        # yüzde → 0,5
        {"type": "lang", "detector": "millid", "op": "ne", "lang": "EN"},
        {"type": "count", "op": "ne", "lang": "en", "min": 2},
        {"type": "missing", "detector": "lingua"},
        {"type": "abstract", "value": False}, {"type": "decided", "value": False}]}, DETS)
    c = f["conditions"]
    assert c[0]["detectors"] == ["fasttext", "ai:m1"] and c[1]["value"] == 0.5 and c[2]["lang"] == "en"
    cols = {"source": ("z.s", None), "fasttext": ("z.f", "z.fc"), "millid": ("z.v0", "z.c0"), "lingua": ("z.v1", "z.c1"),
            "ai:m1": ("z.v2", "z.c2"), "ai:m2": ("z.v3", "z.c3")}
    sql, params = lang_filter.compile(f, cols, "z.ha", "z.dec")
    assert "z.v2 = z.f" in sql and "z.c2 >= %s" in sql and "z.v0 NOT IN ('und', %s)" in sql and "NOT (z.ha)" in sql
    assert "z.v1 IS NULL" in sql and "z.s" not in sql.split("count")[0].split(">= %s")[-1]   # kaynak araç sayısına girmez
    assert params[:2] == [0.5, "en"] and params[-1] == 2 and sql.count("%s") == len(params)
    assert lang_filter.compile({"conditions": []}, cols, "x", "y") == ("TRUE", [])
    for bad in ({"type": "agree", "detectors": ["fasttext"]}, {"type": "lang", "detector": "x", "lang": "en"},
                {"type": "conf", "detector": "source", "value": 0.5}, {"type": "lang", "detector": "fasttext", "lang": "??"},
                {"type": "drop"}, {"type": "count", "lang": "en", "min": 9}):
        with pytest.raises(lang_filter.FilterError):
            lang_filter.clean({"conditions": [bad]}, DETS)


def test_parsed_filter_and_write_words():
    g = {"intent": "select", "conditions": [{"type": "agree", "detectors": ["fasttext", "ai:m1"]},
                                            {"type": "conf", "detector": "ai:m1", "op": "gte", "threshold": 50}]}
    f = lang_filter.from_parsed(g, DETS)
    assert f["conditions"][1] == {"type": "conf", "detector": "ai:m1", "op": "gte", "value": 0.5}
    for g in ({"intent": "other", "conditions": []}, {"intent": "select", "conditions": []}, None):
        with pytest.raises(lang_filter.FilterError, match="Uygunsuz|çevrilemedi"):
            lang_filter.from_parsed(g, DETS)
    assert lang_filter.WRITE_WORDS.search("DROP TABLE records") and lang_filter.WRITE_WORDS.search("kayıtları sil")
    assert not lang_filter.WRITE_WORDS.search("fastText ve Model 1 aynı olup %50'nin üzerinde olanları getir")


# --- araçlar --------------------------------------------------------------------------------------------------------

def test_detector_codes_and_vote_rule():
    assert lang_detectors.code("eng_Latn") == "en" and lang_detectors.code("cmn_Hani") == "zh"
    assert lang_detectors.code("und_Latn") is None and lang_detectors.code("TR") == "tr"

    class Fake(lang_detectors.Detector):
        key, name, version = "fake", "Fake", "1"

        def predict_many(self, texts):
            return [("tr", 0.9) if "ve" in t.split() else ("en", 0.8) if t else None for t in texts]
    rows = lang_detectors.vote_rows(Fake(), [{"rid": 1, "title": "Sepsis ve mortalite", "abstract": "A " * 60},
                                             {"rid": 2, "title": "Sepsis and mortality", "abstract": None}])
    # tek sonuç: özetin dili (özet yoksa başlığın); başlık / özet ayrı saklanır
    assert rows[0]["value"] == "en" and rows[0]["title"] == "tr" and rows[0]["abstract_p"] == 0.8
    assert rows[1]["value"] == "en" and rows[1]["abstract"] is None


def test_builtin_detectors_short_titles():
    """Yerleşik modeller (imajda): kısa İngilizce / Türkçe başlıklar; "Her Kelime Büyük" başlık İngilizce kalır."""
    for key in ("millid", "lingua"):
        d = lang_detectors.DETECTORS[key]
        if not d.available():
            pytest.skip(f"{key} bu imajda yok")
        out = d.predict_many(["Rituximab Use And Outcomes In Elderly Patients With Lymphoma",
                              "Sepsis tedavisinde erken antibiyotik kullanımının mortaliteye etkisi", "Sepsis"])
        assert out[0][0] == "en" and out[1][0] == "tr" and out[2] is None and 0 < out[0][1] <= 1
        d.release()


# --- karşılaştırmalı modeller (ayarlar) ------------------------------------------------------------------------------

def _providers(client, *models):
    ids = []
    for m in models:
        v = client.post("/api/ai/providers", json={"values": {"preset": "ollama", "name": m, "model": m}}).json()
        ids.append(next(p["id"] for p in v["providers"] if p["model"] == m))
    return ids


def test_lang_models_from_routing_columns_and_builtins(client):
    """Dil kararının üç modeli Görev yönlendirme'deki dil satırının üç sütunundan (Model 1 = görev, 2 = üst kademe,
    3 = ikinci hakem); bu satırda yerleşik MillID / Lingua da seçilebilir, başka görevde seçilemez. Dilde zincir yok."""
    a, b, c, d = _providers(client, "m1", "m2", "m3", "m4")
    v = client.put("/api/ai/routing", json={"default": a, "tasks": {"lang": a, "relations": "millid"},
                                            "upper": {"lang": "millid", "relations": "lingua"}, "second": {"lang": c}}).json()
    assert v["routing"]["lang"] == a and "relations" not in v["routing"] and v["upper"] == {"lang": "millid"}
    assert v["second"]["lang"] == c and "multi" not in v and [x["id"] for x in v["lang_builtins"]] == ["millid", "lingua"]
    assert [(m["slot"], m["model"], bool(m.get("builtin"))) for m in api_ai.lang_models()] == \
        [(1, "m1", False), (2, "MillID", True), (3, "m3", False)]
    assert api_ai.chain_ids("lang") == {"main": a, "upper": None, "second": None}
    st = client.get("/api/ai/judge/lang/status", params={"provider": c}).json()
    assert [(m["id"], m["slot"]) for m in st["model_choices"]] == [(a, 1), ("millid", 2), (c, 3), ("lingua", None)]
    assert st["selected"] == c and st["provider"]["model"] == "m3" and all(m["last_scan"] is None for m in st["model_choices"])
    assert client.get("/api/ai/judge/lang/items", params={"keys": "1", "provider": d}).status_code == 422   # listede değil
    cols = client.post("/api/languages/compare", json={}).json()["columns"]
    assert [x["key"] for x in cols] == ["source", "fasttext", "millid", "lingua", "ai:m1", "ai:m3"]
    assert [x["label"] for x in cols if x["key"] in ("millid", "ai:m3")] == ["Model 2", "Model 3"]
    # Model 1 yerleşik modelse yapay zekâ görevleri varsayılan sağlayıcıyla (dil görevinin sağlayıcısı)
    client.put("/api/ai/routing", json={"default": b, "tasks": {"lang": "lingua"}, "upper": {}, "second": {}})
    assert api_ai.provider(task="lang")["id"] == b and [m["id"] for m in api_ai.lang_models()] == ["lingua"]
    client.put("/api/ai/routing", json={"default": a, "tasks": {"lang": a}, "upper": {}, "second": {}})


def test_builtin_votes_run_for_one_detector_records_last_scan(client, db, fake):
    """Dil tespiti'nde seçilen yerleşik modelle tarama: yalnızca o araç çalışır; son tarama zamanı kaydedilir."""
    import time as _t
    pid, ids = _research(client, db, fake)
    s = client.post("/api/languages/votes/status", json={"kind": "all", "research_id": pid, "detectors": ["lingua"]}).json()
    assert [d["key"] for d in s["detectors"]] == ["lingua"] and s["missing"] == s["works"] > 0
    client.post("/api/languages/votes/run", json={"kind": "all", "research_id": pid, "detectors": ["lingua"]})
    for _ in range(100):
        if not client.post("/api/languages/votes/status", json={"kind": "all", "research_id": pid, "detectors": ["lingua"]}).json()["task"]:
            break
        _t.sleep(0.1)
    with db.connect() as conn:
        dets = {r["detector"] for r in conn.execute(
            "SELECT DISTINCT lv.detector FROM lang_votes lv JOIN records r ON r.id = lv.record_id WHERE r.id = ANY(%s)", (ids,))}
    assert "lingua" in dets and "millid" not in dets
    st = client.get("/api/ai/judge/lang/status", params={"research_id": pid}).json()
    assert next(m for m in st["model_choices"] if m["id"] == "lingua")["last_scan"]


# --- karşılaştırma, toplu karar, araştırma, geri alma ---------------------------------------------------------------

def _put(client, pid, step, data, complete=True):
    return client.put(f"/api/research/{pid}/steps/{step}", json={"data": data, "complete": complete})


def _vote(conn, rid, det, value, conf, title=None, abstract=None):
    ver = ai_judge.prompt_version("lang") if det.startswith("ai:") else "1"
    conn.execute("""INSERT INTO lang_votes (record_id, detector, value, confidence, title, abstract, version, data)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s)""",
                 (rid, det, value, conf, title, abstract, ver, Jsonb({"decision": "keep", "rationale": "r"})))


def _research(client, db, fake):
    """Dört eser: 1 İngilizce (kaynak), 2 Almanca (kaynak; h'de elenir), 3 ve 4 kaynakta dili yok."""
    fake.reset([article(1), article(2, language="de"), article(3, language=None), article(4, language=None)])
    run_search(client)
    with db.connect() as conn:
        sid = conn.execute("SELECT id FROM searches").fetchone()["id"]
        ids = [r["id"] for r in conn.execute("SELECT id FROM records ORDER BY id")]
    pid = client.post("/api/research", json={"name": "EN"}).json()["id"]
    _put(client, pid, "type", {"kind": "review", "design": "systematic"})
    _put(client, pid, "topic", {"topic": "t", "title": "t"})
    _put(client, pid, "question", {"question": "?", "population": "P", "outcome": "O"})
    _put(client, pid, "sources", {"types": ["existing"]})
    _put(client, pid, "search", {"sources": [{"kind": "search", "id": sid}]})
    _put(client, pid, "merge", {"roles": {}})
    put_filter(client, pid)
    _put(client, pid, "enrich_light", {"skipped": ["abstracts", "ids", "dedup_ids"]})
    complete_topic(client, pid, "sepsis", skip_rest=False)
    _put(client, pid, "dedup", {"skipped": ["enrich_full", "duplicates", "preprints", "citations"]})
    _put(client, pid, "relations", {"skipped": ["relations"]})
    client.post(f"/api/research/{pid}/prep/lang")
    wait_for(lambda: not client.get(f"/api/research/{pid}/prep").json()["task"])
    return pid, ids


def _pool(db, pid, rid):
    with db.connect() as conn:
        r = conn.execute("""SELECT p.state, p.stage, p.reason FROM research_pool p JOIN records x ON x.work_id = p.work_id
                            WHERE p.project_id = %s AND x.id = %s""", (pid, rid)).fetchone()
    return (r["state"], r["stage"], r["reason"]) if r else None


def test_compare_filter_decide_research_pool_prisma_and_undo(client, db, fake):
    pid, ids = _research(client, db, fake)
    a, = _providers(client, "m1")
    client.put("/api/ai/routing", json={"default": a, "tasks": {"lang": a}, "upper": {}, "second": {}})
    with db.connect() as conn:
        _vote(conn, ids[2], "ai:m1", "es", 0.9, "es", None)
        _vote(conn, ids[3], "ai:m1", "en", 0.4, "en", "en")
        _vote(conn, ids[2], "millid", "es", 0.97, "es", None)
        conn.execute("UPDATE record_annotations SET value = 'es' WHERE kind = 'lang' AND record_id = %s", (ids[2],))
    base = {"kind": "pending", "research_id": pid}
    r = client.post("/api/languages/compare", json=base).json()
    assert r["total"] == 2 and [x["rid"] for x in r["items"]] == [ids[2], ids[3]]
    cells = r["items"][0]["cells"]
    assert cells["ai:m1"]["v"] == "es" and cells["ai:m1"]["t"] == "es" and cells["millid"]["c"] == 0.97
    assert "lingua" not in cells                                                     # taranmamış
    # süzgeç: fastText ve Model 1 aynı, Model 1 ≥ %50 → yalnızca 3. eser
    flt = {"conditions": [{"type": "agree", "detectors": ["fasttext", "ai:m1"]}, {"type": "conf", "detector": "ai:m1", "op": "gte", "value": 0.5}]}
    r = client.post("/api/languages/compare", json={**base, "filter": flt}).json()
    assert r["total"] == 1 and r["items"][0]["rid"] == ids[2]
    assert client.post("/api/languages/compare", json={**base, "filter": {"conditions": [{"type": "lang", "detector": "zz", "lang": "en"}]}}).status_code == 422
    # altın sette olan eser İngilizce dışı kaydedilecekse önce onay
    with db.connect() as conn:
        doi = conn.execute("SELECT doi FROM records WHERE id = %s", (ids[2],)).fetchone()["doi"]
    client.put(f"/api/research/{pid}/gold", json={"text": doi})
    body = {**base, "filter": flt, "all": True, "source": "ai:m1"}
    r = client.post("/api/languages/decide", json=body).json()
    assert r["needs_confirm"] and r["gold"] == 1 and _pool(db, pid, ids[2])[0] == "in"
    r = client.post("/api/languages/decide", json={**body, "confirm_gold": True}).json()
    assert (r["works"], r["excluded"], r["included"]) == (1, 1, 0)
    # havuzdan hemen çıkar, PRISMA "Dil uygun değil" satırına eklenir; kararın aracı kayıtta
    assert _pool(db, pid, ids[2]) == ("out", "lang", "language")
    with db.connect() as conn:
        ann = conn.execute("SELECT label, value, data FROM record_annotations WHERE kind = 'lang' AND record_id = %s", (ids[2],)).fetchone()
        dec = conn.execute("SELECT decision, by_user FROM research_decisions WHERE project_id = %s AND stage = 'lang' AND record_id = %s",
                           (pid, ids[2])).fetchone()
    assert (ann["label"], ann["value"], ann["data"]["by"]) == ("manual", "es", "ai:m1") and (dec["decision"], dec["by_user"]) == ("exclude", True)
    snap = client.get(f"/api/research/{pid}/pool").json()
    lines = {x["key"]: x["n"] for b in snap["boxes"].values() for x in b["lines"]}
    assert lines["language"] == 2                                                    # h'de 1 (Almanca) + burada 1
    # karar verilen eser karar bekleyenlerden çıkar, "Elle seçilenler"de görünür
    assert client.post("/api/languages/compare", json=base).json()["total"] == 1
    assert ids[2] in [x["rid"] for x in client.post("/api/languages/compare", json={**base, "kind": "manual"}).json()["items"]]
    # İngilizce kaydedilen eser havuzda kalır (kullanıcının include kararı)
    r = client.post("/api/languages/decide", json={**base, "rids": [ids[3]], "source": "ai:m1"}).json()
    assert r["included"] == 1 and _pool(db, pid, ids[3])[0] == "in"
    # geri alma: son işlem önce
    bs = client.get("/api/languages/decide/batches", params={"research_id": pid}).json()["items"]
    assert len(bs) == 2 and bs[0]["works"] == 1
    client.post("/api/languages/decide/undo", json={"batch": bs[1]["id"]})
    assert _pool(db, pid, ids[2])[0] == "in"
    with db.connect() as conn:
        ann = conn.execute("SELECT label, value FROM record_annotations WHERE kind = 'lang' AND record_id = %s", (ids[2],)).fetchone()
        n = conn.execute("SELECT count(*) AS n FROM research_decisions WHERE project_id = %s AND stage = 'lang' AND record_id = %s",
                         (pid, ids[2])).fetchone()["n"]
    assert ann["label"] != "manual" and n == 0
    assert client.post("/api/languages/decide/undo", json={"batch": bs[1]["id"]}).status_code == 404
    # sonucu olmayan araç: 404; bilinmeyen araç: 422
    assert client.post("/api/languages/decide", json={**base, "rids": [ids[3]], "source": "lingua"}).status_code == 404
    assert client.post("/api/languages/decide", json={**base, "rids": [ids[3]], "source": "nope"}).status_code == 422


def test_votes_task_fills_builtin_detectors(client, db, fake):
    if not lang_detectors.DETECTORS["millid"].available():
        pytest.skip("MillID bu imajda yok")
    fake.reset([article(1, language=None, title="Early antibiotics and mortality in septic shock"),
                article(2, language=None, title="Septik şokta erken antibiyotik tedavisi ve mortalite", abstract=None)])
    run_search(client)
    r = client.post("/api/languages/detect", json={})
    wait_for(lambda: client.get(f"/api/scans/{r.json()['id']}").json()["state"] != "running")
    st = client.post("/api/languages/votes/status", json={"kind": "pending"}).json()
    assert st["works"] == 2 and st["missing"] == 2
    t = client.post("/api/languages/votes/run", json={"kind": "pending"}).json()["task"]
    wait_for(lambda: client.get(f"/api/scans/{t['id']}").json()["state"] != "running")
    assert client.post("/api/languages/votes/status", json={"kind": "pending"}).json()["missing"] == 0
    items = {x["title"][:5]: x["cells"] for x in client.post("/api/languages/compare", json={}).json()["items"]}
    assert items["Early"]["millid"]["v"] == "en" and items["Septi"]["lingua"]["v"] == "tr"
    assert items["Septi"]["fasttext"]["t"] == "tr"                                  # fastText'in başlık sonucu (üzerine gelince)
    assert client.post("/api/languages/votes/run", json={"kind": "all"}).status_code == 422


def test_parse_endpoint(client, monkeypatch):
    a, = _providers(client, "m1")
    client.put("/api/ai/routing", json={"default": a, "tasks": {"lang": a}, "upper": {}, "second": {}})
    seen = []

    def generate(p, prompt, system=None, max_tokens=512, temperature=0.2, json_mode=False, keep_alive=None, schema=None):
        seen.append((prompt, system, schema))
        if "sil" in prompt:
            return {"text": json.dumps({"intent": "other", "conditions": []}), "input_tokens": 1, "output_tokens": 1}
        return {"text": json.dumps({"intent": "select", "conditions": [
            {"type": "agree", "detectors": ["fasttext", "ai:m1"]}, {"type": "conf", "detector": "ai:m1", "op": "gte", "threshold": 50}]}),
            "input_tokens": 1, "output_tokens": 1}
    monkeypatch.setattr(ai, "generate", generate)
    r = client.post("/api/languages/filter/parse", json={"text": "fastText ve model 1 aynı, %50 üzeri"}).json()
    assert r["filter"]["conditions"][1]["value"] == 0.5 and r["model"] == "m1"
    assert "ai:m1: Model 1 (m1)" in seen[0][1] and seen[0][2]["required"] == ["intent", "conditions"]
    n = len(seen)
    r = client.post("/api/languages/filter/parse", json={"text": "DELETE FROM records"})
    assert r.status_code == 422 and "Uygunsuz" in r.json()["detail"] and len(seen) == n      # yapay zekâya gitmez
    r = client.post("/api/languages/filter/parse", json={"text": "yayınların hepsini kaydet ve sil lütfen"})
    assert r.status_code == 422


def test_old_lang_judgments_migrate_to_votes(client, db, fake):
    import db as dbm
    fake.reset([article(1, language=None)])
    run_search(client)
    with db.connect() as conn:
        rid = conn.execute("SELECT id FROM records").fetchone()["id"]
        conn.execute("""INSERT INTO ai_judgments (kind, key, record_id, decision, value, confidence, rationale, provider, model,
                        prompt_version, data) VALUES ('lang', %s, %s, 'exclude', 'tr', 0.9, 'g', 'p', 'qwen', 'v',
                        '{"cat": "ex_title", "ai_title": "tr"}')""", (str(rid), rid))
        conn.execute(dbm.SCHEMA)   # şema metni değişince bir kez çalışır (idempotent)
        v = conn.execute("SELECT detector, value, title, data FROM lang_votes WHERE record_id = %s", (rid,)).fetchone()
        n = conn.execute("SELECT count(*) AS n FROM ai_judgments WHERE kind = 'lang'").fetchone()["n"]
    assert (v["detector"], v["value"], v["title"], v["data"]["decision"], v["data"]["cat"]) == ("ai:qwen", "tr", "tr", "exclude", "ex_title")
    assert n == 0


def test_prisma_lines_without_ai_suffix():
    assert not [v for v in research.PRISMA_LINES.values() if "YZ" in v]
    assert research.prisma_line("topic", "topic_ai")[1] == "keyword" and research.prisma_line("lang", "language")[2] == "Dil uygun değil"


def test_static_ui(client):
    js = client.get("/language.js").text + client.get("/lang-decide.js").text   # 4.4.10 ortak bileşen
    assert "/api/languages/compare" in js and "/api/languages/filter/parse" in js and "aiCheckNote()" in js and "model beyanı" in js
    assert "/api/languages/list" not in js and "/api/languages/set" not in js
    aj = client.get("/ai-judge.js").text
    assert "function modelRow" in aj and "Önceden taranmadı" in aj
    assert "function builtinPanel" in aj and "/api/languages/votes/run" in aj
    st = client.get("/ai-settings.js").text
    assert "pickMulti" not in st and "lang_builtins" in st
