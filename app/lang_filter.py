"""Dil karşılaştırmasında süzgeç (4.1.11, saf): sabit şemalı JSON → parametreli SQL koşulu.

Düz metin yapay zekâyla (api_languages.filter_parse) bu şemaya çevrilir; SQL'i yapay zekâ değil bu modül kurar: yalnızca
tanımlı koşul türleri, bilinen araç sütunları ve parametreler (değerler hiçbir zaman SQL metnine girmez). Bütün koşullar
VE ile birleşir. Araçlar (detector): source (kaynağın bildirdiği dil), fasttext, millid, lingua, ai:<model>.

Koşullar:
  agree    {detectors: [≥2]}               araçların hepsi aynı (belirlenmiş) dili diyor
  differ   {detectors: [≥2]}               araçlar (sonucu olanlar) aynı dili demiyor
  lang     {detector, op: eq|ne, lang}     araç bu dili diyor / belirlenmiş başka bir dil diyor
  conf     {detector, op: gte|lt, value}   olasılık / model beyanı (0–1; 1'den büyük verilirse yüzde sayılır)
  count    {op: eq|ne, lang, min}          en az `min` araç (kaynak hariç) bu dili diyor / belirlenmiş başka dil diyor
  missing  {detector}                      bu araçla taranmamış
  abstract {value: bool}                   özeti var / yok
  decided  {value: bool}                   geçerli dil elle seçilmiş / seçilmemiş
"""

from __future__ import annotations

import re

import lang

TYPES = ("agree", "differ", "lang", "conf", "count", "missing", "abstract", "decided")
MAX_CONDITIONS = 12
NO_CONF = ("source",)   # olasılığı olmayan araç


class FilterError(ValueError):
    pass


def _lang(v) -> str:
    s = str(v or "").strip().lower()
    if s == "und":
        return "und"
    c = lang.normalize(s)
    if not c:
        raise FilterError(f"Geçersiz dil kodu: {v!r} (ör. en, tr, de).")
    return c


def _det(v, detectors: list[str], conf: bool = False) -> str:
    d = str(v or "").strip()
    if d not in detectors:
        raise FilterError(f"Bilinmeyen araç: {v!r}.")
    if conf and d in NO_CONF:
        raise FilterError("Kaynağın bildirdiği dilin olasılığı yoktur.")
    return d


def clean(f: dict | None, detectors: list[str]) -> dict:
    """Süzgeci doğrular ve kanonik biçime getirir; geçersizse FilterError."""
    conds = (f or {}).get("conditions") or []
    if not isinstance(conds, list):
        raise FilterError("Süzgeç biçimi geçersiz.")
    if len(conds) > MAX_CONDITIONS:
        raise FilterError(f"En çok {MAX_CONDITIONS} koşul verilebilir.")
    out = []
    for c in conds:
        if not isinstance(c, dict) or c.get("type") not in TYPES:
            raise FilterError(f"Bilinmeyen koşul türü: {(c or {}).get('type') if isinstance(c, dict) else c!r}.")
        t = c["type"]
        if t in ("agree", "differ"):
            ds = list(dict.fromkeys(_det(d, detectors) for d in (c.get("detectors") or [])))
            if len(ds) < 2:
                raise FilterError("Karşılaştırma için en az iki araç seçin.")
            out.append({"type": t, "detectors": ds})
        elif t == "lang":
            op = c.get("op") or "eq"
            if op not in ("eq", "ne"):
                raise FilterError("Dil koşulunda işlem eşit / değil olmalı.")
            out.append({"type": t, "detector": _det(c.get("detector"), detectors), "op": op, "lang": _lang(c.get("lang"))})
        elif t == "conf":
            op = c.get("op") or "gte"
            if op not in ("gte", "lt"):
                raise FilterError("Olasılık koşulunda işlem ≥ / < olmalı.")
            try:
                v = float(c.get("value"))
            except (TypeError, ValueError):
                raise FilterError("Olasılık bir sayı olmalı (ör. 0,5 ya da 50).") from None
            v = v / 100 if v > 1 else v
            if not 0 <= v <= 1:
                raise FilterError("Olasılık %0 ile %100 arasında olmalı.")
            out.append({"type": t, "detector": _det(c.get("detector"), detectors, conf=True), "op": op, "value": round(v, 4)})
        elif t == "count":
            op = c.get("op") or "eq"
            if op not in ("eq", "ne"):
                raise FilterError("Sayı koşulunda işlem eşit / değil olmalı.")
            try:
                n = int(c.get("min"))
            except (TypeError, ValueError):
                raise FilterError("Araç sayısı bir tam sayı olmalı.") from None
            tools = [d for d in detectors if d not in NO_CONF]
            if not 1 <= n <= len(tools):
                raise FilterError(f"Araç sayısı 1 ile {len(tools)} arasında olmalı.")
            out.append({"type": t, "op": op, "lang": _lang(c.get("lang")), "min": n})
        elif t == "missing":
            out.append({"type": t, "detector": _det(c.get("detector"), detectors)})
        else:   # abstract, decided
            v = c.get("value")
            if not isinstance(v, bool):
                raise FilterError("Evet / hayır değeri verin.")
            out.append({"type": t, "value": v})
    return {"conditions": out}


def compile(f: dict, cols: dict[str, tuple[str, str | None]], has_abstract: str, decided: str) -> tuple[str, list]:
    """Kanonik süzgeç → (SQL koşulu, parametreler). cols: araç → (dil sütunu, olasılık sütunu) — çağıranın ürettiği
    güvenli adlar; has_abstract / decided: mantıksal ifadeler. Koşul yoksa "TRUE"."""
    parts, params = [], []
    for c in f.get("conditions") or []:
        t = c["type"]
        if t in ("agree", "differ"):
            vs = [cols[d][0] for d in c["detectors"]]
            known = " AND ".join(f"{v} IS NOT NULL AND {v} <> 'und'" for v in vs)
            same = " AND ".join(f"{v} = {vs[0]}" for v in vs[1:])
            parts.append(f"({known} AND {same})" if t == "agree" else f"({known} AND NOT ({same}))")
        elif t == "lang":
            v = cols[c["detector"]][0]
            if c["op"] == "eq":
                parts.append(f"{v} = %s")
                params.append(c["lang"])
            else:
                parts.append(f"({v} IS NOT NULL AND {v} NOT IN ('und', %s))")
                params.append(c["lang"])
        elif t == "conf":
            p = cols[c["detector"]][1]
            parts.append(f"({p} IS NOT NULL AND {p} {'>=' if c['op'] == 'gte' else '<'} %s)")
            params.append(c["value"])
        elif t == "count":
            tools = [v for d, (v, _) in cols.items() if d not in NO_CONF]
            if c["op"] == "eq":
                terms = [f"(CASE WHEN {v} = %s THEN 1 ELSE 0 END)" for v in tools]
                params += [c["lang"]] * len(tools)
            else:
                terms = [f"(CASE WHEN {v} NOT IN ('und', %s) THEN 1 ELSE 0 END)" for v in tools]
                params += [c["lang"]] * len(tools)
            parts.append(f"({' + '.join(terms)}) >= %s")
            params.append(c["min"])
        elif t == "missing":
            parts.append(f"{cols[c['detector']][0]} IS NULL")
        elif t == "abstract":
            parts.append(has_abstract if c["value"] else f"NOT ({has_abstract})")
        elif t == "decided":
            parts.append(decided if c["value"] else f"NOT ({decided})")
    return (" AND ".join(parts) or "TRUE"), params


# düz metinde veri değiştiren istek (yapay zekâya hiç gönderilmez): SQL yazma deyimleri ve Türkçe karşılıkları
WRITE_WORDS = re.compile(r"\b(drop|delete|update|insert|alter|truncate|grant|revoke|create|execute|exec|merge|"
                         r"sil|silin|silinsin|güncelle|güncellensin|değiştir|değiştirilsin)\b", re.IGNORECASE)

PARSE_SCHEMA = {
    "type": "object",
    "properties": {
        "intent": {"type": "string", "enum": ["select", "other"]},
        "conditions": {"type": "array", "maxItems": MAX_CONDITIONS, "items": {
            "type": "object",
            "properties": {
                "type": {"type": "string", "enum": list(TYPES)},
                "detectors": {"type": "array", "items": {"type": "string"}},
                "detector": {"type": "string"},
                "op": {"type": "string", "enum": ["eq", "ne", "gte", "lt"]},
                "lang": {"type": "string"},
                "threshold": {"type": "number"},
                "min": {"type": "integer"},
                "flag": {"type": "boolean"},
            },
            "required": ["type"]}},
    },
    "required": ["intent", "conditions"],
}


def parse_system(detectors: list[tuple[str, str, str]]) -> str:
    """detectors: [(anahtar, ad, tür)] — tür: prob (olasılık) | claim (modelin beyanı) | none."""
    lines = "\n".join(f"- {k}: {name}" + {"prob": " (gives a probability)", "claim": " (AI model; gives a self-reported confidence)",
                                         "none": " (no confidence)"}[kind] for k, name, kind in detectors)
    return (
        "You convert a user's request (Turkish or English) into a filter over a language-identification comparison table. "
        "Each row is a publication. Columns are detectors; each gives the publication's language as an ISO 639-1 code "
        "(\"und\" = undetermined) and, except source, a confidence between 0 and 100. Detectors (use these keys exactly):\n"
        f"{lines}\n"
        "Model 1, Model 2 and Model 3 are the AI models in the order listed. All conditions are combined with AND. "
        "Condition types and their fields:\n"
        "- agree: detectors (two or more keys) all give the same determined language.\n"
        "- differ: detectors (two or more keys) do not all give the same language.\n"
        "- lang: detector, op (eq = gives this language; ne = gives a determined language other than this), lang (ISO 639-1 code).\n"
        "- conf: detector, op (gte or lt), threshold (0-100). 'above 50%' / '%50'nin üzerinde' means gte 50.\n"
        "- count: op (eq or ne), lang, min: at least min detectors (source excluded) give this language (eq) or a "
        "determined language other than it (ne).\n"
        "- missing: detector has not been run for the row.\n"
        "- abstract: flag (true = the publication has an abstract).\n"
        "- decided: flag (true = the valid language was already set by the user).\n"
        "Language names map to codes (English en, Turkish tr, German de, French fr, Spanish es, Chinese zh, Japanese ja, "
        "Portuguese pt, Russian ru, Italian it). 'Non-English' / 'İngilizce dışı' is lang with op ne and lang en. "
        "Accuracy / doğruluk / olasılık / güven all mean the confidence. Only build conditions the user asked for. "
        "If the request asks to change, delete, save, mark or update anything, or does not describe which rows to select, "
        "set intent to \"other\" and leave conditions empty.")


def from_parsed(g: dict | None, detectors: list[str]) -> dict:
    """Modelin yanıtı (PARSE_SCHEMA) → kanonik süzgeç; seçim değilse ya da geçersizse FilterError."""
    if not isinstance(g, dict):
        raise FilterError("Metin bir süzgece çevrilemedi; daha açık yazın (ör. “fastText ve Model 1 aynı, Model 1 %50'nin üzerinde”).")
    if g.get("intent") != "select" or not g.get("conditions"):
        raise FilterError("Uygunsuz metin: yalnızca hangi yayınların seçileceğini yazın. İşaretleme ve geçerli dili kaydetme "
                          "aşağıdaki düğmelerle yapılır; silme ya da değiştirme isteği çevrilmez.")
    conds = []
    for c in g["conditions"]:
        if not isinstance(c, dict):
            continue
        x = {"type": c.get("type")}
        for k in ("detectors", "detector", "op", "lang", "min"):
            if c.get(k) is not None:
                x[k] = c[k]
        if c.get("threshold") is not None:   # şemada 0–100
            try:
                x["value"] = float(c["threshold"]) / 100
            except (TypeError, ValueError):
                x["value"] = c["threshold"]
        if c.get("flag") is not None:
            x["value"] = c["flag"]
        conds.append(x)
    return clean({"conditions": conds}, detectors)
