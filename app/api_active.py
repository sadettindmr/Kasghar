"""p. Başlık ve özet taramasında aktif öğrenme (4.3.3, v4 tasarımı Faz 7): karar bekleyen eserlerin sıralaması (her
kararla yeniden eğitilen sınıflandırıcı; active_learning.py), durma kuralının durumu ve kural sağlanınca kalan eserlerin
onayla dışlanması (neden "stopped"). Yapay zekâ önerileri ikinci gözden geçirendir: kullanıcı kararlarıyla uyumu
(Cohen kappa) gösterilir, toplu uygulanmaz.
"""

from __future__ import annotations

import time

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

import active_learning as al
import ai_layer
import gold
import research
from api_research import _after_decision, _event, _load, _rep_cte, _stage_join, _stage_summary
from core import _db_call
from db import db

router = APIRouter()
STOP_REASON = "stopped"
_rank_cache: dict[int, tuple] = {}   # araştırma → (imza, sonuç)
_vec_cache: dict[tuple, tuple] = {}  # (araştırma, model) → (imza, {eser: vektör})


def _model_name(rows: dict) -> str:
    return research.sim_criteria(((rows.get("topic_ai") or {}).get("data") or {}).get("criteria") or {})["model"]


def _cands(conn, pid: int) -> list[dict]:
    """p. adayları: eser, temsilci, kullanıcı kararı (yoksa None)."""
    return [dict(r) for r in conn.execute(
        f"WITH {_rep_cte('ta')} SELECT cand.work_id, cand.rid, ds.decision FROM {_stage_join('ta')}", (pid, pid))]


def _labels(conn, pid: int, rows: dict, cands: list[dict]) -> dict[int, bool]:
    """Eğitim etiketleri: p. kararları (dahil / belirsiz ilgili, hariç ilgisiz; durma kuralıyla dışlananlar hariç),
    altın set (ilgili), n.'nin doğrulama örneklemindeki işaretler."""
    out: dict[int, bool] = {}
    cal = (((rows.get("topic_ai") or {}).get("data") or {}).get("calib") or {})
    work_of = {str(x["rid"]): x["work"] for x in cal.get("sample") or []}
    for k, v in (cal.get("labels") or {}).items():
        if k in work_of:
            out[work_of[k]] = v == "relevant"
    for x in gold.report(conn, pid)["items"]:
        if x.get("work_id"):
            out[x["work_id"]] = True
    stopped = {r["work_id"] for r in conn.execute(
        """SELECT x.work_id FROM research_decisions d JOIN records x ON x.id = d.record_id
           WHERE d.project_id = %s AND d.stage = 'ta' AND d.reason = %s""", (pid, STOP_REASON))}
    for c in cands:
        if c["decision"] and c["work_id"] not in stopped:
            out[c["work_id"]] = c["decision"] != "exclude"
    return out


def _vectors(conn, pid: int, model: str, works: list[int]) -> dict:
    """Eserlerin gömme vektörleri (önbellekli: aday kümesi ve vektör sayısı değişmedikçe)."""
    import numpy as np
    sig = (len(works), sum(works) % 1_000_003, conn.execute(
        "SELECT count(*) AS n FROM work_embeddings WHERE model = %s AND work_id = ANY(%s)", (model, works)).fetchone()["n"])
    hit = _vec_cache.get((pid, model))
    if hit and hit[0] == sig:
        return hit[1]
    vecs = {r["work_id"]: np.frombuffer(r["vec"], dtype=np.float32) for r in conn.execute(
        "SELECT work_id, vec FROM work_embeddings WHERE model = %s AND work_id = ANY(%s)", (model, works))}
    _vec_cache.clear()
    _vec_cache[(pid, model)] = (sig, vecs)
    return vecs


def _sig(conn, pid: int, model: str) -> tuple:
    r = conn.execute("""SELECT (SELECT count(*) FROM research_decisions WHERE project_id = %s) AS d,
                               (SELECT max(decided_at) FROM research_decisions WHERE project_id = %s) AS dt,
                               (SELECT count(*) FROM research_records WHERE project_id = %s) AS n,
                               (SELECT count(*) FROM research_similarity WHERE project_id = %s) AS s,
                               (SELECT updated_at FROM research_steps WHERE project_id = %s AND step = 'topic_ai') AS su""",
                     (pid,) * 5).fetchone()
    return (*r.values(), model, db._records_sig(conn))


def ranking(conn, pid: int) -> dict:
    """Karar bekleyen p. adaylarının sırası ve modelin durumu. mode: active (sınıflandırıcı), similarity (yeterli
    etiket yok: n.'nin birleşik puanı), order (puan da yok: eser sırası)."""
    import numpy as np
    _, rows = _load(conn, pid)
    model = _model_name(rows)
    sig = _sig(conn, pid, model)
    hit = _rank_cache.get(pid)
    if hit and hit[0] == sig:
        return hit[1]
    t0 = time.time()
    db.apply_tuning(conn)
    cands = _cands(conn, pid)
    labels = _labels(conn, pid, rows, cands)
    und = [c for c in cands if not c["decision"]]
    fused = {r["work_id"]: r["fused"] for r in conn.execute(
        "SELECT work_id, fused FROM research_similarity WHERE project_id = %s AND fused IS NOT NULL", (pid,))}
    pos = sum(1 for v in labels.values() if v)
    neg = len(labels) - pos
    works = sorted({c["work_id"] for c in cands} | set(labels))
    vecs = _vectors(conn, pid, model, works) if works else {}
    out = {"mode": "order", "n_pos": pos, "n_neg": neg, "embedded": sum(1 for c in cands if c["work_id"] in vecs),
           "candidates": len(cands), "est_remaining": None, "model": model}
    scores: dict[int, float] = {}
    probs: dict[int, float] = {}
    dim = next((len(v) for v in vecs.values()), 0)
    if pos >= al.MIN_CLASS and neg >= al.MIN_CLASS and (dim or fused):
        def feat(w):
            v = vecs.get(w)
            base = v if v is not None else np.zeros(dim, dtype=np.float32)
            return np.concatenate([base, [fused.get(w, 0.5), 1.0 if v is not None else 0.0]])
        lw = list(labels)
        Xl = np.vstack([feat(w) for w in lw])
        yl = [labels[w] for w in lw]
        m = al.fit(Xl, yl)
        cal = al.calibrate(al.score(Xl, m), yl)
        if und:
            Xu = np.vstack([feat(c["work_id"]) for c in und])
            su = al.score(Xu, m)
            pu = al.prob(su, cal)
            scores = {c["work_id"]: float(s) for c, s in zip(und, su)}
            probs = {c["work_id"]: float(p) for c, p in zip(und, pu)}
            out["est_remaining"] = round(float(pu.sum()), 1)
        else:
            out["est_remaining"] = 0.0
        out["mode"] = "active"
    elif fused:
        scores = {c["work_id"]: fused.get(c["work_id"], -1.0) for c in und}
        out["mode"] = "similarity"
    else:
        scores = {c["work_id"]: -c["work_id"] for c in und}
    order = sorted(und, key=lambda c: (-scores.get(c["work_id"], -1e9), c["work_id"]))
    out["order"] = [(c["work_id"], c["rid"], probs.get(c["work_id"])) for c in order]
    out["duration_s"] = round(time.time() - t0, 2)
    _rank_cache.clear()
    _rank_cache[pid] = (sig, out)
    return out


def status(conn, pid: int) -> dict:
    """Sıralamanın durumu, durma kuralı ve yapay zekâ önerileriyle uyum."""
    rk = ranking(conn, pid)
    cands = _cands(conn, pid)
    cand_works = {c["work_id"] for c in cands}
    dec = {c["work_id"]: c["decision"] for c in cands}
    golds = {x["work_id"] for x in gold.report(conn, pid)["items"] if x.get("work_id")} & cand_works
    need = al.streak_needed(len(cands))
    last = [r["decision"] for r in conn.execute(
        """SELECT d.decision FROM research_decisions d WHERE d.project_id = %s AND d.stage = 'ta' AND d.by_user
             AND d.reason IS DISTINCT FROM %s ORDER BY d.decided_at DESC, d.record_id DESC LIMIT %s""",
        (pid, STOP_REASON, need))]
    stop = al.stopping(len(cands), sum(1 for v in dec.values() if not v), last, len(golds),
                       sum(1 for w in golds if dec.get(w) in ("include", "maybe")), rk["est_remaining"])
    pairs = [(r["u"] if r["u"] != "maybe" else "include", r["a"] if r["a"] != "maybe" else "include") for r in conn.execute(
        f"""WITH {_rep_cte('ta')},
            s AS (SELECT DISTINCT ON (sx.work_id) sx.work_id, s.decision FROM research_ai_suggestions s
                  JOIN records sx ON sx.id = s.record_id WHERE s.project_id = %s AND s.stage = 'ta'
                  ORDER BY sx.work_id, s.created_at DESC)
            SELECT ds.decision AS u, s.decision AS a FROM {_stage_join('ta')} JOIN s ON s.work_id = cand.work_id
            WHERE ds.decision IS NOT NULL AND ds.reason IS DISTINCT FROM %s""", (pid, pid, pid, STOP_REASON))]
    agree = {"n": len(pairs), "kappa": ai_layer.kappa(pairs),
             "agree": round(sum(a == b for a, b in pairs) / len(pairs), 3) if pairs else None}
    return {k: v for k, v in rk.items() if k != "order"} | {"stop": stop, "ai_agreement": agree}


@router.get("/api/research/{pid}/screen/ta/active")
def active_status(pid: int):
    """4.3.3 aktif öğrenme: sıralama modu, etiket sayıları, tahmini kalan ilgili eser, durma kuralı, YZ uyumu."""
    def run():
        with db.connect() as conn:
            return status(conn, pid)
    return _db_call(run)


class StopIn(BaseModel):
    confirm: int   # dışlanacak eser sayısı (onay penceresindeki sayı)


@router.post("/api/research/{pid}/screen/ta/active/stop")
def active_stop(pid: int, body: StopIn):
    """Durma kuralı sağlanınca karar bekleyen bütün eserler taranmadan dışlanır (neden "stopped"; kullanıcı kararı;
    PRISMA'da Tarama kutusunda ayrı satır). Kararlar tek tek geri alınabilir."""
    def run():
        with db.connect() as conn:
            conn.execute("SELECT 1 FROM research_projects WHERE id = %s FOR UPDATE", (pid,))
            p, rows = _load(conn, pid)
            s = next(x for x in research.view(p, rows) if x["key"] == "ta_screen")
            if not s["accessible"]:
                raise HTTPException(409, "Önceki adımlar tamamlanmadan bu aşamada karar verilemez.")
            st = status(conn, pid)["stop"]
            if not st["met"]:
                raise HTTPException(409, "Durma kuralı sağlanmadı: son ardışık hariç kararları yetmiyor ya da altın setten "
                                         "bulunmayan eser var.")
            und = [c for c in _cands(conn, pid) if not c["decision"]]
            if body.confirm != len(und):
                raise HTTPException(409, f"Karar bekleyen eser sayısı değişti ({len(und)}); yeniden onaylayın.")
            note = (f"Stopping rule (active learning): {st['streak']} consecutive exclusions (needed {st['needed']}), "
                    f"gold set found {st['gold_found']}/{st['gold_total']}"
                    + (f", estimated remaining relevant {st['est_remaining']}" if st["est_remaining"] is not None else ""))
            db.insert_decisions(conn, [(pid, c["rid"], "ta", "exclude", STOP_REASON, True, note) for c in und])
            _after_decision(conn, pid, rows, "ta_screen", {"stage": "ta", "decision": "exclude", "reason": STOP_REASON,
                                                           "n": len(und), "stopping": st})
            _event(conn, pid, "ta_screen", "stopping_rule", {**st, "n": len(und)})
            return {**_stage_summary(conn, pid, "ta"), "changed": len(und)}
    return _db_call(run)
