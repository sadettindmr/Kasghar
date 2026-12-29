"""4.4.26: n. adımından sonraki aşamaların (p., m., s.) adayları çalışma tablosundan (research_pool) ve bu aşamada /
sonrasında kararı olan eserlerden hesaplanır (_rep_cte). Küme, kararların günlüğünden bütün kayıtlarla hesaplanan
kümeyle aynıdır; kontrol noktasında çıkarılmış ama yalnızca bu aşamada dışlanmış eser de aday kalır."""

from __future__ import annotations

import api_research
import research
from fake_source import article
from test_v314 import _exclude, _research, _work


def _reference(db, pid, stage) -> set[int]:
    """Günlükten: araştırmanın eserleri, önceki aşamalarda (aşama başına son kararla) dışlanmamış."""
    prior = research.STAGES[:research.STAGES.index(stage)]
    with db.connect() as conn:
        works = {r["work_id"] for r in conn.execute(
            """SELECT DISTINCT x.work_id FROM research_records rr JOIN records x ON x.id = rr.record_id
               WHERE rr.project_id = %s AND x.work_id IS NOT NULL""", (pid,))}
        out = {r["work_id"] for r in conn.execute(
            """SELECT z.work_id FROM (SELECT DISTINCT ON (dx.work_id, d.stage) dx.work_id, d.stage, d.decision
                 FROM research_decisions d JOIN records dx ON dx.id = d.record_id WHERE d.project_id = %s
                 ORDER BY dx.work_id, d.stage, d.decided_at DESC) z
               WHERE z.decision = 'exclude' AND z.stage = ANY(%s)""", (pid, prior))}
    return works - out


def _cand(db, pid, stage) -> set[int]:
    with db.connect() as conn:
        return {r["work_id"] for r in conn.execute(
            f"WITH {api_research._rep_cte(stage)} SELECT work_id FROM cand", (pid, pid))}


def test_stage_candidates_from_pool_match_log(client, db, fake):
    fake.reset([article(i) for i in range(1, 8)])
    pid = _research(client, db, None)
    _exclude(db, pid, "10.9999/fake.1")                      # ön elemede dışlandı
    _exclude(db, pid, "10.9999/fake.2", stage="topic")       # anahtar kelime taramasında
    _exclude(db, pid, "10.9999/fake.3", stage="sim")         # konu benzerliğinde
    _exclude(db, pid, "10.9999/fake.4", stage="ta")          # yalnızca başlık-özette
    _exclude(db, pid, "10.9999/fake.5")                      # ön elemede ve başlık-özette
    _exclude(db, pid, "10.9999/fake.5", stage="ta")
    _exclude(db, pid, "10.9999/fake.6", stage="ft")          # tam metinde
    with db.connect() as conn:                               # kontrol noktası: dışlananların hepsi tablodan çıkar
        assert api_research._checkpoint_remove(conn, pid, "topic_ai") == 6
        assert conn.execute("SELECT count(*) AS n FROM research_pool WHERE project_id = %s",
                            (pid,)).fetchone()["n"] == 1
    for stage in ("sim", "ta", "retrieval", "ft"):
        assert _cand(db, pid, stage) == _reference(db, pid, stage), stage
    w = {i: _work(db, f"10.9999/fake.{i}") for i in range(1, 8)}
    assert _cand(db, pid, "ta") == {w[4], w[6], w[7]}        # 4: çıkarılmış ama yalnızca bu aşamada dışlanmış
    s = client.get(f"/api/research/{pid}/screen/ta/summary").json()
    assert (s["candidates"], s["exclude"], s["undecided"]) == (3, 1, 2)
    items = client.get(f"/api/research/{pid}/screen/ta/items", params={"filter": "exclude"}).json()
    assert [x["work_id"] for x in items["items"]] == [w[4]]
    assert client.get(f"/api/research/{pid}/screen/ft/summary").json()["candidates"] == 2
    # erken aşamalar ve PRISMA sayımı bütün kayıtlarla (eski yol)
    assert _cand(db, pid, "topic") == _reference(db, pid, "topic")


def test_work_id_index_covers_record_ids(db):
    """4.4.27: eser başına kayıt kimlikleri tek dizinden (work_id, id); eski tek sütunlu dizin kalmaz."""
    with db.connect() as conn:
        idx = {r["indexname"]: r["indexdef"] for r in conn.execute(
            "SELECT indexname, indexdef FROM pg_indexes WHERE tablename = 'records'")}
    assert "(work_id, id)" in idx["records_work_id_idx"] and "records_work_idx" not in idx


def test_checkpoint_starts_table_maintenance(client, db, fake, monkeypatch):
    """4.4.28: kontrol noktası çıkarınca çalışma tablosunun bakımı (VACUUM ANALYZE) işlem kaydedildikten sonra başlar;
    eşik ve tablo listesi auto_maintain'de, gerçek bakım yalnızca bu tablolarda."""
    from helpers import pass_filter
    from test_v414 import _to_filter
    calls = []
    monkeypatch.setattr(api_research, "auto_maintain", lambda *a: calls.append(a))
    pid = _to_filter(client, db, fake, [article(1), article(2, year=2001), article(3, year=2002)],
                     year_from=2015, year_to=2025)
    pass_filter(client, pid)
    assert calls == [("Araştırma kontrol noktası", 2, api_research.CHECKPOINT_TABLES, "eser")]
    assert db.vacuum(api_research.CHECKPOINT_TABLES)["tables"] == 4         # + yazma izi (research_decisions izleniyor)


def test_metrics_sig_exact_for_record_writes(client, db, fake):
    """4.4.29: önbellek imzası kayıt içeriğinin değişmesini kaydedilmiş yazma işlemlerinden izler (pg_stat sayacı değil):
    yazma yokken iki okuma aynı, kaydedilmemiş yazma imzayı değiştirmez, kaydedilince değişir; tablo bakımı budar ama
    imza önceki bir değere dönmez."""
    import psycopg
    fake.reset([article(1), article(2)])
    pid = _research(client, db, None)

    def sig():
        with db.connect() as conn:
            return api_research._metrics_sig(conn, pid)
    a = sig()
    assert sig() == a
    with psycopg.connect(db.url) as w:   # ayrı bağlantıda kaydedilmemiş güncelleme (iki deyim, tek iz)
        w.execute("UPDATE records SET year = 1999 WHERE doi = '10.9999/fake.1'")
        w.execute("UPDATE records SET year = 1998 WHERE doi = '10.9999/fake.2'")
        assert sig() == a
        w.commit()
    b = sig()
    assert b != a and sig() == b
    with db.connect() as conn:
        n = conn.execute("SELECT count(*) AS n FROM table_writes WHERE tbl = 'records'").fetchone()["n"]
    db.vacuum(["records"])
    with db.connect() as conn:
        assert conn.execute("SELECT count(*) AS n FROM table_writes WHERE tbl = 'records'").fetchone()["n"] == 1 < n
    assert sig() not in (a, b)


def test_screen_preview_cache_hit_without_writes(client, db, fake, monkeypatch):
    """Aynı ölçütle art arda önizleme yeniden hesaplamaz (imzada gecikmeli sayaç yok); kayıt güncellenince hesaplar."""
    from test_v414 import _to_filter
    pid = _to_filter(client, db, fake, [article(1), article(2, year=2001)], year_from=2015, year_to=2025)
    calls = []
    real = api_research._screen
    monkeypatch.setattr(api_research, "_screen", lambda *a, **k: calls.append(1) or real(*a, **k))
    url = f"/api/research/{pid}/screen/preview"
    for _ in range(5):
        client.post(url, json={"criteria": {}})
    assert len(calls) == 1
    with db.connect() as conn:
        conn.execute("UPDATE records SET year = 2020 WHERE doi = '10.9999/fake.2'")
    assert client.post(url, json={"criteria": {}}).json()["excluded"] == 0 and len(calls) == 2


def test_list_caches_exact_without_pg_stat(client, db, fake):
    """4.4.30: Kütüphane'nin süzgeçli toplamı, filtre sayımları ve dil raporu imzaları yazma izinden (pg_stat sayacı
    değil): yazma yokken aynı, kaydedilmemiş yazmada aynı, kaydedilince (ayrı bağlantıdan da) değişir."""
    import psycopg
    fake.reset([article(1), article(2), article(3)])
    _research(client, db, None)
    with db.connect() as conn:
        def sigs():
            return (db._facets_sig(conn), db.writes_sig(conn, db.TOTAL_TABLES),
                    db.writes_sig(conn, ["record_annotations"]))
        a = sigs()
        assert sigs() == a
        with psycopg.connect(db.url) as w:
            w.execute("UPDATE records SET year = 1990 WHERE doi = '10.9999/fake.3'")
            w.execute("""INSERT INTO record_annotations (record_id, kind, value, label, origin)
                         SELECT id, 'lang', 'en', 'filled', 'test' FROM records WHERE doi = '10.9999/fake.3'""")
            assert sigs() == a
            w.commit()
        b = sigs()
        assert all(x != y for x, y in zip(a, b)) and sigs() == b
    # süzgeçli toplam: art arda istekte önbellekten, kaydedilmiş güncellemeden sonra yeni değer
    db._total_cache.clear()
    q = {"year_from": 1980, "year_to": 1995}
    assert client.get("/api/records", params=q).json()["total"] == 1
    cached = dict(db._total_cache)
    assert client.get("/api/records", params=q).json()["total"] == 1 and dict(db._total_cache) == cached
    with db.connect() as conn:
        conn.execute("UPDATE records SET year = 1991 WHERE doi = '10.9999/fake.2'")
    assert client.get("/api/records", params=q).json()["total"] == 2
    # dil raporu: yazma yokken aynı önbellek
    db.lang_report()
    first = db._lang_report_cache
    db.lang_report()
    assert db._lang_report_cache is first


def test_restore_keeps_write_marks_increasing(db):
    """Geri yükleme yazma izini boşaltmaz ve numaraları sıfırlamaz (imza eski değere dönmez)."""
    import backup
    assert "table_writes" in backup.DERIVED and "table_writes" in backup.KEEP_ON_RESTORE
