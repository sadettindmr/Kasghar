"""4.4.3 z. Makale yazımı (derleme): bölümler, istemler, atıf denetimi ve numaralandırma, tablolar (saf; veritabanı yok).

Yazım bölüm bölüm yapay zekâyla yapılır; model yalnızca verilen bilgileri (protokol / PICOS, arama, tarama, PRISMA
sayıları, veri çıkarımı değerleri) ve numaralı kaynak listesini kullanır. Atıflar köşeli parantezde numara ([3], [2, 5],
[4–6]); listede olmayan numara kodla atılır ve bölümün sorunlarına yazılır. Bilinmeyen bilgi uydurulmaz, yer tutucu
yazılır: {{to be completed: …}}. Bölümler önce yöntem ve bulgular, sonra tartışma, sonuç, giriş ve özet sırasıyla
yazılır (sonrakiler öncekilerin metnini görür). Dışa aktarmada atıflar ilk geçiş sırasına göre yeniden numaralanır ve
kaynakça bu sırayla, seçilen biçimde (APA 7 varsayılan) yazılır."""

from __future__ import annotations

import re

PROMPT_VERSION = "4.4.3"
REFS_DEFAULT, REFS_MIN, REFS_MAX = 50, 5, 300
SECTION_MAX = 20000            # bölüm metni (karakter)
PLACEHOLDER = re.compile(r"\{\{\s*to be completed:[^}]*\}\}", re.I)

# (anahtar, numara, başlık, düzey, yönerge, kullanılan bilgi blokları, hedef kelime)
_S = lambda key, num, title, level, guide, facts, words: {"key": key, "num": num, "title": title, "level": level,
                                                         "guide": guide, "facts": facts, "words": words}
SECTIONS = [
    _S("abstract", "0", "Abstract", 1,
       "Structured abstract (Background, Objectives, Methods, Results, Conclusions) of the whole review, based on the "
       "sections already written. No citations in the abstract.", ("protocol", "prisma", "sections"), 300),
    _S("introduction", "1", "Introduction", 1,
       "Background of the clinical problem, why prediction / AI models matter, what previous reviews found and the gap, "
       "and the objective of this review (state the review question). Cite background references and earlier reviews.",
       ("protocol", "reviews", "sections"), 700),
    _S("methods", "2", "Materials and Methods", 1,
       "One or two sentences introducing the methods (the subsections follow).", ("protocol",), 80),
    _S("m_protocol", "2a", "Reporting Standard and Protocol", 2,
       "Reporting guideline followed (PRISMA 2020; CHARMS for data extraction of prediction model studies) and the "
       "protocol (registration number unknown: placeholder).", ("protocol",), 150),
    _S("m_search", "2b", "Information Sources and Search Strategy", 2,
       "Databases searched, search dates / date limits, the search query (quote it), language restriction.",
       ("protocol", "search"), 250),
    _S("m_criteria", "2c", "Exclusion and Inclusion Criteria", 2,
       "Eligibility criteria from the PICOTS protocol, study designs, publication types, language and years; inclusion "
       "and exclusion lists.", ("protocol",), 250),
    _S("m_selection", "2d", "Study Selection", 2,
       "How records were de-duplicated and selected: automated pre-filtering, keyword screening, topic similarity, "
       "title-abstract screening and full-text assessment.", ("screening", "prisma"), 250),
    _S("m_screening", "2e", "Screening Process", 2,
       "Who screened, AI assistance as a second reviewer and how disagreements / AI suggestions were confirmed by the "
       "reviewer; active learning and stopping rule if used.", ("screening",), 250),
    _S("m_extraction", "2f", "Data Extraction", 2,
       "Data extraction form (CHARMS domains), how values were extracted (manual and AI-assisted with verbatim quotes, "
       "verified by the reviewer).", ("extraction_form",), 200),
    _S("m_previous", "2g", "Comparison with Previous Reviews", 2,
       "How previously published reviews on the topic were identified and compared with this review.", ("reviews",), 150),
    _S("m_rob", "2h", "Risk of Bias and Applicability Assessment", 2,
       "Risk of bias and applicability assessment tool (PROBAST for prediction model studies) and how it was applied. If "
       "no assessment data are given, describe the planned method and use placeholders for results.", ("protocol",), 150),
    _S("m_synthesis", "2i", "Data Synthesis", 2,
       "Narrative synthesis approach; how study characteristics, methods and performance metrics were summarised "
       "(tables); whether meta-analysis was done (only if stated in the facts, otherwise narrative only).",
       ("extraction_form",), 150),
    _S("results", "3", "Results", 1, "One or two sentences introducing the results (the subsections follow).",
       ("prisma",), 80),
    _S("r_selection", "3a", "Study Selection", 2,
       "PRISMA flow with the exact numbers given (identified, duplicates removed, screened, excluded, full texts "
       "assessed, excluded with reasons, included). Refer to Figure 1 (PRISMA flow).", ("prisma",), 250),
    _S("r_characteristics", "3b", "Characteristics of Included Studies", 2,
       "Publication years, countries / settings, data sources, sample sizes of the included studies. Refer to Table 1. "
       "Cite the included studies.", ("studies",), 400),
    _S("r_methods", "3c", "AI Methods", 2,
       "Modelling methods (machine learning / deep learning / regression) used by the included studies, with counts.",
       ("studies",), 350),
    _S("r_data", "3d", "Datasets and Input Variables", 2,
       "Datasets (source of data), candidate predictors, their types and timing, handling of missing data.",
       ("studies",), 350),
    _S("r_targets", "3e", "Prediction Targets and Clinical Outcomes", 2,
       "Outcomes predicted, their definitions and prediction horizons.", ("studies",), 300),
    _S("r_performance", "3f", "Model Performance and Evaluation Metrics", 2,
       "Discrimination (AUC / C-statistic), calibration and other metrics, validation methods (internal / external). "
       "Refer to Table 2. Report only values given in the facts.", ("studies",), 400),
    _S("r_rob", "3g", "Risk of Bias and Applicability", 2,
       "Results of the risk of bias and applicability assessment. If not given in the facts, write placeholders.",
       ("studies",), 150),
    _S("r_reviews", "3h", "Review Articles and Existing Evidence", 2,
       "Findings of previous review articles on the topic and how they relate to the included studies.",
       ("reviews",), 300),
    _S("discussion", "4", "Discussion", 1,
       "Principal findings, comparison with previous reviews and other literature, clinical implications, strengths "
       "and limitations of the evidence and of this review, future research.", ("protocol", "reviews", "sections"), 900),
    _S("conclusions", "5", "Conclusions", 1, "Concise conclusions supported by the results; no new data.",
       ("protocol", "sections"), 150),
]
KEYS = [s["key"] for s in SECTIONS]
BY_KEY = {s["key"]: s for s in SECTIONS}
# yazım sırası: önce yöntem ve bulgular, sonra tartışma ve sonuç, en son giriş ve özet
ORDER = [k for k in KEYS if k.startswith(("m_", "r_"))] + ["methods", "results", "discussion", "conclusions",
                                                           "introduction", "abstract"]
# sonradan yazılan bölümlerin gördüğü önceki bölümler
SEES = {"discussion": ("r_", "results"), "conclusions": ("r_", "discussion"), "introduction": ("m_previous", "r_reviews"),
        "abstract": ("m_", "r_", "conclusions")}
TABLES = {"r_selection": "prisma", "r_characteristics": "characteristics", "r_performance": "performance"}
# tablo sütunları: (alan anahtarı, başlık); formda olan ilk bulunanlar
TABLE_COLS = {
    "characteristics": [("setting", "Setting / country"), ("country", "Country / setting"), ("source_data", "Data source"),
                        ("design", "Design"), ("n_participants", "Participants (n)"), ("outcome_def", "Outcome"),
                        ("outcomes", "Outcomes"), ("model_type", "Model"), ("validation_method", "Validation")],
    "performance": [("model_type", "Model"), ("discrimination", "Discrimination (AUC / C)"),
                    ("calibration", "Calibration"), ("classification", "Classification"),
                    ("validation_method", "Validation"), ("results", "Main results")],
}
CELL_MAX = 160

SYSTEM = ("You are an experienced academic writer drafting one section of a systematic review manuscript in English "
          "for a peer-reviewed journal. Rules: (1) Use ONLY the facts and the numbered reference list given; never invent "
          "numbers, study details, results or references. (2) Cite with the reference numbers in square brackets, e.g. "
          "[3] or [2, 5] or [4–6]; cite only numbers from the list, and only for statements the reference supports (its "
          "title / abstract / text). (3) Base articles are the authors' key sources: prefer them where relevant. (4) When "
          "a needed fact is missing, write a placeholder {{to be completed: what is needed}} instead of guessing. "
          "(5) Formal academic style, past tense for methods and results, paragraphs (no bullet lists unless the section "
          "needs a list); you may add a small Markdown table only when it clearly helps. (6) Do not write the section "
          "heading; do not add a reference list. Output only the section text.")


def clamp_refs(n) -> int:
    try:
        n = int(n)
    except (TypeError, ValueError):
        return REFS_DEFAULT
    return max(REFS_MIN, min(REFS_MAX, n))


def ref_block(refs: list[dict], budget: int, full_for_base: int = 2500) -> str:
    """Numaralı kaynak listesi: [n] yazar (yıl). başlık. dergi. rol. özet (bütçeye göre kısaltılır); base makalelerde
    tam metinden bölüm."""
    head = [f"[{r['n']}] {r.get('first_author') or 'Anon.'} ({r.get('year') or 'n.d.'}). {(r.get('title') or '').strip()}. "
            f"{r.get('container') or ''}. Role: {r.get('role_label') or r.get('role')}." for r in refs]
    left = max(0, budget - sum(len(h) + 1 for h in head))
    texts = []
    for r in refs:
        t = " ".join(((r.get("passage") or "")[:full_for_base] if r.get("role") == "base" and r.get("passage")
                      else (r.get("abstract") or "")).split())
        texts.append(t)
    total = sum(len(t) for t in texts) or 1
    out = []
    for h, t in zip(head, texts):
        share = int(left * len(t) / total) if t else 0
        out.append(h + (f"\n    {t[:share].rstrip()}{'…' if share < len(t) else ''}" if share >= 80 else ""))
    return "\n".join(out)


def prompt(sec: dict, facts: dict[str, str], refs_text: str, previous: str = "") -> str:
    parts = [f"Section to write: {sec['num']}. {sec['title']}", f"What it must cover: {sec['guide']}",
             f"Target length: about {sec['words']} words."]
    for k in sec["facts"]:
        if k == "sections":
            continue
        if facts.get(k):
            parts.append(f"FACTS — {k}:\n{facts[k]}")
    if previous:
        parts.append(f"ALREADY WRITTEN SECTIONS (for consistency; do not repeat them verbatim):\n{previous}")
    if sec["key"] != "abstract" and refs_text:
        parts.append(f"NUMBERED REFERENCE LIST (cite only these numbers):\n{refs_text}")
    return "\n\n".join(parts)


def clean(text: str) -> str:
    text = re.sub(r"<think>.*?</think>", "", text or "", flags=re.S)
    text = re.sub(r"^\s*#{1,6}\s+.*\n", "", text.replace("\r", ""), count=1) if re.match(r"\s*#", text or "") else text
    return re.sub(r"\n{3,}", "\n\n", text).strip()[:SECTION_MAX]


_CITE = re.compile(r"\[(\s*\d+\s*(?:[-–,;]\s*\d+\s*)*)\]")


def _expand(inner: str) -> list[int]:
    out: list[int] = []
    for part in re.split(r"[,;]", inner):
        part = part.strip()
        m = re.match(r"^(\d+)\s*[-–]\s*(\d+)$", part)
        if m:
            a, b = int(m.group(1)), int(m.group(2))
            if a <= b and b - a <= 50:
                out += list(range(a, b + 1))
        elif part.isdigit():
            out.append(int(part))
    return out


def _compress(nums: list[int]) -> str:
    nums = sorted(set(nums))
    out, i = [], 0
    while i < len(nums):
        j = i
        while j + 1 < len(nums) and nums[j + 1] == nums[j] + 1:
            j += 1
        out.append(f"{nums[i]}–{nums[j]}" if j - i >= 2 else ", ".join(str(x) for x in nums[i:j + 1]))
        i = j + 1
    return ", ".join(out)


def citations(text: str) -> list[int]:
    out: list[int] = []
    for m in _CITE.finditer(text or ""):
        out += _expand(m.group(1))
    return out


def validate(text: str, n_refs: int) -> tuple[str, list[str]]:
    """Listede olmayan atıf numaralarını atar. Dönüş: (metin, sorunlar)."""
    issues: list[str] = []
    bad: list[int] = []

    def fix(m):
        nums = _expand(m.group(1))
        bad.extend(x for x in nums if not 1 <= x <= n_refs)
        ok = [x for x in nums if 1 <= x <= n_refs]
        return f"[{_compress(ok)}]" if ok else ""
    text = _CITE.sub(fix, text or "")
    if bad:
        issues.append(f"Listede olmayan atıf numarası atıldı: {', '.join(map(str, sorted(set(bad))))}")
    text = re.sub(r" +([.,;])", r"\1", text)
    n_ph = len(PLACEHOLDER.findall(text))
    if n_ph:
        issues.append(f"{n_ph} yer tutucu doldurulmalı")
    return text, issues


def strip_citations(text: str) -> str:
    """Özette atıf olmaz (yönerge): yine de yazılmışsa atılır."""
    return re.sub(r" +([.,;])", r"\1", _CITE.sub("", text or ""))


def order(texts: dict[str, str]) -> list[int]:
    """Eski numaraların belge sırasında (KEYS) ilk geçiş sırası; yeni numara = sıra + 1."""
    out: list[int] = []
    for k in KEYS:
        for x in citations(texts.get(k) or ""):
            if x not in out:
                out.append(x)
    return out


def remap(text: str, old_order: list[int]) -> str:
    new = {old: i + 1 for i, old in enumerate(old_order)}
    return _CITE.sub(lambda m: f"[{_compress([new[x] for x in _expand(m.group(1)) if x in new])}]", text or "")


def ref_entry(entry: str, n: int) -> str:
    """Biçimin numarasını atıp [n] öneki (numaralı atıf, kaynakça seçilen biçimde)."""
    return f"[{n}] " + re.sub(r"^\s*(\[\d+\]|\d+\.)\s*", "", entry)


def cell(v) -> str:
    s = " ".join(str(v or "").split())
    return s if len(s) <= CELL_MAX else s[:CELL_MAX - 1].rstrip() + "…"


def table(kind: str, studies: list[dict], field_keys: set[str]) -> dict | None:
    """studies: {n, label, values: {alan: değer}}. Formda olan sütunlarla tablo; değeri olmayan sütun atılır."""
    cols, seen = [], set()
    for key, head in TABLE_COLS[kind]:
        if key in field_keys and head not in seen and any((s["values"].get(key) or "").strip() for s in studies):
            cols.append((key, head))
            seen.add(head)
    if not cols or not studies:
        return None
    title = {"characteristics": "Table 1. Characteristics of the included studies",
             "performance": "Table 2. Model performance and evaluation of the included studies"}[kind]
    return {"title": title, "header": ["Study", *[h for _, h in cols]],
            "rows": [[f"{s['label']} [{s['n']}]", *[cell(s["values"].get(k)) or "NR" for k, _ in cols]] for s in studies]}


def prisma_table(c: dict) -> dict:
    """PRISMA 2020 akışı (Figure 1) tablo olarak; sayılar t. adımının hesabından."""
    dbs = c.get("identified", {}).get("databases") or {}
    rows = [["Identification", "Records identified from databases", str(c.get("identified", {}).get("total") or 0)
             + (f" ({'; '.join(f'{k}: {v}' for k, v in dbs.items())})" if dbs else "")],
            ["Identification", "Records removed before screening", str(c.get("removed_total") or 0)
             + f" (duplicates: {c.get('duplicates_removed') or 0})"],
            ["Screening", "Records screened", str(c.get("records_screened") or 0)],
            ["Screening", "Records excluded", str(c.get("screening_excluded") or 0)],
            ["Screening", "Reports sought for retrieval", str(c.get("sought") or 0)],
            ["Screening", "Reports not retrieved", str(c.get("not_retrieved") or 0)],
            ["Eligibility", "Reports assessed for eligibility", str(c.get("assessed") or 0)],
            ["Eligibility", "Reports excluded", str(c.get("ft_excluded") or 0)
             + (f" ({'; '.join(f'{k}: {v}' for k, v in (c.get('ft_reasons') or {}).items())})" if c.get("ft_reasons") else "")],
            ["Included", "Studies included in the review", str(c.get("included") or 0)]]
    return {"title": "Figure 1. PRISMA 2020 flow of study selection", "header": ["Stage", "Step", "n"], "rows": rows}


def md_table(t: dict) -> str:
    esc = lambda s: str(s).replace("|", "/")
    lines = [f"**{t['title']}**", "", "| " + " | ".join(map(esc, t["header"])) + " |",
             "|" + "---|" * len(t["header"])]
    lines += ["| " + " | ".join(map(esc, r)) + " |" for r in t["rows"]]
    return "\n".join(lines)


def markdown(title: str, texts: dict[str, str], tables: dict[str, dict], references: list[str]) -> str:
    out = [f"# {title}", ""]
    for s in SECTIONS:
        out += [f"{'#' * (s['level'] + 1)} {s['num'] + '.' if s['num'] != '0' else ''} {s['title']}".replace("  ", " "), ""]
        if texts.get(s["key"]):
            out += [texts[s["key"]], ""]
        if s["key"] in TABLES and tables.get(TABLES[s["key"]]):
            out += [md_table(tables[TABLES[s["key"]]]), ""]
    out += ["## 6. References", ""] + [r for ref in references for r in (ref, "")]
    return "\n".join(out)
