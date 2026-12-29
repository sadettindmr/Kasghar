"""4.4.19 z. Makale yazımında atıf denetimi: yazılmış bölümlerdeki atıflı cümlelerin, atıf yapılan kaynakça
desteklenip desteklenmediğinin yapay zekâyla denetlenmesi (kurallar cite_check.py). Sonuç bölüm başına
research_writing.cite_check'te saklanır (bölüm metninin imzasıyla; metin değişince eskir). Kullanıcı sorunlu atıfı
kaldırır ya da uygun sayar; metne kendiliğinden dokunulmaz."""

from __future__ import annotations

import time
from datetime import datetime, timezone

from fastapi import APIRouter, HTTPException
from psycopg.types.json import Jsonb
from pydantic import BaseModel, Field

import ai
import api_ai
import cite_check
import writing
from api_charms import _Stop
from api_charms import _ask as _ask_retry
from api_charms import _fields as _charms_fields
from api_charms import _values as _charms_values
from api_research import _event, _load
from api_writing import _open, _plan, _refs_full, _sections, _settings, _step
from core import _db_call, _start_task, log_event, scan_jobs, task
from db import db

router = APIRouter()
KIND = "cite_check"


def running():
    return next((j for j in scan_jobs.values() if j.kind == KIND and j.state == "running"), None)


def last():
    return running() or max((j for j in scan_jobs.values() if j.kind == KIND), key=lambda j: j.started, default=None)


def view(secs: dict[str, dict]) -> dict[str, dict]:
    """Bölüm → denetim özeti (görünüm için): sayılar, eskidi mi, gösterilecek (sorunlu) çiftler."""
    out = {}
    for key, s in secs.items():
        c = s.get("cite_check")
        if not c:
            continue
        items = c.get("items") or []
        out[key] = {"model": c.get("model"), "checked_at": c.get("checked_at"), "counts": cite_check.counts(items),
                    "pairs": len(items), "stale": c.get("sig") != cite_check.sig(s.get("text") or ""),
                    "items": [{**x, "i": i} for i, x in enumerate(items) if x.get("verdict") in cite_check.FLAGGED
                              or x.get("verdict") is None]}
    return out


class CheckIn(BaseModel):
    sections: list[str] | None = Field(None, max_length=60)


@router.post("/api/research/{pid}/writing/cite-check")
def cite_check_run(pid: int, body: CheckIn):
    """Seçilen (yoksa yazılmış bütün) bölümlerin atıflarını denetler (arka plan görevi)."""
    import api_writing
    p = api_ai.provider(task=KIND)
    if not p.get("model"):
        raise HTTPException(409, f"“{p['name']}” sağlayıcısında model seçilmemiş (Admin > Ayarlar > Yapay zekâ).")
    if p.get("cloud") and not p.get("allow_data"):
        raise HTTPException(409, f"“{p['name']}” bulut sağlayıcısına kayıt verisi gönderme onayı verilmemiş (Admin > Ayarlar > Yapay zekâ).")
    if running() or api_writing._task():
        raise HTTPException(429, "Yazım ya da atıf denetimi sürüyor.")

    def run():
        with db.connect() as conn:
            proj, rows, step = _open(conn, pid)
            pl = _plan(proj, rows)
            if [k for k in body.sections or [] if k not in pl.by_key]:
                raise HTTPException(422, "Bilinmeyen bölüm.")
            n_refs = len(_settings(rows, step)["ref_ids"])
            secs = _sections(conn, pid)
            keys = [k for k in pl.keys if (not body.sections or k in body.sections) and (secs.get(k) or {}).get("text")]
            n = sum(len(cite_check.pairs(secs[k]["text"], n_refs)) for k in keys)
            if not n:
                raise HTTPException(409, "Denetlenecek atıf yok: seçilen bölümlerde atıflı cümle bulunmadı.")
            _event(conn, pid, step, "cite_check_run", {"sections": body.sections, "pairs": n, "model": p.get("model")})
            return proj, n
    proj, n = _db_call(run)
    params = {"research_id": pid, "provider": p["id"], "sections": body.sections}
    return {"pairs": n, "task": _start_task(KIND, params, log=True,
                                            detail=f"{proj['name'][:60]}: atıf denetimi ({p.get('model')})")}


def _ref_texts(conn, pid: int, rows: dict, ref_ids: list[int]) -> dict[int, dict]:
    """Numara → kaynak (başlık, özet, dahil edilen çalışmada veri çıkarımı değerleri) ve tam metin parçaları."""
    refs = _refs_full(conn, pid, ref_ids)
    inc = [r["work_id"] for r in refs if r.get("role") == "included"]
    fields = {f["key"]: f["label"] for f in _charms_fields(rows)} if inc else {}
    vals = _charms_values(conn, pid, inc) if inc else {}
    fts = {r["work_id"]: r["text"] for r in conn.execute(
        """SELECT DISTINCT ON (y.work_id) y.work_id, f.text FROM fulltexts f JOIN records y ON y.id = f.record_id
            WHERE y.work_id = ANY(%s) AND f.text IS NOT NULL ORDER BY y.work_id, length(f.text) DESC""",
        ([r["work_id"] for r in refs],))}
    out = {}
    for r in refs:
        v = vals.get(r["work_id"]) or {}
        ext = "; ".join(f"{fields.get(k, k)}: {x.get('value')}" for k, x in v.items() if (x.get("value") or "").strip())
        out[r["n"]] = {**r, "extracted": ext, "parts": cite_check.ref_parts(fts.get(r["work_id"]))}
    return out


def _save(pid: int, key: str, data: dict) -> None:
    with db.connect() as conn:
        conn.execute("UPDATE research_writing SET cite_check = %s WHERE project_id = %s AND section = %s",
                     (Jsonb(data), pid, key))


@task(KIND)
def _task_cite_check(params, progress, cancelled, state):
    """Bölüm bölüm çiftleri sorar; her bölüm bitince sonucu kaydeder. İdempotent: biten bölüm atlanır, önbellek aynı
    çifti (aynı cümle, aynı kaynak metni) yeniden sormaz."""
    pid, t0 = params["research_id"], time.time()
    p = api_ai.provider(pid=params["provider"])
    with db.connect() as conn:
        proj, rows = _load(conn, pid)
        pl = _plan(proj, rows)
        ref_ids = _settings(rows, _step(proj))["ref_ids"]
        refs = _ref_texts(conn, pid, rows, ref_ids)
        secs = _sections(conn, pid)
    want = params.get("sections")
    keys = [k for k in pl.keys if (not want or k in want) and (secs.get(k) or {}).get("text")
            and k not in state.get("done", [])]
    work = [(k, cite_check.pairs(secs[k]["text"], len(ref_ids))) for k in keys]
    work = [(k, ps) for k, ps in work if ps]
    total = min(cite_check.PAIRS_MAX, sum(len(ps) for _, ps in work))
    done, flagged, stop, st = int(state.get("pairs") or 0), 0, None, {"first": True}
    spec = cite_check.spec()
    try:
        for key, ps in work:
            if cancelled() or done >= total:
                break
            ps = ps[:max(0, total - done)]
            sec = pl.by_key[key]
            items = []
            for i in range(0, len(ps), cite_check.BATCH):
                if cancelled():
                    raise _Stop(None)
                progress(f"{sec['num']}. {sec['title']}", done, total)
                chunk = [(i + j, x) for j, x in enumerate(ps[i:i + cite_check.BATCH]) if x["n"] in refs]
                asks = [cite_check.item(f"c{j}", x["sentence"], refs[x["n"]], refs[x["n"]]["parts"]) for j, x in chunk]
                r = _ask_retry(p, spec, asks, progress, cancelled, done, total, st) if asks else {"results": {}}
                if r.get("asked") and r.get("duration_s") and not api_ai.guard_slow(
                        "citecheck", p, r["duration_s"], r["asked"], progress, cancelled, done, total):
                    api_ai.record_speed("citecheck", p, r["duration_s"], r["asked"])
                for j, x in chunk:
                    g = r["results"].get(f"c{j}") or {}
                    items.append({"sentence": x["sentence"], "n": x["n"], "verdict": g.get("verdict"),
                                  "reason": g.get("reason"), "quote": g.get("quote"), "quote_ok": g.get("quote_ok"),
                                  "downgraded": bool(g.get("downgraded")), "confidence": g.get("confidence")})
                done += len(chunk)
            flagged += sum(x["verdict"] in cite_check.FLAGGED or x["verdict"] is None for x in items)
            _save(pid, key, {"sig": cite_check.sig(secs[key]["text"]), "model": p.get("model"),
                             "prompt_version": cite_check.PROMPT_VERSION,
                             "checked_at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "items": items})
            state.setdefault("done", []).append(key)
            state["pairs"] = done
    except _Stop as e:
        stop = e.args[0]
    ai.unload(p)
    with db.connect() as conn:
        _event(conn, pid, _step(proj), "cite_check_done", {"pairs": done, "flagged": flagged, "model": p.get("model"),
                                                           "stopped": stop})
    if stop:
        log_event("download_errors", KIND, f"Araştırma #{pid} atıf denetimi: {stop}", {"research_id": pid}, "warn")
    msg = (f"{done} atıf denetlendi ({p.get('model')}); {flagged} atıf kontrol edilmeli." if not stop
           else f"Atıf denetimi durdu: {stop} ({done} atıf denetlendi).")
    if total < sum(len(ps) for _, ps in work):
        msg += f" İlk {cite_check.PAIRS_MAX} atıf denetlendi; kalanlar için bölümleri ayrı ayrı denetleyin."
    return {"summary": msg, "pairs": done, "flagged": flagged, "duration_s": round(time.time() - t0, 1),
            "cancelled": cancelled(), "error": stop}


class CiteIn(BaseModel):
    i: int = Field(..., ge=0)
    action: str = Field(..., pattern="^(remove|dismiss|undismiss)$")


@router.post("/api/research/{pid}/writing/{key}/cite")
def cite_action(pid: int, key: str, body: CiteIn):
    """Kullanıcının kararı: atıfı cümleden kaldır (remove) ya da uygun say (dismiss / undismiss)."""
    def run():
        with db.connect() as conn:
            proj, rows, step = _open(conn, pid)
            if key not in _plan(proj, rows).by_key:
                raise HTTPException(404, "Bilinmeyen bölüm.")
            row = conn.execute("""SELECT text, status, cite_check FROM research_writing
                                   WHERE project_id = %s AND section = %s FOR UPDATE""", (pid, key)).fetchone()
            c = (row or {}).get("cite_check") or {}
            items = c.get("items") or []
            if not 0 <= body.i < len(items):
                raise HTTPException(404, "Denetim sonucu bulunamadı.")
            x, text = items[body.i], row["text"]
            if body.action != "remove":
                x["dismissed"] = body.action == "dismiss"
            else:
                if row["status"] == "approved":
                    raise HTTPException(409, "Onaylı bölüm değiştirilemez: önce onayı kaldırın.")
                if c.get("sig") != cite_check.sig(text):
                    raise HTTPException(409, "Bölüm denetimden sonra değişti: atıfları yeniden denetleyin.")
                got = cite_check.remove(text, x["sentence"], x["n"])
                if not got:
                    raise HTTPException(409, "Cümle bölümde bulunamadı: atıfları yeniden denetleyin.")
                text, new = got
                old = x["sentence"]
                items.pop(body.i)
                for y in items:                       # aynı cümlenin diğer atıfları yeni cümleyle sürer
                    if y["sentence"] == old:
                        y["sentence"] = new
                text, issues = writing.validate(text, len(_settings(rows, step)["ref_ids"]))
                c["sig"] = cite_check.sig(text)
                conn.execute("UPDATE research_writing SET text = %s, issues = %s, updated_at = now() "
                             "WHERE project_id = %s AND section = %s", (text, Jsonb(issues), pid, key))
            c["items"] = items
            conn.execute("UPDATE research_writing SET cite_check = %s WHERE project_id = %s AND section = %s",
                         (Jsonb(c), pid, key))
            _event(conn, pid, step, f"cite_{body.action}", {"section": key, "n": x["n"], "verdict": x.get("verdict")})
            return {"key": key, "text": text}
    return _db_call(run)
