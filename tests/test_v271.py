"""2.7.1: arama analizi (Excel raporu) hızlandı — eserlerin özet bilgisi has_abstract sütunundan, sonuç önbellekte
(sayfa ile Excel / CSV aynı hesabı paylaşır); Semantic Scholar sayımında kısa yeniden denemeler."""

from __future__ import annotations

import common
from common import SourceError
from helpers import run_search
from fake_source import article


def test_analysis_cached_between_page_and_excel(client, db, fake, monkeypatch):
    import api_analysis
    fake.reset([article(1), article(2)])
    sid = run_search(client)["search_id"]
    api_analysis._SEL_CACHE.clear()
    calls = []
    orig = db.analysis_works
    monkeypatch.setattr(db, "analysis_works", lambda ids, rx: calls.append(1) or orig(ids, rx))
    a = client.get(f"/api/analysis/selection?s={sid}").json()
    assert client.get(f"/api/analysis/selection/report.xlsx?s={sid}").status_code == 200
    assert len(calls) == 1 and a["prisma"]["unique"] == 2
    run_search(client, keywords="sepsis lactate")   # yeni arama → imza değişir, yeniden hesaplanır
    client.get(f"/api/analysis/selection?s={sid}")
    assert len(calls) == 2


def test_analysis_works_uses_has_abstract_column(db):
    import inspect
    src = inspect.getsource(type(db).analysis_works)
    assert "r.has_abstract" in src and "meta->>'abstract', '') <> ''" not in src


def test_semantic_scholar_count_retries_briefly(monkeypatch):
    from sources import semanticscholar as s2
    from sources.base import SearchQuery
    n = {"i": 0}

    def flaky(url, headers, limiter, progress, name, fatal=None, retries=6, **kw):
        n["i"] += 1
        if n["i"] < 3:
            raise SourceError("rate", "HTTP 429: too many", limited=True)
        return {"total": 7, "data": []}
    monkeypatch.setattr(s2, "http_get_json", flaky)
    monkeypatch.setattr(s2, "QUICK_BACKOFF", (0, 0, 0))
    q = SearchQuery(keywords="sepsis", from_year=None, to_year=None, max_results=None, options={})
    with common.quick_requests():
        assert s2.SemanticScholarSource().count(q, {}) == 7
    assert n["i"] == 3


def test_semantic_scholar_count_falls_back_to_last_known(monkeypatch):
    from sources import semanticscholar as s2
    from sources.base import SearchQuery
    monkeypatch.setattr(s2, "QUICK_BACKOFF", ())
    monkeypatch.setattr(s2, "_count_cache", {})
    state = {"busy": False}

    def api(url, headers, limiter, progress, name, fatal=None, retries=6, **kw):
        if state["busy"]:
            raise SourceError("rate", "HTTP 429: too many", limited=True)
        return {"total": 42, "data": []}
    monkeypatch.setattr(s2, "http_get_json", api)
    q = SearchQuery(keywords="sepsis", from_year=2016, to_year=2026, max_results=None, options={})
    src = s2.SemanticScholarSource()
    with common.quick_requests():
        assert src.count_details(q, {}) == (42, [])
        state["busy"] = True
        n, notes = src.count_details(q, {})
        assert n == 42 and "son bilinen sayı" in notes[0]
        other = SearchQuery(keywords="lactate", from_year=None, to_year=None, max_results=None, options={})
        try:
            src.count_details(other, {})
            raise AssertionError("bilinmeyen sorguda hata beklenirdi")
        except SourceError:
            pass
