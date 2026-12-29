"""Mükerrer kayıtlar, taramalar (mükerrer / ilişki) ve yayın ilişkileri."""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from typing import Literal

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

import retraction_watch
from core import _db_call, GRAPH_TASKS, log_event, run_exclusive, scan_jobs, start_graph_task, task
from db import db

router = APIRouter()


class PairRequest(BaseModel):
    record_a: int
    record_b: int


class RecordRef(BaseModel):
    record_id: int


@router.get("/api/duplicates/summary")
def duplicates_summary():
    return _db_call(db.duplicate_counts)


@router.get("/api/duplicates/{kind}")
def duplicates_list(kind: Literal["suggested", "merged", "dismissed"],
                    page: int = Query(1, ge=1), page_size: int = Query(10, ge=1, le=50), certain: bool = False,
                    research_id: int | None = None, band: Literal["high", "mid", "low"] | None = None):
    """certain: önerilenlerden yalnızca kesin eşleşen gruplar; research_id: yalnızca araştırmadaki eserler arasındakiler;
    band: olasılık bandı (4.3.1, dup_prob; yanıttaki bands süzgeçten önceki sayılar)."""
    if kind == "suggested":
        return {**_db_call(db.suggestions, page_size, (page - 1) * page_size, certain, research_id, band),
                "page": page, "page_size": page_size}
    fn = {"merged": db.merged_works, "dismissed": db.dismissed_pairs}[kind]
    return {**_db_call(fn, page_size, (page - 1) * page_size), "page": page, "page_size": page_size}


def _dup_action(fn, *args):
    try:
        _db_call(fn, *args)
    except KeyError:
        raise HTTPException(404, "Kayıt bulunamadı.")
    return {"ok": True}


@router.post("/api/duplicates/link")
def duplicates_link(req: PairRequest):
    r = _dup_action(db.link, req.record_a, req.record_b)
    log_event("events", "dup_link", f"Kayıtlar aynı esere bağlandı: #{req.record_a} + #{req.record_b}", req.model_dump())
    return r


@router.post("/api/duplicates/dismiss")
def duplicates_dismiss(req: PairRequest):
    return _dup_action(db.dismiss, req.record_a, req.record_b)


@router.post("/api/duplicates/undismiss")
def duplicates_undismiss(req: PairRequest):
    return _dup_action(db.undismiss, req.record_a, req.record_b)


class GroupRequest(BaseModel):
    record_ids: list[int] = Field(min_length=2, max_length=50)  # eser başına bir kayıt


@router.post("/api/duplicates/link-group")
def duplicates_link_group(req: GroupRequest):
    """Öneri grubundaki tüm eserleri tek esere bağlar."""
    first, *rest = req.record_ids
    for other in rest:
        _dup_action(db.link, first, other)
    log_event("events", "dup_link_group", f"{len(req.record_ids)} eser aynı esere bağlandı", req.model_dump())
    return {"ok": True}


class LinkAllRequest(BaseModel):
    skip_warned: bool = True
    certain_only: bool = False   # yalnızca kesin eşleşen gruplar (aynı başlık, yıl, ilk yazar; dergi / sayfa çelişmiyor)
    research_id: int | None = None  # yalnızca bu araştırmadaki eserler arasındaki öneriler
    band: Literal["high", "mid", "low"] | None = None   # 4.3.1: yalnızca bu olasılık bandındaki gruplar


@router.post("/api/duplicates/link-all")
def duplicates_link_all(req: LinkAllRequest):
    """Tüm öneri gruplarını arka planda bağlar (arayüzde onay alınır); ilerleme /api/scans/{id}."""
    _db_call(lambda: db.status())
    return start_graph_task("link_all", {"skip_warned": req.skip_warned, "certain_only": req.certain_only,
                                         "research_id": req.research_id, "band": req.band})


@task("link_all")
def _task_link_all(params, progress, cancelled, state):
    r = run_exclusive(GRAPH_TASKS["link_all"], progress, cancelled,
                      lambda: db.link_all_suggestions(params.get("skip_warned", True), progress, cancelled,
                                                      params.get("certain_only", False), params.get("research_id"),
                                                      params.get("band")))
    if r.get("cancelled") and "linked" not in r:
        return r
    log_event("events", "dup_link_all", f"Tüm öneriler bağlandı: {r['linked']} grup"
              + (f" ({r['skipped']} uyarılı grup atlandı)" if r["skipped"] else "")
              + (" — durduruldu" if r.get("cancelled") else ""), r, "warn")
    return r


class BulkGroups(BaseModel):
    groups: list[list[int]] = Field(min_length=1, max_length=500)
    action: Literal["link", "dismiss"]


@router.post("/api/duplicates/bulk")
def duplicates_bulk(req: BulkGroups):
    """Seçilen öneri gruplarını toplu bağlar ya da 'mükerrer değil' olarak işaretler (grup: eser başına bir kayıt)."""
    n = 0
    for reps in req.groups:
        if len(reps) < 2:
            continue
        if req.action == "link":
            for other in reps[1:]:
                _dup_action(db.link, reps[0], other)
        else:
            for i in range(len(reps) - 1):
                for other in reps[i + 1:]:
                    _dup_action(db.dismiss, reps[i], other)
        n += 1
    log_event("events", f"dup_bulk_{req.action}", f"{n} öneri grubu toplu {'bağlandı' if req.action == 'link' else 'mükerrer değil olarak işaretlendi'}",
              {"groups": n}, "warn" if req.action == "link" else "info")
    return {"groups": n}


@router.post("/api/duplicates/dismiss-group")
def duplicates_dismiss_group(req: GroupRequest):
    """Verilen eserlerin her çiftini 'mükerrer değil' olarak işaretler. Bir eseri gruptan
    çıkarmak için [o eser, diğerleri…] gönderilir ve yalnızca ilk eserle olan çiftler işaretlenir."""
    first, *rest = req.record_ids
    for other in rest:
        _dup_action(db.dismiss, first, other)
    return {"ok": True}


@router.post("/api/duplicates/unlink")
def duplicates_unlink(req: RecordRef):
    r = _dup_action(db.unlink, req.record_id)
    log_event("events", "dup_unlink", f"Kaydın eser bağı çözüldü: #{req.record_id}", req.model_dump())
    return r


@task("duplicates")
def _task_duplicates(params, progress, cancelled, state):
    # kaldığı yerden sürdürülebilir: uygulama yeniden başlarsa tarama tamamlanan parçalardan devam eder
    if params.get("scope") == "new":  # artımlı: son taramadan sonra eklenen ve bilgisi değişen kayıtlar, tüm veritabanıyla
        r = run_exclusive(GRAPH_TASKS["duplicates"], progress, cancelled,
                          lambda: db.scan_duplicates_new(progress, cancelled, state))
    else:
        r = run_exclusive(GRAPH_TASKS["duplicates"], progress, cancelled,
                          lambda: db.scan_duplicates_resumable(progress, cancelled, state))
    # kapsam Günlük'e yazılır: Ön işlem'in süre tahmini aynı kapsamdaki son taramaya bakar
    return {**r, "scope": params.get("scope") or "full"} if isinstance(r, dict) else r


@task("relations")
def _task_relations(params, progress, cancelled, state):
    import relations as relations_scan

    def run():
        progress("Retraction Watch eşleştirmesi", 0, 0)
        rw = retraction_watch.apply(db)
        return {**relations_scan.scan(db, progress, cancelled, full=bool(params.get("full"))), "retraction_watch": rw}
    return run_exclusive(GRAPH_TASKS["relations"], progress, cancelled, run)


@task("retraction_watch")
def _task_retraction_watch(params, progress, cancelled, state):
    """Retraction Watch dökümünü indirir, tabloya yükler ve veritabanındaki kayıtlarla eşleştirir. Döküm son 24 saatte
    indirildiyse (günlük güncellenir) yeniden indirilmez, yalnızca eşleştirilir (params.force ile zorla indirilir)."""
    if not state.get("loaded") and not params.get("force"):
        prev = json.loads(db.get_state("retraction_watch") or "{}")
        try:
            age = (datetime.now(timezone.utc) - datetime.fromisoformat(prev["at"])).total_seconds() if prev.get("at") else None
        except ValueError:
            age = None
        if age is not None and age < 24 * 3600 and prev.get("loaded"):
            state["loaded"], state["reused"] = prev["loaded"], True
    if not state.get("loaded"):
        try:
            path = retraction_watch.download(progress, cancelled)
        except InterruptedError:
            return {"cancelled": True}
        try:
            progress("Retraction Watch verisi yükleniyor", 0, 0)
            state["loaded"] = retraction_watch.load(db, path)
        finally:
            os.unlink(path)
    progress("Kayıtlarla eşleştiriliyor", 0, 0)
    added = retraction_watch.apply(db)
    if not state.get("reused"):   # indirme zamanı (eşleştirme her seferinde yapılır)
        db.set_state("retraction_watch", json.dumps({"at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                                                     "loaded": state["loaded"]}))
    log_event("events", "retraction_watch", f"Retraction Watch güncellendi: {state['loaded']} bildirim, "
              f"{added} yeni ilişki", {"rows": state["loaded"], "added": added})
    # döküm dünya genelindeki bütün bildirimlerdir (kütüphaneye özgü değil); eşleşme sayısı ayrıca yazılır
    return {"rows": state["loaded"], "added": added, "reused": bool(state.get("reused")),
            "summary": (f"Retraction Watch veritabanı: {state['loaded']} kayıt (dünya genelindeki geri çekme, düzeltme ve "
                        "endişe bildirimleri; kütüphanenize özgü değildir)"
                        + (", son 24 saatte indirildiği için yeniden indirilmedi" if state.get("reused") else "")
                        + f". Kütüphanedeki kayıtlarla eşleşen yeni ilişki: {added}.")}


@router.get("/api/retractions/status")
def retraction_status():
    out = _db_call(retraction_watch.status, db)
    out["running"] = next((j.snapshot() for j in scan_jobs.values()
                           if j.kind == "retraction_watch" and j.state == "running"), None)
    out["url"] = retraction_watch.URL
    return out


class ForceRequest(BaseModel):
    force: bool = False   # Retraction Watch: son 24 saatte indirildiyse de yeniden indir
    full: bool = False    # ilişki taraması: tüm kayıtlar (varsayılan artımlı: son taramadan sonra eklenen / değişenler)


@router.post("/api/retractions/update")
def retraction_update(req: ForceRequest | None = None):
    return start_graph_task("retraction_watch", {"force": bool(req and req.force)}, detail="Retraction Watch",
                            single=True, log=True)


class DupScanRequest(BaseModel):
    scope: Literal["full", "new"] = "full"   # new: son taramadan sonra eklenen ve bilgisi değişen kayıtlar (tüm veritabanıyla)


@router.post("/api/duplicates/scan")
def scan_duplicates(req: DupScanRequest | None = None):
    _db_call(lambda: db.status())
    return start_graph_task("duplicates", {"scope": (req.scope if req else "full")}, log=True)


@router.post("/api/relations/scan")
def scan_relations(req: ForceRequest | None = None):
    _db_call(lambda: db.status())
    return start_graph_task("relations", {"full": bool(req and req.full)}, log=True)


@router.get("/api/scans/active")
def active_scans():
    return {j.kind: j.snapshot() for j in scan_jobs.values() if j.state == "running"}


@router.get("/api/scans/{job_id}")
def scan_status(job_id: str):
    job = scan_jobs.get(job_id)
    if not job:
        raise HTTPException(404, "Tarama bulunamadı.")
    return job.snapshot()


@router.post("/api/scans/{job_id}/cancel")
def scan_cancel(job_id: str):
    job = scan_jobs.get(job_id)
    if not job:
        raise HTTPException(404, "Tarama bulunamadı.")
    job._cancel.set()
    return job.snapshot()


# --------------------------------------------------------------------------- #
# Yayın ilişkileri
# --------------------------------------------------------------------------- #
@router.get("/api/relations/summary")
def relations_summary():
    return _db_call(db.relation_summary)


@router.get("/api/relations")
def list_relations(status: Literal["confirmed", "suggested", "dismissed"] = "confirmed",
                   q: str | None = Query(None, max_length=200),
                   page: int = Query(1, ge=1), page_size: int = Query(20, ge=1, le=100)):
    return {**_db_call(db.relation_groups, status, page_size, (page - 1) * page_size, (q or "").strip() or None),
            "page": page, "page_size": page_size}


class RelationAction(BaseModel):
    action: Literal["confirm", "dismiss", "restore"]


class RelationBulk(BaseModel):
    ids: list[int] = Field(default_factory=list, max_length=5000)
    action: Literal["confirm", "dismiss"]
    # 4.1.9 "Tümünü onayla / reddet": ids yerine listede görünen bütün öneriler (q verilirse yalnızca aramaya uyanlar)
    all_suggested: bool = False
    q: str | None = Field(None, max_length=200)


@router.post("/api/relation-actions")
def relation_bulk(req: RelationBulk):
    """Seçilen (ya da all_suggested ile listedeki bütün) ilişki önerilerini toplu onaylar veya reddeder."""
    status = {"confirm": "confirmed", "dismiss": "dismissed"}[req.action]
    ids = _db_call(db.relation_edge_ids, "suggested", (req.q or "").strip() or None) if req.all_suggested else req.ids
    if not ids:
        if req.all_suggested:
            return {"changed": 0}
        raise HTTPException(422, "İlişki seçilmedi.")
    with db.connect() as conn:
        # yalnızca hâlâ öneri olanlar değişir (başka sekmede / işte değişmiş olanlara dokunulmaz)
        n = conn.execute("UPDATE relations SET status = %s, updated_at = now() WHERE id = ANY(%s) AND status = 'suggested'",
                         (status, ids)).rowcount
    log_event("events", f"relations_bulk_{req.action}", f"{n} ilişki toplu {'onaylandı' if req.action == 'confirm' else 'reddedildi'}",
              {"ids": ids[:200], "count": n, "all": req.all_suggested})
    return {"changed": n}


@router.post("/api/relations/{relation_id}")
def relation_action(relation_id: int, req: RelationAction):
    status = {"confirm": "confirmed", "dismiss": "dismissed", "restore": "suggested"}[req.action]
    row = _db_call(db.set_relation_status, relation_id, status)
    if not row:
        raise HTTPException(404, "İlişki bulunamadı.")
    log_event("events", f"relation_{req.action}", f"İlişki {status}: {row['kind']} (kayıt {row['earlier_id']} → {row['later_id']})")
    return row


class ManualRelation(BaseModel):
    kind: Literal["preprint", "correction", "retraction", "concern", "version"]
    earlier_record: int
    later_record: int


@router.post("/api/relations")
def add_relation(req: ManualRelation):
    if req.earlier_record == req.later_record:
        raise HTTPException(400, "Bir kayıt kendisiyle ilişkilendirilemez.")
    res = _db_call(db.add_manual_relation, req.kind, req.earlier_record, req.later_record)
    log_event("events", "relation_manual", f"Elle ilişki eklendi: {req.kind} (kayıt {req.earlier_record} → {req.later_record})")
    return {"result": res}
