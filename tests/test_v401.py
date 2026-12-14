"""4.0.1: araştırmayı bir adımdan yeniden başlatma. Adım ve sonrakiler ilk hâline döner (adım satırları, kararları,
araştırmanın eserleri, puanlar, öneriler, dosyalar, havuz etiketi); protokol (a–d), Kütüphane ve geçmiş korunur."""

from __future__ import annotations

import pytest

import research
from fake_source import article
from test_v314 import _exclude, _research, _work


def _counts(db, pid) -> dict:
    with db.connect() as conn:
        q = lambda sql: conn.execute(sql, (pid,)).fetchone()["n"]
        return {"steps": {r["step"] for r in conn.execute("SELECT step FROM research_steps WHERE project_id = %s", (pid,))},
                "records": q("SELECT count(*) n FROM research_records WHERE project_id = %s"),
                "decisions": q("SELECT count(*) n FROM research_decisions WHERE project_id = %s"),
                "pool": q("SELECT count(*) n FROM research_pool WHERE project_id = %s AND state = 'in'"),
                "similarity": q("SELECT count(*) n FROM research_similarity WHERE project_id = %s"),
                "library": conn.execute("SELECT count(*) n FROM records").fetchone()["n"]}


def test_restart_plan_order_and_limits():
    p = research.restart_plan("sources")
    assert p["steps"][0] == "sources" and "type" not in p["steps"] and p["records"] and p["files"]
    assert p["stages"] == research.STAGES                               # bütün karar aşamaları
    p = research.restart_plan("topic_screen")                           # j'den: g'nin eserleri ve h kararları kalır
    assert not p["records"] and p["stages"] == ["rel", "topic", "lang", "sim", "ta", "retrieval", "ft"]   # 4.1.2 sıra
    assert p["checkpoints"] == ["topic_screen", "topic_ai"] and research.restart_plan("filter")["checkpoints"] == ["filter", "topic_screen", "topic_ai"]   # 4.1.4 A, 4.3.2 B
    assert p["similarity"] and p["kw_scores"] and p["ai_stages"] == ["topic", "leak", "simai", "ta", "ft"]   # 4.1.5 j. öneriler
    for bad in ("type", "keywords", "nope"):
        with pytest.raises(research.StepError):
            research.restart_plan(bad)
    assert set(research.STEP_OF_STAGE) == set(research.STAGES)          # her aşamanın adımı belli
    assert research.catalog()["restart_from"][0] == "sources"


def test_restart_from_sources_resets_research_keeps_protocol_and_library(client, db, fake):
    fake.reset([article(i) for i in range(1, 5)])
    pid = _research(client, db, None)
    _exclude(db, pid, "10.9999/fake.1")
    _exclude(db, pid, "10.9999/fake.2", stage="topic")
    with db.connect() as conn:
        conn.execute("""INSERT INTO research_similarity (project_id, work_id, score, model, qhash)
                        VALUES (%s, %s, 0.5, 'm', 'q')""", (pid, _work(db, "10.9999/fake.3")))
    assert db.pool_count(pid) == 2                                      # havuz kararlarla güncel
    before = _counts(db, pid)
    assert before["records"] == 4 and before["decisions"] == 2 and before["pool"] == 2

    res = client.post(f"/api/research/{pid}/restart", json={"step": "sources"})
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["restarted"]["decisions"] == 2 and body["restarted"]["records"] == 4
    after = _counts(db, pid)
    assert after["steps"] == {"type", "topic", "question"}             # protokol korunur
    assert after["records"] == after["decisions"] == after["pool"] == after["similarity"] == 0
    assert after["library"] == before["library"]                        # Kütüphane'ye dokunulmaz
    steps = {s["key"]: s for s in body["steps"]}
    assert steps["sources"]["state"] == "pending" and steps["question"]["state"] == "done"
    assert body["current"] == "keywords" or body["current"] == "sources"
    assert body["events"][0]["action"] == "restarted"                   # geçmiş korunur, olay eklenir
    assert db.pool_count(pid) == 0


def test_restart_from_later_step_keeps_earlier_decisions(client, db, fake):
    fake.reset([article(i) for i in range(1, 4)])
    pid = _research(client, db, None)
    _exclude(db, pid, "10.9999/fake.1")                                 # h (auto): korunur
    _exclude(db, pid, "10.9999/fake.2", stage="topic")                  # j: silinir
    res = client.post(f"/api/research/{pid}/restart", json={"step": "topic_screen"})
    assert res.status_code == 200, res.text
    c = _counts(db, pid)
    assert c["records"] == 3 and c["decisions"] == 1
    assert db.pool_count(pid) == 2
    assert "merge" in c["steps"]


def test_restart_rejects_protocol_step_and_unknown_research(client, db, fake):
    fake.reset([article(1)])
    pid = _research(client, db, None)
    assert client.post(f"/api/research/{pid}/restart", json={"step": "question"}).status_code == 422
    assert client.post("/api/research/999999/restart", json={"step": "sources"}).status_code == 404
