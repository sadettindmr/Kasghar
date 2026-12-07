"""Analiz > Arama analizleri: arama planları, sorgu günlüğü, PRISMA belirleme sayıları, filtre doğrulaması,
grafik verileri ve PROSPERO metinleri (search_analysis.py)."""

from __future__ import annotations

import copy
import time

import csv
import io

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import Response

import criteria
import search_analysis as sa
import xlsx
from core import _db_call
from db import db
from sources import SOURCES
from version import __version__

router = APIRouter()
t_multi = "Literatür taraması"


_SEL_CACHE: dict = {}   # (seçim) → (imza, zaman, sonuç); sayfa ile Excel / CSV / metin aynı hesabı paylaşır
SEL_CACHE_TTL = 1800


def _analyse_selection(search_ids: list[int], multi_ids: list[int], group: bool = True) -> dict:
    key = (tuple(dict.fromkeys(search_ids)), tuple(dict.fromkeys(multi_ids)), group)
    sig = _db_call(db.analysis_sig, list(key[0]), list(key[1]))
    hit = _SEL_CACHE.get(key)
    if hit and hit[0] == sig and time.time() - hit[1] < SEL_CACHE_TTL:
        return copy.deepcopy(hit[2])
    out = _analyse_selection_run(search_ids, multi_ids, group)
    if len(_SEL_CACHE) > 8:
        _SEL_CACHE.clear()
    _SEL_CACHE[key] = (sig, time.time(), copy.deepcopy(out))
    return out


def _analyse_selection_run(search_ids: list[int], multi_ids: list[int], group: bool = True) -> dict:
    """Plansız analiz: seçilen aramalar ve literatür taramaları tek raporda. group: seçilen her aramanın aynı
    sorgudaki diğer kaynak / yıl aramaları ve onu daraltan birleşik sorgular da katılır. Literatür taramasının
    kaynak aramaları ve ölçütlerle dışladığı eserler (birden çoksa birleşimi) PRISMA'ya girer."""
    search_ids, multi_ids = list(dict.fromkeys(search_ids)), list(dict.fromkeys(multi_ids))
    if not search_ids and not multi_ids:
        raise HTTPException(422, "Analiz için en az bir arama seçin.")
    if len(search_ids) + len(multi_ids) > MAX_SELECTION:
        raise HTTPException(422, f"En fazla {MAX_SELECTION} arama seçilebilir.")
    found: dict[int, dict] = {}
    order: list[str] = []
    names: list[str] = []
    if search_ids:
        rows = [r for r in _db_call(db.analysis_searches, None, search_ids) if sa.analysable(r)]
        if not rows:
            raise HTTPException(404, "Analiz edilebilecek arama bulunamadı.")
        pool = _db_call(db.analysis_searches) if group else rows
        for sel in sorted(rows, key=lambda r: search_ids.index(r["id"])):
            for s in (sa.related(sel, pool) if group else [sel]):
                found[s["id"]] = s
            order.append(sel["source"])
            names.append(f"#{sel['id']} {SOURCES[sel['source']].name} “{sel['keywords']}”")
    excluded: dict[int, str] = {}
    crits, multis = [], []
    for mid in multi_ids:
        multi = _db_call(db.multi_get, mid)
        if not multi:
            raise HTTPException(404, f"Literatür taraması bulunamadı: #{mid}")
        multis.append(multi)
        ids = [int(v) for v in (multi["search_ids"] or {}).values() if v]
        for s in (_db_call(db.analysis_searches, None, ids) if ids else []):
            found[s["id"]] = s
        crits.append((multi["params"] or {}).get("criteria") or {})
        order += [e["id"] for e in (multi["params"] or {}).get("sources") or []]
        names.append(f"#{multi['id']} {t_multi} “{multi['keywords']}”")
        for w, r in _db_call(db.multi_excluded_works, mid).items():
            excluded.setdefault(w, r)
    base, combined, used, plan = sa.run_matrix(sorted(found.values(), key=lambda s: s["id"]), list(dict.fromkeys(order)))
    if not base:
        raise HTTPException(404, "Analiz edilebilecek arama bulunamadı.")
    filters_text = None
    crit = crits[0] if crits and all(c == crits[0] for c in crits) else {}
    if multis:
        plan["field"] = crit.get("field") or "title_abstract"
        plan["language"] = crit.get("language") or ""
        removed: dict[str, int] = {}
        for r in excluded.values():
            removed[r] = removed.get(r, 0) + 1
        filters_text = sa.criteria_text(crit, removed) or None
    out = _report(plan, base, combined, used, sample_seed=(search_ids + multi_ids)[0], excluded=excluded,
                  filters_text=filters_text, searches_text=sa.run_searches_text(plan, base, combined, __version__))
    qs = "&".join([*(f"s={i}" for i in search_ids), *(f"m={i}" for i in multi_ids)] + ([] if group else ["group=false"]))
    single_multi = multis[0] if len(multis) == 1 and not search_ids else None
    out.update(kind="selection", id=(search_ids + multi_ids)[0], url="/api/analysis/selection", query=f"?{qs}",
               name=names[0] if len(names) == 1 else f"{len(names)} arama: " + "; ".join(names),
               selection={"searches": search_ids, "multi": multi_ids, "group": group}, unmatched=[],
               criteria={k: v for k, v in crit.items() if v not in (None, "", [], False, 0)},
               tag=single_multi["tag"] if single_multi else None, multi_id=single_multi["id"] if single_multi else None)
    return out


MAX_SELECTION = 50


def _prisma_table(cells: list[dict]) -> dict:
    """2.7.0 PRISMA kaynak tablosu: esas alınan her arama (hücre sırasıyla) için terim, kaynak, arama zamanı, sonuç,
    veritabanına yazılan, mükerrer elenen / kalan (eser ilk bulunduğu aramaya sayılır; toplam = tekil eser)."""
    used = [c for c in cells if c.get("search_id")]
    counts = _db_call(db.search_dedup_counts, [c["search_id"] for c in used])
    rows = []
    for c in used:
        x = counts.get(c["search_id"])
        if not x:
            continue
        saved = x["saved_count"] or 0
        rows.append({"cell": c["id"], "id": c["source"], "name": SOURCES[c["source"]].name,
                     "keywords": x["keywords"], "combo": c.get("combo"), "query": c.get("query"), "years": c.get("period") or "",
                     "started": x["created_at"].isoformat(timespec="seconds") if x["created_at"] else None,
                     "finished": x["finished_at"].isoformat(timespec="seconds") if x["finished_at"] else None,
                     "results": x["total_results"], "saved": saved, "kept": x["kept"],
                     "duplicates": max(0, saved - x["kept"]), "only_here": x["only_here"]})
    tot = {k: sum(r[k] or 0 for r in rows) for k in ("results", "saved", "kept", "duplicates", "only_here")}
    return {"rows": rows, "total": tot}


def _report(plan: dict, base: list[dict], combined: list[dict], used: set[int], *, sample_seed: int,
            excluded: dict[int, str] | None = None, searches_text: str | None = None,
            filters_text: str | None = None) -> dict:
    """Ortak rapor: ilerleme, PRISMA belirleme sayıları (eser düzeyinde), kaynaklar ve örtüşme, grafik verileri,
    tohum kümesi, filtre örneği, PROSPERO metinleri, gerçekleşen arama özeti ve sapmalar."""
    prog = sa.progress(plan, base, combined)
    regex = sa.filter_regex(plan["filter_terms"])
    works = _db_call(db.analysis_works, sorted(used), regex)
    lang = plan["language"] if plan.get("filter_language") else ""
    excluded = excluded or {}
    removed_f, removed_l, retained = [], [], []
    removed_c: dict[str, int] = {}
    for w in works:
        if w["work_id"] in excluded:
            r = excluded[w["work_id"]]
            removed_c[r] = removed_c.get(r, 0) + 1
        elif regex and not w["hit"] and (w["has_abstract"] or not plan.get("keep_no_abstract", True)):
            removed_f.append(w)
        elif lang and w["languages"] and lang not in w["languages"]:
            removed_l.append(w)
        else:
            retained.append(w)
    identified = prog[-1]["retrieved"] if prog else 0
    prisma = {"identified": identified, "records": sum(w["records"] for w in works), "unique": len(works),
              "duplicates": max(0, identified - len(works)), "filter_applied": bool(regex or lang or excluded),
              "removed_filter": len(removed_f), "removed_language": len(removed_l),
              "removed_criteria": {criteria.LABELS.get(k, k): n for k, n in sorted(removed_c.items())},
              "removed_criteria_total": sum(removed_c.values()), "retained": len(retained),
              "retained_no_abstract": sum(not w["has_abstract"] for w in retained),
              "truncated": prog[-1]["truncated"] if prog else 0}
    # kaynaklar: tekil eser, yalnızca bu kaynakta, ikili örtüşme
    srcs = plan["sources"]
    per_src = {s: {"works": 0, "only": 0} for s in srcs}
    overlap = {a: {b: 0 for b in srcs} for a in srcs}
    for w in works:
        ws = [s for s in w["srcs"] if s in per_src]
        for s in ws:
            per_src[s]["works"] += 1
            if len(ws) == 1:
                per_src[s]["only"] += 1
            for t in ws:
                overlap[s][t] += 1
    cells = base + combined
    prisma_table = _prisma_table(cells)
    years = sorted({c["year"] for c in base if c["year"] is not None})
    by_year = {y: {s: sum(c["retrieved"] or 0 for c in cells if c["year"] == y and c["source"] == s) for s in srcs} for y in years}
    by_term = {t: {s: sum(c["retrieved"] or 0 for c in cells if c["term"] == t and c["source"] == s) for s in srcs}
               for t in plan["terms"]}
    pub_years: dict = {}
    for w in works:
        if w["year"]:
            pub_years[w["year"]] = pub_years.get(w["year"], 0) + 1
    # tohum kümesi
    seeds = [dict(s, norm_title=sa.norm_title(s.get("title"))) for s in plan["seed"]]
    scope = {w["work_id"] for w in works}
    kept = {w["work_id"] for w in retained}
    seed_rows = []
    for s, ids in zip(seeds, _db_call(db.works_by_seed, seeds) if seeds else []):
        seed_rows.append({"title": s.get("title"), "doi": s.get("doi"), "pmid": s.get("pmid"), "review": s.get("review"),
                          "in_db": bool(ids), "found": bool(ids & scope), "retained": bool(ids & kept)})
    # filtreyle çıkarılanlardan rastgele örnek (elle denetim)
    n_sample = sa.sample_size(len(removed_f), plan.get("sample_pct") or 0)
    sample_ids = sa.pick_sample([w["rep"] for w in removed_f], n_sample, sample_seed)
    dates = [c["date"] for c in cells if c["date"]]
    dates_info = {"first": min(dates) if dates else None, "last": max(dates) if dates else None}
    return {"plan": plan, "base": base, "combined": combined, "progress": prog,
            "prisma": prisma, "prisma_table": prisma_table, "per_source": per_src, "overlap": overlap, "by_year": by_year, "by_term": by_term,
            "pub_years": dict(sorted(pub_years.items())), "seed": seed_rows, "sample": {"size": n_sample, "ids": sample_ids},
            "dates": dates_info, "source_names": {s: SOURCES[s].name for s in srcs},
            "texts": sa.prospero_texts(plan, {"queries_planned": len(base)}, __version__, searches_text, filters_text),
            "results_text": sa.results_text(plan, prog, prisma, dates_info),
            "deviations": sa.run_deviations(plan, base, combined)}


@router.get("/api/analysis/targets")
def analysis_targets():
    """Analiz edilebilecek aramalar (literatür taramasına ait olmayanlar) ve literatür taramaları."""
    d = _db_call(db.analysis_targets)
    searches = [{"id": s["id"], "source": s["source"], "name": SOURCES[s["source"]].name, "keywords": s["keywords"],
                 "period": sa.period(s["from_year"], s["to_year"]), "status": s["status"], "retrieved": s["saved_count"],
                 "created_at": s["created_at"]} for s in d["searches"] if sa.analysable(s)]
    multi = [{"id": m["id"], "keywords": m["keywords"], "tag": m["tag"], "state": m["state"], "created_at": m["created_at"],
              "sources": [SOURCES[e["id"]].name for e in m["sources"] or [] if e.get("id") in SOURCES]} for m in d["multi"]]
    return {"searches": searches, "multi": multi}


def _ids(text: str | None) -> list[int]:
    return [int(x) for x in (text or "").replace(" ", ",").split(",") if x.strip().isdigit()]


@router.get("/api/analysis/selection")
def selection_analysis(s: list[str] = Query([]), m: list[str] = Query([]), group: bool = True):
    """Birden çok arama (s) ve literatür taraması (m) tek analizde: ?s=1&s=2&m=3 (ya da s=1,2)."""
    return _analyse_selection([i for x in s for i in _ids(x)], [i for x in m for i in _ids(x)], group)


@router.get("/api/analysis/selection/log.csv")
def selection_log_csv(s: list[str] = Query([]), m: list[str] = Query([]), group: bool = True):
    return _csv(_log_rows(selection_analysis(s, m, group)), "katipcelebi_search_log_selection.csv")


@router.get("/api/analysis/selection/report.xlsx")
def selection_report_xlsx(s: list[str] = Query([]), m: list[str] = Query([]), group: bool = True):
    return _xlsx(selection_analysis(s, m, group), "katipcelebi_search_report_selection.xlsx")


@router.get("/api/analysis/selection/prospero.txt")
def selection_prospero_txt(s: list[str] = Query([]), m: list[str] = Query([]), group: bool = True):
    return _txt(selection_analysis(s, m, group), "katipcelebi_prospero_search_selection.txt")


def _csv(rows: list[list], name: str) -> Response:
    buf = io.StringIO()
    csv.writer(buf).writerows(_csv_rows(rows))
    return Response("﻿" + buf.getvalue(), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="{name}"'})


LOG_HEAD = ["Query ID", "Base query ID", "Source", "Field", "Term", "Combined term", "Year", "Max results", "Query",
            "Query sent", "Options", "Search date", "Records retrieved", "Total hits", "New records", "Status",
            "Limit reached", "Combined queries needed", "Truncated", "Kasghar search IDs"]


def _status(c: dict) -> str:
    return ("failed" if c.get("failed") else "not run" if not c["run"] else "truncated" if c["truncated"]
            else "limit reached" if c["limit_reached"] else "complete")


def _log_rows(a: dict, kind: str | None = None) -> list[list]:
    """Sorgu günlüğü (Excel Base_Queries + Combined_Queries); kind = base | combined ile yalnızca biri."""
    rows = [LOG_HEAD]
    field = sa.FIELDS.get(a["plan"]["field"], "")
    cells = a["base"] + a["combined"] if kind is None else a[kind]
    for c in cells:
        rows.append([c["id"], c.get("base_id") or "", SOURCES[c["source"]].name, field, c["term"], c["combo"] or "",
                     c.get("period") or c["year"] or "all", c["limit"] or c.get("max_results") or "", c["keywords"] or "",
                     c.get("query") or "", c.get("options") or "", (c["date"] or "")[:10],
                     c["retrieved"], c["total"], c["new"], _status(c),
                     None if c["limit_reached"] is None else ("Y" if c["limit_reached"] else "N"),
                     c.get("combined_needed") if c["kind"] == "base" else None, "Y" if c["truncated"] else "N",
                     " ".join(str(x) for x in c["search_ids"])])
    return rows


def _csv_rows(rows: list[list]) -> list[list]:
    return [["" if v is None else v for v in r] for r in rows]


def _xlsx(a: dict, name: str) -> Response:
    """Excel raporu: arama günlüğü şablonundaki sayfalar (Summary, Base_Queries, Combined_Queries) ve PRISMA,
    kaynaklar / örtüşme, yıllar, terimler, tohum kümesi, PROSPERO metinleri."""
    names, pr = a["source_names"], a["prisma"]
    p = a["plan"]
    summary = [["Item", "Value"],
               ["Analysis", a["name"]], ["Generated with", f"Kasghar {__version__}"],
               ["Review title", p.get("review_title") or ""], ["PROSPERO", p.get("crd") or ""],
               ["Sources", ", ".join(names[s] for s in p["sources"])], ["Terms", "; ".join(p["terms"])],
               ["Combined terms", "; ".join(p["combo_terms"])],
               ["Years", sa.period(p.get("year_from"), p.get("year_to")) or "all"],
               ["Year by year", "Y" if p.get("per_year") and p.get("year_from") else "N"],
               ["First search", (a["dates"]["first"] or "")[:10]], ["Last search", (a["dates"]["last"] or "")[:10]],
               [], ["Source", "Base queries", "Base run", "Failed", "Base limit reached", "Combined required",
                    "Combined run", "Truncated", "Records retrieved", "Unique works", "Only in this source"]]
    for r in a["progress"]:
        ps = a["per_source"].get(r["source"], {})
        summary.append([r["name"] if r["source"] != "total" else "Total", r["base"], r["base_run"], r["failed"], r["base_limit"],
                        r["combined_required"], r["combined_run"], r["truncated"], r["retrieved"],
                        ps.get("works", pr["unique"] if r["source"] == "total" else 0),
                        ps.get("only", "" if r["source"] == "total" else 0)])
    prisma = [["PRISMA 2020 — identification", "Records"],
              ["Records identified from databases (before de-duplication)", pr["identified"]],
              ["Duplicate records removed", pr["duplicates"]], ["Records after de-duplication", pr["unique"]]]
    if pr["filter_applied"]:
        prisma += [["Records removed by automation tools: filter terms", pr["removed_filter"]],
                   ["Records removed by automation tools: language", pr["removed_language"]]]
        prisma += [[f"Records removed by eligibility criteria: {k}", n] for k, n in pr["removed_criteria"].items()]
    prisma += [["Records screened (title / abstract)", pr["retained"]],
               ["  of which without abstract", pr["retained_no_abstract"]], ["Truncated queries (limitation)", pr["truncated"]]]
    if a["dates"]["first"]:
        prisma.append(["Search dates", f"{a['dates']['first'][:10]} – {a['dates']['last'][:10]}"])
    pt = a.get("prisma_table") or {}
    psrc = [["Query", "Source", "Term", "Query sent", "Years", "Search started", "Search finished", "Results in source",
             "Written to database", "Duplicates removed", "Remaining after de-duplication", "Only in this search"]]
    psrc += [[r["cell"], r["name"], r["keywords"], r["query"] or "", r["years"], (r["started"] or "")[:16].replace("T", " "),
              (r["finished"] or "")[:16].replace("T", " "), r["results"] or 0, r["saved"], r["duplicates"], r["kept"],
              r["only_here"]] for r in pt.get("rows") or []]
    if pt.get("rows"):
        t = pt["total"]
        psrc.append(["Total", "", "", "", "", "", "", t["results"], t["saved"], t["duplicates"], t["kept"], t["only_here"]])
        psrc += [[], ["Searches are taken in the order above; a work counts for the first search that found it. "
                      "The remaining total equals the number of unique works."],
                 # sütun açıklamaları
                 [], ["Column descriptions"],
                 ["Results in source: Number of results reported by the source at the time of the search."],
                 ["Written to database: Unique records linked to the search. If the source was downloaded again, records from the previous download are included; it may exceed the number of results."],
                 ["Duplicates removed: Written − remaining: records of works found by an earlier search in the table, and repeated records of the same work within the same search."],
                 ["Remaining after de-duplication: Works not found by any earlier search in the table. The total is the number of unique works. A different search order changes the distribution over rows, not the total."],
                 ["Only in this search: Works found by none of the other searches: those that would be lost without this search. Independent of the order. The total is smaller than the number of unique works; the difference is the works found by at least two searches."],
                 ]
    keys = p["sources"]
    overlap = [["Source"] + [names[k] for k in keys] + ["Only in this source"]]
    overlap += [[names[x]] + [a["overlap"][x][y] for y in keys] + [a["per_source"][x]["only"]] for x in keys]
    overlap += [[], ["Column descriptions"],
                ["Source columns: Number of works found in both the row's and the column's source. Where row and column are the same source (diagonal), all works found in that source."],
                ["Only in this source: Works found in none of the other sources: the source's own contribution. Records that could not be linked to their counterpart in another source because they have no DOI or PMID may also be counted here."]]
    years = [["Search year"] + [names[k] for k in keys] + ["Total"]]
    years += [[y] + [v.get(k, 0) for k in keys] + [sum(v.values())] for y, v in a["by_year"].items()]
    terms = [["Term"] + [names[k] for k in keys] + ["Total"]]
    terms += [[t] + [v.get(k, 0) for k in keys] + [sum(v.values())] for t, v in a["by_term"].items()]
    pub = [["Publication year", "Unique works"]] + [[y, n] for y, n in a["pub_years"].items()]
    texts = [["Field", "Text"]] + [[x["field"], x["text"]] for x in a["texts"]]
    if a["results_text"]:
        texts.append(["Search results (for the report)", a["results_text"]])
    texts += [["Deviation from the planned searches", d] for d in a["deviations"]]
    sheets = [("Summary", summary, [34, 14, 12, 10, 18, 18, 14, 12, 18, 14, 18]),
              ("Base_Queries", _log_rows(a, "base"), None), ("Combined_Queries", _log_rows(a, "combined"), None),
              ("PRISMA", prisma, [62, 16]), ("PRISMA_Sources", psrc, [8, 18, 28, 48, 12, 17, 17, 14, 14, 14, 18, 14]),
              ("Source_Overlap", overlap, None)]
    if a["by_year"]:
        sheets.append(("By_Search_Year", years, None))
    sheets += [("By_Term", terms, None), ("By_Publication_Year", pub, None)]
    if a["seed"]:
        sheets.append(("Seed_Check", [["Seed study", "DOI", "PMID", "Source review", "In database", "Found by searches",
                                       "Passed filters"]] + [[s["title"], s["doi"], s["pmid"], s["review"], s["in_db"], s["found"],
                                                              s["retained"]] for s in a["seed"]], None))
    sheets.append(("PROSPERO_Texts", texts, [48, 120]))
    return Response(xlsx.workbook(sheets), media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition": f'attachment; filename="{name}"'})


def _txt(a: dict, name: str) -> Response:
    parts = [f"{t['field']}\n{t['text']}" for t in a["texts"]]
    if a["results_text"]:
        parts.append("Search results (for the report)\n" + a["results_text"])
    if a["deviations"]:
        parts.append("Deviations from the planned searches\n" + "\n".join(f"- {d}" for d in a["deviations"]))
    return Response("\n\n".join(parts) + "\n", media_type="text/plain; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="{name}"'})
