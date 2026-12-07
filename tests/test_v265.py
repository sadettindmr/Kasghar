"""2.6.5: yerel model yük sınırı — açılışta yapay zekâ görevleri sürdürülmez, tek istek / tek model, istekler arası
bekleme, çalışma saatleri, aşırı yavaşlamada dinlenme."""

from __future__ import annotations

import threading
import time

import pytest

import ai
import api_ai


def test_hours_and_provider_limits():
    assert ai.clean_hours("23-07") == "23-07" and ai.clean_hours(" 9 - 17 ") == "09-17" and ai.clean_hours("") is None
    with pytest.raises(ai.AIError):
        ai.clean_hours("25-07")
    assert ai.in_hours("23-07", 23) and ai.in_hours("23-07", 3) and not ai.in_hours("23-07", 12)
    assert ai.in_hours("09-17", 10) and not ai.in_hours("09-17", 17) and ai.in_hours(None, 12)
    p = ai.clean_provider({"preset": "ollama", "model": "m", "threads": 4, "hours": "23-07"})
    assert p["cooldown"] == ai.COOLDOWN_DEFAULT and p["threads"] == 4 and p["hours"] == "23-07"
    assert ai.clean_provider({"preset": "gemini", "model": "g", "api_key": "k"})["cooldown"] is None
    with pytest.raises(ai.AIError):
        ai.clean_provider({"preset": "ollama", "threads": 0})


def test_ollama_single_model_and_threads(monkeypatch):
    calls = []

    def req(url, headers, body=None, timeout=0):
        calls.append((url.rsplit("/", 1)[-1], body))
        if url.endswith("/api/ps"):
            return {"models": [{"name": "other:7b"}, {"name": "qwen", "context_length": 32768}]}
        return {"message": {"content": "{}"}}
    monkeypatch.setattr(ai, "_request", req)
    ai.generate({"kind": "ollama", "base_url": "http://x", "model": "qwen", "ctx": 8192, "threads": 4}, "hi")
    unloaded = [b["model"] for u, b in calls if u == "generate" and b and b.get("keep_alive") == 0]
    assert unloaded == ["other:7b", "qwen"]          # başka model ve aynı modelin farklı bağlamlı kopyası boşaltıldı
    chat = next(b for u, b in calls if u == "chat")
    assert chat["options"]["num_thread"] == 4


def test_local_provider_one_request_at_a_time(monkeypatch):
    active, peak = [0], [0]

    def gen(*a, **k):
        active[0] += 1
        peak[0] = max(peak[0], active[0])
        time.sleep(0.2)
        active[0] -= 1
        return {"text": "ok"}
    monkeypatch.setattr(ai, "generate", gen)
    g = ai.Gateway(lambda k: None, lambda k, v: None)
    p = {"id": "loc", "name": "L", "base_url": "http://local-lock-test", "cloud": False, "model": "m"}
    ts = [threading.Thread(target=g.call, args=(p, "x", "t")) for _ in range(3)]
    for x in ts:
        x.start()
    for x in ts:
        x.join()
    assert peak[0] == 1


def test_pace_waits_outside_hours_and_guard_slow(monkeypatch):
    monkeypatch.setattr(api_ai, "provider", lambda pid=None, task=None: {"id": "p", "cloud": False, "cooldown": 0, "hours": "23-07"})
    monkeypatch.setattr(api_ai, "_now_hour", lambda: 12)
    monkeypatch.setattr(api_ai.time, "sleep", lambda s: None)
    stages, n = [], [0]

    def cancelled():
        n[0] += 1
        return n[0] > 130          # pencere dışında bekliyor; iptal edilince çıkar
    api_ai.pace({"id": "p"}, lambda st, d, t: stages.append(st), cancelled, 0, 10, first=True)
    assert stages and "Çalışma saatleri dışında" in stages[0]
    # aşırı yavaşlama: ortalama 2 sn, bu istek öğe başına 20 sn → model boşaltılır, dinlenir, süre ortalamaya katılmaz
    unloaded = []
    monkeypatch.setattr(api_ai.ai, "unload", lambda p: unloaded.append(p["model"]))
    monkeypatch.setattr(api_ai, "_speeds", lambda: {"lang|m": 2.0})
    assert api_ai.guard_slow("lang", {"model": "m", "cloud": False}, 200.0, 10, lambda *a: None, lambda: False, 0, 1)
    assert unloaded == ["m"]
    assert not api_ai.guard_slow("lang", {"model": "m", "cloud": False}, 25.0, 10, lambda *a: None, lambda: False, 0, 1)


def test_ai_tasks_not_resumed_at_startup(client, db):
    import main
    jid = "test-ai-resume-0001"
    db.save_job(jid, "task:ai_judge", {"params": {"kind": "lang", "provider": "x"}, "detail": "d", "log": False},
                "running", {"done": 5, "total": 50, "state": {"done": 5}})
    main._resume_interrupted_jobs()
    row = next(r for r in db.jobs_in_state(("interrupted",), "task:ai_judge") if r["id"] == jid)
    assert "kendiliğinden sürdürülmez" in row["error"]
    assert api_ai.interrupted("ai_judge", lambda pr: pr.get("kind") == "lang")["done"] == 5
    with db.connect() as conn:
        conn.execute("DELETE FROM jobs WHERE id = %s", (jid,))
