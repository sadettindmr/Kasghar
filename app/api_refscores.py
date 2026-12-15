"""4.4.3 y. Kaynak puanları: referans havuzundaki (v., base makaleler dahil) eserlerin konuya yakınlık ve önem puanı
(refscore). Konuya yakınlık n. adımının gömme modeliyle (Görev yönlendirme > Konu benzerliği); vektörü olmayan eser
gömülür (work_embeddings). Sağlayıcı yoksa ya da gömme başarısızsa kelime yöntemi. Kullanıcı eseri "her zaman" ya da
"hiç" kaynak olarak sabitleyebilir; z. makale yazımı kaynakları bu puanlarla seçer."""

from __future__ import annotations

import datetime as dt
import time

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

import ai
import refscore
import research
import topic_sim
from api_refpool import _pool
from api_research import _event, _load
from api_topic_sim import _embed_works, _provider, _query_vec
from core import _db_call, _start_task, log_event, scan_jobs, task
from db import db

router = APIRouter()
STEP = "ref_scores"


def _task():
    return next((j for j in scan_jobs.values() if j.kind == "ref_scores" and j.state == "running"), None)


def items(conn, pid: int) -> list[dict]:
    """Havuzun eserleri, kayıtlı puanları ve sabitlemesiyle (puanlar eserin herhangi bir kaydında olabilir)."""
    inc, refs = _pool(conn, pid)
    out = inc + refs
    if not out:
        return []
    sc = {r["work_id"]: dict(r) for r in conn.execute(
        """SELECT DISTINCT ON (y.work_id) y.work_id, s.relevance, s.importance, s.score, s.method, s.pinned, s.updated_at
             FROM research_ref_scores s JOIN records y ON y.id = s.record_id
            WHERE s.project_id = %s AND y.work_id = ANY(%s) ORDER BY y.work_id, s.updated_at DESC""",
        (pid, [x["work_id"] for x in out]))}
    for x in out:
        s = sc.get(x["work_id"]) or {}
        for k in ("relevance", "importance", "score", "method", "pinned"):
            x[k] = s.get(k)
    out.sort(key=lambda x: (x["role"] != "base", -(x["score"] if x["score"] is not None else -1)))
    return out


def step_ctx(conn, pid: int) -> dict:
    xs = items(conn, pid)
    return {"total": len(xs), "scored": sum(x["score"] is not None for x in xs),
            "running": bool(_task())}


@router.get("/api/research/{pid}/refscores")
def refscores_view(pid: int):
    def run():
        with db.connect() as conn:
            p, rows = _load(conn, pid)
            s = next(x for x in research.view(p, rows) if x["key"] == STEP)
            return {"accessible": s["accessible"], "items": items(conn, pid)}
    out = _db_call(run)
    t = _task() or max((j for j in scan_jobs.values() if j.kind == "ref_scores"), key=lambda j: j.started, default=None)
    try:
        p = _provider()
        prov = {"name": p["name"], "model": p.get("model"), "embed": p["kind"] != "anthropic"}
    except HTTPException:
        prov = None
    return {**out, "task": t.snapshot() if t else None, "provider": prov, "weights": {"relevance": refscore.W_REL,
                                                                                      "importance": refscore.W_IMP}}


@router.post("/api/research/{pid}/refscores/run")
def refscores_run(pid: int):
    if _task():
        raise HTTPException(429, "Puan hesabı zaten sürüyor.")

    def run():
        with db.connect() as conn:
            p, rows = _load(conn, pid)
            s = next(x for x in research.view(p, rows) if x["key"] == STEP)
            if not s["accessible"]:
                raise HTTPException(409, "Önceki adımlar tamamlanmadan puanlar hesaplanamaz.")
            if not items(conn, pid):
                raise HTTPException(409, "Referans havuzu boş.")
            return p
    p = _db_call(run)
    return {"task": _start_task("ref_scores", {"research_id": pid}, detail=f"{p['name'][:60]}: kaynak puanları", log=True)}


def _relevance(pid: int, rows: dict, xs: list[dict], progress, cancelled, state) -> tuple[list[float | None], str]:
    """Gömme modeliyle kosinüs (yüzdelik sıra); olmazsa kelime yöntemi. Dönüş: (puanlar, yöntem)."""
    query = research.sim_query_text(rows)
    wids = [x["work_id"] for x in xs]
    try:
        p = _provider()
        if p["kind"] == "anthropic" or (p.get("cloud") and not p.get("allow_data")):
            raise HTTPException(409, "gömme yok")
        model = ((rows.get("topic_ai") or {}).get("data") or {}).get("model") or p.get("model")
        if not model:
            raise HTTPException(409, "model yok")
        p = {**p, "model": model}
        _, _, stop, _ = _embed_works(p, model, sorted(wids), progress, cancelled, state)
        qv = _query_vec(p, query)
        ai.unload(p)
        with db.connect() as conn:
            vec = {r["work_id"]: r["vec"] for r in conn.execute(
                "SELECT work_id, vec FROM work_embeddings WHERE model = %s AND work_id = ANY(%s)", (model, wids))}
        have = [w for w in wids if w in vec]
        cos = dict(zip(have, topic_sim.cosines([vec[w] for w in have], [qv])[:, 0].tolist())) if have else {}
        if cos:
            return refscore.pct_rank([cos.get(w) for w in wids]), f"vector:{model}"
    except (HTTPException, ai.AIError) as e:
        log_event("events", "ref_scores", f"Araştırma #{pid} kaynak puanları: gömme kullanılamadı, kelime yöntemi ({getattr(e, 'detail', e)})",
                  {"research_id": pid}, "warn")
    with db.connect() as conn:
        texts = topic_sim.work_texts(conn, wids)
    return refscore.pct_rank([refscore.lexical(query, texts[w][0]) if w in texts else None for w in wids]), "lexical"


@task("ref_scores")
def _task_ref_scores(params, progress, cancelled, state):
    pid, t0 = params["research_id"], time.time()
    progress("Havuz okunuyor", 0, 0)
    with db.connect() as conn:
        _, rows = _load(conn, pid)
        xs = items(conn, pid)
        cited = {r["work_id"]: r["c"] for r in conn.execute(
            """SELECT work_id, max(COALESCE(cited_by, CASE WHEN meta->>'cited_by' ~ '^\\d{1,9}$' THEN (meta->>'cited_by')::int END)) AS c
                 FROM records WHERE work_id = ANY(%s) GROUP BY work_id""", ([x["work_id"] for x in xs],))}
    rel, method = _relevance(pid, rows, xs, progress, cancelled, state)
    if cancelled():
        return {"cancelled": True}
    imp = refscore.importance([{"year": x["year"], "cited_by": cited.get(x["work_id"])} for x in xs], dt.date.today().year)
    rowsw = [(pid, x["record_id"], r, i, refscore.combine(r, i, x["role"]), method) for x, r, i in zip(xs, rel, imp)]
    with db.connect() as conn, conn.cursor() as cur:
        cur.executemany("""INSERT INTO research_ref_scores (project_id, record_id, relevance, importance, score, method)
                           VALUES (%s, %s, %s, %s, %s, %s)
                           ON CONFLICT (project_id, record_id) DO UPDATE SET relevance = EXCLUDED.relevance,
                             importance = EXCLUDED.importance, score = EXCLUDED.score, method = EXCLUDED.method,
                             updated_at = now()""", rowsw)
        _event(conn, pid, STEP, "scores", {"n": len(rowsw), "method": method})
    how = "gömme modeli" if method.startswith("vector") else "kelime yöntemi"
    return {"summary": f"{len(rowsw)} kaynağın puanı hesaplandı (konuya yakınlık: {how}).", "n": len(rowsw),
            "method": method, "duration_s": round(time.time() - t0, 1)}


class PinIn(BaseModel):
    work_ids: list[int] = Field(..., min_length=1, max_length=1000)
    pinned: str | None = Field(None, pattern="^(always|never)$")


@router.post("/api/research/{pid}/refscores/pin")
def refscores_pin(pid: int, body: PinIn):
    """Kaynağı yazımda her zaman (always) ya da hiç (never) kullan; None: puana bırak."""
    def run():
        with db.connect() as conn:
            p, rows = _load(conn, pid)
            s = next(x for x in research.view(p, rows) if x["key"] == STEP)
            if not s["accessible"]:
                raise HTTPException(409, "Önceki adımlar tamamlanmadan düzenlenemez.")
            rep = {x["work_id"]: x["record_id"] for x in items(conn, pid)}
            ids = [rep[w] for w in body.work_ids if w in rep]
            if not ids:
                raise HTTPException(404, "Kaynak havuzda bulunamadı.")
            for rid in ids:
                conn.execute("""INSERT INTO research_ref_scores (project_id, record_id, pinned) VALUES (%s, %s, %s)
                                ON CONFLICT (project_id, record_id) DO UPDATE SET pinned = EXCLUDED.pinned""",
                             (pid, rid, body.pinned))
            # aynı eserin başka kaydındaki eski satır seçimi etkilemesin
            conn.execute("""UPDATE research_ref_scores s SET pinned = %s FROM records y, records x
                             WHERE s.project_id = %s AND y.id = s.record_id AND x.id = ANY(%s) AND y.work_id = x.work_id""",
                         (body.pinned, pid, ids))
            return {"n": len(ids)}
    return _db_call(run)
