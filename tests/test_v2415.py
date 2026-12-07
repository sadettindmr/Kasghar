"""2.4.15: yapay zekâ sağlayıcıları (ağ geçidi, model listesi, hız sınırı; sahte yerel sunucuyla, ağ yok) ve PRISMA
aşamalarının kullanıcının kurallarına göre dağılımı."""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from fake_source import article
from helpers import complete_topic, run_search


class _Fake(BaseHTTPRequestHandler):
    seen: list = []

    def log_message(self, *a):
        pass

    def _send(self, code, body):
        data = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        _Fake.seen.append(("GET", self.path, dict(self.headers)))
        if self.path.startswith("/v1/models"):
            return self._send(200, {"data": [{"id": "fake-small"}, {"id": "fake-large"}]})
        if self.path.startswith("/v1beta/models"):
            return self._send(200, {"models": [
                {"name": "models/gemini-flash-lite-latest", "displayName": "Flash-Lite", "supportedGenerationMethods": ["generateContent"]},
                {"name": "models/gemini-pro-latest", "displayName": "Pro", "supportedGenerationMethods": ["generateContent"]},
                {"name": "models/text-embedding", "supportedGenerationMethods": ["embedContent"]}]})
        self._send(404, {"error": {"message": "not found"}})

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])) or b"{}")
        _Fake.seen.append(("POST", self.path, dict(self.headers), body))
        if self.path == "/v1/chat/completions":
            return self._send(200, {"choices": [{"message": {"content": "OK"}}], "usage": {"prompt_tokens": 7, "completion_tokens": 1}})
        if self.path.endswith(":generateContent"):
            return self._send(200, {"candidates": [{"content": {"parts": [{"text": "OK"}]}}],
                                    "usageMetadata": {"promptTokenCount": 6, "candidatesTokenCount": 1}})
        self._send(404, {"error": {"message": "not found"}})


@pytest.fixture
def fake_ai():
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _Fake)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    _Fake.seen = []
    yield f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()


def test_ai_providers_models_limits_and_routing(client, fake_ai):
    assert client.get("/api/ai").json()["providers"] == []
    # yeni API (OpenAI uyumlu): adres + anahtar; model listesi kaydetmeden alınır
    vals = {"preset": "custom", "name": "Yerel deneme", "base_url": f"{fake_ai}/v1", "api_key": "sk-test-1234567890abcd",
            "cloud": False, "rpm": 2, "rpd": 3}
    m = client.post("/api/ai/models", json={"values": vals}).json()
    assert [x["id"] for x in m["models"]] == ["fake-large", "fake-small"]
    v = client.post("/api/ai/providers", json={"values": {**vals, "model": "fake-small"}}).json()
    p = v["providers"][0]
    assert v["default"] == p["id"] and p["key_set"] and p["key_hint"] == "abcd" and "api_key" not in p
    assert "sk-test" not in json.dumps(client.get("/api/ai").json())          # anahtar arayüze gönderilmez
    # bağlantı testi: Bearer anahtarı, e-posta yok; sayaç ve dakikalık sınır
    r = client.post("/api/ai/test", json={"id": p["id"]}).json()
    assert r["text"] == "OK" and r["used_today"] == 1
    post = [s for s in _Fake.seen if s[0] == "POST"][-1]
    assert post[2]["Authorization"] == "Bearer sk-test-1234567890abcd" and post[3]["model"] == "fake-small"
    assert "@" not in json.dumps(post[2])
    assert client.post("/api/ai/test", json={"id": p["id"]}).status_code == 200
    third = client.post("/api/ai/test", json={"id": p["id"]})
    assert third.status_code == 502 and "dakikalık" in third.json()["detail"]
    # anahtar boş bırakılınca eskisi korunur; günlük sınır
    v = client.put(f"/api/ai/providers/{p['id']}", json={"values": {"rpm": None, "rpd": 2}}).json()
    assert v["providers"][0]["key_set"] and v["providers"][0]["rpd"] == 2
    assert "günlük" in client.post("/api/ai/test", json={"id": p["id"]}).json()["detail"]
    # görev yönlendirme ve silme
    v = client.put("/api/ai/routing", json={"default": p["id"], "tasks": {"ta_screen": p["id"], "bogus": p["id"]}}).json()
    assert v["routing"] == {"ta_screen": p["id"]}
    v = client.delete(f"/api/ai/providers/{p['id']}").json()
    assert v["providers"] == [] and v["default"] is None and v["routing"] == {}


def test_ai_gemini_preset(client, fake_ai):
    import ai
    # hazır Gemini: anahtar zorunlu; model adına göre temkinli ücretsiz katman sınırları
    assert client.post("/api/ai/providers", json={"values": {"preset": "gemini", "base_url": f"{fake_ai}/v1beta"}}).status_code == 422
    vals = {"preset": "gemini", "base_url": f"{fake_ai}/v1beta", "api_key": "AIza-test-key-000000"}
    m = client.post("/api/ai/models", json={"values": vals}).json()
    assert [x["id"] for x in m["models"]] == ["gemini-flash-lite-latest", "gemini-pro-latest"]
    assert m["limits"]["gemini-flash-lite-latest"] == [10, 500] and m["limits"]["gemini-pro-latest"] == [0, 0]
    p = client.post("/api/ai/providers", json={"values": vals}).json()["providers"][0]
    assert (p["model"], p["rpm"], p["rpd"], p["cloud"], p["allow_data"]) == ("gemini-flash-lite-latest", 10, 500, True, False)
    r = client.post("/api/ai/test", json={"id": p["id"]}).json()
    assert r["text"] == "OK"
    post = [s for s in _Fake.seen if s[0] == "POST"][-1]
    assert post[1] == "/v1beta/models/gemini-flash-lite-latest:generateContent" and post[2]["X-Goog-Api-Key"] == "AIza-test-key-000000"
    # bulutta kayıt verisi onayı yoksa görev verisi gönderilmez
    import api_ai
    with pytest.raises(ai.AIError):
        api_ai.gateway.call(api_ai.provider(p["id"]), "title + abstract", "ta_screen", record_data=True)


def test_prisma_stages_follow_rules(client, db, fake):
    """Tanımlama: yalnızca mükerrerler (ve arama kümesi işlemleri); otomatik eleme, konu taraması, geri çekilmiş ve
    başlık-özet dışlamaları Tarama aşamasında."""
    items = [article(1, year=2010), article(2), article(3, title="Unrelated cardiology trial"), article(4), article(5)]
    fake.reset(items)
    run_search(client)
    with db.connect() as conn:
        sid = conn.execute("SELECT id FROM searches").fetchone()["id"]
    pid = client.post("/api/research", json={"name": "P"}).json()["id"]
    put = lambda step, data: client.put(f"/api/research/{pid}/steps/{step}", json={"data": data, "complete": True})
    put("type", {"kind": "review", "design": "systematic"}); put("topic", {"topic": "t", "title": "t"})
    put("question", {"question": "?", "population": "P", "outcome": "O", "year_from": 2015})
    put("sources", {"types": ["existing"]}); put("search", {"sources": [{"kind": "search", "id": sid}]}); put("merge", {"roles": {}})
    complete_topic(client, pid, "sepsis")   # 4.1.2: h. ön eleme ve i. hafif tamamlama da burada
    p = client.get(f"/api/research/{pid}/prisma").json()["prisma"]
    # 2.6.8: otomatik elemenin yıl dışlaması taramadan önce (Tanımlama, kalem kalem); Tarama = konu taraması + başlık-özet
    assert p["records_screened"] == 4 and p["removed_before"] == {"date": 1} and p["removed_total"] == 1
    assert p["screening_excluded"] == 1 and p["auto_excluded"] == 1 and p["topic_excluded"] == 1
    csv = client.get(f"/api/research/{pid}/prisma.csv").text
    assert "Tanımlama,Yayın yılı aralığı dışında,1" in csv and "Tarama,Anahtar kelime taramasında dışlanan" in csv
    stages = client.get("/api/research/catalog").json()["prisma_stages"]
    assert [s["key"] for s in stages] == ["identification", "screening", "eligibility", "included"]
