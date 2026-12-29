"""4.4.24: ü. Yanlılık riskinde çalışma başına birden çok model. Değerlendirme birimi eser × model; model ekleme,
boşaltınca silme (sıra kayar), sınır; adımın tamamlanması eserin bütün modelleriyle; CSV, Table 3 ve sayılar model
başına; önceki sürümün tek değerlendirmeli verisi okunur; yapay zekâ önerisi her modelin boş yanıtlarına. Ağ yok."""

from __future__ import annotations

from psycopg.types.json import Jsonb

import probast
from test_v445 import _full, _put, _to_rob


def test_models_helper():
    assert probast.models(None) == [] and probast.models({}) == []
    assert probast.models({"type": "dev"}) == [{"type": "dev"}]                     # önceki sürümün verisi
    assert probast.models({"models": [{"type": "dev"}, "x", {"type": "eval"}]}) == [{"type": "dev"}, {"type": "eval"}]
    assert probast.is_empty(probast.clean("probast_ai", {})) and not probast.is_empty({"model": "LR"})


def test_multiple_models_per_study(client, db, fake):
    from api_probast import writing_facts
    pid, rids = _to_rob(client, db, fake)
    base = f"/api/research/{pid}/rob"
    v = client.get(base).json()
    assert len(v["works"]) == 2 and v["studies"] == 2 and all(w["m"] == 0 and w["models"] == 0 for w in v["works"])
    w = {x["rid"]: x["work_id"] for x in v["works"]}
    wa, wb = w[rids[0]], w[rids[1]]
    # a: iki model (ikincisi m=1 ile eklenir); geçersiz sıra 422
    assert client.put(f"{base}/{wa}?m=1", json={"data": {"type": "eval"}}).status_code == 422
    r = client.put(f"{base}/{wa}", json={"data": {"type": "eval", "model": "LR", "judge": _full("eval")}}).json()
    assert r["models"] == 1 and r["summary"]["complete"]
    r = client.put(f"{base}/{wa}?m=1", json={"data": {"type": "eval", "model": "XGBoost",
                                                       "judge": {"eval.d1": "high"}}}).json()
    assert r["models"] == 2 and not r["summary"]["complete"]
    client.put(f"{base}/{wb}", json={"data": {"type": "eval", "judge": _full("eval")}})
    v = client.get(base).json()
    units = [(x["work_id"], x["m"], x["models"]) for x in v["works"]]
    assert (wa, 0, 2) in units and (wa, 1, 2) in units and (wb, 0, 1) in units and len(units) == 3
    assert v["studies"] == 2 and v["studies_complete"] == 1 and v["complete"] == 2
    # bir modeli eksik eser adımı tamamlatmaz
    r = _put(client, pid, "rob", {"tool": "probast_ai"})
    assert r.status_code == 422 and "1 eserin" in r.json()["detail"], r.text
    client.put(f"{base}/{wa}?m=1", json={"data": {"type": "eval", "model": "XGBoost", "judge": _full("eval", d4="high")}})
    v = client.get(base).json()
    assert v["studies_complete"] == 2 and v["counts"]["eval"]["overall.rob"] == {"low": 2, "high": 1, "unclear": 0}
    # CSV ve Table 3 model başına
    csv = client.get(f"/api/research/{pid}/rob.csv").text
    assert "Model no." in csv and "XGBoost" in csv and csv.count("\n") == 1 + 3
    with db.connect() as conn:
        _, rows = __import__("api_research")._load(conn, pid)
        text, table = writing_facts(conn, pid, rows, [{"work_id": wa, "n": 4, "role": "included"}])
    assert "Studies assessed: 2 of 2 included studies (3 models)." in text and "for each model separately" in text
    studies = [r[0] for r in table["rows"]]
    assert any(s.endswith("[4] — LR") for s in studies) and any(s.endswith("[4] — XGBoost") for s in studies)
    r = _put(client, pid, "rob", {"tool": "probast_ai"})
    assert r.status_code == 200, r.text
    counts = {s["key"]: s for s in r.json()["steps"]}["rob"]["data"]["counts"]
    assert (counts["works"], counts["complete"], counts["models"]) == (2, 2, 3)
    # ilk model boşaltılınca silinir, ikincisi öne kayar
    r = client.put(f"{base}/{wa}?m=0", json={"data": {}}).json()
    assert r["assessment"] is None and r["models"] == 1
    v = client.get(base).json()
    a = [x for x in v["works"] if x["work_id"] == wa]
    assert len(a) == 1 and a[0]["assessment"]["model"] == "XGBoost" and a[0]["m"] == 0


def test_legacy_data_and_ai_apply_each_model(client, db, fake):
    pid, rids = _to_rob(client, db, fake)
    base = f"/api/research/{pid}/rob"
    v = client.get(base).json()
    wa = next(x["work_id"] for x in v["works"] if x["rid"] == rids[0])
    with db.connect() as conn:   # 4.4.23 ve öncesinin biçimi: data tek değerlendirme
        conn.execute("INSERT INTO research_rob (project_id, record_id, tool, data) VALUES (%s, %s, 'probast_ai', %s)",
                     (pid, rids[0], Jsonb({"type": "eval", "model": "Old", "judge": _full("eval")})))
    v = client.get(base).json()
    a = next(x for x in v["works"] if x["work_id"] == wa)
    assert a["models"] == 1 and a["assessment"]["model"] == "Old" and a["summary"]["complete"]
    # yeni model eklenince yeni biçimle yazılır, eski değerlendirme korunur
    client.put(f"{base}/{wa}?m=1", json={"data": {"type": "eval", "model": "New"}})
    with db.connect() as conn:
        data = conn.execute("SELECT data FROM research_rob WHERE project_id = %s AND record_id = %s",
                            (pid, rids[0])).fetchone()["data"]
        assert [m["model"] for m in data["models"]] == ["Old", "New"]
        # yapay zekâ önerisi (çalışma başına) iki modelin de boş yanıtına uygulanır, dolu yanıta dokunulmaz
        conn.execute("""INSERT INTO research_rob_ai (project_id, record_id, tool, model, prompt_version, data)
                        VALUES (%s, %s, 'probast_ai', 'm', 'x', %s)""",
                     (pid, rids[0], Jsonb({"study_type": "eval", "answers": {
                         "eval.1.1": {"answer": "Y", "quote": "q", "quote_ok": True, "reason": "r"}}})))
    client.put(f"{base}/{wa}?m=1", json={"data": {"type": "eval", "model": "New", "answers": {"eval.1.1": "N"}}})
    r = client.post(f"{base}/ai/apply", json={"work_ids": [wa]}).json()
    assert r == {"works": 1, "changed": 1}
    with db.connect() as conn:
        data = conn.execute("SELECT data FROM research_rob WHERE project_id = %s AND record_id = %s",
                            (pid, rids[0])).fetchone()["data"]
    assert [m["answers"].get("eval.1.1") for m in data["models"]] == ["Y", "N"]
