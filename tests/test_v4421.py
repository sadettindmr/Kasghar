"""4.4.21: ü. Yanlılık riski — sinyal sorularına yapay zekâ önerisi: eser başına aracın her bölümü bir istek (tam metnin
sorulara yakın parçalarıyla), yanıt + birebir alıntı + gerekçe; alıntısı doğrulanmayan Y / PY / PN / N yanıtı NI'ye
düşer; ilk istekte çalışma türü. Öneri research_rob_ai'de, değerlendirmeye yalnızca kullanıcının isteğiyle ve yalnızca
boş yanıtlara yazılır; yedek / çöp kapsamı. Ağ yok: dil modeli sahte."""

from __future__ import annotations

import json
import re

import pytest

import ai
import backup
import probast
import probast_ai
import trash
from helpers import wait_for
from test_v3112 import _fake_embed
from test_v445 import _to_rob


def test_spec_finalize_apply():
    dev, ev = probast_ai.all_parts("probast_ai")
    assert [q["key"] for q in probast_ai.part_questions("probast_ai", dev)][:2] == ["dev.1.1", "dev.1.2"]
    assert len(probast_ai.part_questions("probast_ai", dev)) == 16 and len(probast_ai.part_questions("probast_ai", ev)) == 18
    assert "NA" not in probast_ai.answers_for("probast") and "NA" in probast_ai.answers_for("probast_ai")
    sp = probast_ai.spec("probast_ai", dev, {"title": "T"}, {}, with_type=True)
    assert "study_type" in sp.item["properties"] and "4.5" in sp.item["properties"]["answers"]["properties"]
    assert "study_type" not in probast_ai.spec("probast_ai", ev, {}, {}, with_type=False).item["properties"]
    src = ["Title", "We enrolled 120 adult patients in the ICU."]
    fin = probast_ai.finalize("probast_ai", dev, {
        "answers": {"1.1": {"answer": "Y", "quote": "120 adult patients"}, "1.2": {"answer": "N", "quote": "invented"},
                    "1.3": {"answer": "NI", "quote": None}},
        "study_type": "both", "eval_kinds": ["Internal", "bogus"]}, src)
    a = fin["answers"]
    assert a["dev.1.1"]["answer"] == "Y" and a["dev.1.1"]["quote_ok"] is True
    assert a["dev.1.2"]["answer"] == "NI" and a["dev.1.2"]["raw"] == "N"          # alıntı doğrulanmadı
    assert a["dev.1.3"]["answer"] == "NI" and "dev.2.1" not in a
    assert fin["study_type"] == "both" and fin["eval_kinds"] == ["internal"]
    # uygulama: yalnızca boş yanıtlar ve boş tür; keys verilirse o sorular
    cur = {"type": "eval", "answers": {"dev.1.1": "PN"}}
    out, n = probast_ai.apply("probast_ai", cur, fin)
    assert out["type"] == "eval" and out["answers"]["dev.1.1"] == "PN" and out["answers"]["dev.1.2"] == "NI" and n == 2
    out, n = probast_ai.apply("probast_ai", cur, fin, keys=["dev.1.1"])
    assert out["answers"]["dev.1.1"] == "Y" and "dev.1.2" not in out["answers"] and n == 1
    out, _ = probast_ai.apply("probast_ai", None, fin)
    assert out["type"] == "both" and out["eval_kinds"] == ["internal"]


def test_backup_and_trash_cover_table():
    assert "research_rob_ai" in backup.TABLE_ORDER
    assert "research_rob_ai" in [t for t, _ in trash.RECORD_TABLES]
    assert "research_rob_ai" in [t for t, _ in trash.RESTORE_ORDER]


@pytest.fixture
def fake_rob(client, monkeypatch):
    calls = []

    def generate(p, prompt, system=None, max_tokens=512, temperature=0.2, json_mode=False, keep_alive=None, schema=None):
        qids = re.findall(r"^- (\d\.\d): ", system or "", re.M)
        part = "dev" if "Model development" in (system or "") else "eval"
        calls.append(part)
        res = []
        for rid, body in re.findall(r"\[id (\d+)\]\n(.*?)(?=\n\[id |\Z)", prompt, re.S):
            a = "120 adult patients" in body
            ans = {q: {"answer": "NI", "quote": None, "reason": "Not reported."} for q in qids}
            ans["1.1"] = ({"answer": "Y", "quote": "We enrolled 120 adult patients", "reason": "Cohort data."} if a
                          else {"answer": "PY", "quote": "a prospective registry of 500 patients", "reason": "x"})
            row = {"id": int(rid), "answers": ans}
            if "study_type" in (system or ""):
                row["study_type"], row["eval_kinds"] = "both", ["internal"]
            res.append(row)
        return {"text": json.dumps({"results": res}), "input_tokens": 10, "output_tokens": 10}
    monkeypatch.setattr(ai, "generate", generate)
    monkeypatch.setattr(ai, "embed", lambda p, texts, keep_alive=None: _fake_embed(p, texts))
    monkeypatch.setattr(ai, "unload", lambda p: None)
    view = client.post("/api/ai/providers", json={"values": {"preset": "ollama", "model": "fake-rob"}}).json()
    pid_ = next(p["id"] for p in view["providers"] if p["model"] == "fake-rob")
    old = view["default"]
    client.put("/api/ai/routing", json={"default": pid_, "tasks": {}, "upper": {}})
    yield calls
    client.put("/api/ai/routing", json={"default": old if old != pid_ else None, "tasks": {}, "upper": {}})
    client.delete(f"/api/ai/providers/{pid_}")


def test_rob_ai_flow(client, db, fake, fake_rob):
    pid, rids = _to_rob(client, db, fake)
    base = f"/api/research/{pid}/rob"
    works = {x["rid"]: x["work_id"] for x in client.get(base).json()["works"]}
    wa, wb = works[rids[0]], works[rids[1]]
    v = client.get(f"{base}/ai").json()
    assert v["suggestions"] == {} and v["provider"]["model"] == "fake-rob"
    # kullanıcının yanıtı önceden var
    client.put(f"{base}/{wa}", json={"data": {"type": "eval", "answers": {"eval.1.1": "PN"}}})

    r = client.post(f"{base}/ai", json={})
    assert r.status_code == 200 and r.json()["works"] == 2
    wait_for(lambda: (client.get(f"{base}/ai").json()["task"] or {}).get("state") not in (None, "running"))
    v = client.get(f"{base}/ai").json()
    assert v["task"]["result"]["works"] == 2, v["task"]
    assert sorted(fake_rob) == ["dev", "dev", "eval", "eval"]          # eser başına iki bölüm
    sa, sb = v["suggestions"][str(wa)]["data"], v["suggestions"][str(wb)]["data"]
    assert sa["study_type"] == "both" and sa["answers"]["dev.1.1"]["answer"] == "Y"
    assert sb["answers"]["dev.1.1"]["answer"] == "NI" and sb["answers"]["dev.1.1"]["raw"] == "PY"   # alıntı metinde yok
    assert len(sa["answers"]) == 34
    # değerlendirmeye kendiliğinden yazılmadı
    cur = {x["work_id"]: x for x in client.get(base).json()["works"]}
    assert cur[wa]["assessment"]["answers"] == {"eval.1.1": "PN"} and cur[wb]["assessment"] is None
    # aynı modelle yeniden: önerisi olan eser sorulmaz
    assert client.post(f"{base}/ai", json={}).status_code == 409

    # toplu uygulama: yalnızca boş yanıtlar ve boş tür
    r = client.post(f"{base}/ai/apply", json={}).json()
    assert r["works"] == 2
    cur = {x["work_id"]: x for x in client.get(base).json()["works"]}
    a = cur[wa]["assessment"]
    assert a["type"] == "eval" and a["answers"]["eval.1.1"] == "PN" and a["answers"]["eval.1.2"] == "NI"
    b = cur[wb]["assessment"]
    assert b["type"] == "both" and b["eval_kinds"] == ["internal"] and b["answers"]["dev.1.1"] == "NI"
    assert not cur[wa]["summary"]["complete"]                       # alan yargıları kullanıcının
    assert probast.summarize("probast_ai", b)["parts"]["dev"]["domains"]["d1"]["suggest"] == "unclear"

    # tek eser yeniden (overwrite)
    n = len(fake_rob)
    assert client.post(f"{base}/ai", json={"work_ids": [wb], "overwrite": True}).json()["works"] == 1
    wait_for(lambda: (client.get(f"{base}/ai").json()["task"] or {}).get("state") not in (None, "running"))
    assert len(fake_rob) == n            # aynı istem ve metin: önbellekten
    with db.connect() as conn:
        ev = {x["action"] for x in conn.execute("SELECT action FROM research_events WHERE project_id = %s", (pid,))}
        assert conn.execute("SELECT count(*) AS n FROM research_rob_ai WHERE project_id = %s", (pid,)).fetchone()["n"] == 2
    assert {"ai_suggest", "ai_apply"} <= ev
