"""p. Başlık-özet ve s. tam metin taramasında ikinci (bağımsız) değerlendirici (4.4.25).

Uygulama tek kullanıcılıdır: ikinci değerlendirici aynı arayüzde, adını yazıp "ikinci değerlendirici" kipine geçerek
tarar. Kipte birincinin kararları ve yapay zekâ önerileri gösterilmez (kör tarama). Kararlar research_reviewer2'de
saklanır, havuzu ve PRISMA'yı etkilemez; havuzu belirleyen karar birincinindir (research_decisions).

Uyum: iki değerlendiricinin de karar verdiği eserlerde yüzde ve Cohen kappa (p.'de "belirsiz" dahil sayılır: ikisi de
eseri tam metne geçirir). Uyum çözüm öncesi kararlarla hesaplanır: uyuşmazlık çözülürken birincinin o anki kararı
r1_decision'a yazılır. Çözüm: birincinin kararı kalır (r1) ya da ikincinin kararı birincinin kararı olarak uygulanır
(r2; kullanıcı kararı, karar geçmişine yazılır). Durma kuralıyla taranmadan dışlananlar (neden "stopped") karşılaştırılmaz.
"""

from __future__ import annotations

import csv
import io

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import Response
from pydantic import BaseModel, Field

import ai_layer
import research
from api_research import (SCREEN_STAGES, _after_decision, _event, _items_rows, _load, _rep_cte, _stage_join,
                          _stage_summary)
from core import _db_call
from db import db

router = APIRouter()
STAGES = ("ta", "ft")
STOP_REASON = "stopped"
REVIEWER_MAX = 80


def _norm(stage: str, d: str | None) -> str | None:
    """Karşılaştırma için karar: p.'de belirsiz dahil sayılır."""
    return "include" if stage == "ta" and d == "maybe" else d


def _ctes(stage: str) -> tuple[str, str]:
    """Aşamanın adayları + ikinci değerlendiricinin kararı (r2, eser başına son). Parametreler: (pid, pid, pid, stage)."""
    cte = _rep_cte(stage) + """,
        r2 AS (SELECT DISTINCT ON (vx.work_id) vx.work_id, v.record_id AS r2_rid, v.reviewer, v.decision AS r2_decision,
                      v.reason AS r2_reason, v.note AS r2_note, v.decided_at AS r2_at, v.r1_decision, v.resolution
                 FROM research_reviewer2 v JOIN records vx ON vx.id = v.record_id
                WHERE v.project_id = %s AND v.stage = %s ORDER BY vx.work_id, v.decided_at DESC)"""
    return cte, _stage_join(stage) + " LEFT JOIN r2 ON r2.work_id = cand.work_id"


def _check(stage: str) -> None:
    if stage not in STAGES:
        raise HTTPException(404, "İkinci değerlendirici yalnızca başlık-özet ve tam metin taramasında.")


def _pairs(conn, pid: int, stage: str) -> list[dict]:
    """İkinci değerlendiricinin karar verdiği adaylar: birincinin kararı (çözüldüyse çözüm öncesi), ikincinin kararı."""
    cte, j = _ctes(stage)
    return [dict(r) for r in conn.execute(
        f"""WITH {cte} SELECT cand.work_id, cand.rid, COALESCE(r2.r1_decision, ds.decision) AS r1, ds.decision AS r1_now,
                       ds.reason AS r1_reason, r2.r2_decision AS r2, r2.r2_reason, r2.reviewer, r2.resolution
             FROM {j} WHERE r2.work_id IS NOT NULL AND ds.reason IS DISTINCT FROM %s""",
        (pid, pid, pid, stage, STOP_REASON))]


def agreement(conn, pid: int, stage: str) -> dict:
    """Uyum özeti: karşılaştırılan eser, yüzde, kappa, çapraz tablo, açık / çözülmüş uyuşmazlık, değerlendiriciler."""
    rows = _pairs(conn, pid, stage)
    both = [r for r in rows if r["r1"]]
    pairs = [(_norm(stage, r["r1"]), _norm(stage, r["r2"])) for r in both]
    table: dict = {}
    for r in both:
        table.setdefault(r["r1"], {}).setdefault(r["r2"], 0)
        table[r["r1"]][r["r2"]] += 1
    conflicts = [r for r in both if _norm(stage, r["r1"]) != _norm(stage, r["r2"])]
    open_ = [r for r in conflicts if not r["resolution"]]
    return {"reviewed": len(rows), "compared": len(both), "only_second": len(rows) - len(both),
            "agree": round(sum(a == b for a, b in pairs) / len(pairs), 3) if pairs else None,
            "kappa": ai_layer.kappa(pairs), "table": table, "conflicts": len(conflicts), "open": len(open_),
            "resolved": {k: sum(1 for r in conflicts if r["resolution"] == k) for k in ("r1", "r2")},
            "reviewers": sorted({r["reviewer"] for r in rows if r["reviewer"]})}


@router.get("/api/research/{pid}/screen/{stage}/second")
def second_status(pid: int, stage: str):
    """Aşamanın aday sayısı, ikinci değerlendiricinin karar verdiği ve uyum."""
    _check(stage)

    def run():
        with db.connect() as conn:
            _load(conn, pid)
            return {"candidates": _stage_summary(conn, pid, stage)["candidates"], **agreement(conn, pid, stage)}
    return _db_call(run)


@router.get("/api/research/{pid}/screen/{stage}/second/items")
def second_items(pid: int, stage: str, filter: str = Query("undecided", pattern="^(undecided|decided|conflict)$"),
                 page: int = Query(1, ge=1), page_size: int = Query(20, ge=1, le=100)):
    """İkinci değerlendiricinin eserleri. undecided / decided: kör (birincinin kararı ve yapay zekâ önerisi yok);
    conflict: açık uyuşmazlıklar, iki kararla."""
    _check(stage)

    def run():
        cte, j = _ctes(stage)
        conds = {"undecided": "r2.work_id IS NULL", "decided": "r2.work_id IS NOT NULL",
                 "conflict": "r2.work_id IS NOT NULL AND r2.resolution IS NULL AND ds.decision IS NOT NULL "
                             "AND ds.reason IS DISTINCT FROM 'stopped' AND "
                             + ("(CASE WHEN ds.decision = 'maybe' THEN 'include' ELSE ds.decision END) IS DISTINCT FROM "
                                "(CASE WHEN r2.r2_decision = 'maybe' THEN 'include' ELSE r2.r2_decision END)")}
        cond, params = conds[filter], [pid, pid, pid, stage]
        with db.connect() as conn:
            _load(conn, pid)
            total = conn.execute(f"WITH {cte} SELECT count(*) AS n FROM {j} WHERE {cond}", params).fetchone()["n"]
            rows = _items_rows(conn, pid, stage, cte, j, cond, params, page_size, (page - 1) * page_size)
            r2 = {r["work_id"]: r for r in conn.execute(
                f"""WITH {cte} SELECT work_id, reviewer, r2_decision, r2_reason, r2_note FROM r2
                     WHERE work_id = ANY(%s)""", params + [[x["work_id"] for x in rows]])}
        for x in rows:
            v = r2.get(x["work_id"])
            x["second"] = {"decision": v["r2_decision"], "reason": v["r2_reason"], "note": v["r2_note"],
                           "reviewer": v["reviewer"]} if v else None
            if filter != "conflict":   # kör tarama
                x["decision"], x["ai"], x["ai_design"] = None, None, None
        return {"total": total, "items": rows, "page": page, "page_size": page_size}
    return _db_call(run)


class SecondDecision(BaseModel):
    record_ids: list[int] = Field(min_length=1, max_length=1000)
    decision: str = Field(pattern="^(include|exclude|maybe|reset)$")
    reason: str | None = Field(None, max_length=200)
    note: str | None = Field(None, max_length=2000)
    reviewer: str = Field("", max_length=REVIEWER_MAX)


def _accessible(conn, pid: int, stage: str) -> dict:
    conn.execute("SELECT 1 FROM research_projects WHERE id = %s FOR UPDATE", (pid,))
    p, rows = _load(conn, pid)
    s = next(x for x in research.view(p, rows) if x["key"] == SCREEN_STAGES[stage])
    if not s["accessible"]:
        raise HTTPException(409, "Önceki adımlar tamamlanmadan bu aşamada karar verilemez.")
    return rows


@router.post("/api/research/{pid}/screen/{stage}/second/decide")
def second_decide(pid: int, stage: str, body: SecondDecision):
    """İkinci değerlendiricinin kararı (eserin bu aşamadaki önceki ikinci kararı silinir; havuz değişmez)."""
    _check(stage)
    reviewer = " ".join(body.reviewer.split())
    if body.decision != "reset" and not reviewer:
        raise HTTPException(422, "İkinci değerlendiricinin adını (ya da kısaltmasını) yazın.")
    if body.decision == "maybe" and stage != "ta":
        raise HTTPException(422, "Tam metin taramasında “belirsiz” kararı yok.")
    if body.decision == "exclude" and not body.reason:
        raise HTTPException(422, "Dışlama nedenini seçin.")

    def run():
        with db.connect() as conn:
            _accessible(conn, pid, stage)
            reps = [r["rid"] for r in conn.execute(
                f"""WITH {_rep_cte(stage)} SELECT rid FROM cand
                     WHERE work_id IN (SELECT work_id FROM records WHERE id = ANY(%s))""", (pid, pid, body.record_ids))]
            if not reps:
                raise HTTPException(404, "Bu aşamada karar verilecek eser bulunamadı.")
            conn.execute("""DELETE FROM research_reviewer2 v USING records x WHERE v.project_id = %s AND v.stage = %s
                            AND x.id = v.record_id AND x.work_id IN (SELECT work_id FROM records WHERE id = ANY(%s))""",
                         (pid, stage, reps))
            if body.decision != "reset":
                with conn.cursor() as cur:
                    cur.executemany("""INSERT INTO research_reviewer2 (project_id, record_id, stage, reviewer, decision,
                                                                       reason, note) VALUES (%s, %s, %s, %s, %s, %s, %s)""",
                                    [(pid, rid, stage, reviewer, body.decision,
                                      body.reason if body.decision == "exclude" else None, body.note) for rid in reps])
            _event(conn, pid, SCREEN_STAGES[stage], "reviewer2",
                   {"stage": stage, "decision": body.decision, "reason": body.reason, "n": len(reps)})
            return agreement(conn, pid, stage) | {"changed": len(reps)}
    return _db_call(run)


class Resolve(BaseModel):
    record_id: int
    use: str = Field(pattern="^(r1|r2)$")


@router.post("/api/research/{pid}/screen/{stage}/second/resolve")
def second_resolve(pid: int, stage: str, body: Resolve):
    """Uyuşmazlığın çözümü: r1 birincinin kararı kalır; r2 ikincinin kararı birincinin kararı olur (havuz güncellenir).
    Birincinin çözüm öncesi kararı uyum için saklanır."""
    _check(stage)

    def run():
        with db.connect() as conn:
            rows = _accessible(conn, pid, stage)
            cte, j = _ctes(stage)
            r = conn.execute(f"""WITH {cte} SELECT cand.rid, cand.work_id, ds.decision, r2.r2_rid, r2.r2_decision,
                                         r2.r2_reason, r2.r1_decision
                                  FROM {j} WHERE r2.work_id IS NOT NULL
                                   AND cand.work_id = (SELECT work_id FROM records WHERE id = %s)""",
                             (pid, pid, pid, stage, body.record_id)).fetchone()
            if not r or not r["decision"]:
                raise HTTPException(404, "Bu eserde iki değerlendiricinin kararı yok.")
            if body.use == "r2" and r["decision"] != r["r2_decision"]:
                conn.execute("""DELETE FROM research_decisions d USING records x WHERE d.project_id = %s AND d.stage = %s
                                AND x.id = d.record_id AND x.work_id = %s""", (pid, stage, r["work_id"]))
                db.insert_decisions(conn, [(pid, r["rid"], stage, r["r2_decision"], r["r2_reason"], True,
                                            "Disagreement resolved: second reviewer's decision")])
                _after_decision(conn, pid, rows, SCREEN_STAGES[stage],
                                {"stage": stage, "decision": r["r2_decision"], "reason": r["r2_reason"], "n": 1,
                                 "resolved": "r2", "records": [r["rid"]]})
            conn.execute("""UPDATE research_reviewer2 SET r1_decision = COALESCE(r1_decision, %s), resolution = %s,
                                   resolved_at = now() WHERE project_id = %s AND stage = %s AND record_id = %s""",
                         (r["decision"], body.use, pid, stage, r["r2_rid"]))
            _event(conn, pid, SCREEN_STAGES[stage], "reviewer2_resolve", {"stage": stage, "use": body.use,
                                                                         "work_id": r["work_id"]})
            return agreement(conn, pid, stage)
    return _db_call(run)


@router.get("/api/research/{pid}/screen/{stage}/second.csv")
def second_csv(pid: int, stage: str):
    """İki değerlendiricinin kararları (eser başına): birincinin çözüm öncesi ve son kararı, ikincinin kararı, uyum,
    çözüm."""
    _check(stage)

    def run():
        with db.connect() as conn:
            _load(conn, pid)
            rows = _pairs(conn, pid, stage)
            meta = {r["id"]: r for r in conn.execute("SELECT id, title, year, doi FROM records WHERE id = ANY(%s)",
                                                     ([x["rid"] for x in rows],))}
            return rows, meta
    rows, meta = _db_call(run)
    out = io.StringIO()
    out.write("﻿")
    w = csv.writer(out)
    w.writerow(["Work ID", "Title", "Year", "DOI", "Reviewer 1 (before resolution)", "Reviewer 1 (final)",
                "Reviewer 1 reason", "Reviewer 2", "Reviewer 2 decision", "Reviewer 2 reason", "Agree", "Resolution"])
    for r in rows:
        m = meta.get(r["rid"]) or {}
        agree = "" if not r["r1"] else "yes" if _norm(stage, r["r1"]) == _norm(stage, r["r2"]) else "no"
        w.writerow([r["work_id"], m.get("title") or "", m.get("year") or "", m.get("doi") or "", r["r1"] or "",
                    r["r1_now"] or "", r["r1_reason"] or "", r["reviewer"] or "", r["r2"], r["r2_reason"] or "", agree,
                    {"r1": "reviewer 1 kept", "r2": "reviewer 2 applied"}.get(r["resolution"], "")])
    return Response(out.getvalue().encode(), media_type="text/csv",
                    headers={"Content-Disposition": f'attachment; filename="kasghar_second_reviewer_{pid}_{stage}.csv"'})


def writing_text(conn, pid: int) -> str | None:
    """Yöntem bölümü için iki değerlendiricinin özeti (ikinci değerlendirici yoksa None)."""
    parts = []
    for stage, label in (("ta", "Title and abstract screening"), ("ft", "Full-text screening")):
        a = agreement(conn, pid, stage)
        if not a["reviewed"]:
            continue
        cand = _stage_summary(conn, pid, stage)["candidates"]
        txt = (f"{label}: a second reviewer independently screened {a['reviewed']} of {cand} records, blinded to the "
               f"first reviewer's decisions and to the AI suggestions")
        if a["compared"]:
            txt += (f"; agreement {a['agree'] * 100:.1f}% on {a['compared']} records"
                    + (f", Cohen's kappa {a['kappa']:.2f}" if a["kappa"] is not None else ""))
        if a["conflicts"]:
            done = a["resolved"]["r1"] + a["resolved"]["r2"]
            txt += (f"; {a['conflicts']} disagreements, {done} resolved by consensus ({a['resolved']['r1']} kept the "
                    f"first reviewer's decision, {a['resolved']['r2']} changed to the second reviewer's)"
                    + (f", {a['open']} {{{{to be completed: unresolved}}}}" if a["open"] else ""))
        parts.append(txt + ".")
    return " ".join(parts) or None
