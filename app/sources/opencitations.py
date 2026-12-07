"""OpenCitations Meta: açık bibliyografik metadata (veri tamamlama kaynağı; arama sayfasında yok).

Kasım 2026, canlı API'de doğrulandı:
- GET https://api.opencitations.net/meta/v1/metadata/doi:A__doi:B__pmid:C → JSON dizi; bulunamayan
  kimlikler sessizce atlanır. Alanlar: id ("doi:… pmid:… openalex:… omid:…"), title, author ("Soyad, Ad
  [orcid:… omid:…]; …"), pub_date (YYYY[-MM[-DD]]), venue ("Dergi [issn:… issn:…]"), volume, issue,
  page, type ("journal article"…), publisher ("Ad [crossref:…]"), editor.
- Anahtar gerekmez; erişim belirteci (opencitations.net/accesstoken) isteğe bağlıdır ve
  "authorization" başlığıyla gönderilir. Hız sınırı başlığı yok: Kasghar 0,5 sn arayla, 50 kimlik/istek.
Özet ve atıf sayısı vermez (atıf sayıları Index API'sinde, kimlik başına ayrı istekle).
"""

from __future__ import annotations

import re
import urllib.parse

from common import Progress, RateLimiter, http_get_json
from sources.base import Field
from sources.imported import ImportedSource
from version import __version__

META_URL = "https://api.opencitations.net/meta/v1/metadata/"
BATCH = 50
BRACKETS = re.compile(r"\s*\[([^\]]*)\]\s*$")
# OpenCitations türü -> CSL türü (ImportedSource eşlemesiyle BibTeX ve Türkçe etiket)
TYPES = {"journal article": "article-journal", "proceedings article": "paper-conference", "book": "book",
         "edited book": "book", "monograph": "book", "book chapter": "chapter", "book part": "chapter",
         "book section": "chapter", "reference entry": "entry", "dissertation": "thesis", "report": "report",
         "dataset": "dataset", "standard": "standard", "web content": "webpage", "posted content": "manuscript"}


def split_ids(text: str) -> dict:
    out = {}
    for tok in (text or "").split():
        kind, _, value = tok.partition(":")
        if value and kind not in out:
            out[kind] = value
    return out


def strip_ids(text: str) -> tuple[str, dict]:
    """"Ad [issn:… crossref:…]" -> ("Ad", {"issn": [...], ...})."""
    m = BRACKETS.search(text or "")
    ids: dict[str, list] = {}
    if m:
        for tok in m.group(1).split():
            kind, _, value = tok.partition(":")
            ids.setdefault(kind, []).append(value)
        text = text[:m.start()]
    return (text or "").strip(), ids


class OpenCitationsSource(ImportedSource):
    id = "opencitations"
    name = "OpenCitations"
    abbr = "OC"
    tagline = "Açık bibliyografik metadata (veri tamamlama)"
    description = ("OpenCitations Meta: Crossref, PubMed, ORCID ve diğer açık kaynaklardan derlenmiş bibliyografik "
                   "metadata (başlık, ORCID'li yazarlar, tarih, dergi ve ISSN, cilt/sayı/sayfa, yayıncı). Eksik "
                   "metadata tamamlamada ücretsiz ilk adımlardan biri olarak kullanılır; arama kaynağı değildir.")
    homepage = "https://opencitations.net"
    searchable = False
    cost = 0
    credentials_optional = True
    settings_fields = [Field("access_token", "OpenCitations erişim belirteci (isteğe bağlı)", "secret",
                             help="opencitations.net/accesstoken adresinden ücretsiz alınır; yoğun kullanımda "
                                  "önerilir. Boş bırakılabilir.")]
    type_terms = {"journal article": "Dergi makalesi", "proceedings article": "Bildiri", "book": "Kitap",
                  "book chapter": "Kitap bölümü", "dissertation": "Tez", "report": "Rapor", "dataset": "Veri seti",
                  "posted content": "Ön baskı (preprint)", "(diğerleri)": "Diğer"}

    # --- OpenCitations kaydı -> içe aktarma biçimi (ImportedSource.summarize / to_bibtex bunu kullanır) ---
    @staticmethod
    def to_item(oc: dict) -> dict:
        ids = split_ids(oc.get("id"))
        authors = []
        for part in (oc.get("author") or "").split(";"):
            name, _ = strip_ids(part.strip())
            if not name:
                continue
            if "," in name:
                family, given = (x.strip() for x in name.split(",", 1))
                authors.append({"family": family, "given": given or None})
            else:
                authors.append({"literal": name})
        venue, venue_ids = strip_ids(oc.get("venue") or "")
        publisher, _ = strip_ids(oc.get("publisher") or "")
        date = [int(x) for x in re.findall(r"\d+", oc.get("pub_date") or "")[:3]]
        kind = (oc.get("type") or "").lower()
        return {"title": oc.get("title") or None, "authors": authors, "year": date[0] if date else None,
                "month": date[1] if len(date) > 1 else None, "day": date[2] if len(date) > 2 else None,
                "container": venue or None, "volume": oc.get("volume") or None, "issue": oc.get("issue") or None,
                "pages": oc.get("page") or None, "publisher": publisher or None, "issn": venue_ids.get("issn") or [],
                "isbn": venue_ids.get("isbn") or [], "doi": (ids.get("doi") or "").lower() or None,
                "pmid": ids.get("pmid"), "pmcid": ids.get("pmcid"), "type": TYPES.get(kind, "document")}

    def summarize(self, item):
        meta = super().summarize(self.to_item(item))
        if (item.get("type") or "").lower() == "posted content":
            meta["type_label"] = "Ön baskı (preprint)"
        return meta

    def to_bibtex(self, item, used_keys, overrides=None):
        # ImportedSource.to_bibtex içinde summarize yeniden çağrılır: dönüştürülmüş kayıtla düz sınıfınki
        return ImportedSource.to_bibtex(_PLAIN, self.to_item(item), used_keys, overrides)

    def item_id(self, item):
        ids = split_ids(item.get("id"))
        return ("omid:" + ids["omid"]) if ids.get("omid") else super().item_id(self.to_item(item))

    # --- istekler ---
    def lookup(self, ids: list[str], settings: dict, progress: Progress) -> list[dict]:
        """Kimliklerle ("doi:…", "pmid:…") toplu sorgu; bulunan kayıtlar."""
        headers = {"User-Agent": f"Kasghar/{__version__} (Python urllib)"}
        if settings.get("access_token"):
            headers["authorization"] = settings["access_token"]
        limiter = RateLimiter(self.id, default_interval=0.5, use_headers=False)
        out = []
        for i in range(0, len(ids), BATCH):
            path = "__".join(urllib.parse.quote(x, safe=":/") for x in ids[i:i + BATCH])
            out += http_get_json(META_URL + path, headers, limiter, progress, self.name) or []
        return out

    def check(self, settings):
        got = self.lookup(["doi:10.1038/nature12373"], settings, Progress())
        if not got:
            from common import SourceError
            raise SourceError("OpenCitations örnek kaydı döndürmedi.")
        return "Bağlantı başarılı (OpenCitations Meta)." + (" Erişim belirteci kullanılıyor." if settings.get("access_token") else "")


_PLAIN = ImportedSource()
