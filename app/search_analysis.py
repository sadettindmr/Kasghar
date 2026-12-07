"""Arama analizleri: seçilen aramalardan ve literatür taramalarından sorgu matrisi, sorgu günlüğü, PRISMA
belirleme sayıları, filtre doğrulaması ve PROSPERO "Searching and screening" metinleri.

Aramalardan sorgu matrisi kurulur (run_matrix): temel sorgular (kaynak × sorgu × yıl aralığı; Q0001…) ve
aynı kaynak / yılda onu VE ile daraltan sorgular birleşik sorgu olarak (C00001…). Sınır: Kasghar'ın kendi
ölçüsü "tüm sonuçlar alınamadı" (searches.complete = false). (2.0.1'e kadar elle tanımlanan arama planı da
vardı; kaldırıldı. Ortak rapor alanları clean_plan ile aynı biçimde tutulur.)

PRISMA belirleme sayıları (eşleşen aramaların kayıtları üzerinden, eser düzeyinde):
  belirlenen = alınan kayıtların toplamı (tekilleştirmeden önce)
  mükerrer = belirlenen − tekil eser
  otomasyonla çıkarılan: literatür taramasının ölçütlerle dışladığı eserler
"""

from __future__ import annotations

import math
import random
import re
from datetime import date

import catalog
from sources import SOURCES
from sources.base import SearchQuery

FIELDS = {"title_abstract": "title and abstract", "title": "title", "all": "all fields"}
# Mantıksal VE ile daraltılamayan kaynaklar (Crossref sorgusu puanlı serbest metindir): sınıra ulaşan temel
# sorgu birleşik sorguyla daraltılamaz, doğrudan "kesildi" sayılır
NO_AND = {"crossref"}
EXCLUDED_KEYWORDS = ("Eksik metadata tamamlama", "Dosyadan içe aktarma")


# --------------------------------------------------------------------------- #
# Plan ve matris
# --------------------------------------------------------------------------- #
def clean_plan(plan: dict) -> dict:
    """Planı normalleştirir: boş öğeler atılır, yıllar sıralanır."""
    def lst(key):
        out = []
        for x in plan.get(key) or []:
            x = str(x).strip()
            if x and x.lower() not in {y.lower() for y in out}:
                out.append(x)
        return out
    p = dict(plan)
    for key in ("sources", "main_sources", "terms", "combo_terms", "filter_terms", "other_sources"):
        p[key] = lst(key)
    p["sources"] = [s for s in p["sources"] if s in SOURCES]
    p["main_sources"] = [s for s in p["main_sources"] if s in p["sources"]]
    yf, yt = p.get("year_from"), p.get("year_to")
    if yf and yt and int(yf) > int(yt):
        p["year_from"], p["year_to"] = yt, yf
    p["limits"] = {k: int(v) for k, v in (p.get("limits") or {}).items() if k in SOURCES and str(v or "").isdigit() and int(v) > 0}
    p["seed"] = [s for s in (p.get("seed") or []) if any((s or {}).get(k) for k in ("doi", "pmid", "title"))]
    return p


def tokens(text: str) -> frozenset[str] | None:
    """Sorgunun karşılaştırma anahtarı: küçük harf kelimeler (tırnak, parantez, AND atılır). OR / NOT
    içeren sorgular plan hücresine eşlenmez (None)."""
    t = (text or "").replace("“", '"').replace("”", '"')
    if re.search(r"\b(OR|NOT)\b", t):
        return None
    words = [w for w in re.split(r"[\s\"()]+", t.lower()) if w and w != "and"]
    return frozenset(words) if words else None


def period(from_year, to_year) -> str:
    """Arama yılının okunur hâli: "2020", "2016–2026", "2016–", "–2026" ya da "" (yıl sınırı yok)."""
    if from_year is not None and from_year == to_year:
        return str(from_year)
    if from_year is None and to_year is None:
        return ""
    return f"{from_year or ''}–{to_year or ''}"


def query_sent(s: dict) -> str:
    """Kaynağa gönderilen sorgunun okunur hâli (Source.query_preview; ör. PubMed alan etiketleriyle)."""
    src = SOURCES.get(s["source"])
    if not src:
        return s["keywords"]
    try:
        return src.query_preview(SearchQuery(s["keywords"], s.get("from_year"), s.get("to_year"), s.get("max_results"),
                                             s.get("options") or {})) or s["keywords"]
    except Exception:  # noqa: BLE001 - önizleme yalnızca bilgi amaçlı
        return s["keywords"]


def options_text(s: dict) -> str:
    """Aramanın varsayılandan farklı seçenekleri ("Aranacak alan: Başlık ve özet; Yayın türü: Derleme")."""
    src = SOURCES.get(s["source"])
    opts = s.get("options") or {}
    out = []
    for f in (src.search_options if src else []):
        v = opts.get(f.key)
        if v in (None, "", [], False) or v == f.default:
            continue
        label = dict(f.options).get(v, v) if f.options else v
        out.append(f"{f.label}: {label}")
    return "; ".join(str(x) for x in out)


def _fill(cell: dict, hits: list[dict]) -> dict:
    """Hücreye eşleşen aramaları yazar. Esas alınan: tamamlanmış son arama; yalnızca hatalı / yarım kalmış /
    durdurulmuş denemeler varsa hücre çalıştırılmamış sayılır ve "failed" işaretlenir (kaynak hatası, kesinti;
    yeniden çalıştırılmalı). Sınır: hücrede alma sınırı (plan) verildiyse "alınan ≥ sınır", yoksa Kasghar'ın
    kendi ölçüsü (tüm sonuçlar alınamadı)."""
    hits = sorted(hits, key=lambda s: s["created_at"])
    cell["search_ids"] = [s["id"] for s in hits]
    ok = [s for s in hits if s["status"] == "done"]
    last = ok[-1] if ok else None
    cell["failed"] = bool(hits) and not ok
    cell["error_status"] = hits[-1]["status"] if cell["failed"] else None
    cell.update(run=bool(last), search_id=last["id"] if last else None,
                date=last["created_at"].isoformat() if last else None,
                retrieved=last["saved_count"] if last else None, total=last["total_results"] if last else None,
                new=last["new_count"] if last else None, status=last["status"] if last else None,
                keywords=last["keywords"] if last else None,
                query=query_sent(last) if last else None, options=options_text(last) if last else "",
                max_results=last.get("max_results") if last else None)
    if "period" not in cell:
        cell["period"] = str(cell["year"]) if cell.get("year") is not None else ""
    if last:
        if cell["limit"]:
            reached = (last["saved_count"] or 0) >= cell["limit"]
        else:
            reached = not last["complete"] and last["status"] == "done" and (last["total_results"] or 0) > (last["saved_count"] or 0)
        cell["limit_reached"] = reached
    else:
        cell["limit_reached"] = None
    return cell


def analysable(s: dict) -> bool:
    """Arama analizine girebilen arama: arama kaynağı, dosyadan içe aktarma / veri tamamlama / atıf ağı değil."""
    src = SOURCES.get(s["source"])
    opts = s.get("options") or {}
    return bool(src and src.searchable and s["keywords"] not in EXCLUDED_KEYWORDS
                and not any(k in opts for k in ("enrich_job", "citation_network")))


def query_key(keywords: str):
    """Gruplama anahtarı: tokens(); OR / NOT içeren sorgu yalnızca birebir aynı yazımla gruplanır."""
    return tokens(keywords) or ("raw", " ".join((keywords or "").lower().split()))


def related(selected: dict, searches: list[dict]) -> list[dict]:
    """Seçili aramayla aynı sorguyu (tüm kaynaklar ve yıllar) ya da onu daraltan birleşik sorguyu (sorgu ∪ terim,
    yalnızca VE) taşıyan aramalar; seçili arama her zaman dahildir."""
    key = query_key(selected["keywords"])
    same = [s for s in searches if analysable(s) and (s["id"] == selected["id"] or query_key(s["keywords"]) == key)]
    cells = {(s["source"], s["from_year"], s["to_year"]) for s in same}
    # birleşik sorgu yalnızca aynı kaynak ve yıl aralığında temel sorgusu olan daraltmadır (ör. "neonatal sepsis"
    # başka bir yıl aralığında ayrı bir aramaysa "sepsis" raporuna girmez)
    narrower = [s for s in searches if analysable(s) and s not in same and isinstance(key, frozenset)
                and isinstance(k := query_key(s["keywords"]), frozenset) and key < k
                and (s["source"], s["from_year"], s["to_year"]) in cells]
    return sorted(same + narrower, key=lambda s: s["id"])


def run_matrix(searches: list[dict], source_order: list[str] | None = None) -> tuple[list[dict], list[dict], set[int], dict]:
    """Aramaların kendisinden sorgu matrisi (plan gerekmez): kaynak × sorgu × yıl aralığı hücreleri (Q0001…);
    aynı kaynak ve yılda başka bir hücrenin sorgusunu VE ile daraltan sorgular o hücrenin birleşik sorgularıdır
    (C00001…). Döner: (temel, birleşik, esas alınan arama kimlikleri, kendiliğinden kurulan plan)."""
    searches = [s for s in searches if analysable(s)]
    groups: dict[tuple, list[dict]] = {}
    for s in sorted(searches, key=lambda x: x["id"]):
        groups.setdefault((s["source"], query_key(s["keywords"]), (s["from_year"], s["to_year"])), []).append(s)
    srcs = [x for x in (source_order or []) if any(g[0] == x for g in groups)]
    srcs += [x for x in SOURCES if x not in srcs and any(g[0] == x for g in groups)]
    # temel: aynı kaynak / yılda kendisini daraltan değil, daraltılan sorgu
    def parent(g):
        src, k, yr = g
        if not isinstance(k, frozenset):
            return None
        subs = [h for h in groups if h[0] == src and h[2] == yr and isinstance(h[1], frozenset) and h[1] < k]
        return max(subs, key=lambda h: len(h[1])) if subs else None
    parents = {g: parent(g) for g in groups}
    base_keys = [g for g in groups if parents[g] is None]
    term_of = {}
    for g in base_keys:  # terim: o sorgunun ilk yazımı
        term_of.setdefault(g[1], groups[g][0]["keywords"])
    terms = list(dict.fromkeys(term_of[g[1]] for g in sorted(base_keys, key=lambda g: min(s["id"] for s in groups[g]))))
    yr_sort = lambda yr: (yr[0] if yr[0] is not None else -1, yr[1] if yr[1] is not None else 9999)  # noqa: E731
    base, combined, used, n, m = [], [], set(), 0, 0
    combo_terms: list[str] = []
    for src in srcs:
        for term in terms:
            key = query_key(term)
            for g in sorted((g for g in base_keys if g[0] == src and g[1] == key), key=lambda g: yr_sort(g[2])):
                n += 1
                yf, yt = g[2]
                c = {"id": f"Q{n:04d}", "kind": "base", "source": src, "term": term, "combo": None,
                     "year": yf if yf is not None and yf == yt else None, "period": period(yf, yt), "limit": None}
                _fill(c, groups[g])
                if c["search_id"]:
                    used.add(c["search_id"])
                kids = [h for h in groups if parents[h] == g]
                no_and = src in NO_AND
                c["combined_needed"] = len(kids) if c["limit_reached"] and not no_and else 0
                c["truncated"] = bool(c["limit_reached"] and (no_and or not any(
                    any(s["status"] == "done" for s in groups[h]) for h in kids)))
                base.append(c)
                for h in sorted(kids, key=lambda h: min(s["id"] for s in groups[h])):
                    m += 1
                    extra = groups[h][0]["keywords"]
                    words = [w for w in re.split(r"[\s\"()]+", extra) if w and w.lower() != "and"
                             and w.lower() not in (key if isinstance(key, frozenset) else ())]
                    combo = " ".join(words) or extra
                    if combo.lower() not in {x.lower() for x in combo_terms}:
                        combo_terms.append(combo)
                    cc = {"id": f"C{m:05d}", "kind": "combined", "base_id": c["id"], "source": src, "term": term,
                          "combo": combo, "year": c["year"], "period": c["period"], "limit": None}
                    _fill(cc, groups[h])
                    cc["truncated"] = bool(cc["limit_reached"])
                    if cc["search_id"]:
                        used.add(cc["search_id"])
                    combined.append(cc)
    years = [y for g in groups for y in g[2] if y is not None]
    single = all(c["year"] is not None for c in base) and len({c["year"] for c in base}) > 1
    plan = clean_plan({"sources": srcs, "main_sources": srcs, "terms": terms, "combo_terms": combo_terms,
                       "field": "", "year_from": min(years) if years else None, "year_to": max(years) if years else None,
                       "per_year": single, "limits": {}, "language": "", "filter_language": False, "filter_terms": [],
                       "keep_no_abstract": True, "seed": [], "sample_pct": 0})
    plan["_run"] = True  # plansız analiz (metinlerde "planned" yok)
    return base, combined, used, plan


def progress(plan: dict, base: list[dict], combined: list[dict]) -> list[dict]:
    """Kaynağa göre ilerleme (Excel Summary): temel sorgu, çalıştırılan, sınıra ulaşan, gereken / çalıştırılan
    birleşik, kesilen, alınan kayıt."""
    out = []
    for src in plan["sources"]:
        b = [c for c in base if c["source"] == src]
        cm = [c for c in combined if c["source"] == src]
        out.append({"source": src, "name": SOURCES[src].name, "base": len(b), "base_run": sum(c["run"] for c in b),
                    "failed": sum(c.get("failed", False) for c in b + cm),
                    "base_limit": sum(bool(c["limit_reached"]) for c in b), "combined_required": len(cm),
                    "combined_run": sum(c["run"] for c in cm),
                    "truncated": sum(c["truncated"] for c in b) + sum(c["truncated"] for c in cm),
                    "retrieved": sum(c["retrieved"] or 0 for c in b + cm)})
    tot = {k: sum(r[k] for r in out) for k in ("base", "base_run", "failed", "base_limit", "combined_required", "combined_run",
                                               "truncated", "retrieved")}
    return out + [{"source": "total", "name": "Toplam", **tot}]


# --------------------------------------------------------------------------- #
# Filtre
# --------------------------------------------------------------------------- #
def filter_regex(terms: list[str]) -> str | None:
    """Filtre terimleri için PostgreSQL düzenli ifadesi: kelime başında eşleşme (ör. "gradient boost" →
    "gradient boosting", "SVM" → "SVMs"); büyük / küçük harf duyarsız (~*)."""
    parts = [r"\m" + r"\s+".join(re.escape(w) for w in t.split()) for t in terms if t.strip()]
    return "(" + "|".join(parts) + ")" if parts else None


# --------------------------------------------------------------------------- #
# PROSPERO metinleri (İngilizce; kayıt formunun alanlarıyla)
# --------------------------------------------------------------------------- #
def _join(items: list[str]) -> str:
    items = [i for i in items if i]
    if len(items) <= 1:
        return "".join(items)
    return ", ".join(items[:-1]) + " and " + items[-1]


def _date_text(d: str | None) -> str | None:
    try:
        x = date.fromisoformat(d) if d else None
    except ValueError:
        return None
    return f"{x.day} {x.strftime('%B')} {x.year}" if x else None


LANG_EN = {"en": "English", "tr": "Turkish", "de": "German", "fr": "French", "es": "Spanish"}


def prospero_texts(plan: dict, stats: dict, version: str, searches_text: str | None = None,
                   filters_text: str | None = None) -> list[dict]:
    """PROSPERO kayıt formunun "Searching and screening" alanları için metinler: [{field, field_tr, text, hint}].
    Plansız analizde (tek / literatür taraması) aramalar ve otomatik eleme metni gerçekleşen aramalardan verilir
    (searches_text, filters_text)."""
    names = {s: SOURCES[s].name for s in plan["sources"]}
    main = [names[s] for s in plan["main_sources"]]
    other = [names[s] for s in plan["sources"] if s not in plan["main_sources"]] + plan.get("other_sources", [])
    all_names = main + other
    tool = f"Kasghar {version}"
    field = FIELDS.get(plan.get("field") or "title_abstract", "title and abstract")
    yf, yt = plan.get("year_from"), plan.get("year_to")
    start = _date_text(f"{yf}-01-01") if yf else None
    end = _date_text(plan.get("date_to")) or (f"31 December {yt}" if yt else None)
    lang = LANG_EN.get(plan.get("language") or "", None)
    terms, combos = plan["terms"], plan["combo_terms"]
    limits = plan["limits"]
    out = []

    def add(field_en, field_tr, text, hint=""):
        out.append({"field": field_en, "field_tr": field_tr, "text": text, "hint": hint})

    add("Search for unpublished studies", "Yayımlanmamış çalışmaların aranması", "Only published studies will be sought.",
        "Kasghar yalnızca yayımlanmış kayıtları arar; gri literatür aranacaksa elle değiştirin.")
    if main:
        add("Main sources that will be searched", "Aranacak ana kaynaklar",
            f"The main source to be searched is {main[0]}." if len(main) == 1 else f"The main sources to be searched are {_join(main)}.")
    if other:
        add("Other sources that will be searched", "Aranacak diğer kaynaklar",
            f"{_join(other)}. All {len(all_names)} sources will be searched through their application programming interfaces "
            f"(APIs) using {tool}, a locally run literature search and record management application.",
            "Planda ana kaynak olarak işaretlenmeyen kaynaklar ve elle eklenen dış kaynaklar.")
    add("Search language restrictions", "Dil kısıtlaması",
        f"The review will only include studies published in {lang}." if lang
        else "There will be no language restrictions.",
        "Dil kısıtlaması aramada değil, otomatik filtrede uygulanır (aşağıda).")
    if start:
        add("Search date restrictions", "Tarih kısıtlaması",
            f"Databases will be searched for articles published from {start}" + (f" to {end}." if end else " onwards."))
    if plan.get("backward_citations"):
        add("Other methods of identifying studies", "Çalışma belirlemenin diğer yolları",
            "Other studies will be identified by: reference list checking (backward citation searching).")
    # Searching and screening — Searches
    per_year = bool(plan.get("per_year", True) and yf and yt)
    s = (f"Each {plan.get('term_label') or 'search'} term ({_join(terms)}) will be searched separately in each source in the "
         f"{field} field" + (", year by year" if per_year else "") + f", using {tool}.") if terms else ""
    if limits:
        lim = "; ".join(f"{names[k]}: {v:,}" for k, v in limits.items() if k in names)
        s += f" Retrieval limits per query: {lim}."
    if combos:
        s += (f" Queries reaching the retrieval limit will be repeated in combination with each of {len(combos)} "
              f"terms ({_join(combos)}); queries still reaching the limit will be flagged as truncated and reported.")
    if any(src in NO_AND for src in plan["sources"]):
        s += (" Crossref does not support Boolean operators or exact phrases; Crossref queries reaching the limit cannot be "
              "narrowed and will be flagged as truncated directly.")
    if "pubmed" in plan["sources"] and "pubmed" not in limits:
        s += (" PubMed's limit of 9,999 records per query is overcome by splitting each query automatically into PMID ranges, "
              "so all PubMed results are retrieved.")
    if searches_text:
        s = searches_text
    add("Other relevant information about searching and screening — Searches", "Aramalar", s.strip(),
        "Kaynağa gönderilen sorgular, yıllar ve alınan kayıtlar gerçekleşen aramalardan." if searches_text
        else "Her temel terim ayrı aranır; sınıra ulaşan sorgu birleşik terimlerle tekrarlanır.")
    add("Other relevant information about searching and screening — De-duplication", "Tekilleştirme",
        f"In {tool}, records are first linked by DOI, PMID and PMCID; candidate duplicates are then identified by normalised "
        "title similarity (trigram similarity ≥ 0.8, publication year within one year, first author) and confirmed by a "
        "reviewer. Preprints and their published versions are linked as related records, not removed as duplicates.",
        "Kasghar'ın eser eşleştirme ve mükerrer öneri kuralları.")
    ft = plan["filter_terms"]
    if filters_text:
        add("Other relevant information about searching and screening — Automated filters", "Otomatik filtreler",
            filters_text, "Literatür taramasının uygunluk ölçütleri; kaynakta uygulanamayanlar eser düzeyinde sonradan.")
    elif ft or lang:
        f = "Before screening, pre-specified filters will be applied to titles, abstracts and keywords"
        f += (f": {plan.get('filter_label') or 'filter'} terms ({_join(ft)})" if ft else "")
        f += (f" and {lang} language" if lang and plan.get("filter_language", True) else "") + "."
        if plan.get("keep_no_abstract", True):
            f += " Records without an abstract will not be removed automatically."
        n_seed = plan.get("seed_target") or len(plan["seed"])
        if n_seed or plan.get("sample_pct"):
            f += (" Filter sensitivity will be checked against "
                  + (f"a seed set of {n_seed} known eligible {'study' if n_seed == 1 else 'studies'}" if n_seed else "")
                  + (" and " if n_seed and plan.get("sample_pct") else "")
                  + (f"a random {plan['sample_pct']:g}% sample of filtered-out records" if plan.get("sample_pct") else "") + ".")
        add("Other relevant information about searching and screening — Automated filters", "Otomatik filtreler", f,
            "Filtreler Kasghar'da eser düzeyinde, tüm kaynakların birleşik bilgisiyle uygulanır.")
    add("Link to search strategy", "Arama stratejisi bağlantısı",
        f"The full search strategy and query log ({stats.get('queries_planned', 0):,} "
        + ("" if searches_text else "planned ") + f"base {_q(stats.get('queries_planned', 0))}, one per source, "
        "term" + (" and year" if per_year else "") + ", and the combined queries they required, with search dates, retrieved "
        "and total counts and truncation flags) will be provided as a supplementary file exported from " + tool + ".",
        "Bu sayfadaki sorgu günlüğü CSV olarak dışa aktarılabilir.")
    return out


def run_searches_text(plan: dict, base: list[dict], combined: list[dict], version: str) -> str:
    """Plansız analizde "Searches" metni: kaynak başına gönderilen sorgular, yıllar, tarih ve alınan kayıtlar."""
    parts = []
    for src in plan["sources"]:
        cells = [c for c in base + combined if c["source"] == src and c["run"]]
        if not cells:
            continue
        queries = list(dict.fromkeys(c["query"] or c["keywords"] for c in cells))
        q = "; ".join(f"“{x}”" for x in queries[:3]) + (f" and {len(queries) - 3} more" if len(queries) > 3 else "")
        periods = sorted({c["period"] for c in cells if c["period"]})
        yrs = (f", {periods[0]}" if len(periods) == 1 else f", {len(periods)} year ranges ({periods[0]} to {periods[-1]})"
               if periods else "")
        got, tot = sum(c["retrieved"] or 0 for c in cells), sum(c["total"] or 0 for c in cells)
        parts.append(f"{SOURCES[src].name} ({len(cells)} {'query' if len(cells) == 1 else 'queries'}: {q}{yrs}; "
                     f"{got:,} of {tot:,} records retrieved)")
    if not parts:
        return ""
    s = f"Searches were run through the sources' APIs using Kasghar {version}: " + "; ".join(parts) + "."
    lim = [c for c in base if c["limit_reached"]]
    if lim:
        s += (f" {len(lim)} {'query' if len(lim) == 1 else 'queries'} did not retrieve all results"
              + (f"; {len(combined)} narrower combined {'query was' if len(combined) == 1 else 'queries were'} run" if combined else "")
              + ".")
    return s


def criteria_text(crit: dict, removed: dict) -> str:
    """Literatür taramasının uygunluk ölçütleri ve otomatik elemenin sonucu (İngilizce)."""
    names = {"language": "language", "types": "publication type", "exclude_preprints": "preprints excluded",
             "exclude_retracted": "retracted publications excluded", "require_abstract": "abstract available",
             "open_access": "open access", "humans": "human studies", "min_citations": "minimum citations"}
    act = [k for k in names if crit.get(k) not in (None, "", [], False, 0)]
    if not act:
        return ""
    def val(k):
        v = crit.get(k)
        if k == "language":
            return f"language: {', '.join(LANG_EN.get(x, x) for x in (v if isinstance(v, list) else [v]))}"
        if k == "types":
            return f"publication type: {', '.join(v) if isinstance(v, list) else v}"
        if k == "min_citations":
            return f"at least {v} citations"
        return names[k]
    s = ("Eligibility criteria were applied in each source where supported and otherwise automatically to the de-duplicated "
         f"records, using the combined information of all sources ({'; '.join(val(k) for k in act)}).")
    if removed:
        why = {"language": "other language", "types": "other publication type", "exclude_preprints": "preprint",
               "exclude_retracted": "retracted", "require_abstract": "no abstract", "open_access": "not open access",
               "humans": "not a human study", "min_citations": "fewer citations"}
        s += " Records removed automatically: " + "; ".join(f"{why.get(k, k)}: {n:,}" for k, n in removed.items()) + "."
    s += " Records with missing information were not removed."
    return s


def _q(n: int) -> str:
    return "query" if n == 1 else "queries"


def results_text(plan: dict, prog: list[dict], prisma: dict, dates: dict) -> str:
    """Yayına / sapma günlüğüne yazılabilecek gerçekleşen arama özeti (İngilizce)."""
    t = prog[-1] if prog else {}
    s = ""
    if dates.get("first") and dates.get("last"):
        a, b = _date_text(dates["first"][:10]), _date_text(dates["last"][:10])
        s += f"Searches were run on {a}. " if a == b else f"Searches were run between {a} and {b}. "
    planned = "" if plan.get("_run") else "planned "
    s += (f"Of {t.get('base', 0):,} {planned}base {_q(t.get('base', 0))}, {t.get('base_run', 0):,} were run; {t.get('base_limit', 0):,} reached the "
          f"retrieval limit, requiring {t.get('combined_required', 0):,} combined {_q(t.get('combined_required', 0))} ({t.get('combined_run', 0):,} run), and "
          f"{t.get('truncated', 0):,} {_q(t.get('truncated', 0))} {'was' if t.get('truncated', 0) == 1 else 'were'} truncated. ")
    if prisma.get("identified"):
        s += (f"The searches identified {prisma['identified']:,} records; after de-duplication {prisma['unique']:,} remained "
              f"({prisma['duplicates']:,} {'duplicate' if prisma['duplicates'] == 1 else 'duplicates'} removed). ")
        if prisma.get("removed_criteria_total"):
            s += (f"Automated screening against the eligibility criteria removed {prisma['removed_criteria_total']:,} records, "
                  f"leaving {prisma['retained']:,} records for title/abstract screening, of which "
                  f"{prisma['retained_no_abstract']:,} had no abstract.")
        elif prisma.get("filter_applied"):
            s += (f"Automated filters removed {prisma['removed_filter']:,} records (terms) and {prisma['removed_language']:,} "
                  f"(language), leaving {prisma['retained']:,} records for title/abstract screening, of which "
                  f"{prisma['retained_no_abstract']:,} had no abstract.")
    return s.strip()


def run_deviations(plan: dict, base: list[dict], combined: list[dict]) -> list[str]:
    """Plansız analizde raporlanması gerekenler: hata veren sorgular, tüm sonuçları alınamayan ve kesilen sorgular."""
    out = []
    for src in plan["sources"]:
        cells = [c for c in base + combined if c["source"] == src]
        name = SOURCES[src].name
        failed = sum(c.get("failed", False) for c in cells)
        if failed:
            out.append(f"{name}: {failed} {'query' if failed == 1 else 'queries'} failed (source error or outage) and must be re-run.")
        tr = [c for c in cells if c["truncated"]]
        if tr:
            out.append(f"{name}: {len(tr)} {'query' if len(tr) == 1 else 'queries'} did not retrieve all results ("
                       + ", ".join(f"{c['id']}: {c['retrieved'] or 0:,} of {c['total'] or 0:,}" for c in tr[:5])
                       + (", …" if len(tr) > 5 else "") + ").")
    return out


def sample_size(removed: int, pct: float) -> int:
    return math.ceil(removed * pct / 100) if removed and pct else 0


def pick_sample(ids: list[int], n: int, seed: int) -> list[int]:
    rnd = random.Random(seed)
    return sorted(rnd.sample(ids, min(n, len(ids)))) if n else []


def norm_title(t: str | None) -> str:
    return catalog.normalize_text(t or "")
