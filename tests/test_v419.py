"""4.1.9: İlişkiler sayfası. "Tümünü onayla" listedeki bütün önerileri (arama yazılıysa yalnızca aramaya uyanları)
onaylar; onaylanmış / reddedilmiş ilişkilere dokunmaz. İşaret kümeleri için kısmi dizinler var (özet hızlı)."""

from __future__ import annotations

from fake_source import article
from helpers import run_search


def _seed(client, db, fake):
    titles = ["Sepsis mortality cohort", "Sepsis mortality cohort (preprint)", "Asthma trial in children",
              "Asthma trial in children erratum", "Diabetes registry", "Diabetes registry update"]
    fake.reset([article(i + 1, title=t, year=2015 + i, doi=f"10.9/{i}") for i, t in enumerate(titles)])
    run_search(client)
    with db.connect() as conn:
        ids = [r["id"] for r in conn.execute("SELECT id FROM records ORDER BY id")]
        ins = lambda kind, e, l, st: conn.execute(
            "INSERT INTO relations (kind, earlier_id, later_id, status, origin) VALUES (%s, %s, %s, %s, 'title') "
            "RETURNING id", (kind, e, l, st)).fetchone()["id"]
        rels = {"sepsis": ins("preprint", ids[1], ids[0], "suggested"),
                "asthma": ins("correction", ids[2], ids[3], "suggested"),
                "diab": ins("version", ids[4], ids[5], "dismissed")}
    return rels


def _status(db, rid):
    with db.connect() as conn:
        return conn.execute("SELECT status FROM relations WHERE id = %s", (rid,)).fetchone()["status"]


def test_confirm_all_respects_search_and_status(client, db, fake):
    rels = _seed(client, db, fake)
    r = client.post("/api/relation-actions", json={"action": "confirm", "all_suggested": True, "q": "asthma"})
    assert r.status_code == 200, r.text
    assert r.json()["changed"] == 1
    assert _status(db, rels["asthma"]) == "confirmed" and _status(db, rels["sepsis"]) == "suggested"
    r = client.post("/api/relation-actions", json={"action": "confirm", "all_suggested": True})
    assert r.json()["changed"] == 1
    assert _status(db, rels["sepsis"]) == "confirmed" and _status(db, rels["diab"]) == "dismissed"
    # öneri kalmadı: hata yok, değişen yok
    assert client.post("/api/relation-actions", json={"action": "confirm", "all_suggested": True}).json()["changed"] == 0
    assert db.relation_summary()["suggested"] == 0


def test_selected_bulk_needs_ids_and_touches_only_suggestions(client, db, fake):
    rels = _seed(client, db, fake)
    assert client.post("/api/relation-actions", json={"action": "confirm", "ids": []}).status_code == 422
    r = client.post("/api/relation-actions", json={"action": "confirm", "ids": [rels["sepsis"], rels["diab"]]})
    assert r.json()["changed"] == 1 and _status(db, rels["diab"]) == "dismissed"


def test_edge_ids_match_listed_groups(client, db, fake):
    _seed(client, db, fake)
    listed = {e["id"] for g in db.relation_groups("suggested", 100, 0)["items"] for e in g["edges"]}
    assert set(db.relation_edge_ids("suggested")) == listed and len(listed) == 2


def test_flag_set_partial_indexes_exist(db):
    with db.connect() as conn:
        names = {r["indexname"] for r in conn.execute("SELECT indexname FROM pg_indexes WHERE tablename = 'records'")}
    assert {"records_retracted_idx", "records_notice_idx", "records_preprint_idx"} <= names


# --- ilişki taraması: her eser çifti için tek yön -------------------------------------------------------------------
import relations as rel_scan
from helpers import put_filter


def _two_works(client, db, fake):
    """İki eser, ikisinin de hem ön baskı hem yayın kaydı yok: A yalnızca ön baskı (2020), B yayın (2021)."""
    fake.reset([article(1, title="Lactate clearance in septic shock a cohort", year=2020, doi="10.9/a"),
                article(2, title="Lactate clearance in septic shock a cohort study", year=2021, doi="10.9/b")])
    run_search(client)
    with db.connect() as conn:
        a, b = [r["id"] for r in conn.execute("SELECT id FROM records ORDER BY id")]
        conn.execute("UPDATE records SET is_preprint = (id = %s)", (a,))
    return a, b


def _rels(db):
    with db.connect() as conn:
        return {(r["earlier_id"], r["later_id"], r["status"]) for r in conn.execute(
            "SELECT earlier_id, later_id, status FROM relations")}


def test_collapse_mutual_keeps_one_direction(client, db, fake):
    a, b = _two_works(client, db, fake)
    with db.connect() as conn:
        conn.execute("""INSERT INTO relations (kind, earlier_id, later_id, status, origin, score) VALUES
                        ('preprint', %s, %s, 'suggested', 'title', 0.9), ('preprint', %s, %s, 'suggested', 'title', 0.95)""",
                     (a, b, b, a))
        assert rel_scan.collapse_mutual(conn) == 1
    # ön baskı tarafı yalnızca ön baskı kaydından oluşan eser (benzerliği düşük olsa da)
    assert _rels(db) == {(a, b, "suggested")}


def test_collapse_mutual_drops_suggestion_against_confirmed(client, db, fake):
    a, b = _two_works(client, db, fake)
    with db.connect() as conn:
        conn.execute("""INSERT INTO relations (kind, earlier_id, later_id, status, origin, score) VALUES
                        ('version', %s, %s, 'confirmed', 'crossref', NULL), ('preprint', %s, %s, 'suggested', 'title', 0.9)""",
                     (b, a, a, b))
        assert rel_scan.collapse_mutual(conn) == 1
        # reddedilen ters yön engel değil; onaylanan ve reddedilen öneriler silinmez
        conn.execute("UPDATE relations SET status = 'dismissed'")
        assert rel_scan.collapse_mutual(conn) == 0
    assert _rels(db) == {(b, a, "dismissed")}


def test_one_direction_picks_single_pair_and_skips_linked(client, db, fake):
    a, b = _two_works(client, db, fake)
    with db.connect() as conn:
        w = {r["id"]: r["work_id"] for r in conn.execute("SELECT id, work_id FROM records")}
        pairs = [{"earlier": a, "later": b, "ew": w[a], "lw": w[b], "sim": 0.8},
                 {"earlier": b, "later": a, "ew": w[b], "lw": w[a], "sim": 0.99}]
        out = rel_scan.one_direction(conn, pairs)
        assert [(p["earlier"], p["later"]) for p in out] == [(a, b)]
        conn.execute("INSERT INTO relations (kind, earlier_id, later_id, status, origin) VALUES ('version', %s, %s, 'confirmed', 'crossref')", (b, a))
        assert rel_scan.one_direction(conn, pairs) == []


def test_scan_suggests_preprint_once(client, db, fake):
    a, b = _two_works(client, db, fake)
    rel_scan.scan(db, lambda *x: None, lambda: False, full=True)
    pre = {(e, l) for e, l, st in _rels(db) if st == "suggested"}
    assert pre == {(a, b)}


# --- l. adımı: araştırmanın ilişki önerileri ------------------------------------------------------------------------
def _put(client, pid, step, data):
    return client.put(f"/api/research/{pid}/steps/{step}", json={"data": data, "complete": True})


def _project(client, db, fake):
    fake.reset([article(1, doi=None, year=2010, title="Old paper one about sepsis bundles in adults"),
                article(2, doi=None, year=2011, title="Old paper two about sepsis bundles in adults erratum"),
                article(3, doi=None, year=2020, title="A preprint on sepsis lactate"),
                article(4, doi=None, year=2021, title="A published study on sepsis lactate"),
                article(5, doi=None, year=2021, title="Correction to a published study on sepsis lactate"),
                article(6, doi=None, year=2021, title="Correction to a published study on sepsis lactate.")])
    run_search(client)
    with db.connect() as conn:
        sid = conn.execute("SELECT id FROM searches").fetchone()["id"]
        ids = [r["id"] for r in conn.execute("SELECT id FROM records ORDER BY id")]
        ins = lambda k, e, l: conn.execute(
            "INSERT INTO relations (kind, earlier_id, later_id, status, origin, score) VALUES (%s, %s, %s, 'suggested', 'title', 0.8) "
            "RETURNING id", (k, e, l)).fetchone()["id"]
        rels = {"out": ins("correction", ids[0], ids[1]), "pre": ins("preprint", ids[2], ids[3]),
                "cor": ins("correction", ids[3], ids[4])}
    pid = client.post("/api/research", json={"name": "İlişki"}).json()["id"]
    _put(client, pid, "type", {"kind": "review", "design": "systematic"})
    _put(client, pid, "topic", {"topic": "t", "title": "t"})
    _put(client, pid, "question", {"question": "?", "population": "P", "outcome": "O", "year_from": 2015, "year_to": 2025})
    _put(client, pid, "sources", {"types": ["existing"]})
    _put(client, pid, "search", {"sources": [{"kind": "search", "id": sid}]})
    _put(client, pid, "merge", {"roles": {}})
    assert put_filter(client, pid).status_code == 200
    return pid, rels


def test_research_relation_actions_scoped_to_pool(client, db, fake):
    pid, rels = _project(client, db, fake)
    listed = client.get(f"/api/research/{pid}/relations", params={"status": "suggested"}).json()
    assert {x["id"] for x in listed["items"]} == {rels["pre"], rels["cor"]}
    # havuz dışındaki ilişki seçilse de değişmez
    r = client.post(f"/api/research/{pid}/relations/actions", json={"action": "dismiss", "ids": [rels["out"], rels["cor"]]})
    assert r.status_code == 200, r.text
    assert r.json()["changed"] == 1 and _status(db, rels["cor"]) == "dismissed" and _status(db, rels["out"]) == "suggested"
    r = client.post(f"/api/research/{pid}/relations/actions", json={"action": "confirm", "all": True}).json()
    assert r["changed"] == 1 and {"excluded_before", "excluded_after"} <= set(r)
    assert _status(db, rels["pre"]) == "confirmed" and _status(db, rels["out"]) == "suggested"
    assert client.post(f"/api/research/{pid}/relations/actions", json={"action": "confirm"}).status_code == 422
    with db.connect() as conn:
        assert conn.execute("SELECT count(*) AS n FROM research_events WHERE project_id = %s AND action LIKE 'relations\\_%%'",
                            (pid,)).fetchone()["n"] == 2


def test_ai_screen_records_lists_open_suggestions(client, db, fake):
    pid, _ = _project(client, db, fake)
    with db.connect() as conn:
        ids = [r["id"] for r in conn.execute("SELECT id FROM records WHERE year >= 2015 ORDER BY id")]
        for rid, dec, conf in ((ids[0], "exclude", 0.95), (ids[1], "include", 0.6)):
            conn.execute("""INSERT INTO research_ai_suggestions (project_id, record_id, stage, decision, confidence, rationale, model)
                            VALUES (%s, %s, 'ta', %s, %s, 'why', 'm')""", (pid, rid, dec, conf))
    d = client.get(f"/api/research/{pid}/ai/screen/ta/records").json()
    assert [x["key"] for x in d["items"]] == [ids[0], ids[1]] and d["items"][0]["judgment"]["rationale"] == "why"
    assert client.get(f"/api/research/{pid}/ai/screen/ta/records", params={"conf": "high"}).json()["total"] == 1
    assert client.get(f"/api/research/{pid}/ai/screen/ta/records", params={"cat": "include"}).json()["items"][0]["key"] == ids[1]
    assert client.get(f"/api/research/{pid}/ai/screen/leak/records").status_code == 404


def test_research_relations_listed_per_work_pair(client, db, fake):
    """Bildirimin iki kaydı aynı esere bağlıysa ilişkileri tek satır; satırın işlemi ikisine de uygulanır."""
    pid, rels = _project(client, db, fake)
    with db.connect() as conn:
        ids = [r["id"] for r in conn.execute("SELECT id FROM records ORDER BY id")]
    assert client.post("/api/duplicates/link", json={"record_a": ids[4], "record_b": ids[5]}).status_code == 200
    with db.connect() as conn:
        extra = conn.execute("INSERT INTO relations (kind, earlier_id, later_id, status, origin, score) "
                             "VALUES ('correction', %s, %s, 'suggested', 'title', 0.8) RETURNING id", (ids[3], ids[5])).fetchone()["id"]
    d = client.get(f"/api/research/{pid}/relations", params={"status": "suggested"}).json()
    row = next(x for x in d["items"] if x["kind"] == "correction")
    assert d["total"] == 2 and row["ids"] == sorted([rels["cor"], extra])
    r = client.post(f"/api/research/{pid}/relations/actions", json={"action": "dismiss", "ids": row["ids"]}).json()
    assert r["changed"] == 2
