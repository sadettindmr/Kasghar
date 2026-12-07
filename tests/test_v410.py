"""4.1.0 (Faz 1, havuz veri modeli): research_pool durum sütunlu (in / out, aşama, neden), tetikleyicilerle güncel;
research_pool_sql ondan okur; kararlar tek deyimde yazılır; PRISMA 2020 kutuları ve filtre başına satırlar
(research.PRISMA_MAP); adım tamamlanınca anlık istatistik; yedekten dönüşte havuz yeniden kurulur."""

from __future__ import annotations

import research
from fake_source import article
from test_v314 import _exclude, _research, _work
from test_v3110 import _pool_live, _pool_tag


def test_prisma_line_mapping():
    assert research.prisma_line("auto", "year") == ("removed", "date", "Tarih aralığı dışında")
    assert research.prisma_line("lang", "anything")[:2] == ("removed", "language")
    assert research.prisma_line("topic", "topic_nomatch")[:2] == ("removed", "keyword")   # anahtar kelime: ilk eleme
    assert research.prisma_line("sim", "sim_low")[:2] == ("screening", "topic_ai")         # YZ konu: Tarama
    assert research.prisma_line("rel", "preprint_published")[:2] == ("removed", "duplicate")
    assert research.prisma_line("ta", "population") == ("screening", "ta:population", "Popülasyon uygun değil")
    assert research.prisma_line("ft", "nonsense")[:2] == ("eligibility", "ft:other")
    assert research.prisma_line("unknown", None)[:2] == ("removed", "other")
    for (stage, _), (box, line) in research.PRISMA_MAP.items():
        assert box in research.PRISMA_BOXES and line in research.PRISMA_LINES and stage in research.STAGES


def test_prisma_snapshot_one_line_per_filter():
    snap = research.prisma_snapshot([{"stage": "auto", "reason": "year", "n": 3}, {"stage": "auto", "reason": "language", "n": 2},
                                     {"stage": "lang", "reason": "x", "n": 4}, {"stage": "sim", "reason": "sim_low", "n": 5}], 10)
    rem = snap["boxes"]["removed"]
    assert rem["total"] == 9 and [x["key"] for x in rem["lines"]] == ["language", "date"]   # dil satırı birleşik: 2 + 4
    assert rem["lines"][0]["n"] == 6
    assert snap["boxes"]["screening"]["lines"] == [{"key": "topic_ai", "label": "Konu uygun değil (YZ destekli)", "n": 5}]
    assert snap["in_pool"] == 10 and snap["excluded"] == 14 and list(snap["boxes"]) == ["removed", "screening"]


def test_pool_endpoint_and_step_snapshot(client, db, fake):
    fake.reset([article(i) for i in range(1, 5)])
    pid = _research(client, db, None)
    merge = client.get(f"/api/research/{pid}").json()
    step = next(s for s in merge["steps"] if s["key"] == "merge")
    assert step["data"]["prisma_snapshot"]["in_pool"] == 4                          # g. tamamlanınca anlık istatistik
    _exclude(db, pid, "10.9999/fake.1")                                     # auto / year
    _exclude(db, pid, "10.9999/fake.2", stage="sim")
    p = client.get(f"/api/research/{pid}/pool").json()
    assert p["in_pool"] == 2 and p["excluded"] == 2
    assert p["boxes"]["removed"]["lines"][0]["key"] == "date" and p["boxes"]["screening"]["total"] == 1
    assert client.get("/api/research/99999/pool").status_code == 404


def test_insert_decisions_single_statement(client, db, fake):
    fake.reset([article(i) for i in range(1, 4)])
    pid = _research(client, db, None)
    with db.connect() as conn:
        rids = [r["id"] for r in conn.execute("SELECT id FROM records ORDER BY id")]
        n = db.insert_decisions(conn, [(pid, r, "auto", "exclude", "year", False, None) for r in rids[:2]])
        assert n == 2
        assert db.insert_decisions(conn, [(pid, rids[0], "auto", "include", None, True, "x")], "nothing") == 0
        assert db.insert_decisions(conn, [(pid, rids[0], "auto", "include", None, True, "x")], "update") == 1
        assert db.insert_decisions(conn, []) == 0
    assert db.pool_count(pid) == 2 and _pool_tag(db, pid) == _pool_live(db, pid)


def test_research_pool_sql_reads_state(client, db, fake):
    fake.reset([article(1), article(2)])
    pid = _research(client, db, None)
    _exclude(db, pid, "10.9999/fake.2")
    sql = research_pool_sql_text()
    assert "research_pool" in sql and "state = 'in'" in sql and "research_decisions" not in sql
    assert _pool_tag(db, pid) == {_work(db, "10.9999/fake.1")}


def research_pool_sql_text() -> str:
    from db import research_pool_sql
    return research_pool_sql("%s")


def test_pool_rebuilt_after_restore(client, db, fake, tmp_path):
    import backup
    fake.reset([article(i) for i in range(1, 4)])
    pid = _research(client, db, None)
    _exclude(db, pid, "10.9999/fake.3", stage="lang")
    before = _pool_tag(db, pid)
    z = tmp_path / "b.zip"
    backup.create(db, z, None, None, False, False)
    backup.restore(db, z, None, None, False)
    assert _pool_tag(db, pid) == before == _pool_live(db, pid) and len(before) == 2
    with db.connect() as conn:
        row = conn.execute("SELECT state, stage FROM research_pool WHERE project_id = %s AND work_id = %s",
                           (pid, _work(db, "10.9999/fake.3"))).fetchone()
    assert (row["state"], row["stage"]) == ("out", "lang")


def test_old_sync_machinery_removed(db):
    with db.connect() as conn:
        assert conn.execute("SELECT to_regclass('public.research_pool_sync') AS t").fetchone()["t"] is None
        assert conn.execute("SELECT to_regclass('public.pool_gen') AS t").fetchone()["t"] is None
    assert not hasattr(db, "sync_research_pool") and not hasattr(db, "pool_count_fresh")
