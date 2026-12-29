"""4.5.4 Hız ve performans: Kütüphane arama dizini (özet / anahtar kelime terimleri dizinden; PMID yalnızca rakamla),
metin sorgusunda eşleşenlerden sayfa, mükerrer taramada değişen kayıtların artımlı taranması (dup_dirty) ve büyük
yazar bloklarında MinHash + LSH aday üretimi (dup_lsh)."""

from __future__ import annotations

import datetime

import numpy as np

import dup_lsh
import query
from fake_source import article
from helpers import run_search, wait_for

NOW = datetime.datetime(2026, 1, 1, tzinfo=datetime.timezone.utc)


# --- sorgu dili ------------------------------------------------------------------------------------------------
def test_pmid_searched_only_for_digits():
    cond, _ = query.where("sepsis")
    assert "pmid" not in cond and "r.title ILIKE" in cond
    cond, params = query.where("12345")
    assert "meta->>'pmid'" in cond and "%12345%" in params
    cond, _ = query.where("pmid:sepsis")              # alan önekiyle açıkça istenirse yine aranır
    assert "meta->>'pmid'" in cond


def test_fts_terms_for_abstract_and_keyword():
    fts = query.FTS(since=NOW)
    cond, params = query.where('abstract:"septic shock" keyword:sepsis', fts=fts)
    assert cond.count("work_search") == 2 and "to_tsquery('english'" in cond
    assert params[0] == "'septic':C <-> 'shock':C" and params[3] == "'sepsis':B"
    assert params[1] is NOW and params[2] == "%septic shock%"   # dizinden sonra eklenenler düz metinle
    # sondaki * önek araması; kelime içi * dizinle aranamaz → düz metin
    assert query._fts_text("infect*", "C") == "'infect':*C"
    cond, _ = query.where("abstract:sep*is", fts=fts)
    assert "work_search" not in cond and "ILIKE" in cond
    # dizin yoksa eski davranış; başlık ve alan öneksiz terimler her zaman düz metin (alt dize)
    cond, _ = query.where("abstract:sepsis")
    assert "work_search" not in cond
    cond, _ = query.where("title:sepsis sepsis", fts=fts)
    assert "work_search" not in cond
    # NOT ve gruplama dizinli terimlerle de
    cond, _ = query.where("sepsis NOT abstract:covid", fts=fts)
    assert "NOT COALESCE(r.work_id IN (SELECT s.work_id FROM work_search" in cond


# --- Kütüphane arama dizini -------------------------------------------------------------------------------------
def _ids(client, q, **kw):
    r = client.get("/api/records", params={"q": q, "page_size": 50, **kw})
    assert r.status_code == 200, r.text
    return {i["title"].capitalize() for i in r.json()["items"]}   # arayüz başlığı "Alpha Cohort" biçiminde


def _build_index(client):
    r = client.post("/api/library/search-index")
    assert r.status_code == 200, r.text
    jid = r.json()["task"]["id"]
    return wait_for(lambda: (s := client.get(f"/api/scans/{jid}").json())["state"] != "running" and s)


def test_library_index_search(client, db, fake, app_main):
    fake.reset([article(1, title="Alpha cohort", abstract="Bacterial infections in septic shock patients."),
                article(2, title="Beta cohort", abstract="Neonatal outcomes.", keywords=["Sepsis", "Infant"]),
                article(3, title="Gamma cohort", abstract="Neurosepsis case series.")])
    run_search(client)
    st = client.get("/api/library/search-index").json()
    assert st["ready"] is False and st["state"] is None and st["task"] is None
    before = _ids(client, "abstract:sepsis")                # düz metin: alt dize (neurosepsis)
    assert before == {"Gamma cohort"}
    done = _build_index(client)
    assert done["state"] == "done" and "dizine alındı" in done["result"]["summary"]
    st = client.get("/api/library/search-index").json()
    assert st["ready"] and st["state"]["works"] == 3 and st["state"]["version"]
    db._fts_cache = None
    # dizinle: kelime esaslı ve kök bulma (infection = infections), ifade sırası, anahtar kelime alanı
    assert _ids(client, "abstract:infection") == {"Alpha cohort"}
    assert _ids(client, 'abstract:"septic shock"') == {"Alpha cohort"}
    assert _ids(client, "keyword:sepsis") == {"Beta cohort"}
    assert _ids(client, "abstract:sepsis") == set()          # neurosepsis kelime olarak sepsis değil
    assert _ids(client, "cohort NOT abstract:infection") == {"Beta cohort", "Gamma cohort"}
    # dizinden sonra eklenen kayıt dizin güncellenene kadar düz metinle bulunur
    fake.reset([article(4, title="Delta cohort", abstract="Late infection data.")])
    run_search(client)
    assert _ids(client, "abstract:infection") == {"Alpha cohort", "Delta cohort"}
    # kayıtlar değiştiyse güncelleme kendiliğinden başlar; değişmediyse başlamaz
    import api_search_index
    assert api_search_index.refresh_if_changed() is True
    wait_for(lambda: api_search_index._running() is None)
    assert api_search_index.refresh_if_changed() is False
    assert client.get("/api/library/search-index").json()["state"]["works"] == 4


def test_index_not_used_when_version_differs(client, db, fake):
    fake.reset([article(1, title="Alpha cohort", abstract="Neurosepsis case series.")])
    run_search(client)
    _build_index(client)
    db._fts_cache = None
    assert db.library_fts() is not None
    old = db.fts_version
    try:
        db.fts_version, db._fts_cache = "0.0", None          # kural değişti: dizin yeniden kurulana kadar düz metin
        assert db.library_fts() is None
        assert _ids(client, "abstract:sepsis") == {"Alpha cohort"}
        assert client.get("/api/library/search-index").json()["ready"] is True   # durum ucu kendi sürümüyle
    finally:
        db.fts_version, db._fts_cache = old, None


def test_match_first_page_equals_anti_join(client, db, fake, monkeypatch):
    items = [article(i, title=f"Sepsis study {i}", year=2000 + i % 7) for i in range(1, 16)]
    items += [article(100 + i, title=f"Other topic {i}", year=2010) for i in range(10)]
    items.append(article(200, title="Sepsis study 3", doi="10.9999/fake.3"))   # aynı eser (aynı DOI)
    fake.reset(items)
    run_search(client)

    def page(sort, desc, offset=0):
        r = client.get("/api/records", params={"q": "sepsis", "page_size": 6, "sort": sort,
                                               "desc": str(desc).lower(), "page": offset // 6 + 1})
        assert r.status_code == 200, r.text
        return r.json()["total"], [i["id"] for i in r.json()["items"]]
    combos = [(s, d, o) for s in ("created", "year", "title", "cited") for d in (True, False) for o in (0, 6, 12)]
    fast = [page(*c) for c in combos]
    monkeypatch.setattr(type(db), "MATCH_FIRST_MAX", -1)      # eski plan (anti-join)
    slow = [page(*c) for c in combos]
    assert fast == slow and fast[0][0] == 15


# --- mükerrer: değişen kayıtlar ---------------------------------------------------------------------------------
NEAR = "Machine learning prediction of sepsis mortality in the intensive care unit: a cohort study"


def test_changed_records_are_rescanned(client, db, fake):
    au = [{"family": "Okafor", "given": "C"}]
    fake.reset([article(1, title=NEAR, authors=au, year=2021, doi=None),
                article(2, title="Completely different words about kidneys", authors=au, year=2021, doi=None)])
    run_search(client)
    db.scan_duplicates_resumable(lambda *a: None, lambda: False, {})
    assert client.get("/api/duplicates/summary").json()["suggested"] == 0
    with db.connect() as conn:
        assert conn.execute("SELECT count(*) AS n FROM dup_dirty").fetchone()["n"] == 0
        rid = conn.execute("SELECT id FROM records WHERE doi IS NULL AND title LIKE 'Completely%'").fetchone()["id"]
        # metadata tamamlama başlığı düzeltti (yalnızca karşılaştırılan alanlar işaretlenir)
        conn.execute("UPDATE records SET language = 'en' WHERE id = %s", (rid,))
        assert conn.execute("SELECT count(*) AS n FROM dup_dirty").fetchone()["n"] == 0
        conn.execute("UPDATE records SET title = %s, norm_title = (SELECT norm_title FROM records r2 WHERE r2.id <> %s) "
                     "WHERE id = %s", (NEAR, rid, rid))
        assert [r["record_id"] for r in conn.execute("SELECT record_id FROM dup_dirty")] == [rid]
    c = client.get("/api/duplicates/summary").json()
    assert c["changed_since_scan"] == 1 and c["new_since_scan"] == 0
    res = db.scan_duplicates_new(lambda *a: None, lambda: False)
    assert res["changed_records"] == 1 and res["new_records"] == 0 and "bilgisi değişen 1" in res["summary"]
    assert client.get("/api/duplicates/summary").json()["suggested"] == 1
    with db.connect() as conn:
        assert conn.execute("SELECT count(*) AS n FROM dup_dirty").fetchone()["n"] == 0
    # uç: artımlı kapsamla görev
    r = client.post("/api/duplicates/scan", json={"scope": "new"})
    assert r.status_code == 200, r.text
    done = wait_for(lambda: (s := client.get(f"/api/scans/{r.json()['id']}").json())["state"] != "running" and s)
    assert done["state"] == "done" and done["result"]["scope"] == "new"


def test_incremental_scan_via_scope_table(client, db, fake, monkeypatch):
    """Çok kayıt artımlı taranacaksa dar tablo üzerinden (bütün kütüphaneyle); sonuç bellekteki yolla aynı."""
    au = [{"family": "Okafor", "given": "C"}]
    fake.reset([article(1, title=NEAR, authors=au, year=2021, doi=None)])
    run_search(client)
    db.scan_duplicates_resumable(lambda *a: None, lambda: False, {})
    fake.reset([article(2, title=NEAR + " revisited", authors=au, year=2021, doi=None),
                article(3, title=NEAR, authors=[{"family": "Mensah", "given": "K"}], year=2020, doi=None)])
    run_search(client)                                   # tam taramadan sonra eklendiler (since = taramanın başı)
    monkeypatch.setattr(type(db), "INCREMENTAL_SCOPE_MIN", 0)
    res = db.scan_duplicates_new(lambda *a: None, lambda: False, {})
    with db.connect() as conn:
        scoped = {(p["record_a"], p["record_b"]) for p in conn.execute("SELECT record_a, record_b FROM dup_pairs")}
        assert conn.execute("SELECT to_regclass('dup_scope') AS t").fetchone()["t"] is None     # tablo silindi
    assert res["new_records"] == 2 and len(scoped) >= 2
    with db.connect() as conn:
        conn.execute("DELETE FROM dup_pairs")
    monkeypatch.setattr(type(db), "INCREMENTAL_SCOPE_MIN", 10 ** 9)
    db.scan_duplicates(lambda *a: None, lambda: False, sorted(i for a_b in scoped for i in a_b))
    with db.connect() as conn:
        assert {(p["record_a"], p["record_b"]) for p in conn.execute("SELECT record_a, record_b FROM dup_pairs")} == scoped


# --- MinHash + LSH ----------------------------------------------------------------------------------------------
def test_lsh_math():
    assert dup_lsh.candidate_probability(0.8) > 0.98 and dup_lsh.candidate_probability(0.85) > 0.995
    assert dup_lsh.candidate_probability(0.15) < 0.001
    sig = dup_lsh.signatures([[1, 2, 3, 4, 5], [1, 2, 3, 4, 5], [9, 10, 11], []])
    assert sig.shape == (4, dup_lsh.K) and (sig[0] == sig[1]).all() and (sig[3] == dup_lsh.PRIME).all()
    b = dup_lsh.bands(sig)
    assert b.dtype == np.int64 and (b[0] == b[1]).all() and not (b[0] == b[2]).any()
    assert len(set(b[0].tolist())) == dup_lsh.BANDS          # bant numarası karmaya girer: bantlar çakışmaz
    # deterministik (sabit tohum): aynı girdi aynı imza
    assert (dup_lsh.signatures([[7, 8, 9]]) == dup_lsh.signatures([[7, 8, 9]])).all()


def _pairs(db):
    with db.connect() as conn:
        return {(p["record_a"], p["record_b"]) for p in conn.execute("SELECT record_a, record_b FROM dup_pairs")}


def test_lsh_scan_finds_same_pairs_in_big_author_blocks(client, db, fake, monkeypatch):
    """Büyük yazar bloğunda (BLOCK_MAX düşürüldü) yazar dalı yerine LSH: öneriler eskisiyle aynı; dar tabloda bant
    karmaları ve GIN dizini kurulur, tarama bitince tablo silinir."""
    li = [{"family": "Li", "given": "X"}]
    titles = [NEAR, NEAR.replace("cohort", "cohorts"), "Deep learning for retinal image grading in diabetic patients",
              "Deep learning for retinal image grading in diabetic patient", "Unrelated title on kidney stones",
              "Short note"]
    fake.reset([article(i, title=t, authors=li, year=2021, doi=None) for i, t in enumerate(titles)]
               + [article(50 + i, title=t, authors=[{"family": f"Z{i}", "given": "Q"}], year=2019, doi=None)
                  for i, t in enumerate(titles[:2])])
    run_search(client)
    db.scan_duplicates_resumable(lambda *a: None, lambda: False, {})
    exact = _pairs(db)
    assert len(exact) >= 3
    seen = {}
    real_build = type(db)._lsh_bands

    def spy(self, conn, progress=None):
        real_build(self, conn, progress)
        seen["bands"] = conn.execute("SELECT count(*) AS n FROM dup_scope WHERE bands IS NOT NULL").fetchone()["n"]
        seen["gin"] = conn.execute("SELECT to_regclass('dup_scope_bands_idx') AS i").fetchone()["i"]
    monkeypatch.setattr(type(db), "_lsh_bands", spy)
    monkeypatch.setattr(dup_lsh, "BLOCK_MAX", 2)
    db.scan_duplicates_resumable(lambda *a: None, lambda: False, {})
    assert seen["bands"] == len(titles) and seen["gin"]      # yalnızca büyük bloğu olan yazar (Li)
    assert _pairs(db) == exact
    with db.connect() as conn:
        assert conn.execute("SELECT to_regclass('dup_scope') AS t").fetchone()["t"] is None


def test_every_task_has_label_and_link(app_main):
    """Etiketsiz görev günlüğe başlarken çöküp "running" durumunda kalıyordu."""
    import core
    assert set(core.TASKS) <= set(core.ScanJob.LABELS) and set(core.TASKS) <= set(core.ScanJob.LINKS)
