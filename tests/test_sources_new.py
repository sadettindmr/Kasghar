"""OpenCitations, CORE, Retraction Watch ve maliyete göre veri tamamlama (ağ yok)."""

from __future__ import annotations

import io
import os
import tempfile

from fake_source import article
from helpers import run_search, start_multi, wait_multi

# Canlı API'den alınmış örnek (Kasım 2026)
OC_ITEM = {"id": "doi:10.1007/s11192-019-03217-6 openalex:W2938946739 pmid:12345 omid:br/061302130471",
           "title": "Software Review: COCI, The OpenCitations Index Of Crossref Open DOI-to-DOI Citations",
           "author": "Heibi, Ivan [orcid:0000-0001-5366-5194 omid:ra/063011864088]; Peroni, Silvio [omid:ra/1]; World Health Organization [omid:ra/2]",
           "pub_date": "2019-09-14", "issue": "2", "volume": "121",
           "venue": "Scientometrics [issn:0138-9130 issn:1588-2861 openalex:S148561398 omid:br/0626055628]",
           "page": "1213-1228", "type": "journal article",
           "publisher": "Springer Science And Business Media Llc [crossref:297 omid:ra/0610116006]", "editor": ""}

# CORE v3 belgelerindeki şemaya göre örnek
CORE_ITEM = {"id": 123456, "title": "Sepsis in <i>children</i>", "abstract": "We studied sepsis.",
             "authors": [{"name": "Smith, John"}, {"name": "Ayşe Yılmaz"}], "yearPublished": 2021,
             "publishedDate": "2021-03-04T00:00:00", "doi": "10.1000/XYZ", "downloadUrl": "https://core.ac.uk/download/1.pdf",
             "language": {"code": "en", "name": "English"}, "documentType": "research", "publisher": "Univ",
             "journals": [{"title": "J Test", "identifiers": ["issn:1234-5678"]}], "pubmedId": "999",
             "citationCount": 4, "fieldOfStudy": "Medicine", "fullText": "x" * 10}


def test_opencitations_summarize(fake):
    import catalog
    from sources import SOURCES
    src = SOURCES["opencitations"]
    m = src.summarize(OC_ITEM)
    assert m["authors"][:2] == ["Ivan Heibi", "Silvio Peroni"] and m["authors"][2] == "World Health Organization"
    assert (m["year"], m["container"], m["issn"]) == (2019, "Scientometrics", ["0138-9130", "1588-2861"])
    assert (m["doi"], m["pmid"], m["publisher"]) == ("10.1007/s11192-019-03217-6", "12345", "Springer Science And Business Media Llc")
    assert m["type_label"] == "Dergi makalesi"
    meta, bib, ids, _ = catalog.derive("opencitations", OC_ITEM)
    assert ids["doi"] == "10.1007/s11192-019-03217-6" and "@article{" in bib
    assert src.item_id(OC_ITEM) == "omid:br/061302130471"


def test_core_summarize_and_query(fake):
    import catalog
    from sources import SOURCES
    from sources.base import SearchQuery
    src = SOURCES["core"]
    m = src.summarize(CORE_ITEM)
    assert m["title"] == "Sepsis in children" and m["authors"] == ["John Smith", "Ayşe Yılmaz"]
    assert (m["doi"], m["pmid"], m["issn"], m["cited_by"]) == ("10.1000/xyz", "999", ["1234-5678"], 4)
    assert m["oa_url"].endswith(".pdf") and m["subjects"] == ["Medicine"]
    _, bib, ids, _ = catalog.derive("core", CORE_ITEM)
    assert ids == {"doi": "10.1000/xyz", "pmid": "999"} and "@article{" in bib
    q = src._q(SearchQuery("sepsis AND child", 2016, 2018, None, {"field": "title"}))
    assert "title:(sepsis AND child)" in q and "yearPublished>=2016" in q and "yearPublished<=2018" in q
    assert src.requires_key and not src.credentials_ready({})[0]


def test_iso_retry_after():
    from datetime import datetime, timedelta, timezone
    from common import _parse_iso_wait
    future = (datetime.now(timezone.utc) + timedelta(minutes=10)).strftime("%Y-%m-%dT%H:%M:%S+0000")
    assert 590 < _parse_iso_wait(future) <= 600
    assert _parse_iso_wait("bozuk") is None and _parse_iso_wait(None) is None


def test_enrich_order_is_by_cost(fake):
    from enrich import SOURCES_ORDER
    from sources import SOURCES
    costs = [SOURCES[s].cost for s in SOURCES_ORDER]
    assert costs == sorted(costs) and SOURCES_ORDER[-1] == "openalex"
    assert SOURCES_ORDER.index("opencitations") < SOURCES_ORDER.index("core")


def test_enrich_skips_costly_source_when_complete(fake, monkeypatch):
    """Ucuz kaynak eseri tamamladıysa pahalı kaynağa istek gitmez."""
    import enrich
    calls = []
    job = enrich.EnrichJob("t", [{"work_id": 1, "title": "x", "doi": "10.1/a", "pmid": None, "sources": []}],
                           {"core": {"api_key": "k"}}, save=lambda s, items: len(items),
                           incomplete=lambda ids: set() if calls else set(ids))  # ilk kaynaktan sonra tamam
    monkeypatch.setattr(job, "_pubmed_ids_for_dois", lambda dois: calls.append("pubmed") or [])
    for name in ("_crossref", "_europepmc", "_openalex", "_pubmed"):
        monkeypatch.setattr(job, name, lambda *a, n=name: calls.append(n) or [])
    job.run()
    assert calls == ["pubmed"], calls


RW_CSV = """Record ID,Title,Subject,Institution,Journal,Publisher,Country,Author,URLS,ArticleType,RetractionDate,RetractionDOI,RetractionPubMedID,OriginalPaperDate,OriginalPaperDOI,OriginalPaperPubMedID,RetractionNature,Reason,Paywalled,Notes,
1,Study 1,,,J,P,,A,,Research Article;,12/1/2020 0:00,10.9999/notice.1,0,11/15/2019 0:00,10.9999/FAKE.1,0,Retraction,Fake data;,No,,
2,Study 2,,,J,P,,A,,Research Article;,1/2/2021 0:00,10.9999/fake.2,0,11/15/2019 0:00,10.9999/fake.2,0,Correction,Error;,No,,
3,Other,,,J,P,,A,,Research Article;,1/2/2021 0:00,unavailable,0,11/15/2019 0:00,10.9999/not-in-db,0,Retraction,x;,No,,
4,Back,,,J,P,,A,,Research Article;,1/2/2021 0:00,,0,11/15/2019 0:00,10.9999/fake.3,0,Reinstatement,x;,No,,
"""


def test_retraction_watch_matches_and_screening(client, db, fake, monkeypatch):
    import retraction_watch
    rows = retraction_watch.parse(io.StringIO(RW_CSV))
    assert [r[0] for r in rows] == [1, 2, 3]                     # yeniden yayımlama (Reinstatement) atlanır
    assert rows[0][2] == "10.9999/fake.1" and rows[1][4] is None  # bildirim DOI'si özgünle aynıysa dış kimlik yok
    fd, path = tempfile.mkstemp(suffix=".csv")
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(RW_CSV)
    assert retraction_watch.load(db, path) == 3
    os.unlink(path)
    # arama bitince yeni kayıtlar otomatik eşleştirilir
    fake.reset([article(1), article(2), article(3), article(4)])
    run_search(client)
    st = client.get("/api/retractions/status").json()
    assert st["rows"] == 3 and st["matched_works"] == 2 and st["relations"] == 2
    with db.connect() as conn:
        kinds = {r["kind"] for r in conn.execute("SELECT kind FROM relations WHERE origin = 'retraction-watch'")}
    assert kinds == {"retraction", "correction"}
    assert retraction_watch.apply(db) == 0                        # tekrar eşleştirme yinelenmez
    # literatür taramasında "geri çekilmişleri dışla" Retraction Watch bilgisini kullanır
    r = wait_multi(client, start_multi(client, criteria={"exclude_retracted": True}))
    assert r["summary"]["prisma"]["excluded_by_reason"] == {"exclude_retracted": 1}


def test_europepmc_resume_skips_with_idlist_and_shrinks_page(monkeypatch):
    """Europe PMC sürdürmede önceki kayıtları hafif (idlist) sayfalarla atlar; büyük sayfa hata verirse küçültür."""
    import sources.europepmc as ep
    from common import Progress, SourceError
    from sources.base import SearchQuery
    N = 2600
    calls = []

    def fake(url, headers, limiter, progress, name, **kw):
        import urllib.parse as up
        q = dict(up.parse_qsl(up.urlsplit(url).query))
        calls.append((q.get("resultType"), int(q.get("pageSize", 0))))
        if q.get("pageSize") == "1":
            return {"hitCount": N}
        pos = 0 if q["cursorMark"] == "*" else int(q["cursorMark"][1:])
        size = int(q["pageSize"])
        if q["resultType"] == "core" and size > 200 and fail["on"]:
            raise SourceError("Europe PMC şu anda yanıt vermiyor.")
        items = [{"id": str(i)} for i in range(pos, min(N, pos + size))]
        return {"resultList": {"result": items}, "nextCursorMark": f"c{pos + len(items)}"}

    monkeypatch.setattr(ep, "http_get_json", fake)
    fail = {"on": True}

    class P(Progress):
        def __init__(self):
            self.statuses = []
        def status(self, text):
            self.statuses.append(text)

    p = P()
    q = SearchQuery(keywords="sepsis", from_year=None, to_year=None, max_results=None, options={})
    got = [x["id"] for x in ep.EuropePMCSource().fetch(q, {}, p, start=2100)]
    assert got == [str(i) for i in range(2100, N)]                      # kaldığı yerden, eksiksiz ve tekrarsız
    assert [c for c in calls if c[0] == "idlist"] == [("idlist", 1000), ("idlist", 1000), ("idlist", 100)]
    assert [c for c in calls if c[0] == "core"][:3] == [("core", 500), ("core", 250), ("core", 125)]  # 500, 250 hata verdi
    assert any(s and "kaldığı yere ilerleniyor" in s for s in p.statuses)
    assert any(s and "sayfa boyutu" in s for s in p.statuses)
