"""2.3.1: ön işlem yeniden çalıştırma kuralları (eser başına bekleme süresi, güncel adımın atlanması), sürdürmede
biriken süre, artımlı ilişki taraması, Retraction Watch dökümünün günde bir kez indirilmesi."""

from __future__ import annotations

import json

from fake_source import article
from helpers import run_search

EN = ("We trained a recurrent neural network on electronic health records of forty thousand adult patients "
      "admitted to intensive care units to predict the onset of sepsis several hours earlier than clinical criteria.")


def _wait_scan(client, wait, job):
    return wait(lambda: (s := client.get(f"/api/scans/{job['id']}").json())["state"] != "running" and s, timeout=60)


def test_enrich_and_id_candidate_works_respect_recheck_window(client, db, fake):
    from db import RecordFilter
    fake.reset([article(i, abstract=None) for i in range(1, 5)])          # özeti eksik: metadata adayı
    run_search(client)
    cands = db.enrich_candidates(None, RecordFilter(), 100)
    assert len(cands) == 4
    db.mark_checked("enrich", [c["work_id"] for c in cands[:3]])
    assert [c["work_id"] for c in db.enrich_candidates(None, RecordFilter(), 100)] == [cands[3]["work_id"]]
    # 24 saat geçince yeniden aday
    with db.connect() as conn:
        conn.execute("UPDATE prep_checks SET checked_at = now() - interval '25 hours' WHERE step = 'enrich'")
    assert len(db.enrich_candidates(None, RecordFilter(), 100)) == 4
    # kimlik: seçilen adımların hepsinde denenmiş eser alınmaz (7 gün)
    assert len(db.id_candidate_works(None, RecordFilter(), ["idconv"])) == 4
    db.mark_checked("idconv", [cands[0]["work_id"]])
    assert len(db.id_candidate_works(None, RecordFilter(), ["idconv"])) == 3
    assert len(db.id_candidate_works(None, RecordFilter(), ["idconv", "orcid"])) == 4      # ORCID'de denenmedi
    assert len(db.id_rows(db.id_candidate_works(None, RecordFilter(), ["idconv"]))) == 3


def test_lang_agree_is_not_rescanned(client, db, fake, wait):
    fake.reset([article(1, title="Deep learning for sepsis prediction in adults", abstract=EN, language="en"),
                article(2, title="Yoğun bakımda sepsis hastalarında mortaliteyi öngören biyobelirteçler",
                        abstract=None, language=None)])
    run_search(client)
    assert _wait_scan(client, wait, client.post("/api/languages/detect", json={}).json())["result"]["records"] == 2
    with db.connect() as conn:   # eski kural sürümü gibi: kaynakla uyuşan yeniden taranmaz, diğeri taranır
        conn.execute("UPDATE record_annotations SET data = data - 'rule' WHERE kind = 'lang'")
    rep = client.get("/api/languages/report").json()
    assert rep["outdated"] == 1
    assert _wait_scan(client, wait, client.post("/api/languages/detect", json={}).json())["result"]["records"] == 1


def test_elapsed_accumulates_across_resume():
    import core
    job = core.ScanJob("maintenance", lambda p, c: {}, log=False, task_state={"_elapsed": 100.0})
    assert job.snapshot()["elapsed"] >= 100
    import enrich
    j = enrich.EnrichJob("t", [], {}, lambda *a: 0, state={"elapsed": 50, "done": 3, "cursor": 9})
    assert j.snapshot()["elapsed"] >= 50
    from fulltext_fetch import persisted_progress
    assert persisted_progress(j)["elapsed"] >= 50


def test_relations_incremental(client, db, fake):
    import relations
    title = "Neutrophil extracellular traps in septic cardiomyopathy: a prospective cohort analysis"
    au = [{"family": "Kim", "given": "J"}]
    fake.reset([article(1, title=title, authors=au, year=2020, type="posted-content", doi="10.1101/pre.1")])
    run_search(client)
    with db.connect() as conn:
        conn.execute("UPDATE records SET is_preprint = true")
    full = relations.scan(db, lambda *a: None, lambda: False, full=True)
    assert full["incremental"] is False
    assert json.loads(db.get_state("relations_scan"))["max_id"]
    fake.reset([article(2, title=title, authors=au, year=2021, doi="10.1/pub.2")])   # yayımlanmış sürümü sonra geldi
    run_search(client, keywords="yeni")
    inc = relations.scan(db, lambda *a: None, lambda: False)
    assert inc["incremental"] is True and inc["preprints"] == 1 and inc["suggested_new"] == 1
    again = relations.scan(db, lambda *a: None, lambda: False)
    assert again["preprints"] == 0                                    # yeni kayıt yok: aday yok


def test_retraction_watch_not_downloaded_twice_a_day(client, db, monkeypatch):
    import api_duplicates
    import retraction_watch
    from datetime import datetime, timezone
    db.set_state("retraction_watch", json.dumps({"at": datetime.now(timezone.utc).isoformat(), "loaded": 5}))

    def boom(*a, **k):
        raise AssertionError("indirilmemeliydi")
    monkeypatch.setattr(retraction_watch, "download", boom)
    monkeypatch.setattr(retraction_watch, "apply", lambda db_: 0)
    r = api_duplicates._task_retraction_watch({}, lambda *a: None, lambda: False, {})
    assert r["rows"] == 5
