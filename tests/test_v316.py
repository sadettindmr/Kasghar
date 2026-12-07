"""3.1.6: mükerrer taraması dar tarama tablosunda (dup_scope), trigram sayısıyla kesin eleme, yılı olmayan aday dalları
ayrı; araştırma içi tarama kaldığı yerden sürer. Sonuçlar eski sorguyla birebir aynı olmalı."""

from __future__ import annotations

import pytest

import backup
from fake_source import article
from helpers import run_search
from test_v314 import _exclude, _research

NEAR = "Machine learning prediction of sepsis mortality in the intensive care unit: a cohort study"


def _cases():
    w = [{"family": "Wang", "given": "L"}]
    return [
        article(1, title=NEAR, authors=w, year=2021),
        article(2, title=NEAR.replace(": a", " - a"), authors=w, year=2022, doi="10.9999/other.2"),
        article(3, title=NEAR, authors=w, year=2021, doi="10.1101/pre.3", type="manuscript",
                publication_types=["preprint"]),                                          # ön baskı
        article(4, title=NEAR + " in adults", authors=w, year=None, doi="10.9999/noyear.4"),  # yılı yok
        article(5, title=NEAR, authors=[{"family": "Smith", "given": "J"}], year=2016, doi="10.9999/old.5"),
        article(6, title=NEAR[:30], authors=w, year=2021, doi="10.9999/short.6"),          # trigram sayısı çok farklı
        article(7, title="Sepsis", authors=w, year=2021, doi="10.9999/tiny.7"),
        article(8, title=NEAR + " with external validation", authors=[], year=2021, doi="10.9999/noauth.8"),
        article(9, title=NEAR.upper(), authors=w, year=2020, doi="10.9999/upper.9"),
    ] + [article(i) for i in range(10, 30)]


def _pairs(db):
    with db.connect() as conn:
        return {(r["record_a"], r["record_b"], round(r["score"], 4)) for r in conn.execute("SELECT * FROM dup_pairs")}


def _rows(rows):
    return sorted((r["a"], r["b"], round(r["sim"], 5), r["same_year"], r["same_author"], r["len"]) for r in rows)


def test_scope_query_matches_records_query(client, db, fake):
    """Dar tablodaki sorgu (trigram sayısı elemesi dahil) records üzerindeki sorguyla aynı çiftleri bulur."""
    fake.reset(_cases())
    run_search(client)
    with db.connect() as conn:
        db._build_dup_scope(conn, "test:1", "TRUE", {})
        ids = [r["id"] for r in conn.execute("SELECT id FROM dup_scope ORDER BY id")]
        old = conn.execute(db.DUP_SQL, {"ids": ids, "min": 0.8}).fetchall()
        new = conn.execute(db.DUP_SCOPE_SQL, {"ids": ids, "min": 0.8}).fetchall()
        for lo in (0.3, 0.5):   # düşük eşikte de (trigram elemesi kesin üst sınır)
            assert _rows(conn.execute(db.DUP_SQL, {"ids": ids, "min": lo}).fetchall()) == \
                _rows(conn.execute(db.DUP_SCOPE_SQL, {"ids": ids, "min": lo}).fetchall())
    db._drop_dup_scope()
    assert old and _rows(old) == _rows(new)


def test_trigram_bound_is_exact(db):
    """similarity(a, b) ≤ min(|A|, |B|) / max(|A|, |B|): eleme hiçbir çifti kaçırmaz."""
    with db.connect() as conn:
        rows = conn.execute("""
            WITH t(s) AS (VALUES ('machine learning sepsis'), ('machine learning sepsis prediction'), ('sepsis'),
                                 ('a'), ('aaaa aaaa'), ('sepsis sepsis sepsis'), ('mortality in icu'), ('icu mortality'))
            SELECT a.s AS a, b.s AS b, similarity(a.s, b.s) AS sim,
                   cardinality(show_trgm(a.s)) AS na, cardinality(show_trgm(b.s)) AS nb FROM t a, t b""").fetchall()
    for r in rows:
        assert r["sim"] <= min(r["na"], r["nb"]) / max(r["na"], r["nb"]) + 1e-6, r


def test_full_scan_same_as_in_memory(client, db, fake):
    fake.reset(_cases())
    run_search(client)
    db.scan_duplicates(lambda *a: None, lambda: False)                  # bellekte, records üzerinde
    expected = _pairs(db)
    res = db.scan_duplicates_resumable(lambda *a: None, lambda: False, {})
    assert expected and _pairs(db) == expected and res["pairs"] == len(expected)
    with db.connect() as conn:
        assert conn.execute("SELECT to_regclass('dup_scope') AS t").fetchone()["t"] is None   # tablo silindi
        assert conn.execute("SELECT count(*) AS n FROM dup_scan_rows").fetchone()["n"] == 0


class Crash(Exception):
    pass


def _dying(after):
    seen = []

    def progress(stage, done, total):
        seen.append(done)
        if len(seen) == after:
            raise Crash()
    return progress, seen


@pytest.mark.parametrize("lose_table", [False, True])
def test_research_scan_resumes(client, db, fake, monkeypatch, lose_table):
    """Araştırma taraması yarıda kesilirse kaldığı yerden sürer; dar tablo kaybolduysa (çökmede UNLOGGED tablo boşalır)
    yeniden kurulur. Sonuç kesintisiz taramayla aynıdır."""
    fake.reset(_cases())
    pid = _research(client, db, None)
    monkeypatch.setattr(type(db), "DUP_CHUNK", 3)
    db.scan_duplicates_research(pid, lambda *a: None, lambda: False, {})
    expected = _pairs(db)
    assert expected
    progress, seen = _dying(5)
    state = {}
    with pytest.raises(Crash):
        db.scan_duplicates_research(pid, progress, lambda: False, state)
    assert state["next_id"] > 0 and state["key"].startswith(f"r{pid}:") and _pairs(db) == expected
    if lose_table:
        with db.connect() as conn:
            conn.execute("TRUNCATE dup_scope")
    stages, starts = [], []
    res = db.scan_duplicates_research(pid, lambda st, d, t: (stages.append(st), starts.append(d)), lambda: False, state)
    assert ("Tarama tablosu hazırlanıyor" in stages) == lose_table
    assert any("kaldığı yerden" in s for s in stages) and max(starts) > 0
    assert _pairs(db) == expected and res["pairs"] == len(expected)
    with db.connect() as conn:
        assert conn.execute("SELECT count(*) AS n FROM dup_scan_rows").fetchone()["n"] == 0
        assert conn.execute("SELECT to_regclass('dup_scope') AS t").fetchone()["t"] is None


def test_research_scan_keeps_pairs_outside_pool_and_other_scans(client, db, fake):
    fake.reset(_cases())
    pid = _research(client, db, None)
    db.scan_duplicates_resumable(lambda *a: None, lambda: False, {})    # kütüphanenin tam taraması
    full = _pairs(db)
    _exclude(db, pid, "10.9999/other.2")
    with db.connect() as conn:                                          # başka bir taramanın yarım parçası
        conn.execute("INSERT INTO dup_scan_rows VALUES ('full:yarim', 1, 2, 0.9, 50, true, true)")
        rid = conn.execute("SELECT id FROM records WHERE doi = '10.9999/other.2'").fetchone()["id"]
    res = db.scan_duplicates_research(pid, lambda *a: None, lambda: False, {})
    after = _pairs(db)
    outside = {p for p in full if rid in p[:2]}
    assert outside and outside <= after                                  # havuz dışındaki öneriler korunur
    with db.connect() as conn:
        import db as dbmod
        n = conn.execute(f"""SELECT count(*) AS n FROM records WHERE norm_title <> ''
                             AND work_id IN ({dbmod.research_pool_sql('%s')})""", (pid,)).fetchone()["n"]
        assert res["scoped"] == n
        assert conn.execute("SELECT count(*) AS n FROM dup_scan_rows WHERE scan_key = 'full:yarim'").fetchone()["n"] == 1
        conn.execute("DELETE FROM dup_scan_rows")


def test_cancelled_research_scan_keeps_pairs(client, db, fake):
    fake.reset(_cases())
    pid = _research(client, db, None)
    db.scan_duplicates_research(pid, lambda *a: None, lambda: False, {})
    before = _pairs(db)
    assert db.scan_duplicates_research(pid, lambda *a: None, lambda: True, {}) == {"cancelled": True}
    assert _pairs(db) == before
    with db.connect() as conn:
        assert conn.execute("SELECT to_regclass('dup_scope') AS t").fetchone()["t"] is None


def test_scope_table_not_in_backup():
    assert "dup_scope" in backup.DERIVED
