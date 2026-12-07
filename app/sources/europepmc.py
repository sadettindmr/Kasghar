"""Europe PMC kaynağı (https://www.ebi.ac.uk/europepmc/webservices/rest/search).

Europe PMC; PubMed/MEDLINE, PMC tam metinleri, ön baskılar (bioRxiv, medRxiv…) ve
diğer biyomedikal kaynakları birlikte arar. Özetlerde ve açık erişim makalelerin tam
metninde (BODY:) arama yapabilir. API anahtarı gerekmez.

- Sorgu söz dizimi: AND / OR / NOT, "ifade", alanlar (TITLE:, ABSTRACT:, AUTH:, JOURNAL:,
  BODY:), filtreler (PUB_YEAR:[2016 TO 2018], OPEN_ACCESS:y, HAS_FT:y, SRC:PPR, LANG:eng,
  PUB_TYPE:"review"); artımlı arama FIRST_IDATE:[YYYY-MM-DD TO 3000-01-01] (indekslenme tarihi).
- Sayfalama cursorMark ile (pageSize en fazla 1000). cursorMark durumsuz ve belirlenimlidir (son kaydın sıralama
  anahtarını kodlar; Kasım 2026'da canlı denendi): saklanıp sonra kullanılabilir.
- Hız: tek imleç zinciri sunucu tarafında ~100 kayıt/sn ile sınırlı; bağımsız sorgular paralel ölçeklenir
  (3 dilim 303, 6 dilim 605 kayıt/sn). Tüm sonuçlar istenen büyük aramalar yıl dilimlerine bölünüp paralel
  indirilir (_slices, _fetch_sliced); devam durumu dilim başına imleçtir (atlama yok). Küçük ya da kayıt sınırlı
  aramalar tek zincirle (sıralı) alınır; eski işler start kadar kaydı idlist ile atlayarak sürer.
"""

from __future__ import annotations

import copy
import queue
import re
import threading
import time
import urllib.parse
from concurrent.futures import ThreadPoolExecutor

from bibtex import MONTHS, apply_overrides, bib_escape, clean_text, make_key, render_entry
from common import Progress, RateLimiter, SourceError, http_get_json
from lang import normalize as normalize_lang
from sources.base import Field, SearchQuery, Source
from version import __version__

API_URL = "https://www.ebi.ac.uk/europepmc/webservices/rest/search"
PAGE_SIZE = 500
SKIP_PAGE = 1000  # sürdürmede atlanan kayıtlar (idlist; en fazla 1.000)
MIN_PAGE = 50     # hata veren sayfada inilecek en küçük boyut
SLICE_MIN = 20000  # bundan çok sonuçta (ve kayıt sınırı yoksa) yıl dilimlerine bölünüp paralel indirilir
PARALLEL = 4       # aynı anda indirilen dilim
SLICE_PIECES = 8   # hedeflenen dilim sayısı (paralel işçiler dengeli dolsun)
AHEAD = 2          # dilim başına önden alınan sayfa
FIRST_YEAR = 1700  # yıl dilimlerinin alt sınırı (öncesi ve yılı olmayanlar "kalan" dilimde)

TYPE_LABELS = [  # pubTypeList içinden öncelik sırasıyla (ilk eşleşen)
    ("preprint", "Ön baskı (preprint)"), ("systematic review", "Sistematik derleme"),
    ("meta-analysis", "Meta-analiz"), ("randomized controlled trial", "Randomize kontrollü çalışma"),
    ("clinical trial", "Klinik çalışma"), ("observational study", "Gözlemsel çalışma"),
    ("practice guideline", "Kılavuz"), ("guideline", "Kılavuz"), ("case reports", "Olgu sunumu"),
    ("review", "Derleme"), ("review-article", "Derleme"), ("editorial", "Editöryal"),
    ("letter", "Mektup"), ("comment", "Yorum"), ("published erratum", "Düzeltme (erratum)"),
    ("retraction of publication", "Geri çekme bildirimi"), ("book", "Kitap"),
]
SORTS = {"relevance": None, "published": "P_PDATE_D desc", "cited": "CITED desc"}


def _authors(item: dict) -> list[dict]:
    out = []
    for a in ((item.get("authorList") or {}).get("author") or []):
        if a.get("collectiveName"):
            out.append({"family": None, "given": None, "name": clean_text(a["collectiveName"])})
        elif a.get("lastName"):
            out.append({"family": clean_text(a["lastName"]),
                        "given": clean_text(a.get("firstName") or a.get("initials") or "") or None, "name": None})
        elif a.get("fullName"):
            out.append({"family": None, "given": None, "name": clean_text(a["fullName"])})
    return out


class EuropePMCSource(Source):
    id = "europepmc"
    type_terms = {**{term: label for term, label in TYPE_LABELS}, "(diğerleri)": "Dergi makalesi"}
    type_note = ("Europe PMC pubTypeList'te birden çok tür verir; listedeki sıraya göre ilk eşleşen kullanılır. "
                 "Ön baskı sunucularından (SRC:PPR) gelenler her zaman Ön baskı.")
    name = "Europe PMC"
    abbr = "EP"
    tagline = "Biyomedikal · özet ve tam metin, ön baskılar"
    description = ("PubMed/MEDLINE, PMC tam metinleri, ön baskılar (bioRxiv, medRxiv…) ve diğer "
                   "yaşam bilimleri kaynaklarını birlikte arar; özetlerde ve açık erişim makalelerin "
                   "tam metninde arama yapabilir.")
    homepage = "https://europepmc.org/RestfulWebService"
    max_results = None  # cursorMark ile sınır yok
    page_size = PAGE_SIZE
    language_reliable = True  # MEDLINE yayın dili (çeviri başlıklı yabancı dilli makalelerde de doğru)
    type_reliable = True      # pubTypeList (MEDLINE yayın türleri) ve MeSH
    supports_incremental = True  # FIRST_IDATE: Europe PMC'ye eklenme (indekslenme) tarihi

    facts = [
        "Kayıt sınırı yok: tüm sonuçlar cursorMark ile indirilir.",
        "Arama alanları: tüm alanlar (açık erişim makalelerde tam metin dahil), başlık ve özet, yalnızca "
        "başlık, yalnızca tam metin, yazar, dergi. AND / OR / NOT, \"ifade\" ve TITLE:, ABSTRACT:, BODY: "
        "gibi Europe PMC alanları doğrudan yazılabilir.",
        "API anahtarı gerekmez; istekler saniyede en fazla 5 olacak şekilde gönderilir; her istekte "
        "500 kayıt gelir.",
        "Gelen veriler: PMID, PMCID, DOI, başlık, özet, yazarlar, dergi, yayın tarihi, cilt/sayı/sayfa, "
        "yayın türü, dil, MeSH terimleri ve anahtar kelimeler, atıf sayısı, açık erişim durumu ve lisansı.",
        "Kapsam: MEDLINE, PMC, ön baskılar (bioRxiv, medRxiv, Research Square…), Agricola, patentler ve "
        "kılavuzlar. Yalnızca yenileri getirme (Europe PMC'ye eklenme tarihine göre) desteklenir.",
    ]

    settings_fields: list[Field] = []

    search_options = [
        Field("field", "Aranacak alan", "select", default="", options=[
            ("", "Tüm alanlar (tam metin dahil)"),
            ("title_abstract", "Başlık ve özet"),
            ("title", "Yalnızca başlık"),
            ("body", "Yalnızca tam metin"),
            ("author", "Yazar"),
            ("journal", "Dergi"),
        ], help="Sorguda AND/OR/NOT, tırnak veya ALAN: varsa sorgu olduğu gibi kullanılır."),
        Field("pub_type", "Yayın türü", "select", default="", options=[
            ("", "Tümü"), ("research-article", "Araştırma makalesi"), ("review", "Derleme (review)"),
            ("systematic review", "Sistematik derleme"), ("meta-analysis", "Meta-analiz"),
            ("randomized controlled trial", "Randomize kontrollü çalışma"), ("case reports", "Olgu sunumu"),
        ]),
        Field("collection", "Koleksiyon", "select", default="", options=[
            ("", "Tümü"), ("peer", "Hakemli yayınlar (MEDLINE, PMC)"), ("preprints", "Yalnızca ön baskılar"),
        ]),
        Field("availability", "Erişim", "select", default="", options=[
            ("", "Tümü"), ("oa", "Açık erişimli olanlar"), ("fulltext", "Europe PMC'de tam metni olanlar"),
            ("abstract", "Özeti olanlar"),
        ]),
        Field("language", "Dil", "select", default="", options=[
            ("", "Tümü"), ("eng", "İngilizce"), ("tur", "Türkçe"), ("ger", "Almanca"),
            ("fre", "Fransızca"), ("spa", "İspanyolca"),
        ]),
        Field("sort", "Sıralama (kısmi indirmede öncelik)", "select", default="relevance",
              help="Sonuçların yalnızca bir kısmı indirilecekse hangilerinin seçileceği.",
              options=[("relevance", "En alakalı"), ("published", "En yeni"), ("cited", "En çok atıf alan")]),
    ]

    # --- sorgu ---
    @staticmethod
    def build_query(query: SearchQuery) -> str:
        o = query.options
        kw = query.keywords.strip()
        advanced = re.search(r'\b(AND|OR|NOT)\b|"|[A-Z_]+:', kw)
        field = o.get("field") or ""
        if field and not advanced:
            kw = {"title_abstract": f"(TITLE:({kw}) OR ABSTRACT:({kw}))", "title": f"TITLE:({kw})",
                  "body": f"BODY:({kw})", "author": f'AUTH:"{kw}"', "journal": f'JOURNAL:"{kw}"'}[field]
        parts = [f"({kw})"]
        if query.from_year or query.to_year:
            parts.append(f"PUB_YEAR:[{query.from_year or 1000} TO {query.to_year or 3000}]")
        if o.get("pub_type"):
            parts.append(f'PUB_TYPE:"{o["pub_type"]}"')
        if o.get("collection") == "peer":
            parts.append("(SRC:MED OR SRC:PMC)")
        elif o.get("collection") == "preprints":
            parts.append("SRC:PPR")
        avail = {"oa": "OPEN_ACCESS:y", "fulltext": "HAS_FT:y", "abstract": "HAS_ABSTRACT:y"}.get(o.get("availability") or "")
        if avail:
            parts.append(avail)
        if o.get("language"):
            parts.append(f"LANG:{o['language']}")
        if query.since:
            parts.append(f"FIRST_IDATE:[{query.since} TO 3000-01-01]")
        return " AND ".join(parts)

    def _requester(self, query: SearchQuery | None, progress: Progress):
        params = {"format": "json"}
        if query:
            params["query"] = self.build_query(query)
            sort = SORTS.get(query.options.get("sort") or "relevance")
            if sort:
                params["sort"] = sort
        headers = {"User-Agent": f"Kasghar/{__version__} (Python urllib)"}
        limiter = RateLimiter(self.id, default_interval=0.2, use_headers=False, hold=False)

        def request(extra):
            url = f"{API_URL}?{urllib.parse.urlencode({**params, **extra})}"
            return http_get_json(url, headers, limiter, progress, self.name)
        return request

    def count(self, query, settings):
        return int(self._requester(query, Progress())({"pageSize": 1, "resultType": "lite"}).get("hitCount") or 0)

    def _slices(self, request, query, total: int) -> list[dict]:
        """Sorguyu yaklaşık eşit kayıt sayılı yıl dilimlerine böler (sayım istekleri her düzeyde paralel).
        Dilimler çakışmaz ve birlikte tüm sonucu kapsar: yıl aralığı dışındakiler ve yılı olmayanlar (82.710
        sonuçta 34) "kalan" dilimindedir."""
        base = self.build_query(query)
        lo, hi = query.from_year or FIRST_YEAR, query.to_year or time.gmtime().tm_year + 1
        count = lambda q: int(request({"query": q, "pageSize": 1, "resultType": "lite"}).get("hitCount") or 0)
        rng = lambda a, b: f"({base}) AND PUB_YEAR:[{a} TO {b}]"
        chunk = max(SLICE_MIN // 2, total // SLICE_PIECES)
        with ThreadPoolExecutor(max_workers=PARALLEL) as pool:
            whole, rest = pool.map(count, [rng(lo, hi), f"({base}) NOT PUB_YEAR:[{lo} TO {hi}]"])
            pending, done = [(lo, hi, whole)], []
            while pending:
                split = [x for x in pending if x[2] > chunk and x[0] < x[1]]
                done += [x for x in pending if not (x[2] > chunk and x[0] < x[1])]
                counts = list(pool.map(lambda x: count(rng(x[0], (x[0] + x[1]) // 2)), split))
                pending = []
                for (a, b2, n), c in zip(split, counts):
                    m = (a + b2) // 2
                    pending += [(a, m, c), (m + 1, b2, n - c)]
        pieces: list[list] = []
        for a, b2, n in sorted(x for x in done if x[2] > 0):  # komşu küçük parçalar birleştirilir
            if pieces and pieces[-1][2] + n <= chunk:
                pieces[-1][1], pieces[-1][2] = b2, pieces[-1][2] + n
            else:
                pieces.append([a, b2, n])
        out = [{"q": rng(a, b2), "n": n} for a, b2, n in pieces]
        if rest:
            out.append({"q": f"({base}) NOT PUB_YEAR:[{lo} TO {hi}]", "n": rest})
        out.sort(key=lambda x: -x["n"])  # büyükler önce: paralel işçiler aynı anda bitsin
        return [{**x, "cursor": "*", "skip": 0, "got": 0, "done": False} for x in out]

    def _fetch_sliced(self, request, slices: list[dict], total: int, progress):
        """Dilimleri PARALLEL kadar aynı anda indirir. Kayıtlar dilim dilim değil hazır olan sayfa sırasıyla
        verilir; devam durumu (track_state) her dilimin o ana kadar verilen kaydına karşılık gelen imleç + o
        sayfada verilen kayıt sayısıdır (imleç durumsuz: aynı imleç aynı sayfayı verir)."""
        state = {"slices": slices}
        progress.track_state(lambda: copy.deepcopy(state))
        seen = sum(x["got"] for x in slices)
        progress.start(total, max(total, seen))
        progress.advance(seen)
        inbox: queue.Queue = queue.Queue()
        stop = threading.Event()
        room = {i: threading.Semaphore(AHEAD) for i in range(len(slices))}

        def run(i):
            sl = slices[i]
            c, drop, size = sl["cursor"], sl["skip"], PAGE_SIZE
            try:
                while not stop.is_set():
                    try:
                        data = request({"query": sl["q"], "resultType": "core", "pageSize": size, "cursorMark": c})
                    except SourceError:
                        if size <= MIN_PAGE:
                            raise
                        size = max(MIN_PAGE, size // 2)  # büyük sayfa sunucuyu zorluyor olabilir: aynı imleçle küçült
                        progress.status(f"Europe PMC yanıt vermedi; sayfa boyutu {size} ile yeniden deneniyor")
                        continue
                    items = (data.get("resultList") or {}).get("result") or []
                    nxt = data.get("nextCursorMark")
                    last = not items or not nxt or nxt == c
                    if drop >= len(items) and not last:  # devamda bu sayfanın tamamı önceden verilmişti
                        drop -= len(items)
                        c = nxt
                        continue
                    while not room[i].acquire(timeout=0.5):
                        if stop.is_set():
                            return
                    inbox.put(("page", i, c, drop, items[drop:], None if last else nxt))
                    if last:
                        inbox.put(("done", i))
                        return
                    c, drop = nxt, 0
            except BaseException as e:  # kaynak hatası, iptal: ana iş parçacığında yeniden fırlatılır
                inbox.put(("error", i, e))

        active = [i for i, x in enumerate(slices) if not x["done"]]
        pool = ThreadPoolExecutor(max_workers=PARALLEL)
        try:
            for i in active:
                pool.submit(run, i)
            left = len(active)
            while left:
                try:
                    msg = inbox.get(timeout=0.5)
                except queue.Empty:
                    progress.sleep(0)  # iptal noktası
                    continue
                if msg[0] == "error":
                    raise msg[2]
                i, sl = msg[1], slices[msg[1]]
                if msg[0] == "done":
                    sl["done"] = True
                    left -= 1
                    continue
                _, _, c, drop, items, nxt = msg
                progress.sleep(0)  # iptal noktası
                for j, item in enumerate(items):
                    sl["cursor"], sl["skip"] = c, drop + j + 1  # durum, verilen kayda kadar
                    sl["got"] += 1
                    seen += 1
                    yield item
                if nxt:
                    sl["cursor"], sl["skip"] = nxt, 0
                room[i].release()
                progress.advance(seen)
        finally:
            stop.set()
            for r in room.values():
                r.release()
            pool.shutdown(wait=False, cancel_futures=True)
        progress.finish()

    def fetch(self, query, settings, progress, start=0):
        """cursorMark ile sayfa sayfa. Devam ederken (start > 0) önceden kaydedilen kayıtlar hafif sayfalarla
        (resultType=idlist, 1.000'lik) atlanır: cursorMark kalıcı saklanmadığından kaldığı yere bu yolla gelinir;
        önceden tam kayıtlar (core) yeniden indirilip atılıyordu (50.000 kayıtta dakikalarca, ekranda "… / 0").
        Sunucu büyük sayfada hata verirse (zaman aşımı, 5xx) aynı sayfa daha küçük boyutla yeniden istenir."""
        request = self._requester(query, progress)
        total = int(request({"pageSize": 1, "resultType": "lite"}).get("hitCount") or 0)
        target = self.target_of(total, self.cap(query.max_results))
        saved = progress.resume_state() or {}
        if saved.get("slices"):  # paralel dilimli iş: dilim imleçlerinden, atlamadan sürer
            yield from self._fetch_sliced(request, saved["slices"], total, progress)
            return
        if not start and target == total and total >= SLICE_MIN:
            progress.status("Europe PMC: arama paralel indirme için bölünüyor…")
            slices = self._slices(request, query, total)
            progress.status(None)
            yield from self._fetch_sliced(request, slices, total, progress)
            return
        progress.start(total, target)
        seen, cursor = 0, "*"
        skip = min(start, target)
        while seen < skip:  # kaldığı yere hızlı ilerleme: kayıt gövdesi istenmez
            progress.status(f"Europe PMC: kaldığı yere ilerleniyor ({seen:,} / {skip:,})".replace(",", "."))
            data = request({"resultType": "idlist", "pageSize": min(SKIP_PAGE, skip - seen), "cursorMark": cursor})
            n = len((data.get("resultList") or {}).get("result") or [])
            nxt = data.get("nextCursorMark")
            if not n or not nxt or nxt == cursor:
                break
            seen += n
            cursor = nxt
            progress.advance(seen)
            progress.sleep(0)  # iptal noktası
        progress.status(None)
        size = PAGE_SIZE
        # Önden getirme: bir sayfa işlenirken (veritabanına yazılırken) sonraki sayfa arka planda istenir. Europe PMC
        # sayfayı hazırlarken 5–15 sn bekletiyor; böylece sunucu ve yazma süreleri üst üste binmez. Sıra aynıdır
        # (aynı cursorMark zinciri), kesintiden devam bozulmaz.
        page = lambda c, n: request({"resultType": "core", "pageSize": n, "cursorMark": c})
        with ThreadPoolExecutor(max_workers=1) as pool:
            pending = pool.submit(page, cursor, min(size, target - seen))
            while pending is not None:
                try:
                    data = pending.result()
                except SourceError:
                    if size <= MIN_PAGE:
                        raise
                    size = max(MIN_PAGE, size // 2)  # büyük sayfa sunucuyu zorluyor olabilir: aynı imleçle küçült
                    progress.status(f"Europe PMC yanıt vermedi; sayfa boyutu {size} ile yeniden deneniyor")
                    pending = pool.submit(page, cursor, min(size, target - seen))
                    continue
                items = ((data.get("resultList") or {}).get("result") or [])[: target - seen]
                nxt = data.get("nextCursorMark")
                more = bool(items) and nxt and nxt != cursor and seen + len(items) < target
                pending = pool.submit(page, nxt, min(size, target - seen - len(items))) if more else None
                if not items:
                    break
                progress.sleep(0)  # iptal noktası
                for item in items:
                    seen += 1
                    if seen > start:
                        yield item
                progress.advance(seen)
                cursor = nxt
        progress.finish()

    multi_type_option_key = "pub_type"
    multi_type_options = {"journal_article": "research-article", "review": "review", "systematic_review": "systematic review",
                          "meta_analysis": "meta-analysis", "rct": "randomized controlled trial", "case_report": "case reports"}
    LANG3 = {"en": "eng", "tr": "tur", "de": "ger", "fr": "fre", "es": "spa"}

    def multi_options(self, crit, settings):
        opts = {"field": {"title_abstract": "title_abstract", "title": "title"}.get(crit.get("field") or "title_abstract", "")}
        native = set()
        if crit.get("language") in self.LANG3:
            opts["language"] = self.LANG3[crit["language"]]; native.add("language")
        if crit.get("exclude_preprints"):
            opts["collection"] = "peer"; native.add("exclude_preprints")
        if crit.get("open_access"):
            opts["availability"] = "oa"; native.add("open_access")
        elif crit.get("require_abstract"):
            opts["availability"] = "abstract"; native.add("require_abstract")
        self._multi_type(crit, opts, native)
        return opts, native, {"humans"}

    def query_preview(self, query):
        return self.build_query(query)

    def rate_quota(self, settings):
        return [{"label": "Hız sınırı", "value": "belgelenmiş sınır yok",
                 "note": "Kasghar saniyede en fazla 5 istek gönderir; anahtar gerekmez."}]

    def check(self, settings):
        n = self._requester(None, Progress())({"query": "sepsis", "pageSize": 1, "resultType": "lite"}).get("hitCount")
        return f"Bağlantı başarılı. Örnek sorguda (sepsis) {int(n or 0):,} kayıt bulundu.".replace(",", ".")

    # --- kayıt dönüşümleri ---
    @staticmethod
    def _type(item) -> tuple[str, str, str]:
        types = {t.lower() for t in ((item.get("pubTypeList") or {}).get("pubType") or [])}
        if item.get("source") == "PPR":
            types.add("preprint")
        label = next((l for t, l in TYPE_LABELS if t in types), "Dergi makalesi")
        if label == "Ön baskı (preprint)":
            return label, "misc", "article"
        if label == "Kitap":
            return label, "book", "book"
        return label, "article", "article-journal"

    def design_terms(self, item):
        if (item.get("source") or "").upper() not in ("MED", "PMC"):   # ön baskı sunucuları vb.: MEDLINE türü yok
            return None
        return ([t for t in ((item.get("pubTypeList") or {}).get("pubType") or []) if isinstance(t, str)],
                [m.get("descriptorName") for m in ((item.get("meshHeadingList") or {}).get("meshHeading") or [])
                 if isinstance(m, dict) and m.get("descriptorName")])

    def summarize(self, item):
        creators = _authors(item)
        authors = [c["name"] or " ".join(x for x in (c["given"], c["family"]) if x) for c in creators]
        title = clean_text(item.get("title") or "")
        if title.endswith(".") and not title.endswith(".."):
            title = title[:-1]
        if title.startswith("[") and title.endswith("]"):
            title = title[1:-1]
        ji = item.get("journalInfo") or {}
        journal = ji.get("journal") or {}
        book = item.get("bookOrReportDetails") or {}
        label, bib, csl = self._type(item)
        subjects = [m.get("descriptorName") for m in ((item.get("meshHeadingList") or {}).get("meshHeading") or [])
                    if m.get("descriptorName")]
        for k in ((item.get("keywordList") or {}).get("keyword") or []):
            if isinstance(k, str) and k.strip() and k not in subjects:  # listede null değerler olabiliyor
                subjects.append(k)
        oa_url = None
        if item.get("isOpenAccess") == "Y":
            for u in ((item.get("fullTextUrlList") or {}).get("fullTextUrl") or []):
                if u.get("availabilityCode") == "OA":
                    oa_url = u.get("url")
                    break
        doi = item.get("doi")
        year = item.get("pubYear") or ji.get("yearOfPublication")
        return {
            "title": title or None, "authors": authors, "creators": creators,
            "year": int(year) if str(year or "").isdigit() else None,
            "published": item.get("firstPublicationDate") or item.get("electronicPublicationDate"),
            "container": clean_text(journal.get("title") or book.get("publisher") or "") or None,
            "entry_type": bib, "type_label": label, "csl_type": csl,
            "language": item.get("language"), "doi": doi,
            "url": f"https://doi.org/{doi}" if doi else f"https://europepmc.org/article/{item.get('source')}/{item.get('id')}",
            "publisher": clean_text(book.get("publisher") or "") or None,
            "volume": ji.get("volume"), "issue": ji.get("issue"), "pages": item.get("pageInfo"),
            "issn": list(dict.fromkeys(x for x in (journal.get("issn"), journal.get("essn")) if x)), "isbn": [],
            "subjects": subjects,
            "abstract": re.sub(r"^Abstract\s+", "", clean_text(item.get("abstractText") or "")) or None,
            "cited_by": item.get("citedByCount"), "pmid": item.get("pmid"), "pmcid": item.get("pmcid"),
            "oa_url": oa_url,
        }

    # commentCorrection.type → (ilişki türü, yön)
    CC_TYPES = {"retraction of": ("retraction", "to"), "retraction in": ("retraction", "from"),
                "erratum for": ("correction", "to"), "erratum in": ("correction", "from"),
                "correction for": ("correction", "to"), "correction in": ("correction", "from"),
                "expression of concern for": ("concern", "to"), "expression of concern in": ("concern", "from"),
                "preprint of": ("preprint", "from"), "preprint in": ("preprint", "to"),
                "update of": ("version", "to"), "update in": ("version", "from")}

    def relations(self, item):
        out = []
        for c in ((item.get("commentCorrectionList") or {}).get("commentCorrection") or []):
            kind = self.CC_TYPES.get(str(c.get("type") or "").strip().lower())
            if not kind:
                continue
            rel = {"kind": kind[0], "dir": kind[1]}
            m = re.search(r"10\.\d{4,9}/\S+", c.get("reference") or "")
            if c.get("source") == "MED" and str(c.get("id") or "").isdigit():
                rel["pmid"] = str(c["id"])
            elif m:
                rel["doi"] = m.group(0).rstrip(".,;").lower()
            if len(rel) > 2:
                out.append(rel)
        return out

    def is_retracted(self, item):
        types = {t.lower() for t in ((item.get("pubTypeList") or {}).get("pubType") or [])}
        return "retracted publication" in types or any(
            r["kind"] == "retraction" and r["dir"] == "from" for r in self.relations(item))

    def item_id(self, item):
        return f"{item.get('source')}:{item.get('id')}" if item.get("id") else None

    def to_bibtex(self, item, used_keys, overrides=None):
        m = self.summarize(item)
        fields: list[tuple[str, str]] = []

        def add(name, value, escape=True):
            if value not in (None, "", []):
                fields.append((name, bib_escape(str(value)) if escape else str(value)))

        names = []
        for c in m["creators"]:
            if c.get("family"):
                names.append(bib_escape(f"{c['family']}, {c['given']}" if c.get("given") else c["family"]))
            elif c.get("name"):
                names.append("{" + bib_escape(c["name"]) + "}")
        fields.append(("author", " and ".join(names)))
        add("title", m["title"])
        if m["entry_type"] == "article":
            add("journal", m["container"])
        elif m["container"]:
            add("howpublished", m["container"])
        add("year", m["year"])
        date = (m["published"] or "").split("-")
        if len(date) > 1 and date[1].isdigit() and 1 <= int(date[1]) <= 12:
            fields.append(("month", MONTHS[int(date[1]) - 1]))
        add("volume", m["volume"])
        add("number", m["issue"])
        if m["pages"]:
            add("pages", m["pages"].replace("-", "--", 1) if "--" not in m["pages"] else m["pages"])
        add("issn", ", ".join(x for x in m["issn"] if isinstance(x, str) and x))
        add("doi", m["doi"], escape=False)
        add("pmid", m["pmid"], escape=False)
        add("pmcid", m["pmcid"], escape=False)
        add("url", m["url"], escape=False)
        add("language", normalize_lang(m["language"]))
        add("keywords", ", ".join(x for x in m["subjects"] if isinstance(x, str) and x))
        add("abstract", m["abstract"])
        if m["type_label"] == "Ön baskı (preprint)":
            add("note", "Preprint")
        first = m["creators"][0] if m["creators"] else {}
        key = make_key(first.get("family") or first.get("name"), m["year"], m["title"], used_keys)
        return render_entry(m["entry_type"], key, apply_overrides(fields, overrides))
