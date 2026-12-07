"""3.1.3: literatür taraması geçmişinde eksik kalanlara işaret, PRISMA raporu her taramada (uygulanan işlemlere göre
aşamalar, kaynakların birleştirilmesi istatistikleri, Kasghar'ın rapor metni), rapor metnini yapay zekâya yazdırma,
otomatik eleme şelalesinde ön baskı etiketi."""

from __future__ import annotations

import pytest

import ai
import api_multi
import research
from fake_source import article
from helpers import start_multi, wait_multi


def test_merge_stats_and_report_sections(client, db, fake):
    # 5 ve 6 aynı PMID'li iki ayrı kayıt (aynı kaynakta tekrar): 4 eser, 1 mükerrer
    fake.reset([article(1), article(2), article(3), article(5, pmid="31415"), article(6, pmid="31415")])
    mid = start_multi(client)                                  # prisma bayrağı gönderilmeden de rapor hazır
    r = wait_multi(client, mid)
    assert r["state"] == "done", r
    m = r["summary"]["merge"]
    assert m["records"] == 5 and m["unique_works"] == 4 and m["within_source"] == 1 and m["cross_source"] == 0
    assert m["by_sources"] == {"1": 4} and m["pairs"] == []
    assert r["summary"]["prisma"]["duplicates_removed"] == m["within_source"] + m["cross_source"]
    rep = client.get(f"/api/multi/runs/{mid}/report")
    assert rep.status_code == 200
    html = rep.text
    for part in ("Uygulanan işlemler", "Kaynakların birleştirilmesi", "Rapor metni (Kasghar)",
                 "aynı veritabanında tekrar: 1", "ölçüt uygulanmadı", "Taramadan önce çıkarılan kayıtlar <b>(n = 1)</b>"):
        assert part in html, part
    assert "Rapor metni (yapay zekâ)" not in html


def test_old_run_merge_is_computed_not_written(client, db, fake):
    fake.reset([article(1), article(2)])
    mid = wait_multi(client, start_multi(client))["id"]
    with db.connect() as conn:                                 # 3.1.3 öncesi tarama gibi: özette birleştirme yok
        conn.execute("UPDATE multi_searches SET summary = summary - 'merge' WHERE id = %s", (mid,))
    assert client.get(f"/api/multi/runs/{mid}/report").status_code == 200
    with db.connect() as conn:
        s = conn.execute("SELECT summary FROM multi_searches WHERE id = %s", (mid,)).fetchone()["summary"]
    assert "merge" not in s


def test_incomplete_mark_in_history(client, db, fake):
    fake.reset([article(1), article(2)])
    mid = wait_multi(client, start_multi(client))["id"]
    row = next(x for x in client.get("/api/multi/runs").json() if x["id"] == mid)
    assert row["incomplete"] == [] and "src_summary" not in row
    base = {"state": "done", "src_summary": [{"name": "A", "state": "done", "total": 1000, "fetched": 995}]}
    assert api_multi.incomplete(base) == []                    # %1'den küçük sapma eksik sayılmaz
    assert api_multi.incomplete({**base, "src_summary": [{"name": "A", "state": "done", "total": 1000, "fetched": 900}]}) \
        == ["A: 1.000 sonucun 900 kaydı alındı"]
    assert api_multi.incomplete({**base, "src_summary": [{"name": "A", "state": "interrupted"}]}) == ["A: yarım kaldı"]
    assert api_multi.incomplete({"state": "cancelled", "src_summary": []}) == ["Tarama durduruldu"]
    assert api_multi.incomplete({"state": "running", "src_summary": [{"name": "A", "state": "interrupted"}]}) == []


@pytest.fixture
def fake_ai(client, monkeypatch):
    calls = []

    def generate(p, prompt, system=None, max_tokens=512, temperature=0.2, json_mode=False, keep_alive=None, schema=None):
        calls.append({"prompt": prompt, "system": system})
        return {"text": "## Arama stratejisi\n\n**Arama** 5 kayıt belirledi.\n\n\n\nÇalışma seçimi — belirleme\n\n4 eser kaldı.",
                "input_tokens": 10, "output_tokens": 10}
    monkeypatch.setattr(ai, "generate", generate)
    view = client.post("/api/ai/providers", json={"values": {"preset": "ollama", "model": "fake-model"}}).json()
    pid = next(p["id"] for p in view["providers"] if p["model"] == "fake-model")
    old = view["default"]
    client.put("/api/ai/routing", json={"default": pid, "tasks": {}})
    yield calls
    client.delete(f"/api/ai/providers/{pid}")
    if old and old != pid:
        client.put("/api/ai/routing", json={"default": old, "tasks": {}})


def test_ai_report_text(client, db, fake, fake_ai):
    assert "prisma_report" in client.get("/api/ai").json()["tasks"]
    fake.reset([article(1), article(2), article(3)])
    mid = wait_multi(client, start_multi(client))["id"]
    r = client.post(f"/api/multi/runs/{mid}/report/ai", json={"lang": "en"})
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["model"] == "fake-model" and out["lang"] == "en"
    assert "##" not in out["text"] and "**" not in out["text"] and "\n\n\n" not in out["text"]
    sent = fake_ai[-1]["prompt"]
    assert "English" in sent and '"identified": 3' in sent and "Distinct study" not in sent   # kayıt verisi gönderilmez
    s = client.get(f"/api/multi/runs/{mid}").json()["summary"]
    assert s["ai_report"]["text"] == out["text"] and s["prisma"]["identified"] == 3         # özetin geri kalanı korunur
    html = client.get(f"/api/multi/runs/{mid}/report").text
    assert "Rapor metni (yapay zekâ)" in html and "4 eser kaldı." in html
    assert client.post("/api/multi/runs/999999/report/ai", json={}).status_code == 404


def test_preprint_screen_label_is_clear():
    assert research.SCREEN_REASONS["preprint"] == "Ön baskı (yayımlanmış sürümü yok)"
