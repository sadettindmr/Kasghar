"""PubMed 9.999 sınırının PMID aralıklarıyla aşılması: sahte ESearch / EFetch ile (ağ yok)."""

from __future__ import annotations

import re

from common import Progress
from sources.base import SearchQuery
from sources.pubmed import MAX_RESULTS, PubMedSource

# Sahte PubMed: 25.000 kayıt, PMID'ler seyrek ve dengesiz dağılmış (gerçekteki gibi büyük kısmı yüksek PMID'lerde)
PMIDS = sorted({(i * 7919) % 40_000_000 + 1 for i in range(18_000)} | set(range(35_000_000, 35_007_000)))
UID = re.compile(r"AND (\d+):(\d+)\[uid\]$")


def fake_esearch(params):
    m = UID.search(params["term"])
    lo, hi = (int(m.group(1)), int(m.group(2))) if m else (1, 10 ** 9)
    hits = [p for p in PMIDS if lo <= p <= hi]
    res = {"count": str(len(hits))}
    if params.get("usehistory") == "y":
        res.update(webenv=f"W{lo}-{hi}", querykey="1")
    return res, {}


def fake_request(endpoint, params, parse=None):
    lo, hi = map(int, params["WebEnv"][1:].split("-"))
    hits = [p for p in PMIDS if lo <= p <= hi]
    start, n = params["retstart"], params["retmax"]
    return [{"pmid": str(p)} for p in hits[start:start + n]], {}


def run(src, start=0, limit=None):
    q = SearchQuery(keywords="sepsis", from_year=None, to_year=None, max_results=limit, options={})
    return list(src._fetch_sliced(q, fake_request, fake_esearch, Progress(), start, len(PMIDS), limit))


def test_slices_cover_all_without_overlap():
    src = PubMedSource()
    q = SearchQuery(keywords="sepsis", from_year=None, to_year=None, max_results=None, options={})
    slices = src._slices(fake_esearch, q, Progress())
    assert all(n <= MAX_RESULTS for *_, n in slices)
    assert sum(n for *_, n in slices) == len(PMIDS)
    for (_, hi1, _), (lo2, _, _) in zip(slices, slices[1:]):
        assert hi1 < lo2  # aralıklar çakışmaz, artan sırada


def test_fetch_sliced_gets_every_record_once():
    got = [int(x["pmid"]) for x in run(PubMedSource())]
    assert got == PMIDS


def test_fetch_sliced_resume_continues_exactly():
    src = PubMedSource()
    full = [x["pmid"] for x in run(src)]
    for start in (0, 250, 9_999, 10_000, 17_321, len(PMIDS) - 1):
        assert [x["pmid"] for x in run(src, start=start)] == full[start:], start


def test_limit_stops_early():
    assert len(run(PubMedSource(), limit=12_345)) == 12_345


def test_transient_backend_error_is_retried(monkeypatch):
    """NCBI "Search Backend failed … Cannot connect to SOLR" (HTTP 200 + ERROR) yeniden denenir; sürerse anlaşılır hata."""
    import pytest
    import sources.pubmed as pm
    from common import SourceError
    err = ("Search Backend failed: An error occurred while processing request. Status: 500. Source: /api/search/?r= "
           "Details: Search is temporarily unavailable. Please try again later. Details: Cannot connect to SOLR")
    calls = []

    def fake_http(url, *a, **k):
        calls.append(url)
        if len(calls) <= fails:
            return {"esearchresult": {"ERROR": err}}, {}
        return {"esearchresult": {"count": "7"}}, {}

    monkeypatch.setattr(pm, "http_get_json", fake_http)
    monkeypatch.setattr(pm, "TRANSIENT_WAITS", (0, 0, 0))
    q = SearchQuery(keywords="sepsis", from_year=2020, to_year=2020, max_results=None, options={})
    fails = 2
    assert PubMedSource().count(q, {}) == 7 and len(calls) == 3
    calls.clear(); fails = 99
    with pytest.raises(SourceError) as e:
        PubMedSource().count(q, {})
    assert str(e.value).startswith("PubMed şu anda yanıt vermiyor") and "SOLR" not in str(e.value)  # sade mesaj
    assert "Cannot connect to SOLR" in e.value.detail and len(calls) == 4                         # ayrıntı günlüğe
    # kalıcı hata (sorgu hatası) yeniden denenmez
    calls.clear()
    monkeypatch.setattr(pm, "http_get_json", lambda *a, **k: (calls.append(1), ({"esearchresult": {"ERROR": "Invalid query syntax"}}, {}))[1])
    with pytest.raises(SourceError, match="sorguyu kabul etmedi") as e:
        PubMedSource().count(q, {})
    assert "Invalid query syntax" in e.value.detail
    assert len(calls) == 1
    with pytest.raises(ValueError):  # EFetch XML'deki geçici hata: http_get_json yeniden dener
        pm.parse_efetch(b"<eFetchResult><ERROR>Search Backend failed: Cannot connect to SOLR</ERROR></eFetchResult>")


def test_friendly_http_errors_and_quick_mode(monkeypatch):
    """Tüm kaynaklarda ortak sade hata mesajları (ham yanıt detail'de); sayımda hızlı mod uzun beklemez."""
    import io
    import urllib.error
    import pytest
    import common
    from common import Progress, RateLimiter, SourceError, http_get_json, quick_requests

    calls = []

    def fail(code, body=b"<html>Internal error</html>", headers=None):
        def opener(req, timeout=None):
            calls.append(timeout)
            if code is None:
                raise urllib.error.URLError("Name or service not known")
            raise urllib.error.HTTPError(req.full_url, code, "x", headers or {}, io.BytesIO(body))
        return opener

    lim = RateLimiter("test-friendly", default_interval=0)
    monkeypatch.setattr(common.time, "sleep", lambda s: None)
    cases = [(503, "şu anda yanıt vermiyor"), (400, "sorguyu kabul etmedi"), (403, "erişimi reddetti"),
             (None, "bağlanılamadı"), (418, "beklenmeyen bir hata")]
    for code, text in cases:
        monkeypatch.setattr(common.urllib.request, "urlopen", fail(code))
        with pytest.raises(SourceError) as e:
            http_get_json("https://example.invalid/x", {}, lim, Progress(), "Örnek Kaynak", retries=2)
        assert str(e.value).startswith("Örnek Kaynak") and text in str(e.value), (code, str(e.value))
        assert "<html>" not in str(e.value) and (code is None or f"HTTP {code}" in e.value.detail)
    # hızlı mod: en fazla 2 deneme, kısa zaman aşımı; uzun Retry-After beklenmez
    calls.clear()
    monkeypatch.setattr(common.urllib.request, "urlopen", fail(503))
    with quick_requests(), pytest.raises(SourceError):
        http_get_json("https://example.invalid/x", {}, lim, Progress(), "Örnek Kaynak")
    assert len(calls) == common.QUICK_RETRIES and calls[0] == common.QUICK_TIMEOUT
    calls.clear()
    monkeypatch.setattr(common.urllib.request, "urlopen", fail(429, headers={"Retry-After": "120"}))
    with quick_requests(), pytest.raises(SourceError, match="çok fazla istek"):
        http_get_json("https://example.invalid/x", {}, lim, Progress(), "Örnek Kaynak")
    assert len(calls) == 1 and not common.is_quick()
