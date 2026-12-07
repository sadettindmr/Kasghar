"""Analiz > Arama analizleri: plan, sorgu matrisi ve eşleştirme, PRISMA sayıları, filtre, tohum kümesi, PROSPERO metinleri."""

from __future__ import annotations

from fake_source import article
from helpers import run_search


def test_prospero_texts(fake):
    import search_analysis as sa
    plan = sa.clean_plan({"sources": ["pubmed", "crossref", "openalex"], "main_sources": ["pubmed"], "other_sources": ["Google Scholar"],
                          "terms": ["sepsis", "septic"], "combo_terms": ["machine learning", "deep learning"], "term_label": "sepsis-related",
                          "year_from": 2016, "year_to": 2026, "date_to": "2026-11-30", "language": "en", "filter_terms": ["random forest"],
                          "filter_label": "AI/ML/DL", "seed_target": 20, "sample_pct": 5})
    texts = {t["field"].split(" — ")[-1]: t["text"] for t in sa.prospero_texts(plan, {"queries_planned": 66}, "1.7.0")}
    assert texts["Main sources that will be searched"] == "The main source to be searched is PubMed."
    assert "Crossref, OpenAlex and Google Scholar" in texts["Other sources that will be searched"]
    assert texts["Search date restrictions"].endswith("from 1 January 2016 to 30 November 2026.")
    assert "Each sepsis-related term (sepsis and septic)" in texts["Searches"] and "year by year" in texts["Searches"]
    assert "flagged as truncated" in texts["Searches"] and "Crossref does not support Boolean" in texts["Searches"]
    assert "AI/ML/DL terms (random forest) and English language" in texts["Automated filters"]
    assert "seed set of 20 known eligible studies and a random 5% sample" in texts["Automated filters"]


def test_run_analysis_single_search_and_group(client, db, fake):
    """Plansız analiz: normal arama (aynı sorgunun diğer yılları ve onu daraltan birleşik sorguyla) ve Excel raporu."""
    import io
    import zipfile
    fake.reset([article(21), article(22), article(23)])
    run_search(client, "zeta neonatal", from_year=2020, to_year=2020, max_results=2)       # tüm sonuçlar alınamadı
    fake.reset([article(21), article(24)])
    run_search(client, "zeta neonatal", from_year=2021, to_year=2021)
    fake.reset([article(25)])
    run_search(client, 'zeta neonatal AND "deep learning"', from_year=2020, to_year=2020)  # birleşik sorgu
    fake.reset([article(26)], fail_after=0, fail_message="Sahte kaynak: kullanım sınırı")
    run_search(client, "zeta neonatal", from_year=2022, to_year=2022)                     # hata verdi
    with db.connect() as conn:
        sid = conn.execute("SELECT min(id) AS id FROM searches WHERE keywords = 'zeta neonatal'").fetchone()["id"]
    a = client.get(f"/api/analysis/selection?s={sid}").json()
    tot = a["progress"][-1]
    assert (tot["base"], tot["base_run"], tot["failed"], tot["base_limit"], tot["combined_required"], tot["combined_run"]) \
        == (3, 2, 1, 1, 1, 1)
    assert tot["retrieved"] == 2 + 2 + 1 and tot["truncated"] == 0
    assert a["plan"]["per_year"] and a["plan"]["terms"] == ["zeta neonatal"] and a["plan"]["combo_terms"] == ["deep learning"]
    assert [c["period"] for c in a["base"]] == ["2020", "2021", "2022"] and a["combined"][0]["base_id"] == a["base"][0]["id"]
    p = a["prisma"]
    assert (p["identified"], p["unique"], p["duplicates"], p["retained"]) == (5, 4, 1, 4)
    texts = {t["field"].split(" — ")[-1]: t["text"] for t in a["texts"]}
    assert texts["Searches"].startswith("Searches were run") and "5 of 6 records retrieved" in texts["Searches"]
    assert any("failed" in d for d in a["deviations"])
    single = client.get(f"/api/analysis/selection?s={sid}&group=false").json()
    assert len(single["base"]) == 1 and not single["combined"] and single["prisma"]["identified"] == 2
    x = client.get(f"/api/analysis/selection/report.xlsx?s={sid}")
    assert x.status_code == 200 and x.headers["content-type"].startswith("application/vnd.openxmlformats")
    z = zipfile.ZipFile(io.BytesIO(x.content))
    wb = z.read("xl/workbook.xml").decode()
    assert all(n in wb for n in ("Summary", "Base_Queries", "Combined_Queries", "PRISMA", "PROSPERO_Texts"))
    assert "C00001" in z.read("xl/worksheets/sheet3.xml").decode()
    assert client.get(f"/api/analysis/selection/log.csv?s={sid}").text.count("\n") == 1 + 3 + 1
    assert "Searches were run" in client.get(f"/api/analysis/selection/prospero.txt?s={sid}").text
    assert client.get("/api/analysis/selection?s=999999").status_code == 404


def test_run_analysis_multi(client, db, fake):
    """Literatür taraması: kaynak aramaları, ölçütlerle eleme PRISMA'da; seçicide arama yerine çalıştırma görünür."""
    from helpers import start_multi, wait_multi
    fake.reset([article(31), article(32, abstract=None), article(33)])
    mid = start_multi(client, keywords="omega cohort", criteria={"require_abstract": True})
    assert wait_multi(client, mid)["state"] == "done"
    a = client.get(f"/api/analysis/selection?m={mid}").json()
    assert len(a["base"]) == 1 and a["base"][0]["period"] == "" and a["plan"]["field"] == "title_abstract"
    p = a["prisma"]
    assert (p["identified"], p["unique"], p["removed_criteria_total"], p["retained"]) == (3, 3, 1, 2)
    texts = {t["field"].split(" — ")[-1]: t["text"] for t in a["texts"]}
    assert "abstract available" in texts["Automated filters"] and "require_abstract" not in texts["Automated filters"]
    t = client.get("/api/analysis/targets").json()
    assert any(m["id"] == mid for m in t["multi"])
    run_sid = a["base"][0]["search_id"]
    assert not any(s["id"] == run_sid for s in t["searches"])
    assert client.get(f"/api/analysis/selection/report.xlsx?m={mid}").status_code == 200


def test_run_texts_wording(client, db, fake):
    """Plansız raporda "planned" geçmez; ölçütle dışlananlar özet metninde; daha dar sorgu başka yıl aralığındaysa gruba girmez."""
    from helpers import start_multi, wait_multi
    fake.reset([article(51), article(52, abstract=None)])
    mid = start_multi(client, keywords="lambda sepsis", criteria={"require_abstract": True})
    assert wait_multi(client, mid)["state"] == "done"
    a = client.get(f"/api/analysis/selection?m={mid}").json()
    assert "planned" not in a["results_text"] and "eligibility criteria removed 1 records" in a["results_text"]
    assert "no abstract: 1" in {t["field"].split(" — ")[-1]: t["text"] for t in a["texts"]}["Automated filters"]
    fake.reset([article(53)])
    run_search(client, "sepsis", from_year=2020, to_year=2020)
    with db.connect() as conn:
        sid = conn.execute("SELECT id FROM searches WHERE keywords = 'sepsis'").fetchone()["id"]
    g = client.get(f"/api/analysis/selection?s={sid}").json()
    assert len(g["base"]) == 1 and not g["combined"] and g["plan"]["terms"] == ["sepsis"]


def test_selection_combines_searches_and_multi(client, db, fake):
    """Birden çok arama ve literatür taraması tek analizde: aynı yayın bir kez sayılır; seçim zorunlu."""
    from helpers import start_multi, wait_multi
    fake.reset([article(61), article(62)])
    run_search(client, "mu delirium", from_year=2020, to_year=2020)
    fake.reset([article(62), article(63)])
    run_search(client, "nu sedation", from_year=2021, to_year=2021)
    fake.reset([article(63), article(64, abstract=None)])
    mid = start_multi(client, keywords="xi icu", criteria={"require_abstract": True})
    assert wait_multi(client, mid)["state"] == "done"
    with db.connect() as conn:
        ids = [r["id"] for r in conn.execute("SELECT id FROM searches WHERE keywords IN ('mu delirium', 'nu sedation') ORDER BY id")]
    a = client.get(f"/api/analysis/selection?s={ids[0]}&s={ids[1]}&m={mid}").json()
    assert a["kind"] == "selection" and a["selection"] == {"searches": ids, "multi": [mid], "group": True}
    assert len(a["base"]) == 3 and a["plan"]["terms"] == ["mu delirium", "nu sedation", "xi icu"]
    p = a["prisma"]
    assert (p["identified"], p["unique"], p["duplicates"], p["removed_criteria_total"], p["retained"]) == (6, 4, 2, 1, 3)
    assert a["name"].startswith("3 arama")
    assert client.get(f"/api/analysis/selection/report.xlsx?s={ids[0]},{ids[1]}&m={mid}").status_code == 200
    assert client.get(f"/api/analysis/selection/log.csv?s={ids[0]}").text.count("\n") == 2
    assert client.get("/api/analysis/selection").status_code == 422
