"""Literatür taraması (birden çok kaynakta eş zamanlı arama, PRISMA / PROSPERO)."""

from __future__ import annotations

import csv
import io
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import Response
from pydantic import BaseModel, Field

import criteria
import pubtypes
import research
from common import SourceError, quick_requests
from core import (
    _db_call, _resume_search, _start_search_job, _start_task, jobs, log_event, scan_jobs, SearchRequest,
    cancel_auto_resume, resume_blocked, run_exclusive, settings_store, SHUTTING_DOWN, stored_job_state, task, UNEXPECTED_ERROR,
)
from db import db
from search_analysis import period as sa_period
from sources import SOURCES
from version import __version__

router = APIRouter()


class MultiCriteria(BaseModel):
    field: Literal["title_abstract", "title", "all"] = "title_abstract"
    language: Literal["", "en"] = ""   # yalnızca İngilizce desteklenir
    types: list[str] = []
    exclude_preprints: bool = False
    exclude_retracted: bool = False      # v2: uygunluk ölçütleri aramada değil, veri ekranında filtre olarak
    require_abstract: bool = False
    open_access: bool = False
    humans: bool = False
    min_citations: int | None = Field(None, ge=1)


class MultiSource(BaseModel):
    id: str
    keywords: str | None = Field(None, max_length=research.QUERY_MAX)  # kaynağa özel sorgu (boşsa ortak sorgu)


# PROSPERO kayıt formunun alan sınırları KELİME sayısıdır (karakter değil). Yeni form (2025 platformu; release
# 2.0.40, Ekim 2026): başlık 5–30, amaçlar 10–200, popülasyon dahil 5–200 / hariç 200, çalışma tasarımı dahil 250 /
# hariç 150, ana sonuçlar 5–250, ek sonuçlar 300 kelime. Yeni formda sınırı bildirilmeyen girişim / karşılaştırma
# için CRD'nin 2025 protokol şablonundaki 200 kelime kullanılır. Arayüz sayacı ve uyarısı bu tablodan beslenir.
PROSPERO_WORDS = {"title": 30, "question": 200, "population": 200, "population_excluded": 200,
                  "intervention": 200, "intervention_excluded": 200, "comparison": 200, "comparison_excluded": 200,
                  "outcome": 250, "outcome_additional": 300, "study_design": 250, "study_design_excluded": 150}


def _chars(field: str) -> int:
    """Karakter tavanı (yalnızca kötüye kullanıma karşı): kelime sınırının çok üstünde, kelime başına 20 karakter."""
    return PROSPERO_WORDS[field] * 20


class ProsperoInfo(BaseModel):
    """PROSPERO protokol bilgileri (arama başlarken anlık görüntüsü saklanır). Alanlar yeni PROSPERO formundaki
    gibi dahil / hariç (Included / Excluded) olarak ayrılır; kelime sınırları PROSPERO_WORDS'te."""
    title: str = Field(min_length=1, max_length=_chars("title"))
    review_type: Literal["systematic", "scoping", "narrative", "prediction"] = "systematic"
    question: str = Field("", max_length=_chars("question"))
    population: str = Field("", max_length=_chars("population"))
    population_excluded: str = Field("", max_length=_chars("population_excluded"))
    intervention: str = Field("", max_length=_chars("intervention"))
    intervention_excluded: str = Field("", max_length=_chars("intervention_excluded"))
    comparison: str = Field("", max_length=_chars("comparison"))
    comparison_excluded: str = Field("", max_length=_chars("comparison_excluded"))
    outcome: str = Field("", max_length=_chars("outcome"))
    outcome_additional: str = Field("", max_length=_chars("outcome_additional"))
    study_design: str = Field("", max_length=_chars("study_design"))
    study_design_excluded: str = Field("", max_length=_chars("study_design_excluded"))
    registration: str = Field("", max_length=60)  # CRD… (kayıt yapıldıysa)


class MultiRequest(BaseModel):
    keywords: str = Field(min_length=1, max_length=research.QUERY_MAX)
    from_year: int | None = Field(None, ge=1000, le=2100)
    to_year: int | None = Field(None, ge=1000, le=2100)
    criteria: MultiCriteria = MultiCriteria()
    sources: list[MultiSource] = Field(min_length=1, max_length=10)
    tag: str | None = Field(None, max_length=80)
    prisma: bool = True                  # PRISMA 2020 / PRISMA-S kaydı: strateji, akış, derleme kaydı
    prospero: ProsperoInfo | None = None  # PROSPERO protokol kaydı
    counts: list[dict[str, Any]] | None = Field(None, max_length=10)  # başlatırken ekrandaki sonuç sayıları (gösterim için)
    research_id: int | None = None       # Araştırmalar > f. Aramalar adımından başlatıldı: tarama araştırmaya bağlanır


def _multi_request(body: dict, src_entry: dict) -> tuple[SearchRequest, dict]:
    """Ortak sorgu ve ölçütlerden kaynağa özgü arama isteği ve ölçüt planı (kaynakta / sonradan / uygulanamaz)."""
    src = SOURCES[src_entry["id"]]
    crit = body.get("criteria") or {}
    eff = settings_store.effective(src)
    opts, native, unsupported = src.multi_options(crit, eff)
    plan = criteria.plan(crit, native, unsupported)
    # Kaydetmeden önce süzme yok: tüm kayıtlar yazılır, "sonradan" ölçütler eşitleme ve mükerrer kayıt
    # taramasından sonra eser düzeyinde uygulanır (_multi_screen)
    req = SearchRequest(source=src.id, keywords=(src_entry.get("keywords") or body["keywords"]).strip(),
                        from_year=body.get("from_year"), to_year=body.get("to_year"), options=opts, target="db")
    return req, plan


def _multi_strategy(body: dict) -> list[dict]:
    """PRISMA-S arama stratejisi: kaynak başına arayüz, gönderilen sorgu, sınırlamalar ve arama zamanı."""
    out, now = [], datetime.now(timezone.utc).isoformat(timespec="seconds")
    crit = body.get("criteria") or {}
    for entry in body["sources"]:
        src = SOURCES[entry["id"]]
        req, plan = _multi_request(body, entry)
        years = (f"{body.get('from_year') or '…'}–{body.get('to_year') or '…'}"
                 if body.get("from_year") or body.get("to_year") else "")
        out.append({"id": src.id, "name": src.name, "interface": f"{src.name} API (Kasghar {__version__})",
                    "query": src.query_preview(req.query()), "keywords": req.keywords, "years": years,
                    "native": [criteria.LABELS.get(k, k) for k in plan["native"]],
                    "post": [criteria.LABELS.get(k, k) for k in plan["post"]],
                    "unsupported": [criteria.LABELS.get(k, k) for k in plan["unsupported"]],
                    "options": req.options, "searched_at": now, "field": crit.get("field")})
    return out


@router.get("/api/multi/sources")
def multi_sources():
    """Literatür taramasında seçilebilecek kaynaklar: kimlik bilgisi eksikse seçilemez (neden ve ayar bağlantısı)."""
    out = []
    for src in SOURCES.values():
        if not src.searchable:
            continue
        ok, why = src.credentials_ready(settings_store.effective(src))
        eff = settings_store.effective(src)
        out.append({"id": src.id, "name": src.name, "abbr": src.abbr, "tagline": src.tagline, "available": ok,
                    "reason": why, "settings": f"/admin#settings/{src.id}", "max_results": src.max_results,
                    # kaynak simgesinin üzerine gelince açılan bilgi penceresi (eski Kütüphane sayfasındaki kaynak açıklaması)
                    "description": src.description, "homepage": src.homepage,
                    "facts": src.facts + ([src.access_note] if src.access_note else []), "notices": src.notices(eff)})
    return {"sources": out, "types": pubtypes.vocabulary(), "groups": [{"key": k, "label": l} for k, l in pubtypes.GROUPS],
            "criteria_labels": criteria.LABELS, "prospero_words": PROSPERO_WORDS}


def _multi_count_one(body: dict, entry: dict) -> dict:
    src = SOURCES.get(entry["id"])
    out = {"id": entry["id"], "name": src.name if src else entry["id"]}
    try:
        ok, why = src.credentials_ready(settings_store.effective(src))
        if not ok:
            raise SourceError(f"Seçilemez: {why}.")
        req, plan = _multi_request(body, entry)
        started = time.monotonic()
        with quick_requests():  # kullanıcı bekliyor: az tekrar, kısa zaman aşımı (uzun beklemeler indirme işinde)
            total, notes = src.count_details(req.query(), settings_store.effective(src))
        out["seconds"] = round(time.monotonic() - started, 1)
        out.update(total=total, target=src.target_of(total, src.cap(None)), max_allowed=src.max_results, notes=notes,
                   plan=plan, query=src.query_preview(req.query()), keywords=req.keywords,
                   quota=[r for r in src.quota(settings_store.effective(src)) if r["label"] != "Tek aramada en fazla kayıt"])
    except (SourceError, ValueError) as e:
        out["error"] = str(e)
    except Exception as e:
        print(f"Sayım hatası ({entry['id']}): {type(e).__name__}: {e}", flush=True)
        out["error"] = UNEXPECTED_ERROR
    return out


@router.post("/api/multi/count")
def multi_count(req: MultiRequest):
    """Seçilen kaynaklarda sonuç sayıları, ölçüt planı, uyarılar ve kotalar (paralel)."""
    body = req.model_dump()
    with ThreadPoolExecutor(max_workers=len(body["sources"])) as pool:
        return {"sources": list(pool.map(lambda e: _multi_count_one(body, e), body["sources"]))}


@router.post("/api/multi/run")
def multi_run(req: MultiRequest):
    """Literatür taramasını başlatır: kaynak başına paralel veritabanı işi, sonra eser eşitleme, mükerrer
    kayıt taraması, ölçütlere göre eleme ve (verildiyse) etiketleme. Kalıcı görevdir; uygulama yeniden
    başlarsa sürer."""
    status = db.status()
    if not status["available"]:
        raise HTTPException(503, status["message"])
    for e in req.sources:
        src = SOURCES.get(e.id)
        if not src or not src.searchable or not src.credentials_ready(settings_store.effective(src))[0]:
            raise HTTPException(400, f"Kaynak seçilemez: {e.id}")
    _multi_guard()
    if req.research_id is not None:
        import api_research
        if not _db_call(api_research.exists, req.research_id):
            raise HTTPException(404, "Araştırma bulunamadı.")
    body = req.model_dump()
    body["tag"] = (body.get("tag") or "").strip() or None
    if req.research_id is not None:
        # araştırmadan başlatıldı: tarama yalnızca kayıtları indirir ve mükerrerleri eşler; eleme, etiket ve
        # PRISMA / PROSPERO kaydı araştırmanın adımlarında tek yerde tutulur
        body.update(tag=None, prisma=False, prospero=None,
                    criteria={"field": (body.get("criteria") or {}).get("field") or "title_abstract"})
    body["strategy"] = _multi_strategy(body)  # PRISMA-S: arama anındaki strateji (sonradan değişmez)
    mid = _db_call(db.multi_create, body["keywords"], body, body["tag"])
    snap = _start_task("multi_search", {"multi_id": mid}, detail=f"#{mid} “{body['keywords'][:60]}”", single=False)
    _db_call(lambda: db.multi_update(mid, task_id=snap["id"]))
    if req.research_id is not None:
        import api_research
        try:
            _db_call(api_research.attach_source, req.research_id, "multi", mid)
        except Exception as e:  # tarama sürer; bağlantı elle de kurulabilir
            log_event("events", "research_link", f"Literatür taraması #{mid} araştırmaya bağlanamadı: {e}",
                      {"research_id": req.research_id}, "warn")
    return {"multi_id": mid, "task": snap}


def _running_multi() -> int | None:
    """Süren literatür taraması (görevi bellekte çalışan); yoksa None."""
    for j in scan_jobs.values():
        if j.kind == "multi_search" and j.state == "running":
            return (j.persist or {}).get("params", {}).get("multi_id")
    return None


def _multi_guard():
    mid = _running_multi()
    if mid:
        raise HTTPException(409, f"Literatür taraması #{mid} sürüyor; bitince yenisi başlatılabilir.")


class MultiResume(BaseModel):
    sources: list[str] | None = None  # sürdürülecek kaynaklar (boş: yarım kalan / hatalı / iptal edilen hepsi)


RESUMABLE = ("interrupted", "error", "cancelled")


def _stored_done(state: str | None, pr: dict) -> int:
    """Bellekte olmayan kaynak işinin kaynaktan aldığı kayıt: bittiyse hedefin tamamı, yarım kaldıysa konumu.
    "written" (aramaya bağlı kayıt) kullanılmaz: yeniden indirmede önceki indirmenin kayıtlarını da içerir."""
    target = pr.get("target") or 0
    if state == "done":
        return target
    pos = pr.get("position") or 0
    return min(pos, target) if target else pos


def _multi_job_states(row: dict) -> dict:
    """Literatür taramasının kaynak işlerinin son durumu (bellekte veya jobs tablosunda)."""
    out = {}
    for sid, jid in (row.get("job_ids") or {}).items():
        j = jobs.get(jid)
        if j:
            s = j.snapshot()
            out[sid] = {"state": s["state"], "error": s.get("error"), "written": s.get("written"), "total": s.get("total"),
                        "done": s.get("done"), "target": s.get("target"), "limited": s.get("limited", False), "retry_at": s.get("retry_at")}
        else:
            rj = db.get_job(jid) or {}
            pr = rj.get("progress") or {}
            state, error = stored_job_state(rj) if rj else (None, None)
            out[sid] = {"state": state, "error": error, "written": pr.get("written"), "total": pr.get("total"),
                        "done": _stored_done(state, pr), "target": pr.get("target"), "limited": pr.get("limited", False), "retry_at": pr.get("retry_at")}
        st = out[sid]
        # kaynak sınırıyla kesildi: iş tamamlandı ama kaynak tüm sonuçları vermedi (ör. Scopus anahtarında cursor yok:
        # yalnızca ilk 5.000); sürdürmek işe yaramaz, ayrıca bildirilir
        st["truncated"] = st["state"] == "done" and bool(st.get("target")) and (st.get("total") or 0) > st["target"]
    return out


def _resumable(states: dict, req: "MultiResume") -> list[str]:
    """Sürdürülecek kaynaklar; kaynak henüz istek kabul etmiyorsa (retry_at) sürdürülmez."""
    pick = [sid for sid, st in states.items() if st.get("state") in RESUMABLE and (not req.sources or sid in req.sources)]
    if not pick:
        raise HTTPException(409, "Sürdürülecek yarım kalan kaynak yok.")
    ready = [sid for sid in pick if not resume_blocked(states[sid].get("retry_at"))]
    if not ready:
        raise HTTPException(409, f"{SOURCES[pick[0]].name}: " + resume_blocked(states[pick[0]].get("retry_at")))
    return ready


@router.post("/api/multi/runs/{multi_id}/resume")
def multi_resume(multi_id: int, req: MultiResume):
    """Yarım kalan (kota, bütçe, hata, iptal) kaynak aramalarını kaldıkları yerden sürdürür; diğer kaynaklar
    yeniden aranmaz. Ardından eşitleme, mükerrer kayıt taraması, eleme, etiketleme ve özet yenilenir."""
    row = _db_call(db.multi_get, multi_id)
    if not row:
        raise HTTPException(404, "Literatür taraması bulunamadı.")
    task = scan_jobs.get(row["task_id"] or "")
    if row["state"] == "running" and task and task.state == "running":
        # arama sürüyor: indirme adımındaysa yarım kalan kaynak tek başına sürdürülür (görev onu bekler)
        if task.task_state.get("step") != "fetch":
            raise HTTPException(409, "Literatür taraması sonraki adımlarda; bitince yarım kalan kaynakları sürdürün.")
        jmap = dict(task.task_state.get("jobs") or row.get("job_ids") or {})
        states = _db_call(_multi_job_states, {"job_ids": jmap})
        pick = _resumable(states, req)
        for sid in pick:
            (task.task_state.get("retry_at") or {}).pop(sid, None)
            _resume_search(jmap[sid]).parent_multi = multi_id
        log_event("events", "multi_search", f"Literatür taraması #{multi_id}: {', '.join(SOURCES[s].name for s in pick)} sürdürüldü",
                  {"multi_id": multi_id, "sources": pick})
        return {"multi_id": multi_id, "task": task.snapshot(), "resumed": pick}
    _multi_guard()
    jmap = dict(row.get("job_ids") or {})
    if not jmap:
        raise HTTPException(409, "Bu aramanın kaynak işleri kayıtlı değil; sürdürülemez.")
    states = _db_call(_multi_job_states, row)
    pick = _resumable(states, req)
    for sid in pick:
        src = SOURCES.get(sid)
        if not src or not src.credentials_ready(settings_store.effective(src))[0]:
            raise HTTPException(400, f"Kaynak sürdürülemez (ayar eksik): {sid}")
    for sid in pick:
        _resume_search(jmap[sid]).parent_multi = multi_id
    old = _db_call(db.get_job, row["task_id"]) if row.get("task_id") else None
    if old and old["state"] == "running":  # eski görev satırı (çalışmıyor) açılışta ikinci kez sürdürülmesin
        db.save_job(old["id"], old["kind"], old["params"], "cancelled", old["progress"] or {}, "Yeni görevle sürdürüldü.")
    db.multi_update(multi_id, state="running", finished_at=None)
    snap = _start_task("multi_search", {"multi_id": multi_id}, detail=f"#{multi_id} “{row['keywords'][:60]}”",
                       single=False, state={"jobs": jmap, "resumed": pick})
    db.multi_update(multi_id, task_id=snap["id"])
    log_event("events", "multi_search", f"Literatür taraması #{multi_id} sürdürüldü: {', '.join(SOURCES[s].name for s in pick)}",
              {"multi_id": multi_id, "sources": pick})
    return {"multi_id": multi_id, "task": snap, "resumed": pick}


class MultiAdd(BaseModel):
    sources: list[str] = Field(min_length=1, max_length=20)


@router.post("/api/multi/runs/{multi_id}/sources")
def multi_add_sources(multi_id: int, req: MultiAdd):
    """taramaya kaynak ekler (aynı sorgu, yıl ve ölçütlerle). Tarama indirme adımındaysa yeni kaynağın işi
    hemen başlar ve görev onu da bekler; tarama bitmişse yalnızca yeni kaynak indirilir, ardından eşitleme, mükerrer
    kayıt taraması, eleme, etiket ve özet yenilenir. PRISMA-S stratejisine eklenme zamanıyla yazılır."""
    row = _db_call(db.multi_get, multi_id)
    if not row:
        raise HTTPException(404, "Literatür taraması bulunamadı.")
    body = dict(row["params"])
    have = {e["id"] for e in body["sources"]}
    new = [sid for sid in dict.fromkeys(req.sources) if sid not in have]
    if not new:
        raise HTTPException(409, "Seçilen kaynaklar bu taramada zaten var.")
    for sid in new:
        src = SOURCES.get(sid)
        if not src or not src.searchable or not src.credentials_ready(settings_store.effective(src))[0]:
            raise HTTPException(400, f"Kaynak seçilemez: {sid}")
    task = scan_jobs.get(row["task_id"] or "")
    live = row["state"] == "running" and task and task.state == "running"
    if live and task.task_state.get("step") != "fetch":
        raise HTTPException(409, "Literatür taraması sonraki adımlarda; bitince kaynak ekleyin.")
    if not live:
        _multi_guard()
    entries = [{"id": sid, "keywords": None} for sid in new]
    body["sources"] = body["sources"] + entries
    body["strategy"] = (body.get("strategy") or []) + _multi_strategy({**body, "sources": entries})
    _db_call(lambda: db.multi_update(multi_id, params=body))
    names = ", ".join(SOURCES[s].name for s in new)
    if live:
        task.task_state["added"] = True   # indirme döngüsü bir sonraki turda yeni işi başlatır
        log_event("events", "multi_search", f"Literatür taraması #{multi_id}: {names} eklendi (indirme sürerken)",
                  {"multi_id": multi_id, "sources": new})
        return {"multi_id": multi_id, "task": task.snapshot(), "added": new}
    jmap = dict(row.get("job_ids") or {})
    old = _db_call(db.get_job, row["task_id"]) if row.get("task_id") else None
    if old and old["state"] == "running":  # eski görev satırı (çalışmıyor) açılışta ikinci kez sürdürülmesin
        db.save_job(old["id"], old["kind"], old["params"], "cancelled", old["progress"] or {}, "Yeni görevle sürdürüldü.")
    db.multi_update(multi_id, state="running", finished_at=None)
    snap = _start_task("multi_search", {"multi_id": multi_id}, detail=f"#{multi_id} “{row['keywords'][:60]}”",
                       single=False, state={"jobs": jmap, "added_sources": new})
    db.multi_update(multi_id, task_id=snap["id"])
    log_event("events", "multi_search", f"Literatür taraması #{multi_id}: {names} eklendi", {"multi_id": multi_id, "sources": new})
    return {"multi_id": multi_id, "task": snap, "added": new}


class MultiRefetch(BaseModel):
    sources: list[str] = Field(min_length=1, max_length=20)


@router.post("/api/multi/runs/{multi_id}/refetch")
def multi_refetch(multi_id: int, req: MultiRefetch):
    """taramadaki kaynakların aramasını baştan yeniden indirir (aynı arama kaydına: var olan kayıtların
    üzerine yazılır, eksikler eklenir, hiçbir kayıt silinmez). Ardından eşitleme, mükerrer kayıt taraması, eleme,
    etiket ve özet yenilenir. Başka bir tarama sürüyorsa istek sıraya alınır ve o bitince kendiliğinden başlar."""
    row = _db_call(db.multi_get, multi_id)
    if not row:
        raise HTTPException(404, "Literatür taraması bulunamadı.")
    if row["state"] == "queued":
        raise HTTPException(409, "Bu tarama yeniden indirme için zaten sırada.")
    task = scan_jobs.get(row["task_id"] or "")
    if row["state"] == "running" and task and task.state == "running":
        raise HTTPException(409, "Literatür taraması sürüyor; bitince yeniden indirin.")
    jmap = dict(row.get("job_ids") or {})
    pick = list(dict.fromkeys(req.sources))
    for sid in pick:
        src = SOURCES.get(sid)
        if sid not in jmap or not src:
            raise HTTPException(400, f"Kaynak bu taramada yok: {sid}")
        if not src.credentials_ready(settings_store.effective(src))[0]:
            raise HTTPException(400, f"Kaynak yeniden indirilemez (ayar eksik): {src.name}")
        if jobs.get(jmap[sid]) and jobs[jmap[sid]].state == "running":
            raise HTTPException(409, f"{src.name} araması sürüyor.")
    body = dict(row["params"])
    body["refetch"] = {"sources": pick, "requested_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                       "prev_state": row["state"]}
    _db_call(lambda: db.multi_update(multi_id, params=body))
    names = ", ".join(SOURCES[s].name for s in pick)
    running = _running_multi()
    if running:
        db.multi_update(multi_id, state="queued")
        log_event("events", "multi_search", f"Literatür taraması #{multi_id}: {names} yeniden indirme sıraya alındı "
                  f"(#{running} bitince başlar)", {"multi_id": multi_id, "sources": pick, "after": running})
        return {"multi_id": multi_id, "queued": True, "after": running, "sources": pick}
    return {"multi_id": multi_id, "queued": False, "task": _start_refetch(multi_id), "sources": pick}


@router.post("/api/multi/runs/{multi_id}/refetch/cancel")
def multi_refetch_cancel(multi_id: int):
    """Sıradaki yeniden indirmeyi geri alır (tarama önceki durumuna döner)."""
    row = _db_call(db.multi_get, multi_id)
    if not row or row["state"] != "queued":
        raise HTTPException(409, "Sırada bekleyen yeniden indirme yok.")
    body = dict(row["params"])
    prev = (body.pop("refetch", None) or {}).get("prev_state") or "done"
    db.multi_update(multi_id, params=body, state=prev)
    log_event("events", "multi_search", f"Literatür taraması #{multi_id}: sıradaki yeniden indirme geri alındı",
              {"multi_id": multi_id})
    return {"multi_id": multi_id, "state": prev}


def _start_refetch(multi_id: int) -> dict:
    """Bekleyen yeniden indirmeyi başlatır: kaynak işleri aynı iş ve arama kimliğiyle baştan (konum 0) çalışır."""
    row = db.multi_get(multi_id)
    body = dict(row["params"])
    pend = body.pop("refetch", None) or {}
    pick = [s for s in pend.get("sources") or [] if s in (row.get("job_ids") or {})]
    jmap = dict(row.get("job_ids") or {})
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    # PRISMA-S: stratejide yeniden indirme zamanı (ilk arama zamanı korunur)
    body["strategy"] = [dict(s, refetched_at=now) if s.get("id") in pick else s for s in body.get("strategy") or []]
    body["refetches"] = (body.get("refetches") or []) + [{"sources": pick, "at": now}]
    db.multi_update(multi_id, params=body)
    for sid in pick:
        old = db.get_job(jmap[sid]) or {}
        pr = old.get("progress") or {}
        if not old or not pr.get("search_id"):
            continue
        cancel_auto_resume(jmap[sid])
        resume = {"search_id": pr["search_id"], "position": 0, "written": 0, "new_records": pr.get("new_records") or 0,
                  "excluded": {}, "source_state": None, "samples": {}}
        _start_search_job(SearchRequest(**old["params"]), jmap[sid], resume).parent_multi = multi_id
    old_task = db.get_job(row["task_id"]) if row.get("task_id") else None
    if old_task and old_task["state"] == "running":
        db.save_job(old_task["id"], old_task["kind"], old_task["params"], "cancelled", old_task["progress"] or {},
                    "Yeni görevle sürdürüldü.")
    db.multi_update(multi_id, state="running", finished_at=None)
    snap = _start_task("multi_search", {"multi_id": multi_id}, detail=f"#{multi_id} “{row['keywords'][:60]}”",
                       single=False, state={"jobs": jmap, "refetched": pick})
    db.multi_update(multi_id, task_id=snap["id"])
    log_event("events", "multi_search", f"Literatür taraması #{multi_id}: {', '.join(SOURCES[s].name for s in pick)} "
              "yeniden indiriliyor", {"multi_id": multi_id, "sources": pick})
    return snap


def start_queued() -> int | None:
    """Sıradaki (queued) en eski taramanın yeniden indirmesini başlatır; tarama sürüyorsa beklenir.
    Tarama görevi bitince ve açılışta (görevler sürdürüldükten sonra) çağrılır."""
    if SHUTTING_DOWN.is_set() or _running_multi():
        return None
    queued = db.multi_queued()
    if not queued:
        return None
    try:
        _start_refetch(queued[0])
    except Exception as e:  # özet korunur: tarama önceki durumuna döner, yeniden indirme elle tekrar istenebilir
        row = db.multi_get(queued[0]) or {}
        body = dict(row.get("params") or {})
        prev = (body.pop("refetch", None) or {}).get("prev_state") or "done"
        db.multi_update(queued[0], params=body, state=prev)
        log_event("events", "multi_search", f"Literatür taraması #{queued[0]}: yeniden indirme başlatılamadı: {e}",
                  {"multi_id": queued[0]}, "error")
        return None
    return queued[0]


MULTI_RETRY_WAITS = (60, 300, 900)  # geçici hatalı kaynak işinin otomatik sürdürülme beklemeleri (sn)


@task("multi_search")
def _task_multi_search(params, progress, cancelled, state):
    try:
        return _multi_search_body(params, progress, cancelled, state)
    except Exception as e:  # adım hatası: arama "hata" olarak kapanır, hangi adımda olduğu saklanır
        try:
            db.multi_update(params["multi_id"], state="error", finished=True,
                            summary={"error": str(e), "failed_step": state.get("step")})
        except Exception:
            pass
        raise
    finally:  # sıradaki yeniden indirme (görev kaydı "çalışıyor"dan çıktıktan sonra başlasın)
        threading.Timer(QUEUE_DELAY, _start_queued_safe).start()


QUEUE_DELAY = 5  # tarama görevi bittikten sonra sıradakinin başlatılma gecikmesi (sn)


def _start_queued_safe():
    try:
        start_queued()
    except Exception as e:
        print(f"Sıradaki literatür taraması başlatılamadı: {e}", flush=True)


def _multi_fetch(mid, body, jmap, state, progress, cancelled) -> dict:
    """1. adım: kaynak başına paralel indirme işleri. Geçici hatayla yarım kalan iş artan beklemelerle
    (1, 5, 15 dk) en fazla üç kez otomatik sürdürülür. Kullanım sınırı, günlük bütçe / kota ya da erişim sınırı
    (limited) dolan kaynak beklenmez: yarım kalır (Sürdür ile sonra devam eder), tarama sonraki adımlara geçer."""
    retries = state.setdefault("retries", {})
    retry_at = state.setdefault("retry_at", {})
    def start_missing(body):
        for entry in body["sources"]:
            if entry["id"] not in jmap:
                jmap[entry["id"]] = _start_search_job(_multi_request(body, entry)[0]).id
            if jobs.get(jmap[entry["id"]]):
                jobs[jmap[entry["id"]]].parent_multi = mid  # Hakkında > arka plan işlerinde alt işlem olarak
    start_missing(body)

    def snapshots():
        out = {}
        for sid, jid in jmap.items():
            j = jobs.get(jid)
            if j:
                out[sid] = j.snapshot()
            else:  # bellekte değil: kalıcı durumundan (bitmiş ya da açılışta sürdürülemeyip yetim kalmış iş)
                rowj = db.get_job(jid) or {}
                pr = rowj.get("progress") or {}
                state, error = stored_job_state(rowj) if rowj else ("done", None)
                out[sid] = {"state": state or "done", "search_id": pr.get("search_id"), "written": pr.get("written", 0),
                            "new_records": pr.get("new_records", 0), "total": pr.get("total", 0), "target": pr.get("target", 0),
                            "done": _stored_done(state or "done", pr), "excluded": pr.get("excluded") or {}, "error": error,
                            "limited": pr.get("limited", False), "retry_at": pr.get("retry_at")}
        return out

    while True:
        if state.pop("added", None):   # indirme sürerken eklenen kaynak (/sources)
            start_missing(db.multi_get(mid)["params"])
        snaps = snapshots()
        db.multi_update(mid, job_ids=jmap,
                        search_ids={k: v.get("search_id") for k, v in snaps.items() if v.get("search_id")})
        pending = [sid for sid, v in snaps.items() if v["state"] == "running"]
        now = time.time()
        if cancelled():
            retry_at.clear()
        for sid, v in snaps.items():
            if cancelled() or v["state"] == "running":
                continue
            if v["state"] == "interrupted" and v.get("retry_at") and not v.get("limited"):
                # kaynak yeniden deneme anını bildirdi (≤ 2 sa): iş o anda kendiliğinden sürdürülür (core.schedule_auto_resume)
                pending.append(sid)
                continue
            if sid in retry_at:
                if now >= retry_at[sid]:
                    del retry_at[sid]
                    _resume_search(jmap[sid]).parent_multi = mid
                pending.append(sid)
                continue
            err = v.get("error") or ""
            # kullanım sınırı / bütçe ve erişim sınırı (ör. Scopus kurum ağı dışında) beklemekle düzelmez
            if (v["state"] == "interrupted" and retries.get(sid, 0) < len(MULTI_RETRY_WAITS) and "kullanım sınırı" not in err
                    and not v.get("limited")):
                retry_at[sid] = now + MULTI_RETRY_WAITS[retries.get(sid, 0)]
                retries[sid] = retries.get(sid, 0) + 1
                pending.append(sid)
        waiting = [f"{SOURCES[s].name}: geçici hata, {max(0, int(retry_at[s] - now)) // 60 + 1} dk içinde yeniden denenecek "
                   f"({retries.get(s)}/{len(MULTI_RETRY_WAITS)})" for s in retry_at]
        waiting += [f"{SOURCES[s].name}: kaynak bekletiyor, {max(0, int(v['retry_at'] - now)) // 60 + 1} dk içinde yeniden denenecek"
                    for s, v in snaps.items() if v["state"] == "interrupted" and v.get("retry_at") and not v.get("limited")]
        progress(" · ".join(waiting) or "Kaynaklardan alınıp veritabanına yazılıyor",
                 sum(v.get("done") or 0 for v in snaps.values()), sum(v.get("target") or 0 for v in snaps.values()))
        if not pending:
            return snaps
        if cancelled():
            for jid in jmap.values():
                cancel_auto_resume(jid)
                if jobs.get(jid):
                    jobs[jid].cancel()
        time.sleep(1)


def _multi_screen(mid, body, plans, info) -> dict[int, str]:
    """Ölçütlere göre eleme (PRISMA: mükerrerler çıkarıldıktan sonra). Eser düzeyinde, eserin tüm
    kayıtlarının birleştirilmiş bilgisiyle; eserin geldiği kaynaklardan biri ölçütü kendi aramasında
    uyguladıysa o ölçüt atlanır. Sonuç {temsilci kayıt: neden}; kullanıcının dahil ettikleri hariç."""
    crit = body.get("criteria") or {}
    if not any(k in criteria.POST_FILTERABLE for k in criteria.active(crit)):
        db.multi_set_exclusions(mid, [])
        return {}
    native = {sid: set(p.get("native") or []) for sid, p in plans.items()}
    rows = []
    for w in info:
        skip = set().union(*(native.get(s, set()) for s in (w["sources"] or [])))
        why = criteria.reject_work(w, crit, skip)
        if why:
            rows.append((w["rep"], why))
    db.multi_set_exclusions(mid, rows)
    return db.multi_excluded_map(mid)


def _multi_search_body(params, progress, cancelled, state):
    mid = params["multi_id"]
    row = db.multi_get(mid)
    body = row["params"]
    jmap = state.setdefault("jobs", {})
    step = lambda name, label, done=0, total=0: (state.__setitem__("step", name), progress(label, done, total))
    state.setdefault("started", time.time())
    plans = {e["id"]: _multi_request(body, e)[1] for e in body["sources"]}
    # 1) Kaynaklardan al ve veritabanına yaz
    step("fetch", "Kaynaklardan alınıp veritabanına yazılıyor")
    snaps = _multi_fetch(mid, body, jmap, state, progress, cancelled)
    # indirme sürerken kaynak eklenmiş olabilir (/sources): parametreler ve planlar yeniden okunur
    row = db.multi_get(mid)
    body = row["params"]
    plans = {e["id"]: _multi_request(body, e)[1] for e in body["sources"]}
    search_ids = {k: v.get("search_id") for k, v in snaps.items() if v.get("search_id")}
    ids = [int(x) for x in search_ids.values()]
    if cancelled():
        db.multi_update(mid, state="cancelled", finished=True, search_ids=search_ids, job_ids=jmap)
        return {"cancelled": True, "multi_id": mid}
    # 2) Eserleri eşitle (aynı kimlikli kayıtlar tek eser)
    step("link", "Eserler eşitleniyor")
    db.reconcile_works()
    # 3) Mükerrer kayıt taraması: yalnızca bu aramayla veritabanına yeni eklenen kayıtlar, tüm veritabanıyla
    step("dedup", "Mükerrer kayıt taraması")
    scope = db.records_of_searches(ids, since=row["created_at"]) if ids else []
    dup = run_exclusive("Literatür taraması: mükerrer kayıt taraması", progress, cancelled,  # ilişki taramasıyla aynı anda değil
                        lambda: db.scan_duplicates(lambda st, d, t: progress(f"Mükerrer kayıt taraması · {st}", d, t), cancelled, scope))
    # 4) Ölçütlere göre eleme (eser düzeyinde; dışlananlar silinmez, işaretlenir)
    step("screen", "Ölçütlere göre eleme")
    info = db.multi_work_info(ids) if ids else []
    excluded = _multi_screen(mid, body, plans, info)
    # 5) Etiketleme: dahil edilenler etiketi, dışlananlar "etiket (dışlanan)" alır
    tagged = 0
    if body.get("tag") and info:
        step("tag", "Etiketleniyor")
        ex_works = {w["work_id"] for w in info if w["rep"] in excluded}
        inc_works = [w["work_id"] for w in info if w["work_id"] not in ex_works]
        tagged = db.tag_works(inc_works, body["tag"])
        db.tag_works(sorted(ex_works), body["tag"], remove=True)
        db.tag_works(sorted(ex_works), excluded_tag(body["tag"]))
    # 6) Özet ve PRISMA / PROSPERO kaydı
    step("summary", "Özet hazırlanıyor")
    stats = db.multi_stats(search_ids)
    merge = db.multi_merge_stats([int(search_ids[e["id"]]) for e in body["sources"] if search_ids.get(e["id"])])
    per = []
    for entry in body["sources"]:
        sid, sn = entry["id"], snaps.get(entry["id"], {})
        st = stats["per_search"].get(sn.get("search_id")) or {}
        per.append({"id": sid, "name": SOURCES[sid].name, "state": sn.get("state"), "error": sn.get("error"),
                    "retries": state.get("retries", {}).get(sid, 0),
                    # yazılan = aramaya bağlı tekil kayıt (sürdürmede tekrar gelenler bir kez)
                    "total": sn.get("total"), "fetched": sn.get("done"), "saved": st.get("records", sn.get("written")),
                    "new": sn.get("new_records"),
                    "excluded": sn.get("excluded") or {}, "works": st.get("works", 0), "only_here": st.get("only_here", 0),
                    "search_id": sn.get("search_id"), "plan": plans.get(sid),
                    "truncated": sn.get("state") == "done" and bool(sn.get("target")) and (sn.get("total") or 0) > sn["target"]})
    summary = _multi_summary(mid, body, per, info, excluded, dup, tagged)
    summary["merge"] = merge_view(merge, search_ids)
    db.multi_update(mid, state="done", finished=True, summary=summary, search_ids=search_ids, job_ids=jmap)
    p = summary["prisma"]
    log_event("events", "multi_search", f"Literatür taraması #{mid} “{body['keywords'][:80]}”: {len(per)} kaynak, "
              f"{p['identified']} kayıt, {p['screened']} eser elemeye", {"multi_id": mid, "prisma": p})
    return {"multi_id": mid, "summary": f"{len(per)} kaynaktan {p['identified']} kayıt, {p['screened']} eser taramaya."}


def merge_view(m: dict, search_ids: dict) -> dict:
    """Birleştirme istatistiklerinde arama kimlikleri kaynak kimliğine çevrilir (rapor ve arayüz için)."""
    by_search = {int(v): k for k, v in search_ids.items() if v}
    return {**{k: m[k] for k in ("records", "unique_works", "within_source", "cross_source")},
            "by_sources": {str(k): n for k, n in (m.get("by_sources") or {}).items()},
            "pairs": [{"a": by_search.get(int(x["a"]), str(x["a"])), "b": by_search.get(int(x["b"]), str(x["b"])), "n": x["n"]}
                      for x in m.get("pairs") or []]}


_merge_cache: dict[tuple, dict] = {}


def run_merge(row: dict) -> dict:
    """Taramanın birleştirme istatistikleri: özette yoksa (3.1.3 öncesi taramalar) o anki kayıtlardan hesaplanır
    (yazılmaz; bellekte saklanır)."""
    s = row.get("summary") or {}
    if s.get("merge"):
        return s["merge"]
    sids = row.get("search_ids") or {}
    key = (row["id"], str(row.get("finished_at")))
    if key not in _merge_cache:
        order = [e["id"] for e in (row.get("params") or {}).get("sources") or [] if sids.get(e["id"])]
        _merge_cache[key] = merge_view(db.multi_merge_stats([int(sids[x]) for x in order]), sids)
    return _merge_cache[key]


INCOMPLETE_SHARE = 0.01   # kaynağın bildirdiği sayıdan küçük sapmalar (sayım / indirme arasındaki değişim) eksik sayılmaz


def incomplete(r: dict) -> list[str]:
    """Geçmiş listesindeki ⚠ işareti: tarama ya da kaynaklarından biri tamamlanmadı (yarım kaldı, hata, durduruldu,
    kaynak sınırıyla kesildi ya da sonuçların %1'inden fazlası alınamadı). Süren / sıradaki taramada boş."""
    if r["state"] in ("running", "queued"):
        return []
    out = []
    if r["state"] != "done":
        out.append({"cancelled": "Tarama durduruldu", "error": "Tarama hatayla bitti",
                    "interrupted": "Tarama yarım kaldı"}.get(r["state"], f"Tarama: {r['state']}"))
    for x in r.get("src_summary") or []:
        name = x.get("name") or x.get("id")
        total, got = x.get("total") or 0, x.get("fetched")
        if x.get("state") in RESUMABLE:
            out.append(f"{name}: {'durduruldu' if x['state'] == 'cancelled' else 'yarım kaldı'}")
        elif x.get("truncated") or (got is not None and total and total - got > max(1, total * INCOMPLETE_SHARE)):
            out.append(f"{name}: {total:,} sonucun {got or 0:,} kaydı alındı".replace(",", "."))
    return out


def excluded_tag(tag: str) -> str:
    return f"{tag} (dışlanan)"


def prisma_source_table(body: dict, search_ids: dict, strategy: list[dict] | None = None) -> dict:
    """2.7.0 PRISMA kaynak tablosu: kaynak başına aranan terim / gönderilen sorgu, arama zamanı (başlangıç ve
    bitiş), kaynaktaki sonuç, veritabanına yazılan, mükerrer elenen ve mükerrer elemesinden sonra kalan (eser ilk
    bulunduğu kaynağa sayılır, kaynaklar taramadaki sırayla; toplam = tekil eser), yalnızca bu kaynakta bulunan."""
    order = [e["id"] for e in body.get("sources") or [] if search_ids.get(e["id"])]
    counts = db.search_dedup_counts([int(search_ids[s]) for s in order])
    strat = {x["id"]: x for x in strategy or body.get("strategy") or []}
    rows = []
    for sid in order:
        c = counts.get(int(search_ids[sid]))
        if not c:
            continue
        st = strat.get(sid) or {}
        saved = c["saved_count"] or 0
        rows.append({"id": sid, "name": SOURCES[sid].name if sid in SOURCES else sid, "keywords": c["keywords"],
                     "query": st.get("query"), "years": sa_period(c["from_year"], c["to_year"]),
                     "started": c["created_at"].isoformat(timespec="seconds") if c["created_at"] else None,
                     "finished": c["finished_at"].isoformat(timespec="seconds") if c["finished_at"] else None,
                     "status": c["status"], "results": c["total_results"], "saved": saved,
                     # yeniden indirilen kaynakta önceki indirmeden kalan (bugünkü sonuçlarda olmayan) en az bu kadar kayıt
                     "extra": max(0, saved - (c["total_results"] or 0)) if st.get("refetched_at") else 0,
                     "works": c["works"], "kept": c["kept"], "duplicates": max(0, saved - c["kept"]),
                     "only_here": c["only_here"]})
    tot = {k: sum(r[k] or 0 for r in rows) for k in ("results", "saved", "kept", "duplicates", "only_here")}
    return {"rows": rows, "total": tot, "order_note": "Kaynaklar taramadaki sırayla değerlendirildi; bir eser ilk "
            "bulunduğu kaynağa sayılır."}


def _multi_summary(mid, body, per, info, excluded, dup, tagged) -> dict:
    """PRISMA 2020 belirleme / ön eleme sayıları; PRISMA veya PROSPERO seçiliyse derleme kaydı (reviews)."""
    identified = sum(p["saved"] or 0 for p in per)
    unique = len(info)
    by_reason: dict[str, int] = {}
    for why in excluded.values():
        by_reason[why] = by_reason.get(why, 0) + 1
    prisma = {"identified": identified, "by_source": {p["name"]: p["saved"] or 0 for p in per},
              "duplicates_removed": max(0, identified - unique), "unique_works": unique,
              "excluded_automation": len(excluded), "excluded_by_reason": by_reason,
              "screened": unique - len(excluded), "duplicate_suggestions": dup.get("pairs")}
    strategy = [dict(s, results=next((p["total"] for p in per if p["id"] == s["id"]), None),
                     retrieved=next((p["saved"] for p in per if p["id"] == s["id"]), None))
                for s in body.get("strategy") or []]
    summary = {"sources": per, "prisma": prisma, "tagged": tagged, "tag": body.get("tag"), "unique_works": unique,
               "strategy": strategy}
    summary["prisma_table"] = prisma_source_table(body, {p["id"]: p.get("search_id") for p in per}, strategy)
    pros = body.get("prospero")
    if body.get("prisma") or pros:
        row = db.multi_get(mid)
        pros = pros or {}
        question = {k: pros.get(k) or "" for k in PROSPERO_WORDS if k != "title"}
        protocol = {"registration": pros.get("registration") or "", "prospero": bool(body.get("prospero")),
                    "snapshot": {"criteria": body.get("criteria"), "years": [body.get("from_year"), body.get("to_year")],
                                 "keywords": body["keywords"], "strategy": strategy, "taken_at": str(row["created_at"])}}
        reps = [w["rep"] for w in info]
        reasons = {r: "Otomasyon: " + criteria.LABELS.get(why, why) for r, why in excluded.items()}
        summary["review_id"] = db.multi_link_review(
            mid, row.get("review_id"), pros.get("title") or f"Literatür taraması #{mid}: {body['keywords'][:200]}",
            pros.get("review_type") or "systematic", question, protocol, sorted({int(p["search_id"]) for p in per if p["search_id"]}),
            reps, reasons)
    return summary


@router.get("/api/multi/runs")
def multi_runs():
    running = _running_multi()
    out = []
    for r in _db_call(db.multi_list):
        r = {**r, "state": r["state"] if r["state"] != "running" or r["id"] == running else "interrupted"}
        r["incomplete"] = incomplete(r)
        r.pop("src_summary", None)
        out.append(r)
    return out


@router.get("/api/multi/runs/{multi_id}")
def multi_run_status(multi_id: int):
    row = _db_call(db.multi_get, multi_id)
    if not row:
        raise HTTPException(404, "Literatür taraması bulunamadı.")
    task = scan_jobs.get(row["task_id"] or "")
    live = {}
    running = bool(task and task.state == "running")
    if running:
        retry_at = task.task_state.get("retry_at") or {}
        for sid, jid in (task.task_state.get("jobs") or {}).items():
            if jobs.get(jid):
                s = jobs[jid].snapshot()
                live[sid] = {k: s.get(k) for k in ("state", "total", "target", "done", "written", "new_records", "excluded",
                                                    "error", "status", "eta", "elapsed", "limited", "retry_at")}
                if sid in retry_at:
                    live[sid]["retry_in"] = max(0, retry_at[sid] - time.time())
        # bellekte olmayan kaynak işleri (ör. uygulama yeniden başlamadan önce yarım kalmış): durumları jobs
        # tablosundan; böylece arama sürerken de görünür ve tek başına sürdürülebilir
        missing = {sid: jid for sid, jid in (task.task_state.get("jobs") or {}).items() if not jobs.get(jid)}
        if missing:
            for sid, st in _db_call(_multi_job_states, {"job_ids": missing}).items():
                live[sid] = {"state": st.get("state") or "interrupted", "error": st.get("error"), "written": st.get("written"),
                             "total": st.get("total"), "target": st.get("target") or st.get("total"),
                             "done": st.get("done"), "eta": None,
                             "truncated": st.get("truncated"), "limited": st.get("limited"), "retry_at": st.get("retry_at")}
        for sid, v in live.items():  # kaynağın bildirdiği ana planlı yeniden deneme de geri sayımla gösterilir
            if v.get("state") == "interrupted" and v.get("retry_at") and not v.get("limited") and "retry_in" not in v:
                v["retry_in"] = max(0, v["retry_at"] - time.time())
    # toplam geçen süre: taramanın görevlerinin (ilk çalışma, sürdürme, yeniden indirme) etkin süreleri; aradaki günler
    # sayılmaz (eskiden açılıştan bitişe kadardı, yeniden indirmede günler görünüyordu)
    spent = _db_call(db.multi_elapsed, multi_id)
    if task and task.kind == "multi_search":
        spent[task.id] = task.elapsed()
    if spent:
        elapsed = sum(spent.values())
    else:
        end = row.get("finished_at") or datetime.now(timezone.utc)
        elapsed = (end - row["created_at"]).total_seconds() if row.get("created_at") else None
    if row["state"] == "running" and not running:  # görevi çalışmıyor (ör. açılışta sürdürülemedi): sürdürülebilir
        row = {**row, "state": "interrupted"}
    return {**row, "task": task.snapshot() if task else None, "step": task.task_state.get("step") if task else None,
            # görev özeti yazıp kapanırken (satır "done", görev henüz çalışıyor) kaynak işlerinin durumu da verilir
            "live": live, "elapsed": elapsed,
            "jobs": {} if running and row["state"] == "running" else _db_call(_multi_job_states, row),
            "excluded_tag": excluded_tag(row["tag"]) if row.get("tag") else None}


@router.get("/api/multi/runs/{multi_id}/excluded")
def multi_excluded(multi_id: int, limit: int = Query(100, ge=1, le=500), offset: int = Query(0, ge=0)):
    total, rows = _db_call(db.multi_excluded, multi_id, limit, offset)
    return {"total": total, "items": rows, "labels": criteria.LABELS}


@router.get("/api/multi/runs/{multi_id}/excluded.csv")
def multi_excluded_csv(multi_id: int):
    _, rows = _db_call(db.multi_excluded, multi_id, None, 0)
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["record_id", "work_id", "reason", "title", "year", "container", "doi", "pmid", "language", "type", "source"])
    for r in rows:
        w.writerow([r["record_id"], r["work_id"], criteria.LABELS.get(r["reason"], r["reason"]), r["title"], r["year"],
                    r["container"], r["doi"], r["pmid"], r["language"], r["type_label"], r["source"]])
    return Response("﻿" + buf.getvalue(), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="kasghar_genisletilmis_{multi_id}_dislananlar.csv"'})


class MultiInclude(BaseModel):
    record_ids: list[int] = Field(min_length=1, max_length=5000)


@router.post("/api/multi/runs/{multi_id}/include")
def multi_include(multi_id: int, req: MultiInclude):
    """Otomatik dışlanan eserleri dahil eder (yeniden elemede korunur); etiketler ve PRISMA sayıları güncellenir."""
    row = _db_call(db.multi_get, multi_id)
    if not row:
        raise HTTPException(404, "Literatür taraması bulunamadı.")
    works = _db_call(db.multi_include, multi_id, req.record_ids)
    if row.get("tag") and works:
        db.tag_works(works, excluded_tag(row["tag"]), remove=True)
        db.tag_works(works, row["tag"])
    summary = row.get("summary") or {}
    if summary.get("prisma") and works:
        p = summary["prisma"]
        p["excluded_automation"] = max(0, p["excluded_automation"] - len(works))
        p["screened"] = p["screened"] + len(works)
        p["manually_included"] = p.get("manually_included", 0) + len(works)
        db.multi_update(multi_id, summary=summary)
    if row.get("review_id") and works:
        with db.connect() as conn:
            conn.execute("""UPDATE review_records SET decision = NULL, reason = NULL, decided_at = NULL
                            WHERE review_id = %s AND record_id = ANY(%s)""", (row["review_id"], req.record_ids))
    log_event("events", "multi_include", f"Literatür taraması #{multi_id}: {len(works)} dışlanan eser dahil edildi",
              {"multi_id": multi_id, "record_ids": req.record_ids[:200]})
    return {"included": len(works)}


@router.get("/api/multi/runs/{multi_id}/report")
def multi_report(multi_id: int, download: bool = False):
    """PRISMA 2020 akışı, PRISMA-S arama stratejisi ve (seçildiyse) PROSPERO protokol bilgilerini içeren
    yazdırılabilir HTML rapor."""
    import review
    row = _db_call(db.multi_get, multi_id)
    if not row or not (row.get("summary") or {}).get("prisma"):
        raise HTTPException(404, "Raporu olan tamamlanmış literatür taraması bulunamadı.")
    if not row["summary"].get("prisma_table"):   # 2.7.0 öncesi taramalar: tablo o anki kayıtlardan (yazılmadan)
        row = {**row, "summary": {**row["summary"], "prisma_table": _db_call(
            prisma_source_table, row["params"], row.get("search_ids") or {}, row["summary"].get("strategy"))}}
    html = review.multi_report_html(row, criteria.LABELS, __version__, _db_call(run_merge, row))
    headers = {"Content-Disposition": f'attachment; filename="kasghar_prisma_{multi_id}.html"'} if download else {}
    return Response(html, media_type="text/html; charset=utf-8", headers=headers)


class ReportAI(BaseModel):
    lang: Literal["tr", "en"] = "tr"


@router.post("/api/multi/runs/{multi_id}/report/ai")
def multi_report_ai(multi_id: int, req: ReportAI):
    """3.1.3 PRISMA rapor metnini yapay zekâya yazdırır (Admin > Ayarlar > Yapay zekâ > “PRISMA rapor metni”).
    Yalnızca raporun sayıları ve sorgu gönderilir (kayıt verisi yok); metin taramanın özetine yazılır ve raporda
    görünür. Tarama yeniden indirilince özet yenilenir ve metin silinir (sayılar değişir)."""
    import ai
    import ai_tasks
    import api_ai
    import review
    row = _db_call(db.multi_get, multi_id)
    if not row or not (row.get("summary") or {}).get("prisma"):
        raise HTTPException(404, "Raporu olan tamamlanmış literatür taraması bulunamadı.")
    if row["state"] in ("running", "queued"):
        raise HTTPException(409, "Tarama sürüyor; bitince yazdırın.")
    facts = review.multi_prisma(row, criteria.LABELS, _db_call(run_merge, row))
    p = api_ai.provider(task="prisma_report")
    if not p.get("model"):
        raise HTTPException(409, f"“{p['name']}” sağlayıcısında model seçilmemiş (Admin > Ayarlar > Yapay zekâ).")
    try:
        r = api_ai.gateway.call(p, ai_tasks.prisma_report_prompt(facts, req.lang), "prisma_report",
                                system=ai_tasks.PRISMA_REPORT_SYSTEM, max_tokens=ai_tasks.PRISMA_REPORT_MAX_TOKENS)
    except ai.AIError as e:
        raise HTTPException(502, str(e))
    text = ai_tasks.clean_report(r["text"])
    if not text:
        raise HTTPException(502, "Yapay zekâ boş yanıt döndürdü.")
    out = {"text": text, "lang": req.lang, "provider": p["name"], "model": p.get("model"),
           "at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "prompt_version": ai_tasks.PRISMA_REPORT_VERSION}
    _db_call(db.multi_set_summary_key, multi_id, "ai_report", out)
    log_event("events", "multi_report_ai", f"Literatür taraması #{multi_id}: PRISMA rapor metni yapay zekâyla yazıldı "
              f"({p['name']} · {p.get('model')} · {r['duration_s']} sn)", {"multi_id": multi_id, "provider": p["id"],
                                                                           "duration_s": r["duration_s"]})
    return out
