"""4.1.13: PRISMA ölçüte göre — sonraki aşamalarda ön eleme ölçütüyle aynı türden yapılan dışlamalar (yayın türü,
derleme, dil, aynı çalışmanın başka yayını) o ölçütün "taramadan önce çıkarılan" satırında, akış toplamları tutarlı."""

from __future__ import annotations

import research
from fake_source import article
from helpers import complete_topic, pass_filter, run_search


def _put(client, pid, step, data, complete=True):
    return client.put(f"/api/research/{pid}/steps/{step}", json={"data": data, "complete": complete})


def test_later_criterion_exclusions_join_the_criterion_line(client, db, fake):
    fake.reset([article(i, year=2020) for i in range(1, 6)] + [article(9, year=2001)])
    run_search(client)
    with db.connect() as conn:
        sid = conn.execute("SELECT id FROM searches ORDER BY id DESC LIMIT 1").fetchone()["id"]
    pid = client.post("/api/research", json={"name": "PRISMA"}).json()["id"]
    _put(client, pid, "type", {"kind": "review", "design": "systematic"})
    _put(client, pid, "topic", {"topic": "t", "title": "t"})
    _put(client, pid, "question", {"question": "?", "population": "P", "outcome": "O", "year_from": 2015, "year_to": 2025})
    _put(client, pid, "sources", {"types": ["existing"]})
    _put(client, pid, "search", {"sources": [{"kind": "search", "id": sid}]})
    _put(client, pid, "merge", {"roles": {}})
    with db.connect() as conn:
        rids = [r["record_id"] for r in conn.execute("""SELECT rr.record_id FROM research_records rr JOIN records x ON x.id = rr.record_id
                                                         WHERE rr.project_id = %s AND x.year = 2020 ORDER BY 1""", (pid,))]
        conn.execute("UPDATE records SET retracted = true WHERE id = %s", (rids[0],))
    pass_filter(client, pid)
    complete_topic(client, pid, "sepsis")
    before = client.get(f"/api/research/{pid}/prisma").json()["prisma"]
    assert before["removed_before"] == {"retracted": 1, "date": 1} and before["records_screened"] == 4
    with db.connect() as conn:   # başlık-özette yayın türü, tam metinde dil ve aynı çalışmanın başka yayını
        for rid, stage, reason in ((rids[1], "ta", "publication"), (rids[2], "ft", "language"), (rids[3], "ft", "duplicate")):
            conn.execute("""INSERT INTO research_decisions (project_id, record_id, stage, decision, reason, by_user)
                            VALUES (%s, %s, %s, 'exclude', %s, true)""", (pid, rid, stage, reason))
    p = client.get(f"/api/research/{pid}/prisma").json()["prisma"]
    assert p["removed_before"] == {"retracted": 1, "date": 1, "format": 1, "language": 1, "duplicates": 1}
    assert p["removed_total"] == 5 and p["duplicates_removed"] == 1
    # akış tutarlı: taşınan eserler sonraki kutulara girmez
    assert p["records_screened"] == 1 and p["screened"] == 1 and p["screen_excluded"] == 0 and p["screen_reasons"] == {}
    assert p["sought"] == 1 and p["assessed"] == 1 and p["ft_excluded"] == 0 and p["ft_reasons"] == {}
    assert p["records_screened"] == p["identified"]["total"] - p["removed_total"] or p["identified"]["total"] == 0


def test_snapshot_lines_follow_the_criterion():
    assert research.prisma_line("ta", "publication")[:2] == ("removed", "pubtype")
    assert research.prisma_line("ft", "language")[:2] == ("removed", "language")
    assert research.prisma_line("ft", "duplicate")[:2] == ("removed", "duplicate")
    assert research.prisma_line("topic", "topic_review")[:2] == ("removed", "pubtype")
    assert research.prisma_line("ta", "population")[0] == "screening"


def test_lang_models_menu_and_cached_counts(client, db, monkeypatch):
    """Model menüsü hafif uçtan (ağır sayım yok); dil durumu / dışlama özeti veri değişmedikçe önbellekten."""
    import api_ai_judge
    m = client.get("/api/ai/judge/lang/models").json()
    assert {"millid", "lingua"} <= {x["id"] for x in m["model_choices"]} and "candidates" not in m
    calls = []
    real = api_ai_judge._lang_status
    monkeypatch.setattr(api_ai_judge, "_lang_status", lambda *a: calls.append(1) or real(*a))
    api_ai_judge._lang_cache.clear()
    a = client.get("/api/ai/judge/lang/status").json()
    b = client.get("/api/ai/judge/lang/status").json()
    assert len(calls) == 1 and a["candidates"] == b["candidates"]
    with db.connect() as conn:   # veri değişince (dil işareti eklendi) yeniden sayılır
        w = conn.execute("INSERT INTO works DEFAULT VALUES RETURNING id").fetchone()["id"]
        rid = conn.execute("""INSERT INTO records (source, source_id, work_id, title, meta, raw, bibtex)
                              VALUES ('fake', 'c4113', %s, 't', '{}', '{}', '') RETURNING id""", (w,)).fetchone()["id"]
        conn.execute("""INSERT INTO record_annotations (record_id, kind, value, label, data, origin)
                        VALUES (%s, 'lang', 'und', 'unknown', '{}', 'detect')""", (rid,))
    client.get("/api/ai/judge/lang/status")
    assert len(calls) == 2
    with db.connect() as conn:
        conn.execute("DELETE FROM records WHERE id = %s", (rid,))
    ex = []
    real_ex = api_ai_judge._exclusions
    monkeypatch.setattr(api_ai_judge, "_exclusions", lambda *a: ex.append(1) or real_ex(*a))
    client.get("/api/languages/exclusions")
    client.get("/api/languages/exclusions")
    assert len(ex) == 1


def test_prisma_endpoint_shares_cached_counts(client, db, fake, monkeypatch):
    """PRISMA ucu sağ bölmeyle aynı kalıcı önbelleği kullanır; imzada kural sürümü (research.PRISMA_RULE) var."""
    import api_research
    fake.reset([article(i, year=2020) for i in range(1, 3)])
    run_search(client)
    with db.connect() as conn:
        sid = conn.execute("SELECT id FROM searches ORDER BY id DESC LIMIT 1").fetchone()["id"]
    pid = client.post("/api/research", json={"name": "P"}).json()["id"]
    _put(client, pid, "type", {"kind": "review", "design": "systematic"})
    _put(client, pid, "topic", {"topic": "t", "title": "t"})
    _put(client, pid, "question", {"question": "?", "population": "P", "outcome": "O"})
    _put(client, pid, "sources", {"types": ["existing"]})
    _put(client, pid, "search", {"sources": [{"kind": "search", "id": sid}]})
    _put(client, pid, "merge", {"roles": {}})
    calls = []
    real = api_research._prisma
    monkeypatch.setattr(api_research, "_prisma", lambda *a: calls.append(1) or real(*a))
    a = client.get(f"/api/research/{pid}/prisma").json()["prisma"]
    b = client.get(f"/api/research/{pid}/prisma").json()["prisma"]
    client.get(f"/api/research/{pid}/stats")
    assert len(calls) == 1 and a == b
    with db.connect() as conn:
        assert api_research._stats_sig(conn, pid)[-1] == research.PRISMA_RULE
