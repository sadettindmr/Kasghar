"""4.5.3: kalite, güvenlik ve dağıtım — yalnızca bu bilgisayardan erişim (Host denetimi), siteler arası istek sahteciliği
koruması, güvenlik başlıkları, isteğe bağlı erişim parolası (oturum çerezi), Admin > Testler'in güvenlik denetimleri,
pyflakes denetimi, küçük bir yük testi ve (adres verilirse) tarayıcıyla arayüz denetimi."""

from __future__ import annotations

import os
import shutil
import socket
import statistics
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

import security
from fake_source import article
from helpers import run_search


# --- saf kurallar ---------------------------------------------------------------------------------------------------
def test_host_rules(monkeypatch):
    assert security.host_name("localhost:8787") == "localhost"
    assert security.host_name("[::1]:8787") == "::1" and security.host_name("127.0.0.1") == "127.0.0.1"
    monkeypatch.setenv("KASGHAR_ALLOWED_HOSTS", "")
    assert security.host_ok("localhost:8787") and security.host_ok("[::1]:8000") and security.host_ok("127.0.0.1:1")
    assert not security.host_ok("192.168.1.20:8787") and not security.host_ok("evil.example") and not security.host_ok(None)
    monkeypatch.setenv("KASGHAR_ALLOWED_HOSTS", "kasghar.lan, 192.168.1.20")
    assert security.host_ok("192.168.1.20:8787") and security.host_ok("KASGHAR.lan")
    monkeypatch.setenv("KASGHAR_ALLOWED_HOSTS", "*")
    assert security.allowed_hosts() is None and security.host_ok("anything")


def test_cross_site_rules(monkeypatch):
    monkeypatch.setenv("KASGHAR_ALLOWED_HOSTS", "")
    host = "localhost:8787"
    assert not security.cross_site("GET", {"origin": "https://evil.example"}, host)          # okuma engellenmez
    assert not security.cross_site("POST", {}, host)                                         # tarayıcı dışı istek
    assert not security.cross_site("POST", {"origin": "http://localhost:8787"}, host)
    assert security.cross_site("POST", {"origin": "https://evil.example"}, host)
    assert security.cross_site("DELETE", {"origin": "http://localhost:9999"}, host)          # başka port, başka köken
    assert security.cross_site("PUT", {"origin": "null"}, host)
    assert security.cross_site("POST", {"sec-fetch-site": "cross-site"}, host)
    assert not security.cross_site("POST", {"sec-fetch-site": "same-origin", "origin": "http://localhost:8787"}, host)


def test_password_and_session(tmp_path):
    h = security.hash_password("correct horse")
    assert h.startswith("scrypt$") and security.verify_password("correct horse", h)
    assert not security.verify_password("wrong", h) and not security.verify_password("x", "bozuk")

    class Store(dict):
        def get(self, k):
            return dict(super().get(k, {}))

        def put(self, k, v):
            self[k] = v
    g = security.Guard(Store(), tmp_path / "session.key")
    assert not g.enabled()
    with pytest.raises(security.AuthError):
        g.set_password("short", None)
    g.set_password("correct horse", None)
    assert g.enabled()
    with pytest.raises(security.AuthError):
        g.login("wrong", "c1")
    s = g.login("correct horse", "c1")
    assert g.session_ok(s) and not g.session_ok(s + "x") and not g.session_ok("1.2.3") and not g.session_ok(None)
    assert oct((tmp_path / "session.key").stat().st_mode)[-3:] == "600"
    with pytest.raises(security.AuthError):
        g.set_password("new password 1", "wrong")
    g.set_password("new password 1", "correct horse")
    assert not g.session_ok(s)                                    # parola değişince eski oturumlar düşer
    for _ in range(10):
        with pytest.raises(security.AuthError):
            g.login("bad", "c2")
    with pytest.raises(security.AuthError, match="Çok fazla"):
        g.login("new password 1", "c2")                           # deneme sınırı (doğru parolada da)
    g.clear_password("new password 1")
    assert not g.enabled()
    assert security.safe_next("/library?q=x") == "/library?q=x"
    for bad in ("//evil.example", "https://evil.example", "/\\evil", None, ""):
        assert security.safe_next(bad) == "/"


# --- ara katman (uygulama) ------------------------------------------------------------------------------------------
def test_guard_blocks_foreign_host_and_cross_site(client):
    r = client.get("/api/about", headers={"host": "192.168.1.20:8787"})
    assert r.status_code == 403 and "yalnızca kurulduğu bilgisayardan" in r.json()["detail"]
    r = client.get("/library", headers={"host": "evil.example", "accept": "text/html"})
    assert r.status_code == 403 and "<h1>Erişim yok</h1>" in r.text and r.headers["content-security-policy"]
    r = client.post("/api/auth/logout", headers={"origin": "https://evil.example"})
    assert r.status_code == 403 and "Başka bir siteden" in r.json()["detail"]
    assert client.post("/api/auth/logout", headers={"origin": "http://testserver"}).status_code == 200
    page = client.get("/library")
    for k in security.HEADERS:
        assert page.headers[k.lower()] == security.HEADERS[k], k
    assert "frame-ancestors 'self'" in page.headers["content-security-policy"]
    api = client.get("/api/about")
    assert api.headers["x-content-type-options"] == "nosniff" and "content-security-policy" not in api.headers


@pytest.fixture
def password(client):
    yield "kasghar-test-pw"
    import api_security
    api_security.guard.clear_password(None, force=True)
    client.cookies.clear()


def test_password_flow(client, db, fake, password):
    fake.reset([article(1)])
    run_search(client)
    assert client.get("/api/security").json()["password"] is False
    assert client.put("/api/security/password", json={"new": "short"}).status_code == 422
    r = client.put("/api/security/password", json={"new": password})
    assert r.status_code == 200 and r.json()["password"] and security.COOKIE in r.cookies   # ayarlayan oturum açık
    assert client.get("/api/records").status_code == 200
    client.cookies.clear()
    assert client.get("/api/records").status_code == 401
    r = client.get("/library?q=sepsis", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/login?next=%2Flibrary%3Fq%3Dsepsis"
    assert client.get("/login").status_code == 200 and client.get("/login.js").status_code == 200
    assert client.get("/api/about").status_code == 200                                     # sağlık denetimi açık
    assert client.get("/api/auth/state").json() == {"enabled": True, "authenticated": False}
    assert client.post("/api/auth/login", json={"password": "wrong"}).status_code == 401
    r = client.post("/api/auth/login", json={"password": password, "next": "//evil.example"})
    assert r.status_code == 200 and r.json()["next"] == "/"
    assert client.get("/api/records").status_code == 200
    # parolayı değiştirmek şu anki parolayı ister; kaldırmak da
    assert client.put("/api/security/password", json={"new": "another-pw-1", "current": "x"}).status_code == 422
    assert client.put("/api/security/password", json={"new": None, "current": "x"}).status_code == 422
    assert client.put("/api/security/password", json={"new": None, "current": password}).json()["password"] is False
    client.cookies.clear()
    assert client.get("/api/records").status_code == 200


def test_reset_from_env(client, monkeypatch, password):
    import api_security
    api_security.guard.set_password(password, None)
    monkeypatch.setenv("KASGHAR_RESET_PASSWORD", "1")
    api_security.reset_from_env()
    assert not api_security.guard.enabled()


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def test_selftest_security_group(client, app_main, monkeypatch, password):
    """Admin > Testler: uygulama kendine yabancı adla ve başka siteden istek gönderir (gerçek bir sunucuda)."""
    import uvicorn
    import api_security
    import selftest
    from core import settings_store
    from exportdir import export_dir
    from db import db
    from fulltext import fulltext_store
    monkeypatch.setenv("KASGHAR_ALLOWED_HOSTS", "")
    port = _free_port()
    server = uvicorn.Server(uvicorn.Config(app_main.app, host="127.0.0.1", port=port, lifespan="off", log_level="error"))
    th = threading.Thread(target=server.run, daemon=True)
    th.start()
    try:
        end = time.monotonic() + 20
        while not server.started and time.monotonic() < end:
            time.sleep(0.05)
        api_security.guard.set_password(password, None)        # iç istekler parolaya takılmaz
        res = selftest.run(db, fulltext_store, settings_store.path, export_dir, base_url=f"http://127.0.0.1:{port}")
    finally:
        server.should_exit = True
        th.join(10)
    sec = {r["name"]: r for r in res["results"] if r["group"] == "Güvenlik"}
    assert all(r["status"] == "pass" for r in sec.values()), sec
    assert "403" in sec["Yalnızca bu bilgisayardan erişim"]["detail"]
    pages = [r for r in res["results"] if r["group"] == "Arayüz ve API"]
    assert pages and all(r["status"] == "pass" for r in pages), [r for r in pages if r["status"] != "pass"]


# --- kod kalitesi ---------------------------------------------------------------------------------------------------
def test_pyflakes_clean():
    """Uygulama ve testlerde pyflakes uyarısı yok (kullanılmayan içe aktarma / değişken, tanımsız ad…)."""
    api = pytest.importorskip("pyflakes.api")
    from pyflakes import reporter
    import io
    out, err = io.StringIO(), io.StringIO()
    roots = [Path(security.__file__).parent, Path(__file__).parent]
    n = sum(api.checkRecursive([str(r)], reporter.Reporter(out, err)) for r in roots)
    assert n == 0, out.getvalue() + err.getvalue()


# --- yük testi ------------------------------------------------------------------------------------------------------
def test_load_smoke(client, db, fake):
    """Aynı anda çok okuma isteği: hata yok, yanıt süreleri makul (sahte veride; gerçek kurulum için tests/load.py)."""
    fake.reset([article(i) for i in range(40)])
    run_search(client)
    paths = ["/api/records?page_size=20", "/api/records/facets", "/api/about", "/api/records?page_size=20&q=sepsis",
             "/api/db/status", "/library"]

    def one(i):
        t0 = time.perf_counter()
        r = client.get(paths[i % len(paths)])
        return r.status_code, time.perf_counter() - t0
    with ThreadPoolExecutor(8) as ex:
        res = list(ex.map(one, range(240)))
    codes = {c for c, _ in res}
    times = sorted(t for _, t in res)
    assert codes == {200}, codes
    p95 = times[int(len(times) * 0.95)]
    assert p95 < 3.0 and statistics.median(times) < 1.0, (statistics.median(times), p95)


# --- tarayıcıyla arayüz denetimi (adres verilirse) ------------------------------------------------------------------
@pytest.mark.skipif(not os.environ.get("KASGHAR_UI_URL") or not shutil.which("node"),
                    reason="KASGHAR_UI_URL ve node gerekir (kullanım: tests/ui/smoke.mjs başındaki not)")
def test_ui_smoke():
    """tests/ui/smoke.mjs: bütün sayfalar 1440 / 1100 / 390 px'te yatay taşmasız ve konsol hatasız (yalnızca gezinir)."""
    r = subprocess.run(["node", str(Path(__file__).parent / "ui" / "smoke.mjs")], capture_output=True, text=True,
                       timeout=900)
    assert r.returncode == 0, r.stdout[-4000:] + r.stderr[-4000:]
