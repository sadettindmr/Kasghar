"""2.6.0: yapay zekâ görevleri (e. anahtar kelime önerisi, o. başlık-özet tarama önerileri), bağlam penceresi,
Admin'de Sağlayıcı ekle alt bölümü. Gerçek model çağrılmaz: ai.generate sahte yanıt döndürür."""

from __future__ import annotations

import json
import re

import pytest

import ai
import ai_layer
import ai_tasks
from helpers import wait_for
from test_v246 import _to_screening


# --- saf kurallar ---------------------------------------------------------------------------------------------------

def test_context_window_and_json_parsing():
    assert ai.ctx_tokens({"kind": "ollama"}) == 8192 and ai.ctx_tokens({"kind": "ollama", "ctx": 16384}) == 16384
    assert ai.ctx_tokens({"kind": "gemini"}) == 1_000_000
    assert ai.input_budget({"kind": "ollama", "ctx": 8192}, 500) == (8192 - 500 - 400) * 3
    assert ai_layer.loads('```json\n{"a": 1}\n```') == {"a": 1}
    with pytest.raises(ai.AIError):                      # 4.1.1 serbest metinden JSON kurtarılmaz
        ai_layer.loads('Sure! {"a": [1, 2]} hope it helps')
    p = ai.clean_provider({"preset": "ollama", "model": "m"})
    assert p["ctx"] == 8192                                     # Ollama hazır ayarı: num_ctx açıkça gönderilir
    assert ai.clean_provider({"preset": "ollama", "model": "m", "ctx": None})["ctx"] is None
    with pytest.raises(ai.AIError):
        ai.clean_provider({"preset": "ollama", "ctx": 100})


def test_ollama_request_sends_num_ctx_think_off_and_json(monkeypatch):
    sent = {}
    monkeypatch.setattr(ai, "_request", lambda url, headers, body=None, timeout=0: sent.update(url=url, body=body)
                        or {"message": {"content": "{}"}, "prompt_eval_count": 1, "eval_count": 1})
    ai.generate({"kind": "ollama", "base_url": "http://x", "model": "qwen", "ctx": 12288}, "hi", json_mode=True)
    assert sent["url"].endswith("/api/chat") and sent["body"]["options"]["num_ctx"] == 12288
    assert sent["body"]["think"] is False and sent["body"]["format"] == "json"
    assert sent["body"]["keep_alive"] == ai.KEEP_ALIVE_ONCE                 # tek seferlik istekte bellek kısa sürede boşalır
    ai.generate({"kind": "ollama", "base_url": "http://x", "model": "qwen"}, "hi", schema={"type": "object"})
    assert sent["body"]["format"] == {"type": "object"}                       # 4.1.1 yanıt şeması Ollama format'ında


def test_screen_and_keyword_parsers():
    reasons = ai_tasks.screen_reasons({"off_topic": "x", "other": "y"}, ["Animal studies"])
    assert "crit:Animal studies" in reasons
    spec = ai_tasks.screen_spec({"question": "Q"}, {"title": "T"}, reasons)
    got, bad = ai_layer.parse(spec, json.dumps({"results": [
        {"id": 1, "decision": "exclude", "reason": "bogus", "confidence": 1.7, "rationale": "r"},
        {"id": 2, "decision": "INCLUDE", "confidence": "0.4"},
        {"id": 3, "decision": "keep"},             # bilinmeyen karar: şemaya uymaz
        {"id": 77, "decision": "include"}]}), [1, 2, 3])   # bilinmeyen kimlik
    assert not bad and set(got) == {1, 2}
    assert got[1]["reason"] == "other" and got[1]["confidence"] == 1.0           # bilinmeyen neden: other; güven sınıra
    f, data = ai_tasks.finalize_screen(got[2])
    assert f == {"decision": "include", "reason": None, "confidence": 0.4, "rationale": "", "design": None}
    assert ai_layer.parse(spec, '{"decision": "maybe"}', [5])[0][5]["decision"] == "maybe"   # tek eser, kimliksiz
    assert ai_tasks.finalize_screen(None)[0]["decision"] == "maybe"
    kw = ai_tasks.parse_keywords('{"groups": [{"concept": "Sepsis", "terms": ["sepsis", "Sepsis", "septic shock"], "mesh": ["Sepsis"]},'
                                 ' {"concept": "Empty", "terms": []}], "advice": "ok"}')
    assert kw["groups"] == [{"concept": "Sepsis", "terms": ["sepsis", "septic shock"], "mesh": ["Sepsis"]}] and kw["advice"] == "ok"
    assert '"groups": [{"concept"' in ai_tasks.keywords_system()                  # biçim satırı şemadan
    sysmsg = spec.full_system()
    assert "adults" not in sysmsg and "Animal studies" in sysmsg and "maybe" in sysmsg and '"quote"' in sysmsg
    item = ai_tasks.screen_item_ask({"id": 9, "title": "A", "abstract": "word " * 5000}, ai_tasks.screen_per(4000, 1))
    assert item["id"] == 9 and len(item["text"]) < 4000 and item["sources"][0] == "A"


# --- uç noktalar ve görev -------------------------------------------------------------------------------------------

@pytest.fixture
def fake_ai(client, monkeypatch):
    calls = []

    def generate(p, prompt, system=None, max_tokens=512, temperature=0.2, json_mode=False, keep_alive=None, schema=None):
        calls.append({"prompt": prompt, "system": system, "json": json_mode or schema is not None, "schema": schema})
        if "concept groups" in prompt:
            return {"text": json.dumps({"groups": [{"concept": "Sepsis", "terms": ["sepsis", "septic shock"], "mesh": ["Sepsis"]},
                                                   {"concept": "AI", "terms": ["machine learning", "deep learning"]}],
                                        "advice": "Add more synonyms."}), "input_tokens": 10, "output_tokens": 10}
        found = re.findall(r"\[id (\d+)\]\nTitle: ([^\n]+)", prompt)
        # dışlama önerisi başlıktan birebir alıntıyla (4.1.1: alıntısız dışlama "maybe" olur)
        res = [{"id": int(i), "decision": "exclude" if n == 0 else "include", "reason": "population" if n == 0 else None,
                "quote": title.split(" ")[0] + " " + title.split(" ")[1] if n == 0 else None,
                "confidence": 0.95 if n == 0 else 0.6, "rationale": "test"} for n, (i, title) in enumerate(found)]
        return {"text": json.dumps({"results": res}), "input_tokens": 10, "output_tokens": 10}
    monkeypatch.setattr(ai, "generate", generate)
    monkeypatch.setattr(ai, "unload", lambda p: calls.append({"unload": p["model"]}))
    view = client.post("/api/ai/providers", json={"values": {"preset": "ollama", "model": "fake-model"}}).json()
    pid = next(p["id"] for p in view["providers"] if p["model"] == "fake-model")
    old_default = view["default"]
    client.put("/api/ai/routing", json={"default": pid, "tasks": {}})
    yield calls
    client.delete(f"/api/ai/providers/{pid}")
    if old_default and old_default != pid:
        client.put("/api/ai/routing", json={"default": old_default, "tasks": {}})


def test_keyword_suggestion(client, db, fake, fake_ai):
    pid = _to_screening(client, db, fake, n=3)
    r = client.post(f"/api/research/{pid}/ai/keywords", json={"groups": []})
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["model"] == "fake-model" and [g["concept"] for g in d["groups"]] == ["Sepsis", "AI"]
    assert fake_ai[-1]["json"] and "Population: P" in fake_ai[-1]["prompt"]   # c. adımının PICOTS'u istemde
    with db.connect() as conn:
        ev = conn.execute("SELECT data FROM research_events WHERE project_id = %s AND action = 'ai_suggest'", (pid,)).fetchone()
    assert ev["data"]["model"] == "fake-model" and ev["data"]["prompt_version"] == ai_tasks.PROMPT_VERSION


def test_screening_suggestions_task_and_apply(client, db, fake, fake_ai):
    pid = _to_screening(client, db, fake, n=6)
    base = f"/api/research/{pid}/ai/screen/ta"
    st = client.get(base).json()
    assert st["pending"] == 6 and st["suggested"] == 0 and st["provider"]["model"] == "fake-model"
    r = client.post(base, json={"limit": 4, "batch": 2})
    assert r.status_code == 200, r.text
    wait_for(lambda: client.get(base).json()["task"]["state"] != "running")
    st = client.get(base).json()
    assert st["suggested"] == 4 and st["pending"] == 2 and st["task"]["result"]["done"] == 4
    assert st["open"] == {"include": 2, "maybe": 0, "exclude": 2} and st["open_high"]["exclude"] == 2
    last = [c for c in fake_ai if "system" in c][-1]
    assert "Exclusion reason codes" in last["system"] and "Animal studies" in last["system"]
    assert {"unload": "fake-model"} in fake_ai                              # görev bitince yerel model boşaltılır
    # öneri kartlarda görünür; karar değildir
    items = client.get(f"/api/research/{pid}/screen/ta/items").json()["items"]
    with_ai = [x for x in items if x["ai"]]
    assert len(with_ai) == 4 and with_ai[0]["ai"]["model"] == "fake-model"
    assert client.get(f"/api/research/{pid}/screen/ta/summary").json()["undecided"] == 6
    # kalanlar: ikinci çalıştırma yalnızca önerisi olmayanları sorar
    client.post(base, json={})
    wait_for(lambda: client.get(base).json()["task"]["state"] != "running")
    assert client.get(base).json()["pending"] == 0
    # 4.3.3: p.'de toplu uygulama yok (aktif öğrenme); seçilen eserlerde yüksek güvenli Hariç önerileri uygulanır
    assert client.post(f"{base}/apply", json={"decision": "exclude", "min_confidence": 0.9}).status_code == 422
    sel = [x["record_id"] for x in client.get(f"/api/research/{pid}/screen/ta/items").json()["items"]]
    r = client.post(f"{base}/apply", json={"record_ids": sel, "decision": "exclude", "min_confidence": 0.9}).json()
    assert r["changed"] == 4 and r["exclude"] == 4 and r["reasons"] == {"population": 4}
    with db.connect() as conn:
        notes = {x["note"] for x in conn.execute("SELECT note FROM research_decisions WHERE project_id = %s AND stage = 'ta'", (pid,))}
    assert all(n.startswith("AI suggestion accepted (fake-model") for n in notes)
    assert client.post(f"{base}/apply", json={"record_ids": sel, "decision": "exclude", "min_confidence": 0.9}).status_code == 404   # kalmadı
    # tek eser: kart üzerinden
    one = next(x for x in client.get(f"/api/research/{pid}/screen/ta/items").json()["items"] if x["ai"])
    r = client.post(f"{base}/apply", json={"record_ids": [one["record_id"]]}).json()
    assert r["changed"] == 1 and r["include"] == 1


def test_ai_screen_requires_provider_with_model_and_data_consent(client, db, fake, monkeypatch):
    pid = _to_screening(client, db, fake, n=2)
    view = client.post("/api/ai/providers", json={"values": {"preset": "custom", "base_url": "https://example.invalid/v1",
                                                             "model": "m", "cloud": True, "allow_data": False}}).json()
    prov = next(p["id"] for p in view["providers"] if p["base_url"] == "https://example.invalid/v1")
    client.put("/api/ai/routing", json={"default": view["default"], "tasks": {"ta_screen": prov}})
    try:
        r = client.post(f"/api/research/{pid}/ai/screen/ta", json={"limit": 1})
        assert r.status_code == 409 and "onayı" in r.json()["detail"]
    finally:
        client.delete(f"/api/ai/providers/{prov}")


def test_static_ui_wiring(client):
    js = client.get("/research.js").text
    assert "/ai/keywords" in js and "/ai/screen/" in js and "Öneriyi uygula (A)" in js
    ai_js = client.get("/ai-settings.js").text
    assert "addNode: addRoot" in ai_js and "Bağlam penceresi (belirteç)" in ai_js
    admin = client.get("/admin").text
    assert 'id: "ai-add"' in admin and "open.has(b.dataset.parent)" in admin
    assert '"ready"' in json.dumps(client.get("/api/ai").json()) and "ta_screen" in client.get("/api/ai").json()["ready"]
