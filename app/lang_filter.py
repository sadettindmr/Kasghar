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


# --- 4.4.9 uzlaşı (consensus) süzgeci -----------------------------------------------------------------------------
# Eser başına araçların (kaynak hariç) güven eşiğini geçen oylarından öneri dili (c_lang) ve kanıt sayıları; SQL'i
# api_languages._detail kurar (z.c_*). Düzeyler (birbirini dışlar, hepsini kapsar):
#   strong    güçlü uzlaşı: en az 3 araç aynı dili diyor, hiçbir araç (ne bütünde ne başlıkta / özette) güvenle başka dil demiyor
#   majority  çoğunluk: en az 2 araç aynı dili diyor ve başka dil diyenlerden çok (güçlü değil)
#   single    tek araç: yalnızca 1 araç güvenle bir dil diyor, karşı çıkan yok
#   conflict  çelişkili: güvenle başka dil diyen araç var ve çoğunluk yok
#   none      güvenli sonuç yok: eşiği geçen oy yok
LEVELS = ("strong", "majority", "single", "conflict", "none")
THRESHOLD = 0.8   # varsayılan güven eşiği
CONS_TEXT = ("same", "split", "title_only")
CONS_SOURCE = ("none", "same", "diff")
CONS_SORT = ("id", "strong", "weak")


def threshold(v) -> float:
    if v in (None, ""):
        return THRESHOLD
    try:
        x = float(v)
    except (TypeError, ValueError):
        raise FilterError("Güven eşiği bir sayı olmalı (ör. 0,8 ya da 80).") from None
    x = x / 100 if x > 1 else x
    if not 0.3 <= x <= 0.99:
        raise FilterError("Güven eşiği %30 ile %99 arasında olmalı.")
    return round(x, 4)


def cons_clean(c: dict | None, tools: int = 12) -> dict:
    """Uzlaşı süzgecini doğrular: {level: [..], lang: kod | "!kod" (bu dil dışında) | None, min_agree, text, source,
    decided (True / False / None)}. Boş alanlar süzmez."""
    c = c or {}
    if not isinstance(c, dict):
        raise FilterError("Süzgeç biçimi geçersiz.")
    out: dict = {}
    lv = c.get("level") or []
    if isinstance(lv, str):
        lv = [lv]
    if any(x not in LEVELS for x in lv):
        raise FilterError("Bilinmeyen uzlaşı düzeyi.")
    if lv:
        out["level"] = [x for x in LEVELS if x in lv]
    lg = str(c.get("lang") or "").strip()
    if lg:
        neg = lg.startswith("!")
        out["lang"] = ("!" if neg else "") + _lang(lg[1:] if neg else lg)
    if c.get("min_agree") not in (None, "", 0):
        try:
            n = int(c["min_agree"])
        except (TypeError, ValueError):
            raise FilterError("Araç sayısı bir tam sayı olmalı.") from None
        if not 1 <= n <= max(1, tools):
            raise FilterError(f"Araç sayısı 1 ile {max(1, tools)} arasında olmalı.")
        out["min_agree"] = n
    for k, allowed in (("text", CONS_TEXT), ("source", CONS_SOURCE)):
        v = c.get(k)
        if v in (None, ""):
            continue
        if v not in allowed:
            raise FilterError("Süzgeç değeri geçersiz.")
        out[k] = v
    if c.get("decided") is not None:
        if not isinstance(c["decided"], bool):
            raise FilterError("Evet / hayır değeri verin.")
        out["decided"] = c["decided"]
    return out


def level_sql(z: str = "z") -> str:
    """Uzlaşı düzeyi (LEVELS) için SQL ifadesi; z.c_agree, c_conf, c_tbad, c_abad üzerinde."""
    maj = f"({z}.c_agree >= 2 AND {z}.c_agree > {z}.c_conf)"
    return (f"(CASE WHEN {z}.c_agree >= 3 AND {z}.c_conf = 0 AND {z}.c_tbad = 0 AND {z}.c_abad = 0 THEN 'strong' "
            f"WHEN {maj} THEN 'majority' WHEN {z}.c_agree = 1 AND {z}.c_conf = 0 THEN 'single' "
            f"WHEN {z}.c_conf >= 1 THEN 'conflict' ELSE 'none' END)")


def cons_compile(c: dict, z: str = "z", skip: tuple = ()) -> tuple[str, list]:
    """Uzlaşı süzgeci → (SQL koşulu, parametreler). skip: yok sayılacak alanlar (ör. özet sayımında level, lang)."""
    parts, params = [], []
    if c.get("level") and "level" not in skip:
        parts.append(f"{level_sql(z)} = ANY(%s)")
        params.append(list(c["level"]))
    if c.get("lang") and "lang" not in skip:
        if c["lang"].startswith("!"):
            parts.append(f"({z}.c_lang IS NOT NULL AND {z}.c_lang <> %s)")
            params.append(c["lang"][1:])
        else:
            parts.append(f"{z}.c_lang = %s")
            params.append(c["lang"])
    if c.get("min_agree") and "min_agree" not in skip:
        parts.append(f"{z}.c_agree >= %s")
        params.append(c["min_agree"])
    t = c.get("text")
    if t == "same":      # başlık ve özet öneri dilini destekliyor, karşı çıkan parça yok
        parts.append(f"({z}.c_tok >= 1 AND {z}.c_aok >= 1 AND {z}.c_tbad = 0 AND {z}.c_abad = 0)")
    elif t == "split":   # en az bir araç başlığa ve özete güvenle farklı dil diyor
        parts.append(f"{z}.c_split >= 1")
    elif t == "title_only":
        parts.append(f"NOT {z}.has_abstract")
    s = c.get("source")
    if s == "none":
        parts.append(f"{z}.src_v IS NULL")
    elif s == "same":
        parts.append(f"({z}.c_lang IS NOT NULL AND {z}.c_lang = ANY({z}.src))")
    elif s == "diff":
        parts.append(f"({z}.src_v IS NOT NULL AND NOT COALESCE({z}.c_lang = ANY({z}.src), FALSE))")
    if c.get("decided") is not None:
        parts.append(f"{z}.status = 'manual'" if c["decided"] else f"{z}.status IS DISTINCT FROM 'manual'")
    return (" AND ".join(parts) or "TRUE"), params
