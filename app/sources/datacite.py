"""DataCite kaynağı (REST API: https://api.datacite.org/dois). Yalnızca veri tamamlama (searchable=False).

DataCite, Crossref dışındaki DOI'leri kaydeder: arXiv ön baskıları, Zenodo, Figshare, Dryad, kurum depoları,
veri setleri. Bu DOI'lerin metadatası Crossref'te yoktur; eksik metadata tamamlamada DOI ile (doi:("a" OR "b"…),
50 DOI / istek) aranır. Anahtar gerekmez; Kasım 2026'da canlı denendi (0,4 sn / istek).
"""

from __future__ import annotations

import urllib.parse

from bibtex import apply_overrides, bib_escape, clean_text, make_key, render_entry
from common import Progress, RateLimiter, http_get_json
from sources.base import Source
from version import __version__

API_URL = "https://api.datacite.org/dois"
BATCH = 50
# resourceTypeGeneral -> Türkçe tür etiketi (pubtypes sözlüğüne eşlenir)
TYPE_LABELS = {"Preprint": "Ön baskı (preprint)", "Dataset": "Veri seti", "JournalArticle": "Dergi makalesi",
               "Text": "Dergi makalesi", "Book": "Kitap", "BookChapter": "Kitap bölümü", "ConferencePaper": "Bildiri",
               "Dissertation": "Tez", "Report": "Rapor", "Software": "Diğer", "Other": "Diğer"}


class DataCiteSource(Source):
    cost = 0
    id = "datacite"
    name = "DataCite"
    abbr = "DC"
    tagline = "Ön baskı, depo ve veri seti DOI'leri"
    description = ("Crossref dışındaki DOI kayıt kuruluşu: arXiv ön baskıları, Zenodo, Figshare, Dryad ve kurum depoları ile "
                   "veri setleri. Eksik metadata tamamlamada bu DOI'lerin başlık, yazar, yıl, özet ve tür bilgisi buradan alınır.")
    homepage = "https://support.datacite.org/docs/api"
    searchable = False
    credentials_optional = True
    type_terms = dict(TYPE_LABELS)
    type_note = "DataCite'ın resourceTypeGeneral alanı."
    facts = ["Yalnızca veri tamamlama: DOI ile 50'şerli toplu sorgu; anahtar gerekmez."]

    def _request(self, progress: Progress):
        headers = {"User-Agent": f"Kasghar/{__version__} (Python urllib)", "Accept": "application/vnd.api+json"}
        limiter = RateLimiter(self.id, default_interval=0.3, use_headers=False)
        return lambda params: http_get_json(f"{API_URL}?{urllib.parse.urlencode(params)}", headers, limiter, progress, self.name)

    def by_doi(self, dois: list[str], settings: dict, progress: Progress) -> list[dict]:
        request, out = self._request(progress), []
        for i in range(0, len(dois), BATCH):
            part = dois[i:i + BATCH]
            data = request({"query": "doi:(" + " OR ".join(f'"{d}"' for d in part) + ")", "page[size]": BATCH})
            out += data.get("data") or []
        return out

    def count(self, query, settings):
        raise NotImplementedError

    def fetch(self, query, settings, progress, start=0):
        raise NotImplementedError

    def check(self, settings):
        got = self.by_doi(["10.48550/arxiv.2101.00001"], settings, Progress())
        return "Bağlantı başarılı." if got else "Bağlantı kuruldu ama örnek DOI bulunamadı."

    def summarize(self, item):
        a = item.get("attributes") or {}
        creators, authors = [], []
        for c in a.get("creators") or []:
            fam, giv = clean_text(c.get("familyName") or ""), clean_text(c.get("givenName") or "")
            name = clean_text(c.get("name") or "") or " ".join(x for x in (giv, fam) if x)
            if not name:
                continue
            if fam:
                creators.append({"family": fam, "given": giv or None, "name": None})
                authors.append(" ".join(x for x in (giv, fam) if x))
            else:
                creators.append({"family": None, "given": None, "name": name})
                authors.append(name)
        title = next((clean_text(t.get("title") or "") for t in a.get("titles") or [] if not t.get("titleType")), None) \
            or next((clean_text(t.get("title") or "") for t in a.get("titles") or []), None)
        abstract = next((clean_text(d.get("description") or "") for d in a.get("descriptions") or []
                         if d.get("descriptionType") == "Abstract"), None)
        rtype = (a.get("types") or {}).get("resourceTypeGeneral") or "Other"
        label = TYPE_LABELS.get(rtype, "Diğer")
        cont = a.get("container") or {}
        doi = (a.get("doi") or "").lower() or None
        bib = {"Ön baskı (preprint)": "misc", "Veri seti": "misc", "Kitap": "book", "Kitap bölümü": "incollection",
               "Bildiri": "inproceedings", "Tez": "phdthesis", "Rapor": "techreport"}.get(label, "article")
        rights = [r.get("rightsUri") or r.get("rights") for r in a.get("rightsList") or []]
        return {
            "title": title or None, "authors": authors, "creators": creators, "year": a.get("publicationYear"),
            "published": next((d.get("date") for d in a.get("dates") or [] if d.get("dateType") == "Issued"), None)
                         or (str(a["publicationYear"]) if a.get("publicationYear") else None),
            "container": clean_text(cont.get("title") or "") or (a.get("publisher") if label == "Ön baskı (preprint)" else None),
            "entry_type": bib, "type_label": label, "csl_type": {"misc": "article", "book": "book"}.get(bib, "article-journal"),
            "language": (a.get("language") or "")[:2].lower() or None, "doi": doi,
            "url": f"https://doi.org/{doi}" if doi else a.get("url"), "publisher": clean_text(a.get("publisher") or "") or None,
            "volume": cont.get("volume"), "issue": cont.get("issue"), "pages": None, "issn": [], "isbn": [],
            "subjects": [clean_text(s.get("subject") or "") for s in a.get("subjects") or [] if s.get("subject")],
            "abstract": abstract, "cited_by": a.get("citationCount"), "pmid": None, "pmcid": None,
            "is_preprint": label == "Ön baskı (preprint)", "license": next((r for r in rights if r), None),
        }

    def item_id(self, item):
        return (item.get("attributes") or {}).get("doi") or item.get("id")

    def to_bibtex(self, item, used_keys, overrides=None):
        m = self.summarize(item)
        fields: list[tuple[str, str]] = []

        def add(name, value, escape=True):
            if value not in (None, "", []):
                fields.append((name, bib_escape(str(value)) if escape else str(value)))
        names = [bib_escape(f"{c['family']}, {c['given']}" if c.get("given") else c["family"]) if c.get("family")
                 else "{" + bib_escape(c["name"]) + "}" for c in m["creators"]]
        fields.append(("author", " and ".join(names)))
        add("title", m["title"])
        add("journal" if m["entry_type"] == "article" else "howpublished", m["container"])
        add("year", m["year"])
        add("publisher", m["publisher"])
        add("doi", m["doi"], escape=False)
        add("url", m["url"], escape=False)
        add("keywords", ", ".join(m["subjects"]))
        add("abstract", m["abstract"])
        first = m["creators"][0] if m["creators"] else {}
        key = make_key(first.get("family") or first.get("name"), m["year"], m["title"], used_keys)
        return render_entry(m["entry_type"], key, apply_overrides(fields, overrides))
