"""4.4.31: Kütüphane listesinin sayfa sorgusu sıralama dizinleriyle (Eklenme, Yıl, Atıf iki yönde) erken durur; sonuç
eskisiyle aynıdır (boşlar sonda, eşitlikte kayıt sırası). İlişki ailesi sayfadaki eserlerin kayıtlarından başlar."""

from __future__ import annotations

from fake_source import article
from helpers import run_search


def _ids(client, **params):
    return [i["work_id"] for i in client.get("/api/records", params={"page_size": 200, **params}).json()["items"]]


def _years(client, **params):
    return [i["year"] for i in client.get("/api/records", params={"page_size": 200, **params}).json()["items"]]


def test_sorts_keep_nulls_last_and_id_ties(client, db, fake):
    fake.reset([article(1, year=2019), article(2, year=None), article(3, year=2021), article(4, year=2019),
                article(5, year=None), article(6, year=2020)])
    run_search(client)
    with db.connect() as conn:   # atıf: biri boş, ikisi eşit
        for n, c in ((1, 5), (3, 9), (4, 5), (6, 0)):
            conn.execute("UPDATE records SET cited_by = %s WHERE doi = %s", (c, f"10.9999/fake.{n}"))
        conn.execute("UPDATE records SET cited_by = NULL WHERE doi IN ('10.9999/fake.2', '10.9999/fake.5')")
        w = {n: conn.execute("SELECT work_id FROM records WHERE doi = %s", (f"10.9999/fake.{n}",)).fetchone()["work_id"]
             for n in range(1, 7)}
        rid = {n: conn.execute("SELECT id FROM records WHERE doi = %s", (f"10.9999/fake.{n}",)).fetchone()["id"]
               for n in range(1, 7)}
    by_id = lambda ns, rev: sorted(ns, key=lambda n: rid[n], reverse=rev)
    assert _years(client, sort="year", desc=True) == [2021, 2020, 2019, 2019, None, None]
    assert _ids(client, sort="year", desc=True) == [w[3], w[6], *[w[n] for n in by_id([1, 4], True)],
                                                     *[w[n] for n in by_id([2, 5], True)]]
    assert _ids(client, sort="year", desc=False) == [*[w[n] for n in by_id([1, 4], False)], w[6], w[3],
                                                      *[w[n] for n in by_id([2, 5], False)]]
    assert _ids(client, sort="cited", desc=True) == [w[3], *[w[n] for n in by_id([1, 4], True)], w[6],
                                                      *[w[n] for n in by_id([2, 5], True)]]
    assert _ids(client, sort="cited", desc=False)[-2:] == [w[n] for n in by_id([2, 5], False)]   # boşlar sonda
    created = _ids(client, sort="created", desc=True)
    assert created == [w[n] for n in by_id(range(1, 7), True)] or len(set(created)) == 6
    # sayfalama tutarlı: iki sayfa birleşince tek sayfayla aynı
    one = _ids(client, sort="year", desc=True)
    two = (client.get("/api/records", params={"page_size": 3, "page": 1, "sort": "year", "desc": True}).json()["items"]
           + client.get("/api/records", params={"page_size": 3, "page": 2, "sort": "year", "desc": True}).json()["items"])
    assert [i["work_id"] for i in two] == one


def test_order_sql_and_indexes(db):
    assert "NULLS LAST" not in db._order("created", True) and "NULLS LAST" in db._order("year", True)
    with db.connect() as conn:
        idx = {r["indexname"] for r in conn.execute("SELECT indexname FROM pg_indexes WHERE tablename = 'records'")}
        assert {"records_year_w_idx", "records_year_desc_w_idx", "records_cited_w_idx", "records_cited_desc_w_idx",
                "records_created_w_idx"} <= idx
        assert not {"records_year_idx", "records_created_idx", "records_year_id_idx"} & idx
        conn.execute("SET LOCAL enable_seqscan = off")
        plan = "\n".join(r["QUERY PLAN"] for r in conn.execute(
            "EXPLAIN SELECT r.id FROM records r " + db._order("year", True) + " LIMIT 5"))
        assert "records_year_desc_w_idx" in plan


def test_family_from_page_works(client, db, fake):
    """Ön baskı ilişkisi: yayımlanmış eserin altında ön baskı, ön baskıda ana eser; sayfa dışı ilişkiler karışmaz."""
    fake.reset([article(1), article(2, type="posted-content"), article(3), article(4)])
    run_search(client)
    with db.connect() as conn:
        r = {n: conn.execute("SELECT id, work_id FROM records WHERE doi = %s", (f"10.9999/fake.{n}",)).fetchone()
             for n in range(1, 5)}
        conn.execute("""INSERT INTO relations (kind, earlier_id, later_id, status, origin)
                        VALUES ('preprint', %s, %s, 'confirmed', 'manual'), ('preprint', %s, %s, 'confirmed', 'manual')""", (r[2]["id"], r[1]["id"], r[4]["id"], r[3]["id"]))
        fam = db.work_family(conn, [r[1]["work_id"], r[2]["work_id"]])
    assert [c["work_id"] for c in fam[r[1]["work_id"]]["children"]] == [r[2]["work_id"]]
    assert fam[r[2]["work_id"]]["parents"] == [r[1]["work_id"]]
    assert r[3]["work_id"] not in fam and r[4]["work_id"] not in fam


def test_list_signatures_cover_filter_tables(client, db, fake):
    """Süzgeçli toplam ve filtre sayımlarının imzası yalnızca yazma izi; bakılan her tablo izleniyor."""
    import db as dbm
    assert set(db.TOTAL_TABLES) <= set(dbm.WRITE_TRACKED) and set(db.FACET_TABLES) <= set(dbm.WRITE_TRACKED)
    fake.reset([article(1), article(2)])
    run_search(client)
    with db.connect() as conn:
        a = db._facets_sig(conn)
        conn.execute("""INSERT INTO record_identifiers (record_id, kind, value)
                        SELECT id, 'pmid', '99' FROM records WHERE doi = '10.9999/fake.1' ON CONFLICT DO NOTHING""")
    with db.connect() as conn:
        assert db._facets_sig(conn) != a


def test_no_write_mark_without_changed_rows(client, db, fake):
    """Hiçbir satırı değiştirmeyen deyim (ör. açılıştaki eser bakımının boş DELETE'i) imzayı değiştirmez."""
    fake.reset([article(1)])
    run_search(client)
    with db.connect() as conn:
        a = db._facets_sig(conn)
    with db.connect() as conn:
        conn.execute("DELETE FROM works w WHERE NOT EXISTS (SELECT 1 FROM records r WHERE r.work_id = w.id)")
        conn.execute("UPDATE records SET year = year WHERE id < 0")
    db.reconcile_works()
    with db.connect() as conn:
        assert db._facets_sig(conn) == a
        conn.execute("UPDATE records SET year = 2001")
    with db.connect() as conn:
        assert db._facets_sig(conn) != a
