"""Kaynaktan bağımsız kayıt mantığı: veritabanına yazılan türetilmiş alanlar,
başlık biçimi, eşleştirme anahtarları ve aynı eserin kayıtlarının birleştirilmesi.

Her yeni kaynak yalnızca Source.summarize / to_bibtex / identifiers sağlar; bu
modül tüm kaynaklara aynı kuralları uygular.
"""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata

from lang import normalize as normalize_lang
from lang import record_language
import pubtypes
from sources import SOURCES

# --------------------------------------------------------------------------- #
# Başlık biçimi: "Capitalize Each Word"
# --------------------------------------------------------------------------- #
_ALPHA_RUN = re.compile(r"[^\W\d_]+(?:['’][^\W\d_]+)*")


def _is_greek(ch: str) -> bool:
    return "Ͱ" <= ch <= "Ͽ" or "ἀ" <= ch <= "῿"


def title_case(text: str | None, lang: str | None = None) -> str | None:
    """Her kelimenin ilk harfini büyütür.

    - İçinde büyük harf olan kelimeler (SIRS, mRNA, pH, McDonald) olduğu gibi kalır.
    - Rakamla bitişik harf dizileri (p53, 2nd, IL6) ve Yunan harfleri (α, β) değişmez.
    - Tire ile ayrılan parçalar ayrı kelime sayılır (sepsis-induced -> Sepsis-Induced).
    - Tamamı büyük harfle yazılmış başlıklar önce küçültülür (SEPSIS IN CHILDREN ->
      Sepsis In Children).
    - Türkçe kayıtlarda i -> İ.
    """
    if not text:
        return text
    turkish = normalize_lang(lang) == "tr"
    letters = [c for c in text if c.isalpha()]
    if len(text.split()) >= 3 and letters and all(not c.islower() for c in letters):
        # Python'da "İ".lower() birleşik nokta (i̇) üretir; Türkçede I → ı, İ → i
        text = (text.replace("I", "ı") if turkish else text).replace("İ", "i").lower()

    def fix(m: re.Match) -> str:
        word, start, end = m.group(0), m.start(), m.end()
        if word != word.lower() or _is_greek(word[0]):
            return word
        if (start > 0 and text[start - 1].isdigit()) or (end < len(text) and text[end].isdigit()):
            return word
        first = "İ" if turkish and word[0] == "i" else word[0].upper()
        return first + word[1:]

    return _ALPHA_RUN.sub(fix, text)


# --------------------------------------------------------------------------- #
# Eşleştirme anahtarları
# --------------------------------------------------------------------------- #
def normalize_text(text: str | None) -> str:
    """Karşılaştırma için: aksanlar ve noktalama atılır, küçük harf, tek boşluk."""
    if not text:
        return ""
    text = unicodedata.normalize("NFKD", text)
    text = "".join(c for c in text if not unicodedata.combining(c))
    return re.sub(r"\s+", " ", re.sub(r"[^\w]+", " ", text.lower())).strip()


def first_author_key(meta: dict) -> str:
    creators = meta.get("creators") or []
    if creators:
        c = creators[0]
        return normalize_text(c.get("family") or c.get("name"))
    authors = meta.get("authors") or []
    return normalize_text(authors[0].split()[-1]) if authors else ""


# --------------------------------------------------------------------------- #
# Kayıttan türetilen alanlar
# --------------------------------------------------------------------------- #
# --------------------------------------------------------------------------- #
# Yayınlar arası ilişkiler (ön baskı ↔ yayımlanmış sürüm, düzeltme, geri çekme)
# --------------------------------------------------------------------------- #
# Kaynaklar summarize çıktısında isteğe bağlı olarak şunları verir:
#   retracted: bool                      — yayın geri çekilmiş
#   relations: [{kind, dir, doi?, pmid?}] — kind: preprint | correction | retraction | concern | version;
#     dir "to": bu kayıt karşı tarafın SONRAKİ halidir (yayımlanmış sürüm / bildirim), karşı taraf öncekidir;
#     dir "from": karşı taraf bu kaydın sonraki hali / bildirimidir.
# Kaynaktan bağımsız olarak başlıktan da çıkarım yapılır (aşağıda).
RELATION_KINDS = ("preprint", "correction", "retraction", "concern", "version")
_RETRACTED_TITLE = re.compile(r"^\s*(retracted( article)?|withdrawn|retraction of)\s*[:.\-]|\[retracted\]", re.I)
_NOTICE_TITLE = [
    ("retraction", re.compile(r"^\s*(retraction( notice| note| statement)?|notice of retraction)\b\s*(to|for|of|:|-)", re.I)),
    ("correction", re.compile(r"^\s*(correction|corrigendum|erratum|errata|correction notice)"
                              r"(\s+to\b|\s+for\b|\s*:|\s+-\s|\s*$)", re.I)),
    ("concern", re.compile(r"^\s*(expression of concern|editorial expression of concern)\b", re.I)),
]


def mark_relations(meta: dict) -> None:
    """meta'ya başlıktan çıkarılan bilgileri ekler: retracted (başlıkta 'Retracted:' vb.) ve
    notice (bu kayıt bir geri çekme / düzeltme / endişe bildirimi ise türü)."""
    title = meta.get("title") or ""
    if _RETRACTED_TITLE.search(title):
        meta["retracted"] = True
    label = (meta.get("type_label") or "").lower()
    notice = None
    if "geri çekme bildirimi" in label:
        notice = "retraction"
    elif "düzeltme" in label:
        notice = "correction"
    else:
        notice = next((k for k, rx in _NOTICE_TITLE if rx.search(title)), None)
    if notice and not _RETRACTED_TITLE.search(title):
        meta["notice"] = notice
    meta["relations"] = [r for r in meta.get("relations") or [] if r.get("kind") in RELATION_KINDS
                         and r.get("dir") in ("to", "from") and (r.get("doi") or r.get("pmid"))]
    if not meta["relations"]:
        meta.pop("relations")
    meta["is_preprint"] = "baskı" in label or "preprint" in label


def apply_edit(meta: dict, field: str, value) -> None:
    """Elle düzeltmeyi özete uygular (yazarlar "Ad Soyad" listesidir; creators da güncellenir)."""
    meta[field] = value
    if field == "authors":
        creators = []
        for name in value or []:
            if "," in name:
                family, _, given = name.partition(",")
            else:
                given, _, family = name.rpartition(" ")
            creators.append({"family": family.strip() or None, "given": given.strip() or None, "name": None})
        meta["creators"] = creators
        meta["authors"] = [" ".join(x for x in (c["given"], c["family"]) if x) for c in creators]


def derive(source_id: str, item: dict, used_keys: set | None = None,
           language: str | None = None):
    """Kaynağın ham kaydından veritabanına yazılacak alanlar:
    (meta, bibtex, identifiers, keys). keys: language (kaynak bildirmiyorsa tahmin;
    verilen language yeniden tahmin yapılmasını önler), norm_title, first_author."""
    source = SOURCES[source_id]
    meta = source.summarize(item)
    for key in ("subjects", "authors", "issn", "isbn"):  # kaynaklardan gelen listelerde boş değerler ayıklanır
        if isinstance(meta.get(key), list):
            meta[key] = [x for x in meta[key] if isinstance(x, str) and x.strip()]
    if source.is_retracted(item) or (meta.get("type_label") or "").lower() == "geri çekilmiş yayın":
        meta["retracted"] = True
    meta["source_type"] = meta.get("type_label")          # kaynağın kendi etiketi
    # iki eksen: yayın türü (type_label) ve çalışma türü (design_label) + güvenilirlik
    meta.update(pubtypes.classify(meta.get("type_label"), source_id, source.design_terms(item) if source.type_reliable
                                  else None, source.type_reliable))
    meta["type_group"] = pubtypes.group_of(meta.get("type_label"))
    rels = source.relations(item)
    if rels:
        meta["relations"] = rels
    lang = language if language is not None else record_language(meta)
    meta["title"] = title_case(meta.get("title"), meta.get("language") or lang)
    bibtex = source.to_bibtex(item, used_keys if used_keys is not None else set(),
                              overrides={"title": meta["title"]})
    mark_relations(meta)
    keys = {"language": lang, "norm_title": normalize_text(meta.get("title")),
            "first_author": first_author_key(meta)}
    return meta, bibtex, source.identifiers(meta), keys


def merge_meta(metas: list[dict]) -> dict:
    """Aynı esere bağlı kayıtların özetlerini birleştirir. İlk özet esas alınır;
    eksik alanlar diğerlerinden doldurulur. Özetin en uzunu, konuların birleşimi ve
    atıf sayısının en büyüğü kullanılır."""
    if not metas:
        return {}
    merged = dict(metas[0])
    for other in metas[1:]:
        for key, value in other.items():
            if merged.get(key) in (None, "", []) and value not in (None, "", []):
                merged[key] = value
    abstracts = [m.get("abstract") for m in metas if m.get("abstract")]
    if abstracts:
        merged["abstract"] = max(abstracts, key=len)
    subjects = []
    for m in metas:
        for s in m.get("subjects") or []:
            if s not in subjects:
                subjects.append(s)
    merged["subjects"] = subjects
    cited = [m["cited_by"] for m in metas if isinstance(m.get("cited_by"), int)]
    merged["cited_by"] = max(cited) if cited else None
    return merged


# Elle düzeltilen alanların BibTeX karşılıkları
EDIT_TO_BIBTEX = {"year": "year", "container": "journal", "volume": "volume", "issue": "number",
                  "pages": "pages", "publisher": "publisher", "url": "url", "language": "language"}


def bibtex_overrides(meta: dict, edited=()) -> dict:
    """Birleştirilmiş özetten, esas kaydın BibTeX'ine eklenecek/değiştirilecek alanlar.
    edited: elle düzeltilen alanlar (bunlar da BibTeX'e yansıtılır)."""
    extra = {}
    for field in edited:
        if field in EDIT_TO_BIBTEX and meta.get(field) not in (None, ""):
            value = str(meta[field])
            extra["!" + EDIT_TO_BIBTEX[field]] = value.replace("-", "--", 1) if field == "pages" and "--" not in value else value
        if field == "authors":
            extra["!author"] = " and ".join(
                f"{c['family']}, {c['given']}" if c.get("given") else (c.get("family") or c.get("name") or "")
                for c in meta.get("creators") or [])
    if "title" in edited:
        extra["!title"] = meta.get("title")
    return {**extra,
        "title": meta.get("title"),
        "doi": meta.get("doi"),
        "pmid": meta.get("pmid"),
        "pmcid": meta.get("pmcid"),
        "abstract": (meta.get("abstract") or "").replace("\n", " ") or None,
        "keywords": ", ".join(dict.fromkeys((meta.get("subjects") or []) + (meta.get("tags") or []))) or None,
    }


def export_meta(row: dict) -> dict:
    """Dışa aktarma için bir kaydın özeti ve veritabanındaki başlık biçimi. 3.2.1: kayıtta saklanan özet (meta) kullanılır:
    derive ile aynı özet ve sınıflamadır, kural değişince açılışta yeniden üretilir (DERIVE_VERSION). Eskiden her kaydın
    ham verisi okunup yeniden özetleniyordu (büyük dışa aktarmada süre ve belleğin çoğu). meta yoksa ham veriden."""
    source = SOURCES.get(row["source"])
    if row.get("meta") is not None:
        meta = dict(row["meta"])
    else:
        meta = source.summarize(row["raw"]) if source else {}
    if source and row.get("meta") is None:
        meta.update(pubtypes.classify(meta.get("type_label"), row["source"],
                                      source.design_terms(row["raw"]) if source.type_reliable else None, source.type_reliable))
    meta["language"] = row.get("language") or meta.get("language") or None
    meta["title"] = title_case(meta.get("title"), meta.get("language"))
    return meta


# --------------------------------------------------------------------------- #
# Tekrarlanan aramalar
# --------------------------------------------------------------------------- #
def normalize_query(keywords: str) -> str:
    return re.sub(r"\s+", " ", (keywords or "").strip().lower())


def search_fingerprint(source_id: str, keywords: str, options: dict) -> str | None:
    """Kaynak + sorgu + sonucu etkileyen filtrelerden aramanın parmak izi. Yıl
    aralığı dahil değildir; kapsam ayrıca karşılaştırılır."""
    source = SOURCES.get(source_id)
    if not source:
        return None
    try:
        opts = source.clean_options(options or {})
    except ValueError:
        opts = dict(options or {})
    opts = {k: v for k, v in sorted(opts.items())
            if k not in source.fingerprint_ignore and v not in (None, "")}
    data = json.dumps({"s": source_id, "q": normalize_query(keywords), "o": opts},
                      sort_keys=True, ensure_ascii=False)
    return hashlib.sha1(data.encode()).hexdigest()


