"""Kimlik ve kurum bilgilerini tamamlama (veri tamamlama; kayıt eklemeyen kaynaklar).

Kalıcı görev "enrich_ids" (api_fulltext): kapsamdaki eserler work_id sırasıyla 500'erlik gruplarla işlenir;
kontrol noktası state.cursor (son işlenen eser). Adımlar (seçilebilir):

- idconv: NCBI PMC ID Converter (https://www.ncbi.nlm.nih.gov/pmc/utils/idconv/v1.0/) — DOI ↔ PMID ↔ PMCID.
  Bir istekte tek türden en fazla 200 kimlik (idtype=pmcid | pmid | doi). Yalnızca PMC'deki makaleleri tanır
  ("Identifier not found in PMC"). Eksik kimlik kayda eklenir (record_identifiers + record_annotations) ve aynı
  kimliği taşıyan eserlerle otomatik birleştirilir: farklı kaynaklardan gelen ama ortak kimliği eksik olan aynı
  yayının kayıtları (ör. yalnızca PMCID'li Europe PMC kaydı ile yalnızca DOI'li Crossref kaydı) böylece tek eser olur.
- orcid: ORCID Public API (https://pub.orcid.org/v3.0/expanded-search/?q=doi-self:"…") — yayını ORCID kaydına
  eklemiş yazarların ORCID iD'leri (DOI başına bir istek; saniyede en fazla 10).
- ror: kurum kimlikleri. OpenAlex kayıtlarında kurumların ROR kimliği zaten vardır (istek gönderilmez); diğer
  kaynakların ham kayıtlarındaki kurum adresleri ROR'un adres eşleştirmesiyle (https://api.ror.org/v2/organizations?
  affiliation=…; "chosen" sonuç) kuruma bağlanır. Aynı adres bir işte bir kez sorulur; eser başına en fazla 8 adres.
Kasım 2026'da üç servis de canlı denendi; anahtar gerekmez. Kullanıcının e-postası gönderilmez.
"""

from __future__ import annotations

import urllib.parse

from common import Progress, RateLimiter, SourceError, http_get_json
from version import __version__

STEPS = ("idconv", "orcid", "ror")
STEP_LABELS = {"idconv": "PMC ID Converter", "orcid": "ORCID", "ror": "ROR"}
BATCH = 1000
UA = {"User-Agent": f"Kasghar/{__version__} (Python urllib)", "Accept": "application/json"}
IDCONV_URL = "https://www.ncbi.nlm.nih.gov/pmc/utils/idconv/v1.0/"
ORCID_URL = "https://pub.orcid.org/v3.0/expanded-search/"
ROR_URL = "https://api.ror.org/v2/organizations"
AFF_KEYS = {"affiliation", "affiliations", "affiliationinfo", "authoraffiliation", "authoraffiliationslist",
            "authoraffiliationdetailslist", "raw_affiliation_strings", "raw_affiliation_string"}
MAX_AFFS = 8


class _Progress(Progress):
    def __init__(self, cancelled):
        self.cancelled = cancelled

    def sleep(self, seconds):
        import time
        end = time.time() + max(0, seconds)
        while time.time() < end:
            if self.cancelled():
                raise InterruptedError()
            time.sleep(min(0.5, end - time.time()))


def affiliations(raw) -> list[str]:
    """Ham kayıttaki kurum adresleri (kaynaktan bağımsız: affiliation adlı alanlar; metin ya da {name} listeleri)."""
    out: list[str] = []

    def take(node):
        if isinstance(node, str):
            t = " ".join(node.split())
            if 8 <= len(t) <= 400:
                out.append(t)
        elif isinstance(node, list):
            for x in node:
                take(x)
        elif isinstance(node, dict):
            for k in ("name", "affiliation", "Affiliation", "value", "#text"):
                if isinstance(node.get(k), (str, list)):
                    take(node[k])

    def walk(node):
        if isinstance(node, dict):
            for k, v in node.items():
                if k.lower() in AFF_KEYS:
                    take(v)
                else:
                    walk(v)
        elif isinstance(node, list):
            for x in node:
                walk(x)
    walk(raw)
    seen, res = set(), []
    for a in out:
        k = a.lower()
        if k not in seen:
            seen.add(k)
            res.append(a)
    return res


def openalex_rors(raw) -> list[tuple[str, str]]:
    """OpenAlex ham kaydındaki kurumların ROR kimlikleri: [(ror, ad)]."""
    out = {}
    for a in (raw or {}).get("authorships") or []:
        for inst in a.get("institutions") or []:
            if inst.get("ror"):
                out[inst["ror"]] = inst.get("display_name") or ""
    return list(out.items())


def run(db, ids, f, steps, progress, cancelled, state) -> dict:
    steps = [s for s in STEPS if s in steps] or list(STEPS)
    counts = state.setdefault("counts", {"idconv": 0, "merged": 0, "orcid": 0, "ror": 0, "errors": 0})
    p = _Progress(cancelled)
    lim = {"idconv": RateLimiter("idconv", default_interval=0.35, use_headers=False),
           "orcid": RateLimiter("orcid", default_interval=0.1, use_headers=False),
           "ror": RateLimiter("ror", default_interval=0.2, use_headers=False)}
    get = lambda step, url: http_get_json(url, UA, lim[step], p, STEP_LABELS[step])
    ror_cache: dict[str, tuple | None] = {}
    if state.get("steps") != steps:   # adımlar değiştiyse (ör. sürdürülen eski iş) toplam yeniden hesaplanır
        state.pop("total", None)
        state["steps"] = steps
    progress("Kapsamdaki eserler belirleniyor", state.get("done") or 0, state.get("total") or 0)
    pending = db.id_candidate_works(ids, f, steps, state.get("cursor") or 0)   # bekleme süresi içinde denenenler hariç
    total = state.get("total")
    if total is None:
        total = state["total"] = len(pending)
    label = ", ".join(STEP_LABELS[s] for s in steps)
    for start in range(0, len(pending), BATCH):
        if cancelled():
            return {"cancelled": True, **counts}
        works = db.id_rows(pending[start:start + BATCH])
        if not works:
            continue
        done = state.get("done") or 0
        stage = lambda what, i=0, done=done: progress(f"{what} · {label}", done + i, total)
        try:
            if "idconv" in steps:
                stage("Kimlikler tamamlanıyor (PMC ID Converter)")
                _idconv(db, works, get, counts, lambda i: stage("Kimlikler tamamlanıyor (PMC ID Converter)", i))
            if "orcid" in steps:
                stage("Yazar ORCID'leri aranıyor")
                rows = []
                for n, w in enumerate(works):
                    if w["doi"] and not w["has_orcid"]:
                        if cancelled():
                            return {"cancelled": True, **counts}
                        if n % 10 == 0:
                            stage("Yazar ORCID'leri aranıyor", n)
                        try:
                            d = get("orcid", ORCID_URL + "?" + urllib.parse.urlencode({"q": f'doi-self:"{w["doi"]}"', "rows": 50}))
                        except SourceError:
                            counts["errors"] += 1
                            continue
                        for x in d.get("expanded-result") or []:
                            name = " ".join(v for v in (x.get("given-names"), x.get("family-names")) if v) or None
                            rows.append((w["rep"], "orcid", x.get("orcid-id"), name, {}, "orcid"))
                counts["orcid"] += db.add_annotations([r for r in rows if r[2]])
            if "ror" in steps:
                stage("Kurumlar ROR ile eşleştiriliyor")
                raws = db.work_raw([w["work_id"] for w in works if not w["has_ror"]])
                rows = []
                for w in works:
                    if w["has_ror"]:
                        continue
                    affs = []
                    for r in raws.get(w["work_id"], []):
                        if r["source"] == "openalex":
                            rows += [(w["rep"], "ror", ror, name, {"via": "OpenAlex"}, "openalex") for ror, name in openalex_rors(r["raw"])]
                        else:
                            affs += affiliations(r["raw"])
                    for aff in list(dict.fromkeys(affs))[:MAX_AFFS]:
                        if cancelled():
                            return {"cancelled": True, **counts}
                        key = aff.lower()
                        if key not in ror_cache:
                            try:
                                d = get("ror", ROR_URL + "?" + urllib.parse.urlencode({"affiliation": aff}))
                                hit = next((x for x in d.get("items") or [] if x.get("chosen")), None)
                                org = (hit or {}).get("organization") or {}
                                name = next((n["value"] for n in org.get("names") or [] if "ror_display" in (n.get("types") or [])), None)
                                country = next(((l.get("geonames_details") or {}).get("country_name") for l in org.get("locations") or []), None)
                                ror_cache[key] = (org["id"], name, country) if org.get("id") else None
                            except SourceError:
                                counts["errors"] += 1
                                ror_cache[key] = None
                        if ror_cache[key]:
                            ror, name, country = ror_cache[key]
                            rows.append((w["rep"], "ror", ror, name, {"affiliation": aff, "country": country}, "ror"))
                counts["ror"] += db.add_annotations(rows)
        except InterruptedError:
            return {"cancelled": True, **counts}
        for s_ in steps:   # denendi: bekleme süresi (7 gün) dolmadan yeniden sorulmaz
            db.mark_checked(s_, [w["work_id"] for w in works])
        state["cursor"] = works[-1]["work_id"]
        state["done"] = done + len(works)
        progress("Kimlik ve kurum bilgileri tamamlanıyor", state["done"], total)
    summary = (f"{counts['idconv']} kimlik eklendi ({counts['merged']} eser birleşti), {counts['orcid']} ORCID, "
               f"{counts['ror']} kurum (ROR) bilgisi eklendi" + (f"; {counts['errors']} istek hata verdi." if counts["errors"] else "."))
    return {**counts, "works": state.get("done") or 0, "summary": summary}


def _idconv(db, works, get, counts, tick=None):
    """Eksik kimliği olan eserler için PMC ID Converter (tek tür kimlikle 200'erlik istekler). tick(i): grup içi
    ilerleme (işlenen kimlik sayısı)."""
    need = [w for w in works if (w["doi"] or w["pmid"] or w["pmcid"]) and not (w["doi"] and w["pmid"] and w["pmcid"])]
    by = {"pmcid": [], "pmid": [], "doi": []}
    for w in need:
        kind = "pmcid" if w["pmcid"] else "pmid" if w["pmid"] else "doi"
        by[kind].append(w)
    for kind, group in by.items():
        for i in range(0, len(group), 200):
            part = group[i:i + 200]
            if tick:
                sent = sum(len(g) for k, g in by.items() if list(by).index(k) < list(by).index(kind)) + i
                tick(min(len(works), round(sent * len(works) / max(1, len(need)))))
            idx = {str(w[kind]).lower(): w for w in part}
            try:
                d = get("idconv", IDCONV_URL + "?" + urllib.parse.urlencode(
                    {"ids": ",".join(str(w[kind]) for w in part), "idtype": kind, "format": "json", "tool": "Kasghar"}))
            except SourceError:
                counts["errors"] += 1
                continue
            for rec in d.get("records") or []:
                if rec.get("status") == "error":
                    continue
                w = idx.get(str(rec.get(kind) or rec.get("requested-id") or "").lower())
                if not w:
                    continue
                found = {"doi": (rec.get("doi") or "").lower() or None, "pmid": str(rec["pmid"]) if rec.get("pmid") else None,
                         "pmcid": rec.get("pmcid")}
                added, others = db.add_identifiers(w["rep"], {k: v for k, v in found.items() if v and not w.get(k)}, "idconv")
                counts["idconv"] += added
                counts["merged"] += others
