"""Kütüphane ve Literatür taramasında yapay zekâ (4.5.1): saf mantık (istemler, yanıt şemaları, doğrulama).

- Sohbetle arama (görev search_chat): araştırmacının düz metinle yazdığı istek Literatür taraması formunun alanlarına
  (sorgu, aranan alan, yıllar, kaynaklar, etiket) çevrilir. Kayıt verisi gönderilmez; öneri kullanıcı "Forma uygula"
  demeden forma girmez, arama da kendiliğinden başlamaz.
- Tam metinden özet (görev summary): eserin başlığı, özeti ve tam metninden seçilen bölümlerle yapılandırılmış özet
  (amaç, tasarım, örneklem, yöntem, bulgular, sonuç, sınırlılıklar); her bölüm birebir alıntıyla, alıntı ve sayılar
  kodla denetlenir.
- Veri çıkarımı (görev lib_extract): seçilen eserlerden kullanıcının tanımladığı alanlar (charms.py'nin alan yapısı ve
  denetimleri), alıntıyla.
- Rapor (görev lib_report): seçilen eserlerin özetlerinden (önce eser başına özet, önbellekli) numaralı kaynaklarla
  anlatı rapor; listede olmayan atıf numaraları kodla silinir (writing.validate), kaynaklarda olmayan sayılar
  işaretlenir. Kaynakça kodla eklenir.

- Çeviri (görev translate, 4.5.2): başlık ve özet Türkçeye; özgün metnin yerine geçmez, record_translations'ta ayrı
  saklanır. Sayılar ve uzunluk kodla denetlenir.
- Anlamsal arama (görev semantic, 4.5.2): eserin dizin metni (başlık, konular, özet, tam metnin başı); semantic.py.

Hiçbir çıktı kayda yazılmaz (karar değildir): gösterilir, indirilir; kullanıcı kontrol eder (aiCheckNote).
"""

from __future__ import annotations

import re

import ai_layer
import charms
import ft_passages
import writing

PROMPT_VERSION = "4.5.1"
LANGS = {"tr": "Turkish", "en": "English"}
TEXT_MAX = 20000            # isteme giren tam metin bölümleri (karakter; bağlam küçükse daha az)
EXTRACT_MAX_WORKS = 200     # bir veri çıkarımında en çok eser
REPORT_MAX_WORKS = 30       # bir raporda en çok eser
REPORT_WORDS = {"short": 400, "medium": 800, "long": 1500}
GOAL_MAX = 1500


class InputError(ValueError):
    pass


def _txt(v, n: int) -> str:
    return re.sub(r"\s+", " ", str(v or "")).strip()[:n]


# --- sohbetle arama -------------------------------------------------------------------------------------------------
FIELDS = ("title_abstract", "title", "all")


def search_schema(query_max: int) -> dict:
    year = {"type": ["integer", "null"], "minimum": 1000, "maximum": 2100}
    return {"type": "object", "properties": {
        "keywords": {"type": "string", "maxLength": query_max, "description": "Boolean query in English"},
        "field": {"type": "string", "enum": list(FIELDS), "x-default": "title_abstract"},
        "from_year": year, "to_year": year,
        "sources": {"type": "array", "maxItems": 10, "items": {"type": "string", "description": "source id"}},
        "tag": {"type": ["string", "null"], "maxLength": 80, "description": "short-study-tag or null"},
        "note": {"type": ["string", "null"], "maxLength": 500, "description": "one sentence in the request's language"}},
        "required": ["keywords"]}


def search_system(sources: list[tuple[str, str]], this_year: int) -> str:
    src = "\n".join(f"- {sid}: {name}" for sid, name in sources)
    return (
        "You help a researcher set up a literature search in bibliographic databases. Turn the request (written in "
        "any language) into the search form.\n"
        "keywords: ONE Boolean query in English. Join different concepts with AND; put synonyms, abbreviations and "
        "spelling variants of one concept in parentheses joined with OR; put multi-word terms in double quotes; use NOT "
        "only when the request asks to exclude something. No field tags, no wildcards, no years or filters in the query.\n"
        "field: title_abstract (default), title when the request asks for titles only, all when it asks for all fields.\n"
        f"from_year / to_year: only when the request gives a period (the current year is {this_year}; \"last 5 years\" "
        f"means {this_year - 4} to {this_year}); otherwise null.\n"
        "sources: ids from this list only when the request names databases; otherwise an empty list:\n"
        f"{src}\n"
        "tag: a short lowercase study label with hyphens only when the request names a study or project; otherwise null.\n"
        "note: one short sentence in the request's language on what you chose and on what the form cannot express "
        "(language, publication type, open access and similar limits are applied later in the Library filters).")


def _balanced(q: str) -> bool:
    depth = 0
    for ch in q:
        depth += ch == "("
        depth -= ch == ")"
        if depth < 0:
            return False
    return depth == 0 and q.count('"') % 2 == 0


def search_clean(g, source_ids: list[str], query_max: int) -> dict:
    """Modelin yanıtı → forma uygulanacak öneri. Bilinmeyen kaynak ve yıl dışı değerler atılır; yıllar ters ise
    düzeltilir; sorgu yoksa InputError. warnings: kullanıcıya gösterilecek denetim notları."""
    try:
        v = ai_layer.validate(search_schema(query_max), g)
    except ai_layer.SchemaError:
        raise InputError("Yapay zekâ geçerli bir arama önerisi vermedi; isteği daha açık yazıp yeniden deneyin.")
    q = _txt(v.get("keywords"), query_max)
    if len(q) < 2:
        raise InputError("Yapay zekâ bir sorgu önermedi; isteği daha açık yazıp yeniden deneyin.")
    warnings = []
    if not _balanced(q):
        warnings.append("Sorgudaki parantez ya da tırnaklar dengeli değil: uygulamadan önce düzeltin.")
    fy, ty = v.get("from_year"), v.get("to_year")
    if fy and ty and fy > ty:
        fy, ty = ty, fy
    known = {s.lower(): s for s in source_ids}
    picked, unknown = [], []
    for s in v.get("sources") or []:
        k = known.get(str(s).strip().lower())
        if k and k not in picked:
            picked.append(k)
        elif not k:
            unknown.append(str(s)[:40])
    if unknown:
        warnings.append("Tanınmayan ya da kullanılamayan kaynaklar atlandı: " + ", ".join(unknown[:5]))
    tag = re.sub(r"[^\w-]+", "-", _txt(v.get("tag"), 80).lower()).strip("-") or None
    return {"keywords": q, "field": v.get("field") or "title_abstract", "from_year": fy, "to_year": ty,
            "sources": picked, "tag": tag, "note": _txt(v.get("note"), 500) or None, "warnings": warnings}


# --- eserin metni ---------------------------------------------------------------------------------------------------
def passages(fulltext: str | None, queries: list[str], budget: int) -> list[str]:
    """Tam metnin (kaynakça atılmış) sorgulara en yakın bölümleri, bütçeye sığacak kadar (kelime örtüşmesi; yerel)."""
    parts = ft_passages.chunks(ft_passages.strip_references(fulltext or ""))
    if not parts:
        return []
    return ft_passages.select(parts, ft_passages.lexical_scores(parts, queries), budget)


def work_item(x: dict, parts: list[str]) -> dict:
    """Eser (id, title, authors, year, container, abstract) ve tam metin bölümleri → ai_layer öğesi."""
    meta = " · ".join(str(v) for v in (x.get("authors") and _txt(x["authors"], 200), x.get("year"), x.get("container")) if v)
    body = "\n".join(f"[{i + 1}] {p}" for i, p in enumerate(parts)) if parts else "(no full text available)"
    text = (f"Title: {_txt(x.get('title'), 500)}\n" + (f"Source: {meta}\n" if meta else "")
            + f"Abstract: {_txt(x.get('abstract'), 3000) or '(no abstract)'}\nFull-text excerpts:\n{body}")
    return {"id": x["id"], "text": text, "sources": [x.get("title"), x.get("abstract"), *parts]}


def budget(input_budget: int, system: str, reserve: int) -> int:
    return max(2000, min(TEXT_MAX, input_budget - len(system) - reserve))


# --- tam metinden özet ----------------------------------------------------------------------------------------------
SUMMARY = [
    ("aim", "Amaç", "aim, research question or objective of the study"),
    ("design", "Çalışma tasarımı", "study design (e.g. retrospective cohort, randomised trial, model development)"),
    ("population", "Örneklem ve veri", "participants, setting, country, data source and sample size"),
    ("methods", "Yöntem", "interventions, exposures, measurements, models or analyses"),
    ("results", "Bulgular", "main results with the paper's numbers"),
    ("conclusion", "Sonuç", "the authors' conclusion"),
    ("limitations", "Sınırlılıklar", "limitations stated by the authors"),
]
SUMMARY_LABELS = {k: label for k, label, _ in SUMMARY}
SUMMARY_QUERIES = [f"{k}: {h}" for k, _, h in SUMMARY]
SUMMARY_TOKENS = 1600


def summary_system(lang: str) -> str:
    keys = "\n".join(f"- {k}: {h}" for k, _, h in SUMMARY)
    return (
        "You summarize one scientific study for a researcher. You get the title, the abstract and excerpts of the full "
        "text (not the whole paper). Use only this text; never add outside knowledge or guess.\n"
        f"For each section give \"text\": at most 70 words in {LANGS[lang]} (keep the paper's numbers exactly), or null "
        "when the given text does not report it; and \"quote\": the exact words (verbatim, in the paper's language, at "
        "most 40 words) from the given text that support it, null when text is null.\nSections:\n" + keys
        + f"\n\"one_line\": the study in one sentence in {LANGS[lang]}.")


def summary_spec(lang: str) -> ai_layer.Spec:
    one = {"type": "object", "properties": {"text": {"type": ["string", "null"], "maxLength": 900},
                                            "quote": {"type": ["string", "null"], "maxLength": 600}}}
    item = {"type": "object", "properties": {
        "one_line": {"type": ["string", "null"], "maxLength": 400},
        "sections": {"type": "object", "properties": {k: one for k, _, _ in SUMMARY}}}, "required": ["sections"]}
    return ai_layer.Spec(task="summary", version=f"{PROMPT_VERSION}-{lang}", system=summary_system(lang), item=item,
                         item_tokens=SUMMARY_TOKENS, lead="Summarize this study:")


def summary_finalize(g: dict | None, sources: list) -> dict:
    """Katman sonucu → {one_line, sections: [{key, label, text, quote, quote_ok, flags}], answered}. flags: quote
    (alıntı metinde yok), number (metindeki sayı alıntıda yok)."""
    got = ((g or {}).get("sections") or {}) if g else {}
    out = []
    for k, label, _ in SUMMARY:
        a = got.get(k) or {}
        text = None if charms.is_empty(a.get("text")) else _txt(a.get("text"), 900)
        quote = (_txt(a.get("quote"), 600) or None) if text else None
        flags, ok = [], None
        if text:
            ok = ai_layer.verify_quote(quote, sources)
            if not ok:
                flags.append("quote")
            nums = charms.numbers(text)
            if nums and not nums <= charms.numbers(quote or ""):
                flags.append("number")
        out.append({"key": k, "label": label, "text": text, "quote": quote, "quote_ok": ok, "flags": flags})
    return {"one_line": _txt((g or {}).get("one_line"), 400) or None, "sections": out, "answered": g is not None}


# --- veri çıkarımı --------------------------------------------------------------------------------------------------
def extract_fields(raw) -> list[dict]:
    """Kullanıcının alanları (charms.clean_fields: anahtar, etiket, açıklama, tür); en az bir alan."""
    try:
        fields = charms.clean_fields(raw)
    except ValueError as e:
        raise InputError(str(e))
    if not fields:
        raise InputError("En az bir alan tanımlayın.")
    return fields


def extract_system(fields: list[dict], context: str) -> str:
    lines = ["You extract data from one study with a data extraction form. You get the title, the abstract and "
             "excerpts of the full text selected for the fields (not the whole paper)."]
    if context:
        lines.append(f"Purpose of the extraction: {context}")
    lines.append("Fields (key: label — what to extract):")
    for f in fields:
        lines.append(f"- {f['key']}: {f['label']}" + (f" — {f['help']}" if f.get("help") else "")
                     + (" [number only]" if f["type"] == "number" else ""))
    lines.append(
        "For every field give \"value\": a concise answer (at most 60 words) with the paper's own words and numbers, or "
        "null when the given text does not report it. For [number only] fields give only the number. Never guess, infer "
        "or compute values that are not stated. Give \"quote\": the exact words (verbatim, at most 40 words) from the "
        "given text that support the value; null when the value is null.")
    return "\n".join(lines)


def extract_spec(fields: list[dict], context: str) -> ai_layer.Spec:
    one = {"type": "object", "properties": {"value": {"type": ["string", "null"], "maxLength": 800},
                                            "quote": {"type": ["string", "null"], "maxLength": 600}}}
    item = {"type": "object", "properties": {
        "fields": {"type": "object", "properties": {f["key"]: one for f in fields}}}, "required": ["fields"]}
    return ai_layer.Spec(task="lib_extract", version=PROMPT_VERSION, system=extract_system(fields, context), item=item,
                         item_tokens=charms.FIELD_TOKENS * len(fields) + 60, lead="Extract the fields from this study:")


def extract_queries(fields: list[dict]) -> list[str]:
    return [charms.query_text(f) for f in fields]


# --- rapor ----------------------------------------------------------------------------------------------------------
def report_goal(goal: str) -> str:
    g = _txt(goal, GOAL_MAX)
    if len(g) < 5:
        raise InputError("Raporun amacını yazın (ör. bulguları karşılaştır, yöntemleri özetle).")
    return g


def report_system(lang: str, words: int) -> str:
    return (
        f"You write a short evidence report in {LANGS[lang]} for a researcher, only from the numbered study summaries "
        "you are given. Every statement about a study cites it with its number in square brackets, e.g. [2] or [1, 3]. "
        "Use only numbers that are in the list. Never add facts, numbers or studies that are not in the summaries; when "
        "the summaries do not answer part of the goal, say so. Compare and group the studies instead of describing them "
        f"one by one. About {words} words. Format: Markdown with a title line (# …), section headings (## …), "
        "paragraphs and, where useful, bullet lists; no reference list (it is added separately).")


def ref_label(x: dict) -> str:
    """Kaynakçadaki satır: yazarlar (ilk 3, et al.), yıl, başlık, dergi, DOI."""
    au = [a.strip() for a in str(x.get("authors") or "").split(";") if a.strip()]
    who = ", ".join(au[:3]) + (" et al." if len(au) > 3 else "") if au else ""
    parts = [who, f"({x['year']})" if x.get("year") else "", _txt(x.get("title"), 400).rstrip(".") + ".",
             _txt(x.get("container"), 200) + ("." if x.get("container") else ""),
             f"https://doi.org/{x['doi']}" if x.get("doi") else ""]
    return " ".join(p for p in parts if p).strip()


def study_block(n: int, x: dict, s: dict) -> str:
    lines = [f"[{n}] {ref_label(x)}"]
    if s.get("one_line"):
        lines.append(f"Summary: {s['one_line']}")
    for sec in s.get("sections") or []:
        if sec.get("text"):
            lines.append(f"{sec['key']}: {sec['text']}")
    return "\n".join(lines)


def report_prompt(goal: str, blocks: list[str]) -> str:
    return f"Goal of the report: {goal}\n\nStudies:\n\n" + "\n\n".join(blocks)


REPORT_MAX_CHARS = 20000


def clean_report(text: str) -> str:
    """Düşünme bloğu ve kod çiti atılır, boş satırlar sadeleşir (başlık satırı korunur; writing.clean ilkini siler)."""
    text = re.sub(r"<think>.*?</think>", "", text or "", flags=re.S).replace("\r", "")
    text = re.sub(r"^\s*```(?:markdown|md)?\s*\n|\n```\s*$", "", text.strip())
    return re.sub(r"\n{3,}", "\n\n", text).strip()[:REPORT_MAX_CHARS]


def report_finalize(text: str, refs: list[dict], sources: list[str]) -> dict:
    """Model metni → {text, references, issues}: atıf numaraları denetlenir (listede olmayanlar atılır), kaynaklarda
    geçmeyen sayılar işaretlenir; kaynakça kodla eklenir."""
    out, issues = writing.validate(clean_report(text), len(refs))
    if not out.strip():
        raise InputError("Yapay zekâ boş bir rapor döndürdü; yeniden deneyin.")
    bad = writing.unsupported_numbers(out, sources)
    if bad:
        issues.append("Kaynak özetlerinde geçmeyen sayılar: " + ", ".join(bad[:12]))
    cited = set(writing.citations(out))
    uncited = [i + 1 for i in range(len(refs)) if i + 1 not in cited]
    if uncited:
        issues.append("Raporda atıf almayan kaynaklar: " + ", ".join(map(str, uncited)))
    return {"text": out, "references": [f"[{i + 1}] {ref_label(r)}" for i, r in enumerate(refs)], "issues": issues}


def report_markdown(title: str, r: dict, note: str) -> str:
    return (r["text"].rstrip() + "\n\n## " + ("References" if r.get("lang") == "en" else "Kaynaklar") + "\n\n"
            + "\n".join(r["references"]) + f"\n\n---\n{note}\n")


# --- 4.5.2 başlık ve özet çevirisi ---------------------------------------------------------------------------------
TRANSLATE_VERSION = "4.5.2"
TRANSLATE_MAX_WORKS = 500      # bir çeviri işinde en çok eser
TRANSLATE_TOKENS = 2400        # öğe başına yanıt payı (özet ~ 300–600 kelime)
TO_LANG = {"tr": "Turkish"}


def translate_system(lang: str = "tr") -> str:
    return (
        f"You translate the title and abstract of a scientific article into {TO_LANG[lang]} for a researcher. "
        "Translate faithfully and completely: keep every sentence, every number, unit, abbreviation, gene / drug / "
        "model name and statistical expression exactly; do not summarize, shorten, explain or add anything. Keep "
        "section labels of structured abstracts (Background, Methods, Results…) as translated labels. Use the "
        "established scientific terms of the target language; keep a term in English in parentheses when the "
        "translation is not well established. \"title\": the translated title; \"abstract\": the translated abstract "
        "(null when there is no abstract).")


def translate_spec(lang: str = "tr") -> ai_layer.Spec:
    item = {"type": "object", "properties": {"title": {"type": ["string", "null"], "maxLength": 1200},
                                             "abstract": {"type": ["string", "null"], "maxLength": 12000}},
            "required": ["title"]}
    return ai_layer.Spec(task="translate", version=f"{TRANSLATE_VERSION}-{lang}", system=translate_system(lang),
                         item=item, item_tokens=TRANSLATE_TOKENS, lead="Translate this record:")


def translate_item(rid: int, title: str | None, abstract: str | None) -> dict:
    return {"id": rid, "text": f"Title: {_txt(title, 1000)}\nAbstract: {_txt(abstract, 8000) or '(none)'}"}


def source_hash(title: str | None, abstract: str | None) -> str:
    import hashlib
    return hashlib.sha1(f"{_txt(title, 1000)}\n{_txt(abstract, 8000)}".encode()).hexdigest()[:20]


def _digits(s: str | None) -> list[str]:
    return sorted(re.findall(r"\d+", s or ""))


def translate_finalize(title: str | None, abstract: str | None, g: dict | None) -> dict | None:
    """Modelin çevirisi → {title, abstract, flags}; geçerli çeviri yoksa None. flags: number (özgün metnin sayıları
    çeviride aynen yok ya da fazladan sayı var; ondalık ayırıcı farkı sayılmaz), length (çeviri özgünden çok kısa ya da
    çok uzun: eksik / uydurma olabilir), same (çevrilmemiş görünüyor)."""
    if not g:
        return None
    tt, ta = _txt(g.get("title"), 1200) or None, _txt(g.get("abstract"), 12000) or None
    if not tt and not ta:
        return None
    if not _txt(abstract, 8000):
        ta = None
    flags = []
    if _digits(f"{title} {abstract if ta else ''}") != _digits(f"{tt or ''} {ta or ''}"):
        flags.append("number")
    a = len(_txt(abstract, 8000))
    if a > 200 and ta is not None and not 0.6 <= len(ta) / a <= 1.8:
        flags.append("length")
    if a and ta is None:
        flags.append("length")
    if (tt or "").casefold() == _txt(title, 1000).casefold() and (ta or "").casefold() == _txt(abstract, 8000).casefold():
        flags.append("same")
    return {"title": tt, "abstract": ta, "flags": flags}


# --- 4.5.2 anlamsal arama: eserin dizin metni ----------------------------------------------------------------------
SEMANTIC_VERSION = "1"         # metin kuralı değişirse artır (dizin yeniden hesaplanır)
SEMANTIC_CHARS = 6000          # gömülen metnin en çok karakteri (başlık, konular, özet, tam metnin başı)
SEMANTIC_MAX_WORKS = 50_000    # bir dizin işinde en çok eser
QUERY_MIN = 3


def semantic_text(title: str | None, subjects: str | None, abstract: str | None, fulltext: str | None) -> str:
    """Eserin gömülecek metni: başlık, konu terimleri (anahtar kelimeler, MeSH), özet ve (yer kalırsa) tam metnin
    kaynakçasız başı. Boş eser için boş metin."""
    t, k, a = _txt(title, 1000), _txt(subjects, 1000), _txt(abstract, 4000)
    head = ". ".join(x for x in (t, k and f"Keywords: {k}", a) if x)
    room = SEMANTIC_CHARS - len(head) - 2
    body = _txt(ft_passages.strip_references(fulltext or ""), room) if room > 300 and fulltext else ""
    return (f"{head}\n{body}" if body else head)[:SEMANTIC_CHARS]


def semantic_query(q: str) -> str:
    q = _txt(q, 1000)
    if len(q) < QUERY_MIN:
        raise InputError("Ne aradığınızı birkaç kelimeyle yazın.")
    return q


# --- CSV ------------------------------------------------------------------------------------------------------------
def extract_rows(result: dict) -> tuple[list[str], list[list]]:
    """Veri çıkarımı sonucu → CSV başlığı ve satırları (alan başına değer, alıntı ve denetim)."""
    fields = result.get("fields") or []
    head = ["work_id", "title", "year", "doi"]
    for f in fields:
        head += [f["label"], f"{f['label']} (alıntı)", f"{f['label']} (denetim)"]
    rows = []
    for w in result.get("works") or []:
        row = [w.get("work_id"), w.get("title"), w.get("year"), w.get("doi")]
        vals = {a["field"]: a for a in w.get("values") or []}
        for f in fields:
            a = vals.get(f["key"]) or {}
            row += [a.get("value") or "", a.get("quote") or "", ", ".join(a.get("flags") or [])]
        rows.append(row)
    return head, rows
