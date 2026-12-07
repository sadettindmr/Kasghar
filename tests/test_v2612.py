"""2.6.12: yapay zekâ önerilerinde güven süzgeci (listede ve toplu uygulamada ≥ %90 / < %90), k. İlişkili kayıtlarda
yapay zekâ (araştırmanın havuzuyla, ilişki türüne göre ölçütler), otomatik elemede not alanı yok."""

from __future__ import annotations

import ai_judge
import api_ai_judge
import research
from fake_source import article
from helpers import run_search, put_filter
from psycopg.types.json import Jsonb


def _put(client, pid, step, data, complete=True):
    return client.put(f"/api/research/{pid}/steps/{step}", json={"data": data, "complete": complete})


def _judge(conn, kind, key, rec, dec, conf):
    conn.execute("""INSERT INTO ai_judgments (kind, key, record_id, decision, value, confidence, rationale,
                    provider, model, prompt_version, data)
                    VALUES (%s, %s, %s, %s, NULL, %s, 'test', 'p', 'm', %s, %s)""",
                 (kind, key, rec, dec, conf, ai_judge.prompt_version(kind), Jsonb({"cat": dec, "basis": "title_only"})))


def _dup_setup(client, db, fake):
    fake.reset([article(1, doi=None), article(2, doi=None, title="Distinct study number 1 about sepsis biomarkers in adult"),
                article(3, doi=None), article(4, doi=None, title="Distinct study number 3 on sepsis biomarkers in grown adults"),
                article(5, doi=None), article(6, doi=None, title="Distinct study number 5 on sepsis biomarkers among adults")])
    run_search(client)
    with db.connect() as conn:
        ids = [r["id"] for r in conn.execute("SELECT id FROM records ORDER BY id")]
        conn.execute("""INSERT INTO dup_pairs (record_a, record_b, similarity, same_year, same_author, score)
                        VALUES (%s, %s, 0.9, true, true, 0.8), (%s, %s, 0.9, true, false, 0.7),
                               (%s, %s, 0.9, true, false, 0.6)""", tuple(ids))
        db._suggest_cache = None
        _judge(conn, "dup", f"{ids[0]}-{ids[1]}", ids[0], "same", 0.95)
        _judge(conn, "dup", f"{ids[2]}-{ids[3]}", ids[2], "same", 0.6)
    return ids


def test_records_confidence_and_pending_filters(client, db, fake):
    ids = _dup_setup(client, db, fake)
    get = lambda **p: client.get("/api/ai/judge/dup/records", params={"band": "le95", **p}).json()
    assert get()["total"] == 3
    hi, lo = get(conf="high"), get(conf="low")
    assert hi["total"] == 1 and hi["items"][0]["key"] == f"{ids[0]}-{ids[1]}"
    assert lo["total"] == 1 and lo["items"][0]["key"] == f"{ids[2]}-{ids[3]}"
    assert get(cat="pending")["total"] == 1 and get(cat="pending")["items"][0]["judgment"] is None
    assert get(cat="same", conf="low")["total"] == 1
    assert client.get("/api/ai/judge/dup/records", params={"conf": "x"}).status_code == 422


def test_apply_only_low_confidence(client, db, fake):
    ids = _dup_setup(client, db, fake)
    r = client.post("/api/ai/judge/dup/apply", json={"decision": "same", "band": "le95", "min_confidence": 0,
                                                     "max_confidence": 0.9}).json()
    assert r["changed"] == 1
    with db.connect() as conn:
        w = {x["id"]: x["work_id"] for x in conn.execute("SELECT id, work_id FROM records WHERE id = ANY(%s)", (ids[:4],))}
    assert w[ids[2]] == w[ids[3]] and w[ids[0]] != w[ids[1]]   # yalnızca güveni %90'ın altındaki çift bağlandı


def test_relation_prompt_has_type_checks_and_similarity():
    rec = {"title": "T", "year": 2020, "container": "medRxiv", "is_preprint": True, "abstract": None}
    p = ai_judge.item_text("relation", {"id": "7", "kind": "preprint", "score": 0.873, "earlier": rec,
                                        "later": {**rec, "container": "J", "is_preprint": False, "year": 2021}}, 900)
    assert ai_judge.REL_CHECKS["preprint"] in p and "Title similarity: 0.87" in p and "medRxiv · preprint" in p
    assert set(ai_judge.REL_CHECKS) == set(ai_judge.REL_KINDS)
    assert "'Check' line" in ai_judge.SYSTEM["relation"]


def test_relation_candidates_scoped_to_pool_and_auto_endpoint(client, db, fake):
    fake.reset([article(1, doi=None, year=2010), article(2, doi=None, year=2021, title="Other paper about sepsis scores in adults"),
                article(3, doi=None, year=2020, title="A preprint on sepsis lactate"),
                article(4, doi=None, year=2021, title="A published study on sepsis lactate")])
    run_search(client)
    with db.connect() as conn:
        sid = conn.execute("SELECT id FROM searches").fetchone()["id"]
        ids = [r["id"] for r in conn.execute("SELECT id FROM records ORDER BY id")]
        conn.execute("""INSERT INTO relations (kind, earlier_id, later_id, status, origin, score)
                        VALUES ('preprint', %s, %s, 'suggested', 'title', 0.8), ('preprint', %s, %s, 'suggested', 'title', 0.8)""",
                     (ids[0], ids[1], ids[2], ids[3]))
    pid = client.post("/api/research", json={"name": "İlişki"}).json()["id"]
    _put(client, pid, "type", {"kind": "review", "design": "systematic"})
    _put(client, pid, "topic", {"topic": "t", "title": "t"})
    _put(client, pid, "question", {"question": "?", "population": "P", "outcome": "O", "year_from": 2015, "year_to": 2025})
    _put(client, pid, "sources", {"types": ["existing"]})
    _put(client, pid, "search", {"sources": [{"kind": "search", "id": sid}]})
    _put(client, pid, "merge", {"roles": {}})
    assert put_filter(client, pid, note="eski not").status_code == 200   # 4.1.2 h. ön eleme
    with db.connect() as conn:
        rels = {r["earlier_id"]: str(r["id"]) for r in conn.execute("SELECT id, earlier_id FROM relations")}
        # 2010 yılı eleme dışı: ilk ilişkinin önceki kaydı havuzda değil ama sonraki kayıt havuzda → yine aday
        keys = api_ai_judge.candidates(conn, "relation", pid)
        step = conn.execute("SELECT data FROM research_steps WHERE project_id = %s AND step = 'filter'", (pid,)).fetchone()
    assert set(keys) == {rels[ids[0]], rels[ids[2]]}
    assert "note" not in step["data"]   # 2.6.12: ön elemede not alanı yok
    r = client.post(f"/api/research/{pid}/relations/auto").json()
    assert {"confirmed", "excluded", "excluded_before", "excluded_after", "stale"} <= set(r)
    assert research.STAGE_OF_STEP["relations"] == "rel"
