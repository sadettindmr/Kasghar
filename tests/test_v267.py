"""2.6.7: yarım kalan yapay zekâ görevinin sürdürülmesi, h'de geri çekilmişlerin onayla havuzdan dışlanması, 2.6.6
geçişinde "tamamlandı" yazılmış dil adımının güncellenmeli olması, tek taramalı adımlar."""

from __future__ import annotations

from fake_source import article
from helpers import run_search, put_filter


def _put(client, pid, step, data, complete=True):
    return client.put(f"/api/research/{pid}/steps/{step}", json={"data": data, "complete": complete})


def test_resume_interrupted_ai_task(client, db, monkeypatch):
    import api_ai
    started = {}
    monkeypatch.setattr("core._start_task", lambda kind, params, detail=None, **kw: started.update(kind=kind, params=params, **kw) or {"id": kw.get("job_id"), "state": "running"})
    jid = "test-resume-ai-267"
    db.save_job(jid, "task:ai_judge", {"params": {"kind": "lang", "provider": "x"}, "detail": "d", "log": True},
                "interrupted", {"done": 7, "total": 70, "state": {"done": 7}})
    try:
        snap = client.post("/api/ai/judge/lang/resume").json()["task"]
        assert snap["id"] == jid and started["job_id"] == jid and started["state"] == {"done": 7} and started["params"]["kind"] == "lang"
        assert client.post("/api/ai/judge/dup/resume").status_code == 404
        api_ai.drop_interrupted("ai_judge", lambda pr: pr.get("kind") == "lang")
        assert api_ai.interrupted("ai_judge", lambda pr: pr.get("kind") == "lang") is None
    finally:
        with db.connect() as conn:
            conn.execute("DELETE FROM jobs WHERE id = %s", (jid,))


def test_retracted_excluded_in_filter(client, db, fake):
    """4.1.2: geri çekilmiş yayın h. ön elemede dışlanır (aşama auto, neden retracted; eski onaylı dışlama ucu kalktı)."""
    fake.reset([article(i, year=2020) for i in range(1, 4)])
    run_search(client)
    with db.connect() as conn:
        sid = conn.execute("SELECT id FROM searches ORDER BY id DESC LIMIT 1").fetchone()["id"]
    pid = client.post("/api/research", json={"name": "Geri çekilen"}).json()["id"]
    _put(client, pid, "type", {"kind": "review", "design": "systematic"})
    _put(client, pid, "topic", {"topic": "t", "title": "t"})
    _put(client, pid, "question", {"question": "?", "population": "P", "outcome": "O", "year_from": 2015, "year_to": 2025})
    _put(client, pid, "sources", {"types": ["existing"]})
    _put(client, pid, "search", {"sources": [{"kind": "search", "id": sid}]})
    _put(client, pid, "merge", {"roles": {}})
    with db.connect() as conn:
        rid = conn.execute("SELECT record_id FROM research_records WHERE project_id = %s ORDER BY 1 LIMIT 1", (pid,)).fetchone()["record_id"]
        conn.execute("UPDATE records SET retracted = true WHERE id = %s", (rid,))
    assert client.get(f"/api/research/{pid}/retracted").status_code in (404, 405)
    pv = client.post(f"/api/research/{pid}/screen/preview", json={"criteria": {}}).json()
    assert pv["reasons"] == {"retracted": 1}
    r = put_filter(client, pid).json()
    assert r["current"] == "enrich_light"
    with db.connect() as conn:
        d = conn.execute("""SELECT stage, reason, by_user FROM research_decisions WHERE project_id = %s
                            AND decision = 'exclude'""", (pid,)).fetchall()
    assert [(x["stage"], x["reason"], x["by_user"]) for x in d] == [("auto", "retracted", False)]


def test_single_scan_ui(client):
    js = client.get("/research.js").text
    assert "const single = subs.length === 1" in js and "Taramayı başlat" in js and "/retracted/exclude" not in js
    judge = client.get("/ai-judge.js").text
    assert "20 (deneme)" not in judge and "/resume`" in judge and "Yapay zekâya gönderilmeyenler" in judge
