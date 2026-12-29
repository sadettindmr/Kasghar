"""
Kasghar: literatür araması, BibTeX ve kayıt yönetimi web uygulaması.

Sayfalar:
  /           Literatür taraması (açılış ekranı)
  /library    Kütüphane: kayıt listesi, filtreler, ayrıntı, dışa / içe aktarma
  /research   Araştırmalar (sihirbaz); /language, /duplicates ve /relations araştırma adımlarından açılır
  /citations  Atıf ağı
  /analysis   Analiz
  /admin      Ayarlar, aramalar, yedekleme, bakım; /logs günlük

Bu dosya uygulamayı kurar (açılış bakımı, yarım kalan işlerin sürdürülmesi, sayfalar); ortak altyapı
core.py'de, API uç noktaları konularına göre api_*.py modüllerindedir (her biri bir APIRouter).
"""

from __future__ import annotations

import json
import shutil
import threading
import time
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

import api_admin
import api_ai
import core
import api_analysis
import api_citations
import api_duplicates
import api_fulltext
import api_import
import api_multi
import api_records
import api_search
import api_research
import api_active
import api_dual
import api_catchup
import api_research_refresh
import api_merge_history
import api_charms
import api_probast
import api_refpool
import api_reffiles
import api_refscores
import api_writing
import api_cite_check
import api_checklist
import api_probast_ai
import api_research_ai
import api_topic_sim
import api_ai_judge
import api_languages
import api_library_ai
import api_search_index
import api_security
import security
import catalog
from api_fulltext import _start_enrich_job, _start_fetch_job
from core import (
    _start_search_job, _start_task, DERIVE_VERSION, enrich_jobs, fetch_jobs, jobs, load_type_overrides,
    RESULT_DIR, SearchRequest, schedule_auto_resume, SHUTTING_DOWN, STARTUP_DONE, STATIC_DIR, TASKS,
)
from db import DatabaseUnavailable, db
from fulltext import fulltext_store
from sources import SOURCES
from version import __version__


def rebuild_record(source_id: str, raw: dict, language: str | None):
    if source_id not in SOURCES:
        return None
    return catalog.derive(source_id, raw, language=language)


def maintain_records():
    """Arka plan bakımı:
    - türetilmiş alan kuralları değiştiyse (DERIVE_VERSION) tüm kayıtları ham veriden
      yeniden üretir (başlık biçimi, kimlikler, eserlere bağlama),
    - aynı kimlikli kayıtları aynı esere toplar,
    - dili belirlenmemiş kayıtların dilini, parmak izi olmayan aramaların parmak izini
      hesaplar."""
    for _ in range(10):  # veritabanı henüz hazır değilse birkaç kez dene
        try:
            load_type_overrides()
            if db.get_state("derive_version") != DERIVE_VERSION:
                n = _rebuild_all()
                db.set_state("derive_version", DERIVE_VERSION)
                print(f"Kayıtlar yeniden üretildi: {n}", flush=True)
            if (merged := db.reconcile_works()):
                print(f"Birleştirilen eser: {merged}", flush=True)
            db.backfill_languages()
            db.backfill_search_fingerprints(catalog.search_fingerprint)
            return
        except DatabaseUnavailable:
            time.sleep(3)
        except Exception as e:  # uygulamayı durdurmasın
            print(f"Kayıt bakımı başarısız: {e}", flush=True)
            if core.MAINTENANCE:
                core.MAINTENANCE_FINAL[:] = ["error", f"Kayıt bakımı durdu: {e}. Uygulama yeniden başlatılınca kaldığı yerden sürer."]
                core.MAINTENANCE.clear()
            return


def _rebuild_all() -> int:
    """Tüm kayıtları ham veriden yeniden üretir (DERIVE_VERSION değişti). Kaldığı yer app_state derive_progress'te
    (sürüm, son kayıt no, işlenen): uygulama yeniden başlatılınca baştan değil oradan sürer. İlerleme arka plan
    işleri listesinde (Hakkında penceresi, sayfaların üstündeki şerit) görünür."""
    try:
        saved = json.loads(db.get_state("derive_progress") or "{}")
    except ValueError:
        saved = {}
    if saved.get("version") != DERIVE_VERSION:
        saved = {"version": DERIVE_VERSION, "last": 0, "done": 0}
    with db.connect() as conn:
        c = conn.execute("SELECT count(*) AS total, count(*) FILTER (WHERE id <= %s) AS before FROM records",
                         (saved["last"],)).fetchone()
    t0 = time.time()
    core.MAINTENANCE.update({"kind": "maintenance", "id": "maintenance", "label": "Kayıtların yeniden üretilmesi",
                             "detail": "yayın türü kuralları değişti", "stage": None, "link": None,
                             "done": c["before"], "total": c["total"], "start_done": c["before"], "started": t0})

    def progress(last, done):
        cur = c["before"] + done
        core.MAINTENANCE["done"] = min(cur, c["total"])
        db.set_state("derive_progress", json.dumps({"version": DERIVE_VERSION, "last": last, "done": cur}))

    try:
        n = db.rebuild_records(rebuild_record, after=saved["last"], progress=progress)
    finally:
        core.MAINTENANCE.clear()
    core.MAINTENANCE_FINAL[:] = ["done", f"{c['before'] + n} kayıt yeniden üretildi."]
    return c["before"] + n


def resume_interrupted_jobs():
    """Uygulama kapanırken "running" kalan işleri (çökme, yeniden başlatma) kaldıkları yerden
    sürdürür. Bağlantı hatasıyla "interrupted" olanlar kullanıcının "Devam et" demesini bekler."""
    try:
        _resume_interrupted_jobs()
    finally:  # bundan sonra bellekte karşılığı olmayan "running" iş yarım kalmış sayılır (Sürdür düğmesi)
        STARTUP_DONE.set()
    try:  # yeniden indirme için sırada bekleyen tarama (sürdürülen tarama yoksa hemen başlar)
        api_multi.start_queued()
    except Exception as e:
        print(f"Sıradaki literatür taraması başlatılamadı: {e}", flush=True)


def _wait_for_database(limit: float = 900) -> bool:
    """Veritabanı hazır olana kadar bekler. Docker yeniden başlatınca (Mac uykusu, Docker Desktop güncellemesi)
    uygulama veritabanını beklemeden açılır; PostgreSQL düzgün kapatılmadıysa kurtarma dakikalar sürebilir."""
    # monotonic: bilgisayar uykudan uyanınca duvar saati ileri sıçrar, süre beklenmeden dolardı
    end, said = time.monotonic() + limit, False
    while True:
        try:
            db.jobs_in_state(("running",), "none")
            return True
        except DatabaseUnavailable as e:
            if time.monotonic() > end:
                print(f"Yarım kalan işler sürdürülemedi: veritabanı {int(limit)} sn içinde açılmadı ({e}).", flush=True)
                return False
            if not said:
                print("Veritabanı henüz hazır değil; yarım kalan işler için bekleniyor…", flush=True)
                said = True
            time.sleep(3)


def _dedupe_tasks(rows: list[dict]) -> list[dict]:
    """Aynı görevin (tür + parametreler) birden çok "running" satırı varsa yalnızca en son güncelleneni
    sürdürülür; diğerleri iptal edilir (ör. literatür taraması sürdürülünce eski görev satırı kalmışsa)."""
    keep, seen = [], set()
    for row in rows:  # updated_at azalan sırada
        if row["kind"].startswith("task:"):
            key = (row["kind"], json.dumps((row["params"] or {}).get("params") or {}, sort_keys=True))
            if key in seen:
                try:
                    db.save_job(row["id"], row["kind"], row["params"], "cancelled", row["progress"] or {},
                                "Aynı görevin daha yeni bir kopyası sürdürüldü.")
                except Exception:
                    pass
                continue
            seen.add(key)
        keep.append(row)
    return keep


NO_AUTO_RESUME = {"ai_judge", "ai_screen", "charms", "ref_match", "writing", "cite_check", "rob_ai", "library_ai"}   # yapay zekâ görevleri (yerel model) açılışta sürdürülmez


def _resume_interrupted_jobs():
    if not _wait_for_database():
        return
    try:   # 3.1.4: önceki süreçten kalan sahipsiz sorgular yenileriyle birlikte belleği doldurmasın
        n = db.terminate_orphans()
        if n:
            print(f"Önceki uygulama sürecinden kalan {n} veritabanı bağlantısı kapatıldı.", flush=True)
    except Exception as e:
        print(f"Önceki sürecin bağlantıları kapatılamadı: {e}", flush=True)
    rows = []
    for _ in range(10):
        try:
            rows = _dedupe_tasks(db.jobs_in_state(("running",)))
            break
        except DatabaseUnavailable:
            time.sleep(3)
    else:
        return
    try:  # kaynağın bildirdiği ana planlı yeniden denemeler (yeniden başlatmada bellekteki zamanlayıcı kaybolur)
        for row in db.jobs_in_state(("interrupted",), "search_db"):
            pr = row["progress"] or {}
            if pr.get("retry_at") and not pr.get("limited"):
                schedule_auto_resume(row["id"], pr["retry_at"])
    except DatabaseUnavailable:
        pass
    rows.sort(key=lambda r: r["kind"].startswith("task:"))  # görevler, bekledikleri arama işlerinden sonra
    for row in rows:
        try:
            if row["kind"][5:] in NO_AUTO_RESUME:
                # yerel yapay zekâ modeli bilgisayar açılır açılmaz yüklenmesin (16 GB'lık Mac'te bellek dolup
                # bilgisayar yeniden başlayabiliyordu): görev "yarıda kaldı" olur, kullanıcı “Kaldığı yerden devam et”
                db.save_job(row["id"], row["kind"], row["params"], "interrupted", row["progress"] or {},
                            "Uygulama yeniden başladı; yapay zekâ görevi kendiliğinden sürdürülmez. "
                            "“Kaldığı yerden devam et” ile sürdürün.")
                print(f"Yapay zekâ görevi kendiliğinden sürdürülmedi: {row['kind']} {row['id']}", flush=True)
                continue
            if row["kind"].startswith("task:") and row["kind"][5:] in TASKS:
                saved = row["params"] or {}
                _start_task(row["kind"][5:], saved.get("params") or {}, saved.get("detail"), single=False,
                            log=saved.get("log", False), job_id=row["id"], state=(row["progress"] or {}).get("state"))
                print(f"Yarım kalan görev sürdürülüyor: {row['kind']} {row['id']}", flush=True)
            elif row["kind"] == "search_db":
                _start_search_job(SearchRequest(**row["params"]), row["id"], row["progress"])
                print(f"Yarım kalan arama işi sürdürülüyor: {row['id']}", flush=True)
            elif row["kind"] == "fulltext" and not any(j.state == "running" for j in fetch_jobs.values()):
                _start_fetch_job(row["params"], row["id"], row["progress"])
                print(f"Yarım kalan tam metin işi sürdürülüyor: {row['id']}", flush=True)
            elif row["kind"] == "enrich" and not any(j.state == "running" for j in enrich_jobs.values()):
                _start_enrich_job(row["params"], row["id"], row["progress"])
                print(f"Yarım kalan metadata tamamlama işi sürdürülüyor: {row['id']}", flush=True)
        except Exception as e:
            print(f"İş sürdürülemedi ({row['id']}): {e}", flush=True)
            try:
                db.save_job(row["id"], row["kind"], row["params"], "interrupted", row["progress"], str(e))
            except Exception:
                pass


def _warm_facets():
    """Sık açılan sayfaların önbellekli sayımlarını açılışta önceden hesaplar (ilk ziyaret beklemesin): Kütüphane
    filtre sayımları ve genel sayım, mükerrer kayıt özeti (menüdeki öneri sayısı; 1 milyon kayıtta ~15 sn)."""
    time.sleep(5)
    for label, fn in (("Filtre sayımları", db.facets), ("Genel sayım", db.status),
                      ("Mükerrer kayıt özeti", db.duplicate_counts)):
        try:
            fn()
        except Exception as e:
            print(f"{label} önceden hesaplanamadı: {e}", flush=True)


def _lang_indexes():
    """Kaynak dili kısmi dizinleri (3.1.8; db.ensure_lang_indexes) arka planda; açılışı bekletmez."""
    try:
        db.ensure_lang_indexes()
    except Exception as e:
        print(f"Kaynak dili dizinleri kurulamadı: {e}", flush=True)


def _preprint_relabel():
    """4.1.12 bir kez: yalnızca ön baskısı olan eserlerin ön eleme nedeni (api_research.relabel_preprint_reasons)."""
    try:
        api_research.relabel_preprint_reasons()
    except Exception as e:
        print(f"Ön baskı nedenleri düzeltilemedi: {e}", flush=True)


@asynccontextmanager
async def lifespan(_app):
    if db.configured:
        threading.Thread(target=maintain_records, daemon=True).start()
        threading.Thread(target=resume_interrupted_jobs, daemon=True).start()
        threading.Thread(target=_warm_facets, daemon=True).start()
        threading.Thread(target=_lang_indexes, daemon=True).start()
        threading.Thread(target=_preprint_relabel, daemon=True).start()
        api_search_index.start_refresher(SHUTTING_DOWN)
    try:
        fulltext_store.ensure_layout()
    except OSError as e:
        print(f"Tam metin deposu hazırlanamadı: {e}", flush=True)
    try:
        api_security.reset_from_env()
    except Exception as e:
        print(f"Erişim parolası sıfırlanamadı: {e}", flush=True)
    yield
    SHUTTING_DOWN.set()  # kesilen işler açılışta kaldığı yerden sürsün (durduruldu sayılmasın)
    for job in jobs.values():
        job.cancel()
    shutil.rmtree(RESULT_DIR, ignore_errors=True)


app = FastAPI(title="Kasghar", version=__version__, lifespan=lifespan)
# Sıra önemlidir: sabit yollar (ör. /api/jobs/active) değişkenli yollardan (/api/jobs/{job_id}) önce
for _module in (api_security, api_search, api_records, api_admin, api_import, api_fulltext, api_duplicates, api_citations, api_multi,
                api_analysis, api_dual, api_research, api_research_refresh, api_merge_history, api_active, api_catchup, api_charms, api_probast_ai, api_probast, api_refpool, api_reffiles, api_refscores, api_cite_check, api_checklist, api_writing, api_research_ai, api_topic_sim, api_ai_judge, api_languages, api_library_ai, api_search_index, api_ai):
    app.include_router(_module.router)


@app.middleware("http")
async def no_stale_pages(request, call_next):
    """Sayfalar ve betikler her açılışta sunucuya sorulur (ETag ile; değişmediyse 304): güncellemeden
    sonra tarayıcının eski arayüzü önbellekten göstermesini önler."""
    response = await call_next(request)
    if not request.url.path.startswith("/api/"):
        response.headers.setdefault("Cache-Control", "no-cache")
    return response


def _deny(request, status: int, text: str):
    if request.url.path.startswith("/api/") or "text/html" not in (request.headers.get("accept") or ""):
        return JSONResponse({"detail": text}, status, headers=security.HEADERS)
    page = (f'<!doctype html><html lang="tr"><meta charset="utf-8"><title>Erişim yok · Kasghar</title>'
            f'<body style="font-family:system-ui,sans-serif;max-width:640px;margin:10vh auto;padding:0 20px;'
            f'line-height:1.55"><h1>Erişim yok</h1><p>{text}</p></body></html>')
    return HTMLResponse(page, status, headers={**security.HEADERS, "Content-Security-Policy": security.CSP})


@app.middleware("http")
async def security_guard(request, call_next):
    """4.5.3 erişim güvenliği (security.py): Host denetimi, siteler arası yazan istek, isteğe bağlı parola; yanıtlara
    güvenlik başlıkları. En dıştaki ara katman (en son tanımlanan) olduğu için her istek önce buradan geçer."""
    h = request.headers
    internal = h.get(security.INTERNAL_HEADER) == security.INTERNAL_TOKEN
    if not internal and not security.host_ok(h.get("host")):
        return _deny(request, 403, "Kasghar yalnızca kurulduğu bilgisayardan açılır: tarayıcıda http://localhost:8787 "
                                   "adresini kullanın. Başka bir adla (ör. yerel ağdan) açmak için kapsayıcıyı "
                                   "KASGHAR_ALLOWED_HOSTS ortam değişkeniyle başlatın ve bir erişim parolası ayarlayın.")
    if security.cross_site(request.method, h, h.get("host")):
        return _deny(request, 403, "Başka bir siteden gelen istek reddedildi (siteler arası istek sahteciliği koruması).")
    path = request.url.path
    if (not internal and security.needs_login(path) and api_security.guard.enabled()
            and not api_security.guard.session_ok(request.cookies.get(security.COOKIE))):
        if path.startswith("/api/") or request.method != "GET":
            return JSONResponse({"detail": "Oturum açın: Kasghar parolayla korunuyor."}, 401, headers=security.HEADERS)
        return RedirectResponse(security.login_redirect(path, request.url.query), 303, headers=security.HEADERS)
    response = await call_next(request)
    for k, v in security.HEADERS.items():
        response.headers.setdefault(k, v)
    if response.headers.get("content-type", "").startswith("text/html"):
        response.headers.setdefault("Content-Security-Policy", security.CSP)
    return response


# --------------------------------------------------------------------------- #
# Sayfalar
# --------------------------------------------------------------------------- #
@app.get("/login", include_in_schema=False)
def login_page():
    """4.5.3 giriş (yalnızca erişim parolası ayarlıysa gerekir)."""
    return FileResponse(STATIC_DIR / "login.html")


@app.get("/", include_in_schema=False)
def multi_page():
    """Açılış ekranı: Literatür taraması."""
    return FileResponse(STATIC_DIR / "multi.html")


@app.get("/library", include_in_schema=False)
def library_page():
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/language", include_in_schema=False)
def language_page():
    """Dil tespiti raporu ve elle düzeltme (araştırmanın Dil tespiti adımından)."""
    return FileResponse(STATIC_DIR / "language.html")


@app.get("/relations", include_in_schema=False)
def relations_page():
    return FileResponse(STATIC_DIR / "relations.html")


@app.get("/help", include_in_schema=False)
def help_page():
    return FileResponse(STATIC_DIR / "help.html")


@app.get("/analysis", include_in_schema=False)
def analysis_page():
    return FileResponse(STATIC_DIR / "analysis.html")


@app.get("/research", include_in_schema=False)
def research_page():
    return FileResponse(STATIC_DIR / "research.html")


@app.get("/citations", include_in_schema=False)
def citations_page():
    return FileResponse(STATIC_DIR / "citations.html")


@app.get("/logs", include_in_schema=False)
def logs_page():
    return FileResponse(STATIC_DIR / "logs.html")


@app.get("/admin", include_in_schema=False)
def admin_page():
    return FileResponse(STATIC_DIR / "admin.html")


@app.get("/duplicates", include_in_schema=False)
def duplicates_page():
    return FileResponse(STATIC_DIR / "duplicates.html")


app.mount("/", StaticFiles(directory=STATIC_DIR, html=True), name="static")
