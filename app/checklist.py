"""4.4.20 z. Makale yazımı (derleme): PRISMA 2020 kontrol listesi (saf; veritabanı yok).

Maddeler kılavuzun özgün İngilizce metnidir (Page MJ ve ark. BMJ 2021;372:n71; CC BY 4.0): 27 madde, alt maddeleriyle 42
satır. Her madde makalenin bölümlerine (writing.REVIEW_SECTIONS) eşlenir; öneri bölümün durumundan kurala göre çıkar:
reported (bölüm yazılmış, yer tutucu yok, varsa maddenin işareti metinde geçiyor), placeholder (bölümde doldurulmamış
yer tutucu), check (maddenin işareti bölümde bulunamadı), unwritten (bölüm yazılmamış), missing (makalenin bölüm
planında bu maddenin yeri yok: ör. raporlama yanlılığı, kanıtın kesinliği, finansman). Öneri karar değildir: kullanıcı
maddeyi raporlandı (yes) / raporlanmadı (no) / uygulanmaz (na) işaretler, yeri düzeltebilir; dışa aktarılan liste
kullanıcının işaretleriyle yazılır."""

from __future__ import annotations

import csv
import io
import re

from writing import PLACEHOLDER

STATUSES = ("yes", "no", "na")
LOCATION_MAX, NOTE_MAX = 200, 500

# (kimlik, bölüm başlığı, konu, madde metni, eşlenen bölümler, işaret düzenli ifadesi)
_I = lambda id_, part, topic, text, secs=(), hint=None: {"id": id_, "part": part, "topic": topic, "text": text,
                                                          "sections": tuple(secs), "hint": hint}
PRISMA_2020 = [
    _I("1", "TITLE", "Title", "Identify the report as a systematic review.", ("title",), r"systematic review"),
    _I("2", "ABSTRACT", "Abstract", "See the PRISMA 2020 for Abstracts checklist.", ("abstract",)),
    _I("3", "INTRODUCTION", "Rationale", "Describe the rationale for the review in the context of existing knowledge.",
       ("introduction",)),
    _I("4", "INTRODUCTION", "Objectives",
       "Provide an explicit statement of the objective(s) or question(s) the review addresses.", ("introduction",),
       r"\b(aim|objective|question)"),
    _I("5", "METHODS", "Eligibility criteria",
       "Specify the inclusion and exclusion criteria for the review and how studies were grouped for the syntheses.",
       ("m_criteria",), r"inclu|exclu"),
    _I("6", "METHODS", "Information sources",
       "Specify all databases, registers, websites, organisations, reference lists and other sources searched or "
       "consulted to identify studies. Specify the date when each source was last searched or consulted.",
       ("m_search",), r"\b(19|20)\d\d\b"),
    _I("7", "METHODS", "Search strategy",
       "Present the full search strategies for all databases, registers and websites, including any filters and limits "
       "used.", ("m_search",), r"(?-i:\b(AND|OR)\b)|search (strategy|string|query|terms)"),
    _I("8", "METHODS", "Selection process",
       "Specify the methods used to decide whether a study met the inclusion criteria of the review, including how many "
       "reviewers screened each record and each report retrieved, whether they worked independently, and if applicable, "
       "details of automation tools used in the process.", ("m_selection", "m_screening"), r"reviewer|screen"),
    _I("9", "METHODS", "Data collection process",
       "Specify the methods used to collect data from reports, including how many reviewers collected data from each "
       "report, whether they worked independently, any processes for obtaining or confirming data from study "
       "investigators, and if applicable, details of automation tools used in the process.", ("m_extraction",),
       r"extract"),
    _I("10a", "METHODS", "Data items",
       "List and define all outcomes for which data were sought. Specify whether all results that were compatible with "
       "each outcome domain in each study were sought (e.g. for all measures, time points, analyses), and if not, the "
       "methods used to decide which results to collect.", ("m_extraction",), r"outcome"),
    _I("10b", "METHODS", "Data items",
       "List and define all other variables for which data were sought (e.g. participant and intervention "
       "characteristics, funding sources). Describe any assumptions made about any missing or unclear information.",
       ("m_extraction",)),
    _I("11", "METHODS", "Study risk of bias assessment",
       "Specify the methods used to assess risk of bias in the included studies, including details of the tool(s) used, "
       "how many reviewers assessed each study and whether they worked independently, and if applicable, details of "
       "automation tools used in the process.", ("m_rob",), r"PROBAST|risk of bias"),
    _I("12", "METHODS", "Effect measures",
       "Specify for each outcome the effect measure(s) (e.g. risk ratio, mean difference) used in the synthesis or "
       "presentation of results.", ("m_synthesis",), r"AUC|C-statistic|ratio|difference|sensitivity|calibration|metric"),
    _I("13a", "METHODS", "Synthesis methods",
       "Describe the processes used to decide which studies were eligible for each synthesis (e.g. tabulating the study "
       "intervention characteristics and comparing against the planned groups for each synthesis (item #5)).",
       ("m_synthesis",)),
    _I("13b", "METHODS", "Synthesis methods",
       "Describe any methods required to prepare the data for presentation or synthesis, such as handling of missing "
       "summary statistics, or data conversions.", ("m_synthesis",)),
    _I("13c", "METHODS", "Synthesis methods",
       "Describe any methods used to tabulate or visually display results of individual studies and syntheses.",
       ("m_synthesis",), r"tabl|figure|plot"),
    _I("13d", "METHODS", "Synthesis methods",
       "Describe any methods used to synthesize results and provide a rationale for the choice(s). If meta-analysis was "
       "performed, describe the model(s), method(s) to identify the presence and extent of statistical heterogeneity, "
       "and software package(s) used.", ("m_synthesis",), r"narrative|meta-analy"),
    _I("13e", "METHODS", "Synthesis methods",
       "Describe any methods used to explore possible causes of heterogeneity among study results (e.g. subgroup "
       "analysis, meta-regression).", ("m_synthesis",), r"heterogen|subgroup|meta-regression"),
    _I("13f", "METHODS", "Synthesis methods",
       "Describe any sensitivity analyses conducted to assess robustness of the synthesized results.",
       ("m_synthesis",), r"sensitivity analys"),
    _I("14", "METHODS", "Reporting bias assessment",
       "Describe any methods used to assess risk of bias due to missing results in a synthesis (arising from reporting "
       "biases)."),
    _I("15", "METHODS", "Certainty assessment",
       "Describe any methods used to assess certainty (or confidence) in the body of evidence for an outcome."),
    _I("16a", "RESULTS", "Study selection",
       "Describe the results of the search and selection process, from the number of records identified in the search "
       "to the number of studies included in the review, ideally using a flow diagram.", ("r_selection",),
       r"\d"),
    _I("16b", "RESULTS", "Study selection",
       "Cite studies that might appear to meet the inclusion criteria, but which were excluded, and explain why they "
       "were excluded.", ("r_selection",), r"\[\d"),
    _I("17", "RESULTS", "Study characteristics", "Cite each included study and present its characteristics.",
       ("r_characteristics",), r"\[\d"),
    _I("18", "RESULTS", "Risk of bias in studies", "Present assessments of risk of bias for each included study.",
       ("r_rob",), r"risk of bias|PROBAST"),
    _I("19", "RESULTS", "Results of individual studies",
       "For all outcomes, present, for each study: (a) summary statistics for each group (where appropriate) and (b) an "
       "effect estimate and its precision (e.g. confidence/credible interval), ideally using structured tables or plots.",
       ("r_performance",), r"\d"),
    _I("20a", "RESULTS", "Results of syntheses",
       "For each synthesis, briefly summarise the characteristics and risk of bias among contributing studies.",
       ("r_characteristics", "r_rob")),
    _I("20b", "RESULTS", "Results of syntheses",
       "Present results of all statistical syntheses conducted. If meta-analysis was done, present for each the summary "
       "estimate and its precision (e.g. confidence/credible interval) and measures of statistical heterogeneity. If "
       "comparing groups, describe the direction of the effect.", ("r_performance",)),
    _I("20c", "RESULTS", "Results of syntheses",
       "Present results of all investigations of possible causes of heterogeneity among study results."),
    _I("20d", "RESULTS", "Results of syntheses",
       "Present results of all sensitivity analyses conducted to assess the robustness of the synthesized results."),
    _I("21", "RESULTS", "Reporting biases",
       "Present assessments of risk of bias due to missing results (arising from reporting biases) for each synthesis "
       "assessed."),
    _I("22", "RESULTS", "Certainty of evidence",
       "Present assessments of certainty (or confidence) in the body of evidence for each outcome assessed."),
    _I("23a", "DISCUSSION", "Discussion",
       "Provide a general interpretation of the results in the context of other evidence.", ("discussion",)),
    _I("23b", "DISCUSSION", "Discussion", "Discuss any limitations of the evidence included in the review.",
       ("discussion",), r"limitation"),
    _I("23c", "DISCUSSION", "Discussion", "Discuss any limitations of the review processes used.", ("discussion",),
       r"limitation"),
    _I("23d", "DISCUSSION", "Discussion", "Discuss implications of the results for practice, policy, and future research.",
       ("discussion",), r"implication|future|practice"),
    _I("24a", "OTHER INFORMATION", "Registration and protocol",
       "Provide registration information for the review, including register name and registration number, or state that "
       "the review was not registered.", ("m_protocol",), r"regist|PROSPERO"),
    _I("24b", "OTHER INFORMATION", "Registration and protocol",
       "Indicate where the review protocol can be accessed, or state that a protocol was not prepared.",
       ("m_protocol",), r"protocol"),
    _I("24c", "OTHER INFORMATION", "Registration and protocol",
       "Describe and explain any amendments to information provided at registration or in the protocol.",
       ("m_protocol",), r"amend|deviat|change"),
    _I("25", "OTHER INFORMATION", "Support",
       "Describe sources of financial or non-financial support for the review, and the role of the funders or sponsors "
       "in the review."),
    _I("26", "OTHER INFORMATION", "Competing interests", "Declare any competing interests of review authors."),
    _I("27", "OTHER INFORMATION", "Availability of data, code and other materials",
       "Report which of the following are publicly available and where they can be found: template data collection "
       "forms; data extracted from included studies; data used for all analyses; analytic code; any other materials "
       "used in the review."),
]
IDS = [x["id"] for x in PRISMA_2020]
BY_ID = {x["id"]: x for x in PRISMA_2020}


def location(key: str, by_key: dict) -> str:
    """Bölümün makaledeki adı: Title, Abstract, Section 2c …"""
    if key == "title":
        return "Title"
    s = by_key.get(key)
    if not s:
        return ""
    return "Abstract" if s["num"] == "0" else f"Section {s['num']} ({s['title']})"


def suggest(item: dict, texts: dict[str, str], by_key: dict) -> dict:
    """{state, status (önerilen işaret ya da None), location} — texts: bölüm → metin ("title": makalenin başlığı)."""
    secs = [k for k in item["sections"] if k == "title" or k in by_key]
    loc = "; ".join(x for x in (location(k, by_key) for k in secs) if x)
    if not secs:
        return {"state": "missing", "status": "no", "location": ""}
    written = [texts.get(k) or "" for k in secs if (texts.get(k) or "").strip()]
    if not written:
        return {"state": "unwritten", "status": None, "location": loc}
    body = "\n".join(written)
    if PLACEHOLDER.search(body):
        return {"state": "placeholder", "status": None, "location": loc}
    if item.get("hint") and not re.search(item["hint"], body, re.I):
        return {"state": "check", "status": None, "location": loc}
    return {"state": "reported", "status": "yes", "location": loc}


def clean(v: dict | None) -> dict:
    """Kullanıcının işaretleri: madde → {status, location, note} (bilinmeyen madde ve boş satır atılır)."""
    out = {}
    for k, x in (v or {}).items():
        if k not in BY_ID or not isinstance(x, dict):
            continue
        row = {"status": x.get("status") if x.get("status") in STATUSES else None,
               "location": str(x.get("location") or "").strip()[:LOCATION_MAX],
               "note": str(x.get("note") or "").strip()[:NOTE_MAX]}
        if row["status"] or row["location"] or row["note"]:
            out[k] = row
    return out


def rows(marks: dict, texts: dict[str, str], by_key: dict) -> list[dict]:
    """Görünüm: madde, öneri ve kullanıcının işareti."""
    out = []
    for it in PRISMA_2020:
        m = marks.get(it["id"]) or {}
        out.append({**{k: it[k] for k in ("id", "part", "topic", "text")}, "suggestion": suggest(it, texts, by_key),
                    "status": m.get("status"), "location": m.get("location") or "", "note": m.get("note") or ""})
    return out


def counts(rs: list[dict]) -> dict:
    c = {s: sum(r["status"] == s for r in rs) for s in STATUSES}
    c["open"] = sum(not r["status"] for r in rs)
    c["total"] = len(rs)
    return c


def export_location(r: dict) -> str:
    """Dışa aktarılan "Location where item is reported" sütunu."""
    if r["status"] == "na":
        return "Not applicable"
    if r["status"] == "no":
        return "Not reported" + (f" ({r['note']})" if r["note"] else "")
    loc = r["location"] or r["suggestion"]["location"]
    if r["status"] == "yes":
        return loc or "Reported"
    return (loc + " " if loc else "") + "[to be checked]"


def table(rs: list[dict]) -> tuple[list[str], list[list[str]]]:
    header = ["Section and Topic", "Item #", "Checklist item", "Location where item is reported"]
    body, last = [], None
    for r in rs:
        topic = r["topic"] if r["topic"] != last else ""
        last = r["topic"]
        body.append([f"{r['part']}: {topic}" if topic else "", r["id"], r["text"], export_location(r)])
    return header, body


def to_csv(rs: list[dict]) -> str:
    header, body = table(rs)
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(header)
    w.writerows(body)
    return buf.getvalue()
