"""4.5.4 Kütüphane arama dizini: bütün eserlerin aranabilir metni (work_search; textsearch.py, araştırmaların anahtar
kelime taramasıyla aynı tablo ve sürüm). Hazırsa Kütüphane'de özet ve anahtar kelime terimleri (abstract:, keyword:)
JSONB meta'da düz metinle değil dizinden aranır (query.FTS). İlk kurulum Admin > Bakım > Tablo bakımı'ndan; sonra
kayıtlar değiştikçe arka planda kendiliğinden güncellenir (REFRESH_EVERY). Türetilmiş veri, yedeğe girmez."""

from __future__ import annotations

import datetime
import json
import threading
import time

from fastapi import APIRouter

import textsearch
from core import _db_call, _start_task, DERIVE_VERSION, scan_jobs, task
from db import db

router = APIRouter()

KIND = "library_index"
ALL_WORKS = "w AS (SELECT id AS work_id FROM works)"
BATCH = 1000            # eser (api_research.INDEX_BATCH ile aynı)
REFRESH_EVERY = 600     # sn: kayıt / eser / düzeltme yazıldıysa dizin bu aralıkla güncellenir
WATCH = ("records", "works", "record_edits")
VERSION = f"{textsearch.VERSION}.{DERIVE_VERSION}"
db.fts_version = VERSION


def _state() -> dict | None:
    raw = db.get_state(db.LIBRARY_INDEX)
    return json.loads(raw) if raw else None


def _running():
    return next((j for j in scan_jobs.values() if j.kind == KIND and j.state == "running"), None)


def _sig() -> list:
    with db.connect() as conn:
        return [list(x) for x in db.writes_sig(conn, WATCH)]


@router.get("/api/library/search-index")
def search_index_status():
    def run():
        st = _state()
        with db.connect() as conn:
            size = conn.execute("SELECT pg_total_relation_size('work_search') AS b").fetchone()["b"]
            works = conn.execute("SELECT reltuples::bigint AS n FROM pg_class WHERE relname = 'works'").fetchone()["n"]
        return {"state": st, "ready": bool(st and st.get("version") == VERSION), "bytes": size,
                "works_estimate": max(0, works or 0)}
    t = _running()
    return {**_db_call(run), "task": t.snapshot() if t else None}


@router.post("/api/library/search-index")
def search_index_run():
    return {"task": _start_task(KIND, {"reason": "elle"}, detail="Kütüphane arama dizini", log=True)}


@task(KIND)
def _task_library_index(params, progress, cancelled, state):
    """Eksik / eskimiş eserleri dizine alır (idempotent; yarıda kalırsa kalanlardan sürer). Bitince durum yazılır:
    at = işin başladığı an (ondan sonra eklenen kayıtlar dizin güncellenene kadar düz metinle aranır)."""
    from concurrent.futures import ThreadPoolExecutor, as_completed
    t0, started = time.time(), datetime.datetime.now(datetime.timezone.utc)
    sig = _sig()
    progress("Dizine alınacak eserler belirleniyor", 0, 0)
    with db.connect() as conn:
        db.apply_tuning(conn)
        ids = textsearch.stale_ids(conn, ALL_WORKS, (), VERSION)
    total, done = len(ids), 0
    batches = [ids[i:i + BATCH] for i in range(0, total, BATCH)]

    def one(batch):
        with db.connect() as conn:
            textsearch.index_batch(conn, batch, VERSION)
        return len(batch)

    with ThreadPoolExecutor(max(1, min(4, db.dup_workers()))) as ex:
        futs = [ex.submit(one, b) for b in batches]
        for f in as_completed(futs):
            done += f.result()
            progress("Eserler dizine alınıyor", done, total)
            if cancelled():
                for x in futs:
                    x.cancel()
                break
    textsearch.clear_cache()
    if cancelled():
        return {"cancelled": True, "summary": f"Durduruldu: {done} / {total} eser dizine alındı.", "indexed": done,
                "total": total, "duration_s": round(time.time() - t0, 1)}
    with db.connect() as conn:
        n = conn.execute("SELECT count(*) AS n FROM work_search").fetchone()["n"]
        db.set_state_conn(conn, db.LIBRARY_INDEX, json.dumps(
            {"version": VERSION, "at": started.isoformat(), "works": n, "updated": done, "sig": sig,
             "duration_s": round(time.time() - t0, 1)}))
    db._fts_cache = None
    return {"summary": f"Kütüphane arama dizini güncel: {total} eser dizine alındı / yenilendi ({n} eser dizinde).",
            "indexed": done, "total": total, "works": n, "duration_s": round(time.time() - t0, 1)}


def refresh_if_changed() -> bool:
    """Dizin kurulmuşsa ve izlenen tablolara son güncellemeden beri yazıldıysa güncellemeyi başlatır."""
    st = _state()
    if not st or _running():
        return False
    if st.get("version") == VERSION and st.get("sig") == _sig():
        return False
    _start_task(KIND, {"reason": "kendiliğinden"}, detail="Kütüphane arama dizini")
    return True


def _refresher(stop: threading.Event) -> None:
    while not stop.wait(REFRESH_EVERY):
        try:
            refresh_if_changed()
        except Exception as e:   # veritabanı geçici olarak yoksa sonraki turda
            print(f"Kütüphane arama dizini güncellenemedi: {e}", flush=True)


def start_refresher(stop: threading.Event) -> None:
    threading.Thread(target=_refresher, args=(stop,), daemon=True).start()
