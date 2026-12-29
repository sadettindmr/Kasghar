"""Kasghar test ortamı.

Testler yalnızca DATABASE_URL'deki geçici "kasghar_pytest" veritabanını kullanır (oturum başında
oluşturulur, sonunda silinir). Ayar, tam metin, kayıt klasörü ve hız sınırı durum dosyaları geçici
klasördedir. Dış servislere istek gönderilmez: arama kaynağı olarak sahte kaynak (fake_source.py)
kaydedilir, kaynak modüllerinin HTTP çağrıları testlerde taklit edilir.

Çalıştırma: docker compose --profile test run --rm tests [pytest seçenekleri]
"""

from __future__ import annotations

import os
import sys
import tempfile
import time

# Uygulama modülleri içe aktarılmadan önce: tüm yazılabilir yollar geçici klasöre
_TMP = tempfile.mkdtemp(prefix="kasghar-test-")
for _key, _sub in (("DATA_DIR", "data"), ("FULLTEXT_DIR", "fulltext"), ("EXPORT_DIR_CONTAINER", "exports")):
    os.environ[_key] = os.path.join(_TMP, _sub)
    os.makedirs(os.environ[_key], exist_ok=True)
os.environ.setdefault("DUP_WORKERS", "2")
# 4.5.3 Host denetimi: TestClient "testserver" adıyla istek atar
os.environ.setdefault("KASGHAR_ALLOWED_HOSTS", "testserver")

DB_URL = os.environ.get("DATABASE_URL", "")
# KASGHAR_TEST_SHARD: test dosyaları bölünüp aynı anda çalıştırılırken her bölüme ayrı veritabanı (kasghar_pytest_<ek>)
_SHARD = os.environ.get("KASGHAR_TEST_SHARD", "")
if _SHARD:
    if not (_SHARD.isascii() and _SHARD.isalnum()):
        raise SystemExit("KASGHAR_TEST_SHARD yalnızca harf ve rakam olabilir.")
    DB_URL = os.environ["DATABASE_URL"] = f"{DB_URL.rstrip('/')}_{_SHARD}"
DB_NAME = "kasghar_pytest" + (f"_{_SHARD}" if _SHARD else "")
if not DB_URL.rstrip("/").endswith("/" + DB_NAME):  # kullanıcının veritabanına asla bağlanma
    raise SystemExit(f"Testler yalnızca kasghar_pytest veritabanında çalışır (DATABASE_URL={DB_URL!r}).")

sys.path.insert(0, os.environ.get("KASGHAR_APP_DIR", "/app"))
sys.path.insert(0, os.path.dirname(__file__))

import psycopg  # noqa: E402
import pytest  # noqa: E402


def _admin(sql: str) -> None:
    with psycopg.connect(os.environ["KASGHAR_TEST_ADMIN_URL"], autocommit=True) as conn:
        conn.execute(sql)


def pytest_sessionstart(session):
    _admin(f"DROP DATABASE IF EXISTS {DB_NAME} WITH (FORCE)")
    _admin(f"CREATE DATABASE {DB_NAME}")


def pytest_sessionfinish(session, exitstatus):
    try:
        import db as dbmod
        if dbmod.db._pool:
            dbmod.db._pool.close()
    except Exception:
        pass
    _admin(f"DROP DATABASE IF EXISTS {DB_NAME} WITH (FORCE)")


@pytest.fixture(scope="session")
def fake():
    """Sahte arama kaynağını SOURCES'a kaydeder (uygulama içe aktarılmadan önce)."""
    from fake_source import FakeSource
    from sources import SOURCES
    src = FakeSource()
    SOURCES[src.id] = src
    return src


@pytest.fixture(autouse=True)
def _no_ai_network(monkeypatch):
    """Testlerde ağ yok: YZ sağlayıcısına (varsayılan Ollama adresi) gerçek istek gitmez. Önceden yerelde bilgisayardaki
    Ollama'ya ulaşılıyor, CI'da bağlantı hatası görevleri dakikada bir yeniden denemeye sokuyordu. Testlerin
    127.0.0.1'deki sahte sunucuları serbest; isteği taklit eden testler ai._request'i kendileri değiştirir."""
    import urllib.parse
    import ai
    real = ai._request

    def guarded(url, headers, body=None, timeout=ai.TIMEOUT):
        if urllib.parse.urlsplit(url).hostname not in ("127.0.0.1", "localhost", "::1"):   # testlerin sahte sunucuları
            # yerelde erişilebilen bir Ollama'nın "model yok" yanıtı gibi: anında, yeniden denenmeyen hata
            raise ai.HTTPError("HTTP 404: testlerde YZ sağlayıcısına bağlanılmaz", 404)
        return real(url, headers, body, timeout)
    monkeypatch.setattr(ai, "_request", guarded)


@pytest.fixture(scope="session")
def app_main(fake):
    import main
    return main


@pytest.fixture(scope="session")
def client(app_main):
    from fastapi.testclient import TestClient
    with TestClient(app_main.app) as c:
        yield c


@pytest.fixture()
def db(app_main):
    """Boş veritabanı: tüm tablolar boşaltılır, bellekteki işler ve önbellekler temizlenir."""
    from db import db as database
    import backup
    import core
    # önceki testin arka plan işleri (iş sonundaki eser birleştirme, Retraction Watch eşleştirmesi, görevler)
    # bitmeden tablolar boşaltılırsa kilitlenme (deadlock) olur: önce bitmeleri beklenir
    end = time.monotonic() + 60
    while time.monotonic() < end and any(j.state == "running" for pool in (core.jobs, core.scan_jobs) for j in pool.values()):
        time.sleep(0.1)
    for attempt in range(5):
        try:
            with database.connect() as conn:
                tables = [t for t in backup._tables(conn) if t != "app_state"]
                conn.execute("TRUNCATE " + ", ".join(f'"{t}"' for t in tables) + " RESTART IDENTITY CASCADE")
                # dil karar geçmişi (4.4.9) app_state'te: kayıtlar silinince anlamsız, sonraki teste sızmasın
                conn.execute("DELETE FROM app_state WHERE key = 'lang_batches' OR key LIKE 'lang_batch:%%'")
            break
        except psycopg.errors.DeadlockDetected:
            time.sleep(0.5)
    database._suggest_cache = None
    # 4.4.31 önbellek imzası table_writes'ın numaralarından: tablo boşaltılınca numaralar sıfırlanır ve önceki testin
    # süzgeç sayımı aynı imzayla güncel görünebilirdi (uygulamada geri yükleme table_writes'ı korur)
    database._facets_cache = None
    database._fts_cache = None
    database._total_cache.clear()
    for pool in (core.jobs, core.scan_jobs):
        pool.clear()
    return database


@pytest.fixture()
def wait():
    """Koşul gerçekleşene kadar bekler (en fazla timeout sn)."""
    def _wait(cond, timeout=60, step=0.2):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            value = cond()
            if value:
                return value
            time.sleep(step)
        raise AssertionError("Beklenen durum oluşmadı")
    return _wait
