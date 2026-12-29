"""4.4.21 ü. Yanlılık riski: sinyal sorularına yapay zekâ önerisi (saf; veritabanı yok).

Eser başına, aracın her bölümü (PROBAST+AI: model geliştirme, model değerlendirme; PROBAST: tek bölüm) bir istektir:
model başlığı, özeti ve tam metnin sorulara en yakın parçalarını okur, her sinyal sorusunu yanıtlar (Y, PY, PN, N, NI;
PROBAST+AI'da NA da) ve yanıtını çalışmadan birebir alıntı ve kısa gerekçeyle verir. İlk istekte çalışma türü de
(geliştirme / değerlendirme ya da doğrulama / ikisi; PROBAST+AI'da performans değerlendirmesinin türü) önerilir.

Kural (CHARMS gibi): Y / PY / PN / N yanıtı alıntı ister; alıntı verilen metinde birebir bulunmazsa yanıt NI'ye
(bilgi yok) düşer, özgün yanıt saklanır (raw, quote_failed). Öneriler değerlendirmeye kendiliğinden yazılmaz:
kullanıcı soru başına ya da "boş yanıtlara uygula" ile uygular; alan yargıları yine kullanıcınındır."""

from __future__ import annotations

import ai_layer
import probast

PROMPT_VERSION = "4.4.21"
TEXT_MAX = 14000            # tam metin parçaları (karakter; bağlam izin verdiğince)
Q_TOKENS = 110              # soru başına yanıt payı
QUOTED = ("Y", "PY", "PN", "N")

_ANSWER_HELP = ("Y = yes, PY = probably yes, PN = probably no, N = no, NI = no information (the text does not report "
                "it)")


def answers_for(tool: str) -> list[str]:
    return list(probast.ANSWERS) if probast.tool_key(tool) == "probast_ai" else [a for a in probast.ANSWERS if a != "NA"]


def part_questions(tool: str, part: dict) -> list[dict]:
    """Bölümün bütün soruları (alan sırasıyla): {key "<bölüm>.<soru>", id, text, domain}."""
    return [{"key": f"{part['key']}.{q['id']}", "id": q["id"], "text": q["text"], "domain": d["key"],
             "dev_only": q["dev_only"]} for d in part["domains"] for q in d["questions"]]


def all_parts(tool: str) -> list[dict]:
    return probast.TOOLS[probast.tool_key(tool)]["parts"]


def system(tool: str, part: dict, topic: dict, proto: dict, with_type: bool) -> str:
    t = probast.TOOLS[probast.tool_key(tool)]
    qs = part_questions(tool, part)
    lines = [f"You assess a prediction model study for a systematic review with {t['label']}"
             + (f", part “{part['label']}” ({part['judge'].lower()})." if len(t["parts"]) > 1 else "."),
             "You get the title, the abstract and excerpts of the full text selected for the questions (not the whole "
             "paper).",
             f"Review topic: {topic.get('title') or topic.get('topic') or ''}"]
    if proto.get("question"):
        lines.append(f"Review question: {proto['question']}")
    lines.append("Signalling questions (key: question):")
    for q in qs:
        lines.append(f"- {q['id']}: {q['text']}" + (" [development studies only]" if q["dev_only"] else ""))
    na = " NA = not applicable (the question's condition does not apply, e.g. no data splitting was done)." \
        if "NA" in answers_for(tool) else ""
    lines.append(
        f"For every question give \"answer\": {_ANSWER_HELP}.{na} Answer from what the paper reports, following "
        f"{t['label']} guidance; when the paper does not report it, answer NI (do not guess). Give \"quote\": the exact "
        "words (verbatim, at most 40 words) from the given text that support a Y, PY, PN or N answer; null for NI / NA. "
        "Give \"reason\": one short sentence in English (at most 30 words).")
    if with_type:
        types = ", ".join(f"{k} = {v}" for k, v in t["types"])
        lines.append(f"Also give \"study_type\": what the study does with the model ({types}).")
        if probast.tool_key(tool) == "probast_ai":
            lines.append("And \"eval_kinds\": how performance was evaluated, any of apparent (same data), internal "
                         "(cross-validation, bootstrap, split sample), external (other data); empty list if none.")
    return "\n".join(lines)


def spec(tool: str, part: dict, topic: dict, proto: dict, with_type: bool) -> ai_layer.Spec:
    t = probast.TOOLS[probast.tool_key(tool)]
    one = {"type": "object", "properties": {
        "answer": {"type": "string", "enum": answers_for(tool), "x-default": "NI"},
        "quote": {"type": ["string", "null"], "maxLength": 600},
        "reason": {"type": ["string", "null"], "maxLength": 400}}, "required": ["answer"]}
    qs = part_questions(tool, part)
    props = {"answers": {"type": "object", "properties": {q["id"]: one for q in qs}}}
    if with_type:
        props["study_type"] = {"type": ["string", "null"], "enum": [k for k, _ in t["types"]] + [None], "x-default": None}
        if probast.tool_key(tool) == "probast_ai":
            props["eval_kinds"] = {"type": "array", "items": {"type": "string", "maxLength": 20}, "maxItems": 3}
    item = {"type": "object", "properties": props, "required": ["answers"]}
    return ai_layer.Spec(task="probast", version=PROMPT_VERSION, system=system(tool, part, topic, proto, with_type),
                         item=item, item_tokens=Q_TOKENS * len(qs) + 80, lead="Assess this study:")


def item_ask(x: dict, passages: list[str]) -> dict:
    """Eser (id, title, abstract, year, container) ve seçilen tam metin parçaları → ai_layer öğesi."""
    meta = " · ".join(str(v) for v in (x.get("year"), x.get("container")) if v)
    body = "\n".join(f"[{i + 1}] {p}" for i, p in enumerate(passages)) if passages else "(no full text available)"
    text = (f"Title: {x.get('title') or ''}\n" + (f"Source: {meta}\n" if meta else "")
            + f"Abstract: {(x.get('abstract') or '(no abstract)')[:3000]}\nFull-text excerpts:\n{body}")
    return {"id": x["id"], "text": text, "sources": [x.get("title"), x.get("abstract"), *passages]}


def finalize(tool: str, part: dict, result: dict | None, sources: list[str]) -> dict:
    """Yanıt → {answers: {"<bölüm>.<soru>": {answer, quote, quote_ok, reason, raw?}}, study_type, eval_kinds}.
    Alıntısı doğrulanmayan Y / PY / PN / N yanıtı NI olur."""
    r = result or {}
    got = r.get("answers") or {}
    out = {}
    for q in part_questions(tool, part):
        a = got.get(q["id"]) or {}
        ans = a.get("answer")
        if ans is None:
            continue
        row = {"answer": ans, "quote": a.get("quote"), "reason": a.get("reason"), "quote_ok": None}
        if ans in QUOTED:
            row["quote_ok"] = ai_layer.verify_quote(a.get("quote"), sources)
            if not row["quote_ok"]:
                row["raw"], row["answer"] = ans, "NI"
        out[q["key"]] = row
    kinds = [str(k).strip().lower() for k in r.get("eval_kinds") or []]
    return {"answers": out, "study_type": r.get("study_type"),
            "eval_kinds": [k for k in probast.EVAL_KINDS if k in kinds]}


def apply(tool: str, assessment: dict | None, suggestion: dict, keys: list[str] | None = None) -> tuple[dict, int]:
    """Öneriyi değerlendirmeye uygular (kullanıcının isteğiyle). keys verilmezse yalnızca boş yanıtlar ve boş tür
    doldurulur; verilirse o soruların yanıtı öneriyle değiştirilir. Dönüş: (yeni değerlendirme, değişen sayısı)."""
    a = {k: v for k, v in (assessment or {}).items()}
    a["answers"] = dict(a.get("answers") or {})
    n = 0
    if not a.get("type") and suggestion.get("study_type"):
        a["type"] = suggestion["study_type"]
        if not a.get("eval_kinds") and suggestion.get("eval_kinds"):
            a["eval_kinds"] = list(suggestion["eval_kinds"])
        n += 1
    for k, s in (suggestion.get("answers") or {}).items():
        if keys is not None and k not in keys:
            continue
        if keys is None and a["answers"].get(k):
            continue
        if a["answers"].get(k) != s["answer"]:
            a["answers"][k] = s["answer"]
            n += 1
    return probast.clean(tool, a), n
