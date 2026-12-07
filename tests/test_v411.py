"""4.1.1 (Faz 2, altın set ve yapay zekâ altyapısı): ortak katman (şema doğrulaması, alıntı doğrulama, önbellek,
kademe, ikili hakem, şemayı reddeden servise şemasız deneme) ve altın set (eşleme, durum, adımın anlık istatistiği).
Gerçek model çağrılmaz: sahte ağ geçidi / sahte HTTP."""

from __future__ import annotations

import json
import re

import pytest

import ai
import ai_layer
import gold
from fake_source import article
from helpers import run_search
from test_v314 import _exclude, _research


# --- şema, alıntı, karar ----------------------------------------------------------------------------------------------

def test_validate_coerces_and_rejects():
    s = {"type": "object", "properties": {
        "d": {"type": "string", "enum": ["yes", "no"]}, "c": ai_layer.CONFIDENCE,
        "r": {"type": ["string", "null"], "enum": ["a", "b", None], "x-default": "b"},
        "t": {"type": "string", "maxLength": 10}, "n": {"type": "integer"}}, "required": ["d"]}
    assert ai_layer.validate(s, {"d": "YES", "c": "1.4", "r": "zzz", "t": "one two three four", "n": 3.0, "extra": 1}) == \
        {"d": "yes", "c": 1, "r": "b", "t": "one two …", "n": 3}
    for bad in ({"c": 0.5}, {"d": "maybe"}, {"d": "yes", "n": 2.5}, {"d": "yes", "c": "x"}, "text"):
        with pytest.raises(ai_layer.SchemaError):
            ai_layer.validate(s, bad)
    assert ai_layer.validate(s, {"d": "no", "r": None}) == {"d": "no", "r": None}
    assert "x-default" not in json.dumps(ai_layer.provider_schema(s))           # sağlayıcıya gönderilmez
    assert ai_layer.answer_line(s).startswith('Answer JSON only') and '"d": "yes|no"' in ai_layer.answer_line(s)


def test_quotes_decide_band_kappa():
    src = ["Sepsis in “adult” ICU patients — a cohort", None]
    assert ai_layer.verify_quote('"sepsis in "adult" icu patients - a"', src)
    assert ai_layer.verify_quote("adult” ICU patients…", src)
    assert not ai_layer.verify_quote("children", src) and not ai_layer.verify_quote("", src) and not ai_layer.verify_quote("a", src)
    assert ai_layer.decide({"p": {"verdict": "yes"}, "i": {"verdict": "no"}}) == "exclude"
    assert ai_layer.decide({"p": {"verdict": "yes"}, "i": {"verdict": "yes"}}) == "include"
    assert ai_layer.decide({"p": {"verdict": "yes"}, "i": {"verdict": "unclear"}}) == "unclear" and ai_layer.decide({}) == "unclear"
    assert [ai_layer.band(x) for x in (0.95, 0.9, 0.8, 0.5, None)] == ["high", "high", "mid", "low", None]
    assert ai_layer.kappa([("a", "a"), ("b", "b")]) == 1.0 and ai_layer.kappa([]) is None
    assert ai_layer.kappa([("a", "b"), ("b", "a")]) == -1.0
    spec = ai_layer.Spec(task="t", version="1", system="S", item=ai_layer.criteria_item(["population", "design"]))
    r = ai_layer.validate(spec.item, {"criteria": {"population": {"verdict": "no", "quote": "in mice"},
                                                   "design": {"verdict": "yes", "quote": "cohort"}}, "confidence": 0.8})
    ai_layer.apply_quotes(spec, r, ["A cohort study in rats"])
    assert r["criteria"]["population"] == {"verdict": "unclear", "quote": "in mice", "quote_ok": False}   # alıntı yok: belirsiz
    assert r["criteria"]["design"]["verdict"] == "yes" and ai_layer.decide(r["criteria"]) == "unclear"   # asimetrik kural


class FakeGateway:
    """ai.Gateway yerine: model adına göre yanıt üretir, istekleri sayar."""

    def __init__(self, answer):
        self.answer, self.calls = answer, []

    def call(self, p, prompt, task, system=None, max_tokens=512, record_data=False, json_mode=False, temperature=0.2,
             keep_alive=None, schema=None):
        ids = re.findall(r"\[id ([^\]]+)\]", prompt)
        self.calls.append({"model": p["model"], "ids": ids, "schema": schema, "temperature": temperature, "system": system})
        return {"text": self.answer(p["model"], ids), "duration_s": 0.1}


class DictCache:
    def __init__(self):
        self.d = {}

    def get(self, keys):
        return {k: self.d[k] for k in keys if k in self.d}

    def put(self, rows):
        for k, _t, _m, _v, g in rows:
            self.d[k] = dict(g)


SPEC = ai_layer.Spec(task="ta_screen", version="9", system="Screen.", lead="Screen {n}:", unsure=("maybe",),
                     item={"type": "object", "properties": {"decision": {"type": "string", "enum": ["include", "maybe", "exclude"]},
                                                            "quote": {"type": ["string", "null"]}, "confidence": ai_layer.CONFIDENCE},
                           "required": ["decision"]},
                     quote_rule=("decision", ("exclude",), "maybe"))
ITEMS = [{"id": "1", "text": "Title: Sepsis in mice"}, {"id": "2", "text": "Title: Sepsis in adults"},
         {"id": "3", "text": "Title: Unclear thing"}]


def test_ask_cache_schema_and_quote_rule():
    def answer(model, ids):
        res = {"1": {"decision": "exclude", "quote": "in mice", "confidence": 0.95},
               "2": {"decision": "exclude", "quote": "in children", "confidence": 0.95},    # alıntı metinde yok
               "3": {"decision": "bogus"}}                                                  # şemaya uymaz
        return json.dumps({"results": [{"id": i, **res[i]} for i in ids]})
    gw, cache, p = FakeGateway(answer), DictCache(), {"id": "a", "kind": "ollama", "model": "small"}
    r = ai_layer.ask(gw, p, SPEC, ITEMS, cache)
    out = r["results"]
    assert out["1"]["decision"] == "exclude" and out["1"]["quote_ok"] and out["1"]["band"] == "high"
    assert out["2"]["decision"] == "maybe" and out["2"]["downgraded"]           # doğrulanmayan alıntı: belirsize
    assert out["3"] is None and r["asked"] == 3 and not r["invalid"]
    call = gw.calls[0]
    assert call["temperature"] == 0 and call["schema"]["required"] == ["results"] and "Answer JSON only" in call["system"]
    # aynı öğeler yeniden sorulmaz (önbellek); yanıtsız öğe yeniden sorulur
    r = ai_layer.ask(gw, p, SPEC, ITEMS, cache)
    assert gw.calls[1]["ids"] == ["3"] and r["cached"] == 2 and r["results"]["1"]["cached"]
    # model ya da istem sürümü değişince önbellek anahtarı değişir
    assert ai_layer.cache_key(SPEC, p, "x") != ai_layer.cache_key(SPEC, {**p, "model": "big"}, "x")
    # JSON olmayan yanıt: öğeler yanıtsız, istek geçersiz işaretlenir (serbest metinden kurtarma yok)
    r = ai_layer.ask(FakeGateway(lambda m, ids: 'Sure: {"results": []}'), p, SPEC, ITEMS[:1])
    assert r["invalid"] and r["results"] == {"1": None}


def test_run_escalates_and_second_judge():
    def answer(model, ids):
        if model == "small":   # 1 emin, 2 belirsiz, 3 düşük güven
            res = {"1": ("include", 0.95), "2": ("maybe", 0.8), "3": ("include", 0.4)}
        elif model == "big":
            res = {"2": ("include", 0.92), "3": ("include", 0.9)}
        else:                  # ikinci hakem
            res = {"2": ("include", 0.9), "3": ("maybe", 0.7)}
        return json.dumps({"results": [{"id": i, "decision": res[i][0], "confidence": res[i][1]} for i in ids]})
    gw = FakeGateway(answer)
    ch = {"main": {"id": "a", "model": "small"}, "upper": {"id": "b", "model": "big"}, "second": {"id": "c", "model": "other"}}
    r = ai_layer.run(gw, ch, SPEC, ITEMS)
    out = r["results"]
    assert [c["model"] for c in gw.calls] == ["small", "big", "other"] and gw.calls[1]["ids"] == ["2", "3"]
    assert out["1"]["tier"] == "main" and out["1"]["model"] == "small" and "second" not in out["1"]
    assert out["2"]["tier"] == "upper" and out["2"]["decision"] == "include" and out["2"]["lower"]["decision"] == "maybe"
    assert out["3"]["disagree"] and out["3"]["second"]["decision"] == "maybe" and not out["2"].get("disagree")
    assert r["escalated"] == 2 and r["second"] == 2 and r["disagree"] == 1 and r["pairs"] == [("include", "include"), ("include", "maybe")]
    # zincirsiz: yalnızca ana model
    gw2 = FakeGateway(answer)
    assert ai_layer.run(gw2, {"main": ch["main"]}, SPEC, ITEMS)["escalated"] == 0 and len(gw2.calls) == 1


def test_openai_schema_fallback(monkeypatch):
    """OpenAI uyumlu servis response_format'ı reddederse (HTTP 400) şemasız denenir ve bir daha gönderilmez."""
    sent = []

    def req(url, headers, body=None, timeout=0):
        sent.append(body)
        if "response_format" in body:
            raise ai.HTTPError("HTTP 400: response_format not supported", 400)
        return {"choices": [{"message": {"content": '{"results": []}'}}]}
    monkeypatch.setattr(ai, "_request", req)
    monkeypatch.setattr(ai, "_NO_SCHEMA", set())
    p = {"kind": "openai", "base_url": "http://lm", "model": "m", "cloud": False}
    assert ai.generate(p, "x", schema={"type": "object"})["text"] == '{"results": []}'
    assert ["response_format" in b for b in sent] == [True, False]
    ai.generate(p, "x", schema={"type": "object"})
    assert "response_format" not in sent[-1] and len(sent) == 3
    g = {"kind": "gemini", "base_url": "http://g", "model": "flash", "api_key": "k"}
    monkeypatch.setattr(ai, "_request", lambda url, headers, body=None, timeout=0: sent.append(body)
                        or {"candidates": [{"content": {"parts": [{"text": "{}"}]}}]})
    ai.generate(g, "x", schema={"type": "object"})
    assert sent[-1]["generationConfig"]["responseJsonSchema"] == {"type": "object"}


def test_routing_upper_and_second(client):
    a = client.post("/api/ai/providers", json={"values": {"preset": "ollama", "model": "small"}}).json()["providers"][-1]["id"]
    b = client.post("/api/ai/providers", json={"values": {"preset": "ollama", "model": "big"}}).json()["providers"][-1]["id"]
    try:
        v = client.put("/api/ai/routing", json={"default": a, "tasks": {}, "upper": {"ta_screen": b, "keywords": b},
                                                 "second": {"lang": b}}).json()
        assert v["upper"] == {"ta_screen": b} and v["second"] == {"lang": b} and "ta_screen" in v["layered"]
        import api_ai
        assert api_ai.chain_ids("ta_screen") == {"main": a, "upper": b, "second": None}
        v = client.put("/api/ai/routing", json={"default": a, "tasks": {}}).json()   # gönderilmezse korunur
        assert v["upper"] == {"ta_screen": b}
        v = client.delete(f"/api/ai/providers/{b}").json()
        assert v["upper"] == {} and v["second"] == {}
    finally:
        for pid in (a, b):
            client.delete(f"/api/ai/providers/{pid}")


# --- altın set ---------------------------------------------------------------------------------------------------------

def test_gold_parse():
    items, bad = gold.parse("https://doi.org/10.9999/FAKE.1.\nPMID: 123\n 456 \nnot an id\n10.9999/fake.1; 0789")
    assert items == [{"kind": "doi", "value": "10.9999/fake.1"}, {"kind": "pmid", "value": "123"},
                     {"kind": "pmid", "value": "456"}, {"kind": "pmid", "value": "789"}]
    assert bad == ["not an id"]
    with pytest.raises(Exception):
        gold.parse("\n".join(str(i) for i in range(1, gold.MAX_ITEMS + 2)))


def test_gold_report_and_step_snapshot(client, db, fake):
    fake.reset([article(i) for i in range(1, 4)])
    pid = _research(client, db, None)
    fake.reset([article(9)])
    run_search(client)                                  # kütüphanede var, araştırmada yok
    r = client.put(f"/api/research/{pid}/gold", json={"text": "10.9999/fake.1\n10.9999/fake.2\n10.9999/fake.9\nPMID 99999999\nxyz"})
    assert r.status_code == 200, r.text
    g = r.json()
    assert g["unrecognized"] == ["xyz"] and (g["total"], g["in_pool"], g["lost"], g["not_found"]) == (4, 2, 0, 2)
    assert [x["state"] for x in g["items"]] == ["in", "in", "not_in_research", "missing"]
    assert g["items"][0]["title"].lower().startswith("distinct study number 1")
    steps = {s["key"]: s["state"] for s in client.get(f"/api/research/{pid}").json()["steps"]}
    assert steps["merge"] == "done"                     # altın set adımları güncellenmeli yapmaz
    _exclude(db, pid, "10.9999/fake.2")                 # auto / year
    g = client.get(f"/api/research/{pid}/gold").json()
    lost = g["items"][1]
    assert g["lost"] == 1 and lost["state"] == "out" and lost["line"]["label"] == "Tarih aralığı dışında"
    snap = client.get(f"/api/research/{pid}/pool").json()
    assert snap["gold"]["lost"] == 1 and snap["gold"]["lost_items"][0]["value"] == "10.9999/fake.2"
    assert snap["ai"] == []
    # adım tamamlanınca anlık istatistiğe yazılır
    client.put(f"/api/research/{pid}/steps/merge", json={"data": {"roles": {}}, "complete": True})
    merge = next(s for s in client.get(f"/api/research/{pid}").json()["steps"] if s["key"] == "merge")
    assert merge["data"]["prisma_snapshot"]["gold"]["total"] == 4
    with db.connect() as conn:
        ev = conn.execute("SELECT data FROM research_events WHERE project_id = %s AND action = 'gold'", (pid,)).fetchone()
    assert ev["data"] == {"n": 4}
    assert client.get("/api/research/99999/gold").status_code == 404
    assert client.put(f"/api/research/{pid}/gold", json={"text": ""}).json()["total"] == 0


def test_ai_usage_in_snapshot(client, db, fake):
    fake.reset([article(1), article(2)])
    pid = _research(client, db, None)
    with db.connect() as conn:
        rid = conn.execute("SELECT id FROM records ORDER BY id LIMIT 1").fetchone()["id"]
        conn.execute("""INSERT INTO research_ai_suggestions (project_id, record_id, stage, decision, model, prompt_version)
                        VALUES (%s, %s, 'ta', 'include', 'm1', '4.1.1')""", (pid, rid))
        conn.execute("""INSERT INTO ai_judgments (kind, key, record_id, decision, model, prompt_version)
                        VALUES ('lang', %s, %s, 'keep', 'm2', 'v')""", (str(rid), rid))
    snap = client.get(f"/api/research/{pid}/pool").json()
    assert snap["ai"] == [{"task": "lang", "model": "m2", "prompt_version": "v", "n": 1},
                          {"task": "ta", "model": "m1", "prompt_version": "4.1.1", "n": 1}]


def test_ai_cache_is_derived():
    import backup
    assert "ai_cache" in backup.DERIVED and "ai_cache" in backup.TABLE_ORDER
