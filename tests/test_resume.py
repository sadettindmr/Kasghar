"""Sürdürme: açılışta sürdürülemeyen (yetim) işler, çift görev satırları ve Scopus'un kurum ağı sınırı (ağ yok)."""

from __future__ import annotations

import time

import pytest

from fake_source import article
from helpers import start_multi, wait_for, wait_multi


def test_orphaned_running_job_is_resumable(client, db, fake, monkeypatch):
    """Açılış bittikten sonra jobs tablosunda "running" kalıp bellekte çalışmayan kaynak işi yarım kalmış
    sayılır: literatür taraması onu kendiliğinden sürdürür (eskiden sonsuza dek bekliyordu)."""
    import api_multi
    import core
    assert core.STARTUP_DONE.is_set()
    monkeypatch.setattr(api_multi, "MULTI_RETRY_WAITS", (0, 0, 0))
    fake.reset([article(i) for i in range(60)], delay=0.05)
    mid = start_multi(client)
    jid = wait_for(lambda: ((r := client.get(f"/api/multi/runs/{mid}").json())["live"].get("fake", {}).get("done") or 0) >= 10
                   and db.multi_get(mid)["job_ids"]["fake"])
    # uygulama kapanırken iş "running" kaydedilir; açılışta sürdürülemediğini varsay (bellekten çıkar)
    core.SHUTTING_DOWN.set()
    try:
        core.jobs[jid].cancel()
        time.sleep(1.5)
    finally:
        core.SHUTTING_DOWN.clear()
    fake.reset([article(i) for i in range(60)])
    with core.jobs_lock:
        del core.jobs[jid]
    row = db.get_job(jid)
    assert row["state"] == "running"
    assert core.stored_job_state(row) == ("interrupted", core.ORPHANED)
    r = wait_multi(client, mid)
    assert r["state"] == "done" and r["jobs"]["fake"]["state"] == "done"
    with db.connect() as conn:
        assert conn.execute("SELECT count(*) AS n FROM records").fetchone()["n"] == 60


def test_duplicate_task_rows_resume_once(db, app_main):
    rows = [{"id": "new", "kind": "task:multi_search", "params": {"params": {"multi_id": 7}}, "progress": {}},
            {"id": "old", "kind": "task:multi_search", "params": {"params": {"multi_id": 7}}, "progress": {}},
            {"id": "other", "kind": "task:multi_search", "params": {"params": {"multi_id": 8}}, "progress": {}},
            {"id": "s1", "kind": "search_db", "params": {}, "progress": {}}]
    for r in rows[:3]:
        db.save_job(r["id"], r["kind"], r["params"], "running", {})
    kept = app_main._dedupe_tasks(rows)
    assert [r["id"] for r in kept] == ["new", "other", "s1"]
    assert db.get_job("old")["state"] == "cancelled" and db.get_job("new")["state"] == "running"


class _Scopus:
    """Scopus Search API taklidi: cursor yalnızca kurum ağında (campus=True) çalışır."""

    def __init__(self, n):
        self.n, self.campus, self.calls = n, False, []
        self.ids = [f"2-s2.0-{i}" for i in range(n)]  # Scopus'taki güncel sıra

    def requester(self, src, query, settings, progress):
        from common import SourceError
        from sources.scopus import CURSOR_RESTRICTED

        def request(extra):
            self.calls.append(dict(extra))
            if extra.get("count") == 1 and "cursor" not in extra and "start" not in extra:
                return {"opensearch:totalResults": str(self.n), "entry": [{"eid": "x"}]}
            if "cursor" in extra:
                if not self.campus:
                    raise SourceError(CURSOR_RESTRICTED)
                pos = 0 if extra["cursor"] == "*" else int(extra["cursor"])
            else:
                pos = extra["start"]
            page = [{"eid": self.ids[i]} for i in range(pos, min(self.n, pos + extra["count"]))]
            nxt = {"@next": str(pos + len(page))} if pos + len(page) < self.n else {}
            return {"opensearch:totalResults": str(self.n), "entry": page, "cursor": nxt}
        return request


def test_scopus_cap_is_resumable_from_campus(monkeypatch):
    """Kurum ağı dışında 5.000'de durur ("yarım kaldı", limited); kurum ağından Sürdür kalanı getirir."""
    import sources.scopus as sc
    from common import Progress, SourceError
    from sources.base import SearchQuery
    monkeypatch.setattr(sc, "OFFSET_MAX", 100)
    monkeypatch.setattr(sc.ScopusSource, "offset_cap", 100)
    fake = _Scopus(260)
    monkeypatch.setattr(sc.ScopusSource, "_requester", lambda self, q, s, p: fake.requester(self, q, s, p))
    src = sc.ScopusSource()
    q = SearchQuery(keywords="sepsis", from_year=None, to_year=None, max_results=None, options={})
    got = []
    with pytest.raises(SourceError) as e:
        for it in src.fetch(q, {"api_key": "k"}, Progress()):
            got.append(it["eid"])
    assert e.value.limited and "kurum ağına bağlanın" in str(e.value) and "260" in str(e.value)
    assert got == [f"2-s2.0-{i}" for i in range(100)]
    # hâlâ kurum ağı dışında: hemen aynı açıklamayla durur, kayıt istenmez
    fake.calls.clear()
    with pytest.raises(SourceError) as e:
        list(src.fetch(q, {"api_key": "k"}, Progress(), start=100))
    assert e.value.limited and all(c["count"] == 1 for c in fake.calls if "start" in c)  # yalnızca sıra denetimi
    # kurum ağında: cursor çalışır, ilk 100 atlanır, kalan 160 sırayla ve eksiksiz gelir
    fake.campus = True
    rest = [it["eid"] for it in src.fetch(q, {"api_key": "k"}, Progress(), start=100)]
    assert rest == [f"2-s2.0-{i}" for i in range(100, 260)]
    assert src.observed.get("cursor_restricted") is False


def test_scopus_small_result_offcampus_is_complete(monkeypatch):
    """Sonuç 5.000'i aşmıyorsa kurum ağı dışında da iş tamamlanır (hata yok)."""
    import sources.scopus as sc
    from common import Progress
    from sources.base import SearchQuery
    monkeypatch.setattr(sc, "OFFSET_MAX", 100)
    fake = _Scopus(80)
    monkeypatch.setattr(sc.ScopusSource, "_requester", lambda self, q, s, p: fake.requester(self, q, s, p))
    q = SearchQuery(keywords="sepsis", from_year=None, to_year=None, max_results=None, options={})
    assert len(list(sc.ScopusSource().fetch(q, {"api_key": "k"}, Progress()))) == 80


def test_limited_source_is_not_auto_retried(client, db, fake, monkeypatch):
    """Erişim sınırına takılan kaynak otomatik yeniden denenmez; arama diğer adımlarla biter, Sürdür kalır."""
    import api_multi
    import fake_source
    from common import SourceError
    monkeypatch.setattr(api_multi, "MULTI_RETRY_WAITS", (0, 0, 0))
    calls = {"n": 0}
    orig = fake_source.FakeSource.fetch

    def limited_fetch(self, query, settings, progress, start=0):
        calls["n"] += 1
        yield from orig(self, query, settings, progress, start)
        raise SourceError("Sahte kaynak: kurum ağı gerekli", limited=True)

    monkeypatch.setattr(fake_source.FakeSource, "fetch", limited_fetch)
    fake.reset([article(i) for i in range(5)])
    r = wait_multi(client, start_multi(client))
    assert calls["n"] == 1 and r["state"] == "done"
    assert r["jobs"]["fake"]["state"] == "interrupted" and r["jobs"]["fake"]["limited"]


def _serve_429(headers: dict, body: bytes = b'{"message": "Too Many Requests"}'):
    import http.server
    import threading
    hits = {"n": 0}

    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            hits["n"] += 1
            self.send_response(429)
            for k, v in headers.items():
                self.send_header(k, v)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass
    srv = http.server.HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, hits


@pytest.mark.parametrize("headers, limited, wait", [
    ({}, True, None),                           # süre bildirilmedi: tekrar denemeden kes, elle sürdür
    ({"Retry-After": "1200"}, False, 1200),     # 20 dk: o anda kendiliğinden yeniden denenir
    ({"Retry-After": str(3 * 3600)}, True, 3 * 3600),  # 2 saatten uzun: elle, düğme o ana kadar kapalı
])
def test_rate_limit_policy(tmp_path, headers, limited, wait):
    from common import Progress, RateLimiter, SourceError, http_get_json
    srv, hits = _serve_429(headers)
    try:
        with pytest.raises(SourceError) as e:
            http_get_json(f"http://127.0.0.1:{srv.server_port}/x", {}, RateLimiter("r429", state_dir=str(tmp_path)),
                          Progress(), "Deneme")
    finally:
        srv.shutdown()
    assert hits["n"] == 1                         # hiçbiri tahminle tekrar denenmez
    assert e.value.limited is limited
    if wait is None:
        assert e.value.retry_at is None and "çok fazla istek" in str(e.value)
    else:
        assert abs(e.value.retry_at - time.time() - wait) < 5


def _fail_once(monkeypatch, **err):
    import fake_source
    from common import SourceError
    orig = fake_source.FakeSource.fetch
    state = {"n": 0}

    def fetch(self, query, settings, progress, start=0):
        state["n"] += 1
        for i, item in enumerate(orig(self, query, settings, progress, start)):
            if state["n"] == 1 and start + i >= 3:
                raise SourceError("Sahte kaynak: bekletiyor", **err)
            yield item
    monkeypatch.setattr(fake_source.FakeSource, "fetch", fetch)
    return state


def test_short_wait_resumes_at_reported_time(client, db, fake, monkeypatch):
    from helpers import run_search
    state = _fail_once(monkeypatch, retry_at=time.time() + 1.5)
    fake.reset([article(i) for i in range(8)])
    s = run_search(client)
    assert s["state"] == "interrupted" and s["retry_at"] and not s["limited"]
    r = client.post(f"/api/jobs/{s['id']}/resume")
    assert r.status_code == 409 and "sürdürülebilir" in r.json()["detail"]   # zamanı gelmeden elle de olmaz
    done = wait_for(lambda: (x := client.get(f"/api/jobs/{s['id']}").json())["state"] == "done" and x, timeout=20)
    assert state["n"] == 2 and done["written"] == 8


def test_long_wait_needs_manual_resume_after_time(client, db, fake, monkeypatch):
    import core
    from helpers import run_search
    _fail_once(monkeypatch, limited=True, retry_at=time.time() + 3 * 3600)
    fake.reset([article(i) for i in range(8)])
    s = run_search(client)
    assert s["state"] == "interrupted" and s["limited"] and s["id"] not in core._auto_resume_timers
    assert client.post(f"/api/jobs/{s['id']}/resume").status_code == 409
    core.jobs[s["id"]].retry_at = time.time() - 1       # zaman geldi
    assert client.post(f"/api/jobs/{s['id']}/resume").status_code == 200
    assert wait_for(lambda: client.get(f"/api/jobs/{s['id']}").json()["state"] == "done")


def test_multi_waits_for_reported_time_and_blocks_early_resume(client, db, fake, monkeypatch):
    import api_multi
    monkeypatch.setattr(api_multi, "MULTI_RETRY_WAITS", ())
    _fail_once(monkeypatch, retry_at=time.time() + 2)
    fake.reset([article(i) for i in range(8)])
    mid = start_multi(client)
    live = wait_for(lambda: (x := client.get(f"/api/multi/runs/{mid}").json())["live"].get("fake", {}).get("state") == "interrupted" and x)
    assert live["state"] == "running" and live["live"]["fake"]["retry_in"] is not None   # arama bekliyor, geri sayım var
    assert client.post(f"/api/multi/runs/{mid}/resume", json={"sources": ["fake"]}).status_code == 409
    r = wait_multi(client, mid)
    assert r["state"] == "done" and r["jobs"]["fake"]["state"] == "done"


class _ResumeProgress:
    """Devam eden işin taklidi: örnekler, kayıtlı kimlikler, baştan başlatma."""

    def __new__(cls, samples=None, known=None):
        from common import Progress

        class P(Progress):
            restarted = 0

            def samples(self):
                return dict(samples or {})

            def known(self, ids):
                return None if known is None else {i for i in ids if i in known}

            def restart(self):
                P.restarted += 1
        return P()


def _scopus(monkeypatch, n, cap=100):
    import sources.scopus as sc
    monkeypatch.setattr(sc, "OFFSET_MAX", cap)
    monkeypatch.setattr(sc.ScopusSource, "offset_cap", cap)
    fake = _Scopus(n)
    monkeypatch.setattr(sc.ScopusSource, "_requester", lambda self, q, s, p: fake.requester(self, q, s, p))
    from sources.base import SearchQuery
    q = SearchQuery(keywords="sepsis", from_year=None, to_year=None, max_results=None, options={})
    return sc, fake, q


@pytest.mark.parametrize("old_job", [False, True])
def test_scopus_resume_checks_order_on_campus(monkeypatch, old_job):
    """Kurum ağında devam: atlanan kayıtlardan rastgele olanlar örneklerle (eski işte veritabanındaki kayıtlarla)
    karşılaştırılır; aynıysa kaldığı yerden, sıra değişmişse baştan alınır."""
    sc, fake, q = _scopus(monkeypatch, 260)
    fake.campus = True
    before = list(fake.ids)
    samples = None if old_job else {p: before[p - 1] for p in range(1, 121, 7)}
    known = set(before[:120]) if old_job else None
    p = _ResumeProgress(samples, known)
    got = [x["eid"] for x in sc.ScopusSource().fetch(q, {"api_key": "k"}, p, start=120)]
    assert got == before[120:] and p.restarted == 0
    fake.ids = before[::-1]                       # Scopus'ta sıra değişti
    p = _ResumeProgress(samples, known)
    got = [x["eid"] for x in sc.ScopusSource().fetch(q, {"api_key": "k"}, p, start=120)]
    assert p.restarted == 1 and got == fake.ids   # baştan, eksiksiz


def test_scopus_resume_offcampus_restarts_when_order_changed(monkeypatch):
    """Kurum ağı dışında: sıra değişmişse yalnızca 5.000 (burada 100) alınacak olsa da baştan alınır, sonra durur."""
    from common import SourceError
    sc, fake, q = _scopus(monkeypatch, 260)
    before = list(fake.ids)
    samples = {p: before[p - 1] for p in range(1, 61)}
    p = _ResumeProgress(samples)                  # sıra aynı: kaldığı yerden (60 → 100)
    got = []
    with pytest.raises(SourceError) as e:
        got += [x["eid"] for x in sc.ScopusSource().fetch(q, {"api_key": "k"}, p, start=60)]
    assert e.value.limited and p.restarted == 0
    fake.ids = before[::-1]
    p = _ResumeProgress(samples)
    got = []
    with pytest.raises(SourceError):
        for x in sc.ScopusSource().fetch(q, {"api_key": "k"}, p, start=60):
            got.append(x["eid"])
    assert p.restarted == 1 and got == fake.ids[:100]


def test_scopus_check_reports_campus_access(monkeypatch):
    sc, fake, _ = _scopus(monkeypatch, 10)
    assert "Kurum erişimi yok" in sc.ScopusSource().check({"api_key": "k"})
    fake.campus = True
    assert "Kurum erişimi var" in sc.ScopusSource().check({"api_key": "k"})


class _EPMC:
    """Europe PMC arama taklidi: yıl aralığı (PUB_YEAR:[a TO b]), NOT PUB_YEAR ve durumsuz imleç."""

    def __init__(self, years):
        self.items = [{"id": str(i), "source": "MED", "pubYear": y} for i, y in enumerate(years)]

    def match(self, q):
        import re
        m = re.search(r"(AND|NOT) PUB_YEAR:\[(\d+) TO (\d+)\]", q or "")
        if not m:
            return self.items
        a, b = int(m.group(2)), int(m.group(3))
        inside = lambda x: x["pubYear"] is not None and a <= x["pubYear"] <= b
        return [x for x in self.items if inside(x) == (m.group(1) == "AND")]

    def requester(self, src, query, progress):
        base = src.build_query(query)

        def request(extra):
            rows = self.match(extra.get("query", base))
            if extra.get("pageSize") == 1 and extra.get("resultType") == "lite":
                return {"hitCount": len(rows)}
            pos = 0 if extra["cursorMark"] == "*" else int(extra["cursorMark"])
            page = rows[pos:pos + extra["pageSize"]]
            return {"resultList": {"result": page}, "nextCursorMark": str(pos + len(page))}
        return request


def test_europepmc_year_slices_complete_and_resume(monkeypatch):
    """Büyük arama yıl dilimlerine bölünüp paralel indirilir: tüm kayıtlar bir kez (yılı olmayanlar dahil);
    kesilince saklanan durumdan atlamadan, eksiksiz sürer."""
    import json
    import sources.europepmc as ep
    from common import Progress
    from sources.base import SearchQuery
    years = [1990 + (i * 7) % 35 for i in range(3000)] + [None] * 17
    fake = _EPMC(years)
    monkeypatch.setattr(ep, "SLICE_MIN", 500)
    monkeypatch.setattr(ep, "PAGE_SIZE", 50)
    monkeypatch.setattr(ep.EuropePMCSource, "_requester", lambda self, q, p: fake.requester(self, q, p))

    class P(Progress):
        def __init__(self, state=None):
            self.fn, self.state = None, state
        def track_state(self, fn):
            self.fn = fn
        def resume_state(self):
            return self.state

    q = SearchQuery(keywords="sepsis", from_year=None, to_year=None, max_results=None, options={})
    p, got = P(), []
    gen = ep.EuropePMCSource().fetch(q, {}, p)
    for item in gen:
        got.append(item["id"])
        if len(got) == 1234:
            break
    state = json.loads(json.dumps(p.fn()))
    gen.close()
    assert len(state["slices"]) > 2 and any("NOT PUB_YEAR" in x["q"] for x in state["slices"])
    got += [x["id"] for x in ep.EuropePMCSource().fetch(q, {}, P(state), start=len(got))]
    assert len(got) == len(set(got)) == 3017


def test_job_saves_source_state_and_resumes_from_it(client, db, fake, monkeypatch):
    """İş, kaynağın devam durumunu yazılan kayıtlarla birlikte saklar ve sürdürürken kaynağa verir."""
    import fake_source
    from common import SourceError
    from helpers import run_search
    calls = []

    def fetch(self, query, settings, progress, start=0):
        st = {"i": (progress.resume_state() or {}).get("i", 0)}
        calls.append(st["i"])
        progress.track_state(lambda: dict(st))
        progress.start(len(self.items), len(self.items))
        for i in range(st["i"], len(self.items)):
            if len(calls) == 1 and i == 7:
                raise SourceError("Sahte kaynak: yarıda kaldı")
            st["i"] = i + 1
            yield self.items[i]
    monkeypatch.setattr(fake_source.FakeSource, "fetch", fetch)
    fake.reset([article(i) for i in range(12)])
    s = run_search(client)
    assert s["state"] == "interrupted"
    assert db.get_job(s["id"])["progress"]["source_state"] == {"i": 7}
    client.post(f"/api/jobs/{s['id']}/resume")
    assert wait_for(lambda: client.get(f"/api/jobs/{s['id']}").json()["state"] == "done")
    assert calls == [0, 7]
    with db.connect() as conn:
        assert conn.execute("SELECT count(*) AS n FROM records").fetchone()["n"] == 12
