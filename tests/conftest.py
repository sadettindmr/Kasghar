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
for _key, _sub in (("DATA_DIR", "data"), ("FULLTEXT_DIR", "fulltext"), ("EXPORT_DIR_CONTAINER", "exports"),
                   ("XDG_CACHE_HOME", "cache")):
    os.environ[_key] = os.path.join(_TMP, _sub)
    os.makedirs(os.environ[_key], exist_ok=True)
os.environ.setdefault("DUP_WORKERS", "2")

DB_URL = os.environ.get("DATABASE_URL", "")
if not DB_URL.rstrip("/").endswith("/kasghar_pytest"):  # kullanıcının veritabanına asla bağlanma
    raise SystemExit(f"Testler yalnızca kasghar_pytest veritabanında çalışır (DATABASE_URL={DB_URL!r}).")

sys.path.insert(0, os.environ.get("KASGHAR_APP_DIR", "/app"))
sys.path.insert(0, os.path.dirname(__file__))

import psycopg  # noqa: E402
import pytest  # noqa: E402


def _admin(sql: str) -> None:
    with psycopg.connect(os.environ["KASGHAR_TEST_ADMIN_URL"], autocommit=True) as conn:
        conn.execute(sql)


def pytest_sessionstart(session):
    _admin("DROP DATABASE IF EXISTS kasghar_pytest WITH (FORCE)")
    _admin("CREATE DATABASE kasghar_pytest")


def pytest_sessionfinish(session, exitstatus):
    try:
        import db as dbmod
        if dbmod.db._pool:
            dbmod.db._pool.close()
    except Exception:
        pass
    _admin("DROP DATABASE IF EXISTS kasghar_pytest WITH (FORCE)")


@pytest.fixture(scope="session")
def fake():
    """Sahte arama kaynağını SOURCES'a kaydeder (uygulama içe aktarılmadan önce)."""
    from fake_source import FakeSource
    from sources import SOURCES
    src = FakeSource()
    SOURCES[src.id] = src
    return src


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
    end = time.time() + 60
    while time.time() < end and any(j.state == "running" for pool in (core.jobs, core.scan_jobs) for j in pool.values()):
        time.sleep(0.1)
    for attempt in range(5):
        try:
            with database.connect() as conn:
                tables = [t for t in backup._tables(conn) if t != "app_state"]
                conn.execute("TRUNCATE " + ", ".join(f'"{t}"' for t in tables) + " RESTART IDENTITY CASCADE")
            break
        except psycopg.errors.DeadlockDetected:
            time.sleep(0.5)
    database._suggest_cache = None
    for pool in (core.jobs, core.scan_jobs):
        pool.clear()
    return database


@pytest.fixture()
def wait():
    """Koşul gerçekleşene kadar bekler (en fazla timeout sn)."""
    def _wait(cond, timeout=60, step=0.2):
        end = time.time() + timeout
        while time.time() < end:
            value = cond()
            if value:
                return value
            time.sleep(step)
        raise AssertionError("Beklenen durum oluşmadı")
    return _wait
