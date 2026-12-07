"""3.1.2: OpenAlex sonuç sayımı anahtarsız yapılır; anahtarsız istek kabul edilmezse anahtarla yinelenir. İndirme anahtarlıdır."""

from __future__ import annotations

import time

import pytest

import common
import sources.openalex as oa
from common import RateLimiter, SourceError
from sources.base import SearchQuery

KEY = {"api_key": "test-anahtar"}
Q = SearchQuery(keywords="sepsis", from_year=2016, to_year=2026, max_results=None, options={})


class Api:
    """http_get_json taklidi: anahtarlı / anahtarsız istekleri ayırır; hata verilirse fırlatır."""

    def __init__(self, n=250, anon_error=None, key_left="0.5"):
        self.n, self.anon_error, self.key_left, self.calls = n, anon_error, key_left, []

    def __call__(self, url, headers, limiter, progress, name, **kw):
        keyed = "Authorization" in headers
        self.calls.append(("key" if keyed else "anon", limiter.name))
        if not keyed and self.anon_error:
            raise self.anon_error
        left = self.key_left if keyed else "0.0989"
        return ({"meta": {"count": self.n}, "results": []},
                {"x-ratelimit-cost-usd": "0.001", "x-ratelimit-remaining-usd": left, "x-ratelimit-limit-usd": "1" if keyed else "0.1"})


@pytest.fixture
def src(monkeypatch, tmp_path):
    monkeypatch.setattr(RateLimiter.__init__, "__defaults__", (1.0, str(tmp_path), True, True))
    monkeypatch.setattr(RateLimiter, "blocked_until", staticmethod(lambda name, state_dir=None: None))
    return oa.OpenAlexSource()


def _api(monkeypatch, **kw):
    api = Api(**kw)
    monkeypatch.setattr(oa, "http_get_json", api)
    return api


def test_count_without_key_budget(src, monkeypatch):
    api = _api(monkeypatch)
    total, notes = src.count_details(Q, KEY)
    assert total == 250 and api.calls == [("anon", oa.ANON_LIMITER)]
    assert src.observed == {}                                    # anahtarsız bütçe anahtarınki sanılmaz
    assert "Bugün kalan" not in notes[0] and "anahtarsız" in notes[1]


def test_count_shows_last_known_key_budget(src, monkeypatch):
    _api(monkeypatch)
    src.observe(remaining="0.0010", limit="1")
    _, notes = src.count_details(Q, KEY)
    assert "Bugün kalan bütçe: 0.0010 $ (1 dk önceki bilgi)." in notes[0] and "yetmiyor; kalanı bütçe yenilenince" in notes[0]
    src._observed["at"] = time.time() - 86400                    # dünkü bilgi: bütçe yenilendi, gösterilmez
    assert "Bugün kalan" not in src.count_details(Q, KEY)[1][0]
    assert src._key_budget() is None


def test_exhausted_key_budget_is_zero(src, monkeypatch):
    api = _api(monkeypatch)
    monkeypatch.setattr(RateLimiter, "blocked_until", staticmethod(lambda name, state_dir=None: time.time() + 40000 if name == "openalex" else None))
    total, notes = src.count_details(Q, KEY)
    assert total == 250 and api.calls == [("anon", oa.ANON_LIMITER)]   # anahtarın bütçesi dolu olsa da sayılır
    assert "Bugün kalan bütçe: 0.0000 $." in notes[0]
    assert [r["value"] for r in src.rate_quota(KEY) if r["label"] == "Bugün kalan bütçe"] == ["0.0000 $"]


@pytest.mark.parametrize("err", [
    SourceError("doldu", "HTTP 429: {}", limited=True, retry_at=1e10), SourceError("çok istek", "HTTP 429: x"),
    SourceError("anahtar gerekli", "HTTP 401: x"), SourceError("bekleme", "hız sınırı: 40 sn beklemek gerekiyordu"),
    common.rate_stop("OpenAlex", 40000)])
def test_falls_back_to_key(src, monkeypatch, err):
    api = _api(monkeypatch, anon_error=err)
    total, notes = src.count_details(Q, KEY)
    assert total == 250 and api.calls == [("anon", oa.ANON_LIMITER), ("key", "openalex")]
    assert "Bugün kalan bütçe: 0.5000 $." in notes[0] and len(notes) == 1
    assert src.observed["remaining"] == "0.5"


@pytest.mark.parametrize("err", [SourceError("sorgu hatalı", "HTTP 400: x"), SourceError("bağlanılamadı", "URLError: x")])
def test_query_and_network_errors_are_not_repeated(src, monkeypatch, err):
    api = _api(monkeypatch, anon_error=err)
    with pytest.raises(SourceError):
        src.count_details(Q, KEY)
    assert [c[0] for c in api.calls] == ["anon"]


def test_without_key_single_request(src, monkeypatch):
    api = _api(monkeypatch)
    _, notes = src.count_details(Q, {})
    assert api.calls == [("anon", "openalex")] and "Bugün kalan bütçe: 0.0989 $." in notes[0] and len(notes) == 1


def test_download_uses_key(src, monkeypatch):
    api = _api(monkeypatch)
    from common import Progress
    list(src.fetch(Q, KEY, Progress()))
    assert {c for c in api.calls} == {("key", "openalex")}


def test_texts_translated(client):
    i18n = client.get("/i18n.js").text
    assert '"Sayım anahtarsız yapıldı; API anahtarınızın günlük bütçesinden düşmedi.":' in i18n
