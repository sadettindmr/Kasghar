"""Semantic Scholar kaynağı (Allen Institute for AI; Graph API: https://api.semanticscholar.org/graph/v1).

Tüm disiplinlerde 200 milyondan fazla makale; başlık ve özette arama, atıf sayıları, açık erişim PDF
bağlantıları, alan (field of study) bilgisi. Toplu arama uç noktası kullanılır:
GET /paper/search/bulk?query=…&fields=…&year=…&token=… → {total, token, data[≤1000]}.

- Sorgu söz dizimi (bulk): + (VE), | (VEYA), - (DEĞİL), "ifade", * önek, ( ) gruplama; başlık ve
  özette aranır. AND / OR / NOT yazılırsa bu işaretlere çevrilir.
- Filtreler: year=2016-2018, publicationTypes=Review,…, fieldsOfStudy=Medicine,…, openAccessPdf,
  minCitationCount; sort=citationCount:desc | publicationDate:desc (yoksa belirli bir sırayla).
- Token ile sayfa sayfa (1000'er); bu yolla en fazla 10.000.000 kayıt (belgeler). Devam durumu token +
  sayfadaki sıra olarak saklanır (eskiden önceki sayfalar yeniden indirilip atlanıyordu).
- Hız: API anahtarıyla saniyede 1 istek (tüm uç noktalarda). Aralık isteğin başından ölçülür (hold=False):
  yanıt süresi beklemeye eklenmez. Tüm sonuçlar istenen ve yıl aralığı verilmiş büyük aramalar yıllara
  bölünüp PARALLEL dilim aynı anda indirilir (istek hızı yine sınırda; yalnızca yanıt süreleri üst üste biner).
- Anahtar x-api-key başlığıyla gönderilir; geçersiz anahtar 403. Anahtar 429 (API Gateway
  TooManyRequestsException) alırsa — Kasım 2026'da yeni anahtar her istekte 429 alırken anahtarsız istek
  geçiyordu; etkinleşince de aralıklı 429 aldı — 5 sn arayla bile —, ortak havuz ise çoğunlukla geçti) o istek
  beklemeden anahtarsız (ortak havuz) tekrarlanır; sonraki istek yine anahtarla denenir. Art arda KEY_FAILS_MAX
  anahtar 429'unda anahtar KEY_PAUSE süresince dinlendirilir ve bildirilir. S2 429'da Retry-After göndermez: üstel beklemeyle birkaç kez yeniden denenir (S2 SSS önerisi).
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
from common import FRIENDLY, Progress, RateLimiter, SourceError, http_get_json, is_quick
from sources.base import Field, SearchQuery, Source
from sources.openalex import split_name  # "Ad Soyad" -> (ad, soyad); soyadı önekleri (van, de…) soyada katılır
from version import __version__

API_URL = "https://api.semanticscholar.org/graph/v1/paper/search/bulk"
PAGE_SIZE = 1000
INTERVAL = 1.0     # saniyede 1 istek (RateLimiter %10 pay ekler)
PARALLEL = 3       # aynı anda indirilen yıl dilimi
SLICE_MIN = 5000   # bundan çok sonuçta (tümü istenmişse ve yıl aralığı varsa) yıllara bölünür
KEY_PAUSE = 600    # art arda KEY_FAILS_MAX anahtar 429'unda bu süre (sn) anahtarsız devam edilir
KEY_FAILS_MAX = 3
BACKOFF = (5, 15, 30, 60)   # 429'da (Retry-After yok) bekleme süreleri
QUICK_BACKOFF = (2, 3, 4)   # sayım / önizleme: her denemede önce anahtar, 429 alırsa hemen anahtarsız
RETRY_LATER = 300
COUNT_KEEP = 7 * 86400      # son bilinen sayım bu kadar süre gösterilebilir
_count_cache: dict[str, tuple[int, float]] = {}           # bekleme süreleri tükenince iş bu kadar sonra kendiliğinden sürdürülür


class _KeyThrottled(SourceError):
    """Anahtarlı istek 429 aldı: ortak havuzla yeniden denenecek."""


_key_paused_until = 0.0   # süreç içi: anahtarın dinlendirildiği an + KEY_PAUSE
_key_fails = 0            # art arda anahtar 429'u (paralel dilimler ortak sayar)
_key_lock = threading.Lock()


def key_paused() -> bool:
    return time.time() < _key_paused_until


def pause_key() -> None:
    global _key_paused_until, _key_fails
    with _key_lock:
        _key_paused_until, _key_fails = time.time() + KEY_PAUSE, 0


def key_result(ok: bool) -> None:
    """Anahtarlı isteğin sonucu: başarı sayacı sıfırlar; art arda KEY_FAILS_MAX 429 anahtarı dinlendirir."""
    global _key_fails
    with _key_lock:
        _key_fails = 0 if ok else _key_fails + 1
        tired = _key_fails >= KEY_FAILS_MAX
    if tired:
        pause_key()
FIELDS = ("paperId,externalIds,title,abstract,venue,publicationVenue,year,publicationDate,authors,"
          "citationCount,journal,publicationTypes,fieldsOfStudy,isOpenAccess,openAccessPdf,url")

# publicationTypes içinden öncelik sırasıyla (ilk eşleşen) -> Türkçe etiket
TYPE_LABELS = [
    ("MetaAnalysis", "Meta-analiz"), ("Review", "Derleme"), ("ClinicalTrial", "Klinik çalışma"),
    ("CaseReport", "Olgu sunumu"), ("Editorial", "Editöryal"), ("LettersAndComments", "Mektup"),
    ("Conference", "Bildiri"), ("BookSection", "Kitap bölümü"), ("Book", "Kitap"), ("Dataset", "Veri seti"),
    ("News", "Diğer"), ("Study", "Dergi makalesi"), ("JournalArticle", "Dergi makalesi"),
]
SORTS = {"relevance": None, "published": "publicationDate:desc", "cited": "citationCount:desc"}


def _fatal(code: int, body: str) -> str | None:
    if code == 403:
        return "Semantic Scholar API anahtarı geçersiz (Admin > Ayarlar > Kaynaklar > Semantic Scholar)."
    if code == 400:
        return FRIENDLY["query"].format(name="Semantic Scholar")
    return None


def _bulk_query(text: str) -> str:
    """AND / OR / NOT yazımını Semantic Scholar toplu arama işaretlerine çevirir."""
    text = re.sub(r"\s+AND\s+NOT\s+", " -", text)
    text = re.sub(r"\s+NOT\s+", " -", text)
    text = re.sub(r"^NOT\s+", "-", text)
    text = re.sub(r"\s+OR\s+", " | ", text)
    text = re.sub(r"\s+AND\s+", " + ", text)
    return text.strip()


class SemanticScholarSource(Source):
    cost = 1  # bkz. Source.cost
    id = "semanticscholar"
    name = "Semantic Scholar"
    abbr = "S2"
    tagline = "Tüm disiplinler · atıf ve açık erişim"
    description = ("Allen Institute for AI'ın tüm disiplinleri kapsayan akademik arama motoru: başlık ve özette "
                   "arama, atıf sayıları, açık erişim PDF bağlantıları ve alan bilgisi.")
    homepage = "https://www.semanticscholar.org/product/api"
    max_results = None  # token ile (belgelere göre en fazla 10 milyon)
    page_size = PAGE_SIZE
    supports_incremental = False
    type_terms = {**{t: l for t, l in TYPE_LABELS}, "(tür yok)": "Dergi makalesi"}
    type_note = ("Semantic Scholar bir kayda birden çok tür (publicationTypes) verir; listedeki sıraya göre ilk "
                 "eşleşen kullanılır.")

    facts = [
        "Tüm sonuçlar sayfa başına 1.000 kayıtla alınır (bu yolla en fazla 10 milyon kayıt); büyük aramalar yıllara "
        "bölünüp paralel indirilir.",
        "Başlık ve özette arar; + (VE), | (VEYA), - (DEĞİL), \"ifade\" ve * kullanılabilir (AND / OR / NOT "
        "yazılırsa çevrilir).",
        "API anahtarıyla saniyede 1 istek. Anahtarsız istekler ortak havuzdan gider ve yoğunlukta sık sık "
        "reddedilir (429); ücretsiz anahtar önerilir. Anahtar 429 alırsa (etkin değil / kısıtlı) istekler geçici "
        "olarak anahtarsız sürer.",
        "Gelen veriler: başlık, özet, yazarlar, yayın yeri, yıl ve tarih, DOI, PMID, PMCID, arXiv, yayın türü, "
        "alan (field of study), atıf sayısı, açık erişim PDF bağlantısı.",
    ]

    settings_fields = [
        Field("api_key", "Semantic Scholar API anahtarı", "secret",
              help="semanticscholar.org/product/api#api-key-form adresinden ücretsiz istenir. Anahtarsız da çalışır "
                   "ama ortak havuz yoğunken istekler reddedilebilir."),
    ]

    search_options = [
        Field("pub_type", "Yayın türü", "select", default="", options=[
            ("", "Tümü"), ("JournalArticle", "Dergi makalesi"), ("Review", "Derleme"), ("MetaAnalysis", "Meta-analiz"),
            ("ClinicalTrial", "Klinik çalışma"), ("CaseReport", "Olgu sunumu"), ("Conference", "Bildiri")]),
        Field("field_of_study", "Alan", "select", default="", options=[
            ("", "Tümü"), ("Medicine", "Tıp"), ("Biology", "Biyoloji"), ("Computer Science", "Bilgisayar bilimi"),
            ("Psychology", "Psikoloji"), ("Chemistry", "Kimya"), ("Engineering", "Mühendislik"),
            ("Education", "Eğitim"), ("Economics", "Ekonomi")]),
        Field("availability", "Erişim", "select", default="", options=[("", "Tümü"), ("oa", "Açık erişim PDF'i olanlar")]),
        Field("min_citations", "En az atıf sayısı", "number", placeholder="ör. 10"),
        Field("sort", "Sıralama (kısmi indirmede öncelik)", "select", default="relevance",
              options=[("relevance", "Varsayılan"), ("published", "En yeni"), ("cited", "En çok atıf alan")]),
    ]

    def _requester(self, query: SearchQuery | None, settings: dict, progress: Progress):
        params = {"fields": FIELDS}
        if query:
            o = query.options
            params["query"] = _bulk_query(query.keywords)
            if query.from_year or query.to_year:
                params["year"] = f"{query.from_year or ''}-{query.to_year or ''}"
            if o.get("pub_type"):
                params["publicationTypes"] = o["pub_type"]
            if o.get("field_of_study"):
                params["fieldsOfStudy"] = o["field_of_study"]
            if o.get("availability") == "oa":
                params["openAccessPdf"] = ""
            if o.get("min_citations"):
                params["minCitationCount"] = int(o["min_citations"])
            if SORTS.get(o.get("sort") or "relevance"):
                params["sort"] = SORTS[o["sort"]]
        base_headers = {"User-Agent": f"Kasghar/{__version__} (Python urllib)"}
        key = (settings.get("api_key") or "").strip()
        # saniyede 1 istek, aralık isteğin başından (yanıt süresi beklemeye eklenmez); arama ve tam metin
        # aynı sıra dosyasını (semanticscholar) paylaşır: toplam hız sınırı aşılmaz
        limiter = RateLimiter(self.id, default_interval=INTERVAL, use_headers=False, hold=False)

        def request(extra):
            url = f"{API_URL}?{urllib.parse.urlencode({**params, **extra})}"
            # sayım gibi kısa isteklerde uzun bekleme yok; yine de birkaç kısa deneme (S2 yoğunken anahtarlı ve
            # anahtarsız istekler aralıktan bağımsız olarak ~%40–60 oranında 429 alıyor)
            waits = list(QUICK_BACKOFF) if is_quick() else list(BACKOFF)
            wait, skip_key = 0, False
            while True:
                if wait:
                    progress.status(f"Semantic Scholar sınırı: {wait} sn bekleniyor")
                    progress.sleep(wait)
                wait = 0
                use_key = bool(key) and not key_paused() and not skip_key

                def fatal(code, body, use_key=use_key):
                    if code == 429 and use_key:
                        return _KeyThrottled("Semantic Scholar API anahtarı istek sınırına takıldı.", f"HTTP 429: {body[:300]}")
                    return _fatal(code, body)
                headers = {**base_headers, **({"x-api-key": key} if use_key else {})}
                try:
                    data = http_get_json(url, headers, limiter, progress, self.name, fatal=fatal, retries=5)
                except _KeyThrottled:
                    key_result(False)   # bu istek beklemeden anahtarsız; art arda 429'da anahtar dinlenir
                    self.observe(key_throttled=True)
                    if key_paused():
                        progress.status("Semantic Scholar API anahtarı art arda 429 aldı; 10 dk ortak havuzla (anahtarsız) sürdürülüyor")
                    skip_key = True
                    continue
                except SourceError as e:
                    # 429 (Retry-After yok) → ortak havuz yoğun: üstel beklemeyle yeniden dene
                    if "429" not in str(e.detail or ""):
                        raise
                    if not waits:
                        # ortak havuz uzun süre yoğun: iş "yarım kaldı" (limited) bitmez, RETRY_LATER sn sonra
                        # kendiliğinden kaldığı yerden sürdürülür (literatür taraması da onu bekler)
                        if is_quick():
                            raise
                        raise SourceError(str(e), e.detail, retry_at=time.time() + RETRY_LATER) from e
                    wait = waits.pop(0)
                    continue
                progress.status(None)
                if use_key:
                    key_result(True)
                self.observe(key_ok=use_key or None, keyless=not use_key or None)
                return data
        return request

    def count(self, query, settings):
        # Toplu arama sayfa boyutunu almaz; toplamı en hafif alanla (yalnızca paperId) isteriz
        return self.count_details(query, settings)[0]

    def count_details(self, query, settings):
        """başarılı sayım saklanır (COUNT_KEEP); S2 yoğunluktan yanıt vermezse son bilinen sayı notla döner."""
        key = repr((query.keywords, query.from_year, query.to_year, sorted((query.options or {}).items())))
        try:
            n = int(self._requester(query, settings, Progress())({"fields": "paperId"}).get("total") or 0)
        except SourceError as e:
            old = _count_cache.get(key)
            if "429" not in str(e.detail or "") or not old or time.time() - old[1] > COUNT_KEEP:
                raise
            when = time.strftime("%d.%m.%Y %H:%M", time.localtime(old[1]))
            return old[0], [f"Semantic Scholar şu an yoğun (429); son bilinen sayı gösteriliyor ({when})."]
        _count_cache[key] = (n, time.time())
        return n, []

    def fetch(self, query, settings, progress, start=0):
        """büyük aramalar (tümü istenmiş, yıl aralığı var) yıl dilimlerine bölünüp paralel indirilir; diğerleri
        tek token zinciriyle, sonraki sayfa önden istenerek. Devam durumu (track_state) token + sayfadaki sıradır."""
        request = self._requester(query, settings, progress)
        saved = progress.resume_state() or {}
        if saved.get("slices"):
            yield from self._fetch_sliced(request, saved["slices"], saved.get("total") or 0, progress)
            return
        first = request({}) if not saved.get("chain") else None
        total = int((first or {}).get("total") or saved.get("total") or 0)
        target = self.target_of(total, self.cap(query.max_results))
        if (first is not None and not start and target == total and total >= SLICE_MIN
                and query.from_year and query.to_year and query.to_year > query.from_year):
            slices = [{"year": y, "token": None, "skip": 0, "got": 0, "done": False}
                      for y in range(query.to_year, query.from_year - 1, -1)]
            yield from self._fetch_sliced(request, slices, total, progress)
            return
        yield from self._fetch_chain(request, first, total, target, start, saved.get("chain"), progress)

    def _fetch_chain(self, request, first, total, target, start, chain, progress):
        """Tek token zinciri. chain = {token: bu sayfayı veren token (None: ilk), skip: sayfada verilen, seen}."""
        state = {"total": total, "chain": dict(chain or {"token": None, "skip": 0, "seen": 0})}
        progress.track_state(lambda: copy.deepcopy(state))
        st = state["chain"]
        seen, drop = st["seen"], st["skip"]
        progress.start(total, target)
        progress.advance(seen)
        page = lambda tok: request({"token": tok} if tok else {})
        legacy = start if not chain else 0   # eski işler (token saklanmamış): baştan, start kadar atlanır
        data = first if first is not None and not st["token"] else None
        with ThreadPoolExecutor(max_workers=1) as pool:
            if data is None:
                try:
                    data = page(st["token"])
                except SourceError:
                    if not st["token"]:
                        raise
                    # token süresi dolmuş olabilir: baştan, verilenler atlanarak
                    legacy, seen, drop, st["token"] = seen, 0, 0, None
                    data = page(None)
            while True:
                items = (data.get("data") or [])[drop:][: max(0, target - seen)]
                nxt = data.get("token")
                more = bool(items) and nxt and seen + len(items) < target
                pending = pool.submit(page, nxt) if more else None   # önden getirme: yazarken sonraki sayfa iner
                for j, item in enumerate(items):
                    seen += 1
                    st["skip"], st["seen"] = drop + j + 1, seen
                    if seen > legacy:
                        yield item
                progress.advance(seen)
                if not pending:
                    break
                progress.sleep(0)  # iptal noktası
                data = pending.result()
                st["token"], st["skip"], drop = nxt, 0, 0
        progress.finish()

    def _fetch_sliced(self, request, slices, total, progress):
        """Yıl dilimleri PARALLEL kadar aynı anda; kayıtlar hazır olan sayfa sırasıyla verilir. Durum: dilim başına
        o sayfayı veren token + sayfada verilen kayıt sayısı (Europe PMC _fetch_sliced ile aynı düzen)."""
        state = {"total": total, "slices": slices}
        progress.track_state(lambda: copy.deepcopy(state))
        seen = sum(x["got"] for x in slices)
        progress.start(total, max(total, seen))
        progress.advance(seen)
        inbox: queue.Queue = queue.Queue()
        stop = threading.Event()
        room = {i: threading.Semaphore(2) for i in range(len(slices))}

        def run(i):
            sl = slices[i]
            tok, drop = sl["token"], sl["skip"]
            try:
                while not stop.is_set():
                    extra = {"year": str(sl["year"]), **({"token": tok} if tok else {})}
                    try:
                        data = request(extra)
                    except SourceError:
                        if not tok or sl["got"] == 0:
                            raise
                        # süresi dolmuş token: dilim baştan, verilenler atlanarak
                        tok, drop = None, sl["got"]
                        continue
                    items = data.get("data") or []
                    nxt = data.get("token")
                    last = not items or not nxt
                    if drop >= len(items) and not last:
                        drop -= len(items)
                        tok = nxt
                        continue
                    while not room[i].acquire(timeout=0.5):
                        if stop.is_set():
                            return
                    inbox.put(("page", i, tok, drop, items[drop:], None if last else nxt))
                    if last:
                        inbox.put(("done", i))
                        return
                    tok, drop = nxt, 0
            except BaseException as e:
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
                    progress.sleep(0)
                    continue
                if msg[0] == "error":
                    raise msg[2]
                i, sl = msg[1], slices[msg[1]]
                if msg[0] == "done":
                    sl["done"] = True
                    left -= 1
                    continue
                _, _, tok, drop, items, nxt = msg
                progress.sleep(0)
                for j, item in enumerate(items):
                    sl["token"], sl["skip"] = tok, drop + j + 1
                    sl["got"] += 1
                    seen += 1
                    yield item
                if nxt:
                    sl["token"], sl["skip"] = nxt, 0
                room[i].release()
                progress.advance(seen)
        finally:
            stop.set()
            for r in room.values():
                r.release()
            pool.shutdown(wait=False, cancel_futures=True)
        progress.finish()

    multi_type_option_key = "pub_type"
    multi_type_options = {"journal_article": "JournalArticle", "review": "Review", "meta_analysis": "MetaAnalysis",
                          "clinical_trial": "ClinicalTrial", "case_report": "CaseReport", "conference_paper": "Conference"}

    def multi_options(self, crit, settings):
        opts, native = {}, set()
        if crit.get("open_access"):
            opts["availability"] = "oa"; native.add("open_access")
        if crit.get("min_citations"):
            opts["min_citations"] = int(crit["min_citations"]); native.add("min_citations")
        self._multi_type(crit, opts, native)
        return opts, native, {"humans"}  # alan seçimi yok: her zaman başlık + özet

    def query_preview(self, query):
        return f"query={_bulk_query(query.keywords)} (başlık + özet)"

    def check(self, settings):
        """anahtar ayrıca denenir; anahtar 429 alıp anahtarsız istek geçiyorsa bu açıkça bildirilir."""
        key = (settings.get("api_key") or "").strip()
        probe = {"query": "sepsis", "year": "2016", "fields": "paperId"}
        url = f"{API_URL}?{urllib.parse.urlencode(probe)}"
        ua = {"User-Agent": f"Kasghar/{__version__} (Python urllib)"}
        limiter = RateLimiter(self.id, default_interval=INTERVAL, use_headers=False, hold=False)
        key_note = ""
        if key:
            # anahtar 3 kez denenir: S2 etkin anahtara da aralıklı 429 verebiliyor (Kasım 2026)
            ok = fails = 0
            total = None
            for _ in range(3):
                try:
                    data = http_get_json(url, {**ua, "x-api-key": key}, limiter, Progress(), self.name, fatal=_fatal, retries=1)
                    ok, total = ok + 1, int(data.get("total") or 0)
                except SourceError as e:
                    if "429" not in str(e.detail or ""):
                        raise
                    fails += 1
            if ok:
                self.observe(key_ok=True)
                n = f"{total:,}".replace(",", ".")
                return (f"Bağlantı başarılı, API anahtarı geçerli ve etkin. Örnek sorguda (sepsis, 2016) {n} kayıt."
                        + (f" Ancak 3 denemenin {fails} tanesi 429 aldı: Semantic Scholar anahtarı aralıklı kısıtlıyor; reddedilen "
                           "istekler beklemeden anahtarsız (ortak havuz) tekrarlanır." if fails else ""))
            key_note = (" API anahtarı art arda 3 istekte 429 aldı (Semantic Scholar tarafında kısıtlı ya da yoğun). "
                        "Aramalarda reddedilen istekler anahtarsız (ortak havuz) tekrarlanır; sorun sürerse Semantic "
                        "Scholar'a (api.semanticscholar.org) yazın.")
        data = http_get_json(url, ua, limiter, Progress(), self.name, fatal=_fatal, retries=2)
        n = f"{int(data.get('total') or 0):,}".replace(",", ".")
        if key_note:
            raise SourceError(f"Anahtarsız erişim çalışıyor (örnek sorguda {n} kayıt), ancak:{key_note}")
        return (f"Bağlantı başarılı. Örnek sorguda (sepsis, 2016) {n} kayıt. Anahtar girilmemiş: ortak havuz kullanılıyor "
                "(yoğunlukta 429).")

    def notices(self, settings):
        if settings.get("api_key"):
            return []
        return ["Semantic Scholar için API anahtarı girilmemiş: istekler ortak havuzdan gider ve yoğunlukta "
                "reddedilebilir. Ücretsiz anahtarı Admin > Ayarlar > Kaynaklar > Semantic Scholar'a girebilirsiniz."]

    def rate_quota(self, settings):
        rows = [{"label": "Hız sınırı", "value": "saniyede 1 istek (API anahtarı; Kasghar ~1,1 sn arayla gönderir, "
                 "büyük aramalarda yıl dilimleri paralel)" if settings.get("api_key") else "ortak havuz (anahtarsız; yoğunlukta 429)"}]
        if settings.get("api_key") and (key_paused() or self.observed.get("key_throttled")):
            rows.append({"label": "Anahtar durumu", "value": "429 alıyor: istekler geçici olarak anahtarsız (ortak havuz)",
                         "note": "Anahtar henüz etkinleşmemiş ya da kısıtlanmış olabilir; Bağlantıyı test et ile denetleyin."})
        if settings.get("api_key"):
            o = self.observed
            rows.append({"label": "Anahtarla son başarılı istek", "value": "bu oturumda" if o.get("key_ok") else "bu oturumda yok",
                         "at": o.get("at") if o.get("key_ok") else None,
                         "note": "Uzun süre kullanılmayan anahtarlar Semantic Scholar tarafından iptal edilebilir; "
                                 "Bağlantıyı test et anahtarın hâlâ geçerli olduğunu tek istekle denetler."})
        return rows

    # --- kayıt dönüşümleri ---
    def summarize(self, item):
        creators, authors = [], []
        for a in item.get("authors") or []:
            name = clean_text(a.get("name") or "")
            if not name:
                continue
            authors.append(name)
            given, family = split_name(name)
            creators.append({"family": family, "given": given, "name": None})
        ids = item.get("externalIds") or {}
        types = set(item.get("publicationTypes") or [])
        label = next((l for t, l in TYPE_LABELS if t in types), "Dergi makalesi")
        bib, csl = ("inproceedings", "paper-conference") if label == "Bildiri" else \
                   ("incollection", "chapter") if label == "Kitap bölümü" else \
                   ("book", "book") if label == "Kitap" else ("misc", "dataset") if label == "Veri seti" else \
                   ("article", "article-journal")
        journal = item.get("journal") or {}
        venue = item.get("publicationVenue") or {}
        doi = ids.get("DOI")
        pmcid = ids.get("PubMedCentral")
        pdf = (item.get("openAccessPdf") or {}).get("url") or None
        return {
            "title": clean_text(item.get("title") or "") or None, "authors": authors, "creators": creators,
            "year": item.get("year"), "published": item.get("publicationDate"),
            "container": clean_text(journal.get("name") or venue.get("name") or item.get("venue") or "") or None,
            "entry_type": bib, "type_label": label, "csl_type": csl, "language": None, "doi": doi,
            "url": f"https://doi.org/{doi}" if doi else item.get("url"), "publisher": None,
            "volume": (journal.get("volume") or "").strip() or None, "issue": None,
            "pages": re.sub(r"\s+", "", journal.get("pages") or "") or None,
            "issn": [venue["issn"]] if venue.get("issn") else [], "isbn": [],
            "subjects": list(item.get("fieldsOfStudy") or []),
            "abstract": clean_text(item.get("abstract") or "") or None,
            "cited_by": item.get("citationCount"), "pmid": ids.get("PubMed"),
            "pmcid": (f"PMC{pmcid}" if pmcid and not str(pmcid).startswith("PMC") else pmcid) or None,
            "oa_url": pdf or (item.get("url") if item.get("isOpenAccess") else None),
            "semanticscholar": item.get("paperId"), "arxiv": ids.get("ArXiv"),
        }

    def item_id(self, item):
        return item.get("paperId")

    def to_bibtex(self, item, used_keys, overrides=None):
        m = self.summarize(item)
        fields: list[tuple[str, str]] = []

        def add(name, value, escape=True):
            if value not in (None, "", []):
                fields.append((name, bib_escape(str(value)) if escape else str(value)))

        names = [bib_escape(f"{c['family']}, {c['given']}" if c.get("given") else c["family"]) for c in m["creators"]]
        fields.append(("author", " and ".join(names)))
        add("title", m["title"])
        add("journal" if m["entry_type"] == "article" else "booktitle", m["container"])
        add("year", m["year"])
        date = (m["published"] or "").split("-")
        if len(date) > 1 and date[1].isdigit() and 1 <= int(date[1]) <= 12:
            fields.append(("month", MONTHS[int(date[1]) - 1]))
        add("volume", m["volume"])
        if m["pages"]:
            add("pages", m["pages"].replace("-", "--", 1) if "--" not in m["pages"] else m["pages"])
        add("doi", m["doi"], escape=False)
        add("pmid", m["pmid"], escape=False)
        add("pmcid", m["pmcid"], escape=False)
        add("eprint", m["arxiv"], escape=False)
        add("url", m["url"], escape=False)
        add("keywords", ", ".join(x for x in m["subjects"] if isinstance(x, str) and x))
        add("abstract", m["abstract"])
        first = m["creators"][0] if m["creators"] else {}
        key = make_key(first.get("family"), m["year"], m["title"], used_keys)
        return render_entry(m["entry_type"], key, apply_overrides(fields, overrides))
