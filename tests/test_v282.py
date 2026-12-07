"""2.8.2: OpenAlex tüm sonuçları günden güne değişmeyen sırayla indirir (alaka puanı her gün değişir; ertesi gün
sürdürülen imleçte kayıtlar tekrar gelir / atlanır); "yazılan" sayısı aramaya bağlı tekil kayıttır; literatür
taramasında kaynağı yeniden indirme (aynı arama kaydına) ve başka tarama sürerken sıraya alma."""

from __future__ import annotations


from sources.base import SearchQuery
from test_v2614 import JobProg, _oa


def _q(mx=None, sort=None):
    return SearchQuery(keywords="septic", from_year=2016, to_year=2026, max_results=mx,
                       options={"sort": sort} if sort else {})


# --- OpenAlex sıralaması ---

def test_openalex_full_download_uses_stable_sort(monkeypatch):
    import sources.openalex as oa
    src, fake = _oa(monkeypatch, 250)
    prog = JobProg()
    got = [x["id"] for x in src.fetch(_q(), {}, prog)]
    assert len(got) == 250
    assert {c.get("sort") for c in fake.calls} == {oa.FULL_SORT}
    assert prog.commit()["sort"] == oa.FULL_SORT            # devam durumu sırayı da saklar


def test_openalex_full_download_ignores_score_sort_option(monkeypatch):
    import sources.openalex as oa
    src, fake = _oa(monkeypatch, 150)
    list(src.fetch(_q(sort="cited"), {}, JobProg()))
    assert {c.get("sort") for c in fake.calls} == {oa.FULL_SORT}


def test_openalex_partial_download_keeps_chosen_order(monkeypatch):
    src, fake = _oa(monkeypatch, 500)
    list(src.fetch(_q(mx=120), {}, JobProg()))
    assert all("sort" not in c for c in fake.calls)       # alaka sırası (OpenAlex varsayılanı)
    fake.calls = []
    list(src.fetch(_q(mx=120, sort="cited"), {}, JobProg()))
    assert {c.get("sort") for c in fake.calls} == {"cited_by_count:desc"}


def test_openalex_resume_keeps_order_of_first_run(monkeypatch):
    import sources.openalex as oa
    src, fake = _oa(monkeypatch, 300)
    # 2.8.2 öncesi devam durumu ("sort" yok): ilk çalışma alaka sırasıyla indirmişti, aynı sırayla sürer
    rest = [x["id"] for x in src.fetch(_q(), {}, JobProg(saved={"cursor": "100", "seen": 100}), start=100)]
    assert rest == [f"W{i}" for i in range(100, 300)] and all("sort" not in c for c in fake.calls)
    fake.calls = []
    rest = [x["id"] for x in src.fetch(_q(), {}, JobProg(saved={"cursor": "200", "seen": 200, "sort": oa.FULL_SORT}),
                                       start=200)]
    assert rest == [f"W{i}" for i in range(200, 300)] and {c.get("sort") for c in fake.calls} == {oa.FULL_SORT}


# --- yazılan = aramaya bağlı tekil kayıt ---

def test_written_counts_linked_records_after_overlapping_resume(client, db, fake):
    import core
    from fake_source import article
    from helpers import run_search, wait_for
    fake.reset([article(i) for i in range(10)], fail_after=6)
    first = run_search(client)
    assert first["state"] == "interrupted" and first["written"] == 6
    sid = first["search_id"]
    # kaynak sürdürmede sırayı değiştirmiş gibi: konum 2'den, önceki kayıtların bir kısmı yeniden gelir
    job = core._start_search_job(core.SearchRequest(source="fake", keywords="sepsis", target="db"), None,
                                 {"search_id": sid, "position": 2, "written": 6, "new_records": 6})
    wait_for(lambda: job.state != "running")
    assert job.state == "done" and job.written == 10      # 6 + 8 değil: tekrar gelenler bir kez
    row = client.get("/api/searches").json()
    rows = row if isinstance(row, list) else row.get("searches") or row.get("items") or []
    mine = next(x for x in rows if x["id"] == sid)
    assert mine["saved_count"] == 10


# --- literatür taramasında kaynağı yeniden indir ---

def _done_multi(client, fake, n):
    from fake_source import article
    from helpers import start_multi, wait_multi
    fake.reset([article(i) for i in range(n)])
    mid = start_multi(client, tag="T282")
    r = wait_multi(client, mid)
    assert r["state"] == "done", r
    return mid, r


def test_refetch_source_fills_missing_and_refreshes_summary(client, db, fake):
    from fake_source import article
    from helpers import wait_multi
    mid, r = _done_multi(client, fake, 3)
    jid, search_id = r["job_ids"]["fake"], r["search_ids"]["fake"]
    assert r["summary"]["prisma"]["identified"] == 3
    fake.reset([article(i) for i in range(5)])            # kaynakta eksik kalmış 2 kayıt
    res = client.post(f"/api/multi/runs/{mid}/refetch", json={"sources": ["fake"]})
    assert res.status_code == 200, res.text
    assert res.json()["queued"] is False
    r = wait_multi(client, mid)
    assert r["state"] == "done", r
    assert r["job_ids"]["fake"] == jid and r["search_ids"]["fake"] == search_id   # aynı iş ve arama kaydı
    per = {x["id"]: x for x in r["summary"]["sources"]}
    assert per["fake"]["saved"] == 5 and r["summary"]["prisma"]["identified"] == 5
    assert r["summary"]["prisma_table"]["rows"][0]["saved"] == 5
    strat = r["summary"]["strategy"][0]
    assert strat["refetched_at"] and strat["searched_at"] and strat["retrieved"] == 5
    assert len(r["params"]["refetches"]) == 1 and "refetch" not in r["params"]
    report = client.get(f"/api/multi/runs/{mid}/report")
    assert report.status_code in (200, 404)               # rapor yalnızca PRISMA / PROSPERO seçiliyse


def test_refetch_rejects_unknown_source(client, db, fake):
    mid, _ = _done_multi(client, fake, 2)
    res = client.post(f"/api/multi/runs/{mid}/refetch", json={"sources": ["nope"]})
    assert res.status_code == 400


def test_refetch_is_queued_while_another_scan_runs(client, db, fake, monkeypatch):
    import api_multi
    from fake_source import article
    from helpers import wait_multi
    mid, _ = _done_multi(client, fake, 2)
    monkeypatch.setattr(api_multi, "_running_multi", lambda: 999)
    res = client.post(f"/api/multi/runs/{mid}/refetch", json={"sources": ["fake"]})
    assert res.status_code == 200 and res.json() == {"multi_id": mid, "queued": True, "after": 999, "sources": ["fake"]}
    r = client.get(f"/api/multi/runs/{mid}").json()
    assert r["state"] == "queued" and r["params"]["refetch"]["sources"] == ["fake"]
    assert any(x["id"] == mid and x["state"] == "queued" for x in client.get("/api/multi/runs").json())
    assert client.post(f"/api/multi/runs/{mid}/refetch", json={"sources": ["fake"]}).status_code == 409
    # sıradan çıkar: önceki durum geri gelir, özet korunur
    assert client.post(f"/api/multi/runs/{mid}/refetch/cancel").status_code == 200
    r = client.get(f"/api/multi/runs/{mid}").json()
    assert r["state"] == "done" and "refetch" not in r["params"] and r["summary"]["prisma"]["identified"] == 2
    # yeniden sıraya al; süren tarama bitince (start_queued) kendiliğinden başlar
    client.post(f"/api/multi/runs/{mid}/refetch", json={"sources": ["fake"]})
    assert api_multi.start_queued() is None               # tarama hâlâ sürüyor: beklenir
    fake.reset([article(i) for i in range(4)])
    monkeypatch.setattr(api_multi, "_running_multi", lambda: None)
    assert api_multi.start_queued() == mid
    r = wait_multi(client, mid)
    assert r["state"] == "done" and r["summary"]["prisma"]["identified"] == 4


def test_refetch_cancel_without_queue_is_409(client, db, fake):
    mid, _ = _done_multi(client, fake, 1)
    assert client.post(f"/api/multi/runs/{mid}/refetch/cancel").status_code == 409
