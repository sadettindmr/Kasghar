"""v2 veri görüntüleme: soldaki filtreler (özet, atıf, hariç tutma), ilişkili yayınların iç içe gösterimi,
literatür taramasında kaynak bilgisi ve ölçütsüz arama."""

from __future__ import annotations

from fake_source import article
from helpers import run_search


def _ids(client, **params):
    d = client.get("/api/records", params={"page_size": 200, **params}).json()
    return {i["doi"] for i in d["items"]}, d


def test_content_filters(client, db, fake):
    fake.reset([article(1), article(2, abstract=""), article(3),
                article(4, type="manuscript", publication_types=["preprint"])])
    run_search(client)
    with db.connect() as conn:  # sahte kaynak atıf sayısı taşımaz: test veritabanında verilir
        conn.execute("""UPDATE records SET meta = meta || '{"cited_by": 50}'::jsonb WHERE meta->>'doi' = '10.9999/fake.3'""")
    assert _ids(client, has_abstract="true")[0] == {"10.9999/fake.1", "10.9999/fake.3", "10.9999/fake.4"}
    cited = _ids(client, min_cited=10)[0]
    assert "10.9999/fake.3" in cited and "10.9999/fake.1" not in cited
    with db.connect() as conn:
        pre = {r["doi"] for r in conn.execute("SELECT doi FROM records WHERE is_preprint")}
    no_pre = _ids(client, exclude="preprint")[0]
    assert pre and not (no_pre & pre) and "10.9999/fake.1" in no_pre
    # dışa aktarma aynı filtreleri uygular
    r = client.post("/api/export", json={"format": "csv", "has_abstract": True, "exclude": ["preprint"]})
    assert r.status_code == 200 and "10.9999/fake.2" not in r.text and "10.9999/fake.1" in r.text


def test_related_publications_are_nested(client, db, fake):
    """Ana yayının satırında alt yayınları (ön baskı, düzeltme bildirimi) gelir; alt yayın ana yayını bilir."""
    fake.reset([article(1), article(2), article(3), article(4)])
    run_search(client)
    with db.connect() as conn:
        ids = {r["doi"]: r["id"] for r in conn.execute("SELECT id, meta->>'doi' AS doi FROM records")}
    db.add_manual_relation("preprint", ids["10.9999/fake.2"], ids["10.9999/fake.1"])     # 2: 1'in ön baskısı
    db.add_manual_relation("correction", ids["10.9999/fake.1"], ids["10.9999/fake.3"])   # 3: 1'in düzeltmesi
    _, d = _ids(client)
    by = {i["doi"]: i for i in d["items"]}
    kids = {(c["kind"], c["id"]) for c in by["10.9999/fake.1"]["children"]}
    assert kids == {("preprint", ids["10.9999/fake.2"]), ("correction", ids["10.9999/fake.3"])}
    assert by["10.9999/fake.2"]["parents"] == [by["10.9999/fake.1"]["work_id"]]
    assert by["10.9999/fake.4"]["children"] == [] and by["10.9999/fake.4"]["parents"] == []


def test_multi_sources_carry_description_and_search_has_no_criteria(client, db, fake):
    src = {s["id"]: s for s in client.get("/api/multi/sources").json()["sources"]}["fake"]
    assert "description" in src and isinstance(src["facts"], list) and isinstance(src["notices"], list)
    import api_multi
    assert api_multi.MultiCriteria().exclude_retracted is False   # aramada sessiz eleme yok
