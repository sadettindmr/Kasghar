"""4.4.3 z. Makale yazımı (derleme) ve 4.4.4 araştırma makalesi yazımı: bölümler, istemler, atıf denetimi ve
numaralandırma, tablolar (saf; veritabanı yok). Bölüm listesi türe göre bir plandır (plan): derlemede sabit (PRISMA
düzeni), araştırma makalesinde IMRaD + seçilen raporlama kılavuzunun (STROBE, TRIPOD+AI, CONSORT) alt başlıkları.

Yazım bölüm bölüm yapay zekâyla yapılır; model yalnızca verilen bilgileri (protokol / PICOS, arama, tarama, PRISMA
sayıları, veri çıkarımı değerleri) ve numaralı kaynak listesini kullanır. Atıflar köşeli parantezde numara ([3], [2, 5],
[4–6]); listede olmayan numara kodla atılır ve bölümün sorunlarına yazılır. Bilinmeyen bilgi uydurulmaz, yer tutucu
yazılır: {{to be completed: …}}. Bölümler önce yöntem ve bulgular, sonra tartışma, sonuç, giriş ve özet sırasıyla
yazılır (sonrakiler öncekilerin metnini görür). Dışa aktarmada atıflar ilk geçiş sırasına göre yeniden numaralanır ve
kaynakça bu sırayla, seçilen biçimde (APA 7 varsayılan) yazılır."""

from __future__ import annotations

import dataclasses
import re

PROMPT_VERSION = "4.4.22"
REFS_DEFAULT, REFS_MIN, REFS_MAX = 50, 5, 300
SECTION_MAX = 20000            # bölüm metni (karakter)
PLACEHOLDER = re.compile(r"\{\{\s*to be completed:[^}]*\}\}", re.I)

# (anahtar, numara, başlık, düzey, yönerge, kullanılan bilgi blokları, hedef kelime)
_S = lambda key, num, title, level, guide, facts, words: {"key": key, "num": num, "title": title, "level": level,
                                                         "guide": guide, "facts": facts, "words": words}
REVIEW_SECTIONS = [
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
       "Risk of bias and applicability assessment tool (the tool named in the facts: PROBAST+AI or PROBAST, for "
       "prediction model studies) and how it was applied: domains, signalling questions, how domain and overall "
       "judgements were made. If no assessment data are given, describe the planned method with placeholders.",
       ("protocol", "rob"), 150),
    _S("m_synthesis", "2i", "Data Synthesis", 2,
       "Narrative synthesis approach; how study characteristics, methods and performance metrics were summarised "
       "(tables); whether meta-analysis was done (only if stated in the facts, otherwise narrative only).",
       ("extraction_form",), 150),
    _S("results", "3", "Results", 1, "One or two sentences introducing the results (the subsections follow).",
       ("prisma",), 80),
    _S("r_selection", "3a", "Study Selection", 2,
       "PRISMA flow with the exact numbers given (identified, duplicates removed, screened, excluded, full texts "
       "assessed, excluded with reasons, included). Refer to Figure 1 (PRISMA flow).", ("prisma", "figures"), 250),
    _S("r_characteristics", "3b", "Characteristics of Included Studies", 2,
       "Publication years, countries / settings, data sources, sample sizes of the included studies. Refer to Table 1. "
       "Cite the included studies.", ("studies", "figures"), 400),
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
       "Refer to Table 2. Report only values given in the facts.", ("studies", "figures"), 400),
    _S("r_rob", "3g", "Risk of Bias and Applicability", 2,
       "Results of the risk of bias and applicability assessment: overall and per domain counts, the domains most "
       "often rated high, notable studies. Refer to Table 3. Report only judgements given in the facts; if none are "
       "given, write placeholders.", ("rob", "figures"), 200),
    _S("r_reviews", "3h", "Review Articles and Existing Evidence", 2,
       "Findings of previous review articles on the topic and how they relate to the included studies.",
       ("reviews",), 300),
    _S("discussion", "4", "Discussion", 1,
       "Principal findings, comparison with previous reviews and other literature, clinical implications, strengths "
       "and limitations of the evidence and of this review, future research.", ("protocol", "reviews", "sections"), 900),
    _S("conclusions", "5", "Conclusions", 1, "Concise conclusions supported by the results; no new data.",
       ("protocol", "sections"), 150),
]
# derlemede tablolar bulundukları bölümün sonunda (adları api_writing._facts'te)
# 4.4.22 şekiller de (fig_*: figures.py; PRISMA akışı tablo yerine şekil)
REVIEW_TABLES = {"r_selection": ["fig_prisma"], "r_characteristics": ["characteristics", "fig_years"],
                 "r_performance": ["performance", "fig_auc"], "r_rob": ["rob", "fig_rob"]}
REVIEW_SEES = {"discussion": ("r_", "results"), "conclusions": ("r_", "discussion"),
               "introduction": ("m_previous", "r_reviews"), "abstract": ("m_", "r_", "conclusions")}

# --- 4.4.4 araştırma makalesi: raporlama kılavuzları ----------------------------------------------------------------
# Her alt başlık hem makalenin bölümü hem de çalışma verisi formunun alanıdır (alan anahtarı = bölüm anahtarı); açıklama
# kılavuzun maddesidir (İngilizce, model ve form için).
_G = lambda key, title, item: {"key": key, "title": title, "item": item}
GUIDELINES = {
    "strobe": {"label": "STROBE (observational: cohort, case-control, cross-sectional)", "methods": [
        _G("m_design", "Study Design", "Key elements of the study design (cohort, case-control or cross-sectional; prospective or retrospective)."),
        _G("m_setting", "Setting", "Setting, locations and relevant dates (recruitment, exposure, follow-up, data collection)."),
        _G("m_participants", "Participants", "Eligibility criteria, sources and methods of selection of participants; follow-up methods; matching criteria if applicable."),
        _G("m_variables", "Variables", "All outcomes, exposures, predictors, potential confounders and effect modifiers; diagnostic criteria."),
        _G("m_sources", "Data Sources and Measurement", "Sources of data and details of methods of assessment (measurement) for each variable of interest."),
        _G("m_bias", "Bias", "Efforts to address potential sources of bias."),
        _G("m_size", "Study Size", "How the study size was arrived at."),
        _G("m_quant", "Quantitative Variables", "How quantitative variables were handled in the analyses; which groupings were chosen and why."),
        _G("m_stats", "Statistical Methods", "All statistical methods, including control for confounding, subgroups and interactions, missing data, loss to follow-up, sensitivity analyses; software."),
        _G("m_ethics", "Ethics", "Ethics committee approval (name, number, date) and informed consent.")], "results": [
        _G("r_participants", "Participants", "Numbers of individuals at each stage (eligible, included, completing follow-up, analysed); reasons for non-participation."),
        _G("r_descriptive", "Descriptive Data", "Characteristics of participants (demographic, clinical); number with missing data for each variable; follow-up time."),
        _G("r_outcome", "Outcome Data", "Numbers of outcome events or summary measures."),
        _G("r_main", "Main Results", "Unadjusted and confounder-adjusted estimates with their precision (e.g. 95% CI); which confounders were adjusted for."),
        _G("r_other", "Other Analyses", "Other analyses done: subgroups, interactions, sensitivity analyses.")]},
    "tripod_ai": {"label": "TRIPOD+AI (prediction model / machine learning)", "methods": [
        _G("m_design", "Study Design and Data Source", "Source of data (cohort, registry, trial, routine care data), study dates, centres; development and evaluation data."),
        _G("m_participants", "Participants", "Eligibility criteria, setting, treatments received; how participants were selected."),
        _G("m_data", "Data Preparation", "Data pre-processing, cleaning, quality checks, harmonisation and splitting (training / validation / test)."),
        _G("m_outcome", "Outcome", "Outcome definition, how and when it was assessed, blinding to predictors; prediction horizon."),
        _G("m_predictors", "Predictors", "Candidate predictors, definitions, timing of measurement; feature engineering and selection."),
        _G("m_size", "Sample Size", "Sample size and number of outcome events; how the study size was decided."),
        _G("m_missing", "Missing Data", "How missing data were handled (complete case, imputation method) and why."),
        _G("m_analysis", "Model Development", "Modelling approach and algorithms, hyperparameter tuning, internal validation (cross-validation, bootstrap), software."),
        _G("m_evaluation", "Model Evaluation", "Performance measures (discrimination, calibration, clinical utility) and how they were estimated; external validation."),
        _G("m_fairness", "Class Imbalance and Fairness", "Handling of class imbalance; assessment of fairness and performance across subgroups."),
        _G("m_ethics", "Ethics, Data and Code Availability", "Ethics approval and consent; availability of data, code and the model.")], "results": [
        _G("r_participants", "Participants", "Flow of participants, number with and without the outcome, characteristics of the development and evaluation data, missing data."),
        _G("r_development", "Model Development", "Number of predictors and events per data set, the final model or its structure, important predictors."),
        _G("r_performance", "Model Performance", "Performance measures with confidence intervals (AUC, calibration, sensitivity / specificity…) in each data set and subgroup."),
        _G("r_other", "Model Updating and Other Analyses", "Model updating, sensitivity analyses, interpretability or explainability results.")]},
    "consort": {"label": "CONSORT (randomised trial)", "methods": [
        _G("m_design", "Trial Design", "Trial design (parallel, crossover…), allocation ratio; important changes after commencement."),
        _G("m_participants", "Participants", "Eligibility criteria; settings and locations where data were collected."),
        _G("m_interventions", "Interventions", "The interventions for each group with enough detail to allow replication."),
        _G("m_outcomes", "Outcomes", "Pre-specified primary and secondary outcomes, how and when they were assessed."),
        _G("m_size", "Sample Size", "How the sample size was determined; interim analyses and stopping guidelines."),
        _G("m_random", "Randomisation and Blinding", "Sequence generation, allocation concealment, implementation; who was blinded and how."),
        _G("m_stats", "Statistical Methods", "Statistical methods for primary and secondary outcomes; additional analyses."),
        _G("m_ethics", "Ethics and Registration", "Ethics approval, consent, trial registration number and registry, protocol access, funding.")], "results": [
        _G("r_flow", "Participant Flow", "Numbers randomly assigned, receiving the intended treatment and analysed for the primary outcome in each group; losses and exclusions with reasons."),
        _G("r_recruitment", "Recruitment", "Dates of recruitment and follow-up; why the trial ended or was stopped."),
        _G("r_baseline", "Baseline Data", "Baseline demographic and clinical characteristics of each group."),
        _G("r_outcomes", "Outcomes and Estimation", "For each outcome, results for each group and the estimated effect size with its precision (95% CI)."),
        _G("r_harms", "Harms", "All important harms or unintended effects in each group.")]},
}
GUIDELINE_DEFAULT = "strobe"
# kılavuzdan bağımsız çalışma verisi alanları
STUDY_EXTRA = [_G("overview", "Study overview", "Two to four sentences: what was studied, in whom, with which design and aim."),
               _G("key_findings", "Key findings", "The main findings in your own words (used in the abstract, discussion and conclusions)."),
               _G("limitations", "Strengths and limitations", "Strengths and limitations of the study."),
               _G("funding", "Funding and conflicts of interest", "Funding sources, role of funders, conflicts of interest.")]
STUDY_FIELD_MAX = 6000
ORIGINAL_SEES = {"discussion": ("r_", "results"), "conclusions": ("r_", "discussion"), "introduction": ("discussion",),
                 "abstract": ("m_", "r_", "conclusions")}


def study_fields(guideline: str | None) -> list[dict]:
    g = GUIDELINES.get(guideline or "") or GUIDELINES[GUIDELINE_DEFAULT]
    return [*STUDY_EXTRA[:1], *g["methods"], *g["results"], *STUDY_EXTRA[1:]]


def _original_sections(guideline: str) -> list[dict]:
    g = GUIDELINES[guideline]
    gl = g["label"].split(" (")[0]
    sub = lambda items, n, part: [
        _S(x["key"], f"{n}{chr(97 + i)}", x["title"], 2,
           f"{x['item']} Write it from the STUDY DATA for this subsection ({gl} item); use placeholders for what is missing.",
           ("study", "section"), 300 if part == "r" else 180) for i, x in enumerate(items)]
    return [
        _S("abstract", "0", "Abstract", 1,
           "Structured abstract (Background, Methods, Results, Conclusions) based on the sections already written and the "
           "key findings; numbers exactly as in the results. No citations in the abstract.", ("study", "key_findings", "sections"), 300),
        _S("introduction", "1", "Introduction", 1,
           "Background of the clinical problem from the literature, what is known and the gap, and the objective of this "
           "study (aim and hypothesis). Cite the references; base articles first.", ("protocol", "study", "sections"), 600),
        _S("methods", "2", "Methods", 1,
           f"One or two sentences introducing the methods and stating that the study is reported according to {gl}.",
           ("study",), 80),
        *sub(g["methods"], "2", "m"),
        _S("results", "3", "Results", 1, "One or two sentences introducing the results (the subsections follow).",
           ("study",), 60),
        *sub(g["results"], "3", "r"),
        _S("discussion", "4", "Discussion", 1,
           "Principal findings, comparison with previous studies (cite them), possible explanations, clinical implications, "
           "strengths and limitations, future research. Do not report new results.",
           ("study", "key_findings", "limitations", "sections"), 900),
        _S("conclusions", "5", "Conclusions", 1, "Concise conclusions supported by the results; no new data.",
           ("key_findings", "sections"), 150),
    ]


@dataclasses.dataclass
class Plan:
    kind: str
    sections: list
    sees: dict
    system: str
    guideline: str | None = None
    tables: dict = dataclasses.field(default_factory=dict)   # bölüm → sabit tablo adları (derleme)

    @property
    def keys(self) -> list[str]:
        return [s["key"] for s in self.sections]

    @property
    def by_key(self) -> dict:
        return {s["key"]: s for s in self.sections}

    @property
    def order(self) -> list[str]:
        """Yazım sırası: önce yöntem ve bulgular, sonra tartışma ve sonuç, en son giriş ve özet."""
        return [k for k in self.keys if k.startswith(("m_", "r_"))] + ["methods", "results", "discussion", "conclusions",
                                                                         "introduction", "abstract"]


def plan(kind: str | None, guideline: str | None = None) -> Plan:
    if kind == "original":
        g = guideline if guideline in GUIDELINES else GUIDELINE_DEFAULT
        return Plan("original", _original_sections(g), ORIGINAL_SEES, SYSTEM_ORIGINAL, g)
    return Plan("review", REVIEW_SECTIONS, REVIEW_SEES, SYSTEM, None, REVIEW_TABLES)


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

_RULES = ("Rules: (1) Use ONLY the facts and the numbered reference list given; never invent "
          "numbers, study details, results or references. (2) Cite with the reference numbers in square brackets, e.g. "
          "[3] or [2, 5] or [4–6]; cite only numbers from the list, and only for statements the reference supports (its "
          "title / abstract / text). (3) Base articles are the authors' key sources: prefer them where relevant. (4) When "
          "a needed fact is missing, write a placeholder {{to be completed: what is needed}} instead of guessing. "
          "(5) Formal academic style, past tense for methods and results, paragraphs (no bullet lists unless the section "
          "needs a list); you may add a small Markdown table only when it clearly helps. (6) Do not write the section "
          "heading; do not add a reference list. Output only the section text.")
SYSTEM = ("You are an experienced academic writer drafting one section of a systematic review manuscript in English "
          "for a peer-reviewed journal. " + _RULES)
SYSTEM_ORIGINAL = ("You are an experienced academic writer drafting one section of an original research article in "
                   "English for a peer-reviewed journal, following the stated reporting guideline. The study's own "
                   "methods and results come ONLY from the STUDY DATA given (the authors' notes and files): report every "
                   "number exactly as given and never add numbers, analyses or results that are not there; the reference "
                   "list is for background, comparison and methods sources. " + _RULES)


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
    labels = {"study": "STUDY DATA — overview of the authors' study", "key_findings": "STUDY DATA — key findings",
              "limitations": "STUDY DATA — strengths and limitations"}
    for k in sec["facts"]:
        if k == "sections":
            continue
        if k == "section":
            v = facts.get(f"section:{sec['key']}")
            parts.append("STUDY DATA for this subsection (authors' notes and files):\n"
                         + (v or "(none given: write placeholders {{to be completed: …}} for the required content)"))
        elif facts.get(k):
            parts.append(f"{labels.get(k, 'FACTS — ' + k)}:\n{facts[k]}")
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


def order(texts: dict[str, str], keys: list[str]) -> list[int]:
    """Eski numaraların belge sırasında (keys) ilk geçiş sırası; yeni numara = sıra + 1."""
    out: list[int] = []
    for k in keys:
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


def figure(fig: str, caption: str, data: dict | None = None, rows: list | None = None) -> dict:
    """Şekil girdisi (tablo listesinde taşınır; numarası number_figures ile, PNG dışa aktarmada çizilir)."""
    return {"kind": "figure", "fig": fig, "caption": caption, "title": caption, "data": data or {}, "header": [],
            "rows": rows or []}


def number_figures(tables: dict[str, list[dict]], keys: list[str]) -> list[dict]:
    """Şekilleri belge sırasıyla numaralar (title = "Figure n. …", file = figure-n.png); sırayla şekil listesi."""
    out = []
    for k in keys:
        for t in tables.get(k) or []:
            if t.get("kind") == "figure":
                n = len(out) + 1
                t["n"], t["title"], t["file"] = n, f"Figure {n}. {t['caption']}", f"figure-{n}.{t.get('ext') or 'png'}"
                t["section"] = k
                out.append(t)
    return out


def figures_fact(figs: list[dict], by_key: dict) -> str:
    """Modele: makaleye eklenen şekiller ve yerleri."""
    return "\n".join(f"{f['title']} (inserted after section {by_key[f['section']]['num']}; refer to it as Figure {f['n']} "
                     "in that section)" for f in figs)


def md_table(t: dict) -> str:
    if t.get("kind") == "figure":
        return f"![{t['title']}](figures/{t['file']})\n\n**{t['title']}**"
    esc = lambda s: str(s).replace("|", "/")
    lines = [f"**{t['title']}**", "", "| " + " | ".join(map(esc, t["header"])) + " |",
             "|" + "---|" * len(t["header"])]
    lines += ["| " + " | ".join(map(esc, r)) + " |" for r in t["rows"]]
    return "\n".join(lines)


def markdown(title: str, pl: Plan, texts: dict[str, str], tables: dict[str, list[dict]], references: list[str]) -> str:
    """tables: bölüm → o bölümün sonundaki tablolar."""
    out = [f"# {title}", ""]
    for s in pl.sections:
        out += [f"{'#' * (s['level'] + 1)} {s['num'] + '.' if s['num'] != '0' else ''} {s['title']}".replace("  ", " "), ""]
        if texts.get(s["key"]):
            out += [texts[s["key"]], ""]
        for t in tables.get(s["key"]) or []:
            out += [md_table(t), ""]
    out += ["## 6. References", ""] + [r for ref in references for r in (ref, "")]
    return "\n".join(out)


def unsupported_numbers(text: str, sources: list[str]) -> list[str]:
    """Metinde geçip verilen bilgilerde (çalışma verisi, dosyalar, önceki bölümler) geçmeyen sayılar; atıf numaraları
    ve bölüm numaraları sayılmaz. Araştırma makalesinde sonuçların uydurulmadığını denetlemek için."""
    from charms import numbers
    have = set().union(*(numbers(x) for x in sources)) if sources else set()
    body = _CITE.sub(" ", text or "")
    body = PLACEHOLDER.sub(" ", body)
    body = re.sub(r"\b(?:Tables?|Figures?|Fig\.|Section|Supplementary)\s*S?\d+[a-z]?", " ", body)
    return sorted((n for n in numbers(body) if n not in have and n.lstrip("-") not in have), key=lambda x: (len(x), x))


def csv_table(text: str, title: str, max_rows: int = 60, max_cols: int = 15) -> dict | None:
    """CSV / TSV metninden makale tablosu (ilk satır başlık)."""
    import csv
    import io as _io
    sample = text[:4000]
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=",;\t")
    except csv.Error:
        dialect = csv.excel
    rows = [[cell(c) for c in r[:max_cols]] for r in csv.reader(_io.StringIO(text), dialect) if any(x.strip() for x in r)]
    if len(rows) < 2:
        return None
    width = max(len(r) for r in rows[:max_rows + 1])
    rows = [r + [""] * (width - len(r)) for r in rows[:max_rows + 1]]
    return {"title": title, "header": rows[0], "rows": rows[1:]}
