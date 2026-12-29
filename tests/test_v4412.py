"""4.4.12: türü güvenilir bilinmeyen eserler için yapay zekâ yayın türü önerisi (eser başına; Admin > Ayarlar > Yayın
türleri ve h. Ön eleme). Uygulanan tür eserin türü olarak elle düzeltme kaydıyla yazılır, eser adaylardan çıkar ve
ön elemede güvenilir tür sayılır. Gerçek model çağrılmaz (ai.generate sahte)."""

from __future__ import annotations

import json
import re

import pytest

import ai
import ai_judge
import ai_layer
import api_ai_judge
import pubtypes
from fake_source import article
from helpers import run_search, wait_for
from test_v314 import _research

ANSWERS: dict = {}   # başlıktaki numara → karar


def test_spec_and_prompt():
    sp = ai_judge.spec("pubtype")
    assert sp.task == "pubtype" and "pubtype" in ai.TASKS and "pubtype" in ai.READY
    got, _ = ai_layer.parse(sp, '{"results": [{"id": "7", "decision": "editorial", "confidence": 0.9}, '
                                '{"id": "8", "decision": "poem"}]}', ["7", "8"])
    assert set(got) == {"7"}                                                  # şema dışı karar düşer
    n = ai_judge.normalize("pubtype", got["7"])
    assert (n["decision"], n["value"]) == ("editorial", pubtypes.FORMATS["editorial"][0])
    assert "preprint" not in ai_judge.PUBTYPE_FORMATS and "letter" in ai_judge.PUBTYPE_FORMATS
    text = ai_judge.item_text("pubtype", {"title": "Editorial", "container": "J", "pages": "1-2",
                                          "source_types": "crossref: journal-article"}, 400)
    assert "Database types: crossref: journal-article" in text and "pp. 1-2" in text and "Abstract: (none)" in text
    assert "unsure" in sp.full_system() and "letter:" in sp.full_system()
    f = ai_judge.finalize("pubtype", {"abstract": "x" * 100}, None)
    assert f["decision"] == "unsure" and f["data"]["basis"] == "title_abstract"


@pytest.fixture
def fake_ai(client, monkeypatch):
    def generate(p, prompt, system=None, max_tokens=512, temperature=0.2, json_mode=False, keep_alive=None, schema=None):
        ids = re.findall(r"\[id ([^\]]+)\]", prompt)
        nums = [int(x) for x in re.findall(r"Distinct study number (\d+)", prompt, re.I)]
        res = [{"id": i, "decision": ANSWERS.get(n, "unsure"), "confidence": 0.95, "rationale": "title"}
               for i, n in zip(ids, nums)]
        return {"text": json.dumps({"results": res}), "input_tokens": 1, "output_tokens": 1}
    monkeypatch.setattr(ai, "generate", generate)
    monkeypatch.setattr(ai, "unload", lambda p: None)
    view = client.post("/api/ai/providers", json={"values": {"preset": "ollama", "model": "type-model"}}).json()
    pid = next(p["id"] for p in view["providers"] if p["model"] == "type-model")
    old = view["default"]
    client.put("/api/ai/routing", json={"default": pid, "tasks": {}})
    yield
    client.delete(f"/api/ai/providers/{pid}")
    if old and old != pid:
        client.put("/api/ai/routing", json={"default": old, "tasks": {}})


def _status(client, **q):
    return client.get("/api/ai/judge/pubtype/status", params=q).json()


def test_pubtype_suggest_and_apply(client, db, fake, fake_ai):
    ANSWERS.clear()
    ANSWERS.update({1: "editorial", 2: "letter", 3: "journal_article"})
    fake.reset([article(i) for i in range(1, 6)])
    pid = _research(client, db, None)
    with db.connect() as conn:
        works = {int(r["doi"].rsplit(".", 1)[1]): r["work_id"] for r in conn.execute("SELECT doi, work_id FROM records")}
        conn.execute("UPDATE records SET format_reliable = false")
        # 4 güvenilir türlü (aday değil); 5 havuzdan dışlanmış (araştırmada aday değil, kütüphanede aday)
        conn.execute("UPDATE records SET format_reliable = true WHERE work_id = %s", (works[4],))
        conn.execute("""INSERT INTO research_decisions (project_id, record_id, stage, decision, reason)
                        SELECT %s, id, 'auto', 'exclude', 'year' FROM records WHERE work_id = %s""", (pid, works[5]))
    api_ai_judge._pubtype_cache.clear()
    with db.connect() as conn:
        lib = api_ai_judge.candidates(conn, "pubtype")
        res = api_ai_judge.candidates(conn, "pubtype", pid)
    assert str(works[4]) not in lib and str(works[5]) in lib
    assert sorted(res) == sorted(str(works[n]) for n in (1, 2, 3))
    st = _status(client, research_id=pid)
    assert st["candidates"] == 3 and st["pending"] == 3 and st["cats"]["editorial"] == pubtypes.FORMATS["editorial"][0]
    r = client.post("/api/ai/judge/pubtype", json={"research_id": pid})
    assert r.status_code == 200, r.text
    wait_for(lambda: (_status(client, research_id=pid)["task"] or {}).get("state") not in (None, "running"))
    st = _status(client, research_id=pid)
    assert st["suggested"] == 3 and set(st["matrix"]) == {"editorial", "letter", "journal_article"}
    recs = client.get("/api/ai/judge/pubtype/records", params={"cat": "editorial", "research_id": pid}).json()
    assert recs["total"] == 1 and recs["items"][0]["records"][0]["title"].lower().startswith("distinct study number 1 ")
    # toplu uygulama: yalnızca editöryal önerisi
    r = client.post("/api/ai/judge/pubtype/apply", json={"decision": "editorial", "research_id": pid}).json()
    assert r["changed"] == 1
    with db.connect() as conn:
        e = conn.execute("""SELECT e.value #>> '{}' AS v, e.source_value #>> '{}' AS s FROM record_edits e
                            JOIN records x ON x.id = e.record_id WHERE x.work_id = %s AND e.field = 'type_label'""",
                         (works[1],)).fetchone()
    assert e["v"] == pubtypes.FORMATS["editorial"][0] and e["s"] == pubtypes.FORMATS["journal_article"][0]
    st = _status(client, research_id=pid)
    assert st["candidates"] == 2 and "editorial" not in st["matrix"]
    # tek öğe
    r = client.post("/api/ai/judge/pubtype/apply", json={"keys": [str(works[2])], "research_id": pid}).json()
    assert r["changed"] == 1
    # h. ön elemede elle düzeltilen tür güvenilir sayılır: editöryal hariç tutulunca 1 dışlanır
    q = {"question": "?", "population": "P", "outcome": "O", "formats_exclude": ["editorial"]}
    client.put(f"/api/research/{pid}/steps/question", json={"data": q, "complete": True})
    pv = client.post(f"/api/research/{pid}/screen/preview", json={"criteria": {}}).json()
    assert pv["reasons"].get("format") == 1


def test_types_uncertain_summary(client, db, fake):
    fake.reset([article(1), article(2), article(3, type="other")])
    run_search(client)
    with db.connect() as conn:
        conn.execute("UPDATE records SET format_reliable = false")
        conn.execute("UPDATE records SET format_reliable = true WHERE doi = '10.9999/fake.2'")
    api_ai_judge._pubtype_cache.clear()
    d = client.get("/api/types/uncertain").json()
    assert d["works"] == 2 and sum(r["works"] for r in d["by_type"]) == 2
    assert client.get("/api/types/uncertain").json() == d                    # önbellekten aynı
