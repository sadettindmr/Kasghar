"""2.0.1: çalışmalar, filtre sayım önbelleği, ClinicalTrials.gov / DOAJ / DataCite, kimlik ve kurum tamamlama,
arama planının kaldırılması (ağ yok: HTTP çağrıları taklit edilir)."""

from __future__ import annotations

import json
import re
import urllib.parse


from fake_source import article
from helpers import run_search


def test_facets_cached_until_data_changes(client, db, fake):
    fake.reset([article(1), article(2)])
    run_search(client)
    first = client.get("/api/records/facets").json()
    assert db.facets() is db.facets()                       # değişmeyen veride aynı sonuç (önbellek)
    with db.connect() as conn:
        rid = conn.execute("SELECT id FROM records LIMIT 1").fetchone()["id"]
    client.post("/api/records/edit", json={"ids": [rid], "field": "tags", "op": "append", "value": "yeni-etiket"})
    tags = {t["value"] for t in client.get("/api/records/facets").json()["tags"]}
    assert "yeni-etiket" in tags and first["sources"][0]["count"] == 2


CT_STUDY = {"protocolSection": {
    "identificationModule": {"nctId": "NCT01234567", "briefTitle": "Kısa", "officialTitle": "a randomized trial of early antibiotics in sepsis"},
    "statusModule": {"overallStatus": "COMPLETED", "studyFirstPostDateStruct": {"date": "2016-03-05"},
                     "startDateStruct": {"date": "2016-01"}, "completionDateStruct": {"date": "2018-06"}},
    "sponsorCollaboratorsModule": {"leadSponsor": {"name": "Test University"}},
    "descriptionModule": {"briefSummary": "We test antibiotics."},
    "conditionsModule": {"conditions": ["Sepsis"], "keywords": ["antibiotics"]},
    "designModule": {"studyType": "INTERVENTIONAL", "phases": ["PHASE3"], "enrollmentInfo": {"count": 120}},
    "referencesModule": {"references": [{"pmid": "29000001", "type": "RESULT"}]}}, "hasResults": True}


def test_clinicaltrials_record(fake):
    import catalog
    meta, bib, ids, _ = catalog.derive("clinicaltrials", CT_STUDY)
    assert meta["type_label"] == "Klinik çalışma kaydı" and ids == {"nct": "NCT01234567"}
    assert (meta["year"], meta["trial_status"], meta["trial_phase"], meta["enrollment"]) == (2016, "Tamamlandı", "Faz 3", 120)
    assert meta["references_pmid"] == ["29000001"] and "@misc{" in bib and "NCT01234567" in bib
    from sources import SOURCES
    from sources.base import SearchQuery
    p = SOURCES["clinicaltrials"]._params(SearchQuery("sepsis", 2016, 2017, None, {"field": "all"}))
    assert p["query.term"] == "(sepsis) AND AREA[StudyFirstPostDate]RANGE[2016-01-01,2017-12-31]"


def test_doaj_slices_beyond_1000(monkeypatch):
    """DOAJ bir sorguda 1.000 sonuçtan fazlasını vermez: eklenme tarihine göre dilimlenip tamamı alınır; dilim
    durumundan sürdürülür."""
    import datetime
    import sources.doaj as dj
    from common import Progress
    from sources.base import SearchQuery
    base_t = datetime.datetime(2020, 1, 1, tzinfo=datetime.timezone.utc)
    items = [{"id": f"a{i}", "created": base_t + datetime.timedelta(hours=i * 7), "bibjson": {"title": f"T{i}"}} for i in range(2600)]

    def requester(self, progress):
        def request(q, page=1, size=dj.PAGE_SIZE):
            m = re.search(r"created_date:\[(\S+) TO (\S+)\}", q)
            rows = items
            if m:
                a, b = (datetime.datetime.strptime(x, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=datetime.timezone.utc) for x in m.groups())
                rows = [x for x in items if a <= x["created"] < b]
            if page * size > dj.WINDOW + size - 1 and size > 1:
                raise AssertionError("1.000 sınırı aşıldı")
            return {"total": len(rows), "results": rows[(page - 1) * size: page * size]}
        return request
    monkeypatch.setattr(dj.DOAJSource, "_requester", requester)

    class P(Progress):
        def __init__(self, st=None):
            self.fn, self.st = None, st
        def track_state(self, fn):
            self.fn = fn
        def resume_state(self):
            return self.st
    q = SearchQuery("sepsis", None, None, None, {})
    p, got = P(), []
    gen = dj.DOAJSource().fetch(q, {}, p)
    for it in gen:
        got.append(it["id"])
        if len(got) == 1111:
            break
    st = json.loads(json.dumps(p.fn()))
    gen.close()
    assert len(st["slices"]) >= 3
    got += [it["id"] for it in dj.DOAJSource().fetch(q, {}, P(st))]
    assert len(got) == len(set(got)) == 2600


def test_idconv_adds_identifier_and_merges_works(client, db, fake, monkeypatch):
    """PMC ID Converter'ın verdiği eksik kimlik kayda eklenir; aynı kimliği taşıyan ayrı eserler birleşir;
    kayıt yeniden üretilince eklenen kimlik kaybolmaz."""
    import enrich_ids
    fake.reset([article(1, doi=None, pmid="555"), article(2, doi="10.9999/same", title="Totally different title words here")])
    run_search(client)
    with db.connect() as conn:
        assert conn.execute("SELECT count(DISTINCT work_id) AS n FROM records").fetchone()["n"] == 2

    def fake_get(url, headers, limiter, progress, name, **kw):
        q = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(url).query))
        if "idconv" in url:
            return {"records": [{"pmid": int(q["ids"]), "doi": "10.9999/same", "pmcid": "PMC1"}] if q["idtype"] == "pmid" else []}
        return {"expanded-result": [], "items": []}
    monkeypatch.setattr(enrich_ids, "http_get_json", fake_get)
    from db import RecordFilter
    r = enrich_ids.run(db, None, RecordFilter(), ["idconv"], lambda *a: None, lambda: False, {})
    assert r["idconv"] >= 2 and r["merged"] == 1
    with db.connect() as conn:
        assert conn.execute("SELECT count(DISTINCT work_id) AS n FROM records").fetchone()["n"] == 1
        rid = conn.execute("SELECT id FROM records WHERE meta->>'pmid' = '555'").fetchone()["id"]
        meta = conn.execute("SELECT raw FROM records WHERE id = %s", (rid,)).fetchone()
        import catalog
        m, bib, ids, keys = catalog.derive("fake", meta["raw"])
        db.update_derived(conn, rid, m, bib, ids, keys)          # yeniden üretim (DERIVE_VERSION değişince)
        kinds = {x["kind"] for x in conn.execute("SELECT kind FROM record_identifiers WHERE record_id = %s", (rid,))}
    assert {"doi", "pmcid", "pmid"} <= kinds
    rec = client.get(f"/api/records/{rid}").json()
    assert {a["kind"] for a in rec["annotations"]} >= {"doi", "pmcid"}


def test_affiliation_extraction():
    import enrich_ids
    raw = {"authors": [{"name": "A", "affiliation": "Dept of X, Univ Y, City"}, {"affiliations": [{"name": "Hospital Z, Town"}]}],
           "authorships": [{"institutions": [{"ror": "https://ror.org/0abcdefgh", "display_name": "Inst"}]}]}
    assert enrich_ids.affiliations(raw) == ["Dept of X, Univ Y, City", "Hospital Z, Town"]
    assert enrich_ids.openalex_rors(raw) == [("https://ror.org/0abcdefgh", "Inst")]
