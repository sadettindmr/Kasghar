"""2.6.14: Scopus — kurum erişimiyle STANDARD görünümde sayfa başına 200 kayıt (reddedilirse 25), büyük aramalarda
paralel yayın yılı dilimleri (her dilim kendi cursor zinciri) ve dilim durumundan kaldığı yerden devam."""

from __future__ import annotations

import re

import pytest

import sources.scopus as sc
from common import Progress, SourceError
from sources.base import SearchQuery


class FakeScopus:
    """PUBYEAR > a / PUBYEAR < b içeren sorgulara göre süzen, cursor = sıradaki konum olan Scopus taklidi."""

    def __init__(self, years, campus=True, max_count=200):
        self.items = [{"eid": f"2-s2.0-{i}", "year": y} for i, y in enumerate(years)]
        self.campus, self.max_count, self.calls = campus, max_count, []

    def requester(self, src, query, settings, progress):
        base = src.build_query(query)

        def request(extra):
            self.calls.append(dict(extra))
            if extra.get("count", 0) > self.max_count:
                raise SourceError(sc.PAGE_TOO_BIG)
            q = extra.get("query") or base
            lo = re.search(r"PUBYEAR > (\d+)", q)
            hi = re.search(r"PUBYEAR < (\d+)", q)
            rows = [x for x in self.items if (not lo or x["year"] > int(lo[1])) and (not hi or x["year"] < int(hi[1]))]
            if "cursor" in extra:
                if not self.campus:
                    raise SourceError(sc.CURSOR_RESTRICTED)
                pos = 0 if extra["cursor"] == "*" else int(extra["cursor"].split(":")[1])
            else:
                pos = extra.get("start", 0)
            page = rows[pos:pos + extra["count"]]
            out = {"opensearch:totalResults": str(len(rows)), "entry": page}
            if "cursor" in extra:
                out["cursor"] = {"@next": f"c:{pos + len(page)}"}   # Scopus sonda da @next verir
            return out
        return request


class Prog(Progress):
    def __init__(self, saved=None):
        self.saved, self.fn = saved, None

    def track_state(self, fn):
        self.fn = fn

    def resume_state(self):
        return self.saved


def _setup(monkeypatch, years, **kw):
    fake = FakeScopus(years, **kw)
    monkeypatch.setattr(sc.ScopusSource, "_requester", lambda self, q, s, p: fake.requester(self, q, s, p))
    return fake


def _q(fy=None, ty=None, mx=None):
    return SearchQuery(keywords="sepsis", from_year=fy, to_year=ty, max_results=mx, options={})


def test_campus_standard_uses_200_per_page(monkeypatch):
    fake = _setup(monkeypatch, [2020] * 450)
    src = sc.ScopusSource()
    got = [x["eid"] for x in src.fetch(_q(), {"api_key": "k"}, Prog())]
    assert len(got) == 450 == len(set(got))
    pages = [c for c in fake.calls if c.get("count", 0) > 1]
    assert [c["count"] for c in pages] == [200, 200, 50] and src.page_size == 200


def test_page_too_big_falls_back_to_25(monkeypatch):
    fake = _setup(monkeypatch, [2020] * 60, max_count=25)
    got = list(sc.ScopusSource().fetch(_q(), {"api_key": "k"}, Prog()))
    assert len(got) == 60
    sizes = [c["count"] for c in fake.calls if c.get("count", 0) > 1]
    assert sizes == [60, 25, 25, 10]      # 60 kayıtlık istek reddedildi → 25


def test_complete_view_stays_25(monkeypatch):
    fake = _setup(monkeypatch, [2020] * 30)
    list(sc.ScopusSource().fetch(_q(), {"api_key": "k", "view": "COMPLETE"}, Prog()))
    assert max(c["count"] for c in fake.calls) == 25


def test_large_ranged_search_slices_by_year_in_parallel(monkeypatch):
    monkeypatch.setattr(sc, "SLICE_MIN", 10)
    years = [2018] * 7 + [2019] * 450 + [2020] * 3 + [2021] * 0
    fake = _setup(monkeypatch, years)
    prog = Prog()
    got = [x["eid"] for x in sc.ScopusSource().fetch(_q(fy=2018, ty=2021), {"api_key": "k"}, prog)]
    assert sorted(got) == sorted(x["eid"] for x in fake.items) and len(got) == len(set(got))
    st = prog.fn()
    assert [(x["lo"], x["hi"]) for x in st["slices"]] == [(2021, 2021), (2020, 2020), (2019, 2019), (2018, 2018)]
    assert all(x["done"] for x in st["slices"]) and [x["got"] for x in st["slices"]] == [0, 3, 450, 7]
    # dilim sonunda fazladan boş sayfa istenmez: 2019 → 3 sayfa (200+200+50)
    y2019 = [c for c in fake.calls if "PUBYEAR > 2018 AND PUBYEAR < 2020" in (c.get("query") or "")]
    assert len(y2019) == 3


def test_open_ended_slices():
    s = sc.ScopusSource.year_slices(_q(fy=None, ty=1992))
    assert (s[0]["lo"], s[0]["hi"]) == (1992, 1992) and (s[-1]["lo"], s[-1]["hi"]) == (None, 1990)
    s = sc.ScopusSource.year_slices(_q(fy=2025, ty=None))
    assert s[0]["hi"] is None and s[-1]["lo"] == 2025
    assert sc.ScopusSource.year_slices(_q(fy=2030, ty=2020)) == []


def test_no_slicing_offcampus_partial_or_without_years(monkeypatch):
    monkeypatch.setattr(sc, "SLICE_MIN", 10)
    fake = _setup(monkeypatch, [2019] * 20 + [2020] * 20)
    list(sc.ScopusSource().fetch(_q(), {"api_key": "k"}, Prog()))           # yıl sınırı yok
    assert not any("query" in c for c in fake.calls)
    fake.calls.clear()
    list(sc.ScopusSource().fetch(_q(fy=2019, ty=2020, mx=5), {"api_key": "k"}, Prog()))   # kısmi
    assert not any("query" in c for c in fake.calls)
    fake.campus, fake.calls = False, []
    got = list(sc.ScopusSource().fetch(_q(fy=2019, ty=2020), {"api_key": "k"}, Prog()))  # kurum dışı
    assert len(got) == 40 and not any("query" in c for c in fake.calls)


def test_sliced_resume_continues_from_saved_cursor(monkeypatch):
    monkeypatch.setattr(sc, "SLICE_MIN", 10)
    fake = _setup(monkeypatch, [2019] * 450 + [2020] * 5)
    prog = Prog()
    gen = sc.ScopusSource().fetch(_q(fy=2019, ty=2020), {"api_key": "k"}, prog)
    first = [next(gen)["eid"] for _ in range(250)]
    state = prog.fn()
    gen.close()
    fake.calls.clear()
    rest = [x["eid"] for x in sc.ScopusSource().fetch(_q(fy=2019, ty=2020), {"api_key": "k"}, Prog(saved=state))]
    assert sorted(first + rest) == sorted(x["eid"] for x in fake.items) and len(first + rest) == 455
    assert all(c.get("cursor") != "*" for c in fake.calls
               if "PUBYEAR > 2018 AND PUBYEAR < 2020" in (c.get("query") or "") and state["slices"][1]["got"] > 0)


def test_sliced_expired_cursor_restarts_slice_skipping(monkeypatch):
    monkeypatch.setattr(sc, "SLICE_MIN", 10)
    fake = _setup(monkeypatch, [2019] * 300 + [2020] * 0)
    state = {"total": 300, "slices": [
        {"lo": 2020, "hi": 2020, "cursor": None, "skip": 0, "got": 0, "done": True},
        {"lo": 2019, "hi": 2019, "cursor": "bad:x", "skip": 20, "got": 220, "done": False}]}
    orig = fake.requester

    def req(src, q, s, p):
        r = orig(src, q, s, p)

        def wrapped(extra):
            if extra.get("cursor") == "bad:x":
                raise SourceError("Scopus: geçersiz cursor")
            return r(extra)
        return wrapped
    monkeypatch.setattr(sc.ScopusSource, "_requester", lambda self, q, s, p: req(self, q, s, p))
    rest = [x["eid"] for x in sc.ScopusSource().fetch(_q(fy=2019, ty=2020), {"api_key": "k"}, Prog(saved=state))]
    assert rest == [f"2-s2.0-{i}" for i in range(220, 300)]


# --- OpenAlex: imleç devam durumunda (bütçe atlama sırasında biterse de) ---

class FakeOpenAlex:
    """OpenAlex taklidi: cursor = sıradaki konum; budget istek sonra bütçe doldu (limited + retry_at)."""

    def __init__(self, n, budget=None):
        self.n, self.budget, self.calls = n, budget, []

    def requester(self, src, query, settings, progress):
        def request(extra):
            if extra.get("per_page") == 1:
                return {"meta": {"count": self.n}, "results": []}, {}
            self.calls.append(dict(extra))
            if self.budget is not None:
                if self.budget <= 0:
                    raise SourceError("OpenAlex günlük kullanım bütçesi doldu.", limited=True, retry_at=1e10)
                self.budget -= 1
            pos = 0 if extra["cursor"] == "*" else int(extra["cursor"])
            res = [{"id": f"W{i}"} for i in range(pos, min(self.n, pos + extra["per_page"]))]
            nxt = str(pos + len(res)) if pos + len(res) < self.n else None
            return {"meta": {"count": self.n, "next_cursor": nxt}, "results": res}, {}
        return request


class JobProg(Prog):
    """Çekirdeğin Job'u gibi: hata anında track_state'in son değeri kalıcı durum olur."""

    def commit(self):
        return self.fn() if self.fn else None


def oa_sort():
    import sources.openalex as oa
    return oa.FULL_SORT  # 2.8.2: tüm sonuçlar günden güne değişmeyen sırayla


def _oa(monkeypatch, n, budget=None):
    import sources.openalex as oa
    fake = FakeOpenAlex(n, budget)
    monkeypatch.setattr(oa.OpenAlexSource, "_requester", lambda self, q, s, p: fake.requester(self, q, s, p))
    return oa.OpenAlexSource(), fake


def test_openalex_resumes_from_saved_cursor(monkeypatch):
    src, fake = _oa(monkeypatch, 25000, budget=120)
    prog, got = JobProg(), []
    with pytest.raises(SourceError):
        for x in src.fetch(_q(), {}, prog):
            got.append(x["id"])
    state = prog.commit()
    assert len(got) == 12000 and state == {"cursor": "12000", "seen": 12000, "sort": oa_sort()}
    fake.budget, fake.calls = None, []
    rest = [x["id"] for x in src.fetch(_q(), {}, JobProg(saved=state), start=len(got))]
    assert got + rest == [f"W{i}" for i in range(25000)]
    assert fake.calls[0]["cursor"] == "12000"          # baştan sayfalanmadı


def test_openalex_old_job_skip_saves_cursor_when_budget_ends(monkeypatch):
    """Eski iş (imleç yok, start > 10.000): baştan atlanır; bütçe atlarken biterse imleç yine saklanır."""
    src, fake = _oa(monkeypatch, 30000, budget=50)
    prog = JobProg()
    with pytest.raises(SourceError):
        list(src.fetch(_q(), {}, prog, start=20000))
    state = prog.commit()
    assert state == {"cursor": "5000", "seen": 5000, "sort": None}   # eski iş: seçilen (alaka) sırası
    fake.budget, fake.calls = None, []
    rest = [x["id"] for x in src.fetch(_q(), {}, JobProg(saved=state), start=20000)]
    assert rest == [f"W{i}" for i in range(20000, 30000)] and fake.calls[0]["cursor"] == "5000"
    assert len(fake.calls) == 250                     # 150 atlanan + 100 yeni sayfa (5.000'den itibaren)


def test_openalex_invalid_saved_cursor_falls_back(monkeypatch):
    src, fake = _oa(monkeypatch, 300)
    orig = fake.requester

    def req(s_, q, st, p):
        r = orig(s_, q, st, p)
        return lambda extra: (_ for _ in ()).throw(SourceError("geçersiz imleç")) if extra.get("cursor") == "bad" else r(extra)
    monkeypatch.setattr(type(src), "_requester", lambda self, q, s, p: req(self, q, s, p))
    rest = [x["id"] for x in src.fetch(_q(), {}, JobProg(saved={"cursor": "bad", "seen": 100}), start=150)]
    assert rest == [f"W{i}" for i in range(150, 300)]


def test_semantic_scholar_long_429_resumes_later(monkeypatch):
    from sources import semanticscholar as s2

    def busy(url, headers, limiter, progress, name, fatal=None, retries=6, **kw):
        raise SourceError("Semantic Scholar kısa sürede çok fazla istek gönderildiğini bildirdi.", "HTTP 429: x", limited=True)
    monkeypatch.setattr(s2, "http_get_json", busy)
    with pytest.raises(SourceError) as e:
        list(s2.SemanticScholarSource().fetch(_q(), {}, Prog()))
    assert not e.value.limited and e.value.retry_at   # "yarım kaldı" değil: kendiliğinden sürdürülür


# --- literatür taraması: bütçesi dolan kaynak beklenmez (yarım kalır, sonra sürdürülür) ---

@pytest.fixture
def budget_src():
    import time as _t
    from fake_source import FakeSource
    from sources import SOURCES

    class Budget(FakeSource):
        id, name, abbr = "fakebudget", "Bütçeli kaynak", "FB"
        items: list[dict] = []
        lim, wait, daily_budget = True, 3600.0, True

        def fetch(self, query, settings, progress, start=0):
            progress.start(len(self.items), len(self.items))
            for i, item in enumerate(self.items):
                if i < start:
                    continue
                if start == 0 and i >= 2:
                    raise SourceError("Bütçe doldu.", limited=self.lim, retry_at=_t.time() + self.wait)
                yield item
                progress.advance(i + 1)
            progress.finish()
    src = Budget()
    SOURCES[src.id] = src
    yield src
    SOURCES.pop(src.id, None)


@pytest.mark.parametrize("lim", [True, False])   # False: bütçenin yenilenmesine iki saatten az kaldı
def test_multi_does_not_wait_for_budget(client, db, fake, budget_src, lim):
    import time
    import core
    from fake_source import article
    from helpers import start_multi, wait_multi
    budget_src.lim, budget_src.wait = lim, 3600.0
    fake.reset([article(1)])
    budget_src.reset([article(i) for i in range(10, 15)])
    t0 = time.monotonic()
    mid = start_multi(client, tag="B", sources=[{"id": "fake"}, {"id": "fakebudget"}])
    r = wait_multi(client, mid)
    assert r["state"] == "done" and time.monotonic() - t0 < 60, r              # sonraki adımlar tamamlandı
    per = {x["id"]: x for x in r["summary"]["sources"]}
    assert per["fake"]["state"] == "done" and per["fakebudget"]["state"] == "interrupted"
    assert per["fakebudget"]["saved"] == 2 and r["summary"]["prisma"]["identified"] == 3
    j = r["jobs"]["fakebudget"]
    assert j["limited"] and j["done"] == 2 and j["retry_at"] > time.time()
    assert r["job_ids"]["fakebudget"] not in core._auto_resume_timers     # kendiliğinden sürdürülmez
    # bütçe yenilenmeden sürdürülemez; yenilenince kaldığı yerden sürer ve özet yenilenir
    assert client.post(f"/api/multi/runs/{mid}/resume", json={"sources": ["fakebudget"]}).status_code == 409
    core.jobs[r["job_ids"]["fakebudget"]].retry_at = time.time() - 1
    assert client.post(f"/api/multi/runs/{mid}/resume", json={"sources": ["fakebudget"]}).status_code == 200
    r = wait_multi(client, mid)
    per = {x["id"]: x for x in r["summary"]["sources"]}
    assert per["fakebudget"]["state"] == "done" and per["fakebudget"]["saved"] == 5
    assert r["summary"]["prisma"]["identified"] == 6


def test_openalex_budget_error_is_resumable_stop():
    from sources import SOURCES
    from sources.openalex import _fatal
    e = _fatal(429, '{"error": "Rate limit exceeded", "message": "Insufficient budget"}')
    assert e.limited and e.retry_at and SOURCES["openalex"].daily_budget
    assert not SOURCES["scopus"].daily_budget
