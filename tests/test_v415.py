"""4.1.5: Faz 4 ikinci bölüm. j. Bilgisiz eserlerin gömme benzerliğiyle sıralanması (en benzer dilim yapay zekâ
bandına), kaçak denetimi örnekleminde büyük modelin ikinci görüşü ve kaçan eserlerden terim önerisi. Ağ yok: gömme ve
dil modeli sahte."""

from __future__ import annotations

import json
import re

import pytest

import ai
import ai_tasks
import api_ai
import research
from fake_source import article
from helpers import build_topic_index, pass_filter, wait_for
from test_v414 import GROUPS, _put, _to_filter

WORDS = ["machine", "learning", "sepsis", "neural", "septic", "bridge", "steel", "fluid"]


def test_sparse_rules():
    assert research.sparse_cut([], 20) is None
    assert research.sparse_cut([0.1, 0.9, 0.5, 0.7], 50) == 0.7          # en benzer yarı: 0.9, 0.7
    assert research.sparse_cut([0.1, 0.9, 0.5], 1) == 0.9                  # en az bir eser
    c = research.keyword_criteria({"groups": GROUPS, "sparse_rank": True, "sparse_top": 30})
    assert c["sparse_rank"] and c["sparse_top"] == 30
    c = research.keyword_criteria({"groups": GROUPS, "sparse_rank": True, "keep_sparse": True})
    assert not c["sparse_rank"] and c["keep_sparse"]                       # havuzda bırak önce gelir
    with pytest.raises(research.StepError):
        research.keyword_criteria({"groups": GROUPS, "sparse_top": 0})


def test_leak_terms_must_appear_in_missed_works():
    recs = [{"title": "Deep neural networks predict septic shock", "abstract": "A deep learning model."}]
    text = json.dumps({"groups": [{"group": 1, "terms": ["septic shock", "septic*", "sepsis", "made up"]},
                                  {"group": 2, "terms": ["neural network*", "deep learning"]},
                                  {"group": 9, "terms": ["x"]}], "advice": "a"})
    out = ai_tasks.parse_leak_terms(text, GROUPS, recs)
    assert out["groups"] == [{"i": 0, "concept": "Sepsis", "terms": ["septic shock", "septic*"]},
                             {"i": 1, "concept": "AI", "terms": ["neural network*", "deep learning"]}]
    assert out["dropped"] == ["made up"]                                   # "sepsis" zaten grupta: atlanır


def _fake_embed(p, texts, keep_alive=None):
    return {"vectors": [[t.lower().count(w) + 0.01 for w in WORDS] for t in texts], "input_tokens": None, "output_tokens": None}


def test_sparse_rank_moves_top_slice_to_ai_band(client, db, fake, monkeypatch):
    monkeypatch.setattr(ai, "embed", _fake_embed)
    prov = {"id": "fake", "name": "Sahte", "kind": "openai", "cloud": False, "base_url": "http://x", "model": "chat",
            "enabled": True, "rpm": None, "rpd": None}
    monkeypatch.setattr(api_ai, "provider", lambda pid=None, task=None: dict(prov))
    items = [article(1, title="Machine learning for sepsis", abstract="Machine learning predicted sepsis."),
             article(2, title="Neural networks for septic patients", abstract="", keywords=[]),   # Bilgisiz, konuya yakın
             article(3, title="Steel bridge corrosion", abstract="", keywords=[]),               # Bilgisiz, uzak
             article(4, title="Fluid bridge models", abstract="", keywords=[])]                  # Bilgisiz, uzak
    pid = _to_filter(client, db, fake, items, question="Machine learning and neural models in sepsis and septic shock")
    pass_filter(client, pid)
    build_topic_index(client, pid)
    crit = {"groups": GROUPS, "sparse_rank": True, "sparse_top": 30}
    assert _put(client, pid, "topic_screen", {"criteria": crit}, complete=False).status_code == 200
    pv = client.post(f"/api/research/{pid}/topic/preview", json={"criteria": crit}).json()["counts"]
    assert pv["rank"]["sparse"] == 3 and pv["rank"]["missing"] == 3 and pv["candidates"] == 3
    r = client.post(f"/api/research/{pid}/topic/leak", json={"criteria": crit})
    assert r.status_code == 422 and "sıralama" in r.text                  # sıralama bitmeden örneklem yok
    r = _put(client, pid, "topic_screen", {"criteria": crit, "confirm": 3})
    assert r.status_code == 422 and "sıralaması eksik" in r.text
    assert client.post(f"/api/research/{pid}/topic/rank").status_code == 200
    wait_for(lambda: client.get(f"/api/research/{pid}/topic").json()["rank_task"] is None)
    pv = client.post(f"/api/research/{pid}/topic/preview", json={"criteria": crit}).json()
    c = pv["counts"]
    assert c["rank"]["missing"] == 0 and c["rank"]["top"] == 1 and c["review"] == {"review_sparse": 1}
    assert c["candidates"] == 2 and c["band_open"] == 1
    with db.connect() as conn:
        top = conn.execute("""SELECT w.title FROM research_kw_scores s JOIN records w ON w.work_id = s.work_id
                              WHERE s.project_id = %s ORDER BY s.score DESC LIMIT 1""", (pid,)).fetchone()["title"]
    assert top.lower().startswith("neural")
    # yapay zekâ bandı: en benzer Bilgisiz eser öneri kuyruğunda
    st = client.get(f"/api/research/{pid}/ai/screen/topic").json()
    assert st["band"] == 1 and st["pending"] == 1
    # yeniden başlatma puanları siler
    r = client.post(f"/api/research/{pid}/restart", json={"step": "topic_screen"})
    assert r.status_code == 200, r.text
    with db.connect() as conn:
        assert conn.execute("SELECT count(*) n FROM research_kw_scores WHERE project_id = %s", (pid,)).fetchone()["n"] == 0


@pytest.fixture
def fake_llm(client, monkeypatch):
    calls = []

    def generate(p, prompt, system=None, max_tokens=512, temperature=0.2, json_mode=False, keep_alive=None, schema=None):
        calls.append({"prompt": prompt, "system": system})
        if "Suggest new free-text terms" in prompt:
            out = {"groups": [{"group": 1, "terms": ["septic shock", "invented term"]},
                              {"group": 2, "terms": ["deep neural network*"]}], "advice": "Add septic."}
        else:   # kaçak denetimi: başlığa göre görüş
            out = {"results": [{"id": int(i), "decision": "relevant" if "septic" in title.lower() else "irrelevant",
                                "confidence": 0.9, "rationale": "r", **({"quote": "septic shock"} if "septic" in title.lower() else {})}
                               for i, title in re.findall(r"\[id (\d+)\]\nTitle: ([^\n]+)", prompt)]}
        return {"text": json.dumps(out), "input_tokens": 10, "output_tokens": 10}
    monkeypatch.setattr(ai, "generate", generate)
    monkeypatch.setattr(ai, "unload", lambda p: None)
    view = client.post("/api/ai/providers", json={"values": {"preset": "ollama", "model": "fake-big"}}).json()
    prov = next(p["id"] for p in view["providers"] if p["model"] == "fake-big")
    old = view["default"]
    client.put("/api/ai/routing", json={"default": prov, "tasks": {}})
    yield calls
    client.delete(f"/api/ai/providers/{prov}")
    if old and old != prov:
        client.put("/api/ai/routing", json={"default": old, "tasks": {}})


def test_leak_second_opinion_and_terms_from_missed_works(client, db, fake, fake_llm):
    items = [article(1, title="Machine learning for sepsis", abstract="Machine learning predicted sepsis."),
             article(2, title="Deep neural network predicts septic shock", abstract="A deep neural network predicted septic shock mortality."),
             article(3, title="Steel bridge corrosion", abstract="Steel bridges corrode in salt water.")]
    pid = _to_filter(client, db, fake, items)
    pass_filter(client, pid)
    build_topic_index(client, pid)
    crit = {"groups": GROUPS}
    _put(client, pid, "topic_screen", {"criteria": crit}, complete=False)
    lk = client.post(f"/api/research/{pid}/topic/leak", json={"criteria": crit}).json()
    assert lk["n"] == 2 and lk["ai_n"] == 0
    base = f"/api/research/{pid}/ai/screen/leak"
    st = client.get(base).json()
    assert st["pending"] == 2 and st["provider"]["model"] == "fake-big"
    assert client.post(base, json={"batch": 1}).status_code == 200
    wait_for(lambda: client.get(base).json()["task"]["state"] != "running")
    assert client.get(base).json()["pending"] == 0
    system = next(c["system"] for c in fake_llm if c["system"] and "double-check" in c["system"])
    assert "wrongly excluded" in system
    lk = client.get(f"/api/research/{pid}/topic/leak").json()
    by = {x["title"].lower()[:4]: x for x in lk["items"]}
    assert by["deep"]["ai"]["decision"] == "include" and by["stee"]["ai"]["decision"] == "exclude"
    # görüş karar değildir: uygulanmaz; işaretle çelişen vurgulanır
    assert client.post(f"{base}/apply", json={"decision": "exclude"}).status_code == 422
    client.post(f"/api/research/{pid}/topic/leak/label", json={"record_id": by["deep"]["id"], "label": "irrelevant"})
    lk = client.get(f"/api/research/{pid}/topic/leak").json()
    assert lk["disagree"] == 1 and client.get(base).json()["disagree"] == 1
    # terim önerisi yalnızca ilgili işaretlenen kaçan eser varsa; önerilen terim o eserin metninde geçmeli
    assert client.post(f"/api/research/{pid}/topic/leak/terms", json={"groups": GROUPS}).status_code == 422
    client.post(f"/api/research/{pid}/topic/leak/label", json={"record_id": by["deep"]["id"], "label": "relevant"})
    r = client.post(f"/api/research/{pid}/topic/leak/terms", json={"groups": GROUPS})
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["records"] == 1 and out["dropped"] == ["invented term"]
    assert [(g["i"], g["terms"]) for g in out["groups"]] == [(0, ["septic shock"]), (1, ["deep neural network*"])]
    with db.connect() as conn:
        ev = conn.execute("SELECT action FROM research_events WHERE project_id = %s ORDER BY id", (pid,)).fetchall()
        pv = conn.execute("SELECT DISTINCT prompt_version FROM research_ai_suggestions WHERE project_id = %s AND stage = 'leak'",
                          (pid,)).fetchall()
    assert {"leak_sample", "ai_suggest", "ai_leak_terms"} <= {e["action"] for e in ev}
    assert [x["prompt_version"] for x in pv] == ["4.1.5"]
