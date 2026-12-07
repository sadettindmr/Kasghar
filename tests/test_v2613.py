"""2.6.13: Semantic Scholar — anahtar 429 alınca ortak havuza geçiş, 429'da üstel bekleme, token ile kaldığı yerden
devam, büyük aramalarda paralel yıl dilimleri, hafif sayım; tam metinde POST /paper/batch (500 DOI)."""

from __future__ import annotations

import io
import json
import urllib.error

import pytest

import fulltext_fetch
from common import Progress, RateLimiter, SourceError
from sources import semanticscholar as s2
from sources.base import SearchQuery


@pytest.fixture(autouse=True)
def _reset_key_pause():
    s2._key_paused_until, s2._key_fails = 0.0, 0
    yield
    s2._key_paused_until, s2._key_fails = 0.0, 0


class FakeAPI:
    """http_get_json yerine: sayfalar (year, token) → (öğeler, sonraki token); anahtarlı istekte isteğe bağlı 429."""

    def __init__(self, pages, key_429=False, total=None):
        self.pages, self.key_429, self.total, self.calls = pages, key_429, total, []

    def __call__(self, url, headers, limiter, progress, name, fatal=None, retries=6, **kw):
        q = dict(x.split("=", 1) for x in url.split("?", 1)[1].split("&"))
        self.calls.append({"key": "x-api-key" in headers, **q})
        if self.key_429 and "x-api-key" in headers:
            raise fatal(429, '{"message": "Too Many Requests"}')
        items, nxt = self.pages[(q.get("year", "").replace("%2C", ","), q.get("token"))]
        out = {"total": self.total if self.total is not None else sum(len(v[0]) for v in self.pages.values()), "data": items}
        if nxt:
            out["token"] = nxt
        return out


class Prog(Progress):
    def __init__(self, saved=None):
        self.saved, self.fn = saved, None

    def track_state(self, fn):
        self.fn = fn

    def resume_state(self):
        return self.saved

    def sleep(self, seconds):
        pass


def _items(prefix, n):
    return [{"paperId": f"{prefix}{i}"} for i in range(n)]


def _q(**kw):
    return SearchQuery(keywords="sepsis", from_year=kw.get("fy"), to_year=kw.get("ty"), max_results=kw.get("mx"), options={})


def test_key_429_falls_back_to_shared_pool(monkeypatch):
    api = FakeAPI({("", None): (_items("a", 3), None)}, key_429=True)
    monkeypatch.setattr(s2, "http_get_json", api)
    src = s2.SemanticScholarSource()
    got = [x["paperId"] for x in src.fetch(_q(), {"api_key": "k"}, Prog())]
    assert got == ["a0", "a1", "a2"]
    assert [c["key"] for c in api.calls] == [True, False]   # anahtarla 429 → o istek beklemeden anahtarsız
    assert not s2.key_paused()                               # tek 429 anahtarı bırakmaz: sonraki istek yine anahtarla
    for _ in range(2):
        list(src.fetch(_q(), {"api_key": "k"}, Prog()))
    assert [c["key"] for c in api.calls] == [True, False] * 3 and s2.key_paused()   # art arda 3 → dinlenir
    list(src.fetch(_q(), {"api_key": "k"}, Prog()))
    assert api.calls[-1]["key"] is False                     # dinlenme süresince anahtar gönderilmez


def test_key_success_resets_failure_count(monkeypatch):
    n = {"i": 0}

    def alt(url, headers, limiter, progress, name, fatal=None, retries=6, **kw):
        n["i"] += 1
        if "x-api-key" in headers and n["i"] % 3 == 1:   # anahtarla aralıklı 429
            raise fatal(429, "{}")
        return {"total": 1, "data": [{"paperId": "x"}]}
    monkeypatch.setattr(s2, "http_get_json", alt)
    src = s2.SemanticScholarSource()
    for _ in range(6):
        list(src.fetch(_q(), {"api_key": "k"}, Prog()))
    assert not s2.key_paused()


def test_shared_pool_429_retries_with_backoff(monkeypatch):
    n = {"i": 0}

    def flaky(url, headers, limiter, progress, name, fatal=None, retries=6, **kw):
        n["i"] += 1
        if n["i"] < 3:
            raise SourceError("rate", "HTTP 429: too many")
        return {"total": 1, "data": [{"paperId": "x"}]}
    monkeypatch.setattr(s2, "http_get_json", flaky)
    got = list(s2.SemanticScholarSource().fetch(_q(), {}, Prog()))
    assert [x["paperId"] for x in got] == ["x"] and n["i"] == 3


def test_count_requests_only_paper_id(monkeypatch):
    api = FakeAPI({("", None): ([], None)}, total=42)
    monkeypatch.setattr(s2, "http_get_json", api)
    assert s2.SemanticScholarSource().count(_q(), {}) == 42
    assert api.calls[0]["fields"] == "paperId"


def test_chain_resumes_from_saved_token(monkeypatch):
    pages = {("", None): (_items("p", 3), "T1"), ("", "T1"): (_items("q", 3), "T2"), ("", "T2"): (_items("r", 2), None)}
    api = FakeAPI(pages)
    monkeypatch.setattr(s2, "http_get_json", api)
    src = s2.SemanticScholarSource()
    prog = Prog()
    gen = src.fetch(_q(), {}, prog)
    first = [next(gen)["paperId"] for _ in range(4)]   # p0 p1 p2 q0
    state = prog.fn()
    assert first == ["p0", "p1", "p2", "q0"] and state["chain"] == {"token": "T1", "skip": 1, "seen": 4}
    gen.close()
    api.calls.clear()
    rest = [x["paperId"] for x in src.fetch(_q(), {}, Prog(saved=state), start=4)]
    assert rest == ["q1", "q2", "r0", "r1"]
    assert api.calls[0].get("token") == "T1"           # önceki sayfalar yeniden indirilmedi


def test_large_ranged_search_uses_parallel_year_slices(monkeypatch):
    monkeypatch.setattr(s2, "SLICE_MIN", 5)
    pages = {("2020-2022", None): (_items("z", 2), "Z"),
             ("2020", None): (_items("a", 3), "A1"), ("2020", "A1"): (_items("b", 2), None),
             ("2021", None): (_items("c", 4), None), ("2022", None): ([], None)}
    api = FakeAPI(pages, total=9)
    monkeypatch.setattr(s2, "http_get_json", api)
    prog = Prog()
    got = sorted(x["paperId"] for x in s2.SemanticScholarSource().fetch(_q(fy=2020, ty=2022), {}, prog))
    assert got == sorted(["a0", "a1", "a2", "b0", "b1", "c0", "c1", "c2", "c3"])
    st = prog.fn()
    assert {x["year"] for x in st["slices"]} == {2020, 2021, 2022} and all(x["done"] for x in st["slices"])
    # kayıt sınırı varsa (kısmi indirme) dilimlenmez
    api.calls.clear()
    got = [x["paperId"] for x in s2.SemanticScholarSource().fetch(_q(fy=2020, ty=2022, mx=2), {}, Prog())]
    assert got == ["z0", "z1"] and all("year" not in c or c["year"] == "2020-2022" for c in api.calls)


def test_fulltext_batch_queries_500_dois_once(monkeypatch, tmp_path):
    sent = []

    class Resp(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def urlopen(req, timeout=0):
        ids = json.loads(req.data)["ids"]
        sent.append((req.get_method(), req.full_url, len(ids), req.get_header("X-api-key")))
        if req.get_header("X-api-key"):
            raise urllib.error.HTTPError(req.full_url, 429, "Too Many", {}, io.BytesIO(b"{}"))
        return Resp(json.dumps([{"openAccessPdf": {"url": f"https://x/{i}.pdf"}} if i % 2 == 0 else None
                                for i, _ in enumerate(ids)]).encode())
    monkeypatch.setattr(fulltext_fetch.urllib.request, "urlopen", urlopen)
    lim = RateLimiter("s2-test", default_interval=0, use_headers=False, hold=False, state_dir=str(tmp_path))
    works = [{"work_id": i + 1, "record_id": i + 1, "doi": f"10.1/{i}", "members": []} for i in range(600)]
    job = fulltext_fetch.FetchJob("j", works, {"s2_key": "k"}, None, None)
    assert job._s2_urls("10.1/0", lim) == ["https://x/0.pdf"]
    # anahtar 429 → anahtarsız; ilk istek 500 DOI (sıradakiler) kapsar
    assert [s[2] for s in sent] == [500, 500] and sent[0][3] == "k" and sent[1][3] is None
    assert sent[1][0] == "POST" and "paper/batch" in sent[1][1]
    assert job._s2_urls("10.1/1", lim) == [] and job._s2_urls("10.1/498", lim) == ["https://x/498.pdf"]
    assert len(sent) == 2                                   # önbellekten
    job._pos = 499
    job._s2_urls("10.1/500", lim)
    assert [(x[2], x[3]) for x in sent[2:]] == [(100, "k"), (100, None)]   # kalan 100 DOI; anahtar yine denenir
    job._s2_fails = 3
    job._s2 = {}
    job._s2_urls("10.1/500", lim)
    assert sent[-1][3] is None and len(sent) == 5            # art arda 3 anahtar 429'u: bu işte anahtarsız


# --- literatür taramasına sonradan kaynak ekleme (/api/multi/runs/{id}/sources) ---

@pytest.fixture
def fake2():
    from fake_source import FakeSource
    from sources import SOURCES

    class Fake2(FakeSource):
        id, name, abbr = "fake2", "Sahte kaynak 2", "F2"
        items: list[dict] = []
    src = Fake2()
    SOURCES[src.id] = src
    yield src
    SOURCES.pop(src.id, None)


def test_add_source_to_finished_multi(client, db, fake, fake2):
    from fake_source import article
    from helpers import start_multi, wait_multi
    fake.reset([article(1), article(2)])
    fake2.reset([article(2), article(3)])   # biri ortak (aynı DOI → aynı eser)
    mid = start_multi(client)
    r = wait_multi(client, mid)
    assert r["state"] == "done" and r["summary"]["prisma"]["identified"] == 2
    assert client.post(f"/api/multi/runs/{mid}/sources", json={"sources": ["fake"]}).status_code == 409   # zaten var
    res = client.post(f"/api/multi/runs/{mid}/sources", json={"sources": ["fake2"]})
    assert res.status_code == 200, res.text
    r = wait_multi(client, mid)
    assert r["state"] == "done", r
    s = r["summary"]
    assert [x["id"] for x in s["sources"]] == ["fake", "fake2"]
    assert s["prisma"]["identified"] == 4 and s["unique_works"] == 3
    assert [x["id"] for x in s["strategy"]] == ["fake", "fake2"]
    with db.connect() as conn:   # ilk kaynak yeniden aranmadı: tek arama kaydı
        assert conn.execute("SELECT count(*) AS n FROM searches WHERE source = 'fake'").fetchone()["n"] == 1


def test_add_source_while_fetching(client, db, fake, fake2):
    from fake_source import article
    from helpers import start_multi, wait_for, wait_multi
    fake.reset([article(i) for i in range(1, 6)], delay=0.4)   # ~2 sn sürer
    fake2.reset([article(10)])
    mid = start_multi(client)
    wait_for(lambda: client.get(f"/api/multi/runs/{mid}").json().get("job_ids", {}).get("fake"))
    res = client.post(f"/api/multi/runs/{mid}/sources", json={"sources": ["fake2"]})
    assert res.status_code == 200, res.text
    r = wait_multi(client, mid)
    assert r["state"] == "done", r
    assert {x["id"] for x in r["summary"]["sources"]} == {"fake", "fake2"}
    assert r["summary"]["prisma"]["identified"] == 6
