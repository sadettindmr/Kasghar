"""
Kaynaktan bağımsız altyapı: hız sınırlama, ilerleme bildirimi ve HTTP istekleri.

Yeni bir arama kaynağı eklerken bu modüldeki RateLimiter ve http_get_json
doğrudan kullanılabilir.
"""

from __future__ import annotations

import gzip
import http.client
import json
import os
import re
import threading
import time
import urllib.error
import urllib.request
import contextvars
from contextlib import contextmanager

try:
    import fcntl  # macOS/Linux: süreçler arası kilit
except ImportError:  # Windows
    fcntl = None

# Hız sınırı / bütçe bekleme dosyaları kalıcı veri klasöründe (core.DATA_DIR ile aynı varsayılan; imajda /data/app,
# hacimde): uygulama yeniden kurulunca kaynağın bildirdiği bekleme (ör. Semantic Scholar günlük bütçesi) unutulmaz.
# 4.4.7'den önce ~/.cache/crossref_to_bibtex'teydi (kapsayıcının yazılabilir katmanı, her kurulumda siliniyordu).
STATE_DIR = os.path.join(os.environ.get("DATA_DIR") or
                         os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data"),
                         "ratelimit")


class SourceError(Exception):
    """Kaynağa ulaşılamadığında veya kaynak hata döndürdüğünde. Mesaj kullanıcıya gösterilir (sade, Türkçe);
    detail kaynağın ham yanıtı / teknik ayrıntıdır (Günlük > İndirme hataları'na yazılır, arayüzde gösterilmez)."""

    def __init__(self, message: str, detail: str | None = None, limited: bool = False,
                 retry_at: float | None = None):
        super().__init__(message)
        self.detail = detail
        # limited: otomatik yeniden denenmez, kullanıcı Sürdür'e basar (ör. Scopus kurum ağı dışında; hız sınırı
        # aşıldı ama kaynak ne zaman yeniden deneneceğini bildirmedi; bildirdiği bekleme AUTO_RETRY_MAX'tan uzun)
        self.limited = limited
        # kaynağın bildirdiği yeniden deneme anı (epoch): limited değilse iş bu anda kendiliğinden sürdürülür,
        # limited ise Sürdür düğmesi bu ana kadar kapalıdır
        self.retry_at = retry_at


# Kullanıcıya gösterilen kaynak hataları (tüm kaynaklarda aynı dil; EN çevirileri i18n.js'te kalıp olarak)
FRIENDLY = {
    "unavailable": ("{name} şu anda yanıt vermiyor. Sorun kaynağın kendi sunucusunda geçici bir arıza; Kasghar'dan "
                    "ya da sorgunuzdan kaynaklanmıyor. Birkaç dakika sonra yeniden deneyin."),
    "network": "{name} sunucusuna bağlanılamadı. İnternet bağlantınızı kontrol edin ya da biraz sonra yeniden deneyin.",
    "rate": "{name} kısa sürede çok fazla istek gönderildiğini bildirdi. Biraz bekleyip yeniden deneyin.",
    "auth": ("{name} erişimi reddetti. Admin > Ayarlar > Kaynaklar bölümünde {name} için girilen API anahtarını "
             "(ve gerekiyorsa kurum erişimini) kontrol edin."),
    "query": "{name} sorguyu kabul etmedi. Sorgunun yazımını (tırnak, parantez, AND / OR / NOT, alan etiketleri) kontrol edin.",
    "other": "{name} beklenmeyen bir hata döndürdü. Biraz sonra yeniden deneyin; sürerse Günlük > İndirme hataları'na bakın.",
}


def friendly_error(name: str, kind: str, detail: str | None = None) -> SourceError:
    """Kaynak hatasını sade bir mesajla (kind: FRIENDLY anahtarı) ve teknik ayrıntıyla döndürür."""
    return SourceError(FRIENDLY.get(kind, FRIENDLY["other"]).format(name=name),
                       " ".join(str(detail).split())[:1000] if detail else None)


def http_error_kind(code: int) -> str:
    if code == 429:
        return "rate"
    if code in (401, 403):
        return "auth"
    if code in (400, 404, 405, 414, 422):
        return "query"
    if code >= 500:
        return "unavailable"
    return "other"


# Hızlı mod: sonuç sayısı gibi kullanıcının beklediği kısa isteklerde az tekrar, kısa zaman aşımı (uzun
# beklemeler arka plan indirme işlerine bırakılır). quick_requests() bağlamında geçerlidir (iş parçacığına özgü).
_QUICK = contextvars.ContextVar("kasghar_quick", default=False)
QUICK_RETRIES, QUICK_TIMEOUT, QUICK_MAX_WAIT = 2, 25, 8


@contextmanager
def quick_requests():
    token = _QUICK.set(True)
    try:
        yield
    finally:
        _QUICK.reset(token)


def is_quick() -> bool:
    return _QUICK.get()


# İstek sınırları: bağlam içinde zaman aşımı ve deneme sayısı üst sınırı (iş parçacığına özgü). Ör. OpenAlex
# bazı DOI filtrelerinde yanıt vermiyor (150 sn); toplu veri tamamlamada 120 sn × 6 deneme beklemek yerine kısa
# zaman aşımı + grubu bölerek sorunlu kimliği ayırma.
_LIMITS = contextvars.ContextVar("kasghar_limits", default=None)


@contextmanager
def request_limits(timeout: float, retries: int):
    token = _LIMITS.set((timeout, retries))
    try:
        yield
    finally:
        _LIMITS.reset(token)


# --------------------------------------------------------------------------- #
# Kullanım sınırları (rate limit)
# --------------------------------------------------------------------------- #
AUTO_RETRY_MAX = 2 * 3600  # kaynağın bildirdiği bekleme bundan kısaysa iş o anda kendiliğinden sürdürülür


def long_wait_message(name: str, seconds: float) -> str:
    """Kaynağın uzun bekletmesi (günlük bütçe / kota). Bekleme süresi kaynağın bildirdiğidir (Retry-After);
    arama işlerinde iş "yarım kaldı" olur ve süre dolunca kaldığı yerden sürdürülebilir."""
    hours = seconds / 3600
    when = f"yaklaşık {hours:.1f} saat".replace(".", ",") if hours >= 1 else f"yaklaşık {seconds / 60:.0f} dakika"
    return f"{name}: kullanım sınırı / günlük bütçe doldu; kaynak {when} sonra yeniden istek kabul edecek."


def rate_stop(name: str, seconds: float, detail: str | None = None) -> SourceError:
    """Kaynak uzun süre bekletiyor: iş yarım kalır. Bildirilen süre AUTO_RETRY_MAX'a kadarsa o anda kendiliğinden
    sürdürülür; daha uzunsa elle sürdürülür (Sürdür o zamana kadar kapalı)."""
    return SourceError(long_wait_message(name, seconds), detail, limited=seconds > AUTO_RETRY_MAX,
                       retry_at=time.time() + seconds)


def _parse_seconds(value: str | None) -> float | None:
    """'1s', '500ms', '1m' veya '3' biçimindeki süreleri saniyeye çevirir."""
    m = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*(ms|s|m)?\s*", value or "")
    if not m:
        return None
    n, unit = float(m.group(1)), m.group(2) or "s"
    return n / 1000 if unit == "ms" else n * 60 if unit == "m" else n


def _parse_iso_wait(value: str | None) -> float | None:
    """ISO zaman damgasına ('2026-11-04T17:39:33+0000', CORE X-RateLimit-Retry-After) kalan süre (sn)."""
    from datetime import datetime, timezone
    if not value:
        return None
    try:
        when = datetime.strptime(value.strip().replace("Z", "+0000").replace("+00:00", "+0000"), "%Y-%m-%dT%H:%M:%S%z")
    except ValueError:
        return None
    return max(0.0, (when - datetime.now(timezone.utc)).total_seconds()) or None


class RateLimiter:
    """İstekleri kaynağın kullanım sınırlarına göre aralar (kaynak başına bir sıra).

    - Yanıt x-rate-limit-limit / x-rate-limit-interval (Crossref) veya
      x-ratelimit-limit (NCBI, istek/saniye) başlıklarını içeriyorsa iki istek
      arasındaki en kısa süreyi bunlardan hesaplar; içermiyorsa
      default_interval kullanılır.
    - Aynı anda yalnızca bir istek gönderir. Kilitli bir durum dosyası
      sayesinde bu kural arka arkaya veya eşzamanlı çalışan script'ler
      arasında da geçerlidir.
    - 429 / Retry-After ile istenen bekleme süresini de dosyaya yazar; böylece
      hemen ardından başlatılan yeni bir indirme de bu süreye uyar.
    """

    SAFETY = 1.1  # bildirilen sınırın %10 altında kal
    LONG_WAIT = 900  # bundan uzun bekleme (ör. günlük bütçe doldu) beklenmez: iş yarım kalır, sonra sürdürülür

    def __init__(self, name: str, default_interval: float = 1.0,
                 state_dir: str = STATE_DIR, use_headers: bool = True, hold: bool = True):
        # ilk yanıt gelene kadar (veya kaynak başlık göndermiyorsa) bu aralık
        self.interval = default_interval * self.SAFETY
        # False: yanıt başlıkları dikkate alınmaz (ör. OpenAlex'in x-ratelimit-limit
        # başlığı saniyelik değil günlük krediyi bildirir)
        self.use_headers = use_headers
        self._next_allowed = 0.0
        self.name = name
        # hold=True: istek süresince sıra tutulur (aynı anda tek istek). False: yalnızca istek başlangıçları
        # aralıklıdır (hız aynı), yavaş yanıtlar üst üste binebilir (Europe PMC paralel yıl dilimleri)
        self.hold = hold
        self._tlock = threading.Lock()  # aynı nesneyi kullanan iş parçacıkları (flock iş parçacıklarını ayırmaz)
        try:
            os.makedirs(state_dir, exist_ok=True)
            self._fh = open(os.path.join(state_dir, f"ratelimit-{name}.json"), "a+",
                            encoding="utf-8")
        except OSError:
            self._fh = None  # durum dosyası açılamazsa yalnızca süreç içi aralık

    def _load_next_allowed(self) -> float:
        if not self._fh:
            return 0.0
        self._fh.seek(0)
        try:
            return float(json.loads(self._fh.read() or "{}").get("next_allowed", 0))
        except (ValueError, AttributeError):
            return 0.0

    @contextmanager
    def slot(self, on_wait=None, sleep=time.sleep, label: str | None = None):
        """Sıra gelene kadar bekler; bir sonraki izinli zamanı yazar (hold=True ise blok bitince)."""
        self._tlock.acquire()
        locked = bool(self._fh and fcntl)
        if locked:
            fcntl.flock(self._fh, fcntl.LOCK_EX)
        held = True

        def release():
            nonlocal held
            if not held:
                return
            held = False
            self._next_allowed = max(self._next_allowed, time.time() + self.interval)
            try:
                if self._fh:
                    self._fh.seek(0)
                    self._fh.truncate()
                    json.dump({"next_allowed": self._next_allowed}, self._fh)
                    self._fh.flush()
            finally:
                if locked:
                    fcntl.flock(self._fh, fcntl.LOCK_UN)
                self._tlock.release()
        try:
            wait = max(self._next_allowed, self._load_next_allowed()) - time.time()
            if wait > self.LONG_WAIT:
                raise rate_stop(label or self.name, wait)
            if wait > QUICK_MAX_WAIT and is_quick():  # sayım gibi kısa isteklerde uzun sıra beklenmez
                raise friendly_error(label or self.name, "rate", f"hız sınırı: {wait:.0f} sn beklemek gerekiyordu")
            if wait > 0:
                if on_wait:
                    on_wait(wait)
                sleep(wait)
            if not self.hold:
                release()
            yield
        finally:
            release()

    def update(self, headers) -> None:
        if headers is None or not self.use_headers:
            return
        if headers.get("x-rate-limit-limit"):  # Crossref: N istek / aralık
            limit, interval = headers.get("x-rate-limit-limit"), \
                _parse_seconds(headers.get("x-rate-limit-interval"))
        else:                                   # NCBI: saniyede N istek
            limit, interval = headers.get("x-ratelimit-limit"), 1.0
        try:
            limit = int(limit)
        except (TypeError, ValueError):
            return
        if limit > 0 and interval:
            self.interval = interval / limit * self.SAFETY

    def cooldown(self, seconds: float) -> None:
        self._next_allowed = max(self._next_allowed, time.time() + seconds)

    @staticmethod
    def blocked_until(name: str, state_dir: str = STATE_DIR) -> float | None:
        """Kaynak uzun süre bekletiyorsa (LONG_WAIT'ten uzun) beklemenin bittiği an (epoch); yoksa None."""
        try:
            with open(os.path.join(state_dir, f"ratelimit-{name}.json"), encoding="utf-8") as fh:
                until = float(json.loads(fh.read() or "{}").get("next_allowed", 0))
        except (OSError, ValueError, AttributeError):
            return None
        return until if until - time.time() > RateLimiter.LONG_WAIT else None

    @staticmethod
    def reset(name: str, state_dir: str = STATE_DIR) -> None:
        """Kaydedilmiş beklemeyi siler (ör. yeni API anahtarı girildi: yeni bütçe)."""
        try:
            with open(os.path.join(state_dir, f"ratelimit-{name}.json"), "w", encoding="utf-8") as fh:
                fh.write("{}")
        except OSError:
            pass


# --------------------------------------------------------------------------- #
# İlerleme bildirimi
# --------------------------------------------------------------------------- #
class EtaMeter:
    """4.1.3 Kalan süre: bütün işlerde tek hesap. Ölçüm başlangıcı (aşama, toplam değişince ya da geri sayımda yeniden)
    ile şimdiki an arasındaki ortalama hız ve son WINDOW saniyedeki hız birlikte kullanılır (ilki kararlı, ikincisi
    yavaşlayan / hızlanan işe uyar). İlk MIN_S saniyede ya da ilerleme yokken tahmin verilmez (tek örnekten
    hesaplanan süre çok oynuyordu)."""
    MIN_S, WINDOW = 5.0, 60.0

    def __init__(self, done: int = 0, total: int = 0):
        self.reset(done, total)

    def reset(self, done: int = 0, total: int = 0, now: float | None = None):
        now = time.monotonic() if now is None else now
        self.t0, self.d0, self.total, self.samples = now, done, total, [(now, done)]

    def observe(self, done: int, total: int, now: float | None = None, restart: bool = False):
        """İlerleme bildirimi: toplam değişir, sayaç geri giderse ya da restart (yeni aşama) verilirse ölçüm yeniden
        başlar."""
        now = time.monotonic() if now is None else now
        if restart or total != self.total or done < self.samples[-1][1]:
            self.reset(done, total, now)
            return
        if done != self.samples[-1][1] or now - self.samples[-1][0] >= 1:
            self.samples.append((now, done))
        while len(self.samples) > 2 and now - self.samples[1][0] > self.WINDOW:
            self.samples.pop(0)

    def eta(self, done: int, total: int, now: float | None = None) -> float | None:
        now = time.monotonic() if now is None else now
        if not total or done >= total:
            return 0.0 if total and done >= total else None
        span, ran = now - self.t0, done - self.d0
        if span < self.MIN_S or ran <= 0:
            return None
        rates = [ran / span]
        t1, d1 = self.samples[0]
        if now - t1 >= self.MIN_S and done > d1:
            rates.append((done - d1) / (now - t1))
        rate = sum(rates) / len(rates)
        return (total - done) / rate if rate > 0 else None


class Progress:
    """İlerleme olaylarını alır; varsayılan uygulama hiçbir şey yapmaz."""

    def start(self, total: int, target: int) -> None: ...
    def advance(self, count: int) -> None: ...
    def status(self, text: str | None) -> None: ...
    def finish(self) -> None: ...

    def sleep(self, seconds: float) -> None:
        """Bekleme noktası; iptal desteği için alt sınıflar değiştirebilir."""
        time.sleep(seconds)

    # --- kesintiden devam (veritabanı işleri; varsayılanlar bir şey yapmaz) ---
    # Kaynağın kendi devam durumu (ör. Europe PMC: paralel yıl dilimlerinin imleçleri). Kaynak fetch başında
    # track_state(fn) ile verir; fn() o ana kadar verilen (yield) kayıtlara karşılık gelen durumu döndürür ve iş
    # her kayıt yazımında saklar. Devamda resume_state() saklanan durumu verir (yoksa None: start kullanılır).
    def track_state(self, fn) -> None: ...
    def resume_state(self) -> dict | None:
        return None

    # Devamda sıra denetimi: daha önce alınan kayıtlardan rastgele örnekler {sıra (1'den): kayıt kimliği}.
    # Kaynak sıranın değiştiğini görürse restart() çağırıp baştan verir (iş sayaçlarını sıfırlar).
    def samples(self) -> dict[int, str]:
        return {}

    def restart(self) -> None: ...

    def known(self, item_ids: list[str]) -> set[str] | None:
        """Bu aramada daha önce kaydedilmiş olanlar (örnek yoksa eski işlerde sıra denetimi); None: bilinmiyor."""
        return None


# --------------------------------------------------------------------------- #
# API erişimi
# --------------------------------------------------------------------------- #
RETRY_CODES = (429, 500, 502, 503, 504)


def _body_retry_after(body: str) -> float | None:
    try:
        value = json.loads(body).get("retryAfter")
        return float(value) if value is not None else None
    except (ValueError, AttributeError, TypeError):
        return None


def http_get_json(url: str, headers: dict, limiter: RateLimiter,
                  progress: Progress, source_name: str, retries: int = 6,
                  with_headers: bool = False, parse=json.loads,
                  error_message=None, fatal=None):
    """GET isteği atar. Kullanım sınırlarına uyar; 429/5xx, bağlantı hataları
    ve bozuk yanıtlarda artan bekleme süreleriyle tekrar dener.

    Yanıt varsayılan olarak JSON çözülür; parse ile başka biçim (ör. XML)
    çözülebilir (çözme hatası ValueError fırlatmalı). error_message(kod, gövde)
    verilirse kalıcı HTTP hatalarında kaynağa özgü açıklama döndürebilir.
    fatal(kod, gövde) her HTTP hatasında çağrılır; bir mesaj döndürürse tekrar
    denenmeden hata verilir (ör. günlük kullanım bütçesi doldu). Bekleme süresi
    Retry-After başlığından, yoksa JSON gövdedeki "retryAfter"dan alınır.
    with_headers=True ise (veri, yanıt başlıkları) döndürür."""
    delay = 5.0
    quick = is_quick()
    timeout = QUICK_TIMEOUT if quick else 120
    if quick:
        retries, delay = min(retries, QUICK_RETRIES), 2.0
    limits = _LIMITS.get()
    if limits:
        timeout, retries = min(timeout, limits[0]), max(1, min(retries, limits[1]))

    def on_wait(seconds):
        if seconds >= 2:
            progress.status(f"{source_name} sınırı: {seconds:.0f} sn bekleniyor")

    for attempt in range(1, retries + 1):
        # Sıkıştırılmış yanıt istenir (Europe PMC'de 1.000 kayıtlık sayfa 7 MB → 1,4 MB); sunucu desteklemiyorsa
        # yanıt düz gelir
        req = urllib.request.Request(url, headers={"Accept-Encoding": "gzip", **headers})
        with limiter.slot(on_wait, progress.sleep, source_name):
            try:
                with urllib.request.urlopen(req, timeout=timeout) as resp:
                    limiter.update(resp.headers)
                    raw = resp.read()
                    if (resp.headers.get("Content-Encoding") or "").lower() == "gzip":
                        raw = gzip.decompress(raw)
                    data = parse(raw)
                    resp_headers = resp.headers
                progress.status(None)
                return (data, resp_headers) if with_headers else data
            except urllib.error.HTTPError as e:
                limiter.update(e.headers)
                body = e.read()
                if (e.headers.get("Content-Encoding") or "").lower() == "gzip":
                    try:
                        body = gzip.decompress(body)
                    except OSError:
                        pass
                body = body.decode("utf-8", "replace")[:2000]
                detail = f"HTTP {e.code}: {body[:800]}"
                stop = fatal(e.code, body) if fatal else None
                if isinstance(stop, SourceError):  # kaynak yeniden deneme anını da bildirebilir
                    stop.detail = stop.detail or detail
                    raise stop
                if stop:
                    raise SourceError(stop, detail)
                if e.code not in RETRY_CODES or attempt == retries:
                    custom = error_message(e.code, body) if error_message else None
                    if custom:
                        raise SourceError(custom, detail)
                    raise friendly_error(source_name, http_error_kind(e.code), detail)
                told = (_parse_seconds(e.headers.get("Retry-After")) or _parse_iso_wait(e.headers.get("X-RateLimit-Retry-After"))
                        or _body_retry_after(body))
                if e.code == 429 and not told:
                    # çok fazla istek ama kaynak ne zaman yeniden deneneceğini bildirmedi: tahminle tekrar denemek
                    # sınırı zorlar (ör. Semantic Scholar ortak havuzu); iş yarım kalır, kullanıcı elle sürdürür
                    err = friendly_error(source_name, "rate", detail)
                    err.limited = not quick
                    raise err
                wait = told or delay
                problem = f"HTTP {e.code}"
                if wait > RateLimiter.LONG_WAIT:  # uzun bekletme: sınır kaydedilir, iş yarım kalır (gerekirse planlanır)
                    limiter.cooldown(wait)
                    raise rate_stop(source_name, wait, detail)
                if quick and wait > QUICK_MAX_WAIT:  # hızlı modda uzun bekleme yok: kullanıcı beklemesin
                    raise friendly_error(source_name, http_error_kind(e.code), detail)
            except (OSError, http.client.HTTPException, ValueError) as e:
                if attempt == retries:
                    # yanıt geldi ama çözülemedi (bozuk / HTML hata sayfası) → kaynak arızası; yoksa bağlantı
                    kind = "unavailable" if isinstance(e, (ValueError, http.client.HTTPException)) else "network"
                    err = friendly_error(source_name, kind, f"{type(e).__name__}: {e}")
                    err.timed_out = isinstance(e, TimeoutError) or "timed out" in str(e).lower()
                    raise err
                wait, problem = delay, "bağlantı/yanıt hatası"
            limiter.cooldown(wait)
            progress.status(f"{problem}, {wait:.0f} sn sonra tekrar denenecek "
                            f"({attempt}/{retries - 1})")
        delay = min(delay * 2, 120)
    raise friendly_error(source_name, "other", "İstek başarısız oldu.")
