"""2.3.0 performans: eser temsilcisi anti-join ile (DISTINCT ON ile aynı sonuç), ilişki işaretleri eser başına
(küme tanımlarıyla aynı sonuç), önbellekli sayımlar veri değişince yenilenir, kaldırılan uçlar."""

from __future__ import annotations

import pytest

from fake_source import article
from helpers import run_search

NEAR = "Machine learning prediction of sepsis mortality in the intensive care unit: a cohort study"


def _seed(client, db, fake):
    au = [{"family": "Wang", "given": "L"}]
    items = [article(i, year=2015 + i % 6, abstract=None if i % 3 == 0 else "Some abstract text about sepsis.",
                     language="en" if i % 2 else "de") for i in range(1, 13)]
    items += [article(20, title=NEAR, authors=au, year=2021, doi="10.1/a"),
              article(21, title=NEAR, authors=au, year=2021, doi=None, pmid="21")]
    fake.reset(items)
    run_search(client)
    with db.connect() as conn:
        ids = [r["id"] for r in conn.execute("SELECT id FROM records ORDER BY id")]
    # çok kayıtlı eserler: 2+3, 20+21 (ikinci kayıt temsilci olmamalı), 5+6+7
    for a, b in ((ids[1], ids[2]), (ids[12], ids[13]), (ids[4], ids[5]), (ids[4], ids[6])):
        assert client.post("/api/duplicates/link", json={"record_a": a, "record_b": b}).status_code == 200
    return ids


def _old_reps(db, f):
    clause, params = db._where(f)
    with db.connect() as conn:
        return [r["id"] for r in conn.execute(
            f"""SELECT r.id FROM (SELECT DISTINCT ON (r.work_id) r.* FROM records r {clause}
                ORDER BY r.work_id, r.id) r ORDER BY r.id""", params)]


def test_representatives_match_distinct_on(client, db, fake):
    from db import RecordFilter
    ids = _seed(client, db, fake)
    client.post("/api/records/edit", json={"ids": [ids[2], ids[8]], "field": "tags", "op": "append", "value": "t1"})
    cid = client.post("/api/collections/add", json={"name": "S", "ids": ids[:7]}).json()["collection"]["id"]
    filters = [RecordFilter(), RecordFilter(q="sepsis"), RecordFilter(year_from=2017, year_to=2019),
               RecordFilter(has_abstract=True), RecordFilter(languages=("de",)), RecordFilter(tags=("t1",)),
               RecordFilter(collection_id=cid), RecordFilter(q="title:machine"), RecordFilter(q="NOT sepsis"),
               RecordFilter(languages=("en",), has_abstract=True, year_from=2016)]
    for f in filters:
        new = db.record_ids(f, 1000)
        assert new == _old_reps(db, f), f
        listed = db.list_records(f, "created", True, 200, 0)
        assert sorted(i["id"] for i in listed["items"]) == new and listed["total"] == len(new), f


def test_relation_flags_match_sets(client, db, fake):
    from db import RELATION_FILTERS, Database
    ids = _seed(client, db, fake)
    with db.connect() as conn:
        work = {r["id"]: r["work_id"] for r in conn.execute("SELECT id, work_id FROM records")}
        rel = lambda kind, e, l, st="confirmed": conn.execute(
            "INSERT INTO relations (kind, earlier_id, later_id, status, origin) VALUES (%s, %s, %s, %s, 'manual')",
            (kind, e, l, st))
        rel("preprint", ids[0], ids[3])          # 1 ön baskı → 4 yayımlanmış
        rel("correction", ids[7], ids[8])        # 8 düzeltildi
        rel("retraction", ids[9], None)          # 10 geri çekildi (karşı taraf yok)
        rel("version", ids[1], ids[2])           # aynı eser (2+3 bağlı): sayılmaz
        rel("concern", ids[10], ids[11], "suggested")   # öneri: sayılmaz
        conn.execute("UPDATE records SET is_preprint = true WHERE id = %s", (ids[0],))
        conn.execute("UPDATE records SET notice = 'retraction' WHERE id = %s", (ids[11],))
        works = sorted(set(work.values()))
        cols = ", ".join(f"({c.format(w='w.id')}) AS {k}" for k, c in RELATION_FILTERS.items())
        old = {r["id"]: {k: True for k in RELATION_FILTERS if r[k]} for r in conn.execute(
            f"SELECT w.id, {cols} FROM unnest(%s::bigint[]) AS w(id)", (works,))}
        new = Database.relation_flags(conn, works)
    assert {k: v for k, v in old.items() if v} == new
    assert new[work[ids[3]]] == {"has_preprint": True} and new[work[ids[0]]] == {"has_published": True, "preprint": True}
    assert work[ids[1]] not in new


def test_cached_counts_follow_changes(client, db, fake):
    ids = _seed(client, db, fake)
    first = client.get("/api/records").json()
    s1 = client.get("/api/duplicates/summary").json()
    assert first["grand_total"] == first["total"] == 10 and first["grand_records"] == 14
    assert s1["merged"] == 3
    # eser silme: önbellekli genel sayım ve birleştirilmiş eser sayısı yenilenir
    client.post("/api/records/delete", json={"ids": [ids[4]]})                # 5+6+7 eseri
    after = client.get("/api/records").json()
    assert after["grand_total"] == 9 and after["grand_records"] == 11
    assert client.get("/api/duplicates/summary").json()["merged"] == 2


@pytest.mark.parametrize("method,path", [("post", "/api/count"), ("post", "/api/searches/check"),
                                         ("post", "/api/relations/confirm-all"), ("get", "/api/analysis/run/search/1")])
def test_removed_endpoints(client, method, path):
    r = getattr(client, method)(path, **({"json": {}} if method == "post" else {}))
    assert r.status_code in (404, 405, 422)   # confirm-all artık /api/relations/{relation_id}'e düşer (422)
