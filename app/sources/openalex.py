"""OpenAlex kaynağı (https://api.openalex.org, belgeler: https://help.openalex.org/api/).

Kurallar (Kasım 2026, canlı API'de doğrulandı):
- Kullanım günlük bütçeyle ölçülür: anahtarsız günde 0,10 $, ücretsiz API anahtarıyla
  1 $. Arama isteği ("search") 0,001 $, yalnızca filtreli liste isteği 0,0001 $.
  Yanıt başlıkları: x-ratelimit-cost-usd, x-ratelimit-remaining-usd. Bütçe veya
  hız aşılırsa HTTP 429.
- Saniyede 10 istek (anahtarla 30). x-ratelimit-limit başlığı günlük krediyi
  bildirdiği için RateLimiter başlıkları dikkate almaz (use_headers=False).
- Sayfa başına en fazla 100 kayıt. page ile en fazla 10.000 kayıt; cursor=* ile
  daha fazlası (aramada da çalışır). Burada her zaman cursor kullanılır.
- search: AND / OR / NOT (büyük harf), "ifade", ~N yakınlık; * ve ? joker yalnızca
  ".exact" (kök bulmasız) aramada.
- from_created_date / from_updated_date filtreleri ücretli planlara özel: artımlı
  arama desteklenmez.
- API anahtarı Authorization: Bearer başlığıyla gönderilir (adreste görünmez).
"""

from __future__ import annotations

import json
import math
import re
import time
import urllib.error
import urllib.parse
import urllib.request

from bibtex import MONTHS, apply_overrides, bib_escape, clean_text, make_key, render_entry
from common import Progress, RateLimiter, SourceError, http_get_json
from sources.base import Field, SearchQuery, Source
from version import __version__

API_URL = "https://api.openalex.org/works"
KEYS_URL = "https://api.openalex.org/api-keys"
PAGE_SIZE = 100
ANON_LIMITER = "openalex-anon"   # anahtarsız sayımın hız / bekleme durumu (anahtarlı isteklerinkinden ayrı)

SELECT_FIELDS = [
    "id", "doi", "ids", "display_name", "publication_year", "publication_date", "type",
    "language", "authorships", "primary_location", "biblio", "abstract_inverted_index",
    "cited_by_count", "keywords", "topics", "mesh", "open_access", "is_retracted",
]

TYPE_LABELS = {
    "article": "Dergi makalesi", "review": "Derleme", "book": "Kitap", "book-chapter": "Kitap bölümü",
    "preprint": "Ön baskı (preprint)", "dataset": "Veri seti", "dissertation": "Tez",
    "report": "Rapor", "letter": "Mektup", "editorial": "Editöryal", "erratum": "Düzeltme (erratum)",
    "reference-entry": "Başvuru maddesi", "standard": "Standart", "peer-review": "Hakem değerlendirmesi",
    "retraction": "Geri çekme bildirimi", "paratext": "Ek metin", "supplementary-materials": "Ek materyal",
    "libguides": "Kütüphane rehberi", "grant": "Hibe", "other": "Diğer",
    "conference-abstract": "Bildiri özeti", "conference-paper": "Bildiri", "data-paper": "Veri seti",
}
TYPE_MAP = {  # OpenAlex türü -> (BibTeX, CSL)
    "article": ("article", "article-journal"), "review": ("article", "article-journal"),
    "letter": ("article", "article-journal"), "editorial": ("article", "article-journal"),
    "erratum": ("article", "article-journal"), "retraction": ("article", "article-journal"),
    "book": ("book", "book"), "book-chapter": ("incollection", "chapter"),
    "reference-entry": ("incollection", "entry"), "dissertation": ("phdthesis", "thesis"),
    "report": ("techreport", "report"), "dataset": ("misc", "dataset"),
    "preprint": ("misc", "article"), "standard": ("misc", "standard"),
    "conference-paper": ("inproceedings", "paper-conference"), "conference-abstract": ("inproceedings", "paper-conference"),
    "data-paper": ("article", "article-journal"),
}
SEARCH_FIELDS = {
    "": "search",
    "title_abstract_keywords": "search.title_abstract_keywords",
    "title_and_abstract": "search.title_and_abstract",
    "title": "search.title",
}
SORTS = {"relevance": None, "published": "publication_date:desc", "cited": "cited_by_count:desc"}
# tüm sonuçlar indirilirken kullanılan sıra (günden güne değişmez; bkz. fetch)
FULL_SORT = "publication_date:desc"


def _short(url: str | None, prefix: str) -> str | None:
    """'https://doi.org/10.1/x' -> '10.1/x', 'https://openalex.org/W1' -> 'W1'."""
    if not url:
        return None
    return url.split(prefix, 1)[-1] if prefix in url else url


def abstract_text(index: dict | None) -> str | None:
    """OpenAlex özetleri ters dizin olarak verir: {kelime: [konumlar]}."""
    if not index:
        return None
    words: dict[int, str] = {}
    for word, positions in index.items():
        for p in positions:
            words[p] = word
    return clean_text(" ".join(words[i] for i in sorted(words))) or None


PARTICLES = {"van", "von", "de", "der", "den", "del", "della", "da", "di", "du", "dos", "das",
             "do", "la", "le", "el", "al", "ter", "ten", "bin", "ibn", "abu", "st", "st."}


def split_name(name: str) -> tuple[str | None, str]:
    """'Mohamed S El Frargy' -> ('Mohamed S', 'El Frargy'); soyadı önekleri soyada katılır."""
    parts = name.split()
    if len(parts) == 1:
        return None, parts[0]
    i = len(parts) - 1
    while i > 1 and parts[i - 1].lower() in PARTICLES:
        i -= 1
    return " ".join(parts[:i]), " ".join(parts[i:])


def _pages(biblio: dict) -> str | None:
    first, last = biblio.get("first_page"), biblio.get("last_page")
    if first and last and last != first:
        return f"{first}-{last}"
    return first or None


def _anon_refused(e: SourceError) -> bool:
    """Anahtarsız istek kabul edilmedi (bütçe / hız sınırı ya da anahtar istendi): anahtarla denenir. Sorgu hatası ve
    bağlantı sorununda anahtarla yinelemek bir şey değiştirmez."""
    return bool(e.limited or e.retry_at or re.match(r"HTTP (401|403|429)\b|hız sınırı", e.detail or ""))


def _budget_note(headers) -> str:
    left = headers.get("x-ratelimit-remaining-usd") if headers else None
    return f" Bugün kalan kullanım bütçesi: {float(left):.4f} $." if left else ""


def _fatal(code: int, body: str) -> str | SourceError | None:
    """Tekrar denemenin anlamsız olduğu hatalar."""
    try:
        data = json.loads(body)
    except ValueError:
        data = {}
    err, msg = str(data.get("error", "")), str(data.get("message", ""))
    if code == 403 and "not_activated" in (err + msg + body):
        return ("OpenAlex API anahtarı henüz etkin değil. OpenAlex'in gönderdiği e-postadaki "
                "bağlantıya tıklayın, ardından tekrar deneyin.")
    if code == 401 or "API key" in err:
        return "OpenAlex API anahtarı geçersiz. Ayarlar sayfasındaki OpenAlex sekmesinden kontrol edin."
    if "Plan upgrade" in err:
        return "Bu OpenAlex özelliği (ör. eklenme tarihine göre süzme) ücretli plan gerektiriyor."
    if code == 429 and "retryAfter" not in data and any(w in (err + msg).lower() for w in ("budget", "credit", "usd")):
        # bütçe her gün UTC gece yarısı yenilenir: yeniden deneme anı odur (elle sürdürülür)
        reset = (time.time() // 86400 + 1) * 86400 + 60
        return SourceError("OpenAlex günlük kullanım bütçesi doldu. Bütçe her gün yenilenir; ücretsiz bir API "
                           "anahtarı bütçeyi 10 katına çıkarır (Ayarlar > OpenAlex).",
                           limited=True, retry_at=reset)
    return None


class OpenAlexSource(Source):
    cost = 2  # bkz. Source.cost
    id = "openalex"
    daily_budget = True
    type_terms = TYPE_LABELS
    type_note = "OpenAlex'in type alanı (tek değer)."
    name = "OpenAlex"
    abbr = "OA"
    tagline = "Tüm disiplinler · açık katalog (CC0)"
    description = ("Tüm disiplinlerden 300 milyonu aşkın akademik eserin açık (CC0) kataloğu: makaleler, "
                   "kitaplar, tezler, ön baskılar, veri setleri. Başlık, özet ve tam metinde arar.")
    homepage = "https://help.openalex.org/api/"
    max_results = None  # cursor ile sınır yok (günlük kullanım bütçesi geçerli)
    page_size = PAGE_SIZE
    supports_incremental = False  # from_created_date ücretli planlara özel

    facts = [
        "Kayıt sınırı yok (cursor). Büyük indirmeler günlük kullanım bütçesiyle sınırlıdır; sonuç sayısının "
        "altında tahmini maliyet ve kalan bütçe gösterilir.",
        "Arama alanları: başlık, özet ve anahtar kelimeler (varsayılan); tüm alanlar (tam metin dahil); "
        "başlık ve özet; yalnızca başlık. AND / OR / NOT, \"ifade\" ve ~N yakınlık desteklenir; "
        "* ve ? joker yalnızca \"Kök bulmadan\" seçeneğiyle.",
        "Kullanım günlük bütçeyle sınırlı: API anahtarı olmadan 0,10 $, ücretsiz anahtarla 1 $. "
        "Her 100 kayıtlık arama sayfası 0,001 $ tutar; anahtarsız günde yaklaşık 10.000 kayıt "
        "indirilebilir. Sonuç sayısının yanında tahmini maliyet gösterilir.",
        "Gelen veriler: OpenAlex kimliği, DOI, PMID, PMCID, başlık, özet, yazarlar ve kurumları, "
        "dergi, yayın tarihi, cilt/sayı/sayfa, yayıncı, ISSN, tür, dil, atıf sayısı, anahtar "
        "kelimeler, konular, MeSH terimleri ve açık erişim bağlantısı.",
        "Yalnızca yenileri getirme (artımlı arama) desteklenmez; OpenAlex bu filtreyi ücretli "
        "planlara ayırıyor.",
    ]

    settings_fields = [
        Field("api_key", "OpenAlex API anahtarı", "secret",
              help="İsteğe bağlı ve ücretsiz. Günlük kullanım bütçesini 0,10 $'dan 1 $'a, hız sınırını "
                   "saniyede 10'dan 30 isteğe çıkarır. openalex.org/settings/api adresinden alınır."),
    ]

    search_options = [
        Field("field", "Aranacak alan", "select", default="title_abstract_keywords", options=[
            ("title_abstract_keywords", "Başlık, özet ve anahtar kelimeler"),
            ("", "Tüm alanlar (tam metin dahil)"),
            ("title_and_abstract", "Başlık ve özet"),
            ("title", "Yalnızca başlık"),
        ]),
        Field("exact", "Kelime eşleşmesi", "select", default="", options=[
            ("", "Kök bulmayla (sepsis → septic de bulunur)"),
            ("exact", "Kök bulmadan (* ve ? joker için gerekli)"),
        ]),
        Field("work_type", "Yayın türü", "select", default="", options=[
            ("", "Tümü"), ("article", "Dergi makalesi"), ("review", "Derleme"),
            ("book-chapter", "Kitap bölümü"), ("book", "Kitap"), ("preprint", "Ön baskı (preprint)"),
            ("dissertation", "Tez"), ("dataset", "Veri seti"), ("letter", "Mektup"),
            ("editorial", "Editöryal"),
        ]),
        Field("availability", "Erişim", "select", default="", options=[
            ("", "Tümü"), ("oa", "Açık erişimli olanlar"), ("abstract", "Özeti olanlar"),
            ("pmid", "PubMed'de olanlar (PMID'li)"), ("doi", "DOI'si olanlar"),
        ]),
        Field("language", "Dil", "select", default="", options=[
            ("", "Tümü"), ("en", "İngilizce"), ("tr", "Türkçe"), ("de", "Almanca"),
            ("fr", "Fransızca"), ("es", "İspanyolca"),
        ]),
        Field("min_citations", "En az atıf sayısı", "number", placeholder="ör. 10",
              help="Boş bırakılırsa atıf sayısına bakılmaz."),
        Field("retracted", "Geri çekilen yayınlar", "select", default="exclude", options=[
            ("exclude", "Hariç tut"), ("", "Dahil et"),
        ]),
        Field("corpus", "Kapsam", "select", default="", options=[
            ("", "Çekirdek katalog (varsayılan)"),
            ("all", "Genişletilmiş (veri setleri ve depo kayıtları dahil, yaklaşık %60 daha fazla)"),
        ]),
        Field("sort", "Sıralama (kısmi indirmede öncelik)", "select", default="relevance",
              help="Sonuçların yalnızca bir kısmı indirilecekse hangilerinin seçileceği.",
              options=[("relevance", "En alakalı"), ("published", "En yeni"), ("cited", "En çok atıf alan")]),
    ]
    fingerprint_ignore = ("sort",)

    # --- API erişimi ---
    def _requester(self, query: SearchQuery | None, settings: dict, progress: Progress, anon: bool = False):
        """anon: API anahtarı gönderilmez (anahtarsız günlük bütçe anahtarınkinden ayrıdır); bekleme durumu da ayrı
        dosyada tutulur ve gözlenen bütçe (anahtarın bütçesi) değiştirilmez."""
        params: dict = {}
        if query:
            o = query.options
            key = SEARCH_FIELDS.get(o.get("field") or "", "search")
            if o.get("exact"):
                key += ".exact"
            params[key] = query.keywords
            filters = []
            if query.from_year or query.to_year:
                filters.append(f"publication_year:{query.from_year or 1000}-{query.to_year or 3000}")
            if o.get("work_type"):
                filters.append(f"type:{o['work_type']}")
            avail = {"oa": "is_oa:true", "abstract": "has_abstract:true",
                     "pmid": "has_pmid:true", "doi": "has_doi:true"}.get(o.get("availability") or "")
            if avail:
                filters.append(avail)
            if o.get("language"):
                filters.append(f"language:{o['language']}")
            if o.get("min_citations"):
                filters.append(f"cited_by_count:>{int(o['min_citations']) - 1}")
            if o.get("retracted") == "exclude":
                filters.append("is_retracted:false")
            if filters:
                params["filter"] = ",".join(filters)
            if o.get("corpus"):
                params["corpus"] = o["corpus"]
        headers = {"User-Agent": f"Kasghar/{__version__} (Python urllib)"}
        key = None if anon else settings.get("api_key")
        if key:
            headers["Authorization"] = f"Bearer {key}"
        limiter = RateLimiter(ANON_LIMITER if anon else self.id, default_interval=1 / 30 if key else 1 / 10,
                              use_headers=False)

        def request(extra):
            url = f"{API_URL}?{urllib.parse.urlencode({**params, **extra})}"
            data, h = http_get_json(url, headers, limiter, progress, self.name, with_headers=True, fatal=_fatal)
            if not anon:
                self.observe(remaining=h.get("x-ratelimit-remaining-usd"), limit=h.get("x-ratelimit-limit-usd"))
            return data, h

        return request

    def count(self, query, settings):
        return self.count_details(query, settings)[0]

    def count_details(self, query, settings):
        """Sonuç sayısı, anahtar varsa önce anahtarsız istenir: sayım anahtarın günlük bütçesinden düşmez ve o bütçe
        dolduğunda da yapılabilir. Anahtarsız istek kabul edilmezse anahtarla yinelenir."""
        probe = {"per_page": 1, "select": "id"}
        anon = bool(settings.get("api_key"))
        try:
            data, headers = self._requester(query, settings, Progress(), **({"anon": True} if anon else {}))(probe)
        except SourceError as e:
            if not anon or not _anon_refused(e):
                raise
            anon = False
            data, headers = self._requester(query, settings, Progress())(probe)
        total = int(data.get("meta", {}).get("count") or 0)
        pages = math.ceil(self.target_of(total, self.cap(query.max_results)) / PAGE_SIZE)
        cost = float(headers.get("x-ratelimit-cost-usd") or 0.001)
        notes = []
        if pages:
            text = f"OpenAlex: indirme yaklaşık {pages} istek ve {pages * cost:.3f} $ tutar."
            left, age = None, ""
            if anon:  # yanıttaki kalan, anahtarsız bütçenindir: anahtarın son bilinen bütçesi gösterilir
                known = self._key_budget()
                if known:
                    left = known[0]
                    age = f" ({max(1, round((time.time() - known[2]) / 60))} dk önceki bilgi)" if known[2] else ""
            elif headers.get("x-ratelimit-remaining-usd") is not None:
                left = float(headers["x-ratelimit-remaining-usd"])
            if left is not None:
                text += f" Bugün kalan bütçe: {left:.4f} $" + age + "."
                if left < pages * cost:
                    text += (" Bütçe bu indirmeye yetmiyor; kalanı bütçe yenilenince Sürdür ile alınır."
                             if settings.get("api_key") else
                             " Bütçe bu indirmeye yetmiyor; aramayı daraltın, En fazla kayıt sınırı "
                             "koyun veya Ayarlar'dan ücretsiz bir API anahtarı ekleyin.")
            notes.append(text)
        if anon:
            notes.append("Sayım anahtarsız yapıldı; API anahtarınızın günlük bütçesinden düşmedi.")
        return total, notes

    def _key_budget(self) -> tuple[float, float, float | None] | None:
        """Bugünkü (UTC) bütçenin son bilinen durumu: (kalan, günlük sınır, öğrenildiği an); bilinmiyorsa None.
        Bütçe dolduğu için bekleniyorsa kalan 0'dır; dünkü bilgi (bütçe yenilendi) kullanılmaz."""
        o = self.observed
        limit = float(o.get("limit") or 0)
        if RateLimiter.blocked_until(self.id):
            return 0.0, limit, None
        if o.get("remaining") and o.get("at", 0) // 86400 == time.time() // 86400:
            return float(o["remaining"]), limit, o["at"]
        return None

    def fetch(self, query, settings, progress, start=0):
        """Kayıtlar cursor ile sayfa sayfa alınır (tutarlı sıra, 10.000 sınırı yok). Devam ederken (start > 0)
        page ile 100'lük sınırdan sürdürülür (10.000'e kadar); daha ilerisi için 2.6.14'ten beri kaydedilen
        imleçten (track_state: {cursor: bu sayfayı veren imleç, seen: bu sayfadan önce geçilen}) devam edilir.
        İmleç yoksa (eski iş) ya da geçersizse cursor ile baştan gidilip önceden kaydedilenler atlanır; atlama
        sırasında da imleç saklanır, bütçe atlarken biterse bir sonraki devam oradan sürer."""
        request = self._requester(query, settings, progress)
        data, _ = request({"per_page": 1, "select": "id"})
        total = int(data.get("meta", {}).get("count") or 0)
        target = self.target_of(total, self.cap(query.max_results))
        progress.start(total, target)
        extra = {"select": ",".join(SELECT_FIELDS)}
        sort = SORTS.get(query.options.get("sort") or "relevance")
        saved = (progress.resume_state() or {}) if start else {}
        if start:  # devam: ilk çalışmanın sırası (2.8.2 öncesi durumlarda "sort" yok: seçilen sıralama)
            sort = saved.get("sort", sort) if saved else sort
        elif target >= total:
            # tüm sonuçlar alınıyorsa sıra önemsiz; puana bağlı sıralama (alaka, atıf) OpenAlex dizini her gün
            # güncellendikçe değişir ve ertesi gün imleçle sürdürülen indirmede kayıtlar tekrar gelir / atlanır.
            # Yayın tarihi (imleçte kimlikle birlikte) günden güne değişmez.
            sort = FULL_SORT
        if sort:
            extra["sort"] = sort
        st = {"cursor": "*", "seen": 0, "sort": sort}
        if saved.get("cursor") and 0 <= saved.get("seen", -1) <= start:
            st = {"cursor": saved["cursor"], "seen": int(saved["seen"]), "sort": sort}
        progress.track_state(lambda: dict(st))
        use_page = 0 < start < 10000 - PAGE_SIZE and st["seen"] == 0
        fetched = min(start - start % PAGE_SIZE, target) if use_page else st["seen"]
        skip_until, cursor = (0 if use_page else start), st["cursor"]
        if not use_page and start > fetched:
            progress.status(f"OpenAlex: kaldığı yere ilerleniyor ({start:,} kayıt)…".replace(",", "."))
        while fetched < target:
            if use_page:  # devam: 100'lük sayfalar (page en fazla 10.000 kayda kadar)
                paging = {"page": fetched // PAGE_SIZE + 1, "per_page": PAGE_SIZE}
            else:
                paging = {"cursor": cursor, "per_page": min(PAGE_SIZE, target - fetched)}
            try:
                data, _ = request({**extra, **paging})
            except SourceError as e:
                if use_page or cursor == "*" or e.limited or e.retry_at:
                    raise
                # kaydedilmiş imleç geçersiz: baştan, kaydedilenler atlanarak
                cursor, fetched = "*", 0
                st.update(cursor="*", seen=0)
                continue
            items = (data.get("results") or [])[: target - fetched]
            if not items:
                break
            progress.sleep(0)  # iptal noktası
            nxt = None if use_page else data.get("meta", {}).get("next_cursor")
            if fetched + len(items) <= skip_until:
                if nxt:  # atlanan sayfa: imleç ilerler (bütçe biterse devam buradan)
                    st.update(cursor=nxt, seen=fetched + len(items))
            else:
                yield from items[max(0, skip_until - fetched):]
                if nxt:
                    st.update(cursor=nxt, seen=fetched + len(items))
            fetched += len(items)
            progress.advance(fetched)
            if fetched >= skip_until:
                progress.status(None)
            if use_page:
                if len(items) < PAGE_SIZE:
                    break
            else:
                cursor = nxt
                if not cursor:
                    break
        progress.finish()

    def check(self, settings):
        request = self._requester(None, settings, Progress())
        _, headers = request({"per_page": 1, "select": "id", "filter": "publication_year:2020"})
        text = "Bağlantı başarılı."
        if settings.get("api_key"):
            text += " API anahtarı geçerli."
        limit = headers.get("x-ratelimit-limit-usd")
        if limit:
            text += f" Günlük bütçe: {float(limit):.2f} $."
        return text + _budget_note(headers)

    key_request_field = "api_key"

    def request_api_key(self, email):
        """POST /api-keys {"email": …}: OpenAlex anahtarı oluşturur ve adrese bir etkinleştirme
        bağlantısı gönderir; bağlantı tıklanana kadar anahtar 403 key_not_activated döner.
        Adresle zaten hesap varsa 409: anahtar hesap ayarlarından kopyalanmalı."""
        req = urllib.request.Request(
            KEYS_URL, data=json.dumps({"email": email}).encode(), method="POST",
            headers={"Content-Type": "application/json",
                     "User-Agent": f"Kasghar/{__version__} (Python urllib)"})
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                data = json.loads(resp.read() or b"{}")
        except urllib.error.HTTPError as e:
            body = e.read().decode("utf-8", "replace")[:500]
            if e.code == 409:
                raise SourceError("Bu e-posta adresiyle zaten bir OpenAlex hesabı var. Anahtarınızı "
                                  "openalex.org > Settings > API key bölümünden kopyalayıp yukarıdaki "
                                  "alana yapıştırın.") from None
            if e.code == 429:
                raise SourceError("OpenAlex şu an çok fazla istek alıyor; biraz sonra tekrar deneyin.") from None
            raise SourceError(f"OpenAlex anahtar isteğini reddetti (HTTP {e.code}): {body[:200]}") from None
        except (OSError, ValueError) as e:
            raise SourceError(f"OpenAlex'e ulaşılamadı: {e}") from None
        key = data.get("api_key") or data.get("key") or (data.get("data") or {}).get("api_key") \
            if isinstance(data, dict) else None
        if key:
            return {"api_key": key,
                    "message": f"Anahtar alındı ve otomatik olarak kaydedildi (…{key[-4:]} ile biten); elle "
                               "girmeniz gerekmez. Güvenlik nedeniyle tam hâli gösterilmez. Anahtarın çalışması "
                               f"için OpenAlex'in {email} adresine gönderdiği e-postadaki etkinleştirme "
                               "bağlantısına tıklayın, ardından Bağlantıyı test et ile doğrulayın."}
        return {"api_key": None,
                "message": f"İstek alındı ama OpenAlex anahtarı yanıtta göndermedi, bu yüzden kaydedilemedi. "
                           f"{email} adresine gelen e-postadaki bağlantıya tıklayın; anahtarı e-postadan veya "
                           "openalex.org > Settings > API key bölümünden kopyalayıp yukarıdaki alana "
                           "yapıştırın ve Kaydet'e basın."}

    multi_type_option_key = "work_type"
    multi_type_options = {"journal_article": "article", "review": "review", "book_chapter": "book-chapter", "book": "book",
                          "preprint": "preprint", "thesis": "dissertation", "dataset": "dataset", "letter": "letter",
                          "editorial": "editorial"}

    def multi_options(self, crit, settings):
        opts = {"field": {"title_abstract": "title_and_abstract", "title": "title", "all": ""}.get(crit.get("field") or "title_abstract", "title_and_abstract"),
                "retracted": "exclude" if crit.get("exclude_retracted") else ""}
        native = {"exclude_retracted"} if crit.get("exclude_retracted") else set()
        if crit.get("language") in ("en", "tr", "de", "fr", "es"):
            opts["language"] = crit["language"]; native.add("language")
        if crit.get("open_access"):
            opts["availability"] = "oa"; native.add("open_access")
        elif crit.get("require_abstract"):
            opts["availability"] = "abstract"; native.add("require_abstract")
        if crit.get("min_citations"):
            opts["min_citations"] = int(crit["min_citations"]); native.add("min_citations")
        self._multi_type(crit, opts, native)
        return opts, native, {"humans"}

    def query_preview(self, query):
        key = SEARCH_FIELDS.get(query.options.get("field") or "", "search")
        return f"{key}={query.keywords}"

    def rate_quota(self, settings):
        key = bool(settings.get("api_key"))
        rows = [{"label": "Hız sınırı", "value": "saniyede 30 istek" if key else "saniyede 10 istek (anahtarla 30)"},
                {"label": "Günlük kullanım bütçesi", "value": "1 $" if key else "0,10 $ (ücretsiz anahtarla 1 $)",
                 "note": "Arama isteği 0,001 $, yalnızca filtreli istek (atıf ağı, eksik metadata) 0,0001 $."}]
        known = self._key_budget()
        if known:
            left, limit, at = known
            rows.append({"label": "Bugün kalan bütçe", "value": f"{left:.4f} $" + (f" / {limit:.2f} $" if limit else ""),
                         "at": at, "percent": round(left / limit * 100) if limit else None})
        else:
            rows.append({"label": "Bugün kalan bütçe", "value": "henüz bilinmiyor",
                         "note": "Bir istek yapıldığında (veya 'Kotaları yenile' ile) güncellenir."})
        return rows

    def notices(self, settings):
        if settings.get("api_key"):
            return []
        return ["OpenAlex için API anahtarı girilmemiş: günlük bütçe 0,10 $ (yaklaşık 10.000 kayıt). "
                "Ücretsiz bir anahtarla 10 katına çıkar; Ayarlar sayfasından ekleyebilirsiniz."]

    # --- kayıt dönüşümleri ---
    def summarize(self, item):
        authors, creators = [], []
        for a in item.get("authorships") or []:
            name = clean_text(((a.get("author") or {}).get("display_name")) or a.get("raw_author_name") or "")
            if not name:
                continue
            authors.append(name)
            given, family = split_name(name)
            creators.append({"family": family, "given": given, "name": None})
        loc = item.get("primary_location") or {}
        src = loc.get("source") or {}
        biblio = item.get("biblio") or {}
        ids = item.get("ids") or {}
        kind = item.get("type") or "other"
        bib, csl = TYPE_MAP.get(kind, ("misc", "document"))
        subjects = [m["descriptor_name"] for m in item.get("mesh") or [] if m.get("descriptor_name")]
        for k in item.get("keywords") or []:
            name = k.get("display_name")
            if name and name not in subjects:
                subjects.append(name)
        pmcid = _short(ids.get("pmcid"), "/articles/")
        doi = _short(item.get("doi"), "doi.org/")
        oa = item.get("open_access") or {}
        return {
            "title": clean_text(item.get("display_name") or "") or None,
            "authors": authors, "creators": creators,
            "year": item.get("publication_year"),
            "published": item.get("publication_date"),
            "container": clean_text(src.get("display_name") or "") or None,
            "entry_type": bib, "type_label": TYPE_LABELS.get(kind, kind), "csl_type": csl,
            "language": item.get("language"),
            "doi": doi,
            "url": f"https://doi.org/{doi}" if doi else item.get("id"),
            "publisher": src.get("host_organization_name"),
            "volume": biblio.get("volume"), "issue": biblio.get("issue"), "pages": _pages(biblio),
            "issn": list(dict.fromkeys(src.get("issn") or [])), "isbn": [],
            "subjects": subjects,
            "abstract": abstract_text(item.get("abstract_inverted_index")),
            "cited_by": item.get("cited_by_count"),
            "pmid": _short(ids.get("pmid"), "pubmed.ncbi.nlm.nih.gov/"),
            "pmcid": pmcid.strip("/") if pmcid else None,
            "openalex": _short(item.get("id"), "openalex.org/"),
            "oa_url": oa.get("oa_url") if oa.get("is_oa") else None,
        }

    def is_retracted(self, item):
        return bool(item.get("is_retracted"))

    def identifiers(self, meta):
        ids = super().identifiers(meta)
        if meta.get("openalex"):
            ids["openalex"] = meta["openalex"]
        return ids

    def item_id(self, item):
        return _short(item.get("id"), "openalex.org/")

    def to_bibtex(self, item, used_keys, overrides=None):
        m = self.summarize(item)
        fields: list[tuple[str, str]] = []

        def add(name, value, escape=True):
            if value not in (None, "", []):
                fields.append((name, bib_escape(str(value)) if escape else str(value)))

        names = []
        for c in m["creators"]:
            names.append(bib_escape(f"{c['family']}, {c['given']}" if c.get("given") else c["family"]))
        fields.append(("author", " and ".join(names)))
        add("title", m["title"])
        entry = m["entry_type"]
        if entry == "article":
            add("journal", m["container"])
        elif entry == "incollection":
            add("booktitle", m["container"])
        elif m["container"]:
            add("howpublished", m["container"])
        add("school" if entry == "phdthesis" else "institution" if entry == "techreport" else "publisher",
            m["publisher"])
        add("year", m["year"])
        date = (m["published"] or "").split("-")
        if len(date) > 1 and date[1].isdigit() and 1 <= int(date[1]) <= 12:
            fields.append(("month", MONTHS[int(date[1]) - 1]))
        add("volume", m["volume"])
        add("number", m["issue"])
        if m["pages"]:
            add("pages", m["pages"].replace("-", "--", 1))
        add("issn", ", ".join(x for x in m["issn"] if isinstance(x, str) and x))
        add("doi", m["doi"], escape=False)
        add("pmid", m["pmid"], escape=False)
        add("pmcid", m["pmcid"], escape=False)
        add("url", m["url"], escape=False)
        add("language", m["language"])
        add("keywords", ", ".join(x for x in m["subjects"] if isinstance(x, str) and x))
        add("abstract", m["abstract"])
        if item.get("type") == "preprint":
            add("note", "Preprint")
        first = m["creators"][0] if m["creators"] else {}
        key = make_key(first.get("family"), m["year"], m["title"], used_keys)
        return render_entry(entry, key, apply_overrides(fields, overrides))
