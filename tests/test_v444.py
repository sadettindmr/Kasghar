"""4.4.4: z. Makale yazımı (araştırma makalesi, özgün çalışmalar). Seçilen raporlama kılavuzunun (STROBE, TRIPOD+AI,
CONSORT) maddeleri hem çalışma verisi formunun alanları hem Methods / Results alt başlıklarıdır; yöntem ve bulgular
yalnızca çalışma verisinden ve dosyalardan yazılır, bilgilerde olmayan sayılar bölümün sorunlarına yazılır; CSV dosyası
atandığı bölümün sonuna tablo olarak girer. x. Base makaleler artık iki türde. Ağ yok: dil modeli ve gömme sahte."""

from __future__ import annotations

import json
import re

import pytest

import ai
import writing
from fake_source import article
from helpers import run_search, wait_for
from test_v240 import KEYWORDS, QUESTION, TOPIC
from test_v3112 import _fake_embed
from test_v441 import _put


# --- saf kurallar ---------------------------------------------------------------------------------------------------
def test_plans_and_guidelines():
    rv = writing.plan("review")
    assert rv.kind == "review" and "m_search" in rv.keys and rv.tables
    for g in writing.GUIDELINES:
        pl = writing.plan("original", g)
        assert pl.kind == "original" and pl.guideline == g and pl.system == writing.SYSTEM_ORIGINAL
        assert len(set(pl.keys)) == len(pl.keys) and set(pl.order) == set(pl.keys)
        assert pl.order[-1] == "abstract" and pl.order[0].startswith("m_")
        m = [s for s in pl.sections if s["key"].startswith("m_")]
        assert [s["num"] for s in m][:2] == ["2a", "2b"] and all("section" in s["facts"] for s in m)
        fields = [f["key"] for f in writing.study_fields(g)]
        assert fields[0] == "overview" and "key_findings" in fields
        assert all(k in fields for k in pl.keys if k.startswith(("m_", "r_")))
    assert writing.plan("original", "nope").guideline == writing.GUIDELINE_DEFAULT
    sec = writing.plan("original", "strobe").by_key["r_main"]
    p = writing.prompt(sec, {"section:r_main": "OR 2.1 (95% CI 1.4–3.2)"}, "[1] A")
    assert "OR 2.1" in p and "STUDY DATA for this subsection" in p
    assert "write placeholders" in writing.prompt(sec, {}, "")


def test_unsupported_numbers_and_csv():
    facts = ["We included 412 patients; mortality 23.5%.", "AUC 0.81 (95% CI 0.77-0.85)"]
    text = "Of 412 patients [3, 12] (Table 2), 23.5% died; AUC was 0.81 and sensitivity 0.66. {{to be completed: n 99}}"
    assert writing.unsupported_numbers(text, facts) == ["0.66"]
    t = writing.csv_table("Variable;Value\nAge;64.2\nMale;55%\n", "Baseline")
    assert t == {"title": "Baseline", "header": ["Variable", "Value"], "rows": [["Age", "64.2"], ["Male", "55%"]]}
    assert writing.csv_table("a\tb\n1\t2\n", "x")["header"] == ["a", "b"]
    assert writing.csv_table("only header\n", "x") is None


# --- akış -----------------------------------------------------------------------------------------------------------
@pytest.fixture
def fake_writer(client, monkeypatch):
    calls = []

    def generate(p, prompt, system=None, max_tokens=512, temperature=0.2, json_mode=False, keep_alive=None, schema=None):
        sec = re.search(r"Section to write: (\S+)", prompt).group(1)
        calls.append((sec, system))
        return {"text": "Of 412 patients [1], 777 died; see [2, 99].", "input_tokens": 5, "output_tokens": 5}
    monkeypatch.setattr(ai, "generate", generate)
    monkeypatch.setattr(ai, "embed", lambda p, texts, keep_alive=None: _fake_embed(p, texts))
    monkeypatch.setattr(ai, "unload", lambda p: None)
    view = client.post("/api/ai/providers", json={"values": {"preset": "ollama", "model": "fake-writer"}}).json()
    pid_ = next(p["id"] for p in view["providers"] if p["model"] == "fake-writer")
    old = view["default"]
    client.put("/api/ai/routing", json={"default": pid_, "tasks": {}, "upper": {}})
    yield calls
    client.put("/api/ai/routing", json={"default": old if old != pid_ else None, "tasks": {}, "upper": {}})
    client.delete(f"/api/ai/providers/{pid_}")


def _to_writing_original(client, db, fake) -> int:
    """Özgün çalışma: protokol API ile; aramadan tam metne kadarki adımlar test veritabanında tamamlanmış sayılır
    (bu adımların kendi testleri var); referans havuzu, eksik tam metinler, base makaleler, kaynak puanları API ile."""
    pid = client.post("/api/research", json={"name": "Özgün çalışma"}).json()["id"]
    _put(client, pid, "type", {"kind": "original", "design": "retrospective"})
    _put(client, pid, "topic", TOPIC)
    _put(client, pid, "question", QUESTION)
    _put(client, pid, "sources", {"types": ["new"]})
    assert _put(client, pid, "keywords", KEYWORDS).status_code == 200
    with db.connect() as conn:
        for step in ("search", "merge", "enrich_light", "dedup", "relations", "language", "topic_ai", "edit", "fulltext"):
            conn.execute("INSERT INTO research_steps (project_id, step, state, data) VALUES (%s, %s, 'done', '{}')",
                         (pid, step))
    assert client.get(f"/api/research/{pid}").json()["current"] == "refpool"
    fake.reset([article(81, title="Sepsis mortality in a retrospective cohort", year=2020),
                article(82, title="Machine learning for sepsis outcome prediction", year=2022)])
    run_search(client)
    with db.connect() as conn:
        rids = [conn.execute("SELECT id FROM records WHERE doi = %s", (f"10.9999/fake.{n}",)).fetchone()["id"]
                for n in (81, 82)]
        for i, rid in enumerate(rids):
            conn.execute("INSERT INTO fulltexts (record_id, path, kind, origin, text) VALUES (%s, %s, 'txt', 'test', 'x')",
                         (rid, f"test/o{pid}-{i}.txt"))
    assert client.post(f"/api/research/{pid}/refpool", json={"record_ids": rids, "role": "background",
                                                            "origin": "library"}).json()["added"] == 2
    assert _put(client, pid, "refpool", {}).json()["current"] == "ref_fulltext"
    assert _put(client, pid, "ref_fulltext", {}).json()["current"] == "base_articles"
    # x. base makaleler özgün çalışmada da açık (4.4.4)
    assert client.get(f"/api/research/{pid}/base").status_code == 200
    assert _put(client, pid, "base_articles", {}).json()["current"] == "ref_scores"
    sb = f"/api/research/{pid}/refscores"
    assert client.post(f"{sb}/run").status_code == 200
    wait_for(lambda: (client.get(sb).json()["task"] or {}).get("state") not in (None, "running"))
    r = _put(client, pid, "ref_scores", {})
    assert r.json()["current"] == "writing_original", r.text
    return pid


def test_original_article_flow(client, db, fake, fake_writer):
    pid = _to_writing_original(client, db, fake)
    wb = f"/api/research/{pid}/writing"
    v = client.get(wb).json()
    assert v["kind"] == "original" and v["step"] == "writing_original" and set(v["guidelines"]) == set(writing.GUIDELINES)
    assert v["settings"]["study"]["guideline"] == "strobe"
    keys = [x["key"] for x in v["sections"]]
    assert keys == writing.plan("original", "strobe").keys and "r_main" in v["section_titles"]
    # bulgu yoksa yazılmaz; derlemeye özgü uç (çalışma verisi) derlemede yok
    assert client.post(f"{wb}/run", json={"refs": 5}).status_code == 409
    assert client.put(f"{wb}/study", json={"guideline": "strobe", "fields": {"bogus": "x"}}).status_code == 422
    r = client.put(f"{wb}/study", json={"guideline": "strobe", "fields": {
        "overview": "Retrospective cohort of adults with sepsis.", "m_setting": "Single centre, 2019–2022.",
        "r_main": "Among 412 patients, 30-day mortality was 23.5%.", "key_findings": "Lactate predicted mortality."}})
    assert r.status_code == 200 and r.json()["fields"]["r_main"].startswith("Among 412")
    # dosyalar: CSV tablo olur, TXT bilgi; desteklenmeyen tür ve okunamayan tablo reddedilir
    up = client.post(f"{wb}/files", files=[("files", ("baseline.csv", b"Variable,Value\nAge,64\nMale,55%\n", "text/csv")),
                                           ("files", ("stats.txt", b"Cox model HR 1.8 (1.2-2.6)", "text/plain"))])
    assert up.status_code == 200 and up.json()["added"] == 2
    assert client.post(f"{wb}/files", files=[("files", ("x.pdf", b"%PDF", "application/pdf"))]).status_code == 422
    assert client.post(f"{wb}/files", files=[("files", ("bad.csv", b"only\n", "text/csv"))]).status_code == 422
    files = {f["name"]: f for f in client.get(wb).json()["files"]}
    assert files["baseline.csv"]["kind"] == "table" and files["stats.txt"]["kind"] == "text"
    assert client.put(f"{wb}/files/{files['baseline.csv']['id']}", json={"section": "nope"}).status_code == 422
    assert client.put(f"{wb}/files/{files['baseline.csv']['id']}",
                      json={"title": "Baseline characteristics", "section": "r_descriptive"}).status_code == 200
    client.put(f"{wb}/files/{files['stats.txt']['id']}", json={"section": "r_main"})

    assert client.post(f"{wb}/run", json={"refs": 5, "style": "vancouver"}).status_code == 200
    wait_for(lambda: (client.get(wb).json()["task"] or {}).get("state") not in (None, "running"))
    v = client.get(wb).json()
    assert all(x["text"] for x in v["sections"]), v["task"]
    assert all(s == writing.SYSTEM_ORIGINAL for _, s in fake_writer)
    assert fake_writer[0][0] == "2a." and fake_writer[-1][0] == "0."
    sec = {x["key"]: x for x in v["sections"]}
    # 412 çalışma verisinde var, 777 yok: yöntem / bulgu bölümlerinde uyarı; giriş denetlenmez; özette atıf yok
    assert any("777" in i and "412" not in i for i in sec["r_main"]["issues"])
    assert not any("777" in i for i in sec["introduction"]["issues"])
    assert "[" not in sec["abstract"]["text"] and "99" not in sec["r_main"]["text"]
    # dışa aktarma: CSV atandığı bölümün sonunda "Table 1."
    md = client.get(f"{wb}/export", params={"format": "md"}).text
    assert "Table 1. Baseline characteristics" in md and md.index("Table 1.") > md.index("Descriptive Data")
    assert md.index("Table 1.") < md.index("Outcome Data") and "6. References" in md
    dx = client.get(f"{wb}/export", params={"format": "docx"})
    assert dx.status_code == 200 and dx.content[:2] == b"PK"

    # kılavuz değişince eski alt başlıklar gider; onaylı alt başlık varken değiştirilemez
    assert client.put(f"{wb}/m_setting", json={"status": "approved"}).status_code == 200
    body = {"guideline": "tripod_ai", "fields": {"r_main": "x"}}
    assert client.put(f"{wb}/study", json=body).status_code == 422               # r_main TRIPOD+AI'da yok
    body = {"guideline": "tripod_ai", "fields": {"r_performance": "AUC 0.81"}}
    assert client.put(f"{wb}/study", json=body).status_code == 409
    client.put(f"{wb}/m_setting", json={"status": "draft"})
    assert client.put(f"{wb}/study", json=body).status_code == 200
    v = client.get(wb).json()
    assert [x["key"] for x in v["sections"]] == writing.plan("original", "tripod_ai").keys
    assert "m_setting" not in {x["key"] for x in v["sections"]} and not any(f["section"] for f in v["files"])
    with db.connect() as conn:
        assert not conn.execute("SELECT 1 FROM research_writing WHERE project_id = %s AND section = 'm_setting'",
                                (pid,)).fetchone()
    assert client.put(f"{wb}/m_setting", json={"text": "x"}).status_code == 404
    st = {s["key"]: s for s in client.get(f"/api/research/{pid}").json()["steps"]}["writing_original"]
    assert st["data"]["study"]["guideline"] == "tripod_ai" and st["data"]["style"] == "vancouver"
    # dosya silme
    fid = v["files"][0]["id"]
    assert client.delete(f"{wb}/files/{fid}").status_code == 200
    assert client.delete(f"{wb}/files/{fid}").status_code == 404
    assert json.dumps(client.get(wb).json()["files"]).count('"id"') == 1
