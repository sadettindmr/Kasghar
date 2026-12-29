"""Erişim güvenliği (4.5.3).

Uygulamada kullanıcı hesabı yoktur: yalnızca kurulduğu bilgisayardan kullanılır. Bu modül bunu sunucu tarafında da
güvenceye alır:

- Host denetimi: istek yalnızca bu bilgisayarın adıyla (localhost, 127.0.0.1, ::1) gelirse kabul edilir. Port yanlışlıkla
  bütün ağa açılsa da (docker run -p 8787:8000) başka cihazdan gelen istek reddedilir; DNS rebinding (kötü niyetli bir
  sitenin kendi alan adını 127.0.0.1'e çevirip uygulamaya istek atması) da engellenir. Başka adlar KASGHAR_ALLOWED_HOSTS
  ortam değişkeniyle (virgülle; "*" hepsi) açılır.
- Siteler arası istek sahteciliği (CSRF): yazan isteklerde (POST, PUT, PATCH, DELETE) tarayıcının gönderdiği Origin /
  Sec-Fetch-Site başka bir siteyi gösteriyorsa istek reddedilir (açık bir web sayfası arka planda uygulamaya veri
  sildiremez, ayar değiştiremez).
- Güvenlik başlıkları: nosniff, çerçeveleme yalnızca aynı kökenden, dışarıya referrer gönderilmez, HTML sayfalarında
  içerik güvenlik politikası (CSP: betik, stil, bağlantı yalnızca uygulamanın kendisinden).
- İsteğe bağlı parola (Admin > Ayarlar > Erişim ve güvenlik): ayarlanırsa her istek oturum çerezi ister. Parola scrypt
  ile saklanır (settings.json, 0600); oturum çerezi HttpOnly, SameSite=Strict, HMAC imzalı (anahtar DATA_DIR/session.key).
  Parola değişince bütün oturumlar düşer. Unutulursa: kapsayıcıyı KASGHAR_RESET_PASSWORD=1 ile bir kez başlatın.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import os
import secrets
import threading
import time
from pathlib import Path
from urllib.parse import quote, urlsplit

KEY = "_security"                       # settings.json bölümü
COOKIE = "kasghar_session"
SESSION_DAYS = 30
LOOPBACK = {"localhost", "127.0.0.1", "::1"}
UNSAFE = {"POST", "PUT", "PATCH", "DELETE"}
PASSWORD_MIN = 8
# Parola istenmeden açılan yollar: giriş sayfası ve onun dosyaları, sağlık denetimi (sürüm)
OPEN_PATHS = {"/login", "/api/auth/login", "/api/auth/state", "/style.css", "/i18n.js", "/login.js", "/api/about"}
CSP = ("default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; "
       "img-src 'self' data: blob:; font-src 'self' data:; connect-src 'self'; media-src 'self' blob:; "
       "object-src 'none'; base-uri 'self'; form-action 'self'; frame-ancestors 'self'")
HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "SAMEORIGIN",
    "Referrer-Policy": "same-origin",
    "Cross-Origin-Opener-Policy": "same-origin",
    "Cross-Origin-Resource-Policy": "same-origin",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=(), payment=(), usb=()",
}
# Uygulamanın kendine gönderdiği istekler (Admin > Testler): süreç başına rastgele belirteç, dışarı çıkmaz
INTERNAL_HEADER = "X-Kasghar-Internal"
INTERNAL_TOKEN = secrets.token_urlsafe(24)


class AuthError(ValueError):
    pass


# --- Host ve köken --------------------------------------------------------------------------------------------------
def allowed_hosts() -> set[str] | None:
    """İzinli ad kümesi; None: hepsi (KASGHAR_ALLOWED_HOSTS=*)."""
    extra = [h.strip().lower() for h in os.environ.get("KASGHAR_ALLOWED_HOSTS", "").split(",") if h.strip()]
    if "*" in extra:
        return None
    return LOOPBACK | {h.strip("[]") for h in extra}


def host_name(value: str | None) -> str:
    """Host başlığından ad (port ve IPv6 köşeli parantezleri atılır)."""
    v = (value or "").strip().lower()
    if v.startswith("["):
        return v[1:v.find("]")] if "]" in v else v.strip("[]")
    return v.rsplit(":", 1)[0] if v.count(":") == 1 else v


def host_ok(host: str | None) -> bool:
    allowed = allowed_hosts()
    return allowed is None or host_name(host) in allowed


def cross_site(method: str, headers, host: str | None) -> bool:
    """Yazan istek başka bir siteden mi geldi (tarayıcının Origin / Sec-Fetch-Site başlıklarına göre)? Başlıksız
    istekler (komut satırı, uygulamanın kendi istekleri) tarayıcı kaynaklı olmadığından engellenmez."""
    if method.upper() not in UNSAFE:
        return False
    if (headers.get("sec-fetch-site") or "").lower() == "cross-site":
        return True
    origin = headers.get("origin")
    if not origin:
        return False
    if origin == "null":
        return True
    o = urlsplit(origin)
    return (o.netloc or "").lower() != (host or "").lower() or not host_ok(o.netloc)


# --- parola ---------------------------------------------------------------------------------------------------------
def hash_password(password: str, salt: bytes | None = None) -> str:
    salt = salt or os.urandom(16)
    dk = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=2 ** 14, r=8, p=1, dklen=32)
    return "scrypt$" + base64.b64encode(salt).decode() + "$" + base64.b64encode(dk).decode()


def verify_password(password: str, stored: str | None) -> bool:
    try:
        kind, s, d = (stored or "").split("$")
        if kind != "scrypt":
            return False
        salt, want = base64.b64decode(s), base64.b64decode(d)
    except ValueError:
        return False
    got = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=2 ** 14, r=8, p=1, dklen=len(want))
    return hmac.compare_digest(got, want)


def check_new_password(password: str) -> str:
    if len(password or "") < PASSWORD_MIN:
        raise AuthError(f"Parola en az {PASSWORD_MIN} karakter olmalı.")
    if len(password) > 200:
        raise AuthError("Parola çok uzun.")
    return password


class Guard:
    """Parola ve oturumlar. store: SettingsStore (get / put); key_path: oturum imza anahtarı."""

    def __init__(self, store, key_path: Path):
        self.store, self.key_path = store, key_path
        self._lock = threading.Lock()
        self._fails: dict[str, list[float]] = {}

    # ayar
    def _cfg(self) -> dict:
        return self.store.get(KEY)

    def enabled(self) -> bool:
        return bool(self._cfg().get("password"))

    def set_password(self, new: str, current: str | None) -> None:
        cfg = self._cfg()
        if cfg.get("password") and not verify_password(current or "", cfg["password"]):
            raise AuthError("Şu anki parola yanlış.")
        cfg["password"] = hash_password(check_new_password(new))
        cfg["changed_at"] = int(time.time())
        self.store.put(KEY, cfg)

    def clear_password(self, current: str | None, force: bool = False) -> None:
        cfg = self._cfg()
        if not cfg.get("password"):
            return
        if not force and not verify_password(current or "", cfg["password"]):
            raise AuthError("Şu anki parola yanlış.")
        cfg.pop("password", None)
        cfg["changed_at"] = int(time.time())
        self.store.put(KEY, cfg)

    # oturum
    def _key(self) -> bytes:
        with self._lock:
            try:
                k = self.key_path.read_bytes()
                if len(k) >= 32:
                    return k
            except FileNotFoundError:
                pass
            self.key_path.parent.mkdir(parents=True, exist_ok=True)
            k = secrets.token_bytes(32)
            fd = os.open(self.key_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "wb") as fh:
                fh.write(k)
            return k

    def _sign(self, payload: str) -> str:
        # parolanın özeti anahtara katılır: parola değişince eski oturumlar geçersiz olur
        pw = (self._cfg().get("password") or "").encode()
        return hmac.new(self._key() + pw, payload.encode(), hashlib.sha256).hexdigest()

    def new_session(self) -> str:
        exp = int(time.time()) + SESSION_DAYS * 86400
        payload = f"{exp}.{secrets.token_urlsafe(12)}"
        return f"{payload}.{self._sign(payload)}"

    def session_ok(self, value: str | None) -> bool:
        try:
            exp, nonce, sig = (value or "").split(".")
            if int(exp) < time.time():
                return False
        except ValueError:
            return False
        return hmac.compare_digest(sig, self._sign(f"{exp}.{nonce}"))

    def login(self, password: str, client: str) -> str:
        """Parola doğruysa oturum değeri; yanlış denemeler istemci başına yavaşlatılır (15 dakikada 10 deneme)."""
        now = time.time()
        with self._lock:
            tries = [x for x in self._fails.get(client, []) if now - x < 900]
            self._fails[client] = tries
            if len(tries) >= 10:
                raise AuthError("Çok fazla yanlış deneme: 15 dakika sonra yeniden deneyin.")
        if not verify_password(password or "", self._cfg().get("password")):
            with self._lock:
                self._fails.setdefault(client, []).append(now)
            time.sleep(0.5)
            raise AuthError("Parola yanlış.")
        with self._lock:
            self._fails.pop(client, None)
        return self.new_session()


def needs_login(path: str) -> bool:
    return path not in OPEN_PATHS


def login_redirect(path: str, query: str) -> str:
    nxt = path + (f"?{query}" if query else "")
    return "/login" + (f"?next={quote(nxt, safe='')}" if nxt not in ("/", "/login") else "")


def safe_next(value: str | None) -> str:
    """Girişten sonra dönülecek yol: yalnızca uygulamanın kendi yolları (açık yönlendirme yok)."""
    v = value or "/"
    return v if v.startswith("/") and not v.startswith("//") and "\\" not in v else "/"
