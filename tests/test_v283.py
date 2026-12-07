"""2.8.3: literatür taramasında ilerleme = kaynaktan alınan (aramaya bağlı kayıt değil): yeniden indirme yarıda kalıp
sürdürülünce "indirilen > indirilecek" görünmez; geçen süre görevlerin etkin süresidir; özet boş bölümü "null" basmaz."""

from __future__ import annotations


def _refetch_job(sid, jid=None):
    import core
    return core._start_search_job(core.SearchRequest(source="fake", keywords="sepsis", target="db"), jid,
                                  {"search_id": sid, "position": 0, "written": 0, "new_records": 0})


def test_interrupted_refetch_progress_never_exceeds_target(client, db, fake):
    import core
    from api_multi import _multi_job_states
    from fake_source import article
    from helpers import run_search, wait_for
    fake.reset([article(i) for i in range(10)])
    sid = run_search(client)["search_id"]
    # yeniden indirme: kaynakta artık 5–11 var (0–4 kalkmış, 10–11 yeni); 3 kayıttan sonra kesilir
    fake.reset([article(i) for i in range(5, 12)], fail_after=3)
    job = _refetch_job(sid)
    wait_for(lambda: job.state != "running")
    s = job.snapshot()
    assert s["state"] == "interrupted" and (s["done"], s["target"]) == (3, 7)
    assert s["written"] == 10                       # önceki indirmenin kayıtları bağlı; yeniden gelenler bir kez
    row = {"job_ids": {"fake": job.id}}
    assert _multi_job_states(row)["fake"]["done"] == 3
    core.jobs.pop(job.id)                           # uygulama yeniden başlamış gibi: jobs tablosundan
    st = _multi_job_states(row)["fake"]
    assert (st["done"], st["target"], st["written"]) == (3, 7, 10)
    job = core._resume_search(job.id)
    assert job.done >= 3                            # sürdürmede sıfırdan görünmez
    wait_for(lambda: job.state != "running")
    s = job.snapshot()
    assert s["state"] == "done" and (s["done"], s["target"], s["written"]) == (7, 7, 12)
    core.jobs.pop(job.id)
    assert _multi_job_states(row)["fake"]["done"] == 7


def test_save_records_reports_new_and_linked(client, db, fake):
    import catalog
    from fake_source import article
    from helpers import run_search
    fake.reset([article(i) for i in range(3)])
    sid = run_search(client)["search_id"]
    used: set[str] = set()
    rows = []
    for i in range(2, 5):
        item = article(i)
        meta, bib, ids, keys = catalog.derive("fake", item, used)
        rows.append((fake.item_id(item), item, meta, bib, ids, keys))
    with db.connect() as conn:
        assert db.save_records(conn, sid, "fake", rows) == (2, 2)
        assert db.save_records(conn, sid, "fake", rows) == (0, 0)
        assert db.save_records(conn, sid, "fake", []) == (0, 0)


def test_refetch_marks_records_from_previous_download(client, db, fake):
    from fake_source import article
    from helpers import start_multi, wait_multi
    fake.reset([article(i) for i in range(5)])
    mid = start_multi(client)
    r = wait_multi(client, mid)
    assert r["summary"]["prisma_table"]["rows"][0]["extra"] == 0
    fake.reset([article(i) for i in range(2, 5)])   # kaynak artık 3 sonuç veriyor
    assert client.post(f"/api/multi/runs/{mid}/refetch", json={"sources": ["fake"]}).status_code == 200
    r = wait_multi(client, mid)
    row = r["summary"]["prisma_table"]["rows"][0]
    assert (row["results"], row["saved"], row["extra"]) == (3, 5, 2)
    assert r["jobs"]["fake"]["done"] == r["jobs"]["fake"]["target"] == 3


def test_elapsed_is_active_time_of_tasks(client, db, fake):
    from fake_source import article
    from helpers import start_multi, wait_multi
    fake.reset([article(0)])
    mid = start_multi(client)
    wait_multi(client, mid)
    with db.connect() as conn:   # tarama 5 gün önce açılmış gibi: aradaki günler geçen süreye katılmaz
        conn.execute("UPDATE multi_searches SET created_at = created_at - interval '5 days' WHERE id = %s", (mid,))
    r = client.get(f"/api/multi/runs/{mid}").json()
    assert 0 <= r["elapsed"] < 3600
    assert db.multi_elapsed(mid)


def test_page_layout_and_summary(client):
    html = client.get("/").text
    # sol: adımlar + geçmiş, orta: form, sağ: özet
    assert html.index('id="steps"') < html.index('id="history"') < html.index('id="mform"') < html.index('id="resultBox"')
    assert "seq !== followSeq" in html              # başka tarama seçilince öncekinin yanıtı çizilmez
    assert "x != null" in html and "showRun(r)" in html
    i18n = client.get("/i18n.js").text
    for key in ("Gösterilen: literatür taraması #{} “{}”", "Yeni tarama", "Sorgular ve arama zamanları"):
        assert f'"{key}"' in i18n
