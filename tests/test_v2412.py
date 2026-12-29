"""2.4.12: metadata tamamlamada paralel gruplar, bulunamayanlar için 30 günlük bekleme, araştırma ön işleminin alt işi."""

from __future__ import annotations

import threading
import time

from fake_source import article
from helpers import run_search


def _works(n):
    return [{"work_id": i, "title": f"w{i}", "doi": f"10.1/{i}", "pmid": None, "sources": []} for i in range(1, n + 1)]


def test_enrich_batches_run_in_parallel_and_progress_in_order(fake, monkeypatch):
    import enrich
    monkeypatch.setattr(enrich, "BATCH", 2)
    monkeypatch.setattr(enrich, "SOURCES_ORDER", ["crossref"])
    active, peak, lock = [0], [0], threading.Lock()

    def slow_crossref(dois):
        with lock:
            active[0] += 1
            peak[0] = max(peak[0], active[0])
        time.sleep(0.15)
        with lock:
            active[0] -= 1
        return [{"DOI": d} for d in dois if d.endswith(("1", "4"))]     # 1 ve 4 bulundu

    batches, cursors = [], []
    job = enrich.EnrichJob("t", _works(8), {}, save=lambda s, items: len(items),
                           save_state=lambda j: cursors.append(max(j.processed) if j.processed else 0),
                           on_batch=lambda ids, found: batches.append((ids, set(found))))
    monkeypatch.setattr(job, "_crossref", slow_crossref)
    t = time.monotonic()
    job.run()
    assert job.state == "done" and peak[0] > 1 and time.monotonic() - t < 0.15 * 4
    assert [ids for ids, _ in batches] == [[1, 2], [3, 4], [5, 6], [7, 8]]       # sırayla bildirilir
    assert batches[0][1] == {1} and batches[1][1] == {4}
    assert cursors == sorted(cursors) and job.counts["none"] == 6 and job.counts["crossref"] == 2


def test_enrich_cancel_stops_remaining_batches(fake, monkeypatch):
    import enrich
    monkeypatch.setattr(enrich, "BATCH", 1)
    monkeypatch.setattr(enrich, "SOURCES_ORDER", ["crossref"])
    seen = []
    job = enrich.EnrichJob("t", _works(40), {}, save=lambda s, items: 0)

    def crossref(dois):
        seen.append(dois[0])
        if len(seen) == 3:
            job.cancel()
        time.sleep(0.02)
        return []
    monkeypatch.setattr(job, "_crossref", crossref)
    job.run()
    assert job.state == "cancelled" and len(seen) < 40


def test_not_found_works_wait_30_days(client, db, fake):
    from api_fulltext import _mark_enrich
    from db import RecordFilter
    fake.reset([article(i, abstract=None) for i in range(1, 4)])
    run_search(client)
    ids = [c["work_id"] for c in db.enrich_candidates(None, RecordFilter(), 100)]
    _mark_enrich(ids, found={ids[0]})                     # yalnızca ilki bir kaynakta bulundu
    with db.connect() as conn:
        conn.execute("UPDATE prep_checks SET checked_at = now() - interval '25 hours'")
    assert [c["work_id"] for c in db.enrich_candidates(None, RecordFilter(), 100)] == [ids[0]]
    with db.connect() as conn:
        conn.execute("UPDATE prep_checks SET checked_at = now() - interval '31 days'")
    assert len(db.enrich_candidates(None, RecordFilter(), 100)) == 3


def test_research_prep_enrich_job_nested_in_background(monkeypatch):
    """Araştırmanın ön işleminin başlattığı metadata işi arka plan listesinde ayrı süreç değil, alt işlem."""
    import api_search
    from core import enrich_jobs, scan_jobs

    class FakeEnrich:
        id, state = "e1", "running"

        def snapshot(self):
            return {"id": "e1", "done": 1, "total": 10, "added": 0, "elapsed": 1, "eta": 5}

    class FakeTask:
        id, kind, state = "t1", "research_prep", "running"
        task_state = {"sub_abstracts": {"job": "e1"}}

        def snapshot(self):
            return {"kind": "research_prep", "id": "t1", "done": 1, "total": 10, "elapsed": 1, "eta": 5,
                    "label": "Araştırmanın ön işlemi", "link": None, "stage": None, "detail": None}

    monkeypatch.setitem(enrich_jobs, "e1", FakeEnrich())
    monkeypatch.setitem(scan_jobs, "t1", FakeTask())
    bg = api_search.active_jobs()["background"]
    top = [b["id"] for b in bg]
    assert "e1" not in top and [c["id"] for c in next(b for b in bg if b["id"] == "t1")["children"]] == ["e1"]


def test_openalex_timeouts_are_bisected_and_skipped(fake, monkeypatch):
    """OpenAlex bazı DOI filtrelerinde yanıt vermiyor: zaman aşımında grup bölünür, sorunlu DOI atlanır."""
    import enrich
    from common import SourceError
    from sources import SOURCES
    asked = []

    def requester(*a, **k):
        def request(params):
            part = params["filter"][4:].split("|")
            asked.append(len(part))
            if "10.1/bad" in part:
                e = SourceError("zaman aşımı")
                e.timed_out = True
                raise e
            return {"results": [{"doi": f"https://doi.org/{d}"} for d in part]}, {}
        return request
    monkeypatch.setattr(SOURCES["openalex"], "_requester", requester)
    job = enrich.EnrichJob("t", [], {}, save=lambda s, items: 0)
    got = job._openalex([f"10.1/{i}" for i in range(7)] + ["10.1/bad"])
    assert len(got) == 7 and job.counts["skipped"] == 1 and asked[0] == 8 and max(asked[1:]) < 8


def test_request_limits_cap_timeout_and_retries(monkeypatch):
    import common
    seen = {}

    def fake_urlopen(req, timeout):
        seen.setdefault("timeouts", []).append(timeout)
        raise TimeoutError("timed out")
    monkeypatch.setattr(common.urllib.request, "urlopen", fake_urlopen)
    lim = common.RateLimiter("test-limits", default_interval=0, state_dir="/tmp/kasghar-test-rl")
    with common.request_limits(15, 1):
        try:
            common.http_get_json("http://example.invalid/x", {}, lim, common.Progress(), "Deneme")
        except common.SourceError as e:
            assert e.timed_out
    assert seen["timeouts"] == [15]
