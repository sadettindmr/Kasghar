"""4.5.1: yapay zekâ kullanımı — Literatür taramasında sohbetle arama (istekten form önerisi; kayıt verisi yok, forma
kullanıcı uygular), Kütüphane'de tam metinden yapılandırılmış özet, işaretli eserlerden veri çıkarımı (CSV) ve rapor
(numaralı kaynaklar; listede olmayan atıf atılır, kaynakta olmayan sayı işaretlenir). Ağ yok: dil modeli sahte."""

from __future__ import annotations

import json
import re

import pytest

import ai
import ai_advisor
import backup
import library_ai as L
from fake_source import article
from helpers import run_search, wait_for


# --- saf kurallar ---------------------------------------------------------------------------------------------------
def test_search_clean():
    g = {"keywords": '(sepsis OR "septic shock") AND (neonat* OR newborn)', "field": "TITLE", "from_year": 2024,
         "to_year": 2016, "sources": ["PubMed", "unknown-db", "pubmed"], "tag": "Neonatal Sepsis Review!", "note": "ok"}
    s = L.search_clean(g, ["pubmed", "crossref"], 500)
    assert s["field"] == "title" and (s["from_year"], s["to_year"]) == (2016, 2024)     # ters yıllar düzelir
    assert s["sources"] == ["pubmed"] and "unknown-db" in s["warnings"][0]
    assert s["tag"] == "neonatal-sepsis-review"
    bad = L.search_clean({"keywords": "(sepsis AND child"}, ["pubmed"], 500)
    assert bad["field"] == "title_abstract" and bad["sources"] == [] and "parantez" in bad["warnings"][0]
    with pytest.raises(L.InputError):
        L.search_clean({"keywords": " "}, [], 500)
    with pytest.raises(L.InputError):
        L.search_clean(None, [], 500)


def test_summary_finalize_and_report_checks():
    src = ["We enrolled 120 adult patients; the AUC was 0.81."]
    g = {"one_line": "x", "sections": {"aim": {"text": "120 hasta", "quote": "We enrolled 120 adult patients"},
                                       "results": {"text": "AUC 0.92", "quote": "the AUC was 0.81"},
                                       "methods": {"text": "Random forest", "quote": "a random forest"},
                                       "limitations": {"text": "not reported", "quote": None}}}
    s = {x["key"]: x for x in L.summary_finalize(g, src)["sections"]}
    assert s["aim"]["quote_ok"] and s["aim"]["flags"] == []
    assert s["results"]["flags"] == ["number"] and s["methods"]["flags"] == ["quote"]
    assert s["limitations"]["text"] is None and s["design"]["text"] is None
    refs = [{"title": "A", "authors": "X; Y; Z; W", "year": 2020, "doi": "10.1/a"}, {"title": "B", "year": 2021}]
    r = L.report_finalize("<think>…</think>\n# Rapor\n\nAUC 0.81 [1]; uydurma [3]. Ayrıca 555 hasta [1, 9].",
                          refs, ["[1] AUC 0.81"])
    assert r["text"].startswith("# Rapor") and "[3]" not in r["text"] and "[1]" in r["text"]
    assert any("3" in i and "atıf" in i for i in r["issues"]) and any("555" in i for i in r["issues"])
    assert any("atıf almayan" in i and "2" in i for i in r["issues"])
    assert r["references"][0] == "[1] X, Y, Z et al. (2020) A. https://doi.org/10.1/a"


def test_registrations():
    for k in ("search_chat", "summary", "lib_extract", "lib_report"):
        assert k in ai.READY and k in ai.TASKS and k in ai_advisor.PROFILES
    assert "library_ai" in backup.TABLE_ORDER and "library_ai" not in backup.DERIVED


# --- sohbetle arama -------------------------------------------------------------------------------------------------
@pytest.fixture
def provider(client, monkeypatch):
    calls = []

    def generate(p, prompt, system=None, max_tokens=512, temperature=0.2, json_mode=False, keep_alive=None, schema=None):
        calls.append({"prompt": prompt, "system": system or ""})
        sysm = system or ""
        if "set up a literature search" in sysm:
            out = {"keywords": '(sepsis OR "septic shock") AND newborn', "field": "title_abstract", "from_year": 2021,
                   "to_year": None, "sources": ["fake", "nope"], "tag": None, "note": "Son beş yıl."}
            return {"text": json.dumps(out), "input_tokens": 1, "output_tokens": 1}
        res = []
        for rid, body in re.findall(r"\[id (\d+)\]\n(.*?)(?=\n\[id |\Z)", prompt, re.S):
            a = "120 adult patients" in body
            if "summarize one scientific study" in sysm:
                sec = {"aim": {"text": "Mortalite tahmini", "quote": "We enrolled 120 adult patients" if a else "cohort of 80 patients"},
                       "results": {"text": "AUC 0.81" if a else "28 günlük mortalite",
                                   "quote": "the AUC was 0.81" if a else "the outcome was 28-day mortality"}}
                res.append({"id": int(rid), "one_line": "Bir kohort çalışması.", "sections": sec})
            elif "extract data from one study" in sysm:
                keys = re.findall(r"^- (\w+): ", sysm, re.M)
                ans = {k: {"value": None, "quote": None} for k in keys}
                if "n_participants" in ans:
                    ans["n_participants"] = ({"value": "120", "quote": "We enrolled 120 adult patients"} if a
                                             else {"value": "90", "quote": "cohort of 80 patients"})
                res.append({"id": int(rid), "fields": ans})
        if "evidence report" in sysm:
            assert "[1]" in prompt and "[2]" in prompt and "Mortalite tahmini" in prompt
            return {"text": "# Rapor\n\n## Bulgular\n\nAUC 0.81 [1]; 28 günlük mortalite [2]; uydurma [7]. 555 hasta [1].",
                    "input_tokens": 1, "output_tokens": 1}
        return {"text": json.dumps({"results": res}), "input_tokens": 1, "output_tokens": 1}
    monkeypatch.setattr(ai, "generate", generate)
    monkeypatch.setattr(ai, "unload", lambda p: None)
    view = client.post("/api/ai/providers", json={"values": {"preset": "ollama", "model": "fake-lib"}}).json()
    pid = next(p["id"] for p in view["providers"] if p["model"] == "fake-lib")
    old = view["default"]
    client.put("/api/ai/routing", json={"default": pid, "tasks": {}, "upper": {}})
    yield {"calls": calls, "id": pid}
    client.put("/api/ai/routing", json={"default": old if old != pid else None, "tasks": {}, "upper": {}})
    client.delete(f"/api/ai/providers/{pid}")


def test_search_parse(client, provider):
    r = client.post("/api/multi/ai/parse", json={"text": "son beş yılda yenidoğan sepsisi, sahte kaynakta"})
    assert r.status_code == 200, r.text
    s = r.json()["suggestion"]
    assert s["keywords"].startswith("(sepsis") and s["from_year"] == 2021 and s["sources"] == ["fake"]
    assert any("nope" in w for w in s["warnings"])
    c = provider["calls"][-1]
    assert c["prompt"] == "Request: son beş yılda yenidoğan sepsisi, sahte kaynakta"   # yalnızca istek gönderilir
    assert "- fake:" in c["system"] and "Answer JSON only" in c["system"]
    assert client.post("/api/multi/ai/parse", json={"text": "x"}).status_code == 422


# --- Kütüphane: özet, veri çıkarımı, rapor --------------------------------------------------------------------------
TEXTS = ["Methods. We enrolled 120 adult patients with sepsis; 35 died and the AUC was 0.81. " * 20,
         "Methods. Retrospective cohort of 80 patients; the outcome was 28-day mortality. " * 20]


def _records(client, db, fake):
    fake.reset([article(1), article(2)])
    run_search(client)
    with db.connect() as conn:
        rids = [r["id"] for r in conn.execute(
            "SELECT DISTINCT ON (doi) id FROM records WHERE doi IN ('10.9999/fake.1', '10.9999/fake.2') ORDER BY doi, id")]
        for i, (rid, tx) in enumerate(zip(rids, TEXTS)):
            conn.execute("INSERT INTO fulltexts (record_id, path, kind, origin, text) VALUES (%s, %s, 'txt', 'test', %s)",
                         (rid, f"test/lib-ai-{rid}-{i}.txt", tx))
    return rids


def _wait(client, r):
    assert r.status_code == 200, r.text
    tid = r.json()["task"]["id"]
    return wait_for(lambda: (s := client.get(f"/api/scans/{tid}").json())["state"] != "running" and s)


def test_library_ai_flow(client, db, fake, provider):
    rids = _records(client, db, fake)
    assert client.get("/api/library/ai/summary", params={"record_id": rids[0]}).json()["summary"] is None
    j = _wait(client, client.post("/api/library/ai/summary", json={"record_id": rids[0], "lang": "tr"}))
    assert j["state"] == "done", j
    s = client.get("/api/library/ai/summary", params={"record_id": rids[0]}).json()["summary"]
    sec = {x["key"]: x for x in s["result"]["sections"]}
    assert sec["aim"]["quote_ok"] and sec["results"]["text"] == "AUC 0.81" and s["result"]["fulltext"]
    md = client.get(f"/api/library/ai/results/{s['id']}/md")
    assert md.status_code == 200 and "## Amaç" in md.text and "kontrol edin" in md.text

    fields = [{"label": "Number of participants", "key": "n_participants", "type": "number"}, {"label": "Country"}]
    j = _wait(client, client.post("/api/library/ai/extract", json={"ids": rids + rids[:1], "fields": fields}))
    assert j["state"] == "done", j
    rid = j["result"]["result_id"]
    one = client.get(f"/api/library/ai/results/{rid}").json()
    assert len(one["result"]["works"]) == 2 and not one["result"]["partial"]   # aynı eser bir kez
    vals = {w["record_id"]: {v["field"]: v for v in w["values"]} for w in one["result"]["works"]}
    assert vals[rids[0]]["n_participants"]["value"] == "120" and vals[rids[0]]["n_participants"]["flags"] == []
    assert "number" in vals[rids[1]]["n_participants"]["flags"]                 # 90 alıntıda yok
    csv = client.get(f"/api/library/ai/results/{rid}/csv").text
    assert "Number of participants (alıntı)" in csv and "We enrolled 120 adult patients" in csv
    assert client.get(f"/api/library/ai/results/{rid}/md").status_code == 422

    n_before = len(provider["calls"])
    j = _wait(client, client.post("/api/library/ai/report", json={"ids": rids, "goal": "Bulguları karşılaştır",
                                                                 "lang": "tr", "length": "short"}))
    assert j["state"] == "done", j
    # eser özetleri önbellekten (özet adımında sorulan eser yeniden sorulmaz): 1 özet + 1 rapor isteği
    assert len(provider["calls"]) - n_before == 2
    rep = client.get(f"/api/library/ai/results/{j['result']['result_id']}").json()["result"]
    assert "[7]" not in rep["text"] and "[1]" in rep["text"] and len(rep["references"]) == 2
    assert any("555" in i for i in rep["issues"])
    md = client.get(f"/api/library/ai/results/{j['result']['result_id']}/md").text
    assert "## Kaynaklar" in md and "[2] " in md

    items = client.get("/api/library/ai/results").json()["items"]
    assert [x["kind"] for x in items[:3]] == ["report", "extract", "summary"]
    assert client.delete(f"/api/library/ai/results/{rid}").status_code == 200
    assert client.get(f"/api/library/ai/results/{rid}").status_code == 404
    st = client.get("/api/library/ai/state").json()
    assert st["task"] is None and {t["key"] for t in st["templates"]} == {"charms", "general"}


def test_library_ai_guards(client, db, fake, provider):
    rids = _records(client, db, fake)
    assert client.post("/api/library/ai/report", json={"ids": rids, "goal": "x"}).status_code == 422       # amaç kısa
    assert client.post("/api/library/ai/extract", json={"ids": rids, "fields": [{"label": " "}]}).status_code == 422
    assert client.post("/api/library/ai/extract", json={"ids": [10 ** 12], "fields": [{"label": "A"}]}).status_code == 422
    # bulut sağlayıcıya kayıt verisi onayı yoksa başlamaz
    view = client.post("/api/ai/providers", json={"values": {"preset": "custom", "name": "Bulut", "base_url": "https://x.invalid/v1",
                                                             "model": "c1"}}).json()
    cid = next(p["id"] for p in view["providers"] if p["model"] == "c1")
    client.put("/api/ai/routing", json={"default": provider["id"], "tasks": {"summary": cid}, "upper": {}})
    r = client.post("/api/library/ai/summary", json={"record_id": rids[0]})
    assert r.status_code == 409 and "onayı" in r.json()["detail"]
    client.put("/api/ai/routing", json={"default": provider["id"], "tasks": {}, "upper": {}})
    client.delete(f"/api/ai/providers/{cid}")


def test_static_ui(client):
    multi = client.get("/").text
    assert 'id="aiFill"' in multi and "/api/multi/ai/parse" in multi and "aiCheckNote(" in multi
    assert 'class="multi-main">\n      <details id="aiFill"' in multi             # formun dışında (form olayları tetiklenmez)
    lib = client.get("/library").text
    assert lib.index("/library-ai.js") < lib.index("/records.js")
    js = client.get("/library-ai.js").text
    assert js.count("aiCheckNote(NOTE)") == 3 and "/api/library/ai/summary" in js and "/api/library/ai/report" in js
    rec = client.get("/records.js").text
    assert 'TABS.push(["ai", t("Yapay zekâ")' in rec and "LibraryAI.extractDialog" in rec and "LibraryAI.resultsDialog" in rec
    i18n = client.get("/i18n.js").text
    for key in ("Yapay zekâyla doldur", "Yapay zekâ", "Seçilenlerden veri çıkar… ({})", "Yapay zekâ çıktıları"):
        assert f'"{key}":' in i18n
