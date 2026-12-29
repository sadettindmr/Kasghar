"""Tam metinler: açık erişim indirme, eksik metadata tamamlama, depo durumu, yedek, temizlik ve dosyalar."""

from __future__ import annotations

import csv
import io
import json
import os
import tempfile
import threading
import time
import urllib.parse
import uuid
import zipfile
from pathlib import Path

from typing import Literal

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from starlette.background import BackgroundTask

import catalog
import quality
from core import (
    DATA_DIR, _attach_pdf, _attach_text, _db_call, _fulltext_capacity, _start_task, auto_maintain, enrich_jobs, fetch_jobs,
    log_event,
    MAX_ENRICH_WORKS, MAX_FETCH_WORKS, MAX_SELECT_IDS, prep_guard, save_target, settings_store, start_graph_task, task,
)
from db import DatabaseUnavailable, db, RecordFilter
from enrich import EnrichJob
from enrich import usable as enrich_usable
from exportdir import export_dir
from fulltext import fulltext_store, FulltextError
from fulltext_fetch import FetchJob, persisted_progress
from settings import FULLTEXT
from sources import SOURCES

router = APIRouter()


class FetchRequest(BaseModel):
    """Açık erişim tam metin indirme kapsamı: ids (seçili kayıtlar) ya da filtre alanları;
    hiçbiri yoksa tüm veritabanı."""
    ids: list[int] | None = Field(None, max_length=MAX_SELECT_IDS)
    q: str | None = Field(None, max_length=200)
    search_id: int | None = None
    research_id: int | None = None
    research_included: bool = False
    collection_id: int | None = None
    year_from: int | None = None
    year_to: int | None = None
    types: list[str] = []
    designs: list[str] = []
    languages: list[str] = []
    sources: list[str] = []
    relations: list[str] = []
    tags: list[str] = []
    exclude: list[str] = []          # hariç tutulan ilişki kümeleri
    has_abstract: bool = False
    min_cited: int | None = Field(None, ge=1)
    lang_check: str | None = Field(None, max_length=20)  # dil doğrulaması durumu (db.LANG_CHECKS)
    missing: str | None = Field(None, max_length=20)   # 4.4.14 eksik bilgi (db.MISSING_FILTERS)
    fulltext: bool = False


def _fetch_config() -> dict:
    """Tam metin sağlayıcı ayarları (Ayarlar > Genel > Tam metin)."""
    ft = settings_store.get(FULLTEXT.id)
    providers = ["pmc_bioc"]
    if ft.get("use_europepmc", "on") == "on":
        providers.append("europepmc")
    if ft.get("use_openalex", "on") == "on":
        providers.append("openalex")
    if ft.get("unpaywall_email"):
        providers.append("unpaywall")
    core_key = settings_store.get("core").get("api_key")
    if ft.get("use_core", "on") == "on" and core_key:
        providers.append("core")
    if ft.get("use_semanticscholar", "off") == "on":
        providers.append("semanticscholar")
    return {"providers": providers, "unpaywall_email": ft.get("unpaywall_email"), "core_key": core_key,
            "openalex_key": settings_store.get("openalex").get("api_key"),
            "s2_key": ft.get("semanticscholar_key") or settings_store.get("semanticscholar").get("api_key")}


def _save_fetch_state(job: FetchJob, params: dict) -> None:
    db.save_job(job.id, "fulltext", params, job.state,
                persisted_progress(job))
    if job.state != "running" and not getattr(job, "_logged", False):
        job._logged = True
        snap = job.snapshot()
        log_event("events", "fulltext_" + job.state,
                  f"Açık erişim tam metin indirme {dict(done='bitti', cancelled='durduruldu', error='hata ile bitti').get(job.state, job.state)}: "
                  f"{snap['done']}/{snap['total']} eser, {snap['added']} tam metin eklendi",
                  {"job": job.id, "counts": job.counts}, "info" if job.state == "done" else "warn")


def _start_fetch_job(params: dict, job_id: str | None = None, state: dict | None = None) -> FetchJob:
    f = RecordFilter.from_params({**params, "fulltext": False})  # adaylar zaten tam metni olmayanlar
    works = _db_call(db.fetch_candidates, params.get("ids"), f, MAX_FETCH_WORKS)
    job = FetchJob(job_id or uuid.uuid4().hex, works, _fetch_config(),
                   lambda rid, name, data, origin: _attach_pdf(rid, name, data, origin), _attach_text,
                   save_state=lambda j: _save_fetch_state(j, params), state=state,
                   on_error=lambda w, msg, level: log_event(
                       "download_errors", "fulltext_error", f"{w.get('title') or '(başlıksız)'}: {msg}",
                       {"work_id": w["work_id"], "doi": w.get("doi"), "pmcid": w.get("pmcid")}, level))
    log_event("events", "fulltext_resumed" if state else "fulltext_started",
              f"Açık erişim tam metin indirme {'sürdürüldü' if state else 'başladı'}: {len(works)} eser", {"job": job.id})
    fetch_jobs.clear()
    fetch_jobs[job.id] = job
    job.persist()
    threading.Thread(target=job.run, daemon=True).start()
    return job


@router.post("/api/fulltext/fetch")
def start_fulltext_fetch(req: FetchRequest):
    if any(j.state == "running" for j in fetch_jobs.values()):
        raise HTTPException(429, "Zaten çalışan bir tam metin indirme işi var.")
    return _start_fetch_job(req.model_dump(mode="json")).snapshot()


def _fetch_job(job_id: str) -> FetchJob:
    job = fetch_jobs.get(job_id)
    if not job:
        raise HTTPException(404, "İş bulunamadı (süresi dolmuş olabilir).")
    return job


def _enrich_saver(job_id: str):
    """Kaynaktan gelen kayıtları kaynak başına bir "Eksik metadata tamamlama" aramasına yazar."""
    search_ids: dict[str, int] = {}
    used: set[str] = set()
    lock = threading.Lock()   # gruplar paralel; arama satırı bir kez açılsın, atıf anahtarları çakışmasın

    def save(source_id: str, items: list[dict]) -> int:
        source, new = SOURCES[source_id], 0
        with lock, db.connect() as conn:
            if source_id not in search_ids:
                search_ids[source_id] = db.create_search(conn, source_id, "Eksik metadata tamamlama", None,
                                                         None, None, {"enrich_job": job_id})
            for item in items:
                meta, bibtex, identifiers, keys = catalog.derive(source_id, item, used)
                new += db.save_record(conn, search_ids[source_id], source_id, source.item_id(item),
                                      item, meta, bibtex, identifiers, keys)
            conn.commit()
            for sid in search_ids.values():
                conn.execute("""UPDATE searches SET status = 'done', complete = true, finished_at = now(),
                                saved_count = (SELECT count(*) FROM search_records WHERE search_id = %s)
                                WHERE id = %s""", (sid, sid))
        return new
    return save


NO_ABSTRACT_SOURCES = ("opencitations",)   # özet vermeyen kaynaklar (hafif tamamlamada sorulmaz)


def _mark_enrich(ids: list[int], found=()) -> None:
    """Denenen eserler (24 saat beklenir); hiçbir kaynakta bulunamayanlar ayrıca enrich_none (30 gün beklenir)."""
    db.mark_checked("enrich", ids)
    db.mark_checked("enrich_none", [i for i in ids if i not in found])


def _start_enrich_job(params: dict, job_id: str | None = None, state: dict | None = None) -> EnrichJob:
    f = RecordFilter.from_params(params)
    settings = {sid: settings_store.effective(src) for sid, src in SOURCES.items() if src.searchable or src.settings_fields}
    # 4.1.2 light (araştırmanın i. Hafif tamamlama adımı): yalnızca özeti olmayan eserler; özet vermeyen kaynak sorulmaz
    light = bool(params.get("light"))
    sources = tuple(s for s in enrich_usable(settings) if not (light and s in NO_ABSTRACT_SOURCES))
    works = [dict(w) for w in _db_call(db.enrich_candidates, params.get("ids"), f, MAX_ENRICH_WORKS, sources, light)]
    job_id = job_id or uuid.uuid4().hex

    def save_state(j):
        db.save_job(j.id, "enrich", params, j.state,
                    persisted_progress(j))
        if j.state != "running" and not getattr(j, "_logged", False):
            j._logged = True
            try:
                db.reconcile_works()
            except Exception:
                pass
            snap = j.snapshot()
            if j.state == "done" and not params.get("_in_preprocess"):
                auto_maintain("Eksik metadata tamamlama", snap["added"])
            log_event("events", "enrich_" + j.state,
                      f"Eksik metadata tamamlama {dict(done='bitti', cancelled='durduruldu', error='hata ile bitti').get(j.state, j.state)}: "
                      f"{snap['done']}/{snap['total']} eser, {snap['added']} yeni kaynak kaydı",
                      {"job": j.id, "counts": j.counts, "duration_s": round(snap["elapsed"], 1), "timing": snap.get("timing")},
                      "info" if j.state == "done" else "warn")

    job = EnrichJob(job_id, works, settings, _enrich_saver(job_id), save_state, state,
                    on_error=lambda msg, level: log_event("download_errors", "enrich_error", msg, {"job": job_id}, level),
                    incomplete=lambda ws: db.enrich_incomplete(ws, light), on_batch=_mark_enrich,
                    skip=NO_ABSTRACT_SOURCES if light else ())
    enrich_jobs.clear()
    enrich_jobs[job.id] = job
    job.persist()
    log_event("events", "enrich_resumed" if state else "enrich_started",
              f"Eksik metadata tamamlama {'sürdürüldü' if state else 'başladı'}: {len(works)} eser", {"job": job.id})
    threading.Thread(target=job.run, daemon=True).start()
    return job


@router.post("/api/enrich")
def start_enrich(req: FetchRequest):
    """Kapsam: ids (seçili kayıtlar) ya da filtre alanları; hiçbiri yoksa tüm veritabanı."""
    if any(j.state == "running" for j in enrich_jobs.values()):
        raise HTTPException(429, "Zaten çalışan bir metadata tamamlama işi var.")
    prep_guard("enrich", "Eksik metadata tamamlama")  # ön işlem adımları aynı anda çalışmaz
    return _start_enrich_job(req.model_dump(mode="json")).snapshot()


class IdRequest(FetchRequest):
    steps: list[Literal["idconv", "orcid", "ror", "occount"]] = ["idconv", "orcid", "ror"]   # occount: OpenCitations atıf sayısı


@task("enrich_ids")
def _task_enrich_ids(params, progress, cancelled, state):
    import enrich_ids
    f = RecordFilter.from_params(params)
    return enrich_ids.run(db, params.get("ids"), f, params.get("steps") or [], progress, cancelled, state)


@router.post("/api/enrich-ids")
def start_enrich_ids(req: IdRequest):
    """Kimlik ve kurum bilgilerini tamamlama (PMC ID Converter, ORCID, ROR) ve 4.4.13'ten OpenCitations atıf sayısı;
    kapsam: ids ya da filtre alanları.
    Kalıcı görev: kesilirse kaldığı yerden sürer; Hakkında > arka plan işlerinde görünür."""
    if not req.steps:
        raise HTTPException(422, "En az bir adım seçin.")
    _db_call(db.status)
    return start_graph_task("enrich_ids", req.model_dump(mode="json"), detail="Kimlik ve kurum bilgileri", log=True)


# --- 4.4.14 veri kalitesi raporu (Kütüphane > Araçlar): işaretli / süzülmüş eserler ya da bütün kütüphane ------------
QUALITY_KEY = "quality:library"
QUALITY_CSV = DATA_DIR / "quality" / "kutuphane.csv"


@task("quality_report")
def _task_quality_report(params, progress, cancelled, state):
    """Salt okunur (veri yazmaz): sayılar app_state'e (son rapor), sorunlu eserler CSV dosyasına. Bütün kütüphanede
    (1,3 milyon eser) ~3 dk; kesilirse baştan çalışır."""
    ids, f = params.get("ids"), RecordFilter.from_params(params)
    if ids:
        scope, args = "SELECT work_id FROM records WHERE id = ANY(%s)", (list(ids),)
    else:
        clause, args = db._where(f)
        scope = f"SELECT r.work_id FROM records r {clause}" if clause else None
    QUALITY_CSV.parent.mkdir(parents=True, exist_ok=True)
    tmp = QUALITY_CSV.with_suffix(".part")
    with db.connect() as conn, open(tmp, "w", encoding="utf-8-sig", newline="") as out:
        db.apply_tuning(conn)
        progress("Mükerrer önerileri okunuyor", 0, 0)
        r = quality.compute(conn, scope, args, db.dup_suspect_works(conn), csv_file=out, progress=progress,
                            cancelled=cancelled)
    if r is None:
        tmp.unlink(missing_ok=True)
        return {"cancelled": True, "summary": "Veri kalitesi raporu durduruldu."}
    tmp.replace(QUALITY_CSV)
    report = {**r, "at": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "scope": params.get("scope_label") or "",
              "filter": {k: v for k, v in params.items() if k != "scope_label"}}
    db.set_state(QUALITY_KEY, json.dumps(report))
    return {**report, "summary": quality.summary_text(r)}


class QualityRequest(FetchRequest):
    scope_label: str | None = Field(None, max_length=300)   # arayüzün kapsam açıklaması (son raporda gösterilir)


@router.post("/api/quality")
def start_quality(req: QualityRequest):
    """Veri kalitesi raporu (kalıcı görev; veri yazmaz). Kapsam: ids ya da filtre alanları; hiçbiri yoksa bütün kütüphane."""
    _db_call(db.status)
    return _start_task("quality_report", req.model_dump(mode="json"), detail="Veri kalitesi raporu", log=True)


@router.get("/api/quality")
def last_quality():
    """Son Kütüphane raporu (yoksa report: null) ve satır tanımları."""
    raw = _db_call(db.get_state, QUALITY_KEY)
    report = json.loads(raw) if raw else None
    if report:
        report["csv"] = QUALITY_CSV.exists()
    return {"report": report, "rows": quality.rows_meta()}


@router.get("/api/quality/report.csv")
def quality_csv():
    if not QUALITY_CSV.exists():
        raise HTTPException(404, "Rapor dosyası yok; raporu yeniden hazırlayın.")
    return FileResponse(QUALITY_CSV, media_type="text/csv; charset=utf-8", filename="veri_kalitesi_kutuphane.csv")


@task("lang_detect")
def _task_lang_detect(params, progress, cancelled, state):
    import lang_detect
    f = RecordFilter.from_params(params)
    r = lang_detect.run(db, params.get("ids"), f, progress, cancelled, state)
    if not r.get("cancelled"):   # çok sayıda dil sonucu yazıldıysa tablo bakımı (dizin taramaları hızlı kalsın)
        auto_maintain("Dil tespiti", r.get("records") or 0)
    return r


@router.post("/api/languages/detect")
def start_lang_detect(req: FetchRequest):
    """Dil tespiti ve doğrulaması (yerleşik fastText modeli; ağ isteği yok); kapsam: ids ya da filtre alanları.
    Yalnızca dil tespiti yapılmamış kayıtlar işlenir. Kalıcı görev: kesilirse kaldığı yerden sürer."""
    _db_call(db.status)
    return start_graph_task("lang_detect", req.model_dump(mode="json"), detail="Dil tespiti", log=True)


@router.get("/api/languages/summary")
def lang_summary():
    """Dil doğrulaması durum sayıları ve kullanılan model."""
    import lang
    return {**_db_call(db.lang_summary), "model": lang.model_name()}


@router.get("/api/languages/report")
def lang_report():
    """Ön işlem > Dil tespiti raporu: kaynak dili ile tespit edilen dilin farklı olduğu, tespit edilemeyen,
    düzeltilen (otomatik / elle) eser ve kayıt sayıları."""
    import lang
    return {**_db_call(db.lang_report), "model": lang.model_name()}


def _enrich_job(job_id: str) -> EnrichJob:
    job = enrich_jobs.get(job_id)
    if not job:
        raise HTTPException(404, "İş bulunamadı (süresi dolmuş olabilir).")
    return job


@router.get("/api/enrich/{job_id}")
def enrich_status(job_id: str):
    return _enrich_job(job_id).snapshot()


@router.post("/api/enrich/{job_id}/cancel")
def enrich_cancel(job_id: str):
    job = _enrich_job(job_id)
    job.cancel()
    return job.snapshot()


@router.get("/api/fulltext/fetch/{job_id}")
def fulltext_fetch_status(job_id: str):
    return _fetch_job(job_id).snapshot()


@router.post("/api/fulltext/fetch/{job_id}/cancel")
def fulltext_fetch_cancel(job_id: str):
    job = _fetch_job(job_id)
    job.cancel()
    return job.snapshot()


@router.post("/api/fulltext/backup")
def fulltext_backup():
    """Tam metin deposunun yedeği: tüm dosyalar ve kayıtlarla eşleşmeyi gösteren
    manifest.csv (.zip). Ayara göre tarayıcıya ve/veya kayıt klasörüne."""
    if not fulltext_store.configured:
        raise HTTPException(503, "Tam metin deposu yapılandırılmamış.")
    rows = _db_call(db.fulltext_manifest)
    tmp = tempfile.NamedTemporaryFile(suffix=".zip", delete=False)
    with zipfile.ZipFile(tmp, "w", zipfile.ZIP_STORED) as zf:
        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow(["path", "record_id", "citation_key", "doi", "pmid", "pmcid", "title",
                    "kind", "origin", "license", "original_name", "added"])
        for r in rows:
            w.writerow([r["path"], r["record_id"], r["citation_key"], r["doi"], r["pmid"], r["pmcid"],
                        r["title"], r["kind"], r["origin"], r["license"], r["original_name"],
                        r["created_at"].isoformat()])
            try:
                path = fulltext_store.abspath(r["path"])
            except FulltextError:
                continue
            if path.exists():
                zf.write(path, r["path"])
        zf.writestr("manifest.csv", "\ufeff" + buf.getvalue())
    tmp.close()
    name = time.strftime("kasghar_tam-metin-yedegi_%Y%m%d-%H%M.zip")
    target = save_target()
    headers = {"X-Record-Count": str(len(rows))}
    if target in ("folder", "both"):
        try:
            saved = export_dir.save(name, Path(tmp.name).read_bytes())
        except OSError as e:
            raise HTTPException(500, f"Kayıt klasörüne yazılamadı: {e}")
        if target == "folder":
            os.unlink(tmp.name)
            return {"saved_to": saved, "count": len(rows), "filename": name}
        headers["X-Saved-To"] = urllib.parse.quote(saved)
    return FileResponse(tmp.name, media_type="application/zip", filename=name, headers=headers,
                        background=BackgroundTask(os.unlink, tmp.name))


class CleanupRequest(BaseModel):
    orphans: bool = False   # hiçbir kayda bağlı olmayan dosyaları sil
    missing: bool = False   # dosyası diskte olmayan bağlantıları kaldır


@router.post("/api/fulltext/cleanup")
def fulltext_cleanup(req: CleanupRequest):
    if not fulltext_store.configured:
        raise HTTPException(503, "Tam metin deposu yapılandırılmamış.")
    linked = _db_call(db.fulltext_links)
    removed_files = removed_links = 0
    if req.orphans:
        for p in fulltext_store.orphans(linked):
            try:
                fulltext_store.delete(p)
                removed_files += 1
            except (FulltextError, OSError):
                pass
    if req.missing:
        removed_links = _db_call(db.delete_fulltext_paths, fulltext_store.missing(linked))
    log_event("deleted", "fulltext_cleanup", f"Tam metin deposu temizlendi: {removed_files} bağlantısız dosya, "
              f"{removed_links} kayıp bağlantı silindi", {"files": removed_files, "links": removed_links}, "warn")
    return {"removed_files": removed_files, "removed_links": removed_links}


@router.get("/api/fulltexts/{fulltext_id}/file")
def fulltext_file(fulltext_id: int, download: bool = False):
    row = _db_call(db.get_fulltext, fulltext_id)
    if not row:
        raise HTTPException(404, "Tam metin bulunamadı.")
    try:
        path = fulltext_store.abspath(row["path"])
    except FulltextError as e:
        raise HTTPException(400, str(e))
    if not path.exists():
        raise HTTPException(404, "Dosya depoda bulunamadı.")
    name = row["original_name"] or os.path.basename(row["path"])
    mime = "text/plain; charset=utf-8" if row["kind"] == "txt" else "application/pdf"
    return FileResponse(path, media_type=mime, filename=name,
                        content_disposition_type="attachment" if download else "inline")


@router.delete("/api/fulltexts/{fulltext_id}")
def delete_fulltext(fulltext_id: int):
    row = _db_call(db.delete_fulltext, fulltext_id)
    if not row:
        raise HTTPException(404, "Tam metin bulunamadı.")
    log_event("deleted", "fulltext_deleted", f"Tam metin dosyası silindi: {row['path']}", {"path": row["path"]})
    try:
        fulltext_store.delete(row["path"])
    except FulltextError:
        pass
    return {"ok": True}


# --------------------------------------------------------------------------- #
# Tam metin deposu
# --------------------------------------------------------------------------- #
@router.get("/api/fulltext/status")
def fulltext_status():
    status = fulltext_store.status(_fulltext_capacity())
    try:
        status["db"] = db.fulltext_stats()
    except DatabaseUnavailable as e:
        status["db"] = None
        status["db_message"] = str(e)
    return status


@router.post("/api/fulltext/audit")
def fulltext_audit():
    """Veritabanındaki tam metin bağlantılarını diskteki dosyalarla karşılaştırır."""
    if not fulltext_store.configured:
        raise HTTPException(503, "Tam metin deposu yapılandırılmamış.")
    return fulltext_store.audit(_db_call(db.fulltext_links))
