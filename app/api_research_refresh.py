"""Araştırmaya bağlı aramaların araştırmadan güncellenmesi (4.4.16): f. adımında bağlı literatür taramaları ve tek kaynak
aramaları yeniden indirilir. Yeniden indirme aynı arama kaydına yazar (var olan kayıtlar yeniden bağlanır, yeniler
eklenir, hiçbir kayıt silinmez); bu yüzden araştırma baştan çalışmaz: yalnızca g. Birleştirme güncellenmeli olur,
yeniden tamamlanınca yeni eserler eklenir (4.3.4 artımlı yazım) ve geride kaldıkları adımlardan "Yeni eserleri işle"
ile geçer (api_catchup). Dosyadan içe aktarma, araştırma kümesi ve etiket yeniden indirilemez.
"""

from __future__ import annotations

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

import research
from api_research import _detail, _event, _infos, _linked, _load
from core import (_db_call, _start_search_job, SearchRequest, cancel_auto_resume, jobs, log_event, settings_store)
from db import db
from sources import SOURCES

router = APIRouter()


def _ready(sid: str) -> tuple[bool, str | None]:
    src = SOURCES.get(sid)
    if not src or not src.searchable:
        return False, "Kaynak artık yok."
    ok, why = src.credentials_ready(settings_store.effective(src))
    return bool(ok), (None if ok else (why or "Kaynağın ayarı eksik."))


def _last_refresh(conn, pid: int) -> dict[str, str]:
    """Bağlı kümenin bu araştırmadan son güncellenme zamanı (olay geçmişinden)."""
    out: dict[str, str] = {}
    for r in conn.execute("SELECT at, data FROM research_events WHERE project_id = %s AND action = 'refresh' ORDER BY at",
                          (pid,)):
        for x in (r["data"] or {}).get("items") or []:
            if x.get("status") in ("started", "queued"):
                out[x["key"]] = r["at"].isoformat()
    return out


def _items(conn, pid: int, rows: dict) -> list[dict]:
    keys = _linked(rows)
    infos = _infos(conn, keys, light=True)
    last = _last_refresh(conn, pid)
    multis = {r["id"]: r for r in conn.execute("SELECT id, state, params, job_ids FROM multi_searches WHERE id = ANY(%s)",
                                               ([i for k, i in keys if k == "multi"],))}
    out = []
    for kind, ref in keys:
        key = research.source_key(kind, ref)
        info = infos.get(key)
        item = {"key": key, "kind": kind, "id": ref, "label": (info or {}).get("label") or key,
                "query": (info or {}).get("query"), "running": bool((info or {}).get("running")),
                "state": (info or {}).get("state"), "created_at": (info or {}).get("created_at"),
                "refreshed_at": last.get(key), "sources": [], "refreshable": False, "why": None}
        if not info:
            item["why"] = "Küme silinmiş."
        elif kind == "multi":
            m = multis.get(ref) or {}
            prev = [x.get("at") for x in (m.get("params") or {}).get("refetches") or [] if x.get("at")]
            if prev and (not item["refreshed_at"] or prev[-1] > item["refreshed_at"]):
                item["refreshed_at"] = prev[-1]   # Literatür taraması sayfasından yapılan yeniden indirme
            for sid in (m.get("job_ids") or {}):
                ok, why = _ready(sid)
                item["sources"].append({"id": sid, "name": SOURCES[sid].name if sid in SOURCES else sid,
                                        "ready": ok, "why": why})
            item["refreshable"] = any(s["ready"] for s in item["sources"])
            item["queued"] = m.get("state") == "queued"
            if not item["refreshable"]:
                item["why"] = "Taramanın kaynaklarının ayarı eksik." if item["sources"] else "Taramanın kaynak işi yok."
        elif kind == "search" and info["group"] == "search":
            sid = info["sources"][0]
            ok, why = _ready(sid)
            item["sources"] = [{"id": sid, "name": SOURCES[sid].name if sid in SOURCES else sid, "ready": ok, "why": why}]
            item["refreshable"], item["why"] = ok, why
        else:
            item["why"] = {"collection": "Araştırma kümesi yeniden indirilmez.", "tag": "Etiket yeniden indirilmez."}.get(
                kind, "Dosyadan içe aktarma yeniden indirilmez.")
        out.append(item)
    return out


@router.get("/api/research/{pid}/refresh")
def refresh_status(pid: int):
    """f. adımı: bağlı kümelerin yeniden indirilip indirilemeyeceği, kaynakları, son güncellenme zamanı."""
    def run():
        with db.connect() as conn:
            p, rows = _load(conn, pid)
            return {"items": _items(conn, pid, rows), "merge_state": (rows.get("merge") or {}).get("state")}
    return _db_call(run)


def _refetch_search(conn, sid: int) -> str:
    """Tek kaynak aramasını aynı arama kaydına baştan yeniden indirir (literatür taramasının yeniden indirmesi gibi).
    Önceki indirme işinin parametreleri (literatür taraması içindeyse uygunluk ölçütleri) korunur; artımlı
    (since) arama tam indirmeye döner. Dönüş: iş kimliği."""
    row = conn.execute("SELECT * FROM searches WHERE id = %s", (sid,)).fetchone()
    if not row:
        raise HTTPException(404, "Arama bulunamadı.")
    job = conn.execute("""SELECT id, params FROM jobs WHERE kind = 'search_db' AND progress->>'search_id' = %s
                          ORDER BY updated_at DESC LIMIT 1""", (str(sid),)).fetchone()
    try:
        if job and (job["params"] or {}).get("source") == row["source"]:
            req = SearchRequest(**{**job["params"], "since": None, "target": "db"})
        else:
            req = SearchRequest(source=row["source"], keywords=row["keywords"], from_year=row["from_year"],
                                to_year=row["to_year"], max_results=row["max_results"],
                                options=db.search_options(sid), target="db")
    except ValueError as e:
        raise HTTPException(422, f"Arama yeniden kurulamadı: {e}")
    jid = job["id"] if job else None
    if jid:
        old = jobs.get(jid)
        if old and old.state == "running":
            raise HTTPException(409, "Arama sürüyor.")
        cancel_auto_resume(jid)
    resume = {"search_id": sid, "position": 0, "written": 0, "new_records": row["new_count"] or 0,
              "excluded": {}, "source_state": None, "samples": {}}
    return _start_search_job(req, jid, resume).id


class RefreshIn(BaseModel):
    keys: list[str] = Field(min_length=1, max_length=100)


@router.post("/api/research/{pid}/refresh")
def refresh_run(pid: int, body: RefreshIn):
    """Seçilen bağlı kümeleri yeniden indirir. Literatür taraması: ayarı hazır bütün kaynakları (başka tarama
    sürüyorsa sıraya alınır); tek kaynak araması: aynı arama kaydına. Başlayan / sıraya alınan varsa g. Birleştirme
    güncellenmeli olur (sonraki adımlar geçerli kalır)."""
    import api_multi
    with db.connect() as conn:
        items = {x["key"]: x for x in _items(conn, pid, _load(conn, pid)[1])}
    unknown = [k for k in body.keys if k not in items]
    if unknown:
        raise HTTPException(422, "Araştırmaya bağlı olmayan küme: " + ", ".join(unknown))
    done = []
    for key in dict.fromkeys(body.keys):
        x = items[key]
        res = {"key": key, "label": x["label"], "status": "skipped", "message": x["why"]}
        if x["refreshable"] and x.get("queued"):
            res["message"] = "Yeniden indirme zaten sırada."
        elif x["refreshable"] and x["running"]:
            res["message"] = "İndirme sürüyor."
        elif x["refreshable"]:
            try:
                if x["kind"] == "multi":
                    r = api_multi.multi_refetch(x["id"], api_multi.MultiRefetch(
                        sources=[s["id"] for s in x["sources"] if s["ready"]]))
                    res.update(status="queued" if r.get("queued") else "started", message=None, sources=r["sources"])
                else:
                    with db.connect() as conn:
                        jid = _refetch_search(conn, x["id"])
                    res.update(status="started", message=None, job=jid)
            except HTTPException as e:
                res.update(status="error", message=str(e.detail))
        done.append(res)
    ok = [r for r in done if r["status"] in ("started", "queued")]

    def write():
        with db.connect() as conn:
            conn.execute("SELECT 1 FROM research_projects WHERE id = %s FOR UPDATE", (pid,))
            _, rows = _load(conn, pid)
            _event(conn, pid, "search", "refresh", {"items": done})
            if ok and (rows.get("merge") or {}).get("state") == "done":
                conn.execute("UPDATE research_steps SET state = 'stale', updated_at = now() "
                             "WHERE project_id = %s AND step = 'merge'", (pid,))
                _event(conn, pid, "search", "stale", {"steps": ["merge"]})
            conn.execute("UPDATE research_projects SET updated_at = now() WHERE id = %s", (pid,))
    _db_call(write)
    log_event("events", "research_refresh",
              f"Araştırma #{pid}: bağlı aramalar yeniden indiriliyor ({len(ok)} / {len(done)} küme)",
              {"research_id": pid, "items": done}, "info" if len(ok) == len(done) else "warn")
    return {**_db_call(_detail, pid), "refresh": {"items": done, "started": len(ok)}}
