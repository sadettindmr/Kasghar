"""3.1.4: araştırmanın işleri yalnızca havuzla (hiçbir aşamada dışlanmamış eserler): Veri durumu sayıları, mükerrer ve
ilişki taraması, kimlik / metadata kapsamı (RecordFilter.research_included)."""

from __future__ import annotations

import pytest

import relations as relations_scan
from db import RecordFilter
from fake_source import article
from helpers import run_search

TITLE = "Machine learning models for early sepsis prediction in adult intensive care units"


def _research(client, db, items):
    from test_v2410 import _put
    run_search(client)
    with db.connect() as conn:
        sid = conn.execute("SELECT id FROM searches ORDER BY id DESC LIMIT 1").fetchone()["id"]
    pid = client.post("/api/research", json={"name": "Havuz"}).json()["id"]
    _put(client, pid, "type", {"kind": "review", "design": "systematic"})
    _put(client, pid, "topic", {"topic": "t", "title": "t"})
    _put(client, pid, "question", {"question": "?", "population": "P", "outcome": "O"})
    _put(client, pid, "sources", {"types": ["existing"]})
    _put(client, pid, "search", {"sources": [{"kind": "search", "id": sid}]})
    _put(client, pid, "merge", {"roles": {}})
    return pid


def _exclude(db, pid, doi, stage="auto"):
    with db.connect() as conn:
        conn.execute("""INSERT INTO research_decisions (project_id, record_id, stage, decision, reason)
                        SELECT %s, id, %s, 'exclude', 'year' FROM records WHERE doi = %s""", (pid, stage, doi))


def _work(db, doi):
    with db.connect() as conn:
        return conn.execute("SELECT work_id FROM records WHERE doi = %s", (doi,)).fetchone()["work_id"]


def test_pool_scope_for_metrics_duplicates_and_filters(client, db, fake):
    fake.reset([article(1, title=TITLE), article(2, title=TITLE + "."), article(3), article(4, abstract=None)])
    pid = _research(client, db, None)
    m = client.get(f"/api/research/{pid}/prep/metrics").json()
    assert m["works"] == 4 and m["no_abstract"] == 1
    r = db.scan_duplicates(lambda *a: None, lambda: False, research_id=pid)
    assert r["scoped"] == 4 and r["pairs"] == 1                       # 1 ve 2 benzer başlık
    _exclude(db, pid, "10.9999/fake.2")
    _exclude(db, pid, "10.9999/fake.4")
    m = client.get(f"/api/research/{pid}/prep/metrics").json()
    assert m["works"] == 2 and m["no_abstract"] == 0                  # Veri durumu yalnızca havuzdan
    r = db.scan_duplicates(lambda *a: None, lambda: False, research_id=pid)
    assert r["scoped"] == 2 and r["pairs"] == 0                       # dışlanan eser taranmaz, aday da olmaz
    with db.connect() as conn:
        assert db.research_works(conn, pid, {_work(db, "10.9999/fake.1"), _work(db, "10.9999/fake.2")}) \
            == {_work(db, "10.9999/fake.1")}
    ids = {r["doi"] for r in client.get("/api/records", params={"research_id": pid, "research_included": 1,
                                                                 "page_size": 50}).json()["items"]}
    assert ids == {"10.9999/fake.1", "10.9999/fake.3"}
    f = RecordFilter(research_id=pid, research_included=True)
    assert f.research_included


def test_later_include_decision_returns_work_to_pool(client, db, fake):
    fake.reset([article(1), article(2)])
    pid = _research(client, db, None)
    _exclude(db, pid, "10.9999/fake.2")
    assert client.get(f"/api/research/{pid}/prep/metrics").json()["works"] == 1
    with db.connect() as conn:                                        # aynı aşamada sonradan dahil kararı
        conn.execute("""UPDATE research_decisions SET decision = 'include', decided_at = now()
                        WHERE project_id = %s""", (pid,))
    assert client.get(f"/api/research/{pid}/prep/metrics").json()["works"] == 2


def test_relations_scan_only_in_pool(client, db, fake):
    fake.reset([article(1, title=TITLE, type="posted-content", container="medRxiv"),
                article(2, title=TITLE, year=2021), article(3)])
    pid = _research(client, db, None)
    with db.connect() as conn:
        pre = conn.execute("SELECT count(*) AS n FROM records WHERE is_preprint").fetchone()["n"]
    _exclude(db, pid, "10.9999/fake.2")
    st = relations_scan.scan(db, lambda *a: None, lambda: False, research_id=pid)
    assert st["research_id"] == pid and st["preprints"] == 0          # yayımlanmış sürüm havuzda değil
    if pre:
        with db.connect() as conn:
            conn.execute("DELETE FROM research_decisions WHERE project_id = %s", (pid,))
        st = relations_scan.scan(db, lambda *a: None, lambda: False, research_id=pid)
        assert st["preprints"] == 1


def test_terminate_orphans_only_other_instances(db):
    import psycopg
    import db as dbmod
    other = psycopg.connect(db.url, application_name="kasghar:eskisurec")
    mine = psycopg.connect(db.url, application_name=dbmod.INSTANCE)
    try:
        assert db.terminate_orphans() >= 1
        with pytest.raises(psycopg.OperationalError):
            other.execute("SELECT 1")
        assert mine.execute("SELECT 1").fetchone()[0] == 1           # bu sürecin bağlantısına dokunulmaz
    finally:
        other.close(); mine.close()
