"""Tam metin dosyalarının araştırmanın eserleriyle eşleştirilmesi (araştırma n. Tam metinlere erişim).

Saf kurallar (veritabanına bakmaz): dosyadan okunan bilgi (PDF metninin ilk sayfaları, üst verideki başlık, dosya
adı) ile adayların (eser: temsilci kayıt, normalleştirilmiş başlık, DOI / PMID / PMCID) karşılaştırılması.
Öncelik: DOI → PMCID → PMID (dosyanın ilk sayfalarında ya da adında; adaylarda olmayan kimlikler atlanır, ilk
sayfadaki DOI kaynakçadan olabilir) → başlığın ilk sayfada geçmesi → PDF üst verisindeki başlık → dosya adı →
benzer başlık (başlık kelimelerinin çoğu ilk sayfada). Kimlik ve tam başlık eşleşmeleri kesin sayılır (otomatik
bağlanabilir); dosya adı ve benzer başlık önerilir, kullanıcı onaylar.
"""

from __future__ import annotations

import re
import unicodedata

HEAD_CHARS = 8000          # ilk sayfaların aranan kısmı (başlık, DOI, PMID)
MIN_TITLE_WORDS = 4        # bundan kısa başlıklar ilk sayfada aranmaz (yanlış eşleşme)
FUZZY_MIN = 0.85           # benzer başlık: başlığın anlamlı kelimelerinin en az bu oranı ilk sayfada
CERTAIN = ("doi", "pmcid", "pmid", "title")

_DOI = re.compile(r"\b10\.\d{4,9}/[^\s\"<>]+", re.I)
_DOI_NAME = re.compile(r"\b10\.\d{4,9}[_/][^\s\"<>]+", re.I)   # dosya adında / yerine _ olabilir
_PMID = re.compile(r"\bPMID:?\s*(\d{5,9})\b", re.I)
_PMCID = re.compile(r"\bPMC\s?(\d{5,9})\b", re.I)
_STOP = frozenset("""a an the of and or in on for to with by from at as is are was were be using use based among
versus vs via into its their this that these those study analysis""".split())


def norm(text: str | None) -> str:
    """Küçük harf, aksansız, yalnızca harf / rakam ve tek boşluk."""
    text = unicodedata.normalize("NFKD", text or "").encode("ascii", "ignore").decode().lower()
    text = re.sub(r"<[^>]+>", " ", text)
    return " ".join(re.findall(r"[a-z0-9]+", text))


def clean_doi(doi: str | None) -> str | None:
    return doi.rstrip(".,;)]}>").lower() if doi else None


def file_info(text: str | None, meta_title: str | None, filename: str | None) -> dict:
    """Dosyadan eşleştirme bilgisi: ilk sayfalardaki DOI'ler (sırayla), PMID, PMCID, normalleştirilmiş metinler."""
    head = re.sub(r"(\w)-[ \t]*\n[ \t]*(\w)", r"\1\2", (text or "")[:HEAD_CHARS])   # satır sonunda bölünen kelime
    name = re.sub(r"\.[a-z0-9]{2,4}$", "", filename or "", flags=re.I)
    dois = [clean_doi(m.group(0)) for m in _DOI.finditer(head)]
    for m in _DOI_NAME.finditer(name):
        d = m.group(0)
        dois.append(clean_doi(d[:d.index("_")] + "/" + d[d.index("_") + 1:] if "/" not in d else d))
    return {"dois": list(dict.fromkeys(d for d in dois if d)),
            "pmids": list(dict.fromkeys(m.group(1) for m in _PMID.finditer(head))),
            "pmcids": list(dict.fromkeys("PMC" + m.group(1) for m in _PMCID.finditer(head + " " + name))),
            "head": norm(head), "meta_title": norm(meta_title), "name": norm(name.replace("_", " "))}


def _words(t: str) -> list[str]:
    return [w for w in t.split() if len(w) > 2 and w not in _STOP]


def match(info: dict, cands: list[dict], ids: dict[str, dict[str, int]]) -> dict:
    """info: file_info; cands: [{work_id, title (norm)}]; ids: {"doi"|"pmid"|"pmcid": {değer: work_id}}.
    Sonuç: {work_id, method, score, alternatives: [work_id]} (eşleşme yoksa work_id None)."""
    for kind, values in (("doi", info["dois"]), ("pmcid", info["pmcids"]), ("pmid", info["pmids"])):
        for v in values:
            w = ids.get(kind, {}).get(v.lower() if kind == "doi" else v.upper() if kind == "pmcid" else v)
            if w:
                return {"work_id": w, "method": kind, "score": 1.0, "alternatives": []}
    head, meta, name = info["head"], info["meta_title"], info["name"]
    titled = [c for c in cands if c["title"] and len(c["title"].split()) >= MIN_TITLE_WORDS]
    # başlık ilk sayfada (en uzun eşleşen; aynı uzunlukta birden çoksa öneri)
    hits = [c for c in titled if c["title"] in head] if head else []
    if hits:
        hits.sort(key=lambda c: -len(c["title"]))
        best = hits[0]
        same = [c["work_id"] for c in hits[1:] if len(c["title"]) == len(best["title"])]
        return {"work_id": best["work_id"], "method": "title", "score": 0.95 if not same else 0.6,
                "alternatives": [c["work_id"] for c in hits[1:4]], "ambiguous": bool(same)}
    if meta and len(meta.split()) >= MIN_TITLE_WORDS:
        hit = next((c for c in titled if c["title"] == meta), None)
        if hit:
            return {"work_id": hit["work_id"], "method": "title", "score": 0.95, "alternatives": []}
    if name and len(name.split()) >= MIN_TITLE_WORDS:
        hits = [c for c in titled if c["title"].startswith(name) or name.startswith(c["title"])]
        if hits:
            hits.sort(key=lambda c: -len(c["title"]))
            return {"work_id": hits[0]["work_id"], "method": "filename", "score": 0.85,
                    "alternatives": [c["work_id"] for c in hits[1:4]]}
    # benzer başlık: başlığın anlamlı kelimelerinin çoğu ilk sayfada (satır sonu / tire / özel karakter farkları)
    if head:
        words = set(head.split())
        scored = []
        for c in titled:
            ws = c.get("words") or _words(c["title"])
            if len(ws) < 5:
                continue
            f = sum(w in words for w in ws) / len(ws)
            if f >= FUZZY_MIN:
                scored.append((f, len(ws), c["work_id"]))
        if scored:
            scored.sort(reverse=True)
            f, _, w = scored[0]
            return {"work_id": w, "method": "title_fuzzy", "score": round(0.8 * f, 3),
                    "alternatives": [x[2] for x in scored[1:4]]}
    return {"work_id": None, "method": None, "score": 0.0, "alternatives": []}


def certain(result: dict) -> bool:
    return bool(result.get("work_id")) and result.get("method") in CERTAIN and not result.get("ambiguous")
