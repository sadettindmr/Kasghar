"""4.4.21 ü. Yanlılık riski: sinyal sorularına yapay zekâ önerisi (kurallar probast_ai.py). Öneri eser başına
research_rob_ai'de saklanır (seçili araçla, son model); değerlendirmeye (research_rob) yalnızca kullanıcının isteğiyle
yazılır: soru başına arayüzde, ya da "boş yanıtlara uygula" ile (eser ya da bütün eserler). Alan yargıları ve genel
yargı yine kullanıcınındır."""

from __future__ import annotations

import time

from fastapi import APIRouter, HTTPException
from psycopg.types.json import Jsonb
from pydantic import BaseModel, Field

import ai
import api_ai
import ft_passages
import probast_ai
import research
from api_charms import _Stop, _work_text, _works
from api_charms import _ask as _ask_retry
from api_probast import STEP, _assessments, _tool, _write
from api_research import _event, _load
from api_research_ai import _FtFinder, _step_data, _task_pid
from core import _db_call, _start_task, scan_jobs, task
from db import db

router = APIRouter()
KIND, TASK = "rob_ai", "probast"


def _task():
    return next((j for j in scan_jobs.values() if j.kind == KIND and j.state == "running"), None)


def _last(pid: int):
    js = [j for j in scan_jobs.values() if j.kind == KIND and _task_pid(j) == pid]
    return max(js, key=lambda j: j.started, default=None)


def _suggestions(conn, pid: int, tool: str, wids: list[int]) -> dict[int, dict]:
    """eser → {data, model, prompt_version, created_at, record_id}."""
    out: dict[int, dict] = {}
    for r in conn.execute("""SELECT y.work_id, a.record_id, a.model, a.prompt_version, a.data, a.created_at
                               FROM research_rob_ai a JOIN records y ON y.id = a.record_id
                              WHERE a.project_id = %s AND a.tool = %s AND y.work_id = ANY(%s)
                              ORDER BY a.created_at""", (pid, tool, wids)):
        out[r["work_id"]] = dict(r)
    return out


def _open(conn, pid: int):
    p, rows = _load(conn, pid)
    s = next(x for x in research.view(p, rows) if x["key"] == STEP)
    if not s["accessible"]:
        raise HTTPException(409, "Önceki adımlar tamamlanmadan değerlendirme yapılamaz.")
    return p, rows


@router.get("/api/research/{pid}/rob/ai")
def rob_ai_view(pid: int):
    def run():
        with db.connect() as conn:
            _p, rows = _load(conn, pid)
            tool = _tool(rows)
            got = _suggestions(conn, pid, tool, [w["work_id"] for w in _works(conn, pid)])
            return {str(k): {x: v[x] for x in ("data", "model", "prompt_version", "created_at")} for k, v in got.items()}
    sugg = _db_call(run)
    try:
        p = api_ai.provider(task=TASK)
        prov = {"name": p["name"], "model": p.get("model"), "cloud": bool(p.get("cloud")),
                "allow_data": bool(p.get("allow_data")), "per_s": api_ai.speed(TASK, p)["sec"]}
    except HTTPException:
        prov = None
    t = _task() if _task() and _task_pid(_task()) == pid else _last(pid)
    return {"suggestions": sugg, "provider": prov, "task": t.snapshot() if t else None,
            "prompt_version": probast_ai.PROMPT_VERSION}


class StartIn(BaseModel):
    work_ids: list[int] | None = Field(None, max_length=2000)
    overwrite: bool = False          # önerisi olan eserleri yeniden sor


@router.post("/api/research/{pid}/rob/ai")
def rob_ai_start(pid: int, body: StartIn):
    p = api_ai.provider(task=TASK)
    if not p.get("model"):
        raise HTTPException(409, f"“{p['name']}” sağlayıcısında model seçilmemiş (Admin > Ayarlar > Yapay zekâ).")
    if p.get("cloud") and not p.get("allow_data"):
        raise HTTPException(409, f"“{p['name']}” bulut sağlayıcısına kayıt verisi gönderme onayı verilmemiş (Admin > Ayarlar > Yapay zekâ).")
    running = _task()
    if running:
        if _task_pid(running) != pid:
            raise HTTPException(409, "Başka bir araştırmada yanlılık riski önerisi sürüyor; bitmesini bekleyin.")
        return {"task": running.snapshot()}

    def run():
        with db.connect() as conn:
            proj, rows = _open(conn, pid)
            todo = _todo(conn, pid, rows, p["model"], body.work_ids, body.overwrite)
            if not todo:
                raise HTTPException(409, "Önerisi alınacak eser yok (seçilen eserlerin bu modelle önerisi var).")
            return proj, len(todo)
    proj, n = _db_call(run)
    snap = _start_task(KIND, {"research_id": pid, "provider": p["id"], "work_ids": body.work_ids,
                              "overwrite": body.overwrite},
                       detail=f"{proj['name'][:60]}: yanlılık riski önerisi ({p.get('model')})", log=True)
    return {"task": snap, "works": n}


def _todo(conn, pid: int, rows: dict, model: str, work_ids: list[int] | None, overwrite: bool) -> list[dict]:
    tool = _tool(rows)
    works = [w for w in _works(conn, pid) if work_ids is None or w["work_id"] in work_ids]
    if overwrite:
        return works
    got = _suggestions(conn, pid, tool, [w["work_id"] for w in works])
    return [w for w in works if not (got.get(w["work_id"]) and got[w["work_id"]]["model"] == model
                                     and got[w["work_id"]]["prompt_version"] == probast_ai.PROMPT_VERSION)]


@task(KIND)
def _task_rob_ai(params, progress, cancelled, state):
    """Eser başına aracın bölümlerini sorar, öneriyi research_rob_ai'ye yazar. İdempotent: biten eser atlanır."""
    pid, t0 = params["research_id"], time.time()
    p = api_ai.provider(pid=params["provider"])
    with db.connect() as conn:
        _proj, rows = _load(conn, pid)
        tool = _tool(rows)
        topic = _step_data(rows, "topic")
        proto = research.effective_protocol(_step_data(rows, "question"), None)
        todo = _todo(conn, pid, rows, p["model"], params.get("work_ids"), params.get("overwrite"))
    done_ids = set(state.get("done") or [])
    todo = [w for w in todo if w["work_id"] not in done_ids]
    parts = probast_ai.all_parts(tool)
    qlist = [q for part in parts for q in probast_ai.part_questions(tool, part)]
    col = {q["key"]: i for i, q in enumerate(qlist)}
    finder = _FtFinder(rows, [{"text": q["text"]} for q in qlist], progress)
    done, total, stop, st = len(done_ids), len(done_ids) + len(todo), None, {"first": True}
    try:
        for w in todo:
            if cancelled():
                break
            progress("Sinyal soruları yanıtlanıyor", done, total)
            with db.connect() as conn:
                x = _work_text(conn, w["rid"])
            x["id"] = w["rid"]
            ft_parts, scores = finder.scored(x)
            out = {"answers": {}, "study_type": None, "eval_kinds": []}
            dur, asked = 0.0, 0
            for i, part in enumerate(parts):
                sp = probast_ai.spec(tool, part, topic, proto, with_type=i == 0)
                budget = max(2000, min(probast_ai.TEXT_MAX, ai.input_budget(p, sp.item_tokens + 100)
                                       - len(sp.full_system()) - 3500))
                cols = [col[q["key"]] for q in probast_ai.part_questions(tool, part)]
                passages = ft_passages.select(ft_parts, [[row[c] for c in cols] for row in scores], budget) \
                    if ft_parts else []
                item = probast_ai.item_ask(x, passages)
                r = _ask_retry(p, sp, item, progress, cancelled, done, total, st)
                dur += r.get("duration_s") or 0.0
                asked += r.get("asked") or 0
                fin = probast_ai.finalize(tool, part, r["results"].get(x["id"]), item["sources"])
                out["answers"].update(fin["answers"])
                if i == 0:
                    out["study_type"], out["eval_kinds"] = fin["study_type"], fin["eval_kinds"]
            with db.connect() as conn:
                conn.execute("""DELETE FROM research_rob_ai a USING records y WHERE a.project_id = %s AND a.tool = %s
                                  AND y.id = a.record_id AND y.work_id = %s AND a.record_id <> %s""",
                             (pid, tool, w["work_id"], w["rid"]))
                conn.execute("""INSERT INTO research_rob_ai (project_id, record_id, tool, model, prompt_version, data)
                                VALUES (%s, %s, %s, %s, %s, %s)
                                ON CONFLICT (project_id, record_id, tool) DO UPDATE SET model = EXCLUDED.model,
                                  prompt_version = EXCLUDED.prompt_version, data = EXCLUDED.data, created_at = now()""",
                             (pid, w["rid"], tool, p["model"], probast_ai.PROMPT_VERSION, Jsonb(out)))
            if asked and dur and not api_ai.guard_slow(TASK, p, dur, 1, progress, cancelled, done, total):
                api_ai.record_speed(TASK, p, dur, 1)
            done += 1
            state.setdefault("done", []).append(w["work_id"])
    except _Stop as e:
        stop = e.args[0]
    progress("Yanlılık riski önerisi bitti", done, total)
    ai.unload(p)
    finder.unload()
    with db.connect() as conn:
        _event(conn, pid, STEP, "ai_suggest", {"tool": tool, "model": p["model"], "works": done,
                                              "prompt_version": probast_ai.PROMPT_VERSION, "stopped": stop})
    msg = (f"{done} / {total} eser için öneri alındı ({p['model']}); önerileri kontrol edip uygulayın." if not stop
           else f"Öneri durdu: {stop} ({done} / {total} eser).")
    return {"summary": msg, "works": done, "total": total, "duration_s": round(time.time() - t0, 1),
            "cancelled": cancelled(), "error": stop}


class ApplyIn(BaseModel):
    work_ids: list[int] | None = Field(None, max_length=2000)     # yoksa önerisi olan bütün eserler


@router.post("/api/research/{pid}/rob/ai/apply")
def rob_ai_apply(pid: int, body: ApplyIn):
    """Önerileri değerlendirmelerin boş yanıtlarına (ve boş çalışma türüne) yazar; dolu yanıtlara dokunmaz."""
    def run():
        with db.connect() as conn:
            conn.execute("SELECT 1 FROM research_projects WHERE id = %s FOR UPDATE", (pid,))
            _p, rows = _open(conn, pid)
            tool = _tool(rows)
            works = [w for w in _works(conn, pid) if body.work_ids is None or w["work_id"] in body.work_ids]
            wids = [w["work_id"] for w in works]
            sugg, cur = _suggestions(conn, pid, tool, wids), _assessments(conn, pid, tool, wids)
            n_works = n_changed = 0
            for w in works:
                sg = sugg.get(w["work_id"])
                if not sg:
                    continue
                c = cur.get(w["work_id"])
                # öneri çalışma başına: eserin her modelinin boş yanıtlarına (4.4.24; model yoksa ilk model)
                models, n = list(c["models"]) if c else [], 0
                for i, x in enumerate(models or [None]):
                    data, k = probast_ai.apply(tool, x, sg["data"])
                    if k:
                        models[i:i + 1] = [data]
                        n += k
                if not n:
                    continue
                _write(conn, pid, c["record_id"] if c else w["rid"], tool, models)
                n_works, n_changed = n_works + 1, n_changed + n
            _event(conn, pid, STEP, "ai_apply", {"tool": tool, "works": n_works, "answers": n_changed})
            return {"works": n_works, "changed": n_changed}
    return _db_call(run)
