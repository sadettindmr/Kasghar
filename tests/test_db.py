"""Veritabanı davranışları: eser bağlama, mükerrer kayıt taraması, şema tutarlılığı, dışa aktarma."""

from __future__ import annotations

import time

from fake_source import article
from helpers import run_search


def test_search_saves_and_links_by_identifier(client, db, fake):
    fake.reset([article(1), article(2), article(3)])
    s = run_search(client)
    assert s["state"] == "done" and s["written"] == 3
    # aynı DOI farklı aramada tekrar gelir: yeni kayıt değil, aynı eser
    fake.reset([article(1, title="Distinct Study Number 1 About Sepsis Biomarkers In Adults.")])
    run_search(client, keywords="again")
    with db.connect() as conn:
        assert conn.execute("SELECT count(*) AS n FROM records").fetchone()["n"] == 3
        assert conn.execute("SELECT count(DISTINCT work_id) AS n FROM records").fetchone()["n"] == 3


def test_resumed_search_has_no_gaps(client, db, fake):
    fake.reset([article(i) for i in range(40)], fail_after=17)
    s = run_search(client)
    assert s["state"] == "interrupted"
    r = client.post(f"/api/jobs/{s['id']}/resume")
    assert r.status_code == 200, r.text
    from helpers import wait_for
    done = wait_for(lambda: (x := client.get(f"/api/jobs/{s['id']}").json())["state"] != "running" and x)
    assert done["state"] == "done"
    with db.connect() as conn:
        assert conn.execute("SELECT count(*) AS n FROM records").fetchone()["n"] == 40


def _dup_case(fake):
    near = "Machine learning prediction of sepsis mortality in the intensive care unit: a cohort study"
    return [
        article(1, title=near, authors=[{"family": "Wang", "given": "L"}], year=2021),
        article(2, title=near.replace(": a", " - a"), authors=[{"family": "Wang", "given": "L"}], year=2022, doi="10.9999/other.2"),
        article(3, title=near, authors=[{"family": "Wang", "given": "L"}], year=2021, doi="10.1101/pre.3",
                type="manuscript", publication_types=["preprint"]),       # ön baskı: mükerrer sayılmaz
        article(4, title="A completely different topic on renal failure in children and adolescents",
                authors=[{"family": "Wang", "given": "L"}], year=2021),    # aynı yazar, farklı başlık
        article(5, title=near, authors=[{"family": "Smith", "given": "J"}], year=2016, doi="10.9999/old.5"),  # yıl farkı büyük
    ]


def test_duplicate_scan_rules(client, db, fake):
    fake.reset(_dup_case(fake))
    run_search(client)
    res = db.scan_duplicates(lambda *a: None, lambda: False)
    with db.connect() as conn:
        pairs = {(r["a"], r["b"]) for r in conn.execute(
            """SELECT ra.meta->>'doi' AS a, rb.meta->>'doi' AS b FROM dup_pairs p
               JOIN records ra ON ra.id = p.record_a JOIN records rb ON rb.id = p.record_b""")}
    norm = {tuple(sorted(p)) for p in pairs}
    assert norm == {("10.9999/fake.1", "10.9999/other.2")}, (res, norm)


def test_scoped_scan_equals_full_scan(client, db, fake):
    fake.reset(_dup_case(fake) + [article(i) for i in range(10, 30)])
    run_search(client)
    db.scan_duplicates(lambda *a: None, lambda: False)
    with db.connect() as conn:
        full = {(r["record_a"], r["record_b"]) for r in conn.execute("SELECT record_a, record_b FROM dup_pairs")}
        ids = [r["id"] for r in conn.execute("SELECT id FROM records")]
        conn.execute("DELETE FROM dup_pairs")
    db.scan_duplicates(lambda *a: None, lambda: False, ids)
    with db.connect() as conn:
        scoped = {(r["record_a"], r["record_b"]) for r in conn.execute("SELECT record_a, record_b FROM dup_pairs")}
    assert full == scoped and full


def test_every_record_table_is_in_trash_and_backup(db):
    """Kayda bağlı her tablo çöp kutusu listesinde, her tablo yedek sırasında olmalı (yeni tablo eklenince unutulmasın)."""
    import backup
    import trash
    with db.connect() as conn:
        refs = {r["tbl"] for r in conn.execute(
            """SELECT DISTINCT tc.table_name AS tbl FROM information_schema.table_constraints tc
               JOIN information_schema.constraint_column_usage cu ON cu.constraint_name = tc.constraint_name
               WHERE tc.constraint_type = 'FOREIGN KEY' AND cu.table_name = 'records' AND tc.table_name <> 'records'""")}
        tables = {r["table_name"] for r in conn.execute(
            "SELECT table_name FROM information_schema.tables WHERE table_schema = 'public' AND table_type = 'BASE TABLE'")}
    covered = {t for t, _ in trash.RECORD_TABLES}
    # dup_pairs, dup_dirty türetilmiş veridir (yeniden taranır); citation_networks kökü ON DELETE SET NULL (ağ kendi
    # çöp kaydıyla silinir)
    assert refs - covered - {"dup_pairs", "dup_dirty", "citation_networks"} == set(), refs - covered
    assert tables - set(backup.TABLE_ORDER) == set(), tables - set(backup.TABLE_ORDER)


def test_export_bibtex_and_csv(client, db, fake):
    fake.reset([article(1), article(2)])
    run_search(client)
    r = client.post("/api/export", json={"format": "bibtex"})
    assert r.status_code == 200 and r.text.count("@article{") == 2
    r = client.post("/api/export", json={"format": "csv"})
    assert r.status_code == 200 and "10.9999/fake.1" in r.text


def test_performance_settings_apply_without_restart(client, db):
    """Admin > Ayarlar > Performans: kaydedilince etkin olur; SET LOCAL havuzdaki bağlantıda kalmaz."""
    r = client.put("/api/settings/performance", json={"dup_workers": 3, "work_mem": "64MB", "parallel": "2"})
    assert r.status_code == 200, r.text
    assert db.dup_workers() == 3
    with db.connect() as conn:
        db.apply_tuning(conn)
        assert conn.execute("SHOW work_mem").fetchone()["work_mem"] == "64MB"
        assert conn.execute("SHOW max_parallel_workers_per_gather").fetchone()["max_parallel_workers_per_gather"] == "2"
    with db.connect() as conn:  # işlem bitti: sunucu ayarına döner
        assert conn.execute("SHOW work_mem").fetchone()["work_mem"] != "64MB"
    info = client.get("/api/performance").json()
    assert info["cpu"] and info["dup_workers"] == 3 and "shared_buffers" in info["pg"]
    client.put("/api/settings/performance", json={"dup_workers": None, "work_mem": "", "parallel": ""})
    assert db.dup_workers() == db.DUP_WORKERS


def test_shutdown_keeps_search_resumable(client, db, fake, app_main):
    """Uygulama kapanırken kesilen arama "durduruldu" değil "running" kalır ve açılışta kaldığı yerden sürer."""
    import core
    from helpers import wait_for
    fake.reset([article(i) for i in range(60)], delay=0.05)
    jid = client.post("/api/jobs", json={"source": "fake", "keywords": "sepsis", "target": "db"}).json()["id"]
    wait_for(lambda: client.get(f"/api/jobs/{jid}").json()["done"] >= 10)
    core.SHUTTING_DOWN.set()                      # lifespan kapanışındaki sıra
    try:
        core.jobs[jid].cancel()
        time.sleep(1.5)                           # iş iptal noktasına gelip tamponu yazar ve durumunu kaydeder
    finally:
        core.SHUTTING_DOWN.clear()
    row = db.get_job(jid)
    assert row["state"] == "running" and row["progress"]["position"] > 0, row
    fake.reset([article(i) for i in range(60)])
    core.jobs.clear()
    app_main.resume_interrupted_jobs()            # açılış
    done = wait_for(lambda: (x := client.get(f"/api/jobs/{jid}").json())["state"] != "running" and x)
    assert done["state"] == "done"
    with db.connect() as conn:
        assert conn.execute("SELECT count(*) AS n FROM records").fetchone()["n"] == 60


def test_record_list_counts_works_and_records(client, db, fake):
    """Liste eser başınadır; aynı yayının ikinci kaynaktaki kaydı ayrıca sayılır (grand_records)."""
    from helpers import wait_for
    fake.reset([article(1), article(2)])
    run_search(client)
    bib = b"@article{x, title={Distinct study number 1 about sepsis biomarkers in adults}, author={Author1, A}, year={2020}, doi={10.9999/fake.1}}"
    r = client.post("/api/import/metadata", files={"file": ("a.bib", bib, "application/x-bibtex")})
    assert r.status_code == 200, r.text
    tid = r.json().get("id") or (r.json().get("task") or {}).get("id")
    if tid:  # içe aktarma görevi bitmeden bırakılırsa sonraki testin tablo boşaltmasıyla çakışır
        wait_for(lambda: client.get(f"/api/scans/{tid}").json()["state"] != "running")
    d = wait_for(lambda: (x := client.get("/api/records").json())["grand_records"] == 3 and x)
    assert d["grand_total"] == 2 and d["total"] == 2


def _pairs(db):
    with db.connect() as conn:
        return {(r["record_a"], r["record_b"], round(r["score"], 4)) for r in conn.execute("SELECT * FROM dup_pairs")}


def test_duplicate_scan_resumes_after_interruption(client, db, fake, monkeypatch):
    """Tam tarama parça parça kalıcı yazılır: yarıda kesilirse (uygulama yeniden başladı) kaldığı yerden sürer,
    taranmış parçalar yeniden taranmaz ve sonuç kesintisiz taramayla aynıdır."""
    import pytest
    fake.reset(_dup_case(fake) + [article(i) for i in range(10, 40)])
    run_search(client)
    monkeypatch.setattr(type(db), "DUP_CHUNK", 4)
    db.scan_duplicates(lambda *a: None, lambda: False)        # karşılaştırma: bellekte, kesintisiz
    expected = _pairs(db)
    assert expected

    class Crash(Exception):
        pass
    seen = []

    def dying(stage, done, total):                            # 3. parçadan sonra süreç ölmüş gibi
        seen.append(done)
        if len(seen) == 4:
            raise Crash()
    state = {}
    with pytest.raises(Crash):
        db.scan_duplicates_resumable(dying, lambda: False, state)
    assert state["next_id"] > 0 and _pairs(db) == expected   # yarım tarama önceki önerilere dokunmaz
    stages, starts = [], []
    res = db.scan_duplicates_resumable(lambda st, d, t: (stages.append(st), starts.append(d)), lambda: False, state)
    assert starts[0] == seen[-1] and "kaldığı yerden" in stages[0]
    assert _pairs(db) == expected and res["pairs"] == len(expected)
    with db.connect() as conn:
        assert conn.execute("SELECT count(*) AS n FROM dup_scan_rows").fetchone()["n"] == 0
        assert db.get_state("duplicates_scan")


def test_cancelled_duplicate_scan_keeps_previous_pairs(client, db, fake):
    fake.reset(_dup_case(fake))
    run_search(client)
    db.scan_duplicates_resumable(lambda *a: None, lambda: False, {})
    before = _pairs(db)
    assert db.scan_duplicates_resumable(lambda *a: None, lambda: True, {}) == {"cancelled": True}
    assert _pairs(db) == before
    with db.connect() as conn:
        assert conn.execute("SELECT count(*) AS n FROM dup_scan_rows").fetchone()["n"] == 0


def _near_pair(client, db, fake):
    case = _dup_case(fake)
    case[1] = {**case[1], "doi": None, "pmid": "77"}  # DOI'si farklı iki eser önerilmez (2.1.0): ikincisinin DOI'si yok
    fake.reset(case)
    run_search(client)
    db.scan_duplicates_resumable(lambda *a: None, lambda: False, {})
    with db.connect() as conn:
        a = conn.execute("SELECT id FROM records WHERE meta->>'doi' = '10.9999/fake.1'").fetchone()["id"]
        b = conn.execute("SELECT id FROM records WHERE meta->>'pmid' = '77'").fetchone()["id"]
    return a, b


def _suggested_pairs(db):
    with db.connect() as conn:
        return {(p["record_a"], p["record_b"]) for p in db._suggestion_pairs(conn)}


def test_related_works_are_not_suggested_as_duplicates(client, db, fake):
    """Aralarında ilişki (ör. ön baskı ↔ yayımlanmış, düzeltme bildirimi ↔ makale) olan eserler mükerrer önerilmez;
    ilişki reddedilirse öneri geri gelir."""
    a, b = _near_pair(client, db, fake)
    assert {tuple(sorted(p)) for p in _suggested_pairs(db)} == {(a, b)}
    db.add_manual_relation("version", a, b)
    assert _suggested_pairs(db) == set()
    assert client.get("/api/duplicates/summary").json()["suggested"] == 0
    with db.connect() as conn:
        rid = conn.execute("SELECT id FROM relations").fetchone()["id"]
    db.set_relation_status(rid, "dismissed")
    assert {tuple(sorted(p)) for p in _suggested_pairs(db)} == {(a, b)}


def test_relation_inside_one_work_is_hidden(client, db, fake):
    """Mükerrer olarak aynı esere bağlanan iki kaydın ilişkisi ilişki sayılarında, süzgeçlerde ve işaretlerde
    görünmez; bağ çözülünce geri gelir."""
    a, b = _near_pair(client, db, fake)
    db.add_manual_relation("preprint", a, b)
    flags = lambda: client.get("/api/records", params={"rel": "has_preprint"}).json()["total"]
    assert db.relation_summary()["confirmed"] == 1 and flags() == 1
    r = client.post("/api/duplicates/link", json={"record_a": a, "record_b": b})
    assert r.status_code == 200, r.text
    assert db.relation_summary()["confirmed"] == 0 and flags() == 0
    assert db.relation_groups("confirmed", 50, 0)["total"] == 0
    r = client.post("/api/duplicates/unlink", json={"record_id": b})
    assert r.status_code == 200, r.text
    assert db.relation_summary()["confirmed"] == 1 and flags() == 1
