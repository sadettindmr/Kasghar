"""4.4.1: u. Veri çıkarımı (CHARMS): form (şablon, alanlar), dahil edilen eserlere elle değer, yapay zekâ çıkarımı
(CHARMS satırının üç modelinden biri; alan başına değer + alıntı, kodla alıntı ve sayı denetimi), modellerin yan yana
karşılaştırılması, onayla toplu kabul ve geri alma, CSV. Ağ yok: dil modeli ve gömme sahte."""

from __future__ import annotations

import json
import re

import pytest

import ai
import charms
from helpers import wait_for
from test_v3112 import _fake_embed


def _put(client, pid, step, data, complete=True):
    return client.put(f"/api/research/{pid}/steps/{step}", json={"data": data, "complete": complete})


# --- saf kurallar ---------------------------------------------------------------------------------------------------

def test_fields_and_templates():
    assert len(charms.template("charms")) == len(charms.CHARMS) >= 40
    assert {f["domain"] for f in charms.CHARMS} >= {"Source of data", "Participants", "Outcome to be predicted",
                                                    "Candidate predictors", "Sample size", "Missing data",
                                                    "Model development", "Model performance", "Model evaluation",
                                                    "Results", "Interpretation and discussion"}   # CHARMS'ın 11 bölümü
    assert len({f["key"] for f in charms.CHARMS}) == len(charms.CHARMS)
    f = charms.clean_fields([{"label": "Sample size", "type": "number"}, {"label": "Sample size"}, {"label": "  "},
                             {"key": "x", "label": "Other", "type": "bogus"}])
    assert [x["key"] for x in f] == ["sample_size", "sample_size_2", "x"]
    assert f[0]["type"] == "number" and f[2]["type"] == "text"
    with pytest.raises(charms.FieldError):
        charms.clean_fields([{"label": f"f{i}"} for i in range(charms.FIELDS_MAX + 1)])


def test_finalize_checks_quotes_and_numbers():
    fields = [{"key": "n", "label": "Participants", "type": "number", "help": ""},
              {"key": "e", "label": "Events", "type": "number", "help": ""},
              {"key": "m", "label": "Method", "type": "text", "help": ""},
              {"key": "z", "label": "Missing", "type": "text", "help": ""},
              {"key": "q", "label": "Unanswered", "type": "text", "help": ""}]
    src = ["We enrolled 1,250 adult patients; 35 died. A logistic regression model was developed."]
    g = {"fields": {"n": {"value": "1250", "quote": "We enrolled 1,250 adult patients"},
                    "e": {"value": "40", "quote": "35 died"},
                    "m": {"value": "Logistic regression", "quote": "a random forest was used"},
                    "z": {"value": "Not reported", "quote": None}}}
    out = {a["field"]: a for a in charms.finalize(g, fields, src)}
    assert out["n"]["quote_ok"] and out["n"]["flags"] == []          # binlik ayırıcı fark etmez
    assert out["e"]["quote_ok"] and out["e"]["flags"] == ["number"]  # değerdeki sayı alıntıda yok
    assert out["m"]["quote_ok"] is False and out["m"]["flags"] == ["quote"]
    assert out["z"]["value"] is None and out["z"]["quote"] is None   # "bildirilmemiş" boş sayılır
    assert out["q"]["value"] is None and out["q"]["answered"]
    assert all(not a["answered"] for a in charms.finalize(None, fields, src))
    assert charms.agreement(["120", "120 patients"]) and charms.agreement([None, "not reported"])
    assert charms.agreement(["Logistic regression", "logistic  regression."]) is True
    assert charms.agreement(["35", "40"]) is False and charms.agreement(["x"]) is None


# --- akış ---------------------------------------------------------------------------------------------------------

TEXTS = {"a": "Methods. We enrolled 120 adult patients with sepsis in the ICU; 35 died. A logistic regression model "
              "was developed and the AUC was 0.81. " * 20 + "\nReferences\n1. Old cohort of 999 patients.",
         "b": "Methods. Retrospective cohort of 80 patients; the outcome was 28-day mortality. " * 20}


@pytest.fixture
def fake_charms(client, monkeypatch):
    calls = []

    def generate(p, prompt, system=None, max_tokens=512, temperature=0.2, json_mode=False, keep_alive=None, schema=None):
        keys = re.findall(r"^- (\w+): ", system or "", re.M)
        calls.append({"model": p["model"], "keys": keys, "prompt": prompt})
        two = p["model"] == "fake-charms-2"
        res = []
        for rid, body in re.findall(r"\[id (\d+)\]\n(.*?)(?=\n\[id |\Z)", prompt, re.S):
            a = "120 adult patients" in body
            ans = {}
            for k in keys:
                if k == "n_participants":
                    ans[k] = {"value": "120", "quote": "We enrolled 120 adult patients"} if a else {"value": "80", "quote": "cohort of 80 patients"}
                elif k == "n_events":
                    ans[k] = {"value": "40" if two else "35", "quote": "35 died"} if a else {"value": None, "quote": None}
                elif k == "model_type":
                    ans[k] = ({"value": "Logistic regression", "quote": "A logistic regression model was developed"} if a
                              else {"value": "Cox regression", "quote": "Cox model with frailty"})   # alıntı metinde yok
                else:
                    ans[k] = {"value": None, "quote": None}
            res.append({"id": int(rid), "fields": ans})
        return {"text": json.dumps({"results": res}), "input_tokens": 10, "output_tokens": 10}
    monkeypatch.setattr(ai, "generate", generate)
    monkeypatch.setattr(ai, "embed", lambda p, texts, keep_alive=None: _fake_embed(p, texts))
    monkeypatch.setattr(ai, "unload", lambda p: None)
    ids = []
    for m in ("fake-charms-1", "fake-charms-2"):
        view = client.post("/api/ai/providers", json={"values": {"preset": "ollama", "model": m}}).json()
        ids.append(next(p["id"] for p in view["providers"] if p["model"] == m))
    old = view["default"]
    client.put("/api/ai/routing", json={"default": ids[0], "tasks": {"charms": ids[0]}, "upper": {"charms": ids[1]}})
    yield {"calls": calls}
    client.put("/api/ai/routing", json={"default": old if old not in ids else None, "tasks": {}, "upper": {}})
    for i in ids:
        client.delete(f"/api/ai/providers/{i}")


def _to_charms(client, db, fake):
    from test_v246 import _to_screening
    pid = _to_screening(client, db, fake, n=3)
    base = f"/api/research/{pid}/screen"
    client.post(f"{base}/ta/decide", json={"rest": True, "decision": "include"})
    assert _put(client, pid, "ta_screen", {}).json()["current"] == "fulltext"
    miss = client.get(f"{base}/retrieval/items", params={"filter": "missing"}).json()["items"]
    with db.connect() as conn:
        for i, (x, tx) in enumerate(zip(miss, [TEXTS["a"], TEXTS["b"], "x"])):
            conn.execute("INSERT INTO fulltexts (record_id, path, kind, origin, text) VALUES (%s, %s, 'txt', 'test', %s)",
                         (x["record_id"], f"test/c{pid}-{i}.txt", tx))
    assert _put(client, pid, "fulltext", {}).json()["current"] == "ft_screen"
    rids = [x["record_id"] for x in miss]
    client.post(f"{base}/ft/decide", json={"record_ids": rids[:2], "decision": "include"})
    client.post(f"{base}/ft/decide", json={"record_ids": rids[2:], "decision": "exclude", "reason": "other"})
    assert _put(client, pid, "ft_screen", {}).json()["current"] == "prisma"
    r = _put(client, pid, "prisma", {}).json()
    assert r["current"] == "charms", r
    return pid, rids


def test_charms_flow(client, db, fake, fake_charms):
    pid, rids = _to_charms(client, db, fake)
    base = f"/api/research/{pid}/charms"
    v = client.get(base).json()
    assert len(v["works"]) == 2 and len(v["fields"]) == len(charms.CHARMS) and v["template"] == "charms"
    assert [m["slot"] for m in v["models"]] == [1, 2] and all(m["last_at"] is None for m in v["models"])
    w = {x["rid"]: x["work_id"] for x in v["works"]}
    wa, wb = w[rids[0]], w[rids[1]]
    # elle değer; formda olmayan alan ve dahil edilmeyen eser reddedilir
    assert client.put(f"{base}/value", json={"work_id": wa, "field": "setting", "value": "ICU"}).status_code == 200
    assert client.put(f"{base}/value", json={"work_id": wa, "field": "nope", "value": "x"}).status_code == 422
    with db.connect() as conn:
        wx = conn.execute("SELECT work_id FROM records WHERE id = %s", (rids[2],)).fetchone()["work_id"]
    assert client.put(f"{base}/value", json={"work_id": wx, "field": "setting", "value": "x"}).status_code == 404
    assert client.put(f"{base}/value", json={"work_id": wb, "field": "n_events", "value": "12"}).status_code == 200
    # Model 1 ile çıkarım: alanlar istek başına en çok FIELDS_PER_REQUEST, kaynakça isteme girmez
    r = client.post(f"{base}/ai", json={"slot": 1})
    assert r.status_code == 200, r.text
    wait_for(lambda: (client.get(base).json()["task"] or {}).get("state") != "running")
    v = client.get(base).json()
    assert v["task"]["result"]["done"] == 2, v["task"]
    c1 = [c for c in fake_charms["calls"] if c["model"] == "fake-charms-1"]
    per_work = -(-len(charms.CHARMS) // charms.FIELDS_PER_REQUEST)
    assert len(c1) == 2 * per_work and max(len(c["keys"]) for c in c1) == charms.FIELDS_PER_REQUEST
    assert all("Old cohort" not in c["prompt"] for c in c1)
    a = v["answers"][str(wa)]
    assert a["n_participants"]["fake-charms-1"]["value"] == "120" and a["n_participants"]["fake-charms-1"]["flags"] == []
    assert a["n_events"]["fake-charms-1"]["flags"] == []
    assert v["answers"][str(wb)]["model_type"]["fake-charms-1"]["flags"] == ["quote"]
    assert a["setting"]["fake-charms-1"]["value"] is None                       # bildirilmemiş
    assert v["models"][0]["last_at"] and v["models"][0]["works"] == 2
    assert client.post(f"{base}/ai", json={"slot": 1}).status_code == 409        # hepsi yanıtlanmış (idempotent)
    # Model 2: n_events'te ayrışır (40, alıntıdaki sayı 35: işaretli)
    assert client.post(f"{base}/ai", json={"slot": 2}).status_code == 200
    wait_for(lambda: (client.get(base).json()["task"] or {}).get("state") != "running")
    v = client.get(base).json()
    ag = v["agree"][str(wa)]
    assert ag["n_participants"] is True and ag["n_events"] is False and ag["setting"] is True
    assert v["answers"][str(wa)]["n_events"]["fake-charms-2"]["flags"] == ["number"]
    assert set(v["seen_models"]) == {"fake-charms-1", "fake-charms-2"}
    # toplu kabul: Model 1'in denetimi temiz yanıtları, yalnızca boş alanlara (kullanıcının değeri korunur)
    body = {"model": "fake-charms-1", "filter": "verified", "scope": "empty"}
    pv = client.post(f"{base}/accept/preview", json=body).json()
    assert pv == {"n": 4, "works": 2, "overwrite": 0}   # a: n_participants, n_events, model_type; b: n_participants
    assert client.post(f"{base}/accept", json={**body, "confirm": 3}).status_code == 409
    r = client.post(f"{base}/accept", json={**body, "confirm": 4}).json()
    assert r["changed"] == 4
    v = client.get(base).json()
    assert v["values"][str(wa)]["n_participants"] == {**v["values"][str(wa)]["n_participants"], "value": "120",
                                                      "source": "ai", "model": "fake-charms-1"}
    assert v["values"][str(wb)]["n_events"]["value"] == "12" and v["values"][str(wb)]["n_events"]["source"] == "user"
    assert v["last_batch"]["n"] == 4
    # yalnızca uyuşan yanıtlar, üzerine yazarak: n_events ayrıştığı için girmez, aynı değerler yeniden yazılmaz;
    # kalan tek değer b'nin (iki modelin de aynı, alıntısı doğrulanmamış) model_type yanıtı
    pv = client.post(f"{base}/accept/preview", json={"model": "fake-charms-2", "filter": "agree", "scope": "all"}).json()
    assert pv["n"] == 1
    # geri alma: son toplu kabulde yazılanlar silinir, kullanıcının değeri kalır
    assert client.post(f"{base}/undo").json()["restored"] == 4
    v = client.get(base).json()
    assert "n_participants" not in v["values"][str(wa)] and v["values"][str(wa)]["setting"]["value"] == "ICU"
    assert v["last_batch"] is None and client.post(f"{base}/undo").status_code == 404
    # tek yanıtı “Kullan”: model adıyla
    r = client.put(f"{base}/value", json={"work_id": wa, "field": "model_type", "value": "Logistic regression",
                                          "model": "fake-charms-2"}).json()
    assert r["value"]["source"] == "ai" and r["value"]["model"] == "fake-charms-2"
    # CSV: alan başlıkları ve değerler
    csv = client.get(f"/api/research/{pid}/charms.csv")
    assert csv.status_code == 200 and "Setting and location" in csv.text and "ICU" in csv.text
    # form: alan eklenince yalnızca yeni alan sorulur
    fields = v["fields"] + [{"key": "funding", "domain": "Other", "label": "Funding", "help": "", "type": "text"}]
    assert _put(client, pid, "charms", {"fields": fields}, complete=False).status_code == 200
    n0 = len(fake_charms["calls"])
    client.post(f"{base}/ai", json={"slot": 1})
    wait_for(lambda: (client.get(base).json()["task"] or {}).get("state") != "running")
    new = fake_charms["calls"][n0:]
    assert len(new) == 2 and all(c["keys"] == ["funding"] for c in new)
    # tamamlama: sayılar adımın verisinde
    r = _put(client, pid, "charms", {"fields": fields})
    assert r.status_code == 200, r.text
    st = {s["key"]: s for s in r.json()["steps"]}["charms"]
    assert st["state"] == "done" and st["data"]["counts"]["works"] == 2 and st["data"]["counts"]["filled"] == 3
    assert len(st["data"]["fields"]) == len(charms.CHARMS) + 1


def test_charms_template_and_routing(client, db, fake, fake_charms):
    pid, _ = _to_charms(client, db, fake)
    assert _put(client, pid, "charms", {"template": "general", "fields": None}, complete=False).status_code == 200
    v = client.get(f"/api/research/{pid}/charms").json()
    assert v["template"] == "general" and len(v["fields"]) == len(charms.GENERAL)
    assert client.post(f"/api/research/{pid}/charms/ai", json={"slot": 3}).status_code == 409   # Model 3 seçilmemiş
    view = client.get("/api/ai").json()
    assert "charms" in view["layered"] and "charms" in view["multi_tasks"] and "charms" in view["ready"]
