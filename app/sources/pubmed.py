"""PubMed kaynağı: NCBI E-utilities (ESearch + EFetch).

Akış: ESearch ile arama yapılır ve sonuç listesi NCBI'nin geçmiş sunucusunda
(usehistory=y; WebEnv + query_key) tutulur; kayıtlar EFetch ile sayfa sayfa
PubMed XML olarak alınır ve JSON'a dönüştürülerek saklanır (veritabanındaki
"raw" alanı bu sözlüktür, ham XML değil).

Kurallar (https://www.ncbi.nlm.nih.gov/books/NBK25497/):
- Saniyede en fazla 3 istek; API anahtarıyla 10. NCBI yanıtlarındaki
  x-ratelimit-limit başlığı RateLimiter'a uygulanır.
- Her istekte tool ve (varsa) email parametreleri gönderilir.
- PubMed'de bir aramanın yalnızca ilk 9.999 kaydına erişilebilir
  (retstart en fazla 9.998).
"""

from __future__ import annotations

import re
import urllib.parse
import xml.etree.ElementTree as ET

from bibtex import MONTHS, apply_overrides, bib_escape, clean_text, make_key, render_entry
from common import Progress, RateLimiter, SourceError, friendly_error, http_get_json, is_quick
from lang import normalize as normalize_lang
from sources.base import Field, SearchQuery, Source
from version import __version__

EUTILS = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils"
TOOL = "Kasghar"
MAX_RESULTS = 9999
# NCBI arama sunucusunun geçici arızaları: HTTP 200 ile gövdede ERROR gelir (ör. "Search Backend failed …
# Search is temporarily unavailable … Cannot connect to SOLR"). Bunlar artan beklemelerle yeniden denenir.
TRANSIENT_ERROR = re.compile(r"backend failed|temporarily unavailable|cannot connect|try again later|"
                             r"timed? ?out|service unavailable|internal server error", re.I)
TRANSIENT_WAITS = (5, 15, 30, 60)  # sn; toplam ~2 dk


def transient_error(detail: str) -> SourceError:
    return friendly_error("PubMed", "unavailable", f"NCBI: {detail}")
PMID_MAX = 99_999_999  # PMID aralığıyla bölmede üst sınır (güncel PMID'ler ~4×10⁷)

MONTH_NUM = {m: i for i, m in enumerate(MONTHS, 1)}

# Yayın türleri: arama filtresi (PubMed [pt] değeri, etiket) ve kayıt türü
# etiketi için öncelik sırası (ilk eşleşen kullanılır)
PUB_TYPE_LABELS = [
    ("Systematic Review", "Sistematik derleme"),
    ("Meta-Analysis", "Meta-analiz"),
    ("Randomized Controlled Trial", "Randomize kontrollü çalışma"),
    ("Clinical Trial", "Klinik çalışma"),
    ("Clinical Trial, Phase III", "Klinik çalışma"),
    ("Observational Study", "Gözlemsel çalışma"),
    ("Practice Guideline", "Kılavuz"),
    ("Guideline", "Kılavuz"),
    ("Case Reports", "Olgu sunumu"),
    ("Review", "Derleme"),
    ("Editorial", "Editöryal"),
    ("Letter", "Mektup"),
    ("Comment", "Yorum"),
    ("Preprint", "Ön baskı (preprint)"),
    ("Published Erratum", "Düzeltme (erratum)"),
    ("Retraction Notice", "Geri çekme bildirimi"),
]

ADVANCED_RE = re.compile(r'[\[\]"()]|\b(AND|OR|NOT)\b')


def _text(el) -> str | None:
    """Alt etiketleri (<i>, <sup>…) dahil öğenin düz metni."""
    if el is None:
        return None
    return clean_text("".join(el.itertext())) or None


def _month(value: str | None) -> int | None:
    if not value:
        return None
    value = value.strip()
    if value.isdigit():
        n = int(value)
        return n if 1 <= n <= 12 else None
    return MONTH_NUM.get(value[:3].lower())


def _date(el) -> dict:
    """PubDate / ArticleDate öğesinden {year, month, day}; MedlineDate'ten yıl ve ay."""
    if el is None:
        return {}
    year, month, day = el.findtext("Year"), el.findtext("Month"), el.findtext("Day")
    medline = el.findtext("MedlineDate")
    if not year and medline:  # ör. "2016 Jan-Feb", "2015-2016"
        m = re.match(r"(\d{4})(?:\s+([A-Za-z]{3}))?", medline)
        if m:
            year, month = m.group(1), m.group(2)
    out = {}
    if year and year.isdigit():
        out["year"] = int(year)
        if (mo := _month(month)):
            out["month"] = mo
            if day and day.isdigit():
                out["day"] = int(day)
    if medline:
        out["medline"] = medline
    return out


def _pages(pgn: str | None) -> str | None:
    """MedlinePgn kısaltmasını açar: '6133-83' -> '6133-6183'."""
    if not pgn:
        return None
    m = re.fullmatch(r"\s*([A-Za-z]*)(\d+)\s*-\s*([A-Za-z]*)(\d+)\s*", pgn)
    if m and len(m.group(4)) < len(m.group(2)):
        start = m.group(2)
        end = start[: len(start) - len(m.group(4))] + m.group(4)
        return f"{m.group(1)}{start}-{m.group(1)}{end}"
    return pgn.strip()


def _authors(author_list) -> list[dict]:
    out = []
    for a in (author_list.findall("Author") if author_list is not None else []):
        collective = _text(a.find("CollectiveName"))
        person = {
            "family": _text(a.find("LastName")),
            "given": _text(a.find("ForeName")),
            "initials": a.findtext("Initials"),
            "collective": collective,
            "affiliations": [t for x in a.findall("AffiliationInfo/Affiliation") if (t := _text(x))],
        }
        if person["family"] or collective:
            out.append({k: v for k, v in person.items() if v})
    return out


def _abstract(el) -> list[dict]:
    if el is None:
        return []
    parts = []
    for t in el.findall("AbstractText"):
        text = _text(t)
        if text:
            parts.append({"label": t.get("Label"), "text": text})
    return parts


def _ids(article) -> dict:
    ids = {}
    for i in article.findall("PubmedData/ArticleIdList/ArticleId"):
        if i.text and i.get("IdType") and i.get("IdType") not in ids:
            ids[i.get("IdType")] = i.text.strip()
    return ids


def parse_article(a) -> dict:
    """<PubmedArticle> öğesini saklanacak sözlüğe dönüştürür."""
    cit = a.find("MedlineCitation")
    art = cit.find("Article")
    journal = art.find("Journal")
    issue = journal.find("JournalIssue") if journal is not None else None
    ids = _ids(a)
    doi = ids.get("doi")
    for e in art.findall("ELocationID"):
        if not doi and e.get("EIdType") == "doi" and e.get("ValidYN", "Y") == "Y":
            doi = (e.text or "").strip()
    mesh = []
    for h in cit.findall("MeshHeadingList/MeshHeading"):
        d = h.find("DescriptorName")
        if d is not None and d.text:
            mesh.append({"descriptor": d.text, "major": d.get("MajorTopicYN") == "Y",
                         "qualifiers": [q.text for q in h.findall("QualifierName") if q.text]})
    return {
        "kind": "article",
        "pmid": cit.findtext("PMID"),
        "comments_corrections": [{"type": c.get("RefType"), "pmid": c.findtext("PMID")}
                                 for c in cit.findall("CommentsCorrectionsList/CommentsCorrections")
                                 if c.get("RefType") and c.findtext("PMID")],
        "doi": doi,
        "pmcid": ids.get("pmc"),
        "title": _text(art.find("ArticleTitle")) or _text(art.find("VernacularTitle")),
        "vernacular_title": _text(art.find("VernacularTitle")),
        "abstract": _abstract(art.find("Abstract")),
        "authors": _authors(art.find("AuthorList")),
        "journal": {
            "title": _text(journal.find("Title")) if journal is not None else None,
            "iso": journal.findtext("ISOAbbreviation") if journal is not None else None,
            "issn": [x.text for x in journal.findall("ISSN") if x.text] if journal is not None else [],
            "issn_linking": cit.findtext("MedlineJournalInfo/ISSNLinking"),
            "volume": issue.findtext("Volume") if issue is not None else None,
            "issue": issue.findtext("Issue") if issue is not None else None,
            "country": cit.findtext("MedlineJournalInfo/Country"),
        },
        "pub_date": _date(issue.find("PubDate") if issue is not None else None),
        "article_date": _date(art.find("ArticleDate")),
        "pages": _pages(art.findtext("Pagination/MedlinePgn")),
        "languages": [x.text for x in art.findall("Language") if x.text],
        "publication_types": [x.text for x in art.findall("PublicationTypeList/PublicationType") if x.text],
        "mesh": mesh,
        "keywords": [t for k in cit.findall("KeywordList/Keyword") if (t := _text(k))],
        "status": a.findtext("PubmedData/PublicationStatus"),
    }


def parse_book(a) -> dict:
    """<PubmedBookArticle> (NCBI Bookshelf bölümleri) için sade dönüşüm."""
    doc = a.find("BookDocument")
    book = doc.find("Book")
    ids = _ids(a)
    return {
        "kind": "book",
        "pmid": doc.findtext("PMID"),
        "doi": ids.get("doi"),
        "pmcid": ids.get("pmc"),
        "title": _text(doc.find("ArticleTitle")) or _text(book.find("BookTitle")),
        "book_title": _text(book.find("BookTitle")),
        "abstract": _abstract(doc.find("Abstract")),
        "authors": _authors(doc.find("AuthorList")) or _authors(book.find("AuthorList")),
        "publisher": _text(book.find("Publisher/PublisherName")),
        "publisher_location": _text(book.find("Publisher/PublisherLocation")),
        "pub_date": _date(book.find("PubDate")),
        "isbn": [x.text for x in book.findall("Isbn") if x.text],
        "languages": [x.text for x in doc.findall("Language") if x.text],
        "publication_types": [x.text for x in doc.findall("PublicationType") if x.text],
        "keywords": [t for k in doc.findall("KeywordList/Keyword") if (t := _text(k))],
        "mesh": [],
        "journal": {},
    }


def parse_efetch(data: bytes) -> list[dict]:
    try:
        root = ET.fromstring(data)
    except ET.ParseError as e:
        raise ValueError(f"PubMed XML yanıtı çözülemedi: {e}") from None
    error = root.findtext("ERROR")
    if error:
        if TRANSIENT_ERROR.search(error):  # ValueError: http_get_json bozuk yanıt gibi yeniden dener
            raise ValueError(f"PubMed geçici hata: {error.strip()[:300]}")
        raise friendly_error("PubMed", "other", f"EFetch: {error.strip()}")
    items = []
    for child in root:
        if child.tag == "PubmedArticle":
            items.append(parse_article(child))
        elif child.tag == "PubmedBookArticle":
            items.append(parse_book(child))
    return items


def _error_message(code: int, body: str) -> str | None:
    if "API key invalid" in body:
        return "PubMed API anahtarı geçersiz. Ayarlar sayfasındaki PubMed sekmesinden kontrol edin."
    return None


class PubMedSource(Source):
    id = "pubmed"
    type_terms = {**{pt: label for pt, label in PUB_TYPE_LABELS},
                  "Journal Article (diğerleri)": "Dergi makalesi", "PubmedBookArticle": "Kitap bölümü"}
    type_note = ("PubMed bir kayda birden çok yayın türü (PublicationType) verir; listedeki sıraya göre ilk "
                 "eşleşen kullanılır, hiçbiri yoksa Dergi makalesi.")
    name = "PubMed"
    abbr = "PM"
    tagline = "Biyomedikal · MEDLINE ve PMC"
    language_reliable = True  # MEDLINE yayın dili (çeviri başlıklı yabancı dilli makalelerde de doğru)
    type_reliable = True      # MEDLINE yayın türleri ve MeSH (çalışma tasarımı)
    supports_incremental = True  # [edat]: PubMed'e eklenme tarihi
    description = ("ABD Ulusal Tıp Kütüphanesi'nin (NLM) biyomedikal ve yaşam bilimleri "
                   "veritabanı: MEDLINE, PubMed Central ve diğer kayıtlar.")
    homepage = "https://www.ncbi.nlm.nih.gov/books/NBK25501/"
    max_results = None  # 9.999 sınırı PMID aralıklarına bölünerek aşılır (bkz. _slices)
    page_size = 250

    facts = [
        "Kayıt sınırı yok: PubMed tek sorguda en fazla 9.999 kayda izin verir; sonuç daha fazlaysa arama PMID "
        "aralıklarına otomatik olarak bölünür (her biri 9.999'un altında) ve hepsi sırayla indirilir. En fazla kayıt "
        "sayısı 9.999 veya altında verilirse önceliğe (sıralama) göre ilk kayıtlar tek sorguda alınır.",
        "Arama alanları: tüm alanlar (PubMed'in otomatik terim eşlemesi, MeSH dahil), "
        "başlık/özet, yalnızca başlık, yazar, MeSH terimi, dergi. AND / OR / NOT, tırnak ve "
        "[tiab] gibi PubMed etiketleri doğrudan yazılabilir.",
        "Hız sınırı: API anahtarı olmadan saniyede 3, anahtarla 10 istek; her istekte "
        "250 kayıt gelir. NCBI büyük indirmeler için hafta sonunu veya ABD Doğu saatiyle "
        "21:00–05:00 arasını öneriyor.",
        "Gelen veriler: PMID, DOI, PMCID, başlık, özet (bölümleriyle), yazarlar ve "
        "kurumları, dergi, yayın tarihi, cilt/sayı/sayfa, yayın türü, dil, MeSH terimleri "
        "ve anahtar kelimeler.",
        "Atıf sayısı ve yayıncı bilgisi gelmez. Kapsam ağırlıklı olarak 1946'dan "
        "günümüze biyomedikal literatür; PMCID'si olan kayıtların tam metni PMC'dedir.",
    ]

    settings_fields = [
        Field("email", "E-posta", "email", placeholder="ad@ornek.edu",
              help="NCBI, sorun olduğunda ulaşabilmek için her istekte bir iletişim "
                   "adresi ister. Boş bırakılırsa Genel sekmesindeki iletişim e-postası "
                   "kullanılır."),
        Field("api_key", "NCBI API anahtarı", "secret",
              help="İsteğe bağlı. Saniyedeki istek sınırını 3'ten 10'a çıkarır. NCBI "
                   "hesabınızın 'Account Settings > API Key Management' bölümünden "
                   "ücretsiz alınır."),
    ]

    search_options = [
        Field("field", "Aranacak alan", "select", default="", options=[
            ("", "Tüm alanlar (varsayılan)"),
            ("tiab", "Başlık ve özet"),
            ("ti", "Yalnızca başlık"),
            ("au", "Yazar"),
            ("mh", "MeSH terimi"),
            ("ta", "Dergi"),
        ], help="Sorguda AND/OR/NOT, tırnak veya [etiket] varsa sorgu olduğu gibi "
                "kullanılır ve bu seçim uygulanmaz."),
        Field("pub_type", "Yayın türü", "select", default="", options=[
            ("", "Tümü"),
            ("journal article", "Dergi makalesi"),
            ("review", "Derleme (review)"),
            ("systematic review", "Sistematik derleme"),
            ("meta-analysis", "Meta-analiz"),
            ("randomized controlled trial", "Randomize kontrollü çalışma"),
            ("clinical trial", "Klinik çalışma"),
            ("observational study", "Gözlemsel çalışma"),
            ("case reports", "Olgu sunumu"),
            ("guideline", "Kılavuz"),
        ]),
        Field("availability", "Erişim", "select", default="", options=[
            ("", "Tümü"),
            ("abstract", "Özeti olanlar"),
            ("free", "Ücretsiz tam metni olanlar"),
            ("pmc", "PMC'de tam metni olanlar"),
        ]),
        Field("language", "Dil", "select", default="", options=[
            ("", "Tümü"),
            ("english", "İngilizce"),
            ("turkish", "Türkçe"),
            ("german", "Almanca"),
            ("french", "Fransızca"),
            ("spanish", "İspanyolca"),
        ]),
        Field("species", "Çalışma grubu", "select", default="", options=[
            ("", "Tümü"),
            ("humans", "İnsan"),
            ("animals", "Hayvan (insan dışı)"),
        ], help="MeSH ile indekslenmemiş yeni kayıtlar bu filtrede elenir."),
        Field("date_type", "Yıl aralığı hangi tarihe uygulansın", "select", default="pdat",
              options=[("pdat", "Yayın tarihi"), ("edat", "PubMed'e eklenme tarihi")]),
        Field("sort", "Sıralama (kısmi indirmede öncelik)", "select", default="relevance",
              help="Sonuçların yalnızca bir kısmı indirilecekse hangilerinin seçileceği.",
              options=[
                  ("relevance", "En alakalı"),
                  ("pub_date", "En yeni"),
                  ("Author", "İlk yazar (A → Z)"),
                  ("JournalName", "Dergi adı (A → Z)"),
              ]),
    ]

    # --- sorgu ---
    @staticmethod
    def build_term(query: SearchQuery) -> str:
        opts = query.options
        kw = query.keywords.strip()
        field = opts.get("field") or ""
        if field and not ADVANCED_RE.search(kw):
            if field in ("au", "ta"):  # yazar/dergi adı tek ifade olarak aranır
                kw = f'"{kw}"[{field}]'
            else:
                kw = " AND ".join(f"{w}[{field}]" for w in kw.split())
        parts = [f"({kw})"]
        if opts.get("pub_type"):
            parts.append(f'"{opts["pub_type"]}"[pt]')
        if opts.get("language"):
            parts.append(f'{opts["language"]}[la]')
        if opts.get("species") == "humans":
            parts.append("humans[mh]")
        elif opts.get("species") == "animals":
            parts.append("(animals[mh] NOT humans[mh])")
        availability = opts.get("availability")
        if availability == "abstract":
            parts.append("hasabstract")
        elif availability == "free":
            parts.append("free full text[sb]")
        elif availability == "pmc":
            parts.append("pubmed pmc[sb]")
        if query.since:  # artımlı arama: yalnızca bu tarihten sonra PubMed'e eklenenler
            parts.append(f'("{query.since.replace("-", "/")}"[edat] : "3000"[edat])')
        return " AND ".join(parts)

    def _requester(self, settings: dict, progress: Progress):
        base = {"db": "pubmed", "tool": TOOL}
        if settings.get("email"):
            base["email"] = settings["email"]
        if settings.get("api_key"):
            base["api_key"] = settings["api_key"]
        headers = {"User-Agent": f"{TOOL}/{__version__} (Python urllib)"}
        limiter = RateLimiter(self.id, default_interval=0.1 if settings.get("api_key") else 1 / 3)

        def request(endpoint, params, parse=None):
            url = f"{EUTILS}/{endpoint}?{urllib.parse.urlencode({**base, **params})}"
            kwargs = {"parse": parse} if parse else {}
            return http_get_json(url, headers, limiter, progress, self.name,
                                 error_message=_error_message, with_headers=True, **kwargs)

        def esearch(params):
            waits = TRANSIENT_WAITS[:1] if is_quick() else TRANSIENT_WAITS  # sayımda kısa
            for attempt in range(len(waits) + 1):
                data, headers_ = request("esearch.fcgi", {"retmode": "json", **params})
                result = data.get("esearchresult") or {}
                error = data.get("error") or result.get("ERROR")
                if not error:
                    progress.status(None)
                    return result, headers_
                if not TRANSIENT_ERROR.search(str(error)):
                    raise friendly_error("PubMed", "query", f"ESearch: {error}")
                if attempt == len(waits):
                    raise transient_error(error)
                wait = waits[attempt]
                progress.status(f"PubMed arama sunucusu geçici olarak yanıt vermiyor; {wait} sn sonra tekrar "
                                f"denenecek ({attempt + 1}/{len(waits)})")
                progress.sleep(wait)  # iptal noktası
            raise transient_error(error)

        return request, esearch

    def _search_params(self, query: SearchQuery) -> dict:
        params = {"term": self.build_term(query)}
        if query.from_year or query.to_year:
            params.update(datetype=query.options.get("date_type") or "pdat",
                          mindate=query.from_year or 1800, maxdate=query.to_year or 3000)
        return params

    def count(self, query, settings):
        return self.count_details(query, settings)[0]

    def count_details(self, query, settings):
        _, esearch = self._requester(settings, Progress())
        result, _ = esearch({**self._search_params(query), "retmax": 0})
        total = int(result.get("count") or 0)
        notes = []
        if total > MAX_RESULTS and not (query.max_results and query.max_results <= MAX_RESULTS):
            notes.append("PubMed tek sorguda en fazla 9.999 kayıt verir: bu arama PMID aralıklarına otomatik olarak "
                         "bölünüp tamamı indirilecek (bölme için birkaç ek sayım isteği gönderilir).")
        return total, notes

    def _slices(self, esearch, query, progress) -> list[tuple[int, int, int]]:
        """Sorguyu PMID aralıklarına böler: [(ilk PMID, son PMID, kayıt sayısı)], her biri en fazla 9.999 kayıt.
        Her kaydın tek PMID'i olduğundan aralıklar çakışmaz ve toplamları sonuç sayısına eşittir (tarihe göre
        bölmede yalnızca yılı olan kayıtlar 1 Ocak'a yığılıyor ve tek gün 9.999'u aşabiliyordu). Aralık
        sınırı aşarsa ikiye ayrılır; PMID'ler artan sırada indirilir."""
        params = self._search_params(query)
        out, todo, asked = [], [(1, PMID_MAX)], 0
        while todo:
            lo, hi = todo.pop(0)
            res, _ = esearch({**params, "term": f"{params['term']} AND {lo}:{hi}[uid]", "retmax": 0})
            n = int(res.get("count") or 0)
            asked += 1
            progress.status(f"PubMed sınırı: arama PMID aralıklarına bölünüyor ({asked}. sayım)")
            progress.sleep(0)  # iptal noktası
            if n == 0:
                continue
            if n <= MAX_RESULTS or lo == hi:
                out.append((lo, hi, min(n, MAX_RESULTS)))
                continue
            mid = (lo + hi) // 2
            todo[:0] = [(lo, mid), (mid + 1, hi)]  # sıra korunur
        progress.status(None)
        return out

    def fetch(self, query, settings, progress, start=0):
        request, esearch = self._requester(settings, progress)
        sort = query.options.get("sort") or "relevance"
        result, _ = esearch({**self._search_params(query), "retmax": 0,
                             "usehistory": "y", "sort": sort})
        total = int(result.get("count") or 0)
        limit = self.cap(query.max_results)
        if total > MAX_RESULTS and not (limit and limit <= MAX_RESULTS):
            yield from self._fetch_sliced(query, request, esearch, progress, start, total, limit)
            return
        target = min(total, limit or MAX_RESULTS)
        progress.start(total, target)
        history = {"WebEnv": result.get("webenv"), "query_key": result.get("querykey")}
        if target and not history["WebEnv"]:
            raise friendly_error("PubMed", "unavailable", "ESearch: WebEnv (arama geçmişi) dönmedi")

        fetched = min(start, target)  # devam: retstart buradan (geçmiş sunucusunda yeni arama)
        while fetched < target:
            n = min(self.page_size, target - fetched)
            items, _ = request("efetch.fcgi", {**history, "retstart": fetched, "retmax": n,
                                               "retmode": "xml"}, parse=parse_efetch)
            progress.sleep(0)  # iptal noktası
            yield from items
            # Silinmiş/erişilemeyen kayıtlar yüzünden eksik gelse de istenen kadar ilerle
            fetched += n
            progress.advance(min(fetched, target))
            if not items:
                break
        progress.finish()

    def _fetch_sliced(self, query, request, esearch, progress, start, total, limit):
        """9.999'u aşan arama: PMID aralıklarına bölünüp sırayla indirilir. start (devam) tüm aralıklar
        boyunca sayılır; tamamlanmış aralıklar atlanır (yeni kayıtlar çoğunlukla son aralığa düşer)."""
        slices = self._slices(esearch, query, progress)
        target = sum(n for *_, n in slices)
        if limit:
            target = min(target, limit)
        progress.start(total, target)
        params = self._search_params(query)
        seen = 0
        for lo, hi, n in slices:
            if seen >= target:
                break
            n = min(n, target - seen)
            if seen + n <= start:  # devam: bu aralık daha önce indirildi
                seen += n
                progress.advance(seen)
                continue
            res, _ = esearch({**params, "term": f"{params['term']} AND {lo}:{hi}[uid]", "retmax": 0, "usehistory": "y"})
            history = {"WebEnv": res.get("webenv"), "query_key": res.get("querykey")}
            if not history["WebEnv"]:
                raise friendly_error("PubMed", "unavailable", "ESearch: WebEnv (arama geçmişi) dönmedi")
            fetched = max(0, start - seen)
            while fetched < n:
                k = min(self.page_size, n - fetched)
                items, _ = request("efetch.fcgi", {**history, "retstart": fetched, "retmax": k, "retmode": "xml"},
                                   parse=parse_efetch)
                progress.sleep(0)  # iptal noktası
                yield from items
                fetched += k
                progress.advance(seen + fetched)
                if not items:
                    break
            seen += n
        progress.finish()

    def check(self, settings):
        _, esearch = self._requester(settings, Progress())
        result, headers = esearch({"term": "science", "retmax": 0})
        limit = headers.get("x-ratelimit-limit")
        self.observe(limit=limit)
        text = "Bağlantı başarılı."
        if settings.get("api_key"):
            text += " API anahtarı geçerli."
        if limit:
            text += f" Hız sınırı: saniyede {limit} istek."
        if not settings.get("email"):
            text += " E-posta girilmedi; NCBI bir iletişim adresi girilmesini istiyor."
        return text

    multi_type_option_key = "pub_type"
    multi_type_options = {"journal_article": "journal article", "review": "review", "systematic_review": "systematic review",
                          "meta_analysis": "meta-analysis", "rct": "randomized controlled trial",
                          "clinical_trial": "clinical trial", "observational": "observational study",
                          "case_report": "case reports", "guideline": "guideline"}
    LANG3 = {"en": "english", "tr": "turkish", "de": "german", "fr": "french", "es": "spanish"}

    def multi_options(self, crit, settings):
        opts = {"field": {"title_abstract": "tiab", "title": "ti"}.get(crit.get("field") or "title_abstract", "")}
        native = set()
        if crit.get("language") in self.LANG3:
            opts["language"] = self.LANG3[crit["language"]]; native.add("language")
        if crit.get("open_access"):
            opts["availability"] = "free"; native.add("open_access")
        elif crit.get("require_abstract"):
            opts["availability"] = "abstract"; native.add("require_abstract")
        if crit.get("humans"):
            opts["species"] = "humans"; native.add("humans")
        self._multi_type(crit, opts, native)
        return opts, native, {"min_citations"}  # PubMed atıf sayısı vermez

    def query_preview(self, query):
        return self.build_term(query)

    def rate_quota(self, settings):
        rows = [{"label": "Hız sınırı", "value": "saniyede 10 istek (API anahtarı)" if settings.get("api_key")
                 else "saniyede 3 istek (API anahtarıyla 10)"}]
        if self.observed.get("limit"):
            rows.append({"label": "Son yanıttaki sınır", "value": f"saniyede {self.observed['limit']} istek",
                         "at": self.observed.get("at")})
        return rows

    def notices(self, settings):
        if settings.get("email"):
            return []
        return ["PubMed için e-posta ayarlanmamış. NCBI, istek gönderen uygulamalardan "
                "bir iletişim adresi ister; Ayarlar sayfasından ekleyebilirsiniz."]

    # --- kayıt dönüşümleri ---
    @staticmethod
    def _year_month_day(item: dict) -> tuple:
        d = item.get("pub_date") or {}
        if not d.get("year"):
            d = item.get("article_date") or {}
        return d.get("year"), d.get("month"), d.get("day")

    @staticmethod
    def _title(item: dict) -> str:
        title = item.get("title") or ""
        # PubMed başlıkları noktayla biter; İngilizce çevirisi verilen başlıklar köşeli parantezlidir
        if title.endswith(".") and not title.endswith(".."):
            title = title[:-1]
        if title.startswith("[") and title.endswith("]"):
            title = title[1:-1]
        return title

    @staticmethod
    def _type_label(item: dict) -> str:
        if item.get("kind") == "book":
            return "Kitap bölümü"
        types = set(item.get("publication_types") or [])
        for pt, label in PUB_TYPE_LABELS:
            if pt in types:
                return label
        return "Dergi makalesi"

    def design_terms(self, item):
        return (item.get("publication_types") or [], [m.get("descriptor") for m in item.get("mesh") or [] if m.get("descriptor")])

    def summarize(self, item):
        year, month, day = self._year_month_day(item)
        published = None
        if year:
            published = str(year) + (f"-{month:02d}" if month else "") + (f"-{day:02d}" if month and day else "")
        authors, creators = [], []
        for a in item.get("authors") or []:
            if a.get("collective"):
                authors.append(a["collective"])
                creators.append({"family": None, "given": None, "name": a["collective"]})
            else:
                authors.append(" ".join(x for x in (a.get("given"), a.get("family")) if x))
                creators.append({"family": a.get("family"), "given": a.get("given"), "name": None})
        abstract = "\n".join(f"{p['label'].capitalize()}: {p['text']}" if p.get("label") else p["text"]
                             for p in item.get("abstract") or []) or None
        journal = item.get("journal") or {}
        subjects = [m["descriptor"] for m in item.get("mesh") or []]
        subjects += [k for k in item.get("keywords") or [] if k not in subjects]
        is_book = item.get("kind") == "book"
        pmid = item.get("pmid")
        return {
            "title": self._title(item) or None,
            "authors": authors,
            "creators": creators,
            "year": year,
            "published": published,
            "container": item.get("book_title") if is_book else journal.get("title"),
            "entry_type": "incollection" if is_book else "article",
            "type_label": self._type_label(item),
            "csl_type": "chapter" if is_book else "article-journal",
            "language": (item.get("languages") or [None])[0],
            "doi": item.get("doi"),
            "url": f"https://pubmed.ncbi.nlm.nih.gov/{pmid}/" if pmid else None,
            "publisher": item.get("publisher"),
            "volume": journal.get("volume"),
            "issue": journal.get("issue"),
            "pages": item.get("pages"),
            "issn": list(dict.fromkeys(journal.get("issn") or [])),
            "isbn": item.get("isbn") or [],
            "subjects": subjects,
            "abstract": abstract,
            "cited_by": None,
            "pmid": pmid,
            "pmcid": item.get("pmcid"),
        }

    # PubMed CommentsCorrections RefType → (ilişki türü, yön)
    REF_TYPES = {"RetractionOf": ("retraction", "to"), "RetractionIn": ("retraction", "from"),
                 "ErratumFor": ("correction", "to"), "ErratumIn": ("correction", "from"),
                 "ExpressionOfConcernFor": ("concern", "to"), "ExpressionOfConcernIn": ("concern", "from"),
                 "UpdateOf": ("version", "to"), "UpdateIn": ("version", "from"),
                 "RepublishedFrom": ("version", "to"), "RepublishedIn": ("version", "from")}

    def relations(self, item):
        out = []
        for c in item.get("comments_corrections") or []:
            kind = self.REF_TYPES.get(c.get("type"))
            if kind and str(c.get("pmid") or "").isdigit():
                out.append({"kind": kind[0], "dir": kind[1], "pmid": str(c["pmid"])})
        return out

    def is_retracted(self, item):
        return "Retracted Publication" in (item.get("publication_types") or []) or any(
            c.get("type") == "RetractionIn" for c in item.get("comments_corrections") or [])

    def item_id(self, item):
        return item.get("pmid") or None

    def to_bibtex(self, item, used_keys, overrides=None):
        m = self.summarize(item)
        year, month, _ = self._year_month_day(item)
        fields: list[tuple[str, str]] = []

        def add(name, value, escape=True):
            if value not in (None, "", []):
                value = str(value)
                fields.append((name, bib_escape(value) if escape else value))

        names = []
        for a in item.get("authors") or []:
            if a.get("collective"):
                names.append("{" + bib_escape(a["collective"]) + "}")
            elif a.get("family"):
                name = f"{a['family']}, {a['given']}" if a.get("given") else a["family"]
                names.append(bib_escape(name))
        fields.append(("author", " and ".join(names)))
        add("title", m["title"])
        if m["entry_type"] == "article":
            add("journal", m["container"])
            add("shortjournal", (item.get("journal") or {}).get("iso"))
        else:
            add("booktitle", m["container"])
            add("publisher", m["publisher"])
            add("address", item.get("publisher_location"))
        add("year", year)
        if month:
            fields.append(("month", MONTHS[month - 1]))
        add("volume", m["volume"])
        add("number", m["issue"])
        if m["pages"]:
            add("pages", m["pages"].replace("-", "--", 1) if "--" not in m["pages"] else m["pages"])
        add("issn", ", ".join(x for x in m["issn"] if isinstance(x, str) and x))
        add("isbn", ", ".join(x for x in m["isbn"] if isinstance(x, str) and x))
        add("doi", m["doi"], escape=False)
        add("pmid", m["pmid"], escape=False)
        add("pmcid", m["pmcid"], escape=False)
        add("url", m["url"], escape=False)
        add("language", normalize_lang(m["language"]))
        add("keywords", ", ".join(x for x in m["subjects"] if isinstance(x, str) and x))
        add("abstract", (m["abstract"] or "").replace("\n", " "))
        first = (item.get("authors") or [{}])[0]
        key = make_key(first.get("family") or first.get("collective"), year, m["title"], used_keys)
        return render_entry(m["entry_type"], key, apply_overrides(fields, overrides))
