"""4.1.1 ortak yapay zekâ katmanı (v4 tasarımı §7.3, Faz 2). Saf modül: ağ çağrısı ai.Gateway ile, önbellek
dışarıdan verilen bir nesneyle (api_ai.cache); görev modülleri (ai_judge, ai_tasks) yalnızca yönergeyi, öğe metnini
ve sonucun şemasını tanımlar.

- Yapılandırılmış çıktı: yanıt JSON şemasıyla kısıtlanır (Ollama format, OpenAI response_format, Gemini
  responseJsonSchema; Anthropic'te yönergede) ve kodda doğrulanır. Şemaya uymayan öğe "yanıt yok" sayılır; serbest
  metinden JSON kurtarma yok. Yanıt biçimi satırı şemadan üretilir (görev başına elle yazılmaz).
- Ölçüt başına yargı: uygun (yes) / değil (no) / belirsiz (unclear) + alıntı; son kararı kod verir (decide):
  eleme yalnızca açıkça uygun olmayanda, belirsiz kalır (asimetrik kural).
- Alıntı doğrulama: alıntı başlıkta / özette birebir (büyük-küçük harf, boşluk, tırnak / tire biçimi dışında) yoksa
  yargı "belirsiz"e, karar alanındaki eleme önerisi görevin temkinli değerine düşer.
- Güven bandı: yüksek ≥ 0,9, orta 0,7–0,9, düşük < 0,7.
- Kademe: alt katmanda belirsiz kalan (yanıt yok, düşük güven, belirsiz yargı) öğeler üst kademe sağlayıcısına;
  ikili hakem: aynı öğeler ikinci bir modele, uyuşmazlık kullanıcıya, Cohen kappa raporlanır.
- Tekrarlanabilirlik: sıcaklık 0; önbellek anahtarı = görev + istem sürümü + sağlayıcı türü + model + yönerge + öğe
  metni (yeniden başlatılan adım aynı öğeyi yeniden sormaz); model ve istem sürümü her sonuçla saklanır.
"""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from dataclasses import dataclass, field

import ai

VERDICTS = ("yes", "no", "unclear")
HIGH, MID = 0.9, 0.7
CONFIDENCE = {"type": "number", "minimum": 0, "maximum": 1}
VERDICT = {"type": "object", "properties": {
    "verdict": {"type": "string", "enum": list(VERDICTS)},
    "quote": {"type": ["string", "null"], "maxLength": 300, "description": "verbatim words from the title or abstract"}},
    "required": ["verdict"]}


class SchemaError(ai.AIError):
    pass


def band(conf) -> str | None:
    """Güven bandı: high (≥ 0,9) | mid (0,7–0,9) | low (< 0,7); güven yoksa None."""
    if conf is None:
        return None
    return "high" if conf >= HIGH else "mid" if conf >= MID else "low"


# --- JSON şeması (alt küme) ---------------------------------------------------------------------------------------
# type (tek ya da liste, "null" dahil), enum (büyük-küçük harf duyarsız; x-default: uymayan değerin yerine geçen
# değer), properties / required (fazla alanlar atılır), items, minimum / maximum (sayı sınıra çekilir), maxLength
# (metin kısaltılır), maxItems. x- ile başlayan anahtarlar sağlayıcıya gönderilmez.

def validate(schema: dict, v, path: str = "$"):
    """Değeri şemaya göre doğrular ve düzeltir (sayıya çevirme, sınıra çekme, kısaltma); uymazsa SchemaError."""
    types = schema.get("type")
    types = types if isinstance(types, list) else [types] if types else []
    if v is None or v == "" and "null" in types and "enum" not in schema:
        if not types or "null" in types:
            return None
        raise SchemaError(f"{path}: değer yok")
    if "enum" in schema:
        opts = {str(e).lower(): e for e in schema["enum"] if e is not None}
        key = str(v).strip().lower() if isinstance(v, (str, int, float)) and not isinstance(v, bool) else None
        if key in opts:
            return opts[key]
        if "x-default" in schema:
            return schema["x-default"]
        raise SchemaError(f"{path}: izin verilmeyen değer {str(v)[:40]!r}")
    err = None
    for t in [x for x in types if x != "null"] or ["any"]:
        try:
            return _coerce(t, schema, v, path)
        except SchemaError as e:
            err = e
    raise err


def _coerce(t: str, s: dict, v, path: str):
    if t == "any":
        return v
    if t == "string":
        if isinstance(v, bool) or not isinstance(v, (str, int, float)):
            raise SchemaError(f"{path}: metin bekleniyordu")
        v = re.sub(r"\s+", " ", str(v)).strip()
        n = s.get("maxLength")
        return v if not n or len(v) <= n else v[:n].rsplit(" ", 1)[0] + " …"
    if t in ("number", "integer"):
        if isinstance(v, bool):
            raise SchemaError(f"{path}: sayı bekleniyordu")
        try:
            x = float(v)
        except (TypeError, ValueError):
            raise SchemaError(f"{path}: sayı bekleniyordu")
        if x != x:
            raise SchemaError(f"{path}: sayı bekleniyordu")
        if t == "integer":
            if x != int(x):
                raise SchemaError(f"{path}: tam sayı bekleniyordu")
            x = int(x)
        if s.get("minimum") is not None:
            x = max(s["minimum"], x)
        if s.get("maximum") is not None:
            x = min(s["maximum"], x)
        return x
    if t == "boolean":
        if isinstance(v, bool):
            return v
        if str(v).strip().lower() in ("true", "false"):
            return str(v).strip().lower() == "true"
        raise SchemaError(f"{path}: doğru / yanlış bekleniyordu")
    if t == "object":
        if not isinstance(v, dict):
            raise SchemaError(f"{path}: nesne bekleniyordu")
        props, out = s.get("properties") or {}, {}
        for k in s.get("required") or []:
            if v.get(k) is None:
                raise SchemaError(f"{path}.{k}: zorunlu alan yok")
        for k, sub in props.items():
            if k in v:
                out[k] = validate(sub, v[k], f"{path}.{k}")
        return out
    if t == "array":
        if not isinstance(v, list):
            raise SchemaError(f"{path}: dizi bekleniyordu")
        v = v[:s["maxItems"]] if s.get("maxItems") else v
        return [validate(s.get("items") or {}, x, f"{path}[{i}]") for i, x in enumerate(v)]
    raise SchemaError(f"{path}: bilinmeyen tür {t}")


def provider_schema(schema):
    """Sağlayıcıya gönderilen şema: x- anahtarları atılır."""
    if isinstance(schema, dict):
        return {k: provider_schema(v) for k, v in schema.items() if not k.startswith("x-")}
    if isinstance(schema, list):
        return [provider_schema(x) for x in schema]
    return schema


def _example(s: dict) -> str:
    """Şemadan yanıt örneği (yönergedeki biçim satırı)."""
    if "enum" in s:
        return '"' + "|".join(str(e) for e in s["enum"] if e is not None) + '"' + (" or null" if None in s["enum"] else "")
    types = s.get("type") if isinstance(s.get("type"), list) else [s.get("type")]
    t = next((x for x in types if x != "null"), None)
    tail = " or null" if "null" in types else ""
    if t == "object":
        return "{" + ", ".join(f'"{k}": {_example(v)}' for k, v in (s.get("properties") or {}).items()) + "}"
    if t == "array":
        return "[" + _example(s.get("items") or {}) + "]"
    if t in ("number", "integer"):
        if s.get("minimum") is not None and s.get("maximum") is not None:
            return f"<{s['minimum']}-{s['maximum']}>{tail}"
        return f"<{s.get('description') or 'number'}>{tail}"
    return f'"<{s.get("description") or "text"}>"{tail}'


def answer_line(schema: dict) -> str:
    return "Answer JSON only, compactly on one line: " + _example(schema)


def loads(text: str):
    """Yanıtın JSON'u (yalnızca baştaki / sondaki kod bloğu işareti atılır); değilse SchemaError."""
    t = re.sub(r"^```(?:json)?\s*|\s*```$", "", (text or "").strip())
    try:
        return json.loads(t)
    except ValueError:
        raise SchemaError("Modelin yanıtı JSON değil.")


# --- alıntı doğrulama ve karar ------------------------------------------------------------------------------------

_QUOTES = str.maketrans({"“": '"', "”": '"', "„": '"', "‘": "'", "’": "'", "`": "'", "–": "-", "—": "-", "‐": "-",
                         "‑": "-", "−": "-", " ": " "})


def _norm(s: str) -> str:
    s = unicodedata.normalize("NFKC", str(s or "")).translate(_QUOTES).casefold()
    return re.sub(r"\s+", " ", s).strip()


def verify_quote(quote, sources) -> bool:
    """Alıntı kaynak metinlerden birinde birebir geçiyor mu (biçim farkları dışında; baştaki / sondaki tırnak, üç
    nokta ve noktalama sayılmaz)."""
    q = _norm(quote).strip(" \"'.,;:…").removesuffix("...").strip(" \"'.,;:…")
    if len(q) < 3:
        return False
    return any(q in _norm(x) for x in sources or [] if x)


def decide(criteria: dict) -> str:
    """Ölçüt başına yargılardan son karar (asimetrik): bir ölçüt açıkça karşılanmıyorsa exclude, hepsi karşılanıyorsa
    include, diğer durumlarda unclear."""
    vs = [(c or {}).get("verdict") for c in (criteria or {}).values()]
    if "no" in vs:
        return "exclude"
    return "include" if vs and all(v == "yes" for v in vs) else "unclear"


def criteria_item(keys: list[str], extra: dict | None = None) -> dict:
    """Ölçüt başına yargı şeması: {criteria: {ölçüt: {verdict, quote}}, confidence, …extra}."""
    return {"type": "object", "properties": {
        "criteria": {"type": "object", "properties": {k: VERDICT for k in keys}, "required": list(keys)},
        "confidence": CONFIDENCE, **(extra or {})}, "required": ["criteria"]}


@dataclass(frozen=True)
class Spec:
    """Bir yapay zekâ görevinin tanımı. item: tek sonucun şeması (kimlik alanını katman ekler)."""
    task: str                                  # görev yönlendirme anahtarı (ai.TASKS)
    version: str                               # istem sürümü
    system: str                                # yönerge (yanıt biçimi satırı şemadan eklenir)
    item: dict
    item_tokens: int = 150                     # öğe başına yanıt payı
    lead: str = "Judge these {n} item(s):"
    decision: str = "decision"                 # karşılaştırılan karar alanı (kademe, ikili hakem)
    unsure: tuple = ()                         # belirsiz sayılan karar değerleri
    quote_rule: tuple | None = None            # (karar alanı, alıntı isteyen değerler, alıntı doğrulanmazsa değer)
    agree: tuple = field(default=())           # ikili hakemde karşılaştırılan alanlar (boş: decision)

    def schema(self) -> dict:
        row = {**self.item, "properties": {"id": {"type": ["string", "integer"]}, **self.item.get("properties", {})},
               "required": ["id", *self.item.get("required", [])]}
        return {"type": "object", "properties": {"results": {"type": "array", "items": row}}, "required": ["results"]}

    def full_system(self) -> str:
        return f"{self.system}\n{answer_line(self.schema())}"


def cache_key(spec: Spec, p: dict, text: str) -> str:
    raw = json.dumps([spec.task, spec.version, p.get("kind"), p.get("model"), spec.full_system(), text], ensure_ascii=False)
    return hashlib.sha256(raw.encode()).hexdigest()


def apply_quotes(spec: Spec, r: dict, sources: list[str]) -> dict:
    """Alıntıları doğrular: ölçüt yargısında (verdict + quote) doğrulanmayan yes / no → unclear; karar alanında
    alıntı isteyen değer doğrulanmazsa görevin temkinli değerine düşer (downgraded)."""
    def walk(x):
        if isinstance(x, dict):
            if x.get("verdict") in ("yes", "no"):
                x["quote_ok"] = verify_quote(x.get("quote"), sources)
                if not x["quote_ok"]:
                    x["verdict"] = "unclear"
            for v in list(x.values()):
                walk(v)
    walk(r.get("criteria"))
    if spec.quote_rule:
        fld, values, fallback = spec.quote_rule
        if r.get(fld) in values:
            r["quote_ok"] = verify_quote(r.get("quote"), sources)
            if not r["quote_ok"]:
                r[fld], r["downgraded"] = fallback, True
    return r


def parse(spec: Spec, text: str, ids: list) -> tuple[dict, bool]:
    """Yanıt → ({kimlik: doğrulanmış sonuç}, yanıt geçersiz mi). Bilinmeyen kimlik ve şemaya uymayan öğe atlanır;
    tek öğelik istekte kimliği yazılmamış sonuç o öğeye sayılır."""
    try:
        d = loads(text)
    except SchemaError:
        return {}, True
    rows = d.get("results") if isinstance(d, dict) and "results" in d else d
    rows = [rows] if isinstance(rows, dict) else rows if isinstance(rows, list) else []
    keys, out = {str(i): i for i in ids}, {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        rid = keys.get(str(row.get("id")).strip()) if row.get("id") is not None else None
        if rid is None and len(ids) == 1:
            rid = ids[0]
        if rid is None or rid in out:
            continue
        try:
            out[rid] = validate(spec.item, {k: v for k, v in row.items() if k != "id"})
        except SchemaError:
            continue
    return out, False


def ask(gw, p: dict, spec: Spec, items: list[dict], cache=None, keep_alive: str | None = None,
        record_data: bool = True) -> dict:
    """Öğeleri (id, text, sources) tek istekte sorar; önbellekte olanlar sorulmaz. Dönüş: {results: {id: sonuç ya da
    None}, provider, model, prompt_version, duration_s, asked, cached, invalid}."""
    keys = {x["id"]: cache_key(spec, p, x["text"]) for x in items} if cache is not None else {}
    hit = cache.get(list(keys.values())) if keys else {}
    out = {x["id"]: {**hit[keys[x["id"]]], "cached": True} for x in items if keys.get(x["id"]) in hit}
    todo = [x for x in items if x["id"] not in out]
    dur, invalid = 0.0, False
    if todo:
        prompt = spec.lead.format(n=len(todo)) + "\n\n" + "\n\n".join(f"[id {x['id']}]\n{x['text']}" for x in todo)
        r = gw.call(p, prompt, spec.task, system=spec.full_system(), max_tokens=spec.item_tokens * len(todo) + 100,
                    record_data=record_data, schema=provider_schema(spec.schema()), temperature=0, keep_alive=keep_alive)
        dur = r.get("duration_s") or 0.0
        got, invalid = parse(spec, r.get("text"), [x["id"] for x in todo])
        fresh = []
        for x in todo:
            g = got.get(x["id"])
            if g is not None:
                apply_quotes(spec, g, x.get("sources") or [x["text"]])
                g["band"] = band(g.get("confidence"))
                fresh.append((keys.get(x["id"]), g))
            out[x["id"]] = g
        if cache is not None and fresh:
            cache.put([(k, spec.task, p.get("model"), spec.version, g) for k, g in fresh])
    return {"results": out, "provider": p.get("id"), "model": p.get("model"), "prompt_version": spec.version,
            "duration_s": dur, "asked": len(todo), "cached": len(items) - len(todo), "invalid": invalid}


def needs_upper(spec: Spec, r: dict | None) -> bool:
    """Üst kademeye / ikinci hakeme giden öğe: yanıt yok, düşük güven, belirsiz karar ya da belirsiz ölçüt."""
    if r is None:
        return True
    if band(r.get("confidence")) == "low" or r.get(spec.decision) in spec.unsure or r.get("downgraded"):
        return True
    return any((c or {}).get("verdict") == "unclear" for c in (r.get("criteria") or {}).values())


def _same(spec: Spec, a: dict, b: dict) -> bool:
    return all(a.get(f) == b.get(f) for f in (spec.agree or (spec.decision,)))


def run(gw, chain: dict, spec: Spec, items: list[dict], cache=None, keep_alive: str | None = None) -> dict:
    """Kademeli çalıştırma. chain: {main, upper (isteğe bağlı), second (isteğe bağlı)} sağlayıcıları. Ana modelin
    belirsiz bıraktığı öğeler (needs_upper) üst kademeye sorulur, sonucu yerine geçer (tier = upper); ikinci hakem
    aynı öğeleri ayrıca yanıtlar, karar farklıysa disagree işaretlenir (kullanıcıya). pairs: kappa için karar çiftleri."""
    res = ask(gw, chain["main"], spec, items, cache, keep_alive)
    out = {k: (dict(v, tier="main", model=chain["main"].get("model")) if v else None) for k, v in res["results"].items()}
    meta = {"duration_s": res["duration_s"], "asked": res["asked"], "cached": res["cached"], "invalid": res["invalid"],
            "models": [chain["main"].get("model")], "escalated": 0, "second": 0, "disagree": 0, "pairs": []}
    hard = [x for x in items if needs_upper(spec, out.get(x["id"]))]
    up = chain.get("upper")
    if up and hard and up.get("id") != chain["main"].get("id"):
        r2 = ask(gw, up, spec, hard, cache, keep_alive)
        meta["duration_s"] += r2["duration_s"]
        meta["models"].append(up.get("model"))
        for x in hard:
            g = r2["results"].get(x["id"])
            if g is not None:
                low = out.get(x["id"])
                out[x["id"]] = {**g, "tier": "upper", "model": up.get("model"),
                                "lower": {spec.decision: low.get(spec.decision), "confidence": low.get("confidence")} if low else None}
                meta["escalated"] += 1
    sec = chain.get("second")
    if sec and hard and sec.get("id") != chain["main"].get("id"):
        r3 = ask(gw, sec, spec, hard, cache, keep_alive)
        meta["duration_s"] += r3["duration_s"]
        meta["models"].append(sec.get("model"))
        for x in hard:
            a, b = out.get(x["id"]), r3["results"].get(x["id"])
            if a is None or b is None:
                continue
            meta["second"] += 1
            meta["pairs"].append((a.get(spec.decision), b.get(spec.decision)))
            a["second"] = {spec.decision: b.get(spec.decision), "confidence": b.get("confidence"), "model": sec.get("model")}
            if not _same(spec, a, b):
                a["disagree"] = True
                meta["disagree"] += 1
    meta["kappa"] = kappa(meta["pairs"])
    return {"results": out, **meta}


def kappa(pairs: list[tuple]) -> float | None:
    """Cohen kappa (iki hakemin karar çiftleri); çift yoksa None, beklenen uyum 1 ise 1."""
    if not pairs:
        return None
    n = len(pairs)
    po = sum(a == b for a, b in pairs) / n
    cats = {x for p in pairs for x in p}
    pe = sum((sum(a == c for a, _ in pairs) / n) * (sum(b == c for _, b in pairs) / n) for c in cats)
    return 1.0 if pe >= 1 else round((po - pe) / (1 - pe), 3)
