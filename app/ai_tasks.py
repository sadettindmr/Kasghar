"""Araştırma sihirbazının yapay zekâ görevleri: yönergeler, öğe metinleri ve sonuç şemaları (ai_layer.Spec). Saf
modül: veritabanı ve ağ yok (istek, şema doğrulaması, alıntı denetimi ve önbellek ai_layer'da). Kurallar:

- Yapay zekâ karar vermez, önerir: tarama önerileri ayrı tabloda (research_ai_suggestions) durur; kullanıcı tek tek ya
  da toplu "uygula" deyince kendi kararı olarak (by_user, notta model adı) research_decisions'a yazılır.
- Başlık-özet taramasında duyarlılık önceliklidir (dahil edilmesi gerekeni kaçırmamak): emin olunmayan eser "maybe";
  4.1.1'den beri dışlama önerisi başlıktan / özetten birebir alıntı ister, alıntı doğrulanmazsa öneri "maybe" olur.
- Her öneri hangi sağlayıcı, model ve istem sürümüyle üretildiğini saklar (yöntem bölümü ve tekrarlanabilirlik).
- Metinler (protokol, başlık, özet) İngilizcedir; istemler İngilizce, yanıt JSON.
"""

from __future__ import annotations

import re

import ai
import ai_layer

PROMPT_VERSION = "4.1.1"   # ortak katman: şemalı yanıt, dışlamada doğrulanmış alıntı
SCREEN_DECISIONS = ("include", "maybe", "exclude")
SCREEN_MAX_TOKENS = 220          # eser başına yanıt payı
KEYWORDS_MAX_TOKENS = 1200
ABSTRACT_MAX = 6000              # eser başına özet (karakter); bağlam küçükse daha da kısaltılır


def _clip(s: str | None, n: int) -> str:
    s = re.sub(r"\s+", " ", s or "").strip()
    return s if len(s) <= n else s[:n].rsplit(" ", 1)[0] + " …"


# --- e. anahtar kelime ve arama sorgusu önerisi -------------------------------------------------------------------

KEYWORDS_SYSTEM = (
    "You are an expert medical librarian who builds systematic review search strategies. "
    "Return only JSON, no prose.")


def keywords_prompt(topic: dict, question: dict, existing: list[dict] | None = None, limit: int = 1000) -> str:
    """b. (konu, başlık, amaç) ve c. (soru, PICOTS, ölçütler) adımlarından kavram grupları istemi."""
    lines = [f"Topic: {topic.get('topic') or ''}", f"Working title: {topic.get('title') or ''}"]
    if topic.get("aim"):
        lines.append(f"Aim: {topic['aim']}")
    if question.get("question"):
        lines.append(f"Research question: {question['question']}")
    for k in ("population", "intervention", "comparison", "outcome", "time", "setting"):
        if question.get(k):
            lines.append(f"{k.capitalize()}: {question[k]}")
    for k in ("inclusion", "exclusion"):
        crit = [x for x in question.get(k) or [] if x]
        if crit:
            lines.append(f"{k.capitalize()} criteria: " + "; ".join(crit))
    if existing:
        cur = [f"{g.get('concept')}: {', '.join(x for x in g.get('terms') or [] if x)}" for g in existing if any(g.get("terms") or [])]
        if cur:
            lines.append("Current draft (improve and complete it): " + " | ".join(cur))
    return (
        "\n".join(lines) + "\n\n"
        "Build the concept groups of a sensitive bibliographic search for this review. Rules:\n"
        "- 2 to 5 concept groups (usually population/condition, intervention/exposure, and only if essential the "
        "outcome); groups are combined with AND, terms inside a group with OR.\n"
        "- Each group: 4 to 15 English free-text terms: synonyms, abbreviations, spelling variants, narrower "
        "terms; use * truncation where useful (e.g. predict*); multi-word terms without quotes.\n"
        "- Do not add study-design or date filters; do not repeat a term in two groups.\n"
        f"- The whole query (groups joined with AND, terms with OR, multi-word terms quoted) must stay under {limit} "
        "characters: prefer distinctive terms and * truncation over listing every variant.\n"
        "- Also give relevant MeSH headings per group (may be empty) and one short sentence of advice.")


_TERMS = {"type": "array", "items": {"type": "string", "maxLength": 120}}
KEYWORDS_SCHEMA = {"type": "object", "properties": {
    "groups": {"type": "array", "maxItems": 12, "items": {"type": "object", "properties": {
        "concept": {"type": "string", "maxLength": 120}, "terms": {**_TERMS, "maxItems": 40},
        "mesh": {**_TERMS, "maxItems": 20}}, "required": ["terms"]}},
    "advice": {"type": ["string", "null"], "maxLength": 600}}, "required": ["groups"]}


def keywords_system() -> str:
    return f"{KEYWORDS_SYSTEM}\n{ai_layer.answer_line(KEYWORDS_SCHEMA)}"


def parse_keywords(text: str) -> dict:
    """Şemalı yanıt → {groups: [{concept, terms, mesh}], advice}; terimler tekilleştirilir."""
    d = ai_layer.validate(KEYWORDS_SCHEMA, ai_layer.loads(text))
    out = []
    for g in d["groups"]:
        terms, seen = [], set()
        for x in g.get("terms") or []:
            x = _clip(str(x).strip().strip('"'), 120)
            if x and x.lower() not in seen:
                seen.add(x.lower())
                terms.append(x)
        if terms:
            out.append({"concept": g.get("concept") or "", "terms": terms, "mesh": [m for m in g.get("mesh") or [] if m]})
    if not out:
        raise ai.AIError("Model kavram grubu önermedi; konu ve araştırma sorusunu doldurup yeniden deneyin.")
    return {"groups": out, "advice": d.get("advice") or ""}


# --- p. başlık-özet taramasında karar önerisi -----------------------------------------------------------------------

# çalışma türü kodları (pubtypes.DESIGNS anahtarları) ve İngilizce adları (istem için)
DESIGN_EN = {"narrative_review": "narrative review", "systematic_review": "systematic review", "meta_analysis": "meta-analysis",
             "scoping_review": "scoping review", "rct": "randomised controlled trial",
             "clinical_trial": "non-randomised / unspecified clinical trial", "cohort": "cohort study",
             "case_control": "case-control study", "cross_sectional": "cross-sectional study",
             "observational": "other observational study", "case_report": "case report / case series",
             "diagnostic": "diagnostic accuracy study", "prognostic": "prognostic / prediction model study",
             "experimental": "experimental / laboratory study", "qualitative": "qualitative study"}


def screen_system(proto: dict, topic: dict, reasons: dict[str, str]) -> str:
    """Protokol (soru, PICOTS, ölçütler) ve geçerli dışlama nedenleriyle yönerge."""
    lines = ["You screen titles and abstracts for a systematic review. Judge each record ONLY against the protocol.",
             f"Review topic: {topic.get('title') or topic.get('topic') or ''}"]
    if proto.get("question"):
        lines.append(f"Research question: {proto['question']}")
    for k in ("population", "intervention", "comparison", "outcome", "time", "setting"):
        if proto.get(k):
            lines.append(f"{k.capitalize()}: {proto[k]}")
    for k in ("inclusion", "exclusion"):
        crit = [x for x in proto.get(k) or [] if x]
        if crit:
            lines.append(f"{k.capitalize()} criteria:\n" + "\n".join(f"- {x}" for x in crit))
    lines.append(
        "Decisions: include (clearly meets the criteria), maybe (relevant but the abstract is missing, unclear or "
        "insufficient — the full text will decide), exclude (clearly fails at least one criterion). Sensitivity "
        "matters more than precision: when in doubt answer maybe, never exclude on missing information.")
    lines.append("Exclusion reason codes: " + "; ".join(f"{k} = {v}" for k, v in reasons.items()))
    # çalışma türü (tasarım) de sınıflanır; protokolün tasarım ölçütleri ve kod listesi
    lines.append("Also classify the study design from the title and abstract with one code (or null if unclear): "
                 + "; ".join(f"{k} = {v}" for k, v in DESIGN_EN.items()) + ".")
    inc = [DESIGN_EN.get(x, x) for x in proto.get("designs_include") or []]
    exc = [DESIGN_EN.get(x, x) for x in proto.get("designs_exclude") or []]
    if inc:
        lines.append("Eligible study designs: " + ", ".join(inc) + " (others: exclude with reason design, unless unclear → maybe).")
    if exc:
        lines.append("Ineligible study designs: " + ", ".join(exc) + " (exclude with reason design when clearly one of these).")
    lines.append("For exclude, quote in \"quote\" the exact words of the title or abstract that show the criterion "
                 "is not met (copied verbatim); an exclusion without a verbatim quote is treated as maybe.")
    return "\n".join(lines)


def screen_item(reasons: dict[str, str]) -> dict:
    return {"type": "object", "properties": {
        "decision": {"type": "string", "enum": list(SCREEN_DECISIONS)},
        "reason": {"type": ["string", "null"], "enum": [*reasons, None], "x-default": "other",
                   "description": "code, only for exclude"},
        "quote": {"type": ["string", "null"], "maxLength": 300, "description": "verbatim words, only for exclude"},
        "design": {"type": ["string", "null"], "enum": [*DESIGN_EN, None], "x-default": None},
        "confidence": ai_layer.CONFIDENCE,
        "rationale": {"type": ["string", "null"], "maxLength": 400, "description": "max 25 words"}},
        "required": ["decision"]}


def screen_spec(proto: dict, topic: dict, reasons: dict[str, str], task: str = "ta_screen") -> ai_layer.Spec:
    return ai_layer.Spec(task=task, version=PROMPT_VERSION, system=screen_system(proto, topic, reasons),
                         item=screen_item(reasons), item_tokens=SCREEN_MAX_TOKENS, lead="Screen these {n} record(s):",
                         unsure=("maybe",), quote_rule=("decision", ("exclude",), "maybe"))


def screen_per(budget: int, batch: int) -> int:
    """Eser başına özet uzunluğu (parti büyüklüğüne göre sabit: önbellek anahtarı son partide de aynı kalır)."""
    return max(600, min(ABSTRACT_MAX, budget // max(1, batch) - 300))


def screen_item_ask(x: dict, per: int) -> dict:
    """Eser (id, title, abstract, year, container, type_label, keywords) → ai_layer öğesi; alıntı başlıkta, özette
    ya da anahtar kelimelerde aranır."""
    meta = " · ".join(str(v) for v in (x.get("year"), x.get("container"), x.get("type_label")) if v)
    text = (f"Title: {_clip(x.get('title'), 500)}\n" + (f"Source: {meta}\n" if meta else "")
            + (f"Keywords: {_clip(x.get('keywords'), 300)}\n" if x.get("keywords") else "")
            + f"Abstract: {_clip(x.get('abstract'), per) or '(no abstract)'}")
    return {"id": x["id"], "text": text, "sources": [x.get("title"), x.get("abstract"), x.get("keywords")]}


NO_ANSWER = {"decision": "maybe", "reason": None, "confidence": None, "design": None,
             "rationale": "No valid answer from the model; screen manually."}


def finalize_screen(g: dict | None) -> tuple[dict, dict]:
    """Katman sonucu → (öneri sütunları, data). Yanıtsız eser "maybe" (yeniden sorulup takılmasın); dışlama
    dışındaki kararlarda neden yok."""
    if not g:
        return dict(NO_ANSWER), {}
    out = {"decision": g["decision"], "reason": (g.get("reason") or "other") if g["decision"] == "exclude" else None,
           "confidence": g.get("confidence"), "rationale": g.get("rationale") or "", "design": g.get("design")}
    if g.get("downgraded"):
        out["rationale"] = ("Exclusion suggested without a verifiable quote; kept as maybe. " + out["rationale"]).strip()
    data = {k: g[k] for k in ("quote", "quote_ok", "downgraded", "band", "tier", "disagree", "second", "lower")
            if g.get(k) is not None}
    return out, data


def screen_reasons(base: dict[str, str], exclusion: list[str]) -> dict[str, str]:
    """Modelin seçebileceği dışlama nedenleri: hazır nedenler (İngilizce kod) + protokoldeki hariç tutma ölçütleri
    (crit:<ölçüt>), arayüzdeki seçeneklerle aynı anahtarlar."""
    names = {"off_topic": "off topic", "population": "population not eligible", "intervention": "intervention / exposure not eligible",
             "outcome": "outcome not eligible", "design": "study design not eligible", "publication": "publication type not eligible",
             "other": "other"}
    out = {k: names.get(k, k) for k in base}
    for c in exclusion or []:
        if c:
            out[f"crit:{c}"] = c
    return out


# --- 4.2.3 s. tam metin taraması: ölçüt başına karar önerisi (v4 tasarımı §7.2, §7.3) ----------------------------------
# Tam metnin ilgili bölümleri (ft_passages; gömme modeliyle seçilir) ve özet, protokolün her ölçütü için ayrı yargı:
# yes (açıkça karşılıyor) / no (açıkça karşılamıyor) / unclear, yes / no için seçilen bölümlerden birebir alıntıyla.
# Son öneriyi kod verir (asimetrik): doğrulanmış bir "no" varsa exclude (nedeni o ölçüt), hepsi "yes" ise include,
# diğer durumlarda maybe (kullanıcı karar verir). Alıntısı doğrulanmayan yargı unclear sayılır (ai_layer.apply_quotes).
FT_PROMPT_VERSION = "4.2.3"
FT_ITEM_TOKENS = 900             # ölçüt başına alıntılı yanıt payı
FT_TEXT_MAX = 24000              # isteme giren tam metin bölümleri (karakter; bağlam küçükse daha az)
FT_CRIT_MAX = 4                  # protokoldeki dahil etme / hariç tutma ölçütlerinden istem giren (her biri)
FT_EN = {"population": "Population", "intervention": "Intervention / exposure", "comparison": "Comparison",
         "outcome": "Outcome"}


def ft_criteria(proto: dict) -> list[dict]:
    """Tam metinde sorulacak ölçütler [{key, label, text, reason}]: dolu PICOS öğeleri, tasarım ölçütü varsa çalışma
    tasarımı, protokolün hariç tutma (yes = bu ölçüte girmiyor) ve dahil etme ölçütleri. reason: "no" yargısının
    s. adımındaki dışlama nedeni."""
    out = []
    for k, en in FT_EN.items():
        v = proto.get(k)
        if isinstance(v, str) and v.strip():
            out.append({"key": k, "label": en, "text": f"{en}: {v.strip()}", "reason": k})
    inc = [DESIGN_EN.get(x, x) for x in proto.get("designs_include") or []]
    exc = [DESIGN_EN.get(x, x) for x in proto.get("designs_exclude") or []]
    if inc or exc:
        txt = "Study design" + (": eligible " + ", ".join(inc) if inc else "") + ("; ineligible " + ", ".join(exc) if exc else "")
        out.append({"key": "design", "label": "Study design", "text": txt, "reason": "design"})
    for i, c in enumerate([x for x in proto.get("exclusion") or [] if x][:FT_CRIT_MAX]):
        out.append({"key": f"ex{i + 1}", "label": f"Not excluded by: {c}", "text": c, "reason": f"crit:{c}"})
    for i, c in enumerate([x for x in proto.get("inclusion") or [] if x][:FT_CRIT_MAX]):
        out.append({"key": f"in{i + 1}", "label": f"Meets: {c}", "text": c, "reason": "other"})
    return out


def ft_system(proto: dict, topic: dict, crits: list[dict]) -> str:
    lines = ["You assess the FULL TEXT of a study for eligibility in a systematic review. You get the title, the "
             "abstract and excerpts of the full text selected for the criteria (not the whole paper).",
             f"Review topic: {topic.get('title') or topic.get('topic') or ''}"]
    if proto.get("question"):
        lines.append(f"Research question: {proto['question']}")
    lines.append("Judge each criterion separately (key = criterion):")
    for c in crits:
        lines.append(f"- {c['key']}: {c['label'] if c['key'].startswith(('ex', 'in')) else c['text']}")
    lines.append(
        "verdict: yes = the text clearly shows the study meets it; no = the text clearly shows it does not; unclear = "
        "not reported in the given text or ambiguous. Missing information is unclear, never no. For ex* keys yes means "
        "the study does NOT fall under that exclusion criterion. For yes and no, copy in \"quote\" the exact words "
        "(verbatim, at most 40 words) from the title, abstract or excerpts that show it; a verdict without a verifiable "
        "quote is treated as unclear.")
    lines.append("decision: include (all criteria yes), exclude (at least one criterion clearly no), maybe (otherwise). "
                 "Also classify the study design with one code (or null): "
                 + "; ".join(f"{k} = {v}" for k, v in DESIGN_EN.items()) + ".")
    return "\n".join(lines)


def ft_spec(proto: dict, topic: dict, crits: list[dict]) -> ai_layer.Spec:
    keys = [c["key"] for c in crits]
    item = ai_layer.criteria_item(keys, {
        "decision": {"type": "string", "enum": list(SCREEN_DECISIONS)},
        "design": {"type": ["string", "null"], "enum": [*DESIGN_EN, None], "x-default": None},
        "rationale": {"type": ["string", "null"], "maxLength": 400, "description": "max 30 words"}})
    item["required"] = ["criteria", "decision"]
    return ai_layer.Spec(task="ft_screen", version=FT_PROMPT_VERSION, system=ft_system(proto, topic, crits), item=item,
                         item_tokens=FT_ITEM_TOKENS, lead="Assess this study:", unsure=("maybe",))


def ft_item_ask(x: dict, passages: list[str]) -> dict:
    """Eser (id, title, abstract, year, container, type_label) ve seçilen tam metin bölümleri → ai_layer öğesi;
    alıntı başlıkta, özette ya da bölümlerde aranır."""
    meta = " · ".join(str(v) for v in (x.get("year"), x.get("container"), x.get("type_label")) if v)
    body = "\n".join(f"[{i + 1}] {p}" for i, p in enumerate(passages)) if passages else "(no full text available)"
    text = (f"Title: {_clip(x.get('title'), 500)}\n" + (f"Source: {meta}\n" if meta else "")
            + f"Abstract: {_clip(x.get('abstract'), 2500) or '(no abstract)'}\nFull-text excerpts:\n{body}")
    return {"id": x["id"], "text": text, "sources": [x.get("title"), x.get("abstract"), *passages]}


def finalize_ft(g: dict | None, crits: list[dict]) -> tuple[dict, dict]:
    """Katman sonucu → (öneri sütunları, data). Kararı ölçüt yargılarından kod verir; modelin kendi kararı
    data.model_decision'da kalır."""
    if not g:
        return dict(NO_ANSWER), {}
    cr = g.get("criteria") or {}
    no = [c for c in crits if (cr.get(c["key"]) or {}).get("verdict") == "no"]
    if no:
        decision, reason = "exclude", no[0]["reason"]
    elif crits and all((cr.get(c["key"]) or {}).get("verdict") == "yes" for c in crits):
        decision, reason = "include", None
    else:
        decision, reason = "maybe", None
    out = {"decision": decision, "reason": reason, "confidence": g.get("confidence"),
           "rationale": g.get("rationale") or "", "design": g.get("design")}
    data = {"criteria": {c["key"]: {"label": c["label"], "text": c["text"], **{k: v for k, v in (cr.get(c["key"]) or {}).items()
                                                            if k in ("verdict", "quote", "quote_ok")}} for c in crits},
            "model_decision": g.get("decision")}
    if no:
        data["quote"], data["quote_ok"] = (cr.get(no[0]["key"]) or {}).get("quote"), True
    data |= {k: g[k] for k in ("band", "tier", "disagree", "second", "lower") if g.get(k) is not None}
    return out, data


# --- 4.3.2 n. konu benzerliği: eşik bandında ölçüt başına karar önerisi (v4 tasarımı B9, §7.2 K2) -------------------------
# Eşiğe yakın eserlerin başlığı ve özeti (yalnızca başlık olabilir) için PICOS öğeleri ve çalışma tipi ayrı ayrı sorulur:
# yes / no / unclear, yes / no için birebir alıntıyla. Son öneriyi kod verir (asimetrik): doğrulanmış "no" bir PICOS
# öğesindeyse exclude (sim_ai_topic: Konu uygun değil), yalnızca çalışma tipindeyse exclude (sim_ai_design: Çalışma tipi
# uygun değil); hepsi yes ise include; diğer durumlarda maybe (eser havuzda kalır). Eksik bilgi hiçbir zaman "no" değildir.
SIM_PROMPT_VERSION = "4.3.2"
SIM_ITEM_TOKENS = 520


def sim_criteria(proto: dict) -> list[dict]:
    """Eşik bandında sorulan ölçütler: dolu PICOS öğeleri ve (protokolde tasarım ölçütü varsa) çalışma tipi."""
    return [c for c in ft_criteria(proto) if c["key"] in FT_EN or c["key"] == "design"]


def sim_system(proto: dict, topic: dict, crits: list[dict]) -> str:
    lines = ["You check whether a record is on topic for a systematic review, using ONLY its title and abstract (the "
             "abstract may be missing). It scored close to the relevance threshold of a similarity filter.",
             f"Review topic: {topic.get('title') or topic.get('topic') or ''}"]
    if proto.get("question"):
        lines.append(f"Research question: {proto['question']}")
    lines.append("Judge each criterion separately (key = criterion):")
    lines += [f"- {c['key']}: {c['text']}" for c in crits]
    lines.append(
        "verdict: yes = the title or abstract clearly shows the study meets it; no = they clearly show it does not "
        "(e.g. another population, another condition, an animal or laboratory study when humans are required); "
        "unclear = not reported or ambiguous. Missing information is unclear, never no. For yes and no, copy in "
        "\"quote\" the exact words (verbatim, at most 30 words) from the title or abstract; a verdict without a verifiable "
        "quote is treated as unclear.")
    lines.append("decision: include (all criteria yes), exclude (at least one criterion clearly no), maybe (otherwise).")
    return "\n".join(lines)


def sim_spec(proto: dict, topic: dict, crits: list[dict]) -> ai_layer.Spec:
    item = ai_layer.criteria_item([c["key"] for c in crits], {
        "decision": {"type": "string", "enum": list(SCREEN_DECISIONS)},
        "rationale": {"type": ["string", "null"], "maxLength": 300, "description": "max 25 words"}})
    item["required"] = ["criteria", "decision"]
    return ai_layer.Spec(task="sim_judge", version=SIM_PROMPT_VERSION, system=sim_system(proto, topic, crits), item=item,
                         item_tokens=SIM_ITEM_TOKENS, lead="Check this record:", unsure=("maybe",))


def finalize_sim(g: dict | None, crits: list[dict]) -> tuple[dict, dict]:
    """Katman sonucu → (öneri sütunları, data). Dışlama nedeni: PICOS öğesi → sim_ai_topic, çalışma tipi →
    sim_ai_design (ikisi de "no" ise konu önce)."""
    out, data = finalize_ft(g, crits)
    if out["decision"] == "exclude":
        cr = (g or {}).get("criteria") or {}
        no = [c for c in crits if (cr.get(c["key"]) or {}).get("verdict") == "no"]
        topic_no = [c for c in no if c["key"] != "design"]
        out["reason"] = "sim_ai_topic" if topic_no else "sim_ai_design"
        first = (topic_no or no)[0]
        data["quote"], data["criterion"] = (cr.get(first["key"]) or {}).get("quote"), first["key"]
    return out, data


# --- 4.1.4 j. anahtar kelime taraması: kısmi eşleşmelerde karar önerisi ------------------------------------------------
# Kısmi sınıftaki eser (bazı zorunlu kavram grupları terimlerle eşleşti, en az biri eşleşmedi; çoğunun özeti yok) için
# eksik kavramın başlıkta / özette başka sözcüklerle bulunup bulunmadığı sorulur. Dışlama yalnızca bir zorunlu kavramın
# açıkça olmadığını gösteren birebir alıntıyla; alıntı doğrulanmazsa öneri "maybe" olur (eser havuzda kalır).
KEYWORD_PROMPT_VERSION = "4.1.4"
KEYWORD_MAX_TOKENS = 160


def keyword_system(groups: list[dict], topic: dict, proto: dict) -> str:
    lines = ["You check records that a keyword screen of a systematic review could not decide.",
             f"Review topic: {topic.get('title') or topic.get('topic') or ''}"]
    if proto.get("question"):
        lines.append(f"Research question: {proto['question']}")
    lines.append("A record is relevant only if it is about every required concept below (concept: example terms):")
    for i, g in enumerate(groups, 1):
        if g.get("required"):
            lines.append(f"- g{i} {g.get('concept') or 'concept ' + str(i)}: {', '.join(g['terms'][:15])}")
    lines.append(
        "Each record matched some concepts by keyword but not all; most have no abstract. For each listed concept "
        "judge from the title (and the keywords / abstract if given) whether the record is about it, also when other "
        "words are used: yes, no (clearly about something incompatible, e.g. a different population), unclear. "
        "Decision: include if every concept is yes, exclude only if at least one concept is clearly no, otherwise "
        "maybe. Sensitivity matters more than precision: when in doubt answer maybe, never exclude on missing "
        "information. For exclude, quote in \"quote\" the exact words of the title or abstract that show the concept "
        "is absent (copied verbatim); an exclusion without a verbatim quote is treated as maybe.")
    return "\n".join(lines)


def keyword_item(groups: list[dict]) -> dict:
    keys = [f"g{i}" for i, g in enumerate(groups, 1) if g.get("required")]
    verdict = {"type": "string", "enum": ["yes", "no", "unclear"]}
    return {"type": "object", "properties": {
        "decision": {"type": "string", "enum": list(SCREEN_DECISIONS)},
        "concepts": {"type": "object", "properties": {k: verdict for k in keys}},
        "quote": {"type": ["string", "null"], "maxLength": 300, "description": "verbatim words, only for exclude"},
        "confidence": ai_layer.CONFIDENCE,
        "rationale": {"type": ["string", "null"], "maxLength": 300, "description": "max 20 words"}},
        "required": ["decision"]}


def keyword_spec(groups: list[dict], topic: dict, proto: dict) -> ai_layer.Spec:
    return ai_layer.Spec(task="topic_screen", version=KEYWORD_PROMPT_VERSION, system=keyword_system(groups, topic, proto),
                         item=keyword_item(groups), item_tokens=KEYWORD_MAX_TOKENS, lead="Check these {n} record(s):",
                         unsure=("maybe",), quote_rule=("decision", ("exclude",), "maybe"))


def finalize_keyword(g: dict | None) -> tuple[dict, dict]:
    """Katman sonucu → (öneri sütunları, data); dışlamanın nedeni topic_ai. Hiçbir kavrama "no" demeden önerilen
    dışlama "maybe" olur."""
    if g and g.get("decision") == "exclude" and "no" not in (g.get("concepts") or {}).values():
        g = {**g, "decision": "maybe", "downgraded": True}
    out, data = finalize_screen(g)
    if out["decision"] == "exclude":
        out["reason"] = "topic_ai"
    if g and g.get("concepts"):
        data["concepts"] = g["concepts"]
    return out, data


# --- 4.1.5 j. kaçak denetimi: örneklemde ikinci görüş ve kaçan eserlerden terim önerisi ----------------------------------
# Anahtar kelimeyle elenecek eserlerden çekilen örneklem büyük modele de sorulur: eser araştırma konusuyla ilgili mi?
# Görüş karar değildir (işaretleri kullanıcı koyar); arayüz kullanıcının işaretiyle çelişenleri gösterir.

LEAK_PROMPT_VERSION = "4.1.5"
LEAK_MAX_TOKENS = 200
LEAK_DECISIONS = {"relevant": "include", "irrelevant": "exclude", "unclear": "maybe"}


def leak_system(topic: dict, proto: dict) -> str:
    lines = ["You double-check records that a keyword screen of a systematic review is about to exclude. Find the ones "
             "that were wrongly excluded.", f"Review topic: {topic.get('title') or topic.get('topic') or ''}"]
    for k in ("question", "population", "intervention", "comparison", "outcome"):
        if proto.get(k):
            lines.append(f"{'Research question' if k == 'question' else k.capitalize()}: {proto[k]}")
    lines.append(
        "For each record decide from its title (and abstract if given) whether it could be relevant to this review, "
        "i.e. whether a reviewer would want to read its abstract: relevant (it is about the review topic, even if "
        "different words are used), irrelevant (clearly about something else), unclear. Missing a concept by name is "
        "not a reason for irrelevant. For relevant, quote in \"quote\" the exact words that show it (copied "
        "verbatim).")
    return "\n".join(lines)


LEAK_ITEM = {"type": "object", "properties": {
    "decision": {"type": "string", "enum": list(LEAK_DECISIONS)},
    "quote": {"type": ["string", "null"], "maxLength": 300, "description": "verbatim words, only for relevant"},
    "confidence": ai_layer.CONFIDENCE,
    "rationale": {"type": ["string", "null"], "maxLength": 300, "description": "max 20 words"}},
    "required": ["decision"]}


def leak_spec(topic: dict, proto: dict) -> ai_layer.Spec:
    return ai_layer.Spec(task="topic_leak", version=LEAK_PROMPT_VERSION, system=leak_system(topic, proto), item=LEAK_ITEM,
                         item_tokens=LEAK_MAX_TOKENS, lead="Check these {n} record(s):", unsure=("unclear",))


def finalize_leak(g: dict | None) -> tuple[dict, dict]:
    """Görüş → öneri sütunları (ilgili include, ilgisiz exclude, belirsiz maybe; neden yok) ve data."""
    if not g:
        return {**NO_ANSWER, "rationale": "No valid answer from the model."}, {}
    out, data = finalize_screen({**g, "decision": LEAK_DECISIONS.get(g.get("decision"), "maybe")})
    out["reason"] = None
    return out, data


LEAK_TERMS_MAX_TOKENS = 800
LEAK_TERMS_SCHEMA = {"type": "object", "properties": {
    "groups": {"type": "array", "maxItems": 12, "items": {"type": "object", "properties": {
        "group": {"type": "integer", "description": "1-based number of the concept group"},
        "terms": {**_TERMS, "maxItems": 15}}, "required": ["group", "terms"]}},
    "advice": {"type": ["string", "null"], "maxLength": 600}}, "required": ["groups"]}


def leak_terms_system() -> str:
    return (f"{KEYWORDS_SYSTEM}\n{ai_layer.answer_line(LEAK_TERMS_SCHEMA)}")


def leak_terms_prompt(groups: list[dict], records: list[dict]) -> str:
    """Kaçak denetiminde ilgili bulunan (anahtar kelimeyle kaçan) eserler ve mevcut kavram grupları."""
    lines = ["A keyword screen of a systematic review combines these concept groups with AND (terms inside a group "
             "with OR; * is truncation):"]
    for i, g in enumerate(groups, 1):
        lines.append(f"{i}. {g.get('concept') or 'concept ' + str(i)}{'' if g.get('required', True) else ' (optional)'}: "
                     + ", ".join(g.get("terms") or []))
    lines.append("\nThe reviewer marked these records as relevant, but the keyword screen excluded them:")
    for i, x in enumerate(records, 1):
        lines.append(f"[{i}] Title: {_clip(x.get('title'), 400)}\n    Abstract: {_clip(x.get('abstract'), 1200) or '(no abstract)'}")
    lines.append(
        "\nSuggest new free-text terms for the existing groups so that these records would match every required "
        "group. Take the terms from the words of these records (a term must appear in at least one of them, * "
        "truncation allowed); prefer terms that are specific to the concept and would not match unrelated records. "
        "Do not repeat existing terms. Give the group number for each list; add one short sentence of advice.")
    return "\n".join(lines)


def parse_leak_terms(text: str, groups: list[dict], records: list[dict]) -> dict:
    """Yanıt → {groups: [{i, concept, terms}], dropped: [metinde geçmeyen terimler], advice}. Terim kaçan eserlerin
    metninde (başlık / özet) geçmeli (* önek): geçmeyen uydurma sayılır, gösterilmez."""
    d = ai_layer.validate(LEAK_TERMS_SCHEMA, ai_layer.loads(text))
    corpus = " ".join(" ".join(f"{x.get('title') or ''} {x.get('abstract') or ''}".split()) for x in records).lower()

    def found(term: str) -> bool:
        t = " ".join(term.lower().split())
        stem, star = (t[:-1].rstrip(), True) if t.endswith("*") else (t, False)
        if not stem:
            return False
        tail = r"[a-z0-9]*" if star else r"(?![a-z0-9])"
        return re.search(r"(?<![a-z0-9])" + re.escape(stem) + tail, corpus) is not None
    out, dropped = {}, []
    for g in d["groups"]:
        i = int(g.get("group") or 0) - 1
        if not 0 <= i < len(groups):
            continue
        have = {x.lower() for x in groups[i].get("terms") or []} | {x.lower() for x in out.get(i, [])}
        for x in g.get("terms") or []:
            x = _clip(str(x).strip().strip('"'), 120)
            if not x or x.lower() in have:
                continue
            (out.setdefault(i, []) if found(x) else dropped).append(x)
            have.add(x.lower())
    return {"groups": [{"i": i, "concept": groups[i].get("concept") or "", "terms": t} for i, t in sorted(out.items())],
            "dropped": dropped, "advice": d.get("advice") or ""}


# --- 3.1.3 Literatür taraması: PRISMA rapor metni ------------------------------------------------------------------

PRISMA_REPORT_VERSION = "3.1.3"
PRISMA_REPORT_MAX_TOKENS = 1600
PRISMA_REPORT_SYSTEM = (
    "You are a methodologist who writes the search and study-selection parts of systematic reviews following "
    "PRISMA 2020 and PRISMA-S. You use only the numbers and facts you are given, never invent or estimate numbers, "
    "and never describe stages that were not performed.")
_LANG = {"tr": "Turkish (academic register)", "en": "English (academic register)"}


def prisma_report_prompt(f: dict, lang: str = "tr") -> str:
    """Literatür taramasının PRISMA sayılarından rapor metni istemi (kayıt verisi yok: yalnızca sayılar ve sorgu)."""
    import json
    facts = {k: f.get(k) for k in (
        "query", "field", "years", "search_dates", "databases", "results_by_source", "identified", "by_source",
        "incomplete_sources", "duplicates", "cross_source", "within_source", "unique_works", "in_multiple_sources",
        "by_sources", "possible_duplicates", "automation_applied", "automation_criteria", "automation",
        "automation_reasons", "removed_total", "screened", "manually_included")}
    if f.get("merge_current"):   # eski tarama: kırılım bugünkü kayıtlardan, toplamla uyuşmayabilir
        for k in ("cross_source", "within_source", "in_multiple_sources", "by_sources"):
            facts.pop(k, None)
    return (
        f"Write the report text in {_LANG.get(lang, _LANG['tr'])} for a literature search run with the Kasghar "
        "application. Facts (JSON):\n" + json.dumps(facts, ensure_ascii=False, indent=1) + "\n\n"
        "How the application processed the search (in this order): 1) the query was translated into each database's "
        "syntax and result counts were requested; 2) each database was searched separately and all results were "
        "stored; 3) records carrying the same identifier (DOI, PMID, PMCID, OpenAlex ID, NCT number) were linked "
        "into one work — this is the de-duplication counted in 'duplicates' (cross_source = extra records of works "
        "found in more than one database, within_source = repeated records of the same work within one database); "
        "4) new records were compared with the whole database by normalised title, first author and year — the "
        "'possible_duplicates' pairs were NOT removed and need manual review; 5) eligibility criteria the databases "
        "could not apply were applied at work level only if automation_applied is true; 6) the remaining unique "
        "works ('screened') go to title/abstract screening, which has not been performed yet.\n\n"
        "Write two short sections with these headings on their own lines: 'Search strategy' / 'Arama stratejisi' "
        "(methods: databases, dates, query, limits, de-duplication method) and 'Study selection — identification' / "
        "'Çalışma seçimi — belirleme' (results: identified records per database, duplicates removed and their "
        "breakdown, records excluded by automation, records to be screened). Use the heading language of the text. "
        "Every number must appear exactly as given (use the thousands separator of the language). Do not mention "
        "screening, eligibility or inclusion results. Plain text paragraphs separated by blank lines; no Markdown, "
        "no bullet lists, no tables.")


def clean_report(text: str) -> str:
    """Yanıttan Markdown işaretleri ve fazla boş satırlar atılır (raporda düz paragraf)."""
    text = re.sub(r"^\s*#+\s*", "", text or "", flags=re.M)
    text = re.sub(r"\*\*(.+?)\*\*", r"\1", text)
    text = re.sub(r"\n{3,}", "\n\n", text.replace("\r", ""))
    return text.strip()[:12000]
