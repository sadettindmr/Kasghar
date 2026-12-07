"""Literatür taraması: uygunluk ölçütleri (PRISMA "eligibility criteria").

Ölçütler tüm kaynaklar için ortak yazılır. Her kaynak (Source.multi_options) bunları kendi arama
seçeneklerine çevirir ve hangilerini kaynakta uyguladığını, hangilerini hiç uygulayamadığını bildirir.
Kaynağın uygulayamadığı ama Kasghar'ın kayıttan anlayabildiği ölçütler, tüm kayıtlar veritabanına yazılıp
eserler eşitlendikten ve mükerrer kayıtlar tarandıktan sonra eser düzeyinde uygulanır (reject_work); dışlanan
eserler silinmez, nedeniyle işaretlenir (PRISMA'da "otomasyonla uygun değil olarak işaretlenen kayıtlar").
reject: kayıt düzeyinde süzme (tek arama işinde kaydetmeden önce; literatür taraması artık kullanmıyor).

Ölçütler (crit sözlüğü):
  field             title_abstract | title | all       aranan alan
  language          en | tr | de | fr | es | ""        yayın dili
  types             [pubtypes anahtarı, …]              dahil edilecek yayın türleri (boş: hepsi)
  exclude_preprints bool                               ön baskıları dışla
  exclude_retracted bool                               geri çekilmiş yayınları dışla
  require_abstract  bool                               özeti olmayanları dışla
  open_access       bool                               yalnızca açık erişim (yalnızca kaynakta uygulanabilir)
  humans            bool                               yalnızca insan çalışmaları (PubMed MeSH)
  min_citations     int                                en az atıf sayısı
"""

from __future__ import annotations

import pubtypes

# Kaynakta uygulanamıyorsa indirmeden sonra süzülebilen ölçütler
POST_FILTERABLE = ("language", "types", "exclude_preprints", "exclude_retracted", "require_abstract", "min_citations")
LABELS = {
    "field": "Aranan alan", "language": "Dil", "types": "Yayın türü", "exclude_preprints": "Ön baskıları dışla",
    "exclude_retracted": "Geri çekilenleri dışla", "require_abstract": "Özeti olanlar", "open_access": "Açık erişim",
    "humans": "İnsan çalışmaları", "min_citations": "En az atıf",
}


def active(crit: dict) -> set[str]:
    """Seçili (etkin) ölçütler."""
    out = set()
    for k in LABELS:
        v = crit.get(k)
        if k == "field":
            continue
        if v not in (None, "", [], False, 0):
            out.add(k)
    return out


def plan(crit: dict, native: set[str], unsupported: set[str]) -> dict:
    """Ölçütlerin bir kaynakta nasıl uygulanacağı: kaynakta / indirdikten sonra / uygulanamaz."""
    act = active(crit)
    post = {k for k in act - native - unsupported if k in POST_FILTERABLE}
    return {"native": sorted(act & native), "post": sorted(post),
            "unsupported": sorted((act - native - post) | (act & unsupported))}


def reject(meta: dict, keys: dict, crit: dict, skip: set[str] | list[str]) -> str | None:
    """Kayıt ölçütlere uymuyorsa dışlanma nedeni (ölçüt anahtarı), uyuyorsa None.
    skip: bu kaynakta uygulanamayan ölçütler (süzülmez)."""
    skip = set(skip or ())
    if crit.get("language") and "language" not in skip:
        lang = (keys.get("language") or "").lower()
        if lang and lang != crit["language"]:
            return "language"
    types = crit.get("types") or []
    if types and "types" not in skip:
        if pubtypes.type_key(meta.get("type_label")) not in set(types):
            return "types"
    if crit.get("exclude_preprints") and "exclude_preprints" not in skip and meta.get("is_preprint"):
        return "exclude_preprints"
    if crit.get("exclude_retracted") and "exclude_retracted" not in skip and meta.get("retracted"):
        return "exclude_retracted"
    if crit.get("require_abstract") and "require_abstract" not in skip and not meta.get("abstract"):
        return "require_abstract"
    n = crit.get("min_citations")
    if n and "min_citations" not in skip and isinstance(meta.get("cited_by"), int) and meta["cited_by"] < int(n):
        return "min_citations"
    return None


def reject_work(info: dict, crit: dict, skip: set[str] | list[str]) -> str | None:
    """Eser düzeyinde eleme (PRISMA: önce mükerrerler birleştirilir, sonra eleme). info, eserin tüm
    kayıtlarından birleştirilmiş bilgidir: languages, type_labels, has_abstract, cited_by, retracted,
    preprint (yalnızca ön baskı kaydı var). Bilgi yoksa (dil belirlenemedi, tür bilinmiyor, atıf
    gelmedi) eser dışlanmaz: belirsiz kayıtlar elemeye kalır. skip: eserin geldiği kaynaklardan
    birinin zaten kendi aramasında uyguladığı ölçütler (kaynağın sınıflaması esas alınır)."""
    skip = set(skip or ())
    if crit.get("language") and "language" not in skip:
        langs = {x.lower() for x in info.get("languages") or [] if x}
        if langs and crit["language"] not in langs:
            return "language"
    types = set(crit.get("types") or [])
    if types and "types" not in skip:
        # "Diğer" çoğunlukla tanınmayan terimdir: bilinmeyen tür gibi elemeye bırakılır
        keys = {pubtypes.type_key(x) for x in info.get("type_labels") or [] if x} - {None, "other"}
        if keys and not keys & types:
            return "types"
    if crit.get("exclude_preprints") and "exclude_preprints" not in skip and info.get("preprint"):
        return "exclude_preprints"
    if crit.get("exclude_retracted") and "exclude_retracted" not in skip and info.get("retracted"):
        return "exclude_retracted"
    if crit.get("require_abstract") and "require_abstract" not in skip and not info.get("has_abstract"):
        return "require_abstract"
    n = crit.get("min_citations")
    if n and "min_citations" not in skip and isinstance(info.get("cited_by"), int) and info["cited_by"] < int(n):
        return "min_citations"
    return None
