"""4.4.6: mükerrer önerilerinin hesabı hızlandı (pahalı alanlar yalnızca elemeden geçen çiftlerde, yaygın başlık sayımı
md5 diziniyle), eşit puanda seçilen kayıt çifti belirli, sonuç app_state'te kalıcı önbellekte (yeniden başlatmaya
dayanır, önbelleği silen her işlem kalıcı kopyayı da siler)."""

from __future__ import annotations

import json

import db as db_module
from fake_source import article
from helpers import run_search


def _setup(client, db, fake, n=4):
    fake.reset([article(i, doi=None) for i in range(1, n + 1)])
    run_search(client)
    with db.connect() as conn:
        return [r["id"] for r in conn.execute("SELECT id FROM records ORDER BY id")]


def _pairs(conn, rows):
    conn.execute("DELETE FROM dup_pairs")
    for a, b, score in rows:
        conn.execute("""INSERT INTO dup_pairs (record_a, record_b, similarity, same_year, same_author, score)
                        VALUES (%s, %s, 0.9, true, true, %s)""", (a, b, score))


def _stored(db):
    with db.connect() as conn:
        row = conn.execute("SELECT value FROM app_state WHERE key = %s", (db.SUGGEST_KEY,)).fetchone()
    return json.loads(row["value"]) if row else None


def test_persisted_cache_survives_restart_and_is_dropped_on_invalidation(client, db, fake):
    ids = _setup(client, db, fake)
    with db.connect() as conn:
        _pairs(conn, [(ids[0], ids[1], 0.8)])
    db._suggest_cache = None
    with db.connect() as conn:
        first = db._suggestion_pairs(conn)
    assert [(p["record_a"], p["record_b"]) for p in first] == [(ids[0], ids[1])]
    stored = _stored(db)
    assert stored and stored["pairs"] == first and "hidden" in stored
    # yeni süreç (yeniden başlatma): bellek boş, sonuç hesaplanmadan kalıcı kopyadan gelir
    other = db_module.Database(db.url)
    other._suggestion_pairs_compute = lambda conn, sig: (_ for _ in ()).throw(AssertionError("yeniden hesaplandı"))
    with other.connect() as conn:
        assert other._suggestion_pairs(conn) == first
    assert other._suggest_hidden == stored["hidden"]
    # önbelleği silen işlem kalıcı kopyayı da siler
    db._suggest_cache = None
    assert _stored(db) is None


def test_stale_signature_is_recomputed(client, db, fake):
    ids = _setup(client, db, fake)
    with db.connect() as conn:
        _pairs(conn, [(ids[0], ids[1], 0.8)])
        db._suggestion_pairs(conn)
    with db.connect() as conn:   # tarama sonuçları değişti (imza değişir)
        conn.execute("""INSERT INTO dup_pairs (record_a, record_b, similarity, same_year, same_author, score)
                        VALUES (%s, %s, 0.9, true, true, 0.7)""", (ids[2], ids[3]))
    other = db_module.Database(db.url)
    with other.connect() as conn:
        assert len(other._suggestion_pairs(conn)) == 2
    assert len(_stored(db)["pairs"]) == 2


def test_tie_break_is_deterministic(client, db, fake):
    """Aynı eser çiftine eşit puanlı iki kayıt çifti: satır sırasından bağımsız olarak küçük kayıt numaraları seçilir."""
    ids = _setup(client, db, fake, n=3)
    with db.connect() as conn:
        # ids[1] ve ids[2] aynı esere bağlanır; ids[0] ile iki eşit puanlı çift
        w = conn.execute("SELECT work_id FROM records WHERE id = %s", (ids[1],)).fetchone()["work_id"]
        conn.execute("UPDATE records SET work_id = %s WHERE id = %s", (w, ids[2]))
    for order in ([(ids[0], ids[2], 0.8), (ids[0], ids[1], 0.8)], [(ids[0], ids[1], 0.8), (ids[0], ids[2], 0.8)]):
        with db.connect() as conn:
            _pairs(conn, order)
        db._suggest_cache = None
        with db.connect() as conn:
            got = db._suggestion_pairs(conn)
        assert len(got) == 1 and {got[0]["record_a"], got[0]["record_b"]} == {ids[0], ids[1]}


def test_generic_title_and_pages_still_applied(client, db, fake):
    """Yaygın başlık (≥ GENERIC_TITLE_WORKS eser) ve sayfa çelişkisi kuralları hızlandırmadan sonra da geçerli."""
    n = db_module.Database.GENERIC_TITLE_WORKS
    ids = _setup(client, db, fake, n=n + 2)
    with db.connect() as conn:
        conn.execute("UPDATE records SET norm_title = 'editorial' WHERE id = ANY(%s)", (ids[:n],))
        # yaygın başlıklı çift (yıl / yazar aynı değil) gizlenir; uzun başlıklı çift sayfa çelişkisiyle kesin değil
        conn.execute("UPDATE records SET norm_title = %s, year = 2020, first_author = 'x', container = 'j' WHERE id = ANY(%s)",
                     ("a sufficiently long normalised title for certain matching", ids[n:]))
        conn.execute("UPDATE records SET meta = meta || '{\"pages\": \"1-5\"}'::jsonb WHERE id = %s", (ids[n],))
        conn.execute("UPDATE records SET meta = meta || '{\"pages\": \"9-12\"}'::jsonb WHERE id = %s", (ids[n + 1],))
        conn.execute("DELETE FROM dup_pairs")
        conn.execute("""INSERT INTO dup_pairs (record_a, record_b, similarity, same_year, same_author, score)
                        VALUES (%s, %s, 1.0, false, false, 0.9), (%s, %s, 1.0, true, true, 0.9)""",
                     (ids[0], ids[1], ids[n], ids[n + 1]))
    db._suggest_cache = None
    with db.connect() as conn:
        got = db._suggestion_pairs(conn)
    assert db._suggest_hidden["generic_title"] == 1
    assert len(got) == 1 and got[0]["certain"] is False
    with db.connect() as conn:   # sayfalar uyuşunca kesin
        conn.execute("UPDATE records SET meta = meta || '{\"pages\": \"1-5\"}'::jsonb WHERE id = %s", (ids[n + 1],))
    db._suggest_cache = None
    with db.connect() as conn:
        assert db._suggestion_pairs(conn)[0]["certain"] is True


def test_stopped_ai_task_is_resumable(client, db, monkeypatch):
    """4.4.6: kullanıcının durdurduğu, bitmemiş yapay zekâ görevi “Kaldığı yerden devam et” ile aynı iş ve kontrol
    noktasıyla sürer (önceden yalnızca açılışta yarıda kalanlar sürdürülüyordu). Yalnızca kapsamın en son görevi;
    sonra biten görev ya da yeni görev başlarken kapatılan (superseded) görev sürdürülmez."""
    import api_ai
    import time as _t
    started = {}
    monkeypatch.setattr("core._start_task", lambda kind, params, detail=None, **kw:
                        started.update(kind=kind, params=params, **kw) or {"id": kw.get("job_id"), "state": "running"})
    rel = lambda pr: pr.get("kind") == "relation"
    jid, jdone = "test-stop-446", "test-done-446"
    db.save_job(jid, "task:ai_judge", {"params": {"kind": "relation", "provider": "x"}, "detail": "d", "log": True},
                "cancelled", {"done": 5, "total": 9, "state": {"done": 5}, "result": {"cancelled": True}})
    try:
        it = api_ai.interrupted("ai_judge", rel)
        assert it and it["stopped"] is True and (it["done"], it["total"]) == (5, 9)
        assert client.get("/api/ai/judge/relation/status").json()["interrupted"]["stopped"] is True
        snap = client.post("/api/ai/judge/relation/resume").json()["task"]
        assert snap["id"] == jid and started["job_id"] == jid and started["state"] == {"done": 5}
        # sonra biten (aynı kapsamda daha yeni) görev varsa durdurulan sürdürülmez
        _t.sleep(0.01)
        db.save_job(jdone, "task:ai_judge", {"params": {"kind": "relation", "provider": "x"}}, "done", {"done": 9, "total": 9})
        assert api_ai.interrupted("ai_judge", rel) is None
        with db.connect() as conn:
            conn.execute("DELETE FROM jobs WHERE id = %s", (jdone,))
        assert api_ai.interrupted("ai_judge", rel) is not None
        # yeni görev başlarken kapatılır
        api_ai.drop_interrupted("ai_judge", rel)
        assert api_ai.interrupted("ai_judge", rel) is None
        assert client.post("/api/ai/judge/relation/resume").status_code == 404
    finally:
        with db.connect() as conn:
            conn.execute("DELETE FROM jobs WHERE id = ANY(%s)", ([jid, jdone],))


def test_stopped_and_finished_tasks_not_resumable(db):
    """Bitmiş (done == total) durdurulmuş görev ve hata ile biten görev sürdürülmez."""
    import api_ai
    jid = "test-stop-full-446"
    db.save_job(jid, "task:ai_judge", {"params": {"kind": "dup"}}, "cancelled", {"done": 9, "total": 9})
    try:
        assert api_ai.interrupted("ai_judge", lambda pr: pr.get("kind") == "dup") is None
    finally:
        with db.connect() as conn:
            conn.execute("DELETE FROM jobs WHERE id = %s", (jid,))


def test_stopped_ui_texts(client):
    for path in ("/ai-judge.js", "/research.js"):
        js = client.get(path).text
        assert "interrupted.stopped ?" in js and "task.result.cancelled" in js
    assert "Görev durduruldu ({} / {}). Kalanları aynı modelle" in client.get("/i18n.js").text
