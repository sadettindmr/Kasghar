"""4.4.15: Mükerrer kayıtlar ve İlişkiler özetlerinin kalıcı önbelleği. Birleşmiş eser sayısı app_state'te imzasıyla;
imza tutmuyorsa: son hesap yavaşsa eski sayı hemen döner, yenisi arka planda (merged_pending); hızlıysa kesin sayı
beklenir. İlişki özeti kesin imzayla."""

from __future__ import annotations

from fake_source import article
from helpers import run_search, wait_for


def _ids(db):
    with db.connect() as conn:
        return [r["id"] for r in conn.execute("SELECT id FROM records ORDER BY id")]


def test_merged_count_persistent_and_background_refresh(client, db, fake, monkeypatch):
    fake.reset([article(i) for i in range(1, 5)])
    run_search(client)
    ids = _ids(db)
    db.link(ids[0], ids[1])
    db._merged_cache = None
    assert client.get("/api/duplicates/summary").json()["merged"] == 1
    # yeniden başlatma gibi: bellek boş, kalıcı kopya imzası tutuyor → hesaplanmaz
    db._merged_cache = None
    monkeypatch.setattr(db, "MERGED_SQL", "SELECT 1 / 0 AS n")
    s = client.get("/api/duplicates/summary").json()
    assert s["merged"] == 1 and s["merged_pending"] is False
    monkeypatch.undo()
    # küçük veritabanı (hızlı hesap): imza değişince beklenir, sayı kesin
    ids = _ids(db)
    db.link(ids[2], ids[3])
    assert client.get("/api/duplicates/summary").json()["merged"] == 2
    db.unlink(ids[3])
    before = client.get("/api/duplicates/summary").json()["merged"]
    assert before == 1
    # büyük veritabanı gibi (son hesap yavaş): imza değişince eski sayı hemen, yenisi arka planda
    with db.connect() as conn:
        conn.execute("UPDATE app_state SET value = jsonb_set(value::jsonb, '{secs}', '30')::text WHERE key = %s",
                     (db.MERGED_KEY,))
    fake.reset([article(i) for i in range(1, 7)])
    run_search(client)
    ids = _ids(db)
    db.link(ids[4], ids[5])
    db._merged_cache = None
    real = db.MERGED_SQL
    monkeypatch.setattr(db, "MERGED_SQL", "SELECT pg_sleep(1), (" + real + ") AS n")
    first = client.get("/api/duplicates/summary").json()
    assert first["merged"] == before and first["merged_pending"] is True
    wait_for(lambda: not db.merged_pending)
    monkeypatch.undo()
    after = client.get("/api/duplicates/summary").json()
    assert after["merged"] == before + 1 and after["merged_pending"] is False
    assert client.get("/api/duplicates/merged").json()["total"] == before + 1


def test_relation_summary_cache_follows_changes(client, db, fake, monkeypatch):
    fake.reset([article(i) for i in range(1, 5)])
    run_search(client)
    ids = _ids(db)
    assert client.get("/api/relations/summary").json()["confirmed"] == 0
    assert db.get_state(db.REL_SUMMARY_KEY)
    with db.connect() as conn:
        conn.execute("""INSERT INTO relations (kind, earlier_id, later_id, status, origin)
                        VALUES ('retraction', %s, %s, 'confirmed', 'manual')""", (ids[0], ids[1]))
    s = client.get("/api/relations/summary").json()
    assert s["confirmed"] == 1 and s["retracted"] == 1
    # imza aynıyken sayım sorgusu çalışmaz (kalıcı kopyadan)
    with db.connect() as conn:
        conn.execute("UPDATE app_state SET value = jsonb_set(value::jsonb, '{counts,confirmed}', '7')::text "
                     "WHERE key = %s", (db.REL_SUMMARY_KEY,))
    assert client.get("/api/relations/summary").json()["confirmed"] == 7
    # kaynağın geri çekilmiş işareti imzaya girer
    with db.connect() as conn:
        conn.execute("UPDATE records SET retracted = true WHERE id = %s", (ids[2],))
    s = client.get("/api/relations/summary").json()
    assert s["confirmed"] == 1 and s["retracted"] == 2
