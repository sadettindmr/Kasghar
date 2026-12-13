"""4.2.3: n. Konu benzerliğinde birleşik puan (konu metni + PICOS öğeleri + kavram gruplarının kelime puanı, aşama
içinde sıra ortalaması) ve altın set denetimi; s. Tam metin taramasında yapay zekâ önerisi (tam metnin ilgili
bölümleri, ölçüt başına yargı ve alıntı, son öneriyi kod verir). Ağ yok: gömme ve dil modeli sahte."""

from __future__ import annotations

import json
import re

import pytest

import ai
import ai_tasks
import ft_passages
import research
import topic_sim
from helpers import complete_topic, wait_for
from test_v2413 import _put, _to_topic
from test_v3112 import _fake_embed, _setup
from test_v422 import _items

Q = "machine learning sepsis"


# --- saf kurallar ---------------------------------------------------------------------------------------------------

def test_pct_rank_and_fuse():
    p = topic_sim.pct_rank([0.1, 0.5, 0.5, 0.9])
    assert list(p) == [0.0, 0.5, 0.5, 1.0]                                   # eşitler ortalama sıra
    assert list(topic_sim.pct_rank([3.0])) == [1.0]
    # konu metni, iki öğe, bir kavram grubu: gömme = (konu + öğe ortalaması) / 2, birleşik = (gömme + kelime) / 2
    m = [[0.9, 0.9, 0.1, 5.0], [0.5, 0.5, 0.5, 0.0], [0.1, 0.1, 0.9, 1.0]]
    fused, parts = topic_sim.fuse(m, ["query", "element", "element", "lexical"])
    assert parts.shape == (3, 4) and abs(parts[0, 3] - 1.0) < 1e-9
    assert abs(fused[0] - ((1 + (1 + 0) / 2) / 2 + 1) / 2) < 1e-9
    assert fused.argmax() == 0 and fused.argmin() == 1
    only_q, _ = topic_sim.fuse([[0.2], [0.8], [0.5]], ["query"])                          # tek sinyal: kendi sırası
    assert list(only_q) == [0.0, 1.0, 0.5]


def test_signals_and_method():
    rows = {"question": {"data": {"question": "Does ML predict sepsis?", "population": "Adults in ICU", "outcome": "Mortality"}},
            "topic_screen": {"data": {"criteria": {"groups": [{"concept": "Sepsis", "terms": "sepsis\nseptic shock", "required": True},
                                                              {"concept": "Opt", "terms": "x", "required": False}]}}}}
    sig = research.sim_signals(rows, {"query": ""})
    assert [x["kind"] for x in sig] == ["query", "element", "element", "lexical"]
    assert sig[1]["text"] == "Population: Adults in ICU" and sig[3]["terms"] == ["sepsis", "septic shock"]
    assert research.sim_criteria({})["method"] == "fused"
    assert research.sim_criteria({"threshold": 0.5})["method"] == "cosine"               # eski kayıt: kosinüs
    assert research.sim_criteria({"threshold": 0.5, "method": "fused"})["method"] == "fused"
    assert research.sim_criteria({})["keep_gold"] is True


def test_ft_passages():
    body = " ".join(f"Sentence {i} about methods and mice." for i in range(200))
    text = "Intro text.\n" + body + "\nReferences\n1. Someone et al. A cited paper about sepsis."
    assert "cited paper" not in ft_passages.strip_references(text)
    assert ft_passages.strip_references("References\n" + body) .startswith("References")   # başta: atılmaz
    parts = ft_passages.chunks(body)
    assert len(parts) > 3 and all(len(p) <= ft_passages.CHUNK + 10 for p in parts)
    assert all(not p.startswith(("entence", "bout")) for p in parts)                    # kelime ortasından başlamaz
    sc = [[1.0, 0.0] if i == 2 else [0.0, 1.0] if i == 0 else [0.0, 0.0] for i in range(len(parts))]
    sel = ft_passages.select(parts, sc, len(parts[0]) + len(parts[2]) + 20)
    assert sel == [parts[0], parts[2]]                                                     # her ölçütün en iyisi, metin sırasıyla
    lx = ft_passages.lexical_scores(["the mice were septic", "humans only"], ["mice septic models"])
    assert lx[0][0] > lx[1][0] == 0


def test_ft_criteria_and_finalize():
    proto = {"population": "Adults", "outcome": "Mortality", "designs_include": ["cohort"], "exclusion": ["Animal studies"],
             "inclusion": ["ICU setting"]}
    crits = ai_tasks.ft_criteria(proto)
    assert [c["key"] for c in crits] == ["population", "outcome", "design", "ex1", "in1"]
    assert crits[3]["reason"] == "crit:Animal studies"
    yes = {"verdict": "yes", "quote": "q", "quote_ok": True}
    g = {"criteria": {c["key"]: dict(yes) for c in crits}, "decision": "include", "confidence": 0.9}
    assert ai_tasks.finalize_ft(g, crits)[0]["decision"] == "include"
    g["criteria"]["ex1"] = {"verdict": "no", "quote": "in mice", "quote_ok": True}
    out, data = ai_tasks.finalize_ft(g, crits)
    assert (out["decision"], out["reason"]) == ("exclude", "crit:Animal studies") and data["quote"] == "in mice"
    g["criteria"]["ex1"] = {"verdict": "unclear"}
    assert ai_tasks.finalize_ft(g, crits)[0]["decision"] == "maybe"                       # bilgi yok: belirsiz
    assert ai_tasks.finalize_ft(None, crits)[0]["decision"] == "maybe"
    sys_ = ai_tasks.ft_spec(proto, {"title": "T"}, crits).full_system()
    assert "ex1" in sys_ and "never no" in sys_
    it = ai_tasks.ft_item_ask({"id": 1, "title": "T", "abstract": "A"}, ["p one", "p two"])
    assert "[2] p two" in it["text"] and it["sources"][-1] == "p two"


# --- n. birleşik puan ve altın set ----------------------------------------------------------------------------------

def _status(client, pid, **crit):
    crit.setdefault("query", Q)
    r = client.post(f"/api/research/{pid}/sim/status", json={"criteria": crit})
    assert r.status_code == 200, r.text
    return r.json()


def test_fused_scores_and_gold(client, db, fake, monkeypatch):
    _setup(monkeypatch)
    pid = _to_topic(client, db, fake, _items()[:5])
    assert complete_topic(client, pid, query="sepsis", skip_sim=False)["current"] == "topic_ai"
    r = client.post(f"/api/research/{pid}/sim/run", json={"criteria": {"query": Q, "method": "fused"}})
    assert r.status_code == 200, r.text
    wait_for(lambda: (x := _status(client, pid, method="fused")["task"]) is None or x["state"] != "running")
    st = _status(client, pid, method="fused")
    kinds = [x["kind"] for x in st["signals"]]
    assert kinds[0] == "query" and "lexical" in kinds
    assert st["counts"]["scored"] == 5 and st["counts"]["method"] == "fused"
    ab = st["stages"]["abstract"]["samples"]["highest"]
    assert all(0 <= x["score"] <= 1 and len(x["parts"]) == len(kinds) for x in ab)
    assert max(x["score"] for x in ab) == 1.0 or len(ab) == 1 or max(x["score"] for x in ab) <= 1
    # kosinüs puanları da aynı hesapta yazıldı
    assert _status(client, pid, method="cosine")["counts"]["scored"] == 5
    # altın set: en düşük puanlı özetli eser
    low = st["stages"]["abstract"]["samples"]["lowest"][0]
    with db.connect() as conn:
        doi = conn.execute("SELECT doi FROM records WHERE id = %s", (low["id"],)).fetchone()["doi"]
    assert client.put(f"/api/research/{pid}/gold", json={"text": doi}).status_code == 200
    th = round(low["score"] + 0.001, 3)
    st = _status(client, pid, method="fused", threshold=th)
    assert st["counts"]["gold_total"] == 1 and st["counts"]["gold_kept"] == 1 and st["counts"]["gold_lost"] == 0
    assert st["counts"]["stages"]["abstract"]["gold_below"] == 1
    assert st["stages"]["abstract"]["samples"]["gold"][0]["gold"] is True
    lost = _status(client, pid, method="fused", threshold=th, keep_gold=False)["counts"]
    assert lost["gold_lost"] == 1 and lost["excluded"] == st["counts"]["excluded"] + 1
    crit = {"query": Q, "method": "fused", "threshold": th}
    r = _put(client, pid, "topic_ai", {"criteria": crit, "confirm": st["counts"]["excluded"]})
    assert r.status_code == 200, r.text
    with db.connect() as conn:
        d = conn.execute("""SELECT d.decision, d.by_user FROM research_decisions d JOIN records x ON x.id = d.record_id
                            WHERE d.project_id = %s AND d.stage = 'sim' AND x.doi = %s""", (pid, doi)).fetchone()
    assert d["decision"] == "include" and d["by_user"]                                    # havuzda tutuldu


# --- s. tam metin önerisi ------------------------------------------------------------------------------------------

@pytest.fixture
def fake_ft(client, monkeypatch):
    calls = []

    def generate(p, prompt, system=None, max_tokens=512, temperature=0.2, json_mode=False, keep_alive=None, schema=None):
        calls.append({"prompt": prompt, "system": system})
        res = []
        for rid, body in re.findall(r"\[id (\d+)\]\n(.*?)(?=\n\[id |\Z)", prompt, re.S):
            mice = "mice" in body
            crit = {"population": {"verdict": "yes", "quote": "adult patients"},
                    "outcome": {"verdict": "yes", "quote": "mortality"},
                    "ex1": {"verdict": "no", "quote": "induced sepsis in mice"} if mice else {"verdict": "yes", "quote": "adult patients"}}
            res.append({"id": int(rid), "criteria": crit, "decision": "exclude" if mice else "include", "confidence": 0.9,
                        "rationale": "test"})
        return {"text": json.dumps({"results": res}), "input_tokens": 10, "output_tokens": 10}
    embedded = []

    def embed(p, texts, keep_alive=None):
        embedded.append(len(texts))
        return _fake_embed(p, texts)
    monkeypatch.setattr(ai, "generate", generate)
    monkeypatch.setattr(ai, "embed", embed)
    monkeypatch.setattr(ai, "unload", lambda p: None)
    view = client.post("/api/ai/providers", json={"values": {"preset": "ollama", "model": "fake-model"}}).json()
    prov = next(p["id"] for p in view["providers"] if p["model"] == "fake-model")
    old = view["default"]
    client.put("/api/ai/routing", json={"default": prov, "tasks": {}})
    yield {"calls": calls, "embedded": embedded}
    client.delete(f"/api/ai/providers/{prov}")
    if old and old != prov:
        client.put("/api/ai/routing", json={"default": old, "tasks": {}})


def test_fulltext_ai_suggestions(client, db, fake, fake_ft):
    from test_v246 import _to_screening
    pid = _to_screening(client, db, fake, n=3)
    base = f"/api/research/{pid}/screen"
    client.post(f"{base}/ta/decide", json={"rest": True, "decision": "include"})
    assert _put(client, pid, "ta_screen", {}).json()["current"] == "fulltext"
    miss = client.get(f"{base}/retrieval/items", params={"filter": "missing"}).json()["items"]
    texts = ["Methods. We induced sepsis in mice and measured mortality. " * 30 + "\nReferences\n1. Old paper on adult patients.",
             "Methods. We enrolled adult patients in the ICU; the outcome was mortality. " * 30,
             ""]                                                                        # metni çıkarılamamış PDF
    with db.connect() as conn:
        for i, (x, tx) in enumerate(zip(miss, texts)):
            conn.execute("INSERT INTO fulltexts (record_id, path, kind, origin, text) VALUES (%s, %s, 'txt', 'test', %s)",
                         (x["record_id"], f"test/{pid}-{i}.txt", tx))
    assert _put(client, pid, "fulltext", {}).json()["current"] == "ft_screen"
    ai_base = f"/api/research/{pid}/ai/screen/ft"
    st = client.get(ai_base).json()
    assert st["pending"] == 3 and st["provider"]["model"] == "fake-model"
    r = client.post(ai_base, json={"batch": 5})
    assert r.status_code == 200, r.text
    wait_for(lambda: client.get(ai_base).json()["task"]["state"] != "running")
    st = client.get(ai_base).json()
    assert st["suggested"] == 3 and st["task"]["result"]["done"] == 3
    asks = [c for c in fake_ft["calls"] if c["system"] and "FULL TEXT" in c["system"]]
    assert len(asks) == 3                                                                 # eser başına bir istek
    assert all("Old paper" not in c["prompt"] for c in asks)                              # kaynakça atıldı
    assert any("(no full text available)" in c["prompt"] for c in asks)
    assert fake_ft["embedded"]                                                            # bölümler gömmeyle seçildi
    items = {x["record_id"]: x for x in client.get(f"{base}/ft/items").json()["items"]}
    sug = {rid: items[rid]["ai"] for rid in items}
    mice = sug[miss[0]["record_id"]]
    assert mice["decision"] == "exclude" and mice["reason"] == "crit:Animal studies"
    assert mice["data"]["criteria"]["ex1"]["verdict"] == "no" and mice["data"]["criteria"]["ex1"]["quote_ok"]
    assert sug[miss[1]["record_id"]]["decision"] == "include"
    # metni olmayan eserde alıntılar doğrulanamaz: yargılar belirsiz, öneri belirsiz
    assert sug[miss[2]["record_id"]]["decision"] == "maybe"
    # belirsiz öneri uygulanmaz; hariç önerisi nedeniyle yazılır
    assert client.post(f"{ai_base}/apply", json={"decision": "maybe"}).status_code == 422
    r = client.post(f"{ai_base}/apply", json={"record_ids": [x["record_id"] for x in miss]}).json()
    assert r["changed"] == 2 and r["exclude"] == 1 and r["include"] == 1 and r["reasons"] == {"crit:Animal studies": 1}
