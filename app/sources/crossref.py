"""Crossref REST API kaynağı (https://api.crossref.org)."""

from __future__ import annotations

import re
import urllib.parse

from bibtex import MONTHS, apply_overrides, bib_escape, clean_text, make_key, render_entry
from common import Progress, RateLimiter, http_get_json
from sources.base import Field, SearchQuery, Source
from version import __version__

API_URL = "https://api.crossref.org/works"

# Yanıtı küçültmek için yalnızca BibTeX'e gereken alanları iste
SELECT_FIELDS = [
    "DOI", "type", "title", "subtitle", "author", "editor", "container-title",
    "short-container-title", "publisher", "publisher-location", "volume",
    "issue", "page", "article-number", "ISSN", "ISBN", "URL", "abstract",
    "issued", "published", "published-print", "published-online", "event",
    "subject", "is-referenced-by-count", "relation", "update-to", "updated-by",
]
# Crossref güncelleme türleri (update-to / updated-by) ve ilişki türleri → Kasghar ilişki türü
CR_UPDATES = {"retraction": "retraction", "withdrawal": "retraction", "removal": "retraction",
              "correction": "correction", "erratum": "correction", "corrigendum": "correction",
              "expression_of_concern": "concern", "new_version": "version"}
CR_RELATIONS = {"is-preprint-of": ("preprint", "from"), "has-preprint": ("preprint", "to"),
                "is-version-of": ("version", "to"), "has-version": ("version", "from")}

TYPE_LABELS = {
    "journal-article": "Dergi makalesi", "proceedings-article": "Bildiri",
    "book": "Kitap", "monograph": "Kitap", "edited-book": "Derleme kitap",
    "reference-book": "Başvuru kitabı", "book-chapter": "Kitap bölümü",
    "book-section": "Kitap bölümü", "book-part": "Kitap bölümü",
    "reference-entry": "Başvuru maddesi", "dissertation": "Tez",
    "report": "Rapor", "report-component": "Rapor bölümü",
    "proceedings": "Bildiri kitabı", "posted-content": "Ön baskı (preprint)",
    "dataset": "Veri seti", "standard": "Standart", "peer-review": "Hakem değerlendirmesi",
    "component": "Bileşen", "journal-issue": "Dergi sayısı", "journal": "Dergi",
    "other": "Diğer",
}

# Crossref türü -> CSL türü (CSL JSON dışa aktarma; listede yoksa "document")
CSL_TYPES = {
    "journal-article": "article-journal", "proceedings-article": "paper-conference",
    "book": "book", "monograph": "book", "edited-book": "book", "reference-book": "book",
    "book-chapter": "chapter", "book-section": "chapter", "book-part": "chapter",
    "reference-entry": "entry", "dissertation": "thesis", "report": "report",
    "report-component": "report", "proceedings": "book", "posted-content": "article",
    "dataset": "dataset", "standard": "standard",
}

# Crossref türü -> BibTeX giriş türü
TYPE_MAP = {
    "journal-article": "article",
    "proceedings-article": "inproceedings",
    "book": "book",
    "monograph": "book",
    "edited-book": "book",
    "reference-book": "book",
    "book-chapter": "incollection",
    "book-section": "incollection",
    "book-part": "incollection",
    "reference-entry": "incollection",
    "dissertation": "phdthesis",
    "report": "techreport",
    "report-component": "techreport",
    "proceedings": "proceedings",
    "posted-content": "misc",
    "dataset": "misc",
    "standard": "misc",
}

SEARCH_FIELDS = {
    "all": "query",
    "bibliographic": "query.bibliographic",
    "title": "query.title",
    "author": "query.author",
}


def first(lst):
    return lst[0] if isinstance(lst, list) and lst else None


def get_date_parts(item: dict):
    for key in ("published", "issued", "published-print", "published-online"):
        parts = first((item.get(key) or {}).get("date-parts"))
        if parts and parts[0]:
            return parts
    return None


def format_people(people: list) -> str:
    names = []
    for p in people or []:
        family, given = p.get("family"), p.get("given")
        if family:
            name = f"{family}, {given}" if given else family
            names.append(bib_escape(clean_text(name)))
        elif p.get("name"):  # kurum/ekip yazarları bölünmesin diye süslü parantez
            names.append("{" + bib_escape(clean_text(p["name"])) + "}")
    return " and ".join(names)


class CrossrefSource(Source):
    id = "crossref"
    type_terms = TYPE_LABELS
    type_note = "Crossref'in type alanı (tek değer)."
    name = "Crossref"
    abbr = "CR"
    tagline = "Tüm disiplinler · DOI üst verileri"
    supports_incremental = True  # from-index-date: Crossref'e eklenen veya güncellenen kayıtlar
    description = ("DOI kayıtlı dergi makaleleri, bildiriler, kitaplar ve diğer "
                   "yayınların üst verileri. Özet ve tam metinde arama yapmaz.")
    homepage = "https://www.crossref.org/documentation/retrieve-metadata/rest-api/"
    max_results = None   # cursor ile sınır yok; offset + rows ise en fazla 10.000 (OFFSET_MAX)
    OFFSET_MAX = 10000
    page_size = 500      # Crossref üst sınırı 1000

    facts = [
        "Kayıt sınırı yok: tüm sonuçlar cursor ile indirilir. Yalnızca bir kısmı seçilen önceliğe göre "
        "indirilecekse ilk 10.000 kayıt sıralanabilir (Crossref sınırı); daha büyük kısmi indirmeler sıralamasız alınır.",
        "Yalnızca üst verilerde arar: başlık, yazar, dergi/kitap adı, yayıncı, DOI. "
        "Özet ve tam metinde arama yapmaz.",
        "Hız sınırı: e-posta girilmezse saniyede 1, girilirse 3 istek; her istekte "
        "500 kayıt gelir.",
        "Gelen veriler: DOI, yayın türü, yazarlar, dergi, yayın tarihi, cilt/sayı/sayfa, "
        "yayıncı, ISSN/ISBN, konular, atıf sayısı ve (yayıncı sağladıysa) özet.",
        "Dil bilgisi gelmez; başlık ve özetten tahmin edilir. Kapsam: DOI alan her "
        "disiplinden yayın (dergi, kitap, bildiri, ön baskı, veri seti…).",
    ]

    settings_fields = [
        Field("mailto", "E-posta", "email", placeholder="ad@ornek.edu",
              help="Crossref'in 'polite pool' erişimi için. Girilirse saniyede 3, "
                   "girilmezse 1 istek kabul edilir. Boş bırakılırsa Genel sekmesindeki "
                   "iletişim e-postası kullanılır."),
        Field("plus_token", "Metadata Plus API anahtarı", "secret",
              help="Yalnızca ücretli Crossref Metadata Plus aboneliğiniz varsa. "
                   "Boş bırakılabilir."),
    ]

    search_options = [
        Field("field", "Aranacak alan", "select", default="bibliographic", options=[
            ("bibliographic", "Bibliyografik (başlık, yazar, dergi…)"),
            ("title", "Yalnızca başlık"),
            ("author", "Yalnızca yazar"),
            ("all", "Tüm alanlar"),
        ]),
        Field("work_type", "Yayın türü", "select", default="", options=[
            ("", "Tümü"),
            ("journal-article", "Dergi makalesi"),
            ("proceedings-article", "Bildiri"),
            ("book-chapter", "Kitap bölümü"),
            ("book", "Kitap"),
            ("posted-content", "Ön baskı (preprint)"),
            ("dissertation", "Tez"),
            ("report", "Rapor"),
        ]),
        Field("sort", "Kısmi indirmede öncelik", "select", default="relevance",
              help="Sonuçların yalnızca bir kısmı indirilecekse hangilerinin seçileceği.",
              options=[
                  ("relevance", "En alakalı"),
                  ("published", "En yeni"),
                  ("is-referenced-by-count", "En çok atıf alan"),
              ]),
    ]

    # --- API erişimi ---
    def _requester(self, query: SearchQuery | None, settings: dict, progress: Progress):
        """Ortak sorgu parametrelerini ve hız sınırlı istek fonksiyonunu hazırlar."""
        params: dict = {}
        if query:
            opts = query.options
            filters = []
            if query.from_year:
                filters.append(f"from-pub-date:{query.from_year}")
            if query.to_year:
                filters.append(f"until-pub-date:{query.to_year}")
            if opts.get("work_type"):
                filters.append(f"type:{opts['work_type']}")
            if query.since:
                filters.append(f"from-index-date:{query.since}")
            params[SEARCH_FIELDS[opts.get("field") or "bibliographic"]] = query.keywords
            if filters:
                params["filter"] = ",".join(filters)

        mailto = settings.get("mailto")
        if mailto:
            params["mailto"] = mailto  # "polite pool": daha yüksek kullanım sınırı
        headers = {"User-Agent": f"Kasghar/{__version__} (Python urllib"
                                 + (f"; mailto:{mailto})" if mailto else ")")}
        if settings.get("plus_token"):
            headers["Crossref-Plus-API-Token"] = f"Bearer {settings['plus_token']}"
        limiter = RateLimiter(self.id)

        def request(extra, with_headers=False):
            url = f"{API_URL}?{urllib.parse.urlencode({**params, **extra})}"
            result = http_get_json(url, headers, limiter, progress, self.name, with_headers=True)
            h = result[1]
            self.observe(pool=(h.get("x-api-pool") or "").replace("-array", "") or None,
                         limit=h.get("x-rate-limit-limit"), interval=h.get("x-rate-limit-interval"))
            return (result[0]["message"], h) if with_headers else result[0]["message"]

        return params, request

    def count(self, query, settings):
        _, request = self._requester(query, settings, Progress())
        return request({"rows": 0}).get("total-results", 0)

    def count_details(self, query, settings):
        notes = []
        # Crossref sorgusu puanlı serbest metindir: AND / OR / NOT, tırnak ve parantez mantıksal işleç olarak
        # değil kelime olarak değerlendirilir; sonuçlar "en az bir kelimesi geçen" kayıtları da içerir
        if re.search(r'\b(AND|OR|NOT)\b|["()]', query.keywords or ""):
            notes.append("Crossref mantıksal işleçleri (AND / OR / NOT), tırnakları ve parantezleri desteklemez: sorgu "
                         "puanlı serbest metin olarak aranır ve kelimelerden yalnızca biri geçen kayıtlar da gelir. "
                         "Sonuç sayısı bu yüzden diğer kaynaklardan çok daha fazla olabilir; sorguyu sadeleştirin, "
                         "yayın türü / yıl ölçütleriyle daraltın veya sonuçları eleme aşamasında ayıklayın.")
        return self.count(query, settings), notes

    def fetch(self, query, settings, progress, start=0):
        """Kayıtları sayfa sayfa üretir.

        - Tüm sonuçlar alınacaksa cursor kullanılır: Crossref sonuç kümesinin
          tutarlı bir görüntüsünü verir, yineleme veya eksik kayıt olmaz. Bu
          durumda sıralama önemsizdir ve API'ye gönderilmez.
        - Sonuçların bir kısmı (max_results ≤ 10.000) alınacaksa hangi
          kayıtların seçileceğini sıralama belirler; offset kullanılır. Alaka
          puanı eşit kayıtların sırası sayfalar arasında değişebildiğinden bu
          modda az sayıda yineleme/eksik kayıt olabilir.
        """
        params, request = self._requester(query, settings, progress)

        # Önce yalnızca toplam sayıyı sor (rows=0, çok hafif bir istek)
        total = request({"rows": 0}).get("total-results", 0)
        target = self.target_of(total, self.cap(query.max_results))
        # Tümü alınıyorsa ya da hedef offset sınırını aşıyorsa cursor (sıralamasız); devam ederken
        # offset kullanılır, ama offset sınırı aşılacaksa cursor ile baştan gidilip ilk kayıtlar atlanır
        use_cursor = (target == total or target > self.OFFSET_MAX) and (not start or target > self.OFFSET_MAX)
        progress.start(total, target)

        params["select"] = ",".join(SELECT_FIELDS)
        sort = query.options.get("sort") or "relevance"
        if not use_cursor and sort != "relevance":
            params["sort"] = sort
            params["order"] = "desc"

        fetched, cursor = (0 if use_cursor else min(start, target)), "*"
        while fetched < target:
            page = {"rows": min(self.page_size, target - fetched)}
            page.update({"cursor": cursor} if use_cursor else {"offset": fetched})
            msg = request(page)
            items = msg.get("items", [])
            if not items:
                break
            progress.sleep(0)  # iptal noktası
            skip = max(0, min(len(items), start - fetched)) if use_cursor else 0  # devam: atlanacaklar
            yield from items[skip:]
            fetched += len(items)
            progress.advance(fetched)
            cursor = msg.get("next-cursor")
            if use_cursor and not cursor:
                break
        progress.finish()

    def check(self, settings):
        _, request = self._requester(None, settings, Progress())
        msg, headers = request({"rows": 0}, with_headers=True)
        pool = (headers.get("x-api-pool") or "").replace("-array", "")
        limit, interval = headers.get("x-rate-limit-limit"), headers.get("x-rate-limit-interval")
        pool_name = {"public": "genel (public)", "polite": "polite",
                     "plus": "Metadata Plus"}.get(pool, pool or "bilinmiyor")
        text = f"Bağlantı başarılı. Erişim havuzu: {pool_name}"
        if limit and interval:
            text += f", hız sınırı: {limit} istek / {interval}"
        return text + "."

    multi_type_option_key = "work_type"
    multi_type_options = {"journal_article": "journal-article", "conference_paper": "proceedings-article",
                          "book_chapter": "book-chapter", "book": "book", "preprint": "posted-content",
                          "thesis": "dissertation", "report": "report"}

    def multi_options(self, crit, settings):
        opts, native = {"field": {"title": "title", "all": "all"}.get(crit.get("field"), "bibliographic")}, set()
        self._multi_type(crit, opts, native)
        return opts, native, {"open_access", "humans"}

    def query_preview(self, query):
        field = SEARCH_FIELDS.get(query.options.get("field") or "bibliographic", "query.bibliographic")
        return f"{field}={query.keywords}"

    def rate_quota(self, settings):
        if settings.get("plus_token"):
            mode = "Metadata Plus (yüksek hız)"
        elif settings.get("mailto"):
            mode = "polite havuz: saniyede 3 istek"
        else:
            mode = "genel havuz: saniyede 1 istek (e-posta girilirse 3)"
        rows = [{"label": "Hız sınırı", "value": mode},
                {"label": "Öncelik sıralı kısmi indirme", "value": "en fazla 10.000 kayıt",
                 "note": "Tüm sonuçlar alınırken sınır yok (cursor)."}]
        o = self.observed
        if o.get("pool"):
            rows.append({"label": "Son yanıttaki havuz", "value": o["pool"]
                         + (f" · {o['limit']} istek / {o['interval']}" if o.get("limit") and o.get("interval") else ""),
                         "at": o.get("at")})
        return rows

    def notices(self, settings):
        if settings.get("mailto") or settings.get("plus_token"):
            return []
        return ["Crossref için e-posta ayarlanmamış; saniyede yalnızca 1 istek "
                "kabul edilir. Ayarlar sayfasından ekleyebilirsiniz."]

    # --- Kayıt dönüşümleri ---
    def relations(self, item):
        out = []
        for key, direction in (("update-to", "to"), ("updated-by", "from")):
            for u in item.get(key) or []:
                kind = CR_UPDATES.get(str(u.get("type") or "").lower())
                if kind and u.get("DOI"):
                    out.append({"kind": kind, "dir": direction, "doi": u["DOI"].lower()})
        for key, (kind, direction) in CR_RELATIONS.items():
            for r in (item.get("relation") or {}).get(key) or []:
                if str(r.get("id-type")).lower() == "doi" and r.get("id"):
                    out.append({"kind": kind, "dir": direction, "doi": str(r["id"]).lower()})
        return [dict(t) for t in {tuple(sorted(r.items())) for r in out}]

    def is_retracted(self, item):
        return any(CR_UPDATES.get(str(u.get("type") or "").lower()) == "retraction"
                   for u in item.get("updated-by") or [])

    def summarize(self, item):
        date = get_date_parts(item)
        title = clean_text(first(item.get("title")) or "")
        subtitle = clean_text(first(item.get("subtitle")) or "")
        if subtitle and subtitle.lower() not in title.lower():
            title = f"{title}: {subtitle}"
        authors, creators = [], []
        for p in item.get("author") or []:
            family, given = clean_text(p.get("family") or ""), clean_text(p.get("given") or "")
            name = " ".join(x for x in (given, family) if x) or clean_text(p.get("name") or "")
            if name:
                authors.append(name)
                creators.append({"family": family or None, "given": given or None,
                                 "name": None if family else name})
        abstract = item.get("abstract")
        if abstract:
            abstract = re.sub(r"^\s*(Abstract|Özet)\s*", "", clean_text(abstract), flags=re.I)
        cr_type = item.get("type", "")
        return {
            "title": title or None,
            "authors": authors,
            "creators": creators,
            "year": date[0] if date else None,
            "published": "-".join(f"{n:02d}" if i else str(n) for i, n in enumerate(date)) if date else None,
            "container": clean_text(first(item.get("container-title")) or "") or None,
            "entry_type": TYPE_MAP.get(cr_type, "misc"),
            "type_label": TYPE_LABELS.get(cr_type, cr_type or None),
            "csl_type": CSL_TYPES.get(cr_type, "document"),
            "language": item.get("language"),
            "doi": item.get("DOI"),
            "url": item.get("URL"),
            "publisher": clean_text(item.get("publisher") or "") or None,
            "volume": item.get("volume"),
            "issue": item.get("issue"),
            "pages": item.get("page") or item.get("article-number"),
            "issn": list(dict.fromkeys(item.get("ISSN") or [])),
            "isbn": list(dict.fromkeys(item.get("ISBN") or [])),
            "subjects": item.get("subject") or [],
            "abstract": abstract or None,
            "cited_by": item.get("is-referenced-by-count"),
        }

    def item_id(self, item):
        return (item.get("DOI") or "").lower() or None

    def to_bibtex(self, item, used_keys, overrides=None):
        cr_type = item.get("type", "")
        entry_type = TYPE_MAP.get(cr_type, "misc")
        date = get_date_parts(item)
        year = date[0] if date else None

        title = clean_text(first(item.get("title")) or "")
        subtitle = clean_text(first(item.get("subtitle")) or "")
        if subtitle and subtitle.lower() not in title.lower():
            title = f"{title}: {subtitle}"

        container = clean_text(first(item.get("container-title")) or "")
        fields: list[tuple[str, str]] = []

        def add(name, value, escape=True):
            if value not in (None, "", []):
                value = str(value)
                fields.append((name, bib_escape(value) if escape else value))

        fields.append(("author", format_people(item.get("author"))))
        if entry_type in ("book", "incollection", "proceedings", "inproceedings"):
            fields.append(("editor", format_people(item.get("editor"))))
        add("title", title)

        if entry_type == "article":
            add("journal", container)
            add("shortjournal", clean_text(first(item.get("short-container-title")) or ""))
        elif entry_type in ("inproceedings", "incollection"):
            add("booktitle", container or clean_text((item.get("event") or {}).get("name", "")))
        elif entry_type == "misc" and container:
            add("howpublished", container)

        publisher = clean_text(item.get("publisher") or "")
        if entry_type == "phdthesis":
            add("school", publisher)
        elif entry_type == "techreport":
            add("institution", publisher)
        else:
            add("publisher", publisher)
        add("address", item.get("publisher-location"))

        add("year", year)
        if date and len(date) > 1 and 1 <= date[1] <= 12:
            fields.append(("month", MONTHS[date[1] - 1]))
        add("volume", item.get("volume"))
        add("number", item.get("issue"))
        pages = item.get("page") or item.get("article-number")
        if pages:
            add("pages", str(pages).replace("-", "--", 1) if "--" not in str(pages) else pages)
        add("issn", ", ".join(dict.fromkeys(item.get("ISSN") or [])))
        add("isbn", ", ".join(dict.fromkeys(item.get("ISBN") or [])))
        add("doi", item.get("DOI"), escape=False)
        add("url", item.get("URL"), escape=False)
        add("keywords", ", ".join(item.get("subject") or []))
        if item.get("abstract"):
            add("abstract", re.sub(r"^\s*(Abstract|Özet)\s*", "",
                                   clean_text(item["abstract"]), flags=re.I))
        if cr_type == "posted-content":
            add("note", "Preprint")

        author = first(item.get("author")) or first(item.get("editor")) or {}
        key = make_key(author.get("family") or author.get("name"), year,
                       first(item.get("title")), used_keys)
        return render_entry(entry_type, key, apply_overrides(fields, overrides))
