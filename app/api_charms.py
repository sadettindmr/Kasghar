"""u. Veri çıkarımı (CHARMS) (4.4.1): s. tam metin taramasında dahil edilen eserler için veri çıkarım formu, elle
giriş, yapay zekâ çıkarımı (Görev yönlendirme'deki CHARMS satırının üç modelinden biri; kalıcı görev "charms"),
modellerin yanıtlarının yan yana karşılaştırılması, seçilen modelin yanıtlarının onayla toplu kabulü (son toplu kabul
geri alınabilir) ve CSV. Mantık charms.py'de; yanıtlar karar değildir, geçerli değeri kullanıcı girer ya da onaylar."""

from __future__ import annotations

import csv
import io
import time
from datetime import datetime

from fastapi import APIRouter, HTTPException
from fastapi.responses import Response
from psycopg.types.json import Jsonb
from pydantic import BaseModel, Field

import ai
import ai_layer
import api_ai
import charms
import ft_passages
import research
from api_research import _event, _load
from api_research_ai import FAILS_MAX, _FtFinder, _step_data, _task_pid
from core import _db_call, _start_task, log_event, scan_jobs, task
from db import db

router = APIRouter()
STEP = "charms"


def _fields(rows: dict) -> list[dict]:
    d = _step_data(rows, STEP)
    return charms.clean_fields(d["fields"]) if d.get("fields") else charms.template(d.get("template"))


def _works(conn, pid: int) -> list[dict]:
    """s. adımında (son kararı) dahil edilen ve havuzda kalan eserler, temsilci kaydıyla (en küçük kayıt)."""
    return [dict(r) for r in conn.execute("""
        WITH fd AS (SELECT DISTINCT ON (x.work_id) x.work_id, d.decision FROM research_decisions d
                      JOIN records x ON x.id = d.record_id
                     WHERE d.project_id = %(pid)s AND d.stage = 'ft' AND x.work_id IS NOT NULL
                     ORDER BY x.work_id, d.decided_at DESC),
             inc AS (SELECT fd.work_id FROM fd JOIN research_pool rp ON rp.project_id = %(pid)s
                       AND rp.work_id = fd.work_id AND rp.state = 'in' WHERE fd.decision = 'include')
        SELECT inc.work_id, rep.rid, r.title, r.year, r.first_author, r.container, r.doi,
               EXISTS (SELECT 1 FROM fulltexts f JOIN records y ON y.id = f.record_id
                        WHERE y.work_id = inc.work_id) AS has_fulltext
          FROM inc CROSS JOIN LATERAL (SELECT min(rr.record_id) AS rid FROM research_records rr
                                         JOIN records y ON y.id = rr.record_id
                                        WHERE rr.project_id = %(pid)s AND y.work_id = inc.work_id) rep
          JOIN records r ON r.id = rep.rid
         ORDER BY r.first_author NULLS LAST, r.year NULLS LAST, inc.work_id""", {"pid": pid})]


def _values(conn, pid: int, wids: list[int]) -> dict[int, dict]:
    """Geçerli değerler: eser → alan → {value, source, model, record_id, updated_at}."""
    out: dict[int, dict] = {}
    for r in conn.execute("""SELECT y.work_id, v.record_id, v.field, v.value, v.source, v.model, v.updated_at
                               FROM charms_values v JOIN records y ON y.id = v.record_id
                              WHERE v.project_id = %s AND y.work_id = ANY(%s) ORDER BY v.updated_at""", (pid, wids)):
        out.setdefault(r["work_id"], {})[r["field"]] = {k: r[k] for k in ("value", "source", "model", "record_id",
                                                                           "updated_at")}
    return out


def _answers(conn, pid: int, wids: list[int]) -> dict[int, dict]:
    """Modellerin yanıtları: eser → alan → model → {value, quote, quote_ok, flags, created_at}."""
    out: dict[int, dict] = {}
    for r in conn.execute("""SELECT y.work_id, a.field, a.model, a.value, a.quote, a.quote_ok, a.flags, a.created_at
                               FROM charms_ai a JOIN records y ON y.id = a.record_id
                              WHERE a.project_id = %s AND y.work_id = ANY(%s) ORDER BY a.created_at""", (pid, wids)):
        out.setdefault(r["work_id"], {}).setdefault(r["field"], {})[r["model"]] = {
            k: r[k] for k in ("value", "quote", "quote_ok", "flags", "created_at")}
    return out


def _agree(answers: dict[int, dict]) -> dict[int, dict]:
    """eser → alan → modeller uyuşuyor mu (iki ya da daha çok modelin yanıtı varsa)."""
    return {w: {f: a for f, m in by_f.items() if (a := charms.agreement([x["value"] for x in m.values()])) is not None}
            for w, by_f in answers.items()}


def _task():
    return next((j for j in scan_jobs.values() if j.kind == "charms" and j.state == "running"), None)


def _models(conn, pid: int) -> list[dict]:
    """CHARMS satırının modelleri (slot 1–3) ve bu araştırmadaki son çıkarım zamanı, yanıt verdiği eser sayısı."""
    runs = {r["model"]: r for r in conn.execute("""SELECT a.model, max(a.created_at) AS last_at,
                count(DISTINCT y.work_id) AS works FROM charms_ai a JOIN records y ON y.id = a.record_id
                WHERE a.project_id = %s GROUP BY a.model""", (pid,))}
    out = []
    for m in api_ai.slot_models(api_ai.CHARMS_TASK):
        r = runs.get(m["model"]) or {}
        out.append({"slot": m["slot"], "id": m["id"], "name": m["name"], "model": m["model"], "cloud": bool(m.get("cloud")),
                    "allow_data": bool(m.get("allow_data")), "ctx": ai.ctx_tokens(m),
                    "last_at": r.get("last_at"), "works": r.get("works") or 0, "speed": api_ai.speed("charms", m)})
    return out


def _accessible(conn, pid: int) -> tuple[dict, dict, dict]:
    p, rows = _load(conn, pid)
    s = next(x for x in research.view(p, rows) if x["key"] == STEP)
    return p, rows, s


@router.get("/api/research/{pid}/charms")
def charms_view(pid: int):
    """u. adımının ekranı: form, dahil edilen eserler, geçerli değerler, modellerin yanıtları ve uyumu, modeller,
    görev durumu, son toplu kabul."""
    def run():
        with db.connect() as conn:
            p, rows, s = _accessible(conn, pid)
            fields = _fields(rows)
            works = _works(conn, pid)
            wids = [w["work_id"] for w in works]
            values, answers = _values(conn, pid, wids), _answers(conn, pid, wids)
            last = conn.execute("""SELECT batch, max(model) AS model, count(*) AS n FROM charms_values
                                    WHERE project_id = %s AND batch IS NOT NULL GROUP BY batch ORDER BY batch DESC LIMIT 1""",
                                (pid,)).fetchone()
            models = _models(conn, pid)
        keys = {f["key"] for f in fields}
        for w in works:
            v = values.get(w["work_id"]) or {}
            w["filled"] = sum(1 for k in keys if k in v)
        seen = sorted({m for by_f in answers.values() for by_m in by_f.values() for m in by_m})
        return {"fields": fields, "template": _step_data(rows, STEP).get("template") or charms.DEFAULT_TEMPLATE,
                "templates": [{"key": k, "label": v[0], "n": len(v[1])} for k, v in charms.TEMPLATES.items()],
                "works": works, "values": values, "answers": answers, "agree": _agree(answers), "models": models,
                "seen_models": seen, "last_batch": dict(last) if last else None, "accessible": s["accessible"]}
    out = _db_call(run)
    t = _task()
    out["task_other"] = bool(t and _task_pid(t) != pid)
    if not t or out["task_other"]:
        t = max((j for j in scan_jobs.values() if j.kind == "charms" and _task_pid(j) == pid), key=lambda j: j.started,
                default=None)
    out["task"] = t.snapshot() if t else None
    out["interrupted"] = None if t and t.state == "running" else api_ai.interrupted("charms", lambda pr: pr.get("research_id") == pid)
    return out


class ValueIn(BaseModel):
    work_id: int
    field: str = Field(..., max_length=60)
    value: str | None = Field(None, max_length=charms.VALUE_MAX)
    model: str | None = Field(None, max_length=200)   # modelin yanıtı “Kullan” ile alındıysa: model adıyla kaydedilir


@router.put("/api/research/{pid}/charms/value")
def charms_value(pid: int, body: ValueIn):
    """Bir eserin bir alanına geçerli değer (boş: silinir). Kullanıcının değeri; toplu kabulün geri alınmasında
    dokunulmaz (batch silinir)."""
    def run():
        with db.connect() as conn:
            _, rows, s = _accessible(conn, pid)
            if not s["accessible"]:
                raise HTTPException(409, "Önceki adımlar tamamlanmadan veri girilemez.")
            if body.field not in {f["key"] for f in _fields(rows)}:
                raise HTTPException(422, "Formda böyle bir alan yok; önce formu kaydedin.")
            w = next((x for x in _works(conn, pid) if x["work_id"] == body.work_id), None)
            if not w:
                raise HTTPException(404, "Eser s. adımında dahil edilenler arasında değil.")
            cur = (_values(conn, pid, [w["work_id"]]).get(w["work_id"]) or {}).get(body.field)
            rid = cur["record_id"] if cur else w["rid"]
            value = (body.value or "").strip()
            if not value:
                conn.execute("DELETE FROM charms_values WHERE project_id = %s AND record_id = %s AND field = %s",
                             (pid, rid, body.field))
                return {"value": None}
            src = "ai" if body.model else "user"
            conn.execute("""INSERT INTO charms_values (project_id, record_id, field, value, source, model)
                            VALUES (%s, %s, %s, %s, %s, %s)
                            ON CONFLICT (project_id, record_id, field) DO UPDATE SET value = EXCLUDED.value,
                              source = EXCLUDED.source, model = EXCLUDED.model, batch = NULL, prev = NULL, updated_at = now()""",
                         (pid, rid, body.field, value, src, body.model))
            return {"value": {"value": value, "source": src, "model": body.model}}
    return _db_call(run)


# --- yapay zekâ çıkarımı ---------------------------------------------------------------------------------------------
class AIIn(BaseModel):
    slot: int = Field(1, ge=1, le=3)
    limit: int | None = Field(None, ge=1, le=100_000)   # boş: yanıtı eksik eserlerin hepsi


def _missing(conn, pid: int, model: str, fields: list[dict], works: list[dict]) -> list[tuple[dict, list[dict]]]:
    """Modelin yanıtı eksik (ya da yanıtı geçersiz kalmış) alanları olan eserler: [(eser, eksik alanlar)]."""
    have = {(r["work_id"], r["field"]) for r in conn.execute("""SELECT y.work_id, a.field FROM charms_ai a
              JOIN records y ON y.id = a.record_id WHERE a.project_id = %s AND a.model = %s
               AND NOT ('no_answer' = ANY(a.flags))""", (pid, model))}
    out = []
    for w in works:
        miss = [f for f in fields if (w["work_id"], f["key"]) not in have]
        if miss:
            out.append((w, miss))
    return out


@router.post("/api/research/{pid}/charms/ai")
def charms_ai_start(pid: int, body: AIIn):
    m = next((x for x in api_ai.slot_models(api_ai.CHARMS_TASK) if x["slot"] == body.slot), None)
    if not m:
        raise HTTPException(409, f"Görev yönlendirme'de CHARMS satırının Model {body.slot} sütunu seçilmemiş "
                                 "(Admin > Ayarlar > Yapay zekâ).")
    if m.get("cloud") and not m.get("allow_data"):
        raise HTTPException(409, f"“{m['name']}” bulut sağlayıcısına kayıt verisi gönderme onayı verilmemiş (Admin > Ayarlar > Yapay zekâ).")
    running = _task()
    if running:
        if _task_pid(running) != pid:
            raise HTTPException(409, "Başka bir araştırmada veri çıkarımı sürüyor; bitmesini bekleyin.")
        return {"task": running.snapshot()}

    def run():
        with db.connect() as conn:
            p, rows, s = _accessible(conn, pid)
            if not s["accessible"]:
                raise HTTPException(409, "Önceki adımlar tamamlanmadan veri çıkarımı yapılamaz.")
            todo = _missing(conn, pid, m["model"], _fields(rows), _works(conn, pid))
            if not todo:
                raise HTTPException(409, f"Model {body.slot} ({m['model']}) bütün eserlerin bütün alanlarını yanıtlamış.")
            return p
    p = _db_call(run)
    api_ai.drop_interrupted("charms", lambda pr: pr.get("research_id") == pid)
    snap = _start_task("charms", {"research_id": pid, "provider": m["id"], "model": m["model"], "slot": body.slot,
                                  "limit": body.limit},
                       detail=f"{p['name'][:60]}: veri çıkarımı (Model {body.slot}: {m['name']} · {m['model']})", log=True)
    return {"task": snap}


@router.post("/api/research/{pid}/charms/ai/resume")
def charms_ai_resume(pid: int):
    running = _task()
    if running:
        if _task_pid(running) != pid:
            raise HTTPException(409, "Başka bir araştırmada veri çıkarımı sürüyor; bitmesini bekleyin.")
        return {"task": running.snapshot()}
    return {"task": api_ai.resume_interrupted("charms", lambda pr: pr.get("research_id") == pid)}


def _work_text(conn, rid: int) -> dict:
    return dict(conn.execute("""SELECT r.id, r.title, r.year, r.container,
               (SELECT y.meta->>'abstract' FROM records y WHERE y.work_id = r.work_id
                 ORDER BY length(COALESCE(y.meta->>'abstract', '')) DESC LIMIT 1) AS abstract,
               (SELECT f.text FROM fulltexts f JOIN records y ON y.id = f.record_id WHERE y.work_id = r.work_id
                 ORDER BY length(COALESCE(f.text, '')) DESC LIMIT 1) AS fulltext
          FROM records r WHERE r.id = %s""", (rid,)).fetchone())


class _Stop(Exception):
    pass


def _ask(p: dict, spec, item: dict | list, progress, cancelled, done: int, total: int, st: dict) -> dict:
    """Tek istek (bir ya da birkaç öğe; 4.4.19 atıf denetimi de kullanır); bağlantı kopukluğunda (en çok 1 saat) ve dakikalık sınırda bekler, geçici hatada yeniden dener.
    Günlük sınırda ya da art arda FAILS_MAX hatada _Stop."""
    waited, fails = 0, 0
    while True:
        if cancelled():
            raise _Stop(None)
        api_ai.pace(p, progress, cancelled, done, total, st.pop("first", False))
        try:
            return ai_layer.ask(api_ai.gateway, p, spec, item if isinstance(item, list) else [item], api_ai.cache,
                                keep_alive=ai.KEEP_ALIVE_TASK)
        except ai.ConnectError as e:
            if waited >= 3600:
                raise _Stop(f"Sağlayıcıya 60 dakikadır bağlanılamıyor: {e}")
            progress("Sağlayıcıya bağlanılamıyor (Ollama açık mı?); 1 dk sonra yeniden denenecek", done, total)
            for _ in range(60):
                if cancelled():
                    raise _Stop(None)
                time.sleep(1)
            waited += 60
        except ai.LimitReached as e:
            if e.retry_after is None:
                raise _Stop(str(e))
            progress(f"Dakikalık istek sınırı: {int(e.retry_after)} sn bekleniyor", done, total)
            end = time.time() + e.retry_after
            while time.time() < end and not cancelled():
                time.sleep(1)
        except ai.AIError as e:
            fails += 1
            if fails >= FAILS_MAX:
                raise _Stop(f"Art arda {FAILS_MAX} istek başarısız oldu: {e}")
            time.sleep(min(30, 2 ** fails))


@task("charms")
def _task_charms(params, progress, cancelled, state):
    """Seçilen modelle, yanıtı eksik eserlerin eksik alanlarını sorar; yanıtları charms_ai'ye yazar (model başına).
    İdempotent: yanıtı olan alan atlanır (yarıda kalırsa kalanlarla sürer)."""
    pid = params["research_id"]
    p = api_ai.provider(pid=params["provider"])
    p = {**p, "model": params.get("model") or p["model"]}
    t0, done, stop = time.time(), int(state.get("done") or 0), None
    progress("Yanıtı eksik eserler belirleniyor", done, 0)
    with db.connect() as conn:
        _, rows = _load(conn, pid)
        fields = _fields(rows)
        proto = research.effective_protocol(_step_data(rows, "question"), None)
        topic = _step_data(rows, "topic")
        todo = _missing(conn, pid, p["model"], fields, _works(conn, pid))
    if params.get("limit"):
        todo = todo[:max(0, params["limit"] - done)]
    total = done + len(todo)
    finder = _FtFinder(rows, [{"text": charms.query_text(f)} for f in fields], progress)
    col = {f["key"]: i for i, f in enumerate(fields)}
    st = {"first": True}
    asked = 0
    try:
        for w, miss in todo:
            if cancelled():
                break
            progress("Veri çıkarılıyor", done, total)
            with db.connect() as conn:
                x = _work_text(conn, w["rid"])
            parts, scores = finder.scored(x)
            dur, n_req = 0.0, 0
            out = []
            for i in range(0, len(miss), charms.FIELDS_PER_REQUEST):
                chunk = miss[i:i + charms.FIELDS_PER_REQUEST]
                spec = charms.spec(chunk, topic, proto)
                budget = max(2000, min(charms.TEXT_MAX, ai.input_budget(p, spec.item_tokens + 100)
                                       - len(spec.full_system()) - 3000))
                cols = [col[f["key"]] for f in chunk]
                passages = ft_passages.select(parts, [[row[c] for c in cols] for row in scores], budget) if parts else []
                item = charms.item_ask(x, passages)
                r = _ask(p, spec, item, progress, cancelled, done, total, st)
                dur += r.get("duration_s") or 0.0
                n_req += r["asked"]
                for a in charms.finalize(r["results"].get(x["id"]), chunk, item["sources"]):
                    flags = a["flags"] + ([] if a["answered"] else ["no_answer"])
                    out.append((pid, w["rid"], a["field"], p["model"], p["id"], charms.PROMPT_VERSION, a["value"],
                                a["quote"], a["quote_ok"], flags))
            if out:
                with db.connect() as conn, conn.cursor() as cur:
                    # bu eserde aynı modelin başka kayıttaki eski yanıtı kalmasın (temsilci kayıt değişmiş olabilir)
                    cur.execute("""DELETE FROM charms_ai a USING records y WHERE a.project_id = %s AND a.model = %s
                                     AND y.id = a.record_id AND y.work_id = %s AND a.record_id <> %s AND a.field = ANY(%s)""",
                                (pid, p["model"], w["work_id"], w["rid"], [o[2] for o in out]))
                    cur.executemany("""INSERT INTO charms_ai (project_id, record_id, field, model, provider, prompt_version,
                                         value, quote, quote_ok, flags) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                                       ON CONFLICT (project_id, record_id, field, model) DO UPDATE SET
                                         provider = EXCLUDED.provider, prompt_version = EXCLUDED.prompt_version,
                                         value = EXCLUDED.value, quote = EXCLUDED.quote, quote_ok = EXCLUDED.quote_ok,
                                         flags = EXCLUDED.flags, created_at = now()""", out)
            if n_req and dur and not api_ai.guard_slow("charms", p, dur, 1, progress, cancelled, done, total):
                api_ai.record_speed("charms", p, dur, 1)
            asked += n_req
            done += 1
            state["done"] = done
    except _Stop as e:
        stop = e.args[0]
    progress("Veri çıkarımı bitti", done, total)
    ai.unload(p)
    finder.unload()
    with db.connect() as conn:
        _event(conn, pid, STEP, "ai_extract", {"slot": params.get("slot"), "provider": p["name"], "model": p["model"],
                                              "works": done, "prompt_version": charms.PROMPT_VERSION, "stopped": stop})
    if stop and not done:
        raise RuntimeError(stop)
    return {"summary": f"{done} / {total} eserden veri çıkarıldı (Model {params.get('slot')}: {p['model']})."
                       + (f" {stop}" if stop else ""),
            "done": done, "total": total, "stopped": stop, "duration_s": round(time.time() - t0, 1),
            "cancelled": cancelled(), "requests": asked}


# --- modelin yanıtlarını geçerli değer olarak kabul (onayla, geri alınabilir) ---------------------------------------
class AcceptIn(BaseModel):
    model: str = Field(..., max_length=200)
    filter: str = Field("all", pattern="^(all|agree|verified)$")   # agree: modeller uyuşuyor; verified: alıntı ve sayı denetimi temiz
    scope: str = Field("empty", pattern="^(empty|all)$")            # empty: yalnızca değeri boş alanlar; all: üzerine yaz
    fields: list[str] | None = None
    work_ids: list[int] | None = None
    confirm: int | None = None                                       # önizlemedeki sayı (değiştiyse 409)


def _accept_plan(conn, pid: int, rows: dict, body: AcceptIn) -> list[tuple]:
    """[(eser, kayıt, alan, değer, önceki değer ya da None)]: kullanıcının girdiği değer scope=empty iken korunur."""
    fields = [f["key"] for f in _fields(rows)]
    if body.fields:
        fields = [f for f in fields if f in set(body.fields)]
    works = _works(conn, pid)
    if body.work_ids:
        works = [w for w in works if w["work_id"] in set(body.work_ids)]
    wids = [w["work_id"] for w in works]
    values, answers = _values(conn, pid, wids), _answers(conn, pid, wids)
    agree = _agree(answers)
    out = []
    for w in works:
        for f in fields:
            a = ((answers.get(w["work_id"]) or {}).get(f) or {}).get(body.model)
            if not a or not a["value"]:
                continue
            if body.filter == "agree" and (agree.get(w["work_id"]) or {}).get(f) is not True:
                continue
            if body.filter == "verified" and (not a["quote_ok"] or a["flags"]):
                continue
            cur = (values.get(w["work_id"]) or {}).get(f)
            if cur and (body.scope == "empty" or cur["value"] == a["value"]):
                continue
            out.append((w["work_id"], cur["record_id"] if cur else w["rid"], f, a["value"], cur))
    return out


@router.post("/api/research/{pid}/charms/accept/preview")
def charms_accept_preview(pid: int, body: AcceptIn):
    def run():
        with db.connect() as conn:
            _, rows = _load(conn, pid)
            plan = _accept_plan(conn, pid, rows, body)
        return {"n": len(plan), "works": len({x[0] for x in plan}), "overwrite": sum(1 for x in plan if x[4])}
    return _db_call(run)


@router.post("/api/research/{pid}/charms/accept")
def charms_accept(pid: int, body: AcceptIn):
    """Seçilen modelin yanıtlarını geçerli değer olarak yazar (kullanıcının onayıyla; source = ai, model adıyla).
    Önceki değer saklanır: son toplu kabul “Geri al” ile geri alınır."""
    def run():
        with db.connect() as conn:
            conn.execute("SELECT 1 FROM research_projects WHERE id = %s FOR UPDATE", (pid,))
            _, rows, s = _accessible(conn, pid)
            if not s["accessible"]:
                raise HTTPException(409, "Önceki adımlar tamamlanmadan veri girilemez.")
            plan = _accept_plan(conn, pid, rows, body)
            if body.confirm is not None and body.confirm != len(plan):
                raise HTTPException(409, "Sayılar değişti; önizlemeyi yenileyin.")
            if not plan:
                return {"changed": 0, "batch": None}
            batch = datetime.now().strftime("%Y%m%d%H%M%S%f")
            with conn.cursor() as cur:
                cur.executemany("""INSERT INTO charms_values (project_id, record_id, field, value, source, model, batch, prev)
                                   VALUES (%s, %s, %s, %s, 'ai', %s, %s, %s)
                                   ON CONFLICT (project_id, record_id, field) DO UPDATE SET value = EXCLUDED.value,
                                     source = 'ai', model = EXCLUDED.model, batch = EXCLUDED.batch, prev = EXCLUDED.prev,
                                     updated_at = now()""",
                                [(pid, rid, f, v, body.model, batch,
                                  Jsonb({k: cur[k] for k in ("value", "source", "model")}) if cur else None)
                                 for _, rid, f, v, cur in plan])
            _event(conn, pid, STEP, "ai_accept", {"model": body.model, "n": len(plan), "filter": body.filter,
                                                  "scope": body.scope, "batch": batch})
        log_event("research", "charms_accept", f"Veri çıkarımı: {body.model} modelinin {len(plan)} yanıtı geçerli değer "
                  "olarak kabul edildi", {"research_id": pid, "model": body.model, "n": len(plan), "batch": batch})
        return {"changed": len(plan), "batch": batch}
    return _db_call(run)


@router.post("/api/research/{pid}/charms/undo")
def charms_undo(pid: int):
    """Son toplu kabulü geri alır: o kabulde yazılan değerler önceki hâline döner (önceden boş olan alan silinir).
    Kabulden sonra elle değiştirilen değerlere dokunulmaz."""
    def run():
        with db.connect() as conn:
            conn.execute("SELECT 1 FROM research_projects WHERE id = %s FOR UPDATE", (pid,))
            row = conn.execute("""SELECT batch FROM charms_values WHERE project_id = %s AND batch IS NOT NULL
                                   ORDER BY batch DESC LIMIT 1""", (pid,)).fetchone()
            if not row:
                raise HTTPException(404, "Geri alınacak toplu kabul yok.")
            b = row["batch"]
            n_del = conn.execute("DELETE FROM charms_values WHERE project_id = %s AND batch = %s AND prev IS NULL",
                                 (pid, b)).rowcount
            n_up = conn.execute("""UPDATE charms_values SET value = prev->>'value', source = COALESCE(prev->>'source', 'user'),
                                     model = prev->>'model', batch = NULL, prev = NULL, updated_at = now()
                                    WHERE project_id = %s AND batch = %s""", (pid, b)).rowcount
            _event(conn, pid, STEP, "ai_accept_undo", {"batch": b, "n": n_del + n_up})
        log_event("research", "charms_undo", f"Veri çıkarımı: son toplu kabul geri alındı ({n_del + n_up} değer)",
                  {"research_id": pid, "batch": b})
        return {"restored": n_del + n_up}
    return _db_call(run)


@router.get("/api/research/{pid}/charms.csv")
def charms_csv(pid: int):
    """Geçerli değerler: eser başına bir satır, alan başına bir sütun (alan başlıklarıyla)."""
    def run():
        with db.connect() as conn:
            p, rows = _load(conn, pid)
            fields = _fields(rows)
            works = _works(conn, pid)
            values = _values(conn, pid, [w["work_id"] for w in works])
        return p, fields, works, values
    p, fields, works, values = _db_call(run)
    out = io.StringIO()
    wr = csv.writer(out)
    wr.writerow(["Work ID", "First author", "Year", "Title", "Journal", "DOI", *[f["label"] for f in fields]])
    for w in works:
        v = values.get(w["work_id"]) or {}
        wr.writerow([w["work_id"], w["first_author"] or "", w["year"] or "", w["title"] or "", w["container"] or "",
                     w["doi"] or "", *[(v.get(f["key"]) or {}).get("value", "") for f in fields]])
    return Response(out.getvalue(), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="charms_{pid}.csv"'})


def step_ctx(conn, pid: int, rows: dict) -> dict:
    """Adım kaydı için: dahil edilen eser, dolu hücre, hiç değeri olmayan eser sayısı ve görev sürüyor mu."""
    fields = _fields(rows)
    works = _works(conn, pid)
    values = _values(conn, pid, [w["work_id"] for w in works])
    keys = {f["key"] for f in fields}
    filled = {w["work_id"]: sum(1 for k in keys if k in (values.get(w["work_id"]) or {})) for w in works}
    t = _task()
    return {"works": len(works), "fields": len(fields), "cells": len(works) * len(fields),
            "filled": sum(filled.values()), "empty_works": sum(1 for n in filled.values() if not n),
            "running": bool(t and _task_pid(t) == pid)}
