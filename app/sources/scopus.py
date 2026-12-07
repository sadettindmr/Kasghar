"""Scopus kaynağı (Elsevier Scopus Search API: https://api.elsevier.com/content/search/scopus).

Scopus abonelikli bir veritabanıdır: Elsevier geliştirici portalından (dev.elsevier.com) ücretsiz
bir API anahtarı alınır, ancak sonuçlar kurumun Scopus aboneliğine göre açılır. Kurum ağından
(IP ile) ya da kurumun verdiği "Insttoken" ile tam erişim sağlanır; abonelik yoksa istekler
reddedilir.

- Sorgu söz dizimi: Scopus gelişmiş arama (TITLE-ABS-KEY(...), TITLE(...), AUTH(...), SRCTITLE(...),
  DOI(...), AND / OR / AND NOT, "ifade", * joker). Yıl, belge türü, dil ve açık erişim filtreleri
  sorguya eklenir (PUBYEAR > N, DOCTYPE(ar), LANGUAGE(english), OPENACCESS(1)).
- Sayfa boyutu: kurum erişimiyle (kurum ağı / Insttoken) STANDARD görünümde 200 kayıt, COMPLETE görünümde ve
  kurum dışında 25 (fazlası "Exceeds the maximum number allowed for the service level" ile reddedilir; o
  zaman 25'e inilir). Tüm sonuçlar cursor=* ile alınır (sınır yok); cursor desteklenmezse (kurum ağı /
  Insttoken yok) start/count ile en fazla 5.000 kayıt: iş "yarım kaldı" biter, kurum ağından Sürdür ile
  kaldığı yerden devam eder.
- büyük aramalar (tümü istenmiş, yıl sınırı var, cursor kullanılabiliyor) yayın yıllarına bölünür ve
  PARALLEL dilim aynı anda indirilir (her dilim kendi cursor zinciri; istek başlangıçları yine saniyede ≤ 8).
- view=STANDARD temel alanları (ilk yazar, dergi, tarih, DOI, PMID, atıf sayısı) verir; COMPLETE
  ek olarak tüm yazarları, özeti ve anahtar kelimeleri verir ve abonelik gerektirir.
- Kotalar: saniyede 9 istek, haftalık 20.000 istek (anahtar başına). Yanıt başlıkları
  X-RateLimit-Limit / X-RateLimit-Remaining / X-RateLimit-Reset.
- Geçersiz anahtar: HTTP 401 {"service-error": {"status": {"statusCode": "AUTHENTICATION_ERROR"}}};
  yetkisiz görünüm / abonelik yok: 401 veya 403 AUTHORIZATION_ERROR.
"""

from __future__ import annotations

import copy
import dataclasses
import json
import queue
import random
import threading
import re
import time
import urllib.parse
from concurrent.futures import ThreadPoolExecutor

from bibtex import MONTHS, apply_overrides, bib_escape, clean_text, make_key, render_entry
from common import FRIENDLY, Progress, RateLimiter, SourceError, http_get_json
from sources.base import Field, SearchQuery, Source
from version import __version__

API_URL = "https://api.elsevier.com/content/search/scopus"
PAGE_SIZE = 25     # COMPLETE görünüm ve kurum dışı üst sınırı
PAGE_MAX = 200     # kurum erişimiyle STANDARD görünüm üst sınırı
PARALLEL = 6       # aynı anda indirilen yıl dilimi (200 kayıtlık yanıt ~5 sn sürer)
SLICE_MIN = 5000   # bundan çok sonuçta (tümü istenmişse ve yıl sınırı varsa) yıllara bölünür
SLICE_FLOOR = 1990 # alt sınır verilmemişse en eski dilim: bu yıl ve öncesi
PAGE_TOO_BIG = "Scopus: bu sayfa boyutu erişim düzeyinizde izinli değil"
OFFSET_MAX = 5000  # start + count sınırı (cursor kullanılamazsa)
CURSOR_RESTRICTED = "Scopus: bu API anahtarı cursor (derin sayfalama) kullanamıyor"

# Scopus belge türü (subtype) -> Türkçe etiket (pubtypes sözlüğüyle Kasghar türüne eşlenir)
SUBTYPES = {
    "ar": ("Article", "Dergi makalesi"), "re": ("Review", "Derleme"), "cp": ("Conference Paper", "Bildiri"),
    "ch": ("Book Chapter", "Kitap bölümü"), "bk": ("Book", "Kitap"), "ed": ("Editorial", "Editöryal"),
    "le": ("Letter", "Mektup"), "no": ("Note", "Yorum"), "sh": ("Short Survey", "Derleme"),
    "er": ("Erratum", "Düzeltme (erratum)"), "tb": ("Retracted", "Geri çekilmiş yayın"),
    "dp": ("Data Paper", "Veri seti"), "cr": ("Conference Review", "Bildiri"), "ab": ("Abstract Report", "Bildiri özeti"),
    "rp": ("Report", "Rapor"), "bz": ("Business Article", "Dergi makalesi"),
}
SORTS = {"relevance": "relevancy", "published": "-coverDate", "cited": "-citedby-count"}


def _fatal(code: int, body: str) -> str | None:
    """Tekrar denemenin anlamsız olduğu hatalar (anahtar, yetki, abonelik)."""
    if code not in (400, 401, 403):
        return None
    try:
        st = (json.loads(body).get("service-error") or {}).get("status") or {}
    except ValueError:
        st = {}
    status, text = st.get("statusCode") or "", st.get("statusText") or body[:200]
    if "maximum number allowed" in text.lower():  # sayfa boyutu erişim düzeyini aşıyor: 25'e inilir
        return PAGE_TOO_BIG
    if "cursor" in text.lower():  # anahtar derin sayfalamaya (cursor) yetkili değil: start/count'a geçilir
        return CURSOR_RESTRICTED
    if status == "AUTHENTICATION_ERROR":
        return "Scopus API anahtarı geçersiz (Admin > Ayarlar > Kaynaklar > Scopus)."
    if status == "AUTHORIZATION_ERROR" or code == 403:
        return ("Scopus erişimi reddedildi: kurum aboneliği gerekiyor. Kurum ağından bağlanın ya da kurumunuzun "
                "verdiği Insttoken'ı Ayarlar'a girin; COMPLETE görünüm seçiliyse STANDARD'ı deneyin.")
    if code == 400:
        return FRIENDLY["query"].format(name="Scopus")
    return None


class ScopusSource(Source):
    cost = 2  # bkz. Source.cost
    id = "scopus"
    name = "Scopus"
    abbr = "SC"
    tagline = "Elsevier · çok disiplinli, abonelikli"
    description = ("Elsevier'in çok disiplinli özet ve atıf veritabanı. Kurum aboneliği ve Elsevier API "
                   "anahtarı gerektirir; kurum ağından ya da kurumun verdiği Insttoken ile erişilir.")
    homepage = "https://dev.elsevier.com/sc_apis.html"
    max_results = None

    @property
    def page_size(self) -> int:  # kalan süre tahmini için: son indirmede kullanılan sayfa boyutu
        return self.observed.get("page") or PAGE_SIZE
    supports_incremental = False  # eklenme tarihine göre süzme (LOAD-DATE) yalnızca bazı aboneliklerde
    requires_key = True
    type_terms = {f"{k} ({v[0]})": v[1] for k, v in SUBTYPES.items()}
    type_note = "Scopus'un subtype alanı (tek değer)."

    facts = [
        "Erişim: Elsevier geliştirici portalından (dev.elsevier.com) ücretsiz API anahtarı + kurum aboneliği. "
        "Kurum ağından bağlanıldığında anahtar yeterlidir; dışarıdan kurumun verdiği Insttoken gerekir.",
        "Kayıt sınırı yok: tüm sonuçlar cursor ile alınır. Kurum erişimiyle STANDARD görünümde sayfa başına 200 kayıt "
        "(COMPLETE görünümde ve kurum dışında 25); büyük aramalar yayın yıllarına bölünüp paralel indirilir "
        "(saniyede en fazla 9 istek).",
        "Arama alanları: başlık-özet-anahtar kelime, yalnızca başlık, yazar, dergi; Scopus gelişmiş arama "
        "söz dizimi (TITLE-ABS-KEY(...), AUTH(...), AND / OR / AND NOT) doğrudan yazılabilir.",
        "Gelen veriler (STANDARD): başlık, ilk yazar, dergi, tarih, cilt/sayı/sayfa, DOI, PMID, ISSN, belge "
        "türü, atıf sayısı, açık erişim durumu. COMPLETE görünüm (abonelik): tüm yazarlar, özet, anahtar kelimeler.",
        "Kota: anahtar başına haftalık 20.000 istek; kalan miktar Admin > Ayarlar > Kaynaklar'da görünür.",
    ]
    access_note = ("Üniversite ağı: Scopus abonelikli olduğu için kurum ağından (veya kurumun Insttoken'ıyla) "
                   "bağlanmak gerekir; kurum dışında yalnızca anahtarla istekler reddedilir.")

    settings_fields = [
        Field("api_key", "Elsevier API anahtarı", "secret",
              help="dev.elsevier.com > I want an API Key ile ücretsiz alınır. Sonuçlar kurumun Scopus aboneliğine göre açılır.",
              placeholder="32 karakter"),
        Field("insttoken", "Kurum belirteci (Insttoken)", "secret",
              help="Kurum ağı dışından erişim için kütüphanenizin Elsevier'den aldığı belirteç (isteğe bağlı)."),
        Field("view", "Görünüm", "select", default="STANDARD", options=[
            ("STANDARD", "STANDARD (temel alanlar)"), ("COMPLETE", "COMPLETE (tüm yazarlar, özet; abonelik)")],
              help="COMPLETE, aboneliği olan kurumlarda özet ve tüm yazarları da getirir."),
    ]

    search_options = [
        Field("field", "Aranacak alan", "select", default="title_abs_key", options=[
            ("title_abs_key", "Başlık, özet ve anahtar kelimeler"), ("title", "Yalnızca başlık"),
            ("all", "Tüm alanlar"), ("author", "Yazar"), ("source", "Dergi / kaynak adı")],
              help="Sorguda AND/OR, parantez veya ALAN(…) varsa sorgu olduğu gibi kullanılır."),
        Field("doctype", "Belge türü", "select", default="", options=[
            ("", "Tümü"), ("ar", "Makale"), ("re", "Derleme"), ("cp", "Bildiri"), ("ch", "Kitap bölümü"),
            ("ed", "Editöryal"), ("le", "Mektup")]),
        Field("language", "Dil", "select", default="", options=[
            ("", "Tümü"), ("english", "İngilizce"), ("turkish", "Türkçe"), ("german", "Almanca"),
            ("french", "Fransızca"), ("spanish", "İspanyolca")]),
        Field("open_access", "Erişim", "select", default="", options=[("", "Tümü"), ("1", "Yalnızca açık erişim")]),
        Field("sort", "Sıralama (kısmi indirmede öncelik)", "select", default="relevance",
              options=[("relevance", "En alakalı"), ("published", "En yeni"), ("cited", "En çok atıf alan")]),
    ]

    # --- sorgu ---
    @staticmethod
    def build_query(query: SearchQuery) -> str:
        o = query.options
        kw = query.keywords.strip()
        advanced = re.search(r"\b(AND|OR|NOT)\b|[A-Z-]{3,}\(", kw)
        if not advanced:
            field = {"title_abs_key": "TITLE-ABS-KEY", "title": "TITLE", "all": "ALL",
                     "author": "AUTH", "source": "SRCTITLE"}[o.get("field") or "title_abs_key"]
            kw = f"{field}({kw})"
        parts = [f"({kw})"]
        if query.from_year:
            parts.append(f"PUBYEAR > {query.from_year - 1}")
        if query.to_year:
            parts.append(f"PUBYEAR < {query.to_year + 1}")
        if o.get("doctype"):
            parts.append(f"DOCTYPE({o['doctype']})")
        if o.get("language"):
            parts.append(f"LANGUAGE({o['language']})")
        if o.get("open_access"):
            parts.append("OPENACCESS(1)")
        return " AND ".join(parts)

    def _requester(self, query: SearchQuery | None, settings: dict, progress: Progress):
        if not settings.get("api_key"):
            raise SourceError("Scopus için Elsevier API anahtarı gerekli: Admin > Ayarlar > Kaynaklar > Scopus.")
        params = {"httpAccept": "application/json", "view": settings.get("view") or "STANDARD"}
        if query:
            params["query"] = self.build_query(query)
            params["sort"] = SORTS.get(query.options.get("sort") or "relevance", "relevancy")
        headers = {"User-Agent": f"Kasghar/{__version__} (Python urllib)", "Accept": "application/json",
                   "X-ELS-APIKey": settings["api_key"]}
        if settings.get("insttoken"):
            headers["X-ELS-Insttoken"] = settings["insttoken"]
        # hold=False: paralel yıl dilimlerinde istekler üst üste biner; yalnızca başlangıçlar saniyede ≤ 8
        limiter = RateLimiter(self.id, default_interval=1 / 8, use_headers=False, hold=False)

        def request(extra):
            url = f"{API_URL}?{urllib.parse.urlencode({**params, **extra})}"
            data, h = http_get_json(url, headers, limiter, progress, self.name, with_headers=True, fatal=_fatal)
            self.observe(limit=h.get("X-RateLimit-Limit"), remaining=h.get("X-RateLimit-Remaining"),
                         reset=h.get("X-RateLimit-Reset"))
            return data.get("search-results") or {}
        return request

    def count(self, query, settings):
        return self.count_details(query, settings)[0]

    def count_details(self, query, settings):
        total = int(self._requester(query, settings, Progress())({"count": 1}).get("opensearch:totalResults") or 0)
        notes = []
        if self.observed.get("cursor_restricted") and total > OFFSET_MAX:
            notes.append("Scopus anahtarınız derin sayfalamaya (cursor) izinli değil: bu aramada en fazla 5.000 kayıt "
                         "alınabilir. Tamamı için yıl aralığını bölün ya da kurum ağından / Insttoken ile bağlanın.")
        return total, notes

    offset_cap = OFFSET_MAX

    def cap_message(self, total: int) -> str:
        return (f"Scopus: kurum ağı dışında yalnızca ilk {OFFSET_MAX:,} kayıt alınabildi ({total:,} sonuç). Kalanı için "
                f"kurum ağına bağlanın (ya da Insttoken girin) ve Sürdür'e basın.").replace(",", ".")

    CHECKS = 30        # devamda imleçle atlanan kayıtlardan denetlenen (ücretsiz: zaten okunuyor)
    OFFSET_CHECKS = 5  # kurum ağı dışında devamda denetim için tek kayıtlık istekler

    def _check_points(self, progress, start: int, n: int) -> tuple[dict[int, str], set[int]]:
        """Sıra denetimi: işin rastgele örnekleri ({sıra: eid}); yoksa (eski iş) rastgele sıralar, kayıtlar
        bu aramada daha önce kaydedilmiş mi diye bakılır (progress.known)."""
        samples = {p: i for p, i in progress.samples().items() if p <= start}
        if samples:
            picked = random.sample(sorted(samples), min(n, len(samples)))
            return {p: samples[p] for p in picked}, set(picked)
        return {}, set(random.sample(range(1, start + 1), min(n, start)))

    def _same(self, progress, expected: dict[int, str], pos: int, item) -> bool:
        eid = self.item_id(item)
        if pos in expected:
            return eid == expected[pos]
        found = progress.known([eid])
        return found is None or eid in found  # bilinmiyorsa (veritabanı yok) denetlenemez

    def _sized(self, request, settings):
        """İstek sarmalayıcısı: count üst sınırı erişim düzeyine göre (STANDARD 200, COMPLETE 25); 200 reddedilirse
        bu indirmede 25'e inilir. Çağıran count'a istediği kayıt sayısını yazar."""
        size = [PAGE_MAX if (settings.get("view") or "STANDARD") == "STANDARD" else PAGE_SIZE]

        def get(extra):
            n = extra.get("count") or size[0]
            while True:
                try:
                    data = request({**extra, "count": min(n, size[0])})
                except SourceError as e:
                    if str(e) != PAGE_TOO_BIG or size[0] == PAGE_SIZE:
                        raise
                    size[0] = PAGE_SIZE
                    continue
                self.observe(page=size[0])
                return data
        return get

    @staticmethod
    def year_slices(query: SearchQuery) -> list[dict]:
        """Yeniden eskiye yıl dilimleri; verilmeyen uç açık kalır (en yeni dilim ≥ bu yıl, en eski ≤ SLICE_FLOOR).
        Yalnızca en az bir yıl sınırı varsa çağrılır: o zaman yılı olmayan kayıtlar asıl sorguda da yoktur."""
        hi = query.to_year or time.localtime().tm_year
        lo = query.from_year if query.from_year is not None else min(SLICE_FLOOR, hi)
        out = [{"lo": y, "hi": y, "cursor": None, "skip": 0, "got": 0, "done": False} for y in range(hi, lo - 1, -1)]
        if not out:
            return out
        if query.to_year is None:
            out[0]["hi"] = None
        if query.from_year is None:
            out[-1]["lo"] = None
        return out

    def fetch(self, query, settings, progress, start=0):
        """cursor=* ile sayfa sayfa (sınırsız). Anahtar derin sayfalamaya izinli değilse (kurum ağı / Insttoken
        yok) start/count ile en fazla 5.000; sonuç daha fazlaysa iş "yarım kaldı" (limited) biter ve kurum
        ağından Sürdür ile devam eder. Her işte önce cursor denenir: kurum ağında olup olmadığımızı Scopus IP'ye
        bakarak belirler, biz de cursor isteğinin kabul edilip edilmediğinden anlarız.

        Devam ederken (start > 0) sıranın değişmediği denetlenir: imleçle atlanan ilk start kayıttan rastgele
        CHECKS tanesi (cursor kullanılamıyorsa OFFSET_CHECKS tanesi tek kayıtlık isteklerle) işin örnekleriyle ya
        da bu aramada kaydedilmiş kayıtlarla karşılaştırılır. Uyuşmazsa (Scopus'ta sıra değişmiş) arama baştan
        alınır (progress.restart; kurum ağı dışında yine en fazla 5.000)."""
        raw = self._requester(query, settings, progress)
        request = self._sized(raw, settings)
        saved = progress.resume_state() or {}
        if saved.get("slices"):
            yield from self._fetch_sliced(query, request, saved["slices"], saved.get("total") or 0, progress)
            return
        try:  # cursor kabul ediliyorsa kurum erişimi var (dilimleme için)
            first, campus = raw({"count": 1, "cursor": "*"}), True
        except SourceError as e:
            if str(e) != CURSOR_RESTRICTED:
                raise
            first, campus = raw({"count": 1}), False
        total = int(first.get("opensearch:totalResults") or 0)
        target = self.target_of(total, self.cap(query.max_results))
        if (campus and not start and target == total and total >= SLICE_MIN
                and (query.from_year is not None or query.to_year is not None)):
            slices = self.year_slices(query)
            if len(slices) > 1:
                yield from self._fetch_sliced(query, request, slices, total, progress)
                return
        progress.start(total, target)
        cursor, restricted, seen = "*", False, 0
        expected, check = self._check_points(progress, start, self.CHECKS) if start else ({}, set())
        if start:
            progress.status(f"Scopus: kaldığı yere ilerleniyor ({start:,} kayıt)…".replace(",", "."))

        def restart():
            nonlocal start, seen, cursor, check
            progress.status("Scopus'ta sonuçların sırası değişmiş: arama baştan alınıyor.")
            progress.restart()
            start, seen, check = 0, 0, set()
            cursor = None if restricted else "*"

        while seen < target:
            extra = {"count": target - seen}
            if cursor:
                extra["cursor"] = cursor
            else:
                if seen >= OFFSET_MAX:
                    break
                extra["start"] = seen
                extra["count"] = min(extra["count"], OFFSET_MAX - seen)
            try:
                data = request(extra)
            except SourceError as e:
                if str(e) != CURSOR_RESTRICTED or not cursor:
                    raise
                # cursor yetkisi yok (kurum ağı dışında): start/count ile en fazla 5.000, kaldığı yerden
                self.observe(cursor_restricted=True)
                cursor, restricted = None, True
                if target > OFFSET_MAX:
                    progress.status("Scopus anahtarınız derin sayfalamaya izinli değil: en fazla 5.000 kayıt alınır.")
                if start:  # sıra denetimi tek kayıtlık isteklerle (kaldığı yer 5.000'i geçse de)
                    exp, pos = self._check_points(progress, min(start, OFFSET_MAX), self.OFFSET_CHECKS)
                    for p in sorted(pos):
                        got = [e for e in (request({"count": 1, "start": p - 1}).get("entry") or []) if not e.get("error")]
                        if got and not self._same(progress, exp, p, got[0]):
                            restart()
                            break
                seen = min(start, OFFSET_MAX)
                continue
            if cursor and not restricted:
                self.observe(cursor_restricted=False)
            items = [e for e in (data.get("entry") or []) if not e.get("error")][: target - seen]
            if not items:
                break
            progress.sleep(0)  # iptal noktası
            changed = False
            for item in items:
                seen += 1
                if seen > start:
                    yield item
                elif seen in check and not self._same(progress, expected, seen, item):
                    changed = True
                    break
            if changed:
                restart()
                continue
            progress.advance(seen)
            if seen == start:
                progress.status(None)
            if cursor:
                nxt = (data.get("cursor") or {}).get("@next")
                cursor = nxt if nxt and nxt != cursor else None
                if not cursor:
                    break
        progress.finish()
        if restricted and seen >= OFFSET_MAX and target > OFFSET_MAX:
            raise SourceError(self.cap_message(total), limited=True)

    def _fetch_sliced(self, query, request, slices, total, progress):
        """Yıl dilimleri PARALLEL kadar aynı anda, her biri kendi cursor zinciriyle; kayıtlar hazır olan sayfa
        sırasıyla verilir. Durum (track_state): dilim başına o sayfayı veren cursor (None: ilk) + sayfada verilen
        kayıt sayısı + dilimde verilen toplam (Semantic Scholar / Europe PMC _fetch_sliced ile aynı düzen)."""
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
            q = {"query": self.build_query(dataclasses.replace(query, from_year=sl["lo"], to_year=sl["hi"]))}
            cur, drop = sl["cursor"], sl["skip"]
            base = sl["got"] - drop  # bu sayfadan önce dilimde verilen kayıt
            retried = False
            try:
                while not stop.is_set():
                    try:
                        data = request({**q, "cursor": cur or "*"})
                    except SourceError as e:
                        if not cur or sl["got"] == 0 or retried or str(e) in (PAGE_TOO_BIG, CURSOR_RESTRICTED):
                            raise
                        # süresi dolmuş cursor: dilim baştan, verilenler atlanarak (bir kez)
                        cur, drop, base, retried = None, sl["got"], 0, True
                        continue
                    items = [e for e in (data.get("entry") or []) if not e.get("error")]
                    n = int(data.get("opensearch:totalResults") or 0)
                    nxt = (data.get("cursor") or {}).get("@next")
                    base += len(items)
                    last = not items or not nxt or nxt == cur or base >= n
                    if drop >= len(items) and not last:
                        drop -= len(items)
                        cur = nxt
                        continue
                    while not room[i].acquire(timeout=0.5):
                        if stop.is_set():
                            return
                    inbox.put(("page", i, cur, drop, items[drop:], None if last else nxt))
                    if last:
                        inbox.put(("done", i))
                        return
                    cur, drop = nxt, 0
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
                _, _, cur, drop, items, nxt = msg
                progress.sleep(0)  # iptal noktası
                for j, item in enumerate(items):
                    sl["cursor"], sl["skip"] = cur, drop + j + 1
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

    multi_type_option_key = "doctype"
    multi_type_options = {"journal_article": "ar", "review": "re", "conference_paper": "cp", "book_chapter": "ch",
                          "editorial": "ed", "letter": "le"}
    LANGS = {"en": "english", "tr": "turkish", "de": "german", "fr": "french", "es": "spanish"}

    def multi_options(self, crit, settings):
        opts = {"field": {"title_abstract": "title_abs_key", "title": "title", "all": "all"}.get(crit.get("field") or "title_abstract", "title_abs_key")}
        native = set()
        if crit.get("language") in self.LANGS:
            opts["language"] = self.LANGS[crit["language"]]; native.add("language")
        if crit.get("open_access"):
            opts["open_access"] = "1"; native.add("open_access")
        self._multi_type(crit, opts, native)
        unsupported = {"humans"}
        if (settings.get("view") or "STANDARD") == "STANDARD":
            unsupported.add("require_abstract")  # STANDARD görünüm özet vermez
        return opts, native, unsupported

    def query_preview(self, query):
        return self.build_query(query)

    def check(self, settings):
        request = self._requester(None, settings, Progress())
        data = request({"query": "TITLE-ABS-KEY(sepsis)", "count": 1})
        n = int(data.get("opensearch:totalResults") or 0)
        # kurum ağı: Scopus kurumu IP'den (ya da Insttoken'dan) tanır; tanıdığında derin sayfalamaya (cursor) izin verir
        try:
            request({"query": "TITLE-ABS-KEY(sepsis)", "count": 1, "cursor": "*"})
            self.observe(cursor_restricted=False)
            campus = " Kurum erişimi var (kurum ağı veya Insttoken): tüm sonuçlar alınabilir."
        except SourceError as e:
            if str(e) != CURSOR_RESTRICTED:
                raise
            self.observe(cursor_restricted=True)
            campus = (" Kurum erişimi yok (kurum ağı dışındasınız, Insttoken yok): tek aramada en fazla 5.000 kayıt "
                      "alınır; kalanı için kurum ağından Sürdür'e basın.")
        o = self.observed
        quota = f" Bu hafta kalan istek: {o['remaining']} / {o['limit']}." if o.get("remaining") else ""
        return (f"Bağlantı başarılı (görünüm: {settings.get('view') or 'STANDARD'}). Örnek sorguda (sepsis) {n:,} kayıt.".replace(",", ".")
                + campus + quota)

    def notices(self, settings):
        if settings.get("api_key"):
            return []
        return ["Scopus için Elsevier API anahtarı ve kurum aboneliği gerekir: anahtarı Admin > Ayarlar > "
                "Kaynaklar > Scopus'a girin (dev.elsevier.com'dan ücretsiz alınır)."]

    def rate_quota(self, settings):
        rows = [{"label": "Hız sınırı", "value": "saniyede 9 istek"},
                {"label": "Haftalık kota", "value": "20.000 istek (anahtar başına)"}]
        o = self.observed
        if o.get("remaining"):
            limit = int(o.get("limit") or 0)
            left = int(o["remaining"])
            reset = ""
            if str(o.get("reset") or "").isdigit():
                reset = time.strftime(" · sıfırlanma %d.%m.%Y %H:%M", time.localtime(int(o["reset"])))
            rows.append({"label": "Bu hafta kalan", "value": f"{left:,} / {limit:,} istek".replace(",", ".") + reset,
                         "at": o.get("at"), "percent": round(left / limit * 100) if limit else None})
        return rows

    # --- kayıt dönüşümleri ---
    @staticmethod
    def _creators(item) -> list[dict]:
        out = []
        for a in item.get("author") or []:  # COMPLETE görünüm
            fam, giv = clean_text(a.get("surname") or ""), clean_text(a.get("given-name") or "")
            if fam:
                out.append({"family": fam, "given": giv or None, "name": None})
            elif a.get("authname"):
                out.append({"family": None, "given": None, "name": clean_text(a["authname"])})
        if not out and item.get("dc:creator"):  # STANDARD: yalnızca ilk yazar ("Smith J.")
            fam, _, giv = clean_text(item["dc:creator"]).partition(" ")
            out.append({"family": fam, "given": giv or None, "name": None})
        return out

    def summarize(self, item):
        creators = self._creators(item)
        authors = [c["name"] or " ".join(x for x in (c["given"], c["family"]) if x) for c in creators]
        sub = item.get("subtype") or ""
        label = SUBTYPES.get(sub, (None, item.get("subtypeDescription") or "Dergi makalesi"))[1]
        agg = (item.get("prism:aggregationType") or "").lower()
        bib, csl = ("incollection", "chapter") if sub == "ch" else ("book", "book") if sub == "bk" else \
                   ("inproceedings", "paper-conference") if sub in ("cp", "cr") or agg == "conference proceeding" else \
                   ("article", "article-journal")
        cover = item.get("prism:coverDate") or ""
        year = int(cover[:4]) if cover[:4].isdigit() else None
        doi = item.get("prism:doi")
        eid = item.get("eid")
        keywords = [k.strip() for k in (item.get("authkeywords") or "").split("|") if k.strip()]
        return {
            "title": clean_text(item.get("dc:title") or "") or None, "authors": authors, "creators": creators,
            "year": year, "published": cover or None,
            "container": clean_text(item.get("prism:publicationName") or "") or None,
            "entry_type": bib, "type_label": label, "csl_type": csl, "language": None, "doi": doi,
            "url": f"https://doi.org/{doi}" if doi else (f"https://www.scopus.com/record/display.uri?eid={eid}" if eid else None),
            "publisher": None, "volume": item.get("prism:volume"), "issue": item.get("prism:issueIdentifier"),
            "pages": item.get("prism:pageRange"),
            "issn": [x for x in (item.get("prism:issn"), item.get("prism:eIssn")) if x],
            "isbn": [x.get("$") for x in item.get("prism:isbn") or [] if isinstance(x, dict) and x.get("$")],
            "subjects": keywords, "abstract": clean_text(item.get("dc:description") or "") or None,
            "cited_by": int(item["citedby-count"]) if str(item.get("citedby-count") or "").isdigit() else None,
            "pmid": item.get("pubmed-id"), "pmcid": None,
            "oa_url": f"https://doi.org/{doi}" if doi and str(item.get("openaccess")) == "1" else None,
        }

    def is_retracted(self, item):
        return item.get("subtype") == "tb"

    def item_id(self, item):
        return item.get("eid") or (item.get("dc:identifier") or "").replace("SCOPUS_ID:", "2-s2.0-") or None

    def to_bibtex(self, item, used_keys, overrides=None):
        m = self.summarize(item)
        fields: list[tuple[str, str]] = []

        def add(name, value, escape=True):
            if value not in (None, "", []):
                fields.append((name, bib_escape(str(value)) if escape else str(value)))

        names = [bib_escape(f"{c['family']}, {c['given']}" if c.get("given") else c["family"]) if c.get("family")
                 else "{" + bib_escape(c["name"]) + "}" for c in m["creators"] if c.get("family") or c.get("name")]
        fields.append(("author", " and ".join(names)))
        add("title", m["title"])
        add("journal" if m["entry_type"] == "article" else "booktitle", m["container"])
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
        add("url", m["url"], escape=False)
        add("keywords", ", ".join(x for x in m["subjects"] if isinstance(x, str) and x))
        add("abstract", m["abstract"])
        add("note", f"Scopus EID: {item.get('eid')}" if item.get("eid") else None)
        first = m["creators"][0] if m["creators"] else {}
        key = make_key(first.get("family") or first.get("name"), m["year"], m["title"], used_keys)
        return render_entry(m["entry_type"], key, apply_overrides(fields, overrides))
