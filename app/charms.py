"""u. Veri çıkarımı (CHARMS): veri çıkarım formu, şablonlar, yapay zekâ çıkarımının istemi ve denetimi (4.4.1).

Form, araştırmanın u. adımının verisinde (research_steps.data.fields) saklanır: alan başına anahtar, bölüm, başlık,
açıklama ve tür (metin / sayı). Şablonlar: CHARMS (tahmin modeli çalışmaları; Moons ve ark. 2014, 11 bölüm) ve genel
çıkarım formu; kullanıcı alan ekler, siler, değiştirir.

Yapay zekâ çıkarımı (v4 tasarımı §7.2 "CHARMS": bölüm hedefli + şema; daha hafif seçenek K2 + K0 sayı / birim
denetimi): tam metnin alanlara en ilgili bölümleri seçilir, alanlar gruplar hâlinde sorulur; her alan için değer ve
metinden birebir alıntı istenir. Kod denetler: alıntı metinde yoksa ya da değerdeki sayılar alıntıda geçmiyorsa değer
işaretlenir (flags). Görev yönlendirme'deki CHARMS satırının üç modeli (Model 1–3) ayrı ayrı çalıştırılır, yanıtlar
model başına saklanır (charms_ai); geçerli değer (charms_values) yalnızca kullanıcı girer ya da onaylar.
"""

from __future__ import annotations

import re

import ai_layer

PROMPT_VERSION = "4.4.1"
FIELDS_PER_REQUEST = 10          # bir istekte sorulan alan
FIELD_TOKENS = 170               # alan başına yanıt payı (değer + alıntı)
TEXT_MAX = 20000                 # isteme giren tam metin bölümleri (karakter; bağlam küçükse daha az)
FIELDS_MAX = 80
VALUE_MAX = 2000                 # kullanıcının girdiği değer (karakter)
TYPES = ("text", "number")
NOT_REPORTED = {"not reported", "nr", "n/a", "na", "none reported", "not stated", "not specified", "unknown",
                "not mentioned", "not available", "not applicable", "none", "-", "—"}

_F = lambda key, domain, label, help="", type="text": {"key": key, "domain": domain, "label": label, "help": help,
                                                       "type": type}

# CHARMS (CHecklist for critical Appraisal and data extraction for systematic Reviews of prediction Modelling Studies)
CHARMS = [
    _F("source_data", "Source of data", "Source of data",
       "Cohort (prospective / retrospective), case-control, randomized trial participants, registry or routine care data"),
    _F("recruitment", "Participants", "Participant recruitment", "Recruitment method: consecutive, random or convenience sample"),
    _F("setting", "Participants", "Setting and location",
       "Study setting (e.g. primary care, emergency department, ICU), number and location of centres, countries"),
    _F("eligibility", "Participants", "Inclusion and exclusion criteria"),
    _F("participants", "Participants", "Participant description", "Age, sex and key clinical characteristics"),
    _F("treatment", "Participants", "Treatments received", "Details of treatments received, if relevant"),
    _F("study_dates", "Participants", "Study dates", "Start and end dates of recruitment or data collection"),
    _F("outcome_def", "Outcome to be predicted", "Outcome definition and measurement"),
    _F("outcome_type", "Outcome to be predicted", "Type of outcome",
       "Single or combined endpoint; binary, time-to-event or continuous"),
    _F("outcome_same", "Outcome to be predicted", "Same outcome definition for all participants"),
    _F("outcome_blind", "Outcome to be predicted", "Outcome assessed blinded to predictors"),
    _F("outcome_predictors", "Outcome to be predicted", "Candidate predictors part of the outcome definition"),
    _F("outcome_time", "Outcome to be predicted", "Time of outcome occurrence or prediction horizon",
       "e.g. in-hospital or 28-day mortality; duration of follow-up"),
    _F("n_candidates", "Candidate predictors", "Number of candidate predictors", type="number"),
    _F("predictor_types", "Candidate predictors", "Type of candidate predictors",
       "Demographics, history, physical examination, laboratory tests, imaging, biomarkers…"),
    _F("predictor_def", "Candidate predictors", "Predictor definition and measurement"),
    _F("predictor_timing", "Candidate predictors", "Timing of predictor measurement",
       "e.g. at admission, within the first 24 hours"),
    _F("predictor_blind", "Candidate predictors", "Predictors assessed blinded to outcome"),
    _F("predictor_handling", "Candidate predictors", "Handling of predictors in modelling",
       "Continuous, linear or non-linear transformations, categorization and cut-points"),
    _F("n_participants", "Sample size", "Number of participants", type="number"),
    _F("n_events", "Sample size", "Number of outcome events", type="number"),
    _F("epv", "Sample size", "Events per candidate predictor", type="number"),
    _F("missing_n", "Missing data", "Participants with missing data", "Number with any missing value; per predictor if reported"),
    _F("missing_handling", "Missing data", "Handling of missing data",
       "Complete-case analysis, single or multiple imputation, other"),
    _F("loss_followup", "Missing data", "Loss to follow-up"),
    _F("model_type", "Model development", "Modelling method",
       "Logistic regression, Cox regression or a machine learning method (e.g. random forest, gradient boosting, neural network)"),
    _F("predictor_selection", "Model development", "Predictor selection",
       "Before modelling (e.g. univariable) and during modelling (e.g. stepwise, LASSO), with criteria"),
    _F("shrinkage", "Model development", "Shrinkage or penalization of coefficients"),
    _F("calibration", "Model performance", "Calibration measures",
       "Calibration plot, slope, intercept, Hosmer–Lemeshow test, observed / expected ratio"),
    _F("discrimination", "Model performance", "Discrimination measures", "C-statistic / AUC with confidence interval"),
    _F("classification", "Model performance", "Classification measures",
       "Sensitivity, specificity, predictive values at stated thresholds"),
    _F("other_perf", "Model performance", "Other performance measures", "Brier score, R², decision curve / net benefit"),
    _F("validation_method", "Model evaluation", "Model evaluation method",
       "Apparent, internal (split sample, cross-validation, bootstrapping) or external (temporal, geographical, other setting)"),
    _F("updating", "Model evaluation", "Model updating after validation"),
    _F("final_model", "Results", "Final model and predictors",
       "Predictors in the final model with coefficients or weights; intercept or baseline hazard"),
    _F("presentation", "Results", "Model presentation", "Full equation, score chart, nomogram, web calculator"),
    _F("dev_vs_val", "Results", "Comparison of development and validation data"),
    _F("interpretation", "Interpretation and discussion", "Interpretation",
       "Authors' conclusions; whether the model is recommended for use"),
    _F("comparison", "Interpretation and discussion", "Comparison with other studies"),
    _F("limitations", "Interpretation and discussion", "Strengths and limitations"),
]

# genel veri çıkarım formu (tahmin modeli olmayan derlemeler için başlangıç)
GENERAL = [
    _F("design", "Study", "Study design"),
    _F("country", "Study", "Country and setting"),
    _F("study_dates", "Study", "Study dates"),
    _F("n_participants", "Participants", "Number of participants", type="number"),
    _F("population", "Participants", "Population and key characteristics", "Age, sex, condition, eligibility"),
    _F("intervention", "Intervention / exposure", "Intervention or exposure"),
    _F("comparator", "Intervention / exposure", "Comparator"),
    _F("outcomes", "Outcomes", "Outcomes and how they were measured"),
    _F("follow_up", "Outcomes", "Follow-up duration"),
    _F("results", "Results", "Main results", "Effect estimates with confidence intervals"),
    _F("funding", "Other", "Funding and conflicts of interest"),
]
TEMPLATES = {"charms": ("CHARMS (tahmin modeli çalışmaları)", CHARMS), "general": ("Genel veri çıkarım formu", GENERAL)}
DEFAULT_TEMPLATE = "charms"


class FieldError(ValueError):
    pass


def _txt(v, n: int) -> str:
    return re.sub(r"\s+", " ", str(v or "")).strip()[:n]


def _slug(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", s.lower()).strip("_")[:40] or "field"


def template(key: str | None) -> list[dict]:
    return [dict(f) for f in TEMPLATES.get(key or DEFAULT_TEMPLATE, TEMPLATES[DEFAULT_TEMPLATE])[1]]


def clean_fields(fields) -> list[dict]:
    """Formun alanları: başlığı boş olanlar atlanır; anahtar yoksa başlıktan türetilir, tekrarlıysa numaralanır.
    Anahtar, yapay zekâ yanıtlarını ve girilen değerleri alana bağlar (başlık değişse de korunur)."""
    if not isinstance(fields, list):
        raise FieldError("Alan listesi geçersiz.")
    out, seen = [], set()
    for f in fields:
        if not isinstance(f, dict):
            continue
        label = _txt(f.get("label"), 160)
        if not label:
            continue
        key = _slug(str(f.get("key") or "")) if f.get("key") else _slug(label)
        base, i = key, 2
        while key in seen:
            key, i = f"{base}_{i}", i + 1
        seen.add(key)
        out.append({"key": key, "domain": _txt(f.get("domain"), 80), "label": label, "help": _txt(f.get("help"), 400),
                    "type": f.get("type") if f.get("type") in TYPES else "text"})
    if len(out) > FIELDS_MAX:
        raise FieldError(f"Formda en çok {FIELDS_MAX} alan olabilir.")
    return out


def query_text(f: dict) -> str:
    """Alanın metin bölümü seçiminde kullanılan sorgusu."""
    return f"{f['label']}: {f['help']}" if f.get("help") else f["label"]


# --- yapay zekâ istemi ------------------------------------------------------------------------------------------------
def system(fields: list[dict], topic: dict, proto: dict) -> str:
    lines = ["You extract data from a study for a systematic review with a data extraction form. You get the title, "
             "the abstract and excerpts of the full text selected for the fields (not the whole paper).",
             f"Review topic: {topic.get('title') or topic.get('topic') or ''}"]
    if proto.get("question"):
        lines.append(f"Research question: {proto['question']}")
    lines.append("Fields (key: label — what to extract):")
    for f in fields:
        lines.append(f"- {f['key']}: {f['label']}" + (f" — {f['help']}" if f.get("help") else "")
                     + (" [number only]" if f["type"] == "number" else ""))
    lines.append(
        "For every field give \"value\": a concise answer (at most 60 words) in English with the paper's own words and "
        "numbers, or null when the given text does not report it. For [number only] fields give only the number. Never "
        "guess, infer or compute values that are not stated. Give \"quote\": the exact words (verbatim, at most 40 words) "
        "from the given text that support the value; null when the value is null.")
    return "\n".join(lines)


def spec(fields: list[dict], topic: dict, proto: dict) -> ai_layer.Spec:
    one = {"type": "object", "properties": {"value": {"type": ["string", "null"], "maxLength": 800},
                                            "quote": {"type": ["string", "null"], "maxLength": 600}}}
    item = {"type": "object", "properties": {
        "fields": {"type": "object", "properties": {f["key"]: one for f in fields}}}, "required": ["fields"]}
    return ai_layer.Spec(task="charms", version=PROMPT_VERSION, system=system(fields, topic, proto), item=item,
                         item_tokens=FIELD_TOKENS * len(fields) + 60, lead="Extract the fields from this study:")


def item_ask(x: dict, passages: list[str]) -> dict:
    """Eser (id, title, abstract, year, container) ve seçilen tam metin bölümleri → ai_layer öğesi."""
    meta = " · ".join(str(v) for v in (x.get("year"), x.get("container")) if v)
    body = "\n".join(f"[{i + 1}] {p}" for i, p in enumerate(passages)) if passages else "(no full text available)"
    text = (f"Title: {_txt(x.get('title'), 500)}\n" + (f"Source: {meta}\n" if meta else "")
            + f"Abstract: {_txt(x.get('abstract'), 3000) or '(no abstract)'}\nFull-text excerpts:\n{body}")
    return {"id": x["id"], "text": text, "sources": [x.get("title"), x.get("abstract"), *passages]}


_NUM = re.compile(r"(?<![\w.])[-−]?\d+(?:[.,]\d+)*(?:\.\d+)?")


def numbers(s: str | None) -> set[str]:
    """Metindeki sayılar (binlik ayırıcısız, ondalık noktalı); 1, 2 gibi tek basamaklı sıra sayıları da sayılır."""
    out = set()
    for m in _NUM.findall(s or ""):
        m = m.replace("−", "-")
        if re.fullmatch(r"-?\d{1,3}(,\d{3})+(\.\d+)?", m):
            m = m.replace(",", "")
        out.add(m.replace(",", "."))
    return out


def is_empty(v) -> bool:
    return v is None or _txt(v, 100).lower().strip(" .") in NOT_REPORTED or not _txt(v, 10)


def finalize(g: dict | None, fields: list[dict], sources: list) -> list[dict]:
    """Katman sonucu → alan başına {field, value, quote, quote_ok, flags}. Yanıtta olmayan alan "bildirilmemiş"
    sayılır (yeniden sorulup takılmasın). flags: quote (alıntı metinde bulunamadı), number (değerdeki sayı alıntıda
    yok ya da sayı alanında sayı yok)."""
    got = ((g or {}).get("fields") or {}) if g else {}
    out = []
    for f in fields:
        a = got.get(f["key"]) or {}
        value = None if is_empty(a.get("value")) else _txt(a.get("value"), 800)
        quote = _txt(a.get("quote"), 600) or None if value else None
        flags, ok = [], None
        if value:
            ok = ai_layer.verify_quote(quote, sources)
            if not ok:
                flags.append("quote")
            nums = numbers(value)
            if (f["type"] == "number" and not nums) or (nums and quote and not nums <= numbers(quote)):
                flags.append("number")
        out.append({"field": f["key"], "value": value, "quote": quote, "quote_ok": ok, "flags": flags,
                    "answered": g is not None})
    return out


def norm_value(v: str | None) -> str:
    """Modellerin yanıtlarını karşılaştırmak için: küçük harf, noktalama ve boşluk farkları yok."""
    return re.sub(r"[^\w%.]+", " ", (v or "").lower()).strip(" .")


def agreement(answers: list[str | None]) -> bool | None:
    """Bir alanda modellerin yanıtları uyuşuyor mu (iki ya da daha çok model): ikisi de boşsa uyuşur; sayı alanında
    sayı kümeleri, metinde normalleştirilmiş metin karşılaştırılır. Tek model: None."""
    if len(answers) < 2:
        return None
    keys = set()
    for a in answers:
        if is_empty(a):
            keys.add(("", ))
        else:
            n = numbers(a)
            keys.add(("n", *sorted(n)) if n and len(norm_value(a).split()) <= 3 else ("t", norm_value(a)))
    return len(keys) == 1
