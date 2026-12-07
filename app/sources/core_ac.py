"""CORE (core.ac.uk): kurumsal depolar ve açık erişim dergilerinden toplanan yayınlar ve tam metinleri.

API v3 (https://api.core.ac.uk/v3, belgeler: api.core.ac.uk/docs/v3):
- GET search/works?q=…&limit≤100&scroll=true → {totalHits, scrollId, results[]}; sonraki sayfalar
  scrollId ile. Sorgu: title:"…", abstract:"…", fullText:"…", doi:"…", yearPublished>=2016, AND/OR/NOT.
- Kayıt: id, title, abstract, authors[{name}], yearPublished, publishedDate, doi, downloadUrl, fullText,
  language{code}, documentType, publisher, journals[{title, identifiers}], identifiers, pubmedId,
  citationCount, fieldOfStudy.
- Anahtar: "Authorization: Bearer …" (core.ac.uk/services/api, ücretsiz kayıt). Anahtarsız istek
  pratikte kullanılamıyor (Kasım 2026'da denendi: 10 jeton, 429'da pencere 10 dk uzuyor).
- Hız sınırı başlıkları: X-RateLimit-Limit / -Remaining / -Retry-After (ISO zaman damgası).
Anahtarlı canlı yanıt Kasghar geliştirilirken doğrulanamadı (anahtar e-postayla kayıt gerektirir);
alanlar belgelere göredir, anahtar girilince Bağlantıyı test et ile doğrulanır.
"""

from __future__ import annotations

import re
import urllib.parse

from bibtex import apply_overrides, bib_escape, clean_text, make_key, render_entry
from common import FRIENDLY, Progress, RateLimiter, SourceError, _parse_iso_wait, http_get_json
from sources.base import Field, SearchQuery, Source
from version import __version__

API = "https://api.core.ac.uk/v3/"
PAGE = 100
FIELDS = {"title_abstract": ("title", "abstract"), "title": ("title",), "fulltext": ("title", "abstract", "fullText")}
DOC_TYPES = {"thesis": "Tez", "presentation": "Sunum", "slides": "Sunum", "research": "Araştırma çıktısı",
             "conference": "Bildiri", "book": "Kitap"}


def _fatal(code: int, body: str) -> str | None:
    if code in (401, 403):
        return "CORE API anahtarı geçersiz veya eksik (Admin > Ayarlar > Kaynaklar > CORE)."
    if code == 400:
        return FRIENDLY["query"].format(name="CORE")
    return None


def core_query(text: str, field: str) -> str:
    """Kullanıcı sorgusu CORE alanlarıyla: AND/OR/NOT, tırnak ve alan: içeriyorsa olduğu gibi gönderilir."""
    text = text.strip()
    if re.search(r'\b(AND|OR|NOT)\b|"|\w+:', text):
        if field == "fulltext":
            return text
        return " OR ".join(f"{f}:({text})" for f in FIELDS.get(field, FIELDS["title_abstract"]))
    return " OR ".join(f'{f}:({text})' for f in FIELDS.get(field, FIELDS["title_abstract"]))


class CORESource(Source):
    id = "core"
    name = "CORE"
    abbr = "CO"
    tagline = "Açık erişim depoları ve tam metinler"
    description = ("CORE: dünyadaki kurumsal depolar ve açık erişim dergilerinden toplanan yayınlar; büyük kısmının "
                   "tam metni vardır. Hem arama kaynağı hem de tam metin / özet tamamlama kaynağıdır.")
    homepage = "https://core.ac.uk"
    cost = 1
    requires_key = True
    page_size = PAGE
    settings_fields = [Field("api_key", "CORE API anahtarı", "secret",
                             help="core.ac.uk/services/api adresinden ücretsiz kayıtla alınır. Anahtarsız istekler "
                                  "çok kısa sürede sınıra takılır.")]
    search_options = [
        Field("field", "Aranan alan", "select", default="title_abstract",
              options=[("title_abstract", "Başlık ve özet"), ("title", "Yalnızca başlık"),
                       ("fulltext", "Başlık, özet ve tam metin")]),
        Field("has_fulltext", "Yalnızca tam metni olanlar", "select", default="",
              options=[("", "Hayır"), ("yes", "Evet")]),
    ]
    facts = [
        "Kapsam: kurumsal depolar (tezler, makalelerin depo kopyaları, raporlar) ve açık erişim dergileri; "
        "kayıtların önemli bir kısmının tam metni CORE'da bulunur.",
        "Arama alanları: başlık ve özet, yalnızca başlık veya tam metin. AND / OR / NOT ve \"ifade\" yazılabilir.",
        "API anahtarı gerekir (ücretsiz kayıt). Hız sınırı yanıt başlıklarından okunur; sınır dolunca CORE'un "
        "bildirdiği süre beklenir.",
        "Tam metin indirmede ve özet tamamlamada da kullanılır (Admin > Ayarlar > Tam metin).",
    ]
    type_terms = {**DOC_TYPES, "(dergi bilgisi olan diğerleri)": "Dergi makalesi", "(diğerleri)": "Diğer"}
    supports_incremental = False

    # --- istekler ---
    def _requester(self, settings: dict, progress: Progress):
        headers = {"User-Agent": f"Kasghar/{__version__} (Python urllib)"}
        if settings.get("api_key"):
            headers["Authorization"] = f"Bearer {settings['api_key']}"
        limiter = RateLimiter(self.id, default_interval=1.0, use_headers=False)

        def request(path: str, params: dict):
            url = API + path + "?" + urllib.parse.urlencode(params)
            data, h = http_get_json(url, headers, limiter, progress, self.name, with_headers=True, fatal=_fatal)
            # Jetonlar bittiyse CORE'un bildirdiği ana kadar beklenir (sonraki istek bu süreye uyar)
            if str(h.get("X-RateLimit-Remaining") or "1") == "0":
                wait = _parse_iso_wait(h.get("X-RateLimit-Retry-After"))
                if wait:
                    limiter.cooldown(wait)
            self.observe(remaining=h.get("X-RateLimit-Remaining"), limit=h.get("X-RateLimit-Limit"))
            return data
        return request

    def _q(self, query: SearchQuery) -> str:
        o = query.options
        q = f"({core_query(query.keywords, o.get('field') or 'title_abstract')})"
        if query.from_year:
            q += f" AND yearPublished>={int(query.from_year)}"
        if query.to_year:
            q += f" AND yearPublished<={int(query.to_year)}"
        if o.get("has_fulltext") == "yes":
            q += " AND _exists_:fullText"
        return q

    def count(self, query, settings):
        data = self._requester(settings, Progress())("search/works", {"q": self._q(query), "limit": 1})
        return int(data.get("totalHits") or 0)

    def fetch(self, query, settings, progress, start=0):
        request = self._requester(settings, progress)
        data = request("search/works", {"q": self._q(query), "limit": PAGE, "scroll": "true"})
        total = int(data.get("totalHits") or 0)
        target = self.target_of(total, self.cap(query.max_results))
        progress.start(total, target)
        seen = 0
        while True:
            items = (data.get("results") or [])[: target - seen]
            for item in items:
                seen += 1
                item.pop("fullText", None)  # tam metin kayıt verisine yazılmaz (tam metin adımında alınır)
                if seen > start:
                    yield item
            progress.advance(seen)
            if seen >= target or not items or not data.get("scrollId"):
                break
            progress.sleep(0)
            data = request("search/works", {"scrollId": data["scrollId"], "limit": PAGE})
        progress.finish()

    def by_doi(self, dois: list[str], settings: dict, progress: Progress, keep_fulltext: bool = False) -> list[dict]:
        """DOI'lerle toplu sorgu (veri tamamlama / tam metin)."""
        request = self._requester(settings, progress)
        out = []
        for i in range(0, len(dois), 20):
            part = dois[i:i + 20]
            data = request("search/works", {"q": " OR ".join(f'doi:"{d}"' for d in part), "limit": len(part) * 3})
            for item in data.get("results") or []:
                if not keep_fulltext:
                    item.pop("fullText", None)
                out.append(item)
        return out

    def check(self, settings):
        if not settings.get("api_key"):
            raise SourceError("CORE API anahtarı girilmemiş.")
        data = self._requester(settings, Progress())("search/works", {"q": "title:(sepsis)", "limit": 1})
        return f"Bağlantı başarılı. Örnek sorguda (sepsis, başlık) {int(data.get('totalHits') or 0):,} kayıt.".replace(",", ".")

    def rate_quota(self, settings):
        o = self.observed
        rows = [{"label": "Hız sınırı", "value": "yanıt başlıklarından (X-RateLimit)" if settings.get("api_key")
                 else "anahtarsız kullanılamaz"}]
        if o.get("limit"):
            rows.append({"label": "Kalan jeton", "value": f"{o.get('remaining')} / {o.get('limit')}", "at": o.get("at")})
        return rows

    # --- literatür taraması ---
    def multi_options(self, crit, settings):
        opts = {"field": {"title": "title", "all": "fulltext"}.get(crit.get("field"), "title_abstract")}
        return opts, set(), {"humans"}

    def query_preview(self, query):
        return f"q={self._q(query)}"

    # --- kayıt dönüşümleri ---
    @staticmethod
    def _names(item):
        creators, authors = [], []
        for a in item.get("authors") or []:
            name = clean_text((a or {}).get("name") or "")
            if not name:
                continue
            if "," in name:
                family, given = (x.strip() for x in name.split(",", 1))
            else:
                parts = name.split()
                family, given = parts[-1], " ".join(parts[:-1])
            creators.append({"family": family, "given": given or None, "name": None})
            authors.append(" ".join(x for x in (given, family) if x))
        return creators, authors

    def summarize(self, item):
        creators, authors = self._names(item)
        journal = (item.get("journals") or [{}])[0] or {}
        issn = [str(x).split(":")[-1] for x in journal.get("identifiers") or [] if "issn" in str(x).lower()]
        doc = str(item.get("documentType") or "").lower()
        label = DOC_TYPES.get(doc) or ("Dergi makalesi" if journal.get("title") else "Diğer")
        doi = (item.get("doi") or "").lower() or None
        year = item.get("yearPublished")
        return {
            "title": clean_text(item.get("title") or "") or None, "authors": authors, "creators": creators,
            "year": int(year) if str(year or "").isdigit() else None,
            "published": (item.get("publishedDate") or "")[:10] or None,
            "container": clean_text(journal.get("title") or "") or None,
            "entry_type": "phdthesis" if doc == "thesis" else "article", "type_label": label,
            "csl_type": "thesis" if doc == "thesis" else "article-journal",
            "language": ((item.get("language") or {}).get("code") or None),
            "doi": doi, "url": f"https://core.ac.uk/works/{item['id']}" if item.get("id") else None,
            "publisher": item.get("publisher") or None, "issn": issn, "isbn": [],
            "subjects": [x for x in ([item.get("fieldOfStudy")] if isinstance(item.get("fieldOfStudy"), str)
                                     else item.get("fieldOfStudy") or []) if isinstance(x, str) and x],
            "abstract": clean_text(item.get("abstract") or "") or None,
            "cited_by": item.get("citationCount") if isinstance(item.get("citationCount"), int) else None,
            "pmid": str(item.get("pubmedId")) if item.get("pubmedId") else None, "pmcid": None,
            "oa_url": item.get("downloadUrl") or None,
        }

    def item_id(self, item):
        return f"core:{item['id']}" if item.get("id") else None

    def to_bibtex(self, item, used_keys, overrides=None):
        m = self.summarize(item)
        first = (m["creators"] or [{}])[0].get("family")
        key = make_key(first, m["year"], m["title"], used_keys)
        fields = [("author", " and ".join(bib_escape(f"{c['family']}, {c['given']}" if c.get("given") else c["family"])
                                          for c in m["creators"]))]
        for name, value in (("title", m["title"]), ("journal" if m["entry_type"] == "article" else "school", m["container"]),
                            ("publisher", m["publisher"]), ("year", m["year"]), ("issn", ", ".join(m["issn"])),
                            ("keywords", ", ".join(m["subjects"]))):
            if value not in (None, "", []):
                fields.append((name, bib_escape(str(value))))
        for name, value in (("doi", m["doi"]), ("pmid", m["pmid"]), ("url", m["url"])):
            if value:
                fields.append((name, str(value)))
        if m["abstract"]:
            fields.append(("abstract", bib_escape(m["abstract"])))
        return render_entry(m["entry_type"], key, apply_overrides(fields, overrides))
