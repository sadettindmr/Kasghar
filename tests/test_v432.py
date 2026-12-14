"""4.3.2 (v4 Faz 6, B9 / B10): n. Konu benzerliğinde eşik bandına yapay zekâ önerisi (PICOS öğeleri ve çalışma tipi,
ölçüt başına alıntı), doğrulama örneklemi ve sınıflandırıcı, kontrol noktası B, PRISMA'da "Konu uygun değil" /
"Çalışma tipi uygun değil" satırları, o. adımında havuzun dondurulmuş son hâli (sürüm). Ağ yok: gömme ve dil modeli
sahte."""

from __future__ import annotations

import json
import re

import pytest

import ai
import ai_tasks
import research
import sim_calib
from helpers import complete_topic, wait_for
from test_v2413 import _put, _to_topic
from test_v3112 import _fake_embed
from test_v422 import _items

Q = "machine learning sepsis"


# --- saf kurallar ---------------------------------------------------------------------------------------------------

def test_draw_is_stratified_with_weights():
    pool = [(w, 1000 + w, w / 100, w > 80) for w in range(1, 101)]          # 80 özetli, 20 yalnızca başlık
    s = sim_calib.draw(pool, 30, seed=1)
    assert len(s) == 30 and len({x["rid"] for x in s}) == 30
    strata = {x["stratum"] for x in s}
    assert {k.split(":")[0] for k in strata} == {"abstract", "title"} and len(strata) == 10
    # ağırlık = katmandaki eser / örneklemdeki eser: toplam havuzu verir
    assert abs(sum(x["weight"] for x in s) - 100) < 0.01
    assert len(sim_calib.draw(pool[:3], 50, seed=1)) == 3                      # havuzdan büyük istenirse hepsi
    assert sim_calib.draw([], 10) == []


def test_evaluate_recall_and_suggested_threshold():
    items = [{"score": s, "rel": r, "weight": 1.0, "stratum": "a"} for s, r in
             [(0.9, True), (0.8, True), (0.7, True), (0.6, True), (0.2, True), (0.5, False), (0.1, False)]]
    e = sim_calib.evaluate(items, 0.65, 0.8)
    assert e["relevant"] == 5 and e["recall"] == 0.6 and e["lost"] == 2
    assert e["suggested"] == 0.6                                              # 4 / 5 = %80 en yüksek eşik
    assert e["ci"] and e["ci"][0] <= 0.6 <= e["ci"][1]
    assert sim_calib.evaluate(items, None, 0.95)["suggested"] == 0.2
    assert sim_calib.evaluate([{"score": 0.1, "rel": False, "weight": 1, "stratum": "a"}], 0.5, 0.95)["recall"] is None


def test_classifier_train_and_predict():
    import random
    rng = random.Random(3)
    rows = []
    for i in range(60):
        rel = i % 2 == 0
        parts = [rng.random() * 0.5 + (0.5 if rel else 0), rng.random()]           # 1. sinyal ayırıyor, 2. gürültü
        rows.append((sim_calib.features(parts, False), rel, "sample"))
    res = sim_calib.train(rows)
    assert res["n_pos"] == 30 and res["auc_cv"] >= 0.9 and res["coef"][1] > res["coef"][2]
    assert sim_calib.predict(res["coef"], sim_calib.features([0.95, 0.5], False)) > 0.5 > sim_calib.predict(
        res["coef"], sim_calib.features([0.05, 0.5], False))
    assert "error" in sim_calib.train(rows[:6])                               # az işaret
    assert sim_calib.auc([0.9, 0.1], [True, False]) == 1.0 and sim_calib.auc([0.5], [True]) is None


def test_sim_criteria_finalize_and_prisma_lines():
    proto = {"population": "Adults", "outcome": "Mortality", "designs_include": ["cohort"], "exclusion": ["Animal studies"]}
    crits = ai_tasks.sim_criteria(proto)
    assert [c["key"] for c in crits] == ["population", "outcome", "design"]   # hariç tutma ölçütleri sorulmaz
    yes = {"verdict": "yes", "quote": "q", "quote_ok": True}
    g = {"criteria": {c["key"]: dict(yes) for c in crits}, "decision": "include", "confidence": 0.9}
    assert ai_tasks.finalize_sim(g, crits)[0]["decision"] == "include"
    g["criteria"]["design"] = {"verdict": "no", "quote": "case report", "quote_ok": True}
    assert ai_tasks.finalize_sim(g, crits)[0]["reason"] == "sim_ai_design"
    g["criteria"]["population"] = {"verdict": "no", "quote": "children", "quote_ok": True}
    out, data = ai_tasks.finalize_sim(g, crits)
    assert out["reason"] == "sim_ai_topic" and data["quote"] == "children"     # konu önce
    assert ai_tasks.finalize_sim(None, crits)[0]["decision"] == "maybe"
    assert research.prisma_line("sim", "sim_ai_design")[1:] == ("design_ai", "Çalışma tipi uygun değil")
    assert research.prisma_line("sim", "sim_low")[1:] == ("topic_ai", "Konu uygun değil")
    assert research.prisma_line("sim", "sim_ai_topic")[0] == "screening"
    assert "topic_ai" in research.CHECKPOINTS
    c = research.sim_criteria({})
    assert c["ai_band"] == research.SIM_AI_BAND and c["target_recall"] == research.SIM_TARGET_RECALL
    assert research.sim_criteria({"ai_band": 0.9})["ai_band"] == 0.3
    assert "classifier" in research.SIM_METHODS


# --- akış: eşik bandı, örneklem, kontrol noktası B, havuz sürümü ------------------------------------------------------

@pytest.fixture
def fake_llm(client, monkeypatch):
    """Sahte dil modeli (eşik bandı istemi: başlığında "mice" geçen eser popülasyonu karşılamıyor) ve gömme."""
    calls = []

    def generate(p, prompt, system=None, max_tokens=512, temperature=0.2, json_mode=False, keep_alive=None, schema=None):
        calls.append({"prompt": prompt, "system": system})
        res = []
        for rid, body in re.findall(r"\[id (\d+)\]\n(.*?)(?=\n\[id |\Z)", prompt, re.S):
            title = re.search(r"Title: (.*)", body).group(1).strip()
            no = "mice" in title.lower()
            crit = {"population": {"verdict": "no" if no else "yes", "quote": title},
                    "outcome": {"verdict": "yes", "quote": title}}
            res.append({"id": int(rid), "criteria": crit, "decision": "exclude" if no else "include",
                        "confidence": 0.9, "rationale": "test"})
        return {"text": json.dumps({"results": res}), "input_tokens": 10, "output_tokens": 10}
    monkeypatch.setattr(ai, "generate", generate)
    monkeypatch.setattr(ai, "embed", lambda p, texts, keep_alive=None: _fake_embed(p, texts))
    monkeypatch.setattr(ai, "unload", lambda p: None)
    view = client.post("/api/ai/providers", json={"values": {"preset": "ollama", "model": "fake-model"}}).json()
    prov = next(p["id"] for p in view["providers"] if p["model"] == "fake-model")
    old = view["default"]
    client.put("/api/ai/routing", json={"default": prov, "tasks": {}})
    yield calls
    client.delete(f"/api/ai/providers/{prov}")
    if old and old != prov:
        client.put("/api/ai/routing", json={"default": old, "tasks": {}})


def _status(client, pid, **crit):
    crit.setdefault("query", Q)
    r = client.post(f"/api/research/{pid}/sim/status", json={"criteria": crit})
    assert r.status_code == 200, r.text
    return r.json()


def _scored(client, db, fake):
    pid = _to_topic(client, db, fake, _items()[:5])
    assert complete_topic(client, pid, query="sepsis", skip_sim=False)["current"] == "topic_ai"
    assert client.post(f"/api/research/{pid}/sim/run", json={"criteria": {"query": Q, "method": "fused"}}).status_code == 200
    wait_for(lambda: (x := _status(client, pid, method="fused")["task"]) is None or x["state"] != "running")
    return pid


def _score_of(st, title_part):
    for g in st["stages"].values():
        for x in g["samples"].get("highest") or []:
            if title_part in (x.get("title") or "").lower():
                return x["score"]
    raise AssertionError(title_part)


def test_band_ai_checkpoint_and_pool_version(client, db, fake, fake_llm):
    pid = _scored(client, db, fake)
    st = _status(client, pid, method="fused")
    th = _score_of(st, "mice")                                                # eşik farenin puanında: bantta, eşiğin üstünde
    crit = {"query": Q, "method": "fused", "threshold": th, "ai_band": 0.05}
    st = _status(client, pid, **crit)
    assert st["counts"]["band"] >= 1 and st["counts"]["ai_band"] == 0.05
    # öneriler kaydedilen ölçütlerle: taslak kaydedilir, sonra bant sorulur
    assert _put(client, pid, "topic_ai", {"criteria": crit}, complete=False).status_code == 200
    base = f"/api/research/{pid}/ai/screen/simai"
    s0 = client.get(base).json()
    assert s0["band"] == st["counts"]["band"] and s0["pending"] == s0["band"]
    assert client.post(base, json={"batch": 1}).status_code == 200
    wait_for(lambda: client.get(base).json()["task"]["state"] != "running")
    s1 = client.get(base).json()
    assert s1["suggested"] == s0["band"] and s1["open"]["exclude"] == 1
    asks = [c for c in fake_llm if c["system"] and "relevance threshold" in c["system"]]
    assert asks and all("population:" in c["system"] for c in asks)
    recs = client.get(f"{base}/records", params={"cat": "exclude"}).json()["items"]
    assert len(recs) == 1 and recs[0]["judgment"]["reason"] == "sim_ai_topic" and "mice" in recs[0]["judgment"]["quote"].lower()
    # belirsiz uygulanmaz; hariç önerisi kullanıcı kararı olarak, nedeniyle yazılır
    assert client.post(f"{base}/apply", json={"decision": "maybe"}).status_code == 422
    r = client.post(f"{base}/apply", json={"decision": "exclude"})
    assert r.status_code == 200, r.text
    with db.connect() as conn:
        d = conn.execute("""SELECT d.decision, d.reason, d.by_user, d.note FROM research_decisions d
                            JOIN records x ON x.id = d.record_id WHERE d.project_id = %s AND d.stage = 'sim'
                            AND x.title ILIKE '%%mice%%'""", (pid,)).fetchone()
    assert d["decision"] == "exclude" and d["reason"] == "sim_ai_topic" and d["by_user"] and "fake-model" in d["note"]
    st = _status(client, pid, **crit)
    assert st["counts"]["overridden_exclude"] == 1
    # kontrol noktası B: tamamlanınca dışlananlar çalışma tablosundan çıkar
    r = _put(client, pid, "topic_ai", {"criteria": crit, "confirm": st["counts"]["excluded"]})
    assert r.status_code == 200, r.text
    assert r.json()["current"] == "edit"
    with db.connect() as conn:
        rem = conn.execute("SELECT step, stage, reason FROM research_removed WHERE project_id = %s AND step = 'topic_ai'",
                           (pid,)).fetchall()
        data = conn.execute("SELECT data FROM research_steps WHERE project_id = %s AND step = 'topic_ai'", (pid,)).fetchone()["data"]
    assert any(x["reason"] == "sim_ai_topic" for x in rem) and data["checkpoint"]["removed"] == len(rem)
    cp = client.get(f"/api/research/{pid}/checkpoint").json()["checkpoints"]["topic_ai"]
    assert any(x["line"] == "Konu uygun değil" for x in cp["lines"])
    snap = client.get(f"/api/research/{pid}/pool").json()
    assert any(x["key"] == "topic_ai" for x in snap["boxes"]["screening"]["lines"])
    # PRISMA: B9 satırları
    pr = client.get(f"/api/research/{pid}/prisma").json()["prisma"]
    assert pr["sim_topic_excluded"] >= 1 and pr["sim_design_excluded"] == 0
    # o. adımı: havuzun son hâli sürüm olarak dondurulur; havuz değişmeden yeniden tamamlanırsa sürüm aynı
    v = client.get(f"/api/research/{pid}/pool/versions").json()
    assert v["versions"] == [] and v["diff"] is None
    r = _put(client, pid, "edit", {})
    assert r.status_code == 200, r.text
    with db.connect() as conn:
        pv = conn.execute("SELECT data FROM research_steps WHERE project_id = %s AND step = 'edit'", (pid,)).fetchone()["data"]["pool_version"]
        inpool = conn.execute("SELECT count(*) AS n FROM research_pool WHERE project_id = %s AND state = 'in'", (pid,)).fetchone()["n"]
    assert pv["version"] == 1 and pv["works"] == inpool and pv["new"]
    assert _put(client, pid, "edit", {}).status_code == 200
    v = client.get(f"/api/research/{pid}/pool/versions").json()
    assert [x["version"] for x in v["versions"]] == [1] and v["diff"] == {"added": 0, "removed": 0}


def test_calibration_sample_and_classifier(client, db, fake, fake_llm):
    pid = _scored(client, db, fake)
    crit = {"query": Q, "method": "fused"}
    r = client.post(f"/api/research/{pid}/sim/sample", json={"criteria": crit, "size": 20})
    assert r.status_code == 200, r.text
    smp = r.json()
    assert smp["size"] == 5 and smp["labeled"] == 0 and all("abstract" in x for x in smp["items"])
    for x in smp["items"]:
        lab = "irrelevant" if "mice" in x["title"].lower() else "relevant"
        assert client.post(f"/api/research/{pid}/sim/sample/label", json={"record_id": x["id"], "label": lab}).status_code == 200
    assert client.post(f"/api/research/{pid}/sim/sample/label", json={"record_id": 999999, "label": "relevant"}).status_code == 404
    st = _status(client, pid, threshold=1.0, **crit)
    cal = st["calib"]
    assert cal["size"] == 5 and cal["labeled"] == 5 and cal["auc"]["fused"] is not None
    e = cal["stages"]["abstract"]
    assert e["relevant"] >= 1 and e["recall"] is not None and e["suggested"] is not None
    # az işaret: sınıflandırıcı eğitilmez; sınıflandırıcı seçiliyken eserler puansız (tamamlanamaz)
    r = client.post(f"/api/research/{pid}/sim/classifier", json={"criteria": crit})
    assert r.status_code == 422 and "en az" in r.json()["detail"]
    assert _status(client, pid, query=Q, method="classifier")["counts"]["scored"] == 0
    r = _put(client, pid, "topic_ai", {"criteria": {**crit, "method": "classifier", "threshold": 0.5}})
    assert r.status_code == 422
    # işaretler adımın taslağı kaydedilince korunur (istekten alınmaz)
    assert _put(client, pid, "topic_ai", {"criteria": crit, "calib": {"labels": {}}}, complete=False).status_code == 200
    assert client.get(f"/api/research/{pid}/sim/sample").json()["labeled"] == 5


def test_sim_classifier_scores(client, db, fake, fake_llm, monkeypatch):
    """Eğitilmiş sınıflandırıcı (sahte katsayılar) puanları olasılık olarak verir; puanlar değişince geçersiz."""
    import api_topic_sim
    pid = _scored(client, db, fake)
    st = _status(client, pid, method="fused")
    nsig = len(st["signals"])
    with db.connect() as conn:
        _, rows = api_topic_sim._load(conn, pid)
    qh = api_topic_sim._effective(rows, research.sim_criteria({"query": Q, "method": "classifier"}))[1]
    coef = [0.0] + [1.0] * nsig + [0.0]
    with db.connect() as conn:
        api_topic_sim._calib_save(conn, pid, {"sample": [], "labels": {}, "classifier": {"coef": coef, "qhash": qh, "n_pos": 9, "n_neg": 9}})
    s2 = _status(client, pid, method="classifier")
    assert s2["counts"]["scored"] == 5 and s2["calib"]["classifier"]["valid"]
    xs = [x["score"] for g in s2["stages"].values() for x in g["samples"]["highest"]]
    assert all(0.5 <= v <= 1 for v in xs)
    assert _status(client, pid, query="other topic", method="classifier")["calib"]["classifier"]["valid"] is False
