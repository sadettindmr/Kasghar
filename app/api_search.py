"""Arama: kaynaklar, sonuç sayısı, indirme işleri, arka plan işleri, arama geçmişi ve kayıtlı aramaları güncelleme."""

from __future__ import annotations

import time

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

import catalog
import trash
from about import about as about_info
from core import (
    _db_call, _resume_search, _start_search_job, _start_task, auto_maintain, enrich_jobs, fetch_jobs, get_job,
    jobs, jobs_lock, log_event, MAX_RUNNING_JOBS, purge_old_jobs, resume_blocked, save_target, scan_jobs,
    SearchRequest, settings_store, task,
)
import core
from db import db
from exportdir import export_dir
from fulltext import fulltext_store
from settings import GENERAL
from sources import SOURCES

router = APIRouter()


# --------------------------------------------------------------------------- #
# Arama
# --------------------------------------------------------------------------- #
@router.get("/api/sources")
def list_sources():
    default = settings_store.get(GENERAL.id).get("default_source")
    return [{**s.describe(settings_store.effective(s)), "default": s.id == default}
            for s in SOURCES.values()]


@router.get("/api/save-target")
def get_save_target():
    """İndirilen dosyaların nereye kaydedileceği ve kayıt klasörünün durumu."""
    return export_dir.status(save_target())


@router.get("/api/about")
def about():
    return about_info()


@router.post("/api/jobs")
def create_job(req: SearchRequest):
    purge_old_jobs()
    if req.target == "db":
        status = db.status()
        if not status["available"]:
            raise HTTPException(503, status["message"])
    with jobs_lock:
        running = sum(j.state == "running" for j in jobs.values())
        if running >= MAX_RUNNING_JOBS:
            raise HTTPException(429, f"Aynı anda en fazla {MAX_RUNNING_JOBS} indirme "
                                     "çalışabilir; birinin bitmesini bekleyin.")
    return _start_search_job(req).snapshot()


@router.get("/api/jobs/active")
def active_jobs():
    """Sayfa açıldığında bağlanılacak işler: süren veya yarım kalan veritabanı işleri ve
    süren tam metin işi."""
    out = [j.snapshot() for j in jobs.values()
           if j.target_kind == "db" and j.state in ("running", "interrupted")]
    ft = next((j.snapshot() for j in fetch_jobs.values() if j.state == "running"), None)
    # Hakkında penceresi ve logo işareti için: süren tüm işler (dosya indirmeleri dahil)
    background = []
    for j in jobs.values():
        if j.state == "running":
            snap = j.snapshot()
            background.append({"kind": "search_" + j.target_kind, "id": j.id, "source": j.source.name,
                               "keywords": j.req.keywords, "done": snap["done"], "total": snap["target"],
                               "elapsed": snap["elapsed"], "eta": snap["eta"]})
    if ft:
        background.append({"kind": "fulltext", "id": ft["id"], "done": ft["done"], "total": ft["total"],
                           "added": ft["added"], "elapsed": ft["elapsed"], "eta": ft["eta"]})
    en = next((j.snapshot() for j in enrich_jobs.values() if j.state == "running"), None)
    if en:
        background.append({"kind": "enrich", "id": en["id"], "done": en["done"], "total": en["total"],
                           "added": en["added"], "elapsed": en["elapsed"], "eta": en["eta"]})
    for j in scan_jobs.values():  # taramalar, içe aktarmalar, toplu bağlama, atıf ağı
        if j.state == "running":
            snap = j.snapshot()
            background.append({k: snap[k] for k in ("kind", "id", "done", "total", "elapsed", "eta",
                                                     "label", "link", "stage", "detail")})
            if j.kind == "multi_search":  # kaynak aramaları literatür taramasının altında alt işlem olarak
                child_ids = set((j.task_state or {}).get("jobs", {}).values())
                kids = [b for b in background if b["id"] in child_ids]
                background[-1]["children"] = kids
                background = [b for b in background if b["id"] not in child_ids]
                if (j.task_state or {}).get("step") == "fetch" and kids:
                    # indirme adımı en yavaş kaynak bitince biter: kalan süre alt işlerin en uzunudur
                    etas = [k["eta"] for k in kids if k.get("eta") is not None]
                    background[-1]["eta"] = max(etas) if etas else None
        if j.state == "running" and j.kind == "research_prep":  # başlattığı metadata işi alt işlem olarak
            # alt adımın durumu "sub_<adım>" altında (ör. sub_abstracts); anahtar adına bağlı kalınmaz
            ts = j.task_state or {}
            child_ids = {v.get("job") for k, v in ts.items() if k.startswith("sub_") and isinstance(v, dict)} - {None}
            entry = next(b for b in background if b["id"] == j.id)
            entry["children"] = [b for b in background if b["id"] in child_ids]
            background = [b for b in background if b["id"] not in child_ids]
    if core.MAINTENANCE:   # açılış bakımı (kayıtların yeniden üretimi)
        m = dict(core.MAINTENANCE)
        el = time.time() - m["started"]
        rate = (m["done"] - m["start_done"]) / el if el > 5 else 0
        background.append({k: m.get(k) for k in ("kind", "id", "label", "detail", "stage", "link", "done", "total")}
                          | {"elapsed": el, "eta": (m["total"] - m["done"]) / rate if rate else None, "maintenance": True})
    # biten iş bildirimi: alt işler de "sürüyor" sayılır (iç içe alınınca bitmiş gibi bildirilmesin)
    flat = background + [{**c, "parent": b["id"]} for b in background for c in b.get("children") or []]
    return {"search": out, "fulltext": ft, "enrich": en, "background": background,
            "finished": _finished_background(flat)}


# Biten arka plan işleri (sayfalarda "… tamamlandı" bildirimi için): son yoklamada sürüp artık
# sürmeyen işler 2 dakika boyunca listelenir.
_bg_running: dict[str, dict] = {}
_bg_finished: list[dict] = []


def _final_state(job_id: str) -> tuple[str, str | None]:
    if job_id == "maintenance":
        return core.MAINTENANCE_FINAL[0], core.MAINTENANCE_FINAL[1]
    for pool in (jobs, scan_jobs, fetch_jobs, enrich_jobs):
        j = pool.get(job_id)
        if j:
            summary = None
            if pool is scan_jobs and isinstance(j.result, dict):
                summary = j.result.get("summary")
            return j.state, summary
    return "done", None


def _finished_background(background: list[dict]) -> list[dict]:
    now = time.time()
    current = {b["id"]: b for b in background}
    for jid, info in list(_bg_running.items()):
        if jid not in current:
            state, summary = _final_state(jid)
            if not (info.get("parent") in current and state == "done"):  # üst iş sürüyor: adım bitişi ayrıca bildirilmez
                _bg_finished.append({**info, "state": state, "summary": summary, "at": now})
            del _bg_running[jid]
    for jid, b in current.items():
        label = b.get("label") or {
            "search_db": f"Arama ({b.get('source')} “{b.get('keywords')}”)",
            "search_file": f".bib indirme ({b.get('source')} “{b.get('keywords')}”)",
            "fulltext": "Açık erişim tam metin indirme", "enrich": "Eksik metadata tamamlama"}.get(b["kind"], b["kind"])
        _bg_running[jid] = {"id": jid, "kind": b["kind"], "label": label, "link": b.get("link"), "parent": b.get("parent")}
    _bg_finished[:] = [f for f in _bg_finished if now - f["at"] < 120]
    return _bg_finished


@router.get("/api/jobs/{job_id}")
def job_status(job_id: str):
    return get_job(job_id).snapshot()


@router.post("/api/jobs/{job_id}/resume")
def resume_job(job_id: str):
    """Yarım kalan veya iptal edilen veritabanı işini kaldığı yerden sürdürür."""
    old = jobs.get(job_id)
    row = None if old else _db_call(db.get_job, job_id)
    if old and (old.target_kind != "db" or old.state == "running"):
        raise HTTPException(409, "Bu iş sürdürülemez (zaten çalışıyor veya dosya işi).")
    if not old and (not row or row["kind"] != "search_db"):
        raise HTTPException(404, "İş bulunamadı (süresi dolmuş olabilir).")
    blocked = resume_blocked(old.retry_at if old else (row["progress"] or {}).get("retry_at"))
    if blocked:
        raise HTTPException(409, blocked)
    return _resume_search(job_id).snapshot()


@router.post("/api/jobs/{job_id}/cancel")
def cancel_job(job_id: str):
    job = get_job(job_id)
    job.cancel()
    return job.snapshot()


@router.get("/api/jobs/{job_id}/download")
def download(job_id: str):
    job = get_job(job_id)
    if job.state != "done" or not job.path.exists():
        raise HTTPException(409, "Dosya henüz hazır değil.")
    return FileResponse(job.path, media_type="application/x-bibtex",
                        filename=job.filename)


# --------------------------------------------------------------------------- #
# Arama geçmişi: silme
# --------------------------------------------------------------------------- #
@router.get("/api/searches/{search_id}/delete-preview")
def search_delete_preview(search_id: int):
    info = _db_call(db.search_delete_preview, search_id)
    if not info:
        raise HTTPException(404, "Arama bulunamadı.")
    return info


@router.delete("/api/searches/{search_id}")
def delete_search(search_id: int, records: bool = True):
    if any(j.state == "running" and getattr(j, "search_id", None) == search_id for j in jobs.values()):
        raise HTTPException(409, "Bu arama hâlâ sürüyor; önce durdurun.")
    result = _db_call(db.delete_search, search_id, records)
    if not result.get("search"):
        raise HTTPException(404, "Arama bulunamadı.")
    files = trash.move_files(fulltext_store, result["trash_id"], result.pop("paths", []))
    auto_maintain("Arama silme", result["records"])
    s = result["search"]
    log_event("deleted" if records else "events", "search_deleted",
              f"Arama silindi: {s['source']} “{s['keywords']}”"
              + (f"; yalnızca bu aramayla gelen {result['records']} kayıt silindi ({result['works']} eser tamamen, "
                 f"{result.get('partial_records', 0)} kayıt başka aramalarla gelen eserlerden)" if records else ""),
              {"search_id": s["id"], "works": result["works"], "records": result["records"],
               "partial_records": result.get("partial_records", 0), "files": files})
    return {**result, "files": files}


# --------------------------------------------------------------------------- #
# Kayıtlı aramaları güncelleme (Araçlar > Kayıtlı aramaları güncelle)
# --------------------------------------------------------------------------- #
@router.get("/api/searches/refreshable")
def refreshable_searches():
    """Yeniden çalıştırılabilecek tamamlanmış aramalar: aynı sorgu ve yıl aralığı için en sonuncusu.
    Artımlı arama destekleyen kaynaklarda yalnızca son çalıştırmadan sonra eklenenler alınır."""
    out, seen = [], set()
    for s in _db_call(db.list_searches):
        src = SOURCES.get(s["source"])
        if not src or not src.searchable or s["status"] != "done" or not s["complete"]:
            continue
        if {"citation_network", "enrich_job"} & set(s.get("options") or {}):  # gerçek arama değil
            continue
        key = (s["source"], catalog.normalize_query(s["keywords"]), s["from_year"], s["to_year"])
        if key in seen:
            continue
        seen.add(key)
        out.append({**{k: s[k] for k in ("id", "source", "keywords", "from_year", "to_year", "record_count", "created_at")},
                    "incremental": src.supports_incremental, "source_name": src.name})
    return out


class RefreshRequest(BaseModel):
    search_ids: list[int] = Field(min_length=1, max_length=200)


@router.post("/api/searches/refresh")
def refresh_searches(req: RefreshRequest):
    """Seçilen aramaları sırayla yeniden çalıştırır (arka plan görevi; her arama ayrı bir indirme işi
    olarak da görünür). Artımlı kaynaklarda since = son çalıştırmanın tarihi."""
    status = db.status()
    if not status["available"]:
        raise HTTPException(503, status["message"])
    rows = {s["id"]: s for s in _db_call(db.list_searches)}
    ids = [i for i in req.search_ids if i in rows]
    if not ids:
        raise HTTPException(404, "Seçilen aramalar bulunamadı.")
    return _start_task("refresh_searches", {"search_ids": ids}, detail=f"{len(ids)} arama")


@task("refresh_searches")
def _task_refresh_searches(params, progress, cancelled, state):
    """state: done (işlenen arama kimlikleri), current (süren arama işi), new, errors. Uygulama yeniden
    başlarsa süren arama işi kendi başına sürdürülür; görev onu bekler, yeniden başlatmaz."""
    rows = {s["id"]: s for s in db.list_searches()}
    targets = [rows[i] for i in params["search_ids"] if i in rows]
    done_ids = state.setdefault("done", [])
    state.setdefault("new", 0)
    errors = state.setdefault("errors", [])
    for i, s in enumerate(targets):
        if s["id"] in done_ids:
            continue
        if cancelled():
            break
        src = SOURCES[s["source"]]
        progress(f"{src.name} “{s['keywords'][:60]}”", i, len(targets))
        job = jobs.get(state.get("current") or "")
        if not job:
            try:
                sreq = SearchRequest(source=s["source"], keywords=s["keywords"], from_year=s["from_year"],
                                     to_year=s["to_year"], options=db.search_options(s["id"]), target="db",
                                     since=(s["created_at"].date() if src.supports_incremental else None))
            except Exception as e:
                errors.append(f"#{s['id']}: {e}")
                done_ids.append(s["id"])
                continue
            job = _start_search_job(sreq)
            state["current"] = job.id
        while job.state == "running":
            if cancelled():
                job.cancel()
            time.sleep(1)
            snap = job.snapshot()
            progress(f"{src.name} “{s['keywords'][:60]}” · {snap['done']}/{snap['target'] or '?'}", i, len(targets))
        snap = job.snapshot()
        if snap["state"] == "done":
            state["new"] += snap["new_records"] or 0
        else:
            errors.append(f"#{s['id']}: {snap['error'] or snap['state']}")
        done_ids.append(s["id"])
        state["current"] = None
    done = len(done_ids) - len(errors)
    log_event("events", "searches_refreshed", f"Kayıtlı aramalar güncellendi: {done}/{len(targets)} arama, {state['new']} yeni kayıt",
              {"searches": params["search_ids"], "new": state["new"], "errors": errors[:10]}, "warn" if errors else "info")
    return {"done": done, "total": len(targets), "new": state["new"], "errors": errors, "cancelled": cancelled(),
            "summary": f"{done} arama güncellendi, {state['new']} yeni kayıt."}
