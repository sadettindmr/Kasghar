"""2.1.0: mükerrer önerilerinde kimlik çelişkisi / yaygın başlık / kesin eşleşme, eser-ilişki işlerinin aynı anda
çalışmaması, Kütüphane kaynak listesi."""

from __future__ import annotations

import threading
import time

from fake_source import article
from helpers import run_search

NEAR = "Machine learning prediction of sepsis mortality in the intensive care unit: a cohort study"


def _scan(db):
    db.scan_duplicates_resumable(lambda *a: None, lambda: False, {})


def test_conflicting_identifiers_are_not_suggested(client, db, fake):
    """İki eserin de DOI'si var ve farklıysa (aynı başlıklı ayrı yayınlar) önerilmez; DOI'si olmayanla önerilir."""
    au = [{"family": "Wang", "given": "L"}]
    fake.reset([article(1, title=NEAR, authors=au, year=2021, doi="10.1/a"),
                article(2, title=NEAR, authors=au, year=2021, doi="10.1/b"),
                article(3, title=NEAR, authors=au, year=2021, doi=None, pmid="333", container="Journal of Tests")])
    run_search(client)
    _scan(db)
    s = client.get("/api/duplicates/summary").json()
    assert s["hidden"]["identifier_conflict"] == 1
    with db.connect() as conn:
        pairs = db._suggestion_pairs(conn)
    assert len(pairs) == 2 and all(p["certain"] for p in pairs)      # 3 ↔ 1 ve 3 ↔ 2: aynı başlık, yıl, yazar
    assert s["suggested"] == 1 and s["certain"] == 1                    # tek grup (1-3-2), kesin


def test_generic_titles_need_same_year_and_author(client, db, fake):
    title = "pdf hosted at the radboud repository of the radboud university nijmegen"
    items = [article(i, title=title, authors=[{"family": f"A{i}", "given": "B"}], year=2000 + i, doi=None)
             for i in range(6)]
    fake.reset(items)
    run_search(client)
    _scan(db)
    s = client.get("/api/duplicates/summary").json()
    assert s["suggested"] == 0 and s["hidden"]["generic_title"] > 0, s


def test_link_certain_only(client, db, fake, wait):
    au = [{"family": "Wang", "given": "L"}]
    fake.reset([article(1, title=NEAR, authors=au, year=2021, doi="10.1/a"),
                article(2, title=NEAR, authors=au, year=2021, doi=None, pmid="5"),
                article(3, title=NEAR + " extra words", authors=[{"family": "Kim", "given": "J"}], year=2021, doi=None, pmid="6")])
    run_search(client)
    _scan(db)
    job = client.post("/api/duplicates/link-all", json={"skip_warned": True, "certain_only": True}).json()
    wait(lambda: client.get(f"/api/scans/{job['id']}").json()["state"] != "running")
    with db.connect() as conn:
        w = {r["pmid"]: r["work_id"] for r in conn.execute("SELECT meta->>'pmid' AS pmid, meta->>'doi' AS doi, work_id FROM records")}
    assert w["5"] == w[None] if None in w else True
    assert len(set(w.values())) == 2          # kesin olan (1 ↔ 2) bağlandı, yazarı farklı 3 öneride kaldı


def test_duplicate_and_relation_scans_never_overlap(client, db, app_main):
    import core

    class Running:
        kind, state = "relations", "running"
    core.scan_jobs["fake-rel"] = Running()
    try:
        r = client.post("/api/duplicates/scan")
        assert r.status_code == 409 and "İlişki taraması sürüyor" in r.json()["detail"]
    finally:
        core.scan_jobs.pop("fake-rel")
    # kendiliğinden başlayan iş kilidi bekler (reddedilmez); beklerken iptal edilebilir
    got = []
    core.GRAPH_LOCK.acquire()
    core._graph_holder["what"] = "Mükerrer kayıt taraması"
    stop = threading.Event()
    t = threading.Thread(target=lambda: got.append(core.run_exclusive("İlişki taraması", lambda *a: got.append(a[0]), stop.is_set, lambda: "çalıştı")))
    t.start()
    time.sleep(1.5)
    assert any("Bekliyor: Mükerrer kayıt taraması" in str(x) for x in got)
    core._graph_holder["what"] = None
    core.GRAPH_LOCK.release()
    t.join(5)
    assert got[-1] == "çalıştı"


def test_record_sources_fast_list(client, db, fake):
    fake.reset([article(1), article(2)])
    run_search(client)
    assert client.get("/api/records/sources").json() == ["fake"]


def test_preprocess_steps_never_overlap(client, db):
    import core

    class Running:
        kind, state = "enrich_ids", "running"
    core.scan_jobs["fake-ids"] = Running()
    try:
        for url, body in (("/api/duplicates/scan", {}), ("/api/relations/scan", None), ("/api/retractions/update", None),
                          ("/api/enrich", {})):
            r = client.post(url, json=body)
            assert r.status_code == 409 and "Kimlik ve kurum" in r.json()["detail"], (url, r.text)
    finally:
        core.scan_jobs.pop("fake-ids")
