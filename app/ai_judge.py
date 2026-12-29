"""Kütüphane ön işleminde yapay zekâ karar önerileri: dil (tespit edilemeyen / kaynakla uyuşmayan), ilişki
önerileri (ön baskı ↔ yayımlanmış sürüm, düzeltme, geri çekme…) ve mükerrer önerilerinin gri bölgesi (kesin olmayan
çiftler). Saf modül: yönergeler, öğe metinleri ve sonuç şemaları (ai_layer.Spec); istek, şema doğrulaması ve
önbellek ai_layer'da, veritabanı ve görev api_ai_judge.py'de.

Kurallar (ai_tasks.py ile aynı): yapay zekâ karar vermez, önerir; öneri ai_judgments tablosunda durur, kullanıcı tek tek
ya da güvene göre toplu uygular. Her öneri sağlayıcı, model ve istem sürümüyle saklanır. Kayıtları birleştiren karar
("aynı eser") geri alınabilir olsa da her zaman kullanıcı onayıyla uygulanır.
"""

from __future__ import annotations

import re

import ai_layer
import pubtypes

PROMPT_VERSION = "2.6.3"
LANG_PROMPT_VERSION = "2.6.6"   # dil: başlık ve özet dili ayrı (daha eski dil önerileri yeniden sorulur)
PUBTYPE_PROMPT_VERSION = "4.4.12"


def prompt_version(kind: str) -> str:
    return {"lang": LANG_PROMPT_VERSION, "pubtype": PUBTYPE_PROMPT_VERSION}.get(kind, PROMPT_VERSION)


# 4.4.12 yayın türü (biçim) önerisi: türü güvenilir bilinmeyen eserlere (kaynak yalnızca "dergi makalesi / diğer"
# demiş) eser başına; karar pubtypes.FORMATS anahtarı ya da unsure. Uygulanınca eserin türü elle düzeltme olur.
PUBTYPE_FORMATS = tuple(k for k in pubtypes.FORMATS if k not in ("preprint", "trial_registration"))
KINDS = ("lang", "relation", "dup", "pubtype")
DECISIONS = {"lang": None,                                   # karar = dil kodu (ISO 639-1) ya da "und"
             "relation": ("confirm", "dismiss"),
             "dup": ("same", "different"),
             "pubtype": PUBTYPE_FORMATS}
BATCH = {"lang": (20, 20), "relation": (1, 5), "dup": (1, 5), "pubtype": (5, 10)}   # (yerel, bulut) bir istekte öğe
BATCH_MAX = {"lang": 25, "relation": 10, "dup": 10, "pubtype": 20}
ITEM_TOKENS = {"lang": 75, "relation": 150, "dup": 150, "pubtype": 90}   # öğe başına yanıt payı (girintili JSON da sığsın)
ABSTRACT = {"lang": 300, "relation": 900, "dup": 700, "pubtype": 500}     # öğe başına özet (karakter)
# istemde biçimlerin İngilizce tanımı (anahtar → tanım)
PUBTYPE_DEFS = {
    "journal_article": "research article or review article with its own study / synthesis (structured content, results)",
    "editorial": "editorial, editor's note, foreword, introduction to an issue",
    "letter": "letter to the editor, correspondence, reply to a letter, research letter without full structure",
    "comment": "commentary / viewpoint / perspective / opinion about other work, news, interview",
    "erratum": "correction / erratum / corrigendum notice",
    "retraction_notice": "retraction or withdrawal notice, expression of concern",
    "conference_paper": "full conference paper in proceedings",
    "conference_abstract": "conference / meeting abstract, poster or oral presentation abstract",
    "proceedings": "a whole proceedings volume",
    "book": "a whole book", "book_chapter": "a chapter of a book",
    "reference_entry": "encyclopedia / reference work entry",
    "thesis": "thesis or dissertation", "report": "report, working paper, technical / government report",
    "guideline": "clinical practice guideline, consensus or position statement",
    "standard": "standard document", "dataset": "dataset or software",
    "supplementary": "supplementary material, figure, table or appendix as a separate item",
    "peer_review": "peer review report", "other": "anything else (issue table of contents, cover, index, announcement)",
}
REL_KINDS = {"preprint": "the LATER record is the peer-reviewed published version of the EARLIER preprint "
                         "(same study: same research question, methods and largely the same authors; title may change)",
             "version": "the LATER record is a new version of the same work as the EARLIER one",
             "correction": "the LATER record is a correction / erratum notice for the EARLIER article",
             "retraction": "the LATER record is a retraction notice for the EARLIER article",
             "concern": "the LATER record is an expression of concern about the EARLIER article"}
# ilişki türüne göre denetim ölçütleri (istemde öğenin altında; arayüzde ai-judge.js > REL_CRITERIA aynı metin)
REL_CHECKS = {"preprint": "Check: the EARLIER record is a preprint (preprint server or preprint type) and the LATER one a "
                          "journal / conference publication; same research question, design, population and setting, "
                          "similar sample size and main results; the LATER one is not older than the EARLIER one. "
                          "A different study by the same group, or a protocol vs its results paper, is dismiss.",
              "version": "Check: same study and same main content (research question, data, results); only the "
                         "version, edition or venue differs.",
              "correction": "Check: the LATER record is a notice (title like 'Correction', 'Erratum', 'Corrigendum', "
                            "or it quotes the EARLIER title), usually in the same journal, published after the EARLIER "
                            "article. A full article is not a correction notice.",
              "retraction": "Check: the LATER record is a retraction notice (title like 'Retraction', 'Retracted', "
                            "'Withdrawal', or it quotes the EARLIER title) for exactly this EARLIER article.",
              "concern": "Check: the LATER record is an expression of concern / editorial notice that names exactly "
                         "this EARLIER article."}
LANG_RE = re.compile(r"^[a-z]{2,3}$")


def _clip(s, n: int) -> str:
    s = re.sub(r"\s+", " ", str(s or "")).strip()
    return s if len(s) <= n else s[:n].rsplit(" ", 1)[0] + " …"


def _rec(x: dict, n: int) -> str:
    """Kayıt özeti (istem için): başlık, yıl, dergi, tür, ilk yazarlar, DOI, özet."""
    authors = "; ".join(str(x.get("authors") or "").split("; ")[:4])
    meta = " · ".join(str(v) for v in (x.get("year"), x.get("container"), x.get("type_label"),
                                       "preprint" if x.get("is_preprint") else None) if v)
    # cilt / sayı / sayfa ve PMID / PMCID (mükerrer kararında güçlü kanıt; yoksa satır yazılmaz)
    loc = " · ".join(f"{k} {x[f]}" for k, f in (("vol.", "volume"), ("no.", "issue"), ("pp.", "pages")) if x.get(f))
    ids = " · ".join(f"{k}: {x[f]}" for k, f in (("DOI", "doi"), ("PMID", "pmid"), ("PMCID", "pmcid")) if x.get(f))
    return (f"Title: {_clip(x.get('title'), 400)}\n"
            + (f"Source: {meta}\n" if meta else "")
            + (f"Issue: {loc}\n" if loc else "")
            + (f"Authors: {_clip(authors, 200)}\n" if authors else "")
            + (f"{ids}\n" if ids else "")
            + (f"Database: {x['source']}\n" if x.get("source") else "")
            + (f"Abstract: {_clip(x.get('abstract'), n)}" if x.get("abstract") else "Abstract: (none)"))


SYSTEM = {
    # başlığın ve özetin dili ayrı ayrı (kurallar ikisine ayrı bakar)
    "lang": "You identify the language of a bibliographic record's TITLE and, separately, of its ABSTRACT. Answer each "
            "with an ISO 639-1 code (en, tr, de, fr, es, pt, it, ru, zh, ja, id, ...). Judge only the text you see (a "
            "title in brackets may be a translation; still answer the language it is written in). Use \"und\" when the "
            "text is too short or ambiguous (only names, numbers, a gene symbol); use null for the abstract when there "
            "is no abstract.",
    "relation": "You verify suggested links between two bibliographic records found by title similarity. For each pair "
                "decide confirm (the stated relation is true) or dismiss (different works, or the relation is wrong). "
                "Two different studies on the same topic must be dismissed. Judge mainly by the study itself (research "
                "question, design, population, setting, sample size, methods, results). Author lists often change "
                "between a preprint and its publication (authors added or removed, different order, initials, names "
                "written in Chinese characters vs pinyin): do not dismiss for author differences alone, and a changed "
                "title is normal. For each pair apply the 'Check' line given for that relation type; for correction, "
                "retraction and concern notices the notice itself is short and has no study design: judge whether it "
                "refers to exactly this EARLIER article. Confirm only with clear evidence.",
    "pubtype": "You classify the publication FORMAT of bibliographic records whose databases only say 'journal "
               "article' or 'other'. Choose one format key for each record from this list:\n"
               + "\n".join(f"- {k}: {PUBTYPE_DEFS[k]}" for k in PUBTYPE_FORMATS)
               + "\nJudge by the title, journal, pages and the abstract. A record with a structured or substantive "
                 "abstract reporting a study or a review is journal_article. Titles like 'Editorial', 'Letter', "
                 "'Reply', 'In response to', 'Comment on', 'Correction', 'Erratum', 'Retraction', 'Abstracts of the "
                 "... meeting' are strong evidence. Very short items (1–2 pages) without an abstract are often "
                 "editorial, letter or comment. Use unsure when the evidence is not enough; do not guess "
                 "journal_article just because it is the most common.",
    "dup": "You judge whether two bibliographic records describe the SAME publication (duplicate records of one article "
           "from different databases) or DIFFERENT publications. Different: a preprint vs its published version, a "
           "conference abstract vs the full article, an erratum vs the article, a translation, parts of a series, "
           "different studies with similar titles, a different year and journal without other evidence. Minor "
           "differences in title punctuation, author name spelling or script (initials, Chinese characters vs pinyin), "
           "missing fields or a one-year difference (online vs print) do not make them different.",
}
_CODE = {"type": ["string", "null"], "maxLength": 8, "description": "ISO 639-1 code"}
_RATIONALE = {"type": ["string", "null"], "maxLength": 400, "description": "max 25 words"}
ITEMS = {
    "lang": {"type": "object", "properties": {
        "title": {**_CODE, "type": "string"}, "abstract": {**_CODE, "description": "ISO 639-1 code or null"},
        "confidence": ai_layer.CONFIDENCE,
        "note": {"type": ["string", "null"], "maxLength": 200, "description": "max 12 words, only if useful"}},
        "required": ["title"]},
    "relation": {"type": "object", "properties": {"decision": {"type": "string", "enum": ["confirm", "dismiss"]},
                                                  "confidence": ai_layer.CONFIDENCE, "rationale": _RATIONALE},
                 "required": ["decision"]},
    "dup": {"type": "object", "properties": {"decision": {"type": "string", "enum": ["same", "different"]},
                                             "confidence": ai_layer.CONFIDENCE, "rationale": _RATIONALE},
            "required": ["decision"]},
    "pubtype": {"type": "object", "properties": {"decision": {"type": "string", "enum": [*PUBTYPE_FORMATS, "unsure"]},
                                                 "confidence": ai_layer.CONFIDENCE, "rationale": _RATIONALE},
                "required": ["decision"]},
}
LEAD = {"lang": "Judge these {n} record(s):", "relation": "Judge these {n} suggested relation(s):",
        "dup": "Judge these {n} record pair(s):", "pubtype": "Classify these {n} record(s):"}


def spec(kind: str) -> ai_layer.Spec:
    return ai_layer.Spec(task=ROUTE_TASK[kind], version=prompt_version(kind), system=SYSTEM[kind], item=ITEMS[kind],
                         item_tokens=ITEM_TOKENS[kind], lead=LEAD[kind], decision="title" if kind == "lang" else "decision",
                         unsure=("und",) if kind == "lang" else ("unsure",) if kind == "pubtype" else (), agree=("title", "abstract") if kind == "lang" else ())


ROUTE_TASK = {"lang": "lang", "relation": "relations", "dup": "duplicates", "pubtype": "pubtype"}   # görev yönlendirme anahtarı (ai.TASKS)


def per_item(kind: str, budget: int, batch: int) -> int:
    """Öğe başına özet uzunluğu: bütçe görevin parti büyüklüğüne bölünür (son parti kısa olsa da aynı metin: önbellek)."""
    return max(150, min(ABSTRACT[kind], budget // max(1, batch) // (1 if kind in ("lang", "pubtype") else 2) - 250))


def item_text(kind: str, x: dict, per: int) -> str:
    """İstemde bir öğe: lang {title, abstract}; relation {kind, score, earlier, later}; dup {a, b}."""
    if kind == "lang":   # ipucu (kaynak / fastText) verilmez: karar bağımsız olsun, sonra karşılaştırılır
        return f"Title: {_clip(x.get('title'), 300)}" + (f"\nAbstract: {_clip(x.get('abstract'), per)}" if x.get("abstract") else "")
    if kind == "pubtype":   # kaynakların bildirdiği türler ipucu olarak verilir (hepsi "dergi makalesi / diğer")
        loc = " · ".join(f"{k} {x[f]}" for k, f in (("vol.", "volume"), ("no.", "issue"), ("pp.", "pages")) if x.get(f))
        return (f"Title: {_clip(x.get('title'), 400)}\n"
                + (f"Journal: {_clip(x.get('container'), 150)}\n" if x.get("container") else "")
                + (f"Year: {x['year']}\n" if x.get("year") else "")
                + (f"Issue: {loc}\n" if loc else "")
                + (f"Database types: {_clip(x.get('source_types'), 200)}\n" if x.get("source_types") else "")
                + (f"Abstract: {_clip(x.get('abstract'), per)}" if x.get("abstract") else "Abstract: (none)"))
    if kind == "relation":
        sim = f"Title similarity: {x['score']:.2f}\n" if isinstance(x.get("score"), (int, float)) else ""
        return (f"Suggested relation: {REL_KINDS.get(x['kind'], x['kind'])}.\n"
                + (f"{REL_CHECKS[x['kind']]}\n" if x.get("kind") in REL_CHECKS else "") + sim
                + f"EARLIER record:\n{_rec(x['earlier'], per)}\nLATER record:\n{_rec(x['later'], per)}")
    return f"Record A:\n{_rec(x['a'], per)}\nRecord B:\n{_rec(x['b'], per)}"


def ask_item(kind: str, x: dict, per: int) -> dict:
    """ai_layer öğesi: kimlik, metin, alıntı doğrulama kaynakları."""
    return {"id": x["id"], "text": item_text(kind, x, per)}


def normalize(kind: str, g: dict | None) -> dict | None:
    """Doğrulanmış sonuç → öneri alanları {decision, value, confidence, rationale (+ dilde title, abstract)}.
    lang: geçerli dil kodu yoksa None; karar = özetin dili (yoksa başlığın)."""
    if not g:
        return None
    if kind == "pubtype":   # value: eserin türü olarak yazılacak ad (FORMATS)
        fmt = pubtypes.FORMATS.get(g["decision"])
        return {"decision": g["decision"] if fmt else "unsure", "value": fmt[0] if fmt else None,
                "confidence": g.get("confidence"), "rationale": g.get("rationale") or ""}
    if kind != "lang":
        return {"decision": g["decision"], "value": None, "confidence": g.get("confidence"), "rationale": g.get("rationale") or ""}
    norm = lambda v: (lambda c: c if LANG_RE.match(c) else None)(str(v or "").strip().lower()) if v else None
    title, abstract = norm(g.get("title")), norm(g.get("abstract"))
    if not title and not abstract:
        return None
    code = abstract if abstract and abstract != "und" else (title or "und")
    return {"decision": code, "value": code, "title": title or "und", "abstract": abstract,
            "confidence": g.get("confidence"), "rationale": g.get("note") or ""}


# --- sonuçların değerlendirilmesi (2.6.11, kullanıcının kuralları) ---------------------------------------------------
# Yalnızca İngilizce desteklenir. Kaynağın bildirdiği dil varsa karar kaynağa göredir (otomatik elemede, onaysız);
# yapay zekâya yalnızca kaynakta dili olmayan kayıtlar sorulur. Yapay zekâ başlığın ve özetin dilini ayrı söyler:
#   başlık İngilizce değil → dışlama önerisi; başlık İngilizce, özet İngilizce değil → dışlama önerisi;
#   başlık ve özet (varsa) İngilizce → tutma önerisi. fastText'in kararı ayrı sınıfla gösterilir (uyuşuyor / farklı).
# Her sınıfı kullanıcı onaylar (önerilen eylemle ya da tersine çevirerek).
SUPPORTED = ("en",)
LANG_CATS = {
    "ex_title_ft": "Dışla önerisi: başlık İngilizce değil, fastText de İngilizce dışı diyor",
    "ex_title": "Dışla önerisi: başlık İngilizce değil, fastText İngilizce diyor ya da tespit edemedi",
    "ex_abs_ft": "Dışla önerisi: başlık İngilizce, özet İngilizce değil; fastText de İngilizce dışı diyor",
    "ex_abs": "Dışla önerisi: başlık İngilizce, özet İngilizce değil; fastText İngilizce diyor ya da tespit edemedi",
    "keep_ft": "Tut önerisi: başlık ve özet İngilizce, fastText uyuşuyor",
    "keep_ft_und": "Tut önerisi: başlık ve özet İngilizce, fastText tespit edemedi",
    "keep_ft_differs": "Tut önerisi: başlık ve özet İngilizce, fastText başka dil diyor",
    "undecided": "Karar sizin: yapay zekâ dili belirleyemedi",
}
LANG_ACTION = {c: ("exclude" if c.startswith("ex_") else "keep") for c in LANG_CATS if c != "undecided"}   # undecided: review
APPLICABLE_CATS = tuple(LANG_ACTION)   # her sınıf kullanıcı onayıyla toplu uygulanabilir
RULE_VERSION = "3"   # sınıflama kuralı değişince mevcut öneriler kayıtlı alanlardan yeniden sınıflanır (reclassify)


def reclassify(data: dict, value: str | None) -> tuple[str, dict]:
    """Kayıtlı alanlardan (ft, src, ai_title, ai_abs) sınıf / eylem yeniden hesaplanır: (karar, veri)."""
    cat = lang_rule(data.get("src"), data.get("ft"), data.get("ai_title"), data.get("ai_abs"))
    action = LANG_ACTION.get(cat, "review")
    return action, {**data, "cat": cat, "action": action, "rule_v": RULE_VERSION}
BASIS = {"title_only": "Yalnızca başlıktan", "title_abstract": "Başlık ve özetten"}
ABSTRACT_MIN = 80   # bundan kısa özet karar dayanağı sayılmaz


def has_abstract(x: dict | None) -> bool:
    return len(re.sub(r"\s+", " ", str((x or {}).get("abstract") or "")).strip()) >= ABSTRACT_MIN


def basis(kind: str, item: dict) -> str:
    """Karar dayanağı: dilde kaydın özeti; ilişki / mükerrerde iki kaydın da özeti varsa başlık ve özet."""
    if kind in ("lang", "pubtype"):
        ok = has_abstract(item)
    elif kind == "relation":
        ok = has_abstract(item.get("earlier")) and has_abstract(item.get("later"))
    else:
        ok = has_abstract(item.get("a")) and has_abstract(item.get("b"))
    return "title_abstract" if ok else "title_only"


def lang_rule(src: str | None, ft: str | None, ai_title: str | None, ai_abs: str | None) -> str:
    """Kullanıcının kuralları → sınıf (LANG_CATS). src (kaynağın dili) yapay zekâ kararını etkilemez: kaynakta
    dili olan kayıt yapay zekâya sorulmaz."""
    ft = None if ft in (None, "", "und") else ft
    t = None if ai_title in (None, "", "und") else ai_title
    a = None if ai_abs in (None, "", "und") else ai_abs
    if not t and not a:
        return "undecided"
    if t and t not in SUPPORTED:
        return "ex_title_ft" if ft and ft not in SUPPORTED else "ex_title"
    if a and a not in SUPPORTED:
        return "ex_abs_ft" if ft and ft not in SUPPORTED else "ex_abs"
    if not ft:
        return "keep_ft_und"
    return "keep_ft" if ft in SUPPORTED else "keep_ft_differs"


def finalize(kind: str, item: dict, raw: dict | None) -> dict:
    """Modelin doğrulanmış yanıtı (ai_layer sonucu ya da None) → yazılacak öneri: decision, value, confidence,
    rationale, data (cat, basis, band, tier, ikinci hakem; dilde ft / src). Kararsız ve belirlenemeyen öneriler toplu
    uygulanmaz."""
    b = basis(kind, item)
    g = normalize(kind, raw)
    layer = {k: raw[k] for k in ("band", "tier", "disagree", "second", "lower") if raw and raw.get(k) is not None}
    if not g:
        return {"decision": "review" if kind == "lang" else "unsure", "value": None, "confidence": None,
                "rationale": "No valid answer from the model; decide manually.",
                "data": {"cat": "undecided", "basis": b, **({"action": "review", "ft": item.get("detected"),
                                                             "src": item.get("declared")} if kind == "lang" else {})}}
    if kind != "lang":
        return {**g, "data": {"cat": g["decision"], "basis": b, **layer}}
    ft, src = item.get("detected"), item.get("declared")
    t, a = g.get("title"), g.get("abstract")
    cat = lang_rule(src, ft, t, a)
    action = LANG_ACTION.get(cat, "review")
    # önerilen dil: dışlamada İngilizce olmayan (başlık, yoksa özet), tutmada İngilizce
    other = next((c for c in (t, a) if c and c != "und" and c not in SUPPORTED), None)
    value = other or ("en" if action == "keep" else (g["value"] if g["value"] != "und" else None))
    data = {"cat": cat, "action": action, "basis": b, "ft": ft, "src": src, "ai_title": t, "ai_abs": a, "rule_v": RULE_VERSION, **layer}
    return {**{k: v for k, v in g.items() if k not in ("title", "abstract")}, "decision": action, "value": value, "data": data}
