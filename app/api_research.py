"""Araştırma sihirbazı uçları (/api/research). Adım kuralları research.py'de; burada okuma / yazma."""

from __future__ import annotations

import csv
import hashlib
import io
import json
import os
import threading
import time
from pathlib import Path
from typing import Any, Literal

from fastapi import APIRouter, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import Response
from psycopg.types.json import Jsonb
from pydantic import BaseModel, Field

import catalog
import ftmatch
import gold
import quality
import research
import textsearch
from core import (CHECKPOINT_TABLES, DERIVE_VERSION, GRAPH_TASKS, PREP_TASKS, _attach_pdf, _db_call, _start_task, enrich_jobs,
                  auto_maintain, fetch_jobs, jobs, log_event, run_exclusive, scan_jobs, start_graph_task, task)
from exportdir import export_dir
from fulltext import FulltextError, extract_pdf, fulltext_store
from db import RecordFilter
from db import GAPS, research_pool_sql as db_research_pool_sql
from db import db
from sources import SOURCES

router = APIRouter()


class ProjectIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)


class StepIn(BaseModel):
    data: dict[str, Any] = {}
    complete: bool = False


def _load(conn, pid: int) -> tuple[dict, dict]:
    p = conn.execute("SELECT * FROM research_projects WHERE id = %s", (pid,)).fetchone()
    if not p:
        raise HTTPException(404, "Araştırma bulunamadı.")
    rows = {r["step"]: r for r in conn.execute("SELECT * FROM research_steps WHERE project_id = %s", (pid,))}
    return dict(p), rows


def _list() -> list[dict]:
    with db.connect() as conn:
        projects = [dict(r) for r in conn.execute("SELECT * FROM research_projects ORDER BY updated_at DESC")]
        rows: dict[int, dict] = {}
        for r in conn.execute("SELECT * FROM research_steps"):
            rows.setdefault(r["project_id"], {})[r["step"]] = r
    out = []
    for p in projects:
        out.append({**p, **research.summary(p, rows.get(p["id"], {}))})
    return out


# --- bağlanabilen eser kümeleri (literatür taraması, arama, çalışma) -----------------------------------------

NOT_SEARCH = ("citation_network", "enrich_job")   # searches satırı ama gerçek arama değil


def _running_searches() -> set[int]:
    return {j.search_id for j in jobs.values() if j.state == "running" and j.search_id}


def _running_multis() -> set[int]:
    return {(j.persist or {}).get("params", {}).get("multi_id") for j in scan_jobs.values()
            if j.kind == "multi_search" and j.state == "running"}


def _source_name(sid: str) -> str:
    return SOURCES[sid].name if sid in SOURCES else sid


_counts_cache: dict[tuple, tuple] = {}
_counts_lock = threading.Lock()


def _multi_counts(conn, sids: list[int]) -> dict:
    """Literatür taramasının tekil kayıt / eser sayısı (büyük taramada ~4 sn; araştırma her açılışta istiyordu):
    imza = kayıt kümesi imzası (son kayıt no, eser ve kayıt sayısı; eserler birleşince değişir) + taramanın bağlantı
    sayısı (süren aramada artar)."""
    key = tuple(sorted(sids))
    sig = (db._records_sig(conn), conn.execute("SELECT count(*) AS n FROM search_records WHERE search_id = ANY(%s)",
                                               (list(key),)).fetchone()["n"])
    hit = _counts_cache.get(key)
    if hit and hit[0] == sig:
        return hit[1]
    with _counts_lock:   # eşzamanlı istekler aynı sayımı bir kez yapsın
        hit = _counts_cache.get(key)
        if hit and hit[0] == sig:
            return hit[1]
        return _multi_counts_compute(conn, key, sig)


def _saved(name: str, sig, compute):
    """Küçük sonuçların kalıcı önbelleği: app_state'te imzasıyla; uygulama yeniden başlayınca ağır sayım
    tekrarlanmaz (imza aynıysa). sig JSON'a çevrilebilir olmalı."""
    key, s = f"cache:{name}", json.dumps(sig, default=str)
    try:
        hit = json.loads(db.get_state(key) or "null")
    except ValueError:
        hit = None
    if hit and hit.get("sig") == s:
        return hit["value"]
    value = compute()
    db.set_state(key, json.dumps({"sig": s, "value": value}, default=str))
    return value


def _multi_counts_compute(conn, key: tuple, sig: tuple) -> dict:
    c = _saved("multi_counts:" + ",".join(map(str, key)), sig, lambda: dict(conn.execute("""SELECT count(DISTINCT sr.record_id) AS records, count(DISTINCT x.work_id) AS works
                             FROM search_records sr JOIN records x ON x.id = sr.record_id
                             WHERE sr.search_id = ANY(%s)""", (list(key),)).fetchone()))
    if len(_counts_cache) > 64:
        _counts_cache.clear()
    _counts_cache[key] = (sig, c)
    return c


def _infos(conn, keys: list[tuple], light: bool = False) -> dict[str, dict]:
    """Kaynak bilgileri (silinmişler sonuçta yoktur): etiket, kaynaklar, sorgu, yıllar, durum, kayıt / eser sayısı.
    light: aday listesi için hızlı sayım (yalnızca kayıt sayısı; eser sayısı bağlanınca hesaplanır)."""
    out: dict[str, dict] = {}
    by = {k: [i for kk, i in keys if kk == k] for k in research.SOURCE_KINDS}
    run_s, run_m = _running_searches(), _running_multis()
    if by["search"]:
        counts = ("(SELECT count(*) FROM search_records sr WHERE sr.search_id = s.id) AS records, NULL AS works" if light else
                  """(SELECT count(*) FROM search_records sr WHERE sr.search_id = s.id) AS records,
                     (SELECT count(DISTINCT x.work_id) FROM search_records sr JOIN records x ON x.id = sr.record_id
                      WHERE sr.search_id = s.id) AS works""")
        for r in conn.execute(f"""SELECT s.id, s.source, s.keywords, s.from_year, s.to_year, s.status, s.created_at,
                                         s.options, {counts} FROM searches s WHERE s.id = ANY(%s)""", (by["search"],)):
            imported = r["source"] == "import"
            out[research.source_key("search", r["id"])] = {
                "kind": "search", "id": r["id"], "group": "import" if imported else "search",
                "label": (f"Dosyadan içe aktarma #{r['id']}" if imported else f"{_source_name(r['source'])} #{r['id']}"),
                "sources": [r["source"]], "query": r["keywords"], "from_year": r["from_year"], "to_year": r["to_year"],
                "state": r["status"], "running": r["id"] in run_s, "created_at": r["created_at"],
                "records": r["records"], "works": r["works"], "search_ids": [r["id"]],
                "link": f"/library?search_id={r['id']}"}
    if by["multi"]:
        for r in conn.execute("SELECT id, keywords, params, state, search_ids, tag, created_at FROM multi_searches "
                              "WHERE id = ANY(%s)", (by["multi"],)):
            sids = [int(v) for v in (r["search_ids"] or {}).values() if v]
            if light:
                c = conn.execute("SELECT count(*) AS records, NULL AS works FROM search_records WHERE search_id = ANY(%s)",
                                 (sids,)).fetchone()
            else:
                c = _multi_counts(conn, sids)
            params = r["params"] or {}
            out[research.source_key("multi", r["id"])] = {
                "kind": "multi", "id": r["id"], "group": "multi", "label": f"Literatür taraması #{r['id']}",
                "sources": [e.get("id") for e in params.get("sources") or []], "query": r["keywords"],
                "from_year": params.get("from_year"), "to_year": params.get("to_year"), "state": r["state"],
                # 4.4.16 yeniden indirme sırada bekleyen tarama da sürüyor sayılır (birleştirme beklemeli)
                "running": r["id"] in run_m or r["state"] == "queued", "created_at": r["created_at"], "tag": r["tag"],
                "records": c["records"], "works": c["works"], "search_ids": sids, "link": f"/?run={r['id']}"}
    if by["collection"]:
        for r in conn.execute(
                """SELECT c.id, c.name, c.description, c.created_at,
                          (SELECT count(*) FROM research_collection_records cr WHERE cr.collection_id = c.id) AS records
                   FROM research_collections c WHERE c.id = ANY(%s)""", (by["collection"],)):
            out[research.source_key("collection", r["id"])] = {
                "kind": "collection", "id": r["id"], "group": "collection", "label": f"Araştırma kümesi: {r['name']}",
                "sources": [], "query": r["description"] or None, "from_year": None, "to_year": None, "state": "done",
                "running": False, "created_at": r["created_at"], "records": r["records"], "works": r["records"],
                "search_ids": [], "link": f"/library?collection_id={r['id']}"}
    if by["tag"]:
        facet = {x["value"]: x["count"] for x in (db.facets().get("tags") or [])} if light else {}
        for tag in by["tag"]:
            if light:
                if tag not in facet:
                    continue
                c = {"records": None, "works": facet[tag]}
            else:
                c = conn.execute(f"SELECT count(*) AS records, count(DISTINCT x.work_id) AS works FROM records x "
                                 f"WHERE x.work_id IN ({TAG_WORKS})", (tag,)).fetchone()
                if not c["works"]:
                    continue
            out[research.source_key("tag", tag)] = {
                "kind": "tag", "id": tag, "group": "tag", "label": f"Etiket: {tag}", "sources": [], "query": None,
                "from_year": None, "to_year": None, "state": "done", "running": False, "created_at": None,
                "records": c["records"], "works": c["works"], "search_ids": [], "link": f"/library?tag={tag}"}
    return out


TAG_WORKS = """SELECT r.work_id FROM record_edits e JOIN records r ON r.id = e.record_id
               WHERE e.field = 'tags' AND jsonb_typeof(e.value) = 'array' AND e.value ? %s"""


def _rows(conn, info: dict) -> list[tuple]:
    """Kümenin kayıtları: (kayıt, eser, kaynak)."""
    if info["kind"] == "collection":
        q, arg = ("SELECT x.id, x.work_id, x.source FROM research_collection_records cr JOIN records x "
                  "ON x.id = cr.record_id WHERE cr.collection_id = %s", info["id"])
    elif info["kind"] == "tag":   # etiket eser düzeyindedir: eserin tüm kayıtları
        q, arg = f"SELECT x.id, x.work_id, x.source FROM records x WHERE x.work_id IN ({TAG_WORKS})", info["id"]
    else:
        q, arg = ("SELECT DISTINCT x.id, x.work_id, x.source FROM search_records sr JOIN records x ON x.id = sr.record_id "
                  "WHERE sr.search_id = ANY(%s)", info["search_ids"])
    return [(r["id"], r["work_id"], r["source"]) for r in conn.execute(q, (arg,))]


def _linked(rows: dict) -> list[tuple[str, int]]:
    return research.parse_sources(((rows.get("search") or {}).get("data") or {}).get("sources"))


def _set_sql(info: dict, k: int) -> tuple[str, list]:
    """Kümenin tekil kayıtları SQL olarak (k, b = küme biti, rid, w, src) — _rows ile aynı küme, veritabanında."""
    b = f"{k} AS k, (1::bigint << {k}) AS b"
    if info["kind"] == "collection":
        return (f"SELECT {b}, x.id AS rid, x.work_id AS w, x.source AS src FROM research_collection_records cr "
                "JOIN records x ON x.id = cr.record_id WHERE cr.collection_id = %s", [info["id"]])
    if info["kind"] == "tag":
        return f"SELECT {b}, x.id AS rid, x.work_id AS w, x.source AS src FROM records x WHERE x.work_id IN ({TAG_WORKS})", [info["id"]]
    return (f"SELECT {b}, x.id AS rid, x.work_id AS w, x.source AS src FROM records x WHERE x.id IN "
            "(SELECT sr.record_id FROM search_records sr WHERE sr.search_id = ANY(%s))", [info["search_ids"]])


def _sets_cte(infos: dict, keys: list[str]) -> tuple[str, list]:
    """s(b, rid, w, src): kümelerin tekil kayıtları. Arama kümeleri (literatür taraması, tek arama) tek geçişte:
    search_records → (kayıt, küme biti) ve records bir kez okunur (eskiden küme başına records taranıyordu)."""
    parts, params, srch = [], [], []
    for i, k in enumerate(keys):
        if infos[k]["kind"] in ("collection", "tag"):
            q, p = _set_sql(infos[k], i)
            parts.append(f"(SELECT b, rid, w, src FROM ({q}) t)")
            params += p
        else:
            srch += [(int(sid), i) for sid in infos[k]["search_ids"]]
    if srch:
        vals = ", ".join(f"({sid}, (1::bigint << {i}))" for sid, i in srch)
        parts.insert(0, f"""(SELECT q.b, x.id AS rid, x.work_id AS w, x.source AS src
            FROM (SELECT sr.record_id, bit_or(kk.b) AS b FROM search_records sr
                  JOIN (VALUES {vals}) AS kk(sid, b) ON kk.sid = sr.search_id GROUP BY sr.record_id) q
            JOIN records x ON x.id = q.record_id)""")
    if not parts:
        parts = ["(SELECT 0::bigint AS b, 0::bigint AS rid, NULL::bigint AS w, NULL::text AS src WHERE false)"]
    return "s AS MATERIALIZED (" + " UNION ALL ".join(parts) + ")", params


_merge_cache: dict[int, tuple] = {}   # araştırma → (imza, özetler)


def _set_fingerprint(conn, infos: dict, keys: list[str]) -> tuple:
    """Kümelerin kayıt sayıları (süren aramada, kümeye kayıt eklenince değişir; ucuz sayımlar)."""
    out = []
    for k in keys:
        i = infos[k]
        if i["kind"] == "collection":
            q, a = "SELECT count(*) AS n FROM research_collection_records WHERE collection_id = %s", i["id"]
        elif i["kind"] == "tag":
            q, a = f"SELECT count(*) AS n FROM ({TAG_WORKS}) t", i["id"]
        else:
            q, a = "SELECT count(*) AS n FROM search_records WHERE search_id = ANY(%s)", i["search_ids"]
        out.append((k, conn.execute(q, (a,)).fetchone()["n"]))
    return tuple(out)


def _merge_masks(conn, pid: int, infos: dict, keys: list[str]) -> dict:
    """Birleştirme özetleri: eser maskesi → sayı, (veritabanı, kayıt maskesi) → sayı, küme → kayıt sayısı. Tek
    sorgu, kayıtlar Python'a taşınmaz (eskiden 1,1 milyon satır çekilip Python'da kümeleniyordu: ~15 sn). Kayıt kümesi
    imzası ve kümelerin kayıt sayılarıyla önbellekli; roller değişince yeniden hesaplanmaz."""
    sig = json.dumps([keys, list(db._records_sig(conn)), _set_fingerprint(conn, infos, keys)], default=str)
    hit = _merge_cache.get(pid)
    if hit and hit[0] == sig:
        return hit[1]
    try:   # uygulama yeniden başlayınca da (app_state'te saklı özet; küçük)
        saved = json.loads(db.get_state(f"merge_masks:{pid}") or "null")
    except ValueError:
        saved = None
    if saved and saved.get("sig") == sig:
        out = {"works": {int(m): n for m, n in saved["works"].items()},
               "recs": {(k.rsplit("|", 1)[0], int(k.rsplit("|", 1)[1])): n for k, n in saved["recs"].items()},
               "all_recs": {int(m): n for m, n in saved["all_recs"].items()}}
        _merge_cache[pid] = (sig, out)
        return out
    cte, params = _sets_cte(infos, keys)
    db.apply_tuning(conn)
    conn.execute("SET LOCAL work_mem = '128MB'")   # gruplamalar diske taşmasın (yalnızca bu işlemde)
    out = {"works": {}, "recs": {}, "all_recs": {}}
    for r in conn.execute(f"""WITH {cte},
            rm AS MATERIALIZED (SELECT rid, min(src) AS src, bit_or(b) AS m, bool_or(w IS NOT NULL) AS hw, min(w) AS w
                                FROM s GROUP BY rid),
            wm AS (SELECT w, bit_or(m) AS m FROM rm WHERE hw GROUP BY w)
        SELECT 'w' AS t, NULL AS src, m, count(*) AS n FROM wm GROUP BY m
        UNION ALL SELECT 'r', src, m, count(*) FROM rm WHERE hw GROUP BY src, m
        UNION ALL SELECT 'a', NULL, m, count(*) FROM rm GROUP BY m""", params):
        m, n = int(r["m"]), int(r["n"])
        if r["t"] == "w":
            out["works"][m] = n
        elif r["t"] == "r":
            out["recs"][(r["src"] or "", m)] = n
        else:
            out["all_recs"][m] = n
    if len(_merge_cache) > 16:
        _merge_cache.clear()
    _merge_cache[pid] = (sig, out)
    db.set_state(f"merge_masks:{pid}", json.dumps({"sig": sig, "works": out["works"], "all_recs": out["all_recs"],
                                                  "recs": {f"{s}|{m}": n for (s, m), n in out["recs"].items()}}))
    return out


def _merge(conn, rows: dict, roles: dict, pid: int | None = None) -> tuple[list[str], dict]:
    keys = _linked(rows)
    infos = _infos(conn, keys, light=True)
    sk = [k for k in (research.source_key(*x) for x in keys) if k in infos]
    if len(sk) > research.MASK_MAX or pid is None:   # çok sayıda küme: eski yol (kayıtlar Python'da)
        sets = {k: {"rows": _rows(conn, infos[k]), "label": infos[k]["label"]} for k in sk}
        counts = research.merge_counts(sets, {k: roles.get(k, "union") for k in sets})
    else:
        mk = _merge_masks(conn, pid, infos, sk)
        counts = research.merge_from_masks(sk, {k: infos[k]["label"] for k in sk}, roles, mk["works"], mk["recs"],
                                           mk["all_recs"])
        counts["_sql"] = (infos, sk)
    counts["_running"] = [v["label"] for v in infos.values() if v["running"]]
    return sk, counts


def _research_years(rows: dict) -> tuple:
    q = (rows.get("question") or {}).get("data") or {}
    return q.get("year_from"), q.get("year_to")


def _research_query(rows: dict) -> str:
    return ((rows.get("keywords") or {}).get("data") or {}).get("query") or ""


def _coverage(conn, rows: dict) -> list[dict]:
    """Kaynak başına bağlı aramalar: araştırma sorgusuyla aynı sorgu mu, kapsanmayan yıllar. Literatür taramasını
    yalnızca eksik kaynaklarla başlatmak için (ek arama maliyeti düşer)."""
    keys = _linked(rows)
    infos = _infos(conn, keys, light=True)
    sids = sorted({i for v in infos.values() for i in v["search_ids"]})
    rq = catalog.normalize_query(_research_query(rows))
    want = _research_years(rows)
    per: dict[str, list] = {}
    if sids:
        for r in conn.execute("SELECT id, source, keywords, from_year, to_year FROM searches WHERE id = ANY(%s)", (sids,)):
            per.setdefault(r["source"], []).append(r)
    out = []
    for sid, src in SOURCES.items():
        if not src.searchable:
            continue
        mine = per.get(sid, [])
        same = [r for r in mine if catalog.normalize_query(r["keywords"]) == rq]
        missing = research.missing_years(want, [(r["from_year"], r["to_year"]) for r in same]) if same else None
        out.append({"source": sid, "name": src.name, "linked": len(mine), "same_query": len(same),
                    "missing_years": missing, "covered": bool(same) and not missing})
    return out


_work_count_cache: dict[int, tuple] = {}


def _research_work_count(conn, pid: int) -> int:
    """Araştırmanın eser sayısı (586 bin eserde ~1 sn; her açılışta isteniyordu): kayıt kümesi imzası + araştırmanın kayıt
    sayısıyla önbellekli."""
    sig = (db._records_sig(conn), conn.execute("SELECT count(*) AS n FROM research_records WHERE project_id = %s",
                                               (pid,)).fetchone()["n"])
    hit = _work_count_cache.get(pid)
    if hit and hit[0] == sig:
        return hit[1]
    n = _saved(f"research_works:{pid}", sig, lambda: conn.execute(
        "SELECT count(DISTINCT x.work_id) AS n FROM research_records rr JOIN records x ON x.id = rr.record_id "
        "WHERE rr.project_id = %s", (pid,)).fetchone()["n"])
    _work_count_cache[pid] = (sig, n)
    return n


def _detail(pid: int) -> dict:
    with db.connect() as conn:
        p, rows = _load(conn, pid)
        events = [dict(r) for r in conn.execute(
            "SELECT id, step, action, data, at FROM research_events WHERE project_id = %s ORDER BY id DESC LIMIT 100",
            (pid,))]
        linked = _linked(rows)
        infos = _infos(conn, linked) if linked else {}
        works = _research_work_count(conn, pid)
    steps = research.view(p, rows)
    for s in steps:   # e adımında bağlı kümelerin güncel bilgisi (silinmişler "missing")
        if s["key"] == "search":
            s["linked"] = [infos.get(research.source_key(k, i)) or {"kind": k, "id": i, "missing": True}
                           for k, i in linked]
    return {**p, "steps": steps, "current": research.current_step(steps), "summary": research.summary(p, rows),
            "events": events, "works": works}


def _event(conn, pid: int, step: str | None, action: str, data: Any = None) -> None:
    conn.execute("INSERT INTO research_events (project_id, step, action, data) VALUES (%s, %s, %s, %s)",
                 (pid, step, action, Jsonb(data) if data is not None else None))


@router.get("/api/research/catalog")
def research_catalog():
    return research.catalog()


@router.get("/api/research")
def list_research():
    return _db_call(_list)


@router.get("/api/research/pools")
def research_pools():
    """Kütüphane'nin "Araştırma havuzu" süzgeci için araştırmalar ve havuzdaki eser sayısı."""
    def run():
        with db.connect() as conn:
            return [dict(r) for r in conn.execute(
                """SELECT p.id, p.name, (SELECT count(*) FROM research_pool rp
                                         WHERE rp.project_id = p.id AND rp.state = 'in') AS works
                   FROM research_projects p ORDER BY p.updated_at DESC""")]
    return _db_call(run)


@router.post("/api/research")
def create_research(body: ProjectIn):
    def run():
        with db.connect() as conn:
            pid = conn.execute("INSERT INTO research_projects (name) VALUES (%s) RETURNING id",
                               (body.name.strip(),)).fetchone()["id"]
            _event(conn, pid, None, "created", {"name": body.name.strip()})
        return pid
    pid = _db_call(run)
    log_event("events", "research_create", f"Araştırma oluşturuldu: {body.name.strip()}", {"id": pid})
    return {"id": pid}


@router.get("/api/research/{pid}")
def get_research(pid: int):
    return _db_call(_detail, pid)


@router.put("/api/research/{pid}")
def rename_research(pid: int, body: ProjectIn):
    def run():
        with db.connect() as conn:
            p, _ = _load(conn, pid)
            conn.execute("UPDATE research_projects SET name = %s, updated_at = now() WHERE id = %s",
                         (body.name.strip(), pid))
            _event(conn, pid, None, "renamed", {"from": p["name"], "to": body.name.strip()})
    _db_call(run)
    return _db_call(_detail, pid)


@router.put("/api/research/{pid}/steps/{step}")
def save_step(pid: int, step: str, body: StepIn):
    def run():
        with db.connect() as conn:
            conn.execute("SELECT 1 FROM research_projects WHERE id = %s FOR UPDATE", (pid,))
            p, rows = _load(conn, pid)
            ctx, final, data = None, None, body.data
            if step == "search":
                ctx = {"sources": _infos(conn, research.parse_sources(body.data.get("sources"))),
                       "types": research.source_types(rows)}
            elif step == "merge":
                roles = body.data.get("roles") if isinstance(body.data.get("roles"), dict) else {}
                keys, counts = _merge(conn, rows, roles, pid)
                ctx, final = {"keys": keys, "counts": counts, "running": counts["_running"]}, counts
            elif step == "filter":   # 4.1.2 h. ön eleme (B2): Retraction Watch alt adımı + tek filtre kuralı
                try:
                    crit = research.screen_criteria(body.data.get("criteria") or {})
                except research.StepError as e:
                    raise HTTPException(e.status, str(e))
                screened = _screen_cached(conn, pid, rows, crit, keep_gold=bool(body.data.get("keep_gold")))
                ctx = {**_prep_ctx(conn, pid, step=step), "counts": screened["counts"]}
            elif step in research.STEP_SUBS:   # i / k / l / m: alt adımların durumu
                ctx = _prep_ctx(conn, pid, step=step)
            elif step == "edit":
                ctx = {"metrics": _prep_metrics(conn, pid)}
                if body.complete:   # 4.3.2 (B10) havuzun son hâli: değiştiyse yeni sürüm
                    ctx["pool_version"] = pool_freeze(conn, pid)
            elif step in research.STAGE_OF_STEP and step not in research.AUTO_STAGES.values():
                ctx = _stage_ctx(conn, pid, step)
            elif step == "prisma":
                ctx = {"prisma": _prisma(conn, pid, rows)}
            elif step == "charms":   # 4.4.1 u. veri çıkarımı
                import api_charms
                ctx = api_charms.step_ctx(conn, pid, rows)
            elif step == "rob":   # 4.4.5 ü. yanlılık riski
                import api_probast
                ctx = api_probast.step_ctx(conn, pid, {**rows, "rob": {"data": body.data}})
            elif step == "refpool":   # 4.4.2 v. referans havuzu
                import api_refpool
                ctx = api_refpool.step_ctx(conn, pid)
            elif step == "ref_fulltext":   # 4.4.3 w. eksik tam metinler
                import api_reffiles
                ctx = api_reffiles.step_ctx(conn, pid, rows)
            elif step == "base_articles":   # 4.4.3 x. base makaleler
                import api_reffiles
                ctx = api_reffiles.base_ctx(conn, pid)
            elif step == "ref_scores":   # 4.4.3 y. kaynak puanları
                import api_refscores
                ctx = api_refscores.step_ctx(conn, pid)
            elif step in ("writing", "writing_original"):   # 4.4.3 z. makale yazımı (4.4.4 araştırma makalesi)
                import api_writing
                ctx = api_writing.step_ctx(conn, pid, rows)
            elif step == "topic_ai":   # 3.1.12 n. Konu benzerliği
                import api_topic_sim
                try:
                    ctx = api_topic_sim.step_ctx(conn, pid, rows, body.data)
                except research.StepError as e:
                    raise HTTPException(e.status, str(e))
            elif step == "topic_screen":   # 4.1.4 j. anahtar kelime taraması (B4), kontrol noktası A
                # kaçak denetimi yalnızca kendi uçlarıyla yazılır (istekteki leak alınmaz)
                data = {**body.data, "leak": ((rows.get(step) or {}).get("data") or {}).get("leak")}
                crit = _kw_criteria(rows, data.get("criteria"))
                # taslakta ağır hesap yapılmaz; tamamlarken dizin durumu taze okunur
                kw = _kw_screen(conn, pid, crit, keep_gold=bool(data.get("keep_gold"))) if body.complete and crit["groups"] else None
                ctx = _kw_ctx(conn, pid, rows, crit, kw, fresh=body.complete)
            try:
                res = research.save(p, rows, step, data, body.complete, ctx)
            except research.StepError as e:
                raise HTTPException(e.status, str(e))
            if step == "search" and _incremental_search(rows, res["data"]):
                # 4.3.4 artımlı işleme: yalnızca arama eklendi; g. yeniden birleştirilir, sonraki adımlar geçerli kalır
                # (yeni eserler geride kaldıkları adımlardan "Yeni eserleri işle" ile geçer)
                res["stale"] = [k for k in res["stale"] if k == "merge"]
            if step == "merge" and body.complete:
                import api_merge_history
                api_merge_history.seed(conn, pid, rows)   # 4.4.17 önceki birleştirme sürüm olarak kalsın
                written = _write_works(conn, pid, rows, final)
                if res["stale"] and not written["removed"] and _chain_started(rows):
                    res["stale"] = []
                    _event(conn, pid, step, "incremental", written)
                api_merge_history.record(conn, pid, res["data"].get("roles") or {}, res["data"].get("counts"))
            if step == "filter" and body.complete:
                # kontrol noktası: önceki onayla çıkarılanlar geri alınır, kararlar yazılır, dışlananlar çalışma
                # tablosundan çıkarılır (geri getirme: kullanıcının "dahil" kararı)
                _checkpoint_restore(conn, pid, step)
                if screened["gold_keep"]:
                    db.insert_decisions(conn, [(pid, rid, "auto", "include", "user", True, "Gold set: kept at checkpoint")
                                               for rid in screened["gold_keep"]], "update")
                _write_stage(conn, pid, "auto", screened["auto"])
                res["data"]["checkpoint"] = {"removed": _checkpoint_remove(conn, pid, step)}
            if step == "language" and body.complete:   # dil elemesi (aşama lang)
                _write_stage(conn, pid, "lang", _lang_stage(conn, pid, rows)["auto"])
            if step == "topic_screen" and body.complete:   # kontrol noktası A (h. ile aynı düzen)
                _checkpoint_restore(conn, pid, step)
                if kw["gold_keep"]:
                    db.insert_decisions(conn, [(pid, rid, "topic", "include", "user", True, "Gold set: kept at checkpoint")
                                               for rid in kw["gold_keep"]], "update")
                _write_stage(conn, pid, "topic", kw["auto"])
                res["data"]["checkpoint"] = {"removed": _checkpoint_remove(conn, pid, step)}
            if step == "topic_ai" and body.complete:   # onaylanan eşikle (atlanırsa otomatik karar yok); kontrol noktası B
                _checkpoint_restore(conn, pid, step)
                if not res["data"].get("skipped") and ctx.get("gold_keep"):   # 4.2.3 eşiğin altındaki altın set eserleri
                    db.insert_decisions(conn, [(pid, rid, "sim", "include", "user", True, "Gold set: kept below the similarity threshold")
                                               for rid in ctx["gold_keep"]], "update")
                _write_stage(conn, pid, "sim", [] if res["data"].get("skipped") else ctx["auto"])
                res["data"]["checkpoint"] = {"removed": _checkpoint_remove(conn, pid, step)}
            if body.complete and step in research.CHAIN:   # 4.3.4 eserlerin geçtiği adım (artımlı işleme)
                progress_advance(conn, pid, research.view(p, rows), step)
            if body.complete and research.STEP_KEYS.index(step) >= research.STEP_KEYS.index("merge"):
                # 4.1.0 adımın anlık PRISMA istatistiği (v4 tasarımı §4): adım yeniden tamamlanınca yenilenir, eskisi olay
                # geçmişinde ("completed") kalır
                res["data"]["prisma_snapshot"] = prisma_snapshot(conn, pid)
            conn.execute(
                """INSERT INTO research_steps (project_id, step, state, data, updated_at, completed_at)
                   VALUES (%s, %s, %s, %s, now(), CASE WHEN %s = 'done' THEN now() END)
                   ON CONFLICT (project_id, step) DO UPDATE SET state = EXCLUDED.state, data = EXCLUDED.data,
                     updated_at = now(),
                     completed_at = CASE WHEN EXCLUDED.state = 'done' AND %s THEN now()
                                         WHEN EXCLUDED.state = 'done' THEN research_steps.completed_at END""",
                (pid, step, res["state"], Jsonb(res["data"]), res["state"], body.complete))
            if res["stale"]:
                conn.execute("UPDATE research_steps SET state = 'stale', updated_at = now() "
                             "WHERE project_id = %s AND step = ANY(%s)", (pid, res["stale"]))
                _event(conn, pid, step, "stale", {"steps": res["stale"]})
            if body.complete:
                _event(conn, pid, step, "completed", res["data"])
            elif res["changed"] and (rows.get(step) or {}).get("state") in ("done", "stale"):
                _event(conn, pid, step, "changed", res["data"])
            if step == "type":
                conn.execute("UPDATE research_projects SET kind = %s, design = %s WHERE id = %s",
                             (res["kind"], res["design"], pid))
            conn.execute("UPDATE research_projects SET updated_at = now() WHERE id = %s", (pid,))
            return res
    res = _db_call(run)
    cp = (res.get("data") or {}).get("checkpoint") if body.complete else None
    if cp:   # 4.4.28 işlem kaydedildikten sonra (VACUUM işlem içinde çalışmaz)
        auto_maintain("Araştırma kontrol noktası", cp.get("removed") or 0, CHECKPOINT_TABLES, "eser")
    return {**_db_call(_detail, pid), "stale": res["stale"]}


def _write_works(conn, pid: int, rows: dict, counts: dict) -> dict:
    """Birleştirmenin sonucu: eser başına temsilci kayıt (bağlı kümelerdeki en küçük kimlikli kayıt). maskelerle
    tek sorguda, veritabanında (counts["_sql"]); çok kümede eski yol (counts["_final"]). 4.3.4: farkla yazılır (önce
    yeniler eklenir, sonra artık olmayanlar silinir): havuzda kalan eserin satırı ve geçtiği adım (step_done) korunur.
    Dönüş: {added, removed} (araştırmaya giren / araştırmadan çıkan eser sayısı)."""
    db.apply_tuning(conn)
    conn.execute("CREATE TEMP TABLE IF NOT EXISTS _rw (rid BIGINT PRIMARY KEY) ON COMMIT DROP")
    conn.execute("DELETE FROM _rw")
    if "_sql" in counts:
        infos, keys = counts["_sql"]
        mk = counts["_masks"]
        cte, params = _sets_cte(infos, keys)
        conn.execute("SET LOCAL work_mem = '128MB'")
        conn.execute(f"""WITH {cte}, wm AS (SELECT w, bit_or(b) AS m, min(rid) AS rid FROM s WHERE w IS NOT NULL GROUP BY w)
            INSERT INTO _rw (rid) SELECT DISTINCT rid FROM wm WHERE (m & %s) <> 0 AND (m & %s) = %s AND (m & %s) = 0""",
                     params + [mk["U"], mk["I"], mk["I"], mk["E"]])
    else:
        final = counts["_final"]
        reps: dict[int, int] = {}
        infos = _infos(conn, _linked(rows))
        for info in infos.values():
            for rid, w, _ in _rows(conn, info):
                if w in final and (w not in reps or rid < reps[w]):
                    reps[w] = rid
        conn.execute("INSERT INTO _rw (rid) SELECT unnest(%s::bigint[])", (sorted(reps.values()),))
    return _apply_rw(conn, pid)


def _apply_rw(conn, pid: int) -> dict:
    """Araştırmanın eserlerini geçici _rw (temsilci kayıtlar) tablosuna farkla eşitler (_write_works, 4.4.17
    birleştirme sürümüne dönme). Dönüş: {added, removed} (eser sayısı)."""
    conn.execute("ANALYZE _rw")
    old = conn.execute("SELECT count(*) AS n FROM research_pool WHERE project_id = %s", (pid,)).fetchone()["n"]
    conn.execute("""INSERT INTO research_records (project_id, record_id)
                    SELECT %s, rid FROM _rw WHERE NOT EXISTS (SELECT 1 FROM research_records rr
                                                              WHERE rr.project_id = %s AND rr.record_id = _rw.rid)""",
                 (pid, pid))
    mid = conn.execute("SELECT count(*) AS n FROM research_pool WHERE project_id = %s", (pid,)).fetchone()["n"]
    conn.execute("""DELETE FROM research_records rr WHERE rr.project_id = %s
                    AND NOT EXISTS (SELECT 1 FROM _rw WHERE _rw.rid = rr.record_id)""", (pid,))
    new = conn.execute("SELECT count(*) AS n FROM research_pool WHERE project_id = %s", (pid,)).fetchone()["n"]
    return {"added": mid - old, "removed": mid - new}


def _incremental_search(rows: dict, data: dict) -> bool:
    """f. adımında yalnızca arama eklendiyse (önceki kaynakların hepsi duruyor) ve hazırlık adımlarına başlandıysa."""
    old = ((rows.get("search") or {}).get("data") or {}).get("sources") or []
    new = data.get("sources") if isinstance(data.get("sources"), list) else []
    key = lambda x: json.dumps(x, sort_keys=True)   # noqa: E731
    return bool(old) and _chain_started(rows) and {key(x) for x in old} <= {key(x) for x in new}


def _chain_started(rows: dict) -> bool:
    return any((rows.get(k) or {}).get("state") in ("done", "stale") for k in research.CHAIN)


CHAIN_ARR = "%(chain)s::text[]"


def progress_ensure(conn, pid: int, steps: list[dict]) -> None:
    """4.3.4'ten önce ilerlemiş araştırmalar (ya da yedekten dönen havuz): hiçbir eserde step_done yoksa havuzdaki
    eserler kesintisiz tamamlanmış son adımı geçmiş sayılır."""
    last = research.chain_last(steps)
    if not last:
        return
    if conn.execute("SELECT 1 FROM research_pool WHERE project_id = %s AND step_done IS NOT NULL LIMIT 1", (pid,)).fetchone():
        return
    conn.execute("UPDATE research_pool SET step_done = %s WHERE project_id = %s AND state = 'in'", (last, pid))


def progress_advance(conn, pid: int, steps: list[dict], step: str) -> None:
    """Adım tamamlandı: zincirde önceki adımı geçmiş (ilk adımda: henüz geçmemiş) havuzdaki eserler bu adımı geçer.
    Önceki adımı geçmemiş eserler (sonradan eklenenler) geride kalır."""
    progress_ensure(conn, pid, steps)
    prev = research.chain_prev(steps, step)
    pos = lambda k: research.chain_pos(k) + 1   # noqa: E731  (array_position 1'den; boş = 0)
    conn.execute(f"""UPDATE research_pool SET step_done = %(step)s WHERE project_id = %(pid)s AND state = 'in'
                     AND COALESCE(array_position({CHAIN_ARR}, step_done), 0) < %(s)s
                     AND COALESCE(array_position({CHAIN_ARR}, step_done), 0) >= %(p)s""",
                 {"step": step, "pid": pid, "chain": research.CHAIN, "s": pos(step), "p": pos(prev) if prev else 0})


class MergeIn(BaseModel):
    roles: dict[str, str] = {}


@router.post("/api/research/{pid}/merge/preview")
def merge_preview(pid: int, body: MergeIn):
    """f. adımı: rollere göre birleştirmenin sayıları (kaydetmeden)."""
    def run():
        with db.connect() as conn:
            _, rows = _load(conn, pid)
            _, counts = _merge(conn, rows, body.roles, pid)
        for k in ("_final", "_sql", "_masks"):
            counts.pop(k, None)
        counts["running"] = counts.pop("_running")
        return counts
    return _db_call(run)


CAND_GROUPS = ("multi", "search", "import", "collection", "tag")


@router.get("/api/research/{pid}/candidates")
def candidates(pid: int, group: str | None = None):
    """f. adımı: bağlanabilecek kümeler. Her zaman tür başına sayı (counts), araştırmanın sorgusu / yılları ve kaynak
    başına kapsam; group verilirse o türün öğeleri (multi: literatür taraması, search: tek kaynak araması, import:
    dosyadan içe aktarma, tag: Kütüphane etiketi). Aramalar araştırma sorgusuna benzerliğe göre sıralı;
    sayımlar hafiftir (eser sayısı bağlanınca hesaplanır)."""
    if group is not None and group not in CAND_GROUPS:
        raise HTTPException(422, "Bilinmeyen tür.")

    def run():
        with db.connect() as conn:
            p, rows = _load(conn, pid)
            linked = {research.source_key(k, i) for k, i in _linked(rows)}
            rq = _research_query(rows)
            nq = catalog.normalize_query(rq)
            c = conn.execute("""SELECT (SELECT count(*) FROM multi_searches) AS multi,
                                       (SELECT count(*) FROM searches WHERE source <> 'import' AND NOT (options ?| %s)) AS search,
                                       (SELECT count(*) FROM searches WHERE source = 'import') AS import""", (list(NOT_SEARCH),)).fetchone()
            counts = {**dict(c), "collection": conn.execute("SELECT count(*) AS n FROM research_collections").fetchone()["n"]}
            keys: list[tuple] = []
            if group == "multi":
                keys = [("multi", r["id"]) for r in conn.execute("SELECT id FROM multi_searches ORDER BY id DESC LIMIT 300")]
            elif group in ("search", "import"):
                op = "=" if group == "import" else "<>"
                keys = [("search", r["id"]) for r in conn.execute(
                    f"SELECT id FROM searches WHERE source {op} 'import' AND NOT (options ?| %s) ORDER BY id DESC LIMIT 500",
                    (list(NOT_SEARCH),))]
            elif group == "collection":
                keys = [("collection", r["id"]) for r in conn.execute(
                    "SELECT id FROM research_collections ORDER BY updated_at DESC LIMIT 300")]
            elif group == "tag":
                keys = [("tag", x["value"]) for x in (db.facets().get("tags") or [])][:300]
            part_of = {}
            if group in ("search", "import"):
                for r in conn.execute("SELECT id, search_ids FROM multi_searches"):
                    for v in (r["search_ids"] or {}).values():
                        if v:
                            part_of[int(v)] = r["id"]
            infos = _infos(conn, keys, light=True) if keys else {}
            coverage = _coverage(conn, rows)
        items = []
        for key, info in infos.items():
            q = (info.get("query") or "") if info["group"] in ("multi", "search") else ""
            items.append({**info, "key": key, "linked": key in linked,
                          "same_query": bool(q) and catalog.normalize_query(q) == nq,
                          "similarity": round(research.query_similarity(q, rq), 2) if q else None,
                          "part_of": part_of.get(info["id"]) if info["kind"] == "search" else None})
        if group in ("multi", "search"):
            items.sort(key=lambda x: (not x["same_query"], -(x["similarity"] or 0), -x["created_at"].timestamp()))
        elif group in ("tag", "collection"):
            items.sort(key=lambda x: -(x["works"] or 0))
        years = _research_years(rows)
        field = ((rows.get("keywords") or {}).get("data") or {}).get("field") or "title_abstract"
        return {"query": rq, "from_year": years[0], "to_year": years[1], "field": field, "name": p["name"],
                "counts": counts, "group": group, "items": items, "coverage": coverage}
    return _db_call(run)


@router.get("/api/research/{pid}/plan")
def search_plan(pid: int):
    """Literatür taraması formunun araştırmadan doldurulması: sorgu, yıllar, alan ve kapsanmamış kaynaklar."""
    def run():
        with db.connect() as conn:
            p, rows = _load(conn, pid)
            cov = _coverage(conn, rows)
        years = _research_years(rows)
        return {"id": pid, "name": p["name"], "query": _research_query(rows), "from_year": years[0], "to_year": years[1],
                "field": ((rows.get("keywords") or {}).get("data") or {}).get("field") or "title_abstract",
                "uncovered": [c["source"] for c in cov if not c["covered"]],
                "covered": [c["source"] for c in cov if c["covered"]]}
    return _db_call(run)


def exists(pid: int) -> bool:
    with db.connect() as conn:
        return conn.execute("SELECT 1 FROM research_projects WHERE id = %s", (pid,)).fetchone() is not None


def attach_source(pid: int, kind: str, ref: int) -> None:
    """Araştırmaya bir küme bağlar (Literatür taraması araştırmadan başlatılınca). e adımı tamamlanmışsa yeniden
    tamamlanır (sonraki tamamlanmış adımlar güncellenmeli olur); açılamıyorsa (önceki adımlar bitmemiş) sessizce geçilir."""
    with db.connect() as conn:
        conn.execute("SELECT 1 FROM research_projects WHERE id = %s FOR UPDATE", (pid,))
        p, rows = _load(conn, pid)
        row = rows.get("search") or {}
        data = dict(row.get("data") or {})
        data["sources"] = list(data.get("sources") or []) + [{"kind": kind, "id": ref}]
        ctx = {"sources": _infos(conn, research.parse_sources(data["sources"]))}
        complete = row.get("state") == "done"
        try:
            res = research.save(p, rows, "search", data, False, ctx)
        except research.StepError:
            return
        state = "done" if complete else res["state"]
        conn.execute(
            """INSERT INTO research_steps (project_id, step, state, data, updated_at)
               VALUES (%s, 'search', %s, %s, now())
               ON CONFLICT (project_id, step) DO UPDATE SET state = EXCLUDED.state, data = EXCLUDED.data, updated_at = now()""",
            (pid, state, Jsonb(res["data"])))
        stale = [k for k in research.STEP_KEYS[research.STEP_KEYS.index("search") + 1:]
                 if (rows.get(k) or {}).get("state") == "done"]
        if stale:
            conn.execute("UPDATE research_steps SET state = 'stale', updated_at = now() "
                         "WHERE project_id = %s AND step = ANY(%s)", (pid, stale))
            _event(conn, pid, "search", "stale", {"steps": stale})
        _event(conn, pid, "search", "linked", {"kind": kind, "id": ref})
        conn.execute("UPDATE research_projects SET updated_at = now() WHERE id = %s", (pid,))


# --- g. ön işlem ------------------------------------------------------------------------------------------------

# 3.1.4: araştırmanın havuzu (herhangi bir aşamada dışlanmamış eserler); tek parametre (pid)
WORKS_CTE = ("pool_pid AS (SELECT %s::bigint AS id),\n    w AS MATERIALIZED ("
             + db_research_pool_sql("(SELECT id FROM pool_pid)") + ")")
# 3.1.6 araştırmanın havuzundaki eserlere dokunan ilişkiler (ilişki tablosu küçük; havuzla karma birleştirme). Eskiden
# "earlier_id IN (havuzun kayıtları) OR later_id IN (…)": 1,7 milyon kayıtlık küme work_mem'e sığmayınca karma alt plan
# kurulamıyor, her ilişki için küme baştan taranıyordu (ilişki sayımı 25 dk'dan uzun)
REL_POOL_CTE = """rel_ids AS MATERIALIZED (
        SELECT rel.id FROM relations rel JOIN records e ON e.id = rel.earlier_id JOIN w ON w.work_id = e.work_id
        UNION SELECT rel.id FROM relations rel JOIN records l ON l.id = rel.later_id JOIN w ON w.work_id = l.work_id)"""
SUB_KINDS = {"ids": "enrich_ids", "lang": "lang_detect", "retraction": "retraction_watch", "duplicates": "duplicates",
             "relations": "relations"}
_metrics_cache: dict[int, tuple] = {}


def _metrics_sig(conn, pid: int) -> tuple:
    """Kesin küçük değerler + kayıt yazma sayacı (içerik güncellemeleri; metadata tamamlama, dil tespiti)."""
    exact = conn.execute(
        """SELECT (SELECT count(*) FROM research_records WHERE project_id = %s) AS n,
                  (SELECT max(added_at) FROM research_records WHERE project_id = %s) AS a,
                  -- 3.1.4: sayılar havuza göre; karar eklenince / değişince yenilenir
                  (SELECT count(*) FROM research_decisions WHERE project_id = %s) AS dn,
                  (SELECT max(decided_at) FROM research_decisions WHERE project_id = %s) AS dt,
                  (SELECT max(created_at) FROM record_annotations) AS an,
                  (SELECT count(*) FROM relations) AS rn, (SELECT max(updated_at) FROM relations) AS ru,
                  (SELECT count(*) FROM record_edits) AS e, (SELECT max(edited_at) FROM record_edits) AS et,
                  (SELECT max(id) FROM records) AS m, (SELECT count(*) FROM works) AS w""", (pid,) * 4).fetchone()
    # 4.4.29 kayıt içeriğinin değişmesi: kaydedilmiş yazma işlemlerinin izi (kesin; pg_stat sayacı yerine)
    return tuple(exact.values()) + db.writes_sig(conn, ["records"])


def _prep_metrics(conn, pid: int) -> dict:
    """Araştırmanın eserlerine göre ön işlem durumu (eser sayıları). Tek geçişte eser başına toplama; özet / atıf
    records.has_abstract sütunundan (JSONB açılmaz). 250 bin eserde ~5 sn (eskiden 88 sn); imzayla önbellekli."""
    sig = _metrics_sig(conn, pid)
    hit = _metrics_cache.get(pid)
    if hit and hit[0] == sig:
        return dict(hit[1])
    # 4.1.4: kalıcı önbellek (uygulama yeniden başlayınca büyük araştırmada dakikalarca yeniden sayılıyordu)
    m = _saved(f"prep_metrics:{pid}", sig, lambda: _prep_metrics_compute(conn, pid))
    _metrics_cache[pid] = (sig, dict(m))
    return dict(m)


def _prep_metrics_compute(conn, pid: int) -> dict:
    db.apply_tuning(conn)
    # havuz bir kez geçici tabloya (istatistikli): iki sorguda yeniden hesaplanmaz, planlayıcı satır sayısını bilir
    conn.execute("DROP TABLE IF EXISTS metrics_pool")
    conn.execute(f"CREATE TEMP TABLE metrics_pool ON COMMIT DROP AS {db_research_pool_sql('%s')}", (pid,))
    conn.execute("ANALYZE metrics_pool")
    pool_cte = "pool_pid AS (SELECT %s::bigint AS id), w AS (SELECT work_id FROM metrics_pool)"
    gap_cols = ",\n".join(f"bool_or({cond}) AS {k}" for k, cond in GAPS.items())
    m = dict(conn.execute(f"""WITH {pool_cte},
        a AS (SELECT y.work_id, {gap_cols},
                     bool_or(y.retracted OR y.id IN (SELECT earlier_id FROM relations WHERE kind = 'retraction'
                                                     AND status = 'confirmed')) AS retracted
              FROM records y JOIN w ON w.work_id = y.work_id GROUP BY y.work_id)
        SELECT count(*) AS works, {", ".join(f"count(*) FILTER (WHERE NOT {k}) AS {k}" for k in GAPS)},
               count(*) FILTER (WHERE retracted) AS retracted FROM a""", (pid,)).fetchone())
    # ilişki sayımı: eser başına EXISTS 70 sn sürüyordu; araştırmanın kayıt kümesi bir kez kurulur (karma alt plan)
    m.update(conn.execute(f"""WITH {pool_cte}, {REL_POOL_CTE}
        SELECT (SELECT count(*) FROM records y JOIN w ON w.work_id = y.work_id WHERE NOT EXISTS (
                    SELECT 1 FROM record_annotations a WHERE a.record_id = y.id AND a.kind = 'lang')) AS lang_unchecked,
               (SELECT count(DISTINCT y.work_id) FROM record_annotations a JOIN records y ON y.id = a.record_id
                    JOIN w ON w.work_id = y.work_id WHERE a.kind IN ('orcid', 'ror', 'doi', 'pmid', 'pmcid')) AS with_ids,
               (SELECT count(*) FROM relations rel WHERE rel.status = 'suggested' AND rel.id IN (SELECT id FROM rel_ids))
                    AS relations_suggested,
               (SELECT count(DISTINCT y.work_id) FROM record_edits e JOIN records y ON y.id = e.record_id
                    JOIN w ON w.work_id = y.work_id WHERE e.field <> 'tags') AS edited""", (pid,)).fetchone())
    return m


def _scope_sig(conn, pid: int) -> list:
    """Araştırmanın kayıt kümesi imzası (mükerrer / ilişki taramasının güncelliği): temsilci sayısı, eserlerin kayıt
    sayısı ve en büyük kayıt numarası."""
    r = conn.execute(f"""WITH {WORKS_CTE}
        SELECT (SELECT count(*) FROM research_records WHERE project_id = %s) AS n,
               count(y.id) AS recs, max(y.id) AS m FROM records y JOIN w ON w.work_id = y.work_id""", (pid, pid)).fetchone()
    return [r["n"], r["recs"], r["m"]]


def _prep_runs(conn, pid: int, live: bool = True) -> dict:
    """Alt adım → {at, state, summary, fresh}: bu araştırmada son çalıştırmanın sonucu (prep_done olayları). state: done | cancelled | error | running (sıradaki görevde)."""
    runs: dict = {}
    for r in conn.execute("SELECT data, at FROM research_events WHERE project_id = %s AND action = 'prep_done' ORDER BY id", (pid,)):
        d = r["data"] or {}
        if d.get("sub"):
            runs[d["sub"]] = {"at": r["at"].isoformat(), "state": d.get("status") or "done",
                              "summary": d.get("summary"), "fresh": bool(d.get("fresh")), "sig": d.get("sig"),
                              "result": d.get("result")}
    task = _research_task(pid) if live else None
    if task:   # süren sıralı görev: sıradaki ve süren alt adımlar
        st = task.task_state or {}
        for sub in (task.persist or {}).get("params", {}).get("subs") or []:
            if sub in (st.get("results") or {}):
                continue
            runs[sub] = {**runs.get(sub, {}), "state": "running" if st.get("current") == sub else "queued"}
    return runs


def _research_task(pid: int):
    for j in scan_jobs.values():
        if j.kind == "research_prep" and j.state == "running" and (j.persist or {}).get("params", {}).get("research_id") == pid:
            return j
    return None


def _prep_running() -> dict:
    """Süren ön işlem işleri (alt adım → {label, done, total, stage})."""
    out = {}
    for j in enrich_jobs.values():
        if j.state == "running":
            snap = j.snapshot()
            out["enrich"] = {"label": "Eksik metadata tamamlama", "done": snap["done"], "total": snap["total"], "stage": "",
                             "elapsed": snap.get("elapsed"), "eta": snap.get("eta")}
    kinds = {v: k for k, v in SUB_KINDS.items()}
    for j in scan_jobs.values():
        if j.state == "running" and j.kind in PREP_TASKS:
            snap = j.snapshot()
            key = (j.task_state or {}).get("current") if j.kind == "research_prep" else kinds.get(j.kind)
            out[key or j.kind] = {
                "label": PREP_TASKS[j.kind], "done": snap.get("done"), "total": snap.get("total"), "stage": snap.get("stage"),
                "elapsed": snap.get("elapsed"), "eta": snap.get("eta"), "task": j.id}
    return out


def _prep_ctx(conn, pid: int, metrics: bool = True, step: str = "enrich_light") -> dict:
    runs = _prep_runs(conn, pid)
    subs = research.STEP_SUBS.get(step, research.PREP_KEYS)
    return {"step": step, "metrics": _prep_metrics(conn, pid) if metrics and step == "enrich_light" else {},
            "runs": {k: v["at"] for k, v in runs.items() if v.get("at") and k in subs},
            "statuses": {k: v["state"] for k, v in runs.items() if k in subs},
            "results": {k: v.get("result") for k, v in runs.items() if k in subs and v.get("result")},
            "running": [v["label"] for v in _prep_running().values()]}


@router.get("/api/research/{pid}/prep")
def prep_status(pid: int):
    """Alt adımlı adımlar (hızlı): alt adımların son çalıştırılması ve durumu, süren işler, araştırmadaki olası mükerrerler.
    Sayılar ayrı uçta (…/prep/metrics; büyük araştırmada birkaç saniye)."""
    def run():
        with db.connect() as conn:
            _load(conn, pid)
            return {"runs": _prep_runs(conn, pid)}
    out = _db_call(run)
    out["duplicates"] = _db_call(db.research_duplicates, pid)
    out["running"] = _prep_running()
    task = _research_task(pid)
    out["task"] = task.snapshot() if task else None
    return out


@router.get("/api/research/{pid}/prep/metrics")
def prep_metrics(pid: int):
    def run():
        with db.connect() as conn:
            _load(conn, pid)
            return _prep_metrics(conn, pid)
    return _db_call(run)


# --- 4.4.14 veri kalitesi raporu (havuz): eksik bilgiler, şüpheli mükerrerler, geri çekilme / düzeltme ---------------

@router.get("/api/research/{pid}/quality")
def research_quality(pid: int):
    """Havuzdaki eserlerin veri kalitesi sayıları (Veri durumu); Veri durumu sayılarıyla aynı imzayla, kalıcı önbellekli
    (mükerrer önerileri değişince de yenilenir)."""
    def run():
        with db.connect() as conn:
            _load(conn, pid)
            db.apply_tuning(conn)
            dups = db.dup_suspect_works(conn, pid)
            sig = [_metrics_sig(conn, pid), len(dups), sum(dups)]
            r = _saved(f"quality:{pid}", sig, lambda: quality.compute(conn, db_research_pool_sql("%s"), (pid,), dups))
        return {**r, "rows": quality.rows_meta()}
    return _db_call(run)


@router.get("/api/research/{pid}/quality.csv")
def research_quality_csv(pid: int):
    """Havuzun sorunlu eserleri (en az bir sorunu olan): eser, başlık, yıl, DOI, sorunlar."""
    def run():
        buf = io.StringIO()
        with db.connect() as conn:
            _load(conn, pid)
            db.apply_tuning(conn)
            quality.compute(conn, db_research_pool_sql("%s"), (pid,), db.dup_suspect_works(conn, pid), csv_file=buf)
        return buf.getvalue()
    return Response("\ufeff" + _db_call(run), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="veri_kalitesi_arastirma_{pid}.csv"'})


def _reopen(conn, pid: int, rows: dict, step: str, why: str) -> list[str] | None:
    """Tamamlanmış adım yeniden taslağa döner (ör. tamamlandıktan sonra ön işlem çalıştırıldı); sonraki tamamlanmış
    adımlar güncellenmeli olur."""
    if (rows.get(step) or {}).get("state") not in ("done", "stale"):
        return None
    conn.execute("UPDATE research_steps SET state = 'draft', updated_at = now() WHERE project_id = %s AND step = %s",
                 (pid, step))
    stale = [k for k in research.STEP_KEYS[research.STEP_KEYS.index(step) + 1:] if (rows.get(k) or {}).get("state") == "done"]
    if stale:
        conn.execute("UPDATE research_steps SET state = 'stale', updated_at = now() "
                     "WHERE project_id = %s AND step = ANY(%s)", (pid, stale))
    _event(conn, pid, step, "reopened", {"why": why, "stale": stale})
    return stale


class PrepRunIn(BaseModel):
    subs: list[str] = []      # boş: adımın tamamlanmamış ve atlanmamış tüm alt adımları, sırayla
    step: str = "enrich_light"


def _start_prep(pid: int, subs: list[str]) -> dict:
    subs = [k for k in research.PREP_KEYS if k in subs]
    if not subs:
        raise HTTPException(422, "Çalıştırılacak ön işlem adımı yok.")
    steps = {research.SUB_STEP[k] for k in subs}
    if len(steps) != 1:
        raise HTTPException(422, "Alt adımlar aynı araştırma adımına ait olmalı.")
    step = steps.pop()
    with db.connect() as conn:
        p, rows = _load(conn, pid)
    if not next(s for s in research.view(p, rows) if s["key"] == step)["accessible"]:
        raise HTTPException(409, "Önceki adımlar tamamlanmadan bu adım başlatılamaz.")
    snap = start_graph_task("research_prep", {"research_id": pid, "subs": subs},
                            detail=f"{p['name'][:60]}: " + ", ".join(subs), log=True)

    def note():
        with db.connect() as conn:
            conn.execute("SELECT 1 FROM research_projects WHERE id = %s FOR UPDATE", (pid,))
            _, rows2 = _load(conn, pid)
            _event(conn, pid, step, "prep_start", {"subs": subs, "task": snap.get("id")})
            return _reopen(conn, pid, rows2, step, ", ".join(subs))
    stale = _db_call(note)
    return {"task": snap, "subs": subs, "step": step, "reopened": stale is not None, "stale": stale or []}


@router.post("/api/research/{pid}/prep/run")
def prep_run(pid: int, body: PrepRunIn):
    """Ön işlemi sırayla çalıştırır (arka plan görevi research_prep; tek seferde bir ön işlem işi). subs boşsa
    tamamlanmamış ve atlanmamış alt adımlar. Ön işlem adımı tamamlanmışsa taslağa döner."""
    subs = body.subs
    if not subs:
        with db.connect() as conn:
            _, rows = _load(conn, pid)
            runs = _prep_runs(conn, pid)
        step = body.step if body.step in research.STEP_SUBS else "enrich_light"
        skipped = set(((rows.get(step) or {}).get("data") or {}).get("skipped") or [])
        subs = [k for k in research.STEP_SUBS[step] if k not in skipped and (runs.get(k) or {}).get("state") != "done"]
    return _start_prep(pid, subs)


@router.post("/api/research/{pid}/prep/{sub}")
def prep_start(pid: int, sub: str):
    """Tek alt adım (prep/run ile aynı görev)."""
    if sub not in research.PREP_KEYS:
        raise HTTPException(404, "Bilinmeyen ön işlem adımı.")
    return _start_prep(pid, [sub])


def _run_sub(pid: int, sub: str, progress, cancelled, state: dict) -> dict:
    """Bir alt adımı araştırmanın eserleriyle çalıştırır. Dönüş: {status, summary, fresh}. fresh = yapılacak iş yoktu
    (bekleme süreleri ve güncellik kuralları: metadata 24 sa / kimlik 7 gün denenen eser yeniden sorulmaz, dil tespiti
    bakılmamış kayıtlar, Retraction Watch dökümü 24 saatten yeniyse indirilmez, mükerrer / ilişki taraması araştırmanın
    kayıt kümesi değişmediyse yapılmaz)."""
    import enrich_ids
    import lang_detect
    import relations as relations_scan
    from api_duplicates import _task_retraction_watch
    f = RecordFilter(research_id=pid, research_included=True)   # 3.1.4: yalnızca havuz (dışlanmamış eserler)
    if sub == "abstracts":   # 4.1.2 i. hafif tamamlama: yalnızca özeti olmayan eserler, toplu sorgularla
        from api_fulltext import _start_enrich_job
        job = enrich_jobs.get(state.get("job") or "")
        if not job:
            job = _start_enrich_job({"research_id": pid, "research_included": True, "_in_preprocess": True, "light": True})
            state["job"] = job.id
        while job.state == "running":
            snap = job.snapshot()
            progress(snap.get("current") or "", snap["done"], snap["total"])
            if cancelled():
                job.cancel()
            time.sleep(1)
        snap = job.snapshot()
        status = "done" if job.state == "done" else job.state
        return {"status": status, "fresh": not snap["total"],
                "summary": f"özeti olmayan {snap['done']}/{snap['total']} eser denendi, {snap['added']} yeni kaynak kaydı"}
    if sub == "enrich_full":   # 4.3.1 k. (B5): kalan küçük havuzda bütün eksik metadata, ardından tekilleştirme ve h.
        from api_fulltext import _start_enrich_job
        if not state.get("enriched"):
            job = enrich_jobs.get(state.get("job") or "")
            if not job:
                job = _start_enrich_job({"research_id": pid, "research_included": True, "_in_preprocess": True})
                state["job"] = job.id
            while job.state == "running":
                snap = job.snapshot()
                progress(snap.get("current") or "", snap["done"], snap["total"])
                if cancelled():
                    job.cancel()
                time.sleep(1)
            snap = job.snapshot()
            if job.state != "done":
                return {"status": job.state, "fresh": False, "summary": None}
            state["enriched"] = {"done": snap["done"], "total": snap["total"], "added": snap["added"]}
        en = state["enriched"]
        progress("Aynı kimliği taşıyan eserler birleştiriliyor", 0, 0)
        merged = run_exclusive("Kimlikle tekilleştirme", progress, cancelled, db.reconcile_works)
        if isinstance(merged, dict):
            return {"status": "cancelled", "fresh": False, "summary": None}
        progress("Ön eleme ölçütleri yeni bilgilerle yeniden uygulanıyor", 0, 0)
        rf = _refilter(pid)
        result = {**en, "merged": merged, **rf}
        parts = [f"eksik bilgili {en['done']}/{en['total']} eser denendi, {en['added']} yeni kaynak kaydı",
                 f"{merged} eser kimlikle birleşti"]
        if rf.get("skipped"):
            parts.append("ön eleme yeniden uygulanmadı (h. tamamlanmamış)")
        else:
            parts.append(f"ön eleme ölçütlerine yeni bilgilerle uymayan {rf['excluded']} eser havuzdan çıkarıldı"
                         + (f" (altın setteki {rf['gold_kept']} eser tutuldu)" if rf.get("gold_kept") else ""))
        return {"status": "done", "fresh": not en["total"] and not merged and not rf.get("excluded"),
                "result": result, "summary": "; ".join(parts)}
    if sub == "dedup_ids":   # 4.1.2 aynı kimliği (DOI, PMID, PMCID…) taşıyıp ayrı kalan eserler birleşir
        progress("Aynı kimliği taşıyan eserler birleştiriliyor", 0, 0)
        before = db.pool_count(pid)
        merged = run_exclusive("Kimlikle tekilleştirme", progress, cancelled, db.reconcile_works)
        if isinstance(merged, dict):   # kilit beklenirken durduruldu
            return {"status": "cancelled", "fresh": False, "summary": None}
        after = db.pool_count(pid)
        return {"status": "done", "fresh": not merged, "result": {"merged": merged, "before": before, "after": after},
                "summary": f"{merged} eser birleşti; havuzdaki eser {before} → {after}"}
    if sub == "citations":   # 4.4.13 k.: havuzun atıf sayıları (OpenCitations Index; 30 gün içinde sorulan atlanır)
        r = enrich_ids.run(db, None, f, ["occount"], progress, cancelled, state)
        if r.get("cancelled"):
            return {"status": "cancelled", "fresh": False, "summary": None}
        return {"status": "done", "fresh": not r.get("works"), "summary": r.get("summary"),
                "result": {"asked": r.get("occount", 0), "updated": r.get("oc_updated", 0),
                           "skipped": r.get("oc_skipped", 0), "errors": r.get("errors", 0)}}
    if sub == "ids":
        # yalnızca PMC ID Converter (200 kimlik / istek; mükerrer eşleştirmeye yarar). ORCID (DOI başına bir istek) ve
        # ROR (adres başına bir istek) yüz binlerce eserde günler sürer: dahil edilen eserler için ayrıca çalıştırılır
        r = enrich_ids.run(db, None, f, ["idconv"], progress, cancelled, state)
        c = r.get("counts") or state.get("counts") or {}
        return {"status": "cancelled" if r.get("cancelled") else "done", "fresh": not r.get("works"),
                "summary": r.get("summary") or ", ".join(f"{k}: {v}" for k, v in c.items())}
    if sub == "lang":   # yalnızca kaynakta dili olmayan, otomatik elemeden geçen eserler
        # 3.1.9: hazırlık aşamaları da görünür (eskiden çubuk dakikalarca "Başlıyor"da bekliyordu)
        progress("Kaynak dili dizinleri hazırlanıyor (yalnızca ilk kez, birkaç dakika)", 0, 0)
        db.ensure_lang_indexes()   # açılışta arka planda kuruluyorsa bitmesini bekler
        progress("Dil tespitine girecek eserler bulunuyor (kaynakta dili olmayanlar)", 0, 0)
        reps = _lang_open_reps(pid) or [0]
        progress(f"Dil tespiti yapılmamış kayıtlar bulunuyor ({len(reps):,} eser)".replace(",", "."), 0, 0)
        r = lang_detect.run(db, reps, f, progress, cancelled, state)
        return {"status": "cancelled" if r.get("cancelled") else "done", "fresh": not r.get("records"),
                "summary": r.get("summary") or f"{r.get('records') or 0} kayıt"}
    if sub == "retraction":
        r = _task_retraction_watch({}, progress, cancelled, state)
        if r.get("cancelled"):
            return {"status": "cancelled", "fresh": False, "summary": None}
        # araştırmanın havuzundaki karşılığı (Retraction Watch ilişkileri; ilişki tablosundan, kayıtlar taranmaz)
        with db.connect() as conn:
            by = {x["kind"]: x["n"] for x in conn.execute(
                """SELECT rel.kind, count(DISTINCT x.work_id) AS n FROM relations rel JOIN records x ON x.id = rel.earlier_id
                   JOIN research_pool p ON p.project_id = %s AND p.work_id = x.work_id AND p.state = 'in'
                   WHERE rel.origin = 'retraction-watch' GROUP BY 1""", (pid,))}
        pool = (f" Bu araştırmanın havuzunda Retraction Watch'a göre geri çekilmiş {by.get('retraction', 0)}, düzeltmesi "
                f"olan {by.get('correction', 0)}, endişe bildirimi olan {by.get('concern', 0)} eser (geri çekilmişler bu "
                "adımda dışlanır).")
        return {"status": "done", "fresh": bool(state.get("reused")) and not r.get("added"),
                "summary": (r.get("summary") or "") + pool}
    # mükerrer / ilişki: araştırmanın kayıt kümesi son başarılı taramadan beri değişmediyse tarama güncel; otomatik
    # işlemler (kesin eşleşenleri bağlama, kesin ilişkileri onaylama, havuzdan çıkarma) yine de çalışır
    with db.connect() as conn:
        sig = _scope_sig(conn, pid)
        last = _prep_runs(conn, pid, live=False).get(sub) or {}
    fresh = last.get("state") == "done" and last.get("sig") == sig
    # 3.1.4: tarama her zaman yalnızca araştırmanın havuzunda (dışlanmamış eserler, iki taraf da havuzda); eskiden
    # kütüphane daha önce tam taranmışsa son taramadan sonra eklenen tüm kayıtlar tüm kütüphaneyle taranıyordu
    r, parts = {}, []
    if sub == "preprints":   # 4.3.1 k. (B6): ön baskı ↔ yayımlanmış sürüm (l.'den taşındı)
        if not fresh:
            r = run_exclusive(GRAPH_TASKS["relations"], progress, cancelled,
                              lambda: relations_scan.scan(db, progress, cancelled, research_id=pid,
                                                          parts=("sources", "preprints")))
            if r.get("cancelled"):
                return {"status": "cancelled", "fresh": False, "sig": sig, "summary": None}
            parts.append(f"havuzdaki {r.get('preprints_scanned', 0)} ön baskı kaydı tarandı: "
                         f"{r.get('preprints', 0)} aday çift, {r.get('suggested_new', 0)} yeni öneri")
        result = _auto_relations(pid, progress, group="preprint")
        parts.append(f"{result['confirmed']} kesin eşleşme onaylandı; yayımlanmış sürümü olan "
                     f"{result['excluded'].get('preprint_published', 0)} ön baskı havuzdan çıkarıldı; "
                     f"{result['suggested']} öneri incelemenizi bekliyor")
    elif sub == "duplicates":
        if not fresh:
            # 3.1.6: kaldığı yerden sürer (yeniden başlatma / çökme sonrası taranmış parçalar yeniden taranmaz)
            r = run_exclusive(GRAPH_TASKS["duplicates"], progress, cancelled,
                              lambda: db.scan_duplicates_research(pid, progress, cancelled, state.setdefault("scan", {})))
            parts.append(f"havuzun {r.get('scoped') or 0} kaydı tarandı ({r.get('pairs', 0)} öneri çifti)")
        if r.get("cancelled"):
            return {"status": "cancelled", "fresh": False, "sig": sig, "summary": None}
        result = _auto_dedup(pid, progress, cancelled)
        if result.get("cancelled"):
            return {"status": "cancelled", "fresh": False, "sig": sig, "summary": None}
        parts.append(f"{result['linked']} kesin eşleşen grup otomatik bağlandı; {result['remaining']} öneri grubu "
                     "benzerlik oranıyla kaydedildi")
    else:
        if not fresh:
            r = run_exclusive(GRAPH_TASKS["relations"], progress, cancelled,
                              lambda: relations_scan.scan(db, progress, cancelled, research_id=pid,
                                                          parts=("sources", "notices")))
            if r.get("cancelled"):
                return {"status": "cancelled", "fresh": False, "sig": sig, "summary": None}
            parts.append(f"havuzdaki {r.get('works', 0)} eser tarandı ({r.get('with_relations', 0)} kaydında kaynak ilişki "
                         f"bilgisi, {r.get('notices_searched', 0)} bildirim): "
                         f"{r.get('confirmed_new', 0)} kaynak ilişkisi, {r.get('suggested_new', 0)} yeni öneri")
        result = _auto_relations(pid, progress, group="notice")
        rr = result["retracted_related"]
        parts.append(f"{result['confirmed']} kesin ilişki onaylandı; havuzdan çıkarılan: "
                     f"{result['excluded'].get('retracted', 0)} geri çekilmiş, "
                     f"{result['excluded'].get('retracted_related', 0)} geri çekilmeden önce yayımlanmış ilişkili yayın "
                     f"(havuzda kalan: {rr['kept_after']} sonra yayımlanmış, {rr['unknown']} tarihi karşılaştırılamayan); "
                     f"{result['suggested']} öneri (çözülemeyen kalıntı) incelemenizi bekliyor")
    with db.connect() as conn:
        sig = _scope_sig(conn, pid)
    return {"status": "done", "fresh": fresh, "sig": sig, "summary": "; ".join(parts),
            "mode": "research", "result": result}


def _auto_dedup(pid: int, progress, cancelled) -> dict:
    """k. adımı: araştırmadaki kesin eşleşen öneri gruplarını otomatik bağlar (aynı eser; Kütüphane'de de geçerli),
    kalan grupların olasılık bantlarını döndürür (4.3.1, dup_prob; öneriler olduğu gibi kalır, taramada ayrı eser
    sayılır)."""
    progress("Kesin eşleşenler bağlanıyor", 0, 0)
    r = run_exclusive(GRAPH_TASKS["link_all"], progress, cancelled,
                      lambda: db.link_all_suggestions(True, progress, cancelled, certain_only=True, research_id=pid))
    if r.get("cancelled") and "linked" not in r:
        return {"cancelled": True}
    s = db.suggestions(1, 0, False, pid)
    return {"linked": r.get("linked", 0), "remaining": s["total"], "bands": s["bands"]}


def _refilter(pid: int) -> dict:
    """4.3.1 k. (B5): tam zenginleştirmeden sonra h. ön elemenin ölçütleri havuzda kalan eserlere yeni bilgilerle
    yeniden uygulanır. Uymayan eser h.'nin aşamasına (auto) otomatik karar olarak yazılır (h. yeniden yapılırsa aynı
    sonucu kendisi de verir); kullanıcı kararı korunur, altın setteki eser dışlanmaz. Kontrol noktası yok: eser
    işaretlenir (havuzda out), fiziksel çıkarma sonraki kontrol noktasında."""
    with db.connect() as conn:
        conn.execute("SELECT 1 FROM research_projects WHERE id = %s FOR UPDATE", (pid,))
        _, rows = _load(conn, pid)
        h = rows.get("filter") or {}
        if h.get("state") not in ("done", "stale"):
            return {"skipped": True, "excluded": 0}
        try:
            crit = research.screen_criteria((h.get("data") or {}).get("criteria") or {})
        except research.StepError:
            return {"skipped": True, "excluded": 0}
        db.apply_tuning(conn)
        sc = _screen(conn, pid, rows, crit, keep_gold=True)
        ex = [(rid, why) for rid, why, out in sc["auto"] if out]
        reps = [rid for rid, _ in ex]
        live = {r["id"] for r in conn.execute(
            """SELECT x.id FROM records x JOIN research_pool p ON p.project_id = %s AND p.work_id = x.work_id
               AND p.state = 'in' WHERE x.id = ANY(%s)""", (pid, reps))} if reps else set()
        new = [(pid, rid, "auto", "exclude", why, False, None) for rid, why in ex if rid in live]
        n = db.insert_decisions(conn, new, "auto")
        if n:
            _event(conn, pid, "dedup", "refilter", {"n": n, "reasons": _count_by([w for *_, w, _b, _n in new])})
    return {"excluded": n, "gold_kept": len(sc.get("gold_keep") or [])}


def _count_by(xs) -> dict:
    out: dict = {}
    for x in xs:
        out[x] = out.get(x, 0) + 1
    return out


# kesin ilişki: başlık benzerliğiyle önerilen ilişkilerden çok yüksek benzerlikli olanlar (ön baskıda aynı ilk yazar)
REL_CERTAIN = 0.95


def _rel_kinds_sql(group: str | None, alias: str = "rel") -> str:
    """4.3.1: ilişki grubunun türleri (research.REL_GROUPS: preprint → k., notice → l.); None: hepsi."""
    if not group:
        return ""
    return f" AND {alias}.kind IN (" + ", ".join(f"'{k}'" for k in research.REL_GROUPS[group]) + ")"


def _auto_relations(pid: int, progress=lambda *a: None, group: str | None = None) -> dict:
    """k. (group preprint) / l. (group notice) adımları: araştırmanın eserlerine dokunan, gruptaki önerilerden kesin
    olanları onaylar; onaylı ilişkilere göre geri çekilmişleri ve yayımlanmış sürümü olan ön baskıları havuzdan çıkarır
    (research_decisions aşama rel, iki neden birlikte yazılır: rel aşamasının tek yazanı; kullanıcı kararı korunur);
    diğer öneriler olduğu gibi kalır. suggested: gruptaki bekleyen öneriler."""
    with db.connect() as conn:
        conn.execute("SELECT 1 FROM research_projects WHERE id = %s FOR UPDATE", (pid,))
        _, rows = _load(conn, pid)
        proto = (rows.get("question") or {}).get("data") or {}
        progress("Kesin ilişkiler onaylanıyor", 0, 0)
        confirmed = conn.execute(f"""WITH {WORKS_CTE}, {REL_POOL_CTE}
            UPDATE relations rel SET status = 'confirmed', updated_at = now()
            WHERE rel.status = 'suggested' AND rel.id IN (SELECT id FROM rel_ids)
              AND COALESCE(rel.score, 0) >= %s {_rel_kinds_sql(group)}
              AND (rel.kind <> 'preprint' OR COALESCE((rel.evidence->>'same_author')::boolean, false))""",
                                 (pid, REL_CERTAIN)).rowcount
        reasons = []
        if proto.get("exclude_retracted", True) is not False:
            reasons.append(("retracted", """SELECT DISTINCT y.work_id FROM records y WHERE y.retracted
                UNION SELECT DISTINCT y.work_id FROM relations rel JOIN records y ON y.id = rel.earlier_id
                WHERE rel.kind = 'retraction' AND rel.status = 'confirmed'"""))
        reasons.append(("preprint_published", """SELECT DISTINCT e.work_id FROM relations rel
            JOIN records e ON e.id = rel.earlier_id JOIN records l ON l.id = rel.later_id
            WHERE rel.kind IN ('preprint', 'version') AND rel.status = 'confirmed' AND e.work_id <> l.work_id
              AND e.is_preprint"""))
        progress("Geri çekilmiş yayınlar ve yayımlanmış sürümü olan ön baskılar havuzdan çıkarılıyor", 0, 0)
        conn.execute("DELETE FROM research_decisions WHERE project_id = %s AND stage = 'rel' AND NOT by_user", (pid,))
        related = {"before": [], "after": [], "unknown": []}
        if reasons and reasons[0][0] == "retracted":
            related = _retracted_related(conn, pid)
            if related["before"]:
                reasons.insert(1, ("retracted_related", "SELECT unnest(%s::bigint[])"))
        excluded = {}
        for why, works in reasons:
            excluded[why] = conn.execute(f"""
                INSERT INTO research_decisions (project_id, record_id, stage, decision, reason)
                SELECT %s, min(rr.record_id), 'rel', 'exclude', %s FROM research_records rr JOIN records x ON x.id = rr.record_id
                WHERE rr.project_id = %s AND x.work_id IN ({works})
                  -- 4.1.2: yalnızca havuzdaki eserler (önceki adımlarda dışlanan eser sonraki işlere girmez)
                  AND x.work_id IN ({db_research_pool_sql('%s')})
                  AND x.work_id NOT IN (SELECT dx.work_id FROM research_decisions d JOIN records dx ON dx.id = d.record_id
                                        WHERE d.project_id = %s AND d.stage = 'rel')
                GROUP BY x.work_id ON CONFLICT DO NOTHING""",
                (pid, why, pid, *([[w["work_id"] for w in related["before"]]] if why == "retracted_related" else []),
                 pid, pid)).rowcount
        progress("İlişkiler sayılıyor", 0, 0)
        suggested = _relation_counts(conn, pid, group).get("suggested", 0)
    return {"confirmed": confirmed, "excluded": excluded, "suggested": suggested,
            "retracted_related": {"kept_after": len(related["after"]), "unknown": len(related["unknown"]),
                                  # tarihi karşılaştırılamayan / sonra yayımlanmış (havuzda kalan) ilk 50 eser
                                  "kept": (related["unknown"] + related["after"])[:50]}}


def _retracted_related(conn, pid: int) -> dict:
    """4.4.11 l.: havuzdaki, geri çekilmiş bir esere onaylı ilişkiyle bağlı eserler (geri çekme bildiriminin kendisi
    hariç; bildirimler h.'de), research.retraction_related_verdict'e göre before / after / unknown. Geri çekme tarihi:
    Retraction Watch'un bildirim tarihi, yoksa bildirim kaydının yayın tarihi (eserin en erkeni); ilişkili eserin tarihi
    kayıtlarının en erken yayın tarihi. Birden çok geri çekilmiş esere bağlıysa en erken geri çekme sayılır."""
    pairs = conn.execute(f"""WITH {WORKS_CTE}, {REL_POOL_CTE},
        ret AS (SELECT y.work_id FROM records y WHERE y.retracted
                UNION SELECT y.work_id FROM relations rel JOIN records y ON y.id = rel.earlier_id
                WHERE rel.kind = 'retraction' AND rel.status = 'confirmed')
        SELECT DISTINCT v.r AS rwork, v.o AS owork
        FROM relations rel JOIN records e ON e.id = rel.earlier_id JOIN records l ON l.id = rel.later_id
        -- iki yön: geri çekilmiş taraf r, ilişkili taraf o (o_earlier: o ilişkinin önceki tarafı)
        CROSS JOIN LATERAL (VALUES (e.work_id, l.work_id, false), (l.work_id, e.work_id, true)) AS v(r, o, o_earlier)
        WHERE rel.id IN (SELECT id FROM rel_ids) AND rel.status = 'confirmed' AND e.work_id <> l.work_id
          AND NOT (rel.kind = 'retraction' AND NOT v.o_earlier)
          AND v.r IN (SELECT work_id FROM ret) AND v.o NOT IN (SELECT work_id FROM ret)
          AND v.o IN (SELECT work_id FROM w)""", (pid,)).fetchall()
    out = {"before": [], "after": [], "unknown": []}
    if not pairs:
        return out
    rworks = sorted({p["rwork"] for p in pairs})
    owork_ids = sorted({p["owork"] for p in pairs})
    retraction = {}
    for x in conn.execute("""SELECT y.work_id, rel.evidence->>'date' AS d, n.meta->>'published' AS np, n.year AS ny
                             FROM relations rel JOIN records y ON y.id = rel.earlier_id
                             LEFT JOIN records n ON n.id = rel.later_id
                             WHERE rel.kind = 'retraction' AND rel.status = 'confirmed' AND y.work_id = ANY(%s)""",
                          (rworks,)):
        rng = research.date_range(x["d"]) or research.date_range(x["np"], x["ny"])
        if rng and (x["work_id"] not in retraction or rng[0] < retraction[x["work_id"]][0]):
            retraction[x["work_id"]] = rng
    pub, info = {}, {}
    for x in conn.execute("""SELECT work_id, meta->>'published' AS p, year, title FROM records
                             WHERE work_id = ANY(%s) ORDER BY id""", (owork_ids,)):
        rng = research.date_range(x["p"], x["year"])
        info.setdefault(x["work_id"], {"title": x["title"], "year": x["year"]})
        if rng and (x["work_id"] not in pub or rng[0] < pub[x["work_id"]][0]):
            pub[x["work_id"]] = rng
    verdicts = {}
    for p in pairs:
        v = research.retraction_related_verdict(pub.get(p["owork"]), retraction.get(p["rwork"]))
        prev = verdicts.get(p["owork"])
        # önce yayımlanmışsa (herhangi bir geri çekilmiş esere göre) çıkar; yoksa belirsiz, en son sonra
        if prev is None or ["before", "unknown", "after"].index(v) < ["before", "unknown", "after"].index(prev[0]):
            verdicts[p["owork"]] = (v, p["rwork"])
    for wid, (v, rwork) in sorted(verdicts.items()):
        rng = retraction.get(rwork)
        out[v].append({"work_id": wid, "title": info.get(wid, {}).get("title"), "year": info.get(wid, {}).get("year"),
                       "retracted_work_id": rwork, "retracted_on": rng[0].isoformat() if rng and rng[0] == rng[1] else
                       (str(rng[0].year) if rng else None), "verdict": v})
    return out


@task("research_prep")
def _task_research_prep(params, progress, cancelled, state):
    """Araştırmanın ön işlemi: alt adımlar sırayla (biri bitmeden diğeri başlamaz); her adımın sonucu araştırmanın karar
    geçmişine prep_done olarak yazılır. Kalıcı görev: uygulama yeniden başlarsa kalan adımlardan sürer."""
    pid, subs = params["research_id"], params["subs"]
    results = state.setdefault("results", {})
    titles = {k: t for k, t, _ in research.PREP_SUBS}
    for i, sub in enumerate(subs):
        if sub in results:
            continue
        if cancelled():
            break
        state["current"] = sub
        label = f"{i + 1}/{len(subs)} {titles[sub]}"
        sub_state = state.setdefault("sub_" + sub, {})
        try:
            r = _run_sub(pid, sub, lambda st, d=0, t=0, _l=label: progress(f"{_l} · {st}".rstrip(" ·"), d, t),
                         cancelled, sub_state)
        except Exception as e:   # bir adımın hatası sonrakileri durdurur (sıra önemli)
            r = {"status": "error", "summary": str(e)[:300], "fresh": False}
        results[sub] = r

        def write(sub=sub, r=r):
            with db.connect() as conn:
                _event(conn, pid, research.SUB_STEP.get(sub), "prep_done", {"sub": sub, **r})
        _db_call(write)
        if r["status"] != "done":
            break
    state["current"] = None
    done = [k for k, v in results.items() if v["status"] == "done"]
    return {"results": results, "summary": f"{len(done)}/{len(subs)} ön işlem adımı tamamlandı.",
            "cancelled": cancelled()}


# --- h. son düzeltmeler: eksik bilgili eserler ------------------------------------------------------------------

@router.get("/api/research/{pid}/gaps")
def research_gaps(pid: int, kind: str, page: int = Query(1, ge=1), page_size: int = Query(20, ge=1, le=100)):
    """Bir bilgisi eksik olan eserler (temsilci kayıt: araştırmadaki en küçük kayıt) ve toplam; satır içi düzeltme için."""
    if kind not in GAPS:
        raise HTTPException(422, "Bilinmeyen eksik bilgi türü.")

    def run():
        with db.connect() as conn:
            _load(conn, pid)
            db.apply_tuning(conn)
            base = f"""WITH {WORKS_CTE},
                gap AS (SELECT y.work_id FROM records y JOIN w ON w.work_id = y.work_id GROUP BY y.work_id
                        HAVING NOT bool_or({GAPS[kind]}))"""
            total = conn.execute(f"{base} SELECT count(*) AS n FROM gap", (pid,)).fetchone()["n"]
            items = [dict(r) for r in conn.execute(
                f"""{base}, rep AS (SELECT x.work_id, min(rr.record_id) AS rid FROM research_records rr
                                    JOIN records x ON x.id = rr.record_id
                                    WHERE rr.project_id = %s AND x.work_id IN (SELECT work_id FROM gap) GROUP BY x.work_id
                                    ORDER BY x.work_id LIMIT %s OFFSET %s)
                    SELECT r.id AS record_id, r.work_id, r.title, r.year, r.language, r.doi, r.source, r.container,
                           r.type_label FROM rep JOIN records r ON r.id = rep.rid ORDER BY r.work_id""",
                (pid, pid, page_size, (page - 1) * page_size))]
        return {"kind": kind, "total": total, "items": items, "page": page, "page_size": page_size}
    return _db_call(run)


@router.get("/api/research/{pid}/duplicates")
def research_dups(pid: int):
    return _db_call(db.research_duplicates, pid)


# --- j / k. mükerrer ve ilişkili kayıtlar -------------------------------------------------------------------------

REL_IN_RESEARCH = f"""WITH {WORKS_CTE}, {REL_POOL_CTE}
    SELECT {{cols}} FROM relations rel
    LEFT JOIN records ea ON ea.id = rel.earlier_id LEFT JOIN records la ON la.id = rel.later_id
    WHERE rel.id IN (SELECT id FROM rel_ids)
      AND (ea.work_id IS NULL OR la.work_id IS NULL OR ea.work_id <> la.work_id) {{extra}}"""


def _relation_counts(conn, pid: int, group: str | None = None) -> dict:
    rows = conn.execute(REL_IN_RESEARCH.format(cols="rel.status, count(*) AS n",
                                               extra=_rel_kinds_sql(group) + " GROUP BY rel.status"), (pid,)).fetchall()
    return {r["status"]: r["n"] for r in rows}


@router.get("/api/research/{pid}/relations")
def research_relations(pid: int, status: str = "suggested", page: int = Query(1, ge=1),
                       page_size: int = Query(20, ge=1, le=100), group: Literal["preprint", "notice"] | None = None):
    """Araştırmanın eserlerine dokunan yayın ilişkileri (ön baskı ↔ yayımlanmış, geri çekme / düzeltme bildirimi…);
    iki tarafı aynı esere bağlanmış olanlar sayılmaz. 4.1.9: eser başına (aynı iki eser ve tür tek satır; ids o çiftin
    bütün kayıt ilişkileri: bir bildirimin PubMed, OpenAlex, Europe PMC kayıtları ayrı satır olmasın). group (4.3.1):
    preprint (k.) ya da notice (l.)."""
    if status not in ("suggested", "confirmed", "dismissed"):
        raise HTTPException(422, "Bilinmeyen durum.")

    def run():
        with db.connect() as conn:
            _load(conn, pid)
            grouped = REL_IN_RESEARCH.format(
                cols="""rel.kind, COALESCE(ea.work_id, -rel.id) AS ew, COALESCE(la.work_id, -rel.id) AS lw,
                        array_agg(rel.id ORDER BY rel.id) AS ids, max(rel.score) AS score, min(rel.id) AS id,
                        min(rel.origin) AS origin, min(ea.id) AS e_id, min(la.id) AS l_id""",
                extra="AND rel.status = %s" + _rel_kinds_sql(group) + " GROUP BY 1, 2, 3")
            items = [dict(r) for r in conn.execute(
                f"""SELECT g.*, count(*) OVER () AS total_n, e.title AS e_title, e.year AS e_year, e.source AS e_source, e.doi AS e_doi,
                           e.is_preprint AS e_preprint, l.title AS l_title, l.year AS l_year, l.source AS l_source,
                           l.doi AS l_doi, l.notice AS l_notice
                    FROM ({grouped}) g LEFT JOIN records e ON e.id = g.e_id LEFT JOIN records l ON l.id = g.l_id
                    ORDER BY g.kind, g.score DESC NULLS LAST, g.id LIMIT %s OFFSET %s""",
                (pid, status, page_size, (page - 1) * page_size))]
        total = items[0]["total_n"] if items else 0
        if not items and page > 1:   # sayfa sonun ötesinde: toplam yine de doğru dönsün
            with db.connect() as conn:
                total = conn.execute(f"SELECT count(*) AS n FROM ({grouped}) g", (pid, status)).fetchone()["n"]
        for x in items:
            x.pop("ew"), x.pop("lw"), x.pop("total_n")
        return {"total": total, "items": items, "page": page, "page_size": page_size}
    return _db_call(run)


@router.post("/api/research/{pid}/relations/auto")
def research_relations_auto(pid: int, group: Literal["preprint", "notice"] | None = None):
    """k. adımında yapay zekâ önerileri uygulandıktan sonra: onaylanan ilişkilere göre geri çekilmişler ve
    yayımlanmış sürümü olan ön baskılar havuzdan yeniden çıkarılır (_auto_relations). Havuz değiştiyse k'den sonraki
    tamamlanmış adımlar güncellenmeli olur."""
    def count(conn):
        return conn.execute("SELECT count(*) AS n FROM research_decisions WHERE project_id = %s AND stage = 'rel' "
                            "AND decision = 'exclude'", (pid,)).fetchone()["n"]

    def run():
        with db.connect() as conn:
            _load(conn, pid)
            before = count(conn)
        result = _auto_relations(pid, group=group)
        step = "dedup" if group == "preprint" else "relations"
        with db.connect() as conn:
            conn.execute("SELECT 1 FROM research_projects WHERE id = %s FOR UPDATE", (pid,))
            _, rows = _load(conn, pid)
            after = count(conn)
            stale = []
            if after != before:
                stale = _stale_after(conn, pid, rows, step)
                _event(conn, pid, step, "relations_ai", {"before": before, "after": after})
                conn.execute("UPDATE research_projects SET updated_at = now() WHERE id = %s", (pid,))
        return {**result, "excluded_before": before, "excluded_after": after, "stale": stale}
    return _db_call(run)


class RelationActionsIn(BaseModel):
    action: str = Field(pattern="^(confirm|dismiss)$")
    ids: list[int] = Field(default_factory=list, max_length=5000)
    all: bool = False   # araştırmanın bütün ilişki önerileri (ids yok sayılır)
    group: Literal["preprint", "notice"] | None = None   # 4.3.1: k. ön baskı / l. bildirim önerileri


@router.post("/api/research/{pid}/relations/actions")
def research_relation_actions(pid: int, body: RelationActionsIn):
    """4.1.9 l. adımındaki öneri listesi: seçilen ya da araştırmanın bütün ilişki önerilerini onaylar / reddeder.
    Yalnızca bu araştırmanın havuzuna dokunan ve hâlâ öneri olan ilişkiler değişir; ardından havuz onaylanan
    ilişkilere göre güncellenir (research_relations_auto: geri çekilmiş, yayımlanmış sürümü olan ön baskı)."""
    if not body.all and not body.ids:
        raise HTTPException(422, "İlişki seçilmedi.")
    status = {"confirm": "confirmed", "dismiss": "dismissed"}[body.action]

    def run():
        with db.connect() as conn:
            _load(conn, pid)
            scope = [r["id"] for r in conn.execute(REL_IN_RESEARCH.format(
                cols="rel.id", extra="AND rel.status = 'suggested'" + _rel_kinds_sql(body.group)), (pid,))]
            want = scope if body.all else sorted(set(scope) & set(body.ids))
            n = conn.execute("UPDATE relations SET status = %s, updated_at = now() WHERE id = ANY(%s) AND status = 'suggested'",
                             (status, want)).rowcount if want else 0
            if n:
                _event(conn, pid, "dedup" if body.group == "preprint" else "relations", f"relations_{body.action}",
                       {"n": n, "all": body.all, "ids": want[:50]})
        return n
    changed = _db_call(run)
    log_event("events", f"relations_research_{body.action}",
              f"Araştırma #{pid}: {changed} ilişki önerisi {'onaylandı' if body.action == 'confirm' else 'reddedildi'}",
              {"research_id": pid, "count": changed, "all": body.all})
    return {"changed": changed, **(research_relations_auto(pid, body.group) if changed else {})}


# --- h. ön eleme (B2, kontrol noktası) -----------------------------------------------------------------------------

SAMPLES_PER_REASON = 5


_screen_cache: dict[int, tuple] = {}   # araştırma → (anahtar, sonuç): son hesap
_screen_locks: dict[int, threading.Lock] = {}
_screen_locks_guard = threading.Lock()


def _screen_cached(conn, pid: int, rows: dict, crit: dict, keep_gold: bool = False) -> dict:
    """_screen'in önbellekli hâli (4.1.4): önizleme, onay penceresi ve tamamlama aynı ölçütle art arda çağırır; gerçek
    veride her biri ~80 sn sürüyor. Anahtar: ölçütler, altın seti tutma, protokol (c), altın set ve verinin imzası
    (_metrics_sig: kayıt / karar / düzeltme / ilişki / dil değişiklikleri). 4.1.6: araştırma başına kilit; önizleme
    sürerken onaya basılınca ikinci istek hesabı baştan (paralel) yapmaz, ilkinin sonucunu bekler."""
    gold_ids = conn.execute("SELECT gold FROM research_projects WHERE id = %s", (pid,)).fetchone()["gold"]
    key = json.dumps([crit, keep_gold, (rows.get("question") or {}).get("data"), gold_ids,
                      list(_metrics_sig(conn, pid))], sort_keys=True, default=str)
    with _screen_locks_guard:
        lock = _screen_locks.setdefault(pid, threading.Lock())
    with lock:
        hit = _screen_cache.get(pid)
        if hit and hit[0] == key:
            return hit[1]
        out = _screen(conn, pid, rows, crit, keep_gold)
        _screen_cache[pid] = (key, out)
        return out


PREPRINT_FIX_KEY = "fix:preprint_reason"   # app_state: 4.1.12 bakımı bir kez yapıldı


def relabel_preprint_reasons() -> int:
    """4.1.12 bir kez (açılışta, arka planda): ön elemede ön baskı ölçütü yayın türünden sonra denendiği için yalnızca ön
    baskısı olan eserler "yayın türü" nedeniyle dışlanmıştı (PRISMA'da ön baskı satırı neredeyse boş). Ön baskı ölçütü açık
    araştırmalarda bu otomatik dışlamaların nedeni "preprint" olur; kararın kendisi ve havuz değişmez, kullanıcı kararları
    (by_user) dokunulmaz. Dönüş: nedeni değişen karar sayısı."""
    n = 0
    with db.connect() as conn:
        if conn.execute("SELECT 1 FROM app_state WHERE key = %s", (PREPRINT_FIX_KEY,)).fetchone():
            return 0
        for pid in [r["id"] for r in conn.execute("SELECT id FROM research_projects")]:
            _, rows = _load(conn, pid)
            d = (rows.get("filter") or {}).get("data") or {}
            crit = research.screen_criteria(d.get("criteria") if isinstance(d.get("criteria"), dict) else d)
            try:
                proto = research.effective_protocol((rows.get("question") or {}).get("data"), crit.get("overrides"))
            except research.StepError:
                continue
            if "preprint" not in research.active_criteria(crit, proto):
                continue
            n += conn.execute(
                """WITH pw AS (SELECT DISTINCT work_id FROM records WHERE is_preprint),
                        only_pp AS (SELECT work_id FROM pw WHERE NOT EXISTS (
                                      SELECT 1 FROM records x WHERE x.work_id = pw.work_id AND NOT x.is_preprint))
                   UPDATE research_decisions d SET reason = 'preprint' FROM records r JOIN only_pp USING (work_id)
                   WHERE d.record_id = r.id AND d.project_id = %s AND d.stage = 'auto' AND d.decision = 'exclude'
                     AND d.reason = 'format' AND NOT d.by_user""", (pid,)).rowcount
        conn.execute("INSERT INTO app_state (key, value) VALUES (%s, %s) ON CONFLICT (key) DO NOTHING",
                     (PREPRINT_FIX_KEY, json.dumps({"changed": n})))
    if n:   # karar sayısı / zamanı değişmediği için imzalı önbellekler kendiliğinden yenilenmez
        for c in (_counts_cache, _metrics_cache, _screen_cache, _stats_cache):
            c.clear()
        log_event("events", "research_preprint_relabel",
                  f"Ön eleme: yalnızca ön baskısı olan {n} kaydın dışlama nedeni yayın türünden ön baskıya düzeltildi", {"changed": n})
    return n


def _screen(conn, pid: int, rows: dict, crit: dict, keep_gold: bool = False, only: list[int] | None = None) -> dict:
    """Ön eleme: eser başına neden (research.screen_work, tek kural) ve kullanıcının kararları (by_user) ile sayılar.
    keep_gold: altın setteki eserler elenecek olsa da havuzda tutulur (tamamlarken kullanıcı kararı olarak yazılır).
    Dönüş: counts, auto [(temsilci, neden, dışlansın mı)], samples {neden: [temsilci]}, gold_keep [temsilci]."""
    try:   # protokol temizlenerek okunur + h. adımındaki değişiklikler
        proto = research.effective_protocol((rows.get("question") or {}).get("data"), crit.get("overrides"))
    except research.StepError as e:
        raise HTTPException(e.status, str(e))
    # elle düzeltmeler (record_edits) kaynaktaki değerin önüne geçer: yıl, dil, tür. Dil kaydın elle düzeltilmiş / elle
    # seçilmiş dili, yoksa kaynağın bildirdiği dil (fastText ve yapay zekâ sonuçları burada kullanılmaz: kaynakta dili
    # olmayan eserler m. Dil tespiti adımına kalır); yayın türü yalnızca güvenilir kayıtlardan (format_reliable ya da
    # elle düzeltme). Eserin yılı (C2) yayımlanmış hâlin (ön baskı olmayan kayıtların) yılından, yoksa en geç yıldan.
    # Hız (1,3 milyon eserde ~6 dk → ~45 sn): düzeltmeler tek seferde toplanır (kayıt başına alt sorgu yok); kaynağın
    # bildirdiği dil meta açılmadan okunur: dil tespiti yapılmamış kayıtta meta dili geçerliyse (kısmi dizin
    # records_srclang_idx) records.language onun normalize hâlidir (catalog.derive → lang.record_language).
    year = "CASE WHEN ed.y ~ '^[0-9]{4}$' THEN ed.y::int ELSE x.year END"
    infos = [dict(r) for r in conn.execute(
        f"""WITH rep AS (SELECT x.work_id, min(rr.record_id) AS rep FROM research_records rr
                         JOIN records x ON x.id = rr.record_id
                         WHERE rr.project_id = %s AND x.work_id IS NOT NULL GROUP BY x.work_id),
                relx AS (SELECT DISTINCT dx.work_id FROM research_decisions d JOIN records dx ON dx.id = d.record_id
                         WHERE d.project_id = %s AND d.stage = 'rel' AND d.decision = 'exclude'),
                pool AS MATERIALIZED (SELECT rep.* FROM rep LEFT JOIN relx ON relx.work_id = rep.work_id
                                      WHERE relx.work_id IS NULL AND (%s::bigint[] IS NULL OR rep.work_id = ANY(%s))),
                retr AS MATERIALIZED (SELECT earlier_id AS id FROM relations WHERE kind = 'retraction' AND status = 'confirmed'),
                ed AS MATERIALIZED (SELECT record_id, max(value #>> '{{}}') FILTER (WHERE field = 'year') AS y,
                                           max(value #>> '{{}}') FILTER (WHERE field = 'language') AS l,
                                           max(value #>> '{{}}') FILTER (WHERE field = 'type_label') AS t
                                    FROM record_edits WHERE field IN ('year', 'language', 'type_label') GROUP BY record_id),
                srcl AS MATERIALIZED (SELECT s.id FROM records s WHERE {db.META_LANG_OK.format(m="s.meta")})
            SELECT pool.work_id, pool.rep,
                   array_remove(array_agg(DISTINCT CASE WHEN NOT x.is_preprint THEN {year} END), NULL) AS published,
                   array_remove(array_agg(DISTINCT {year}), NULL) AS years,
                   array_remove(array_agg(DISTINCT CASE WHEN COALESCE(ed.l, '') <> '' THEN ed.l
                       WHEN la.label = 'manual' THEN la.value
                       WHEN la.record_id IS NOT NULL THEN 'src:' || NULLIF(la.data->>'declared', '')
                       WHEN srcl.id IS NOT NULL THEN NULLIF(x.language, '') END), NULL) AS langs_certain,
                   array_remove(array_agg(DISTINCT CASE WHEN COALESCE(ed.t, '') <> '' THEN ed.t
                       WHEN x.format_reliable THEN x.type_label END), NULL) AS formats,
                   bool_or(x.retracted OR x.id IN (SELECT id FROM retr)) AS retracted,
                   bool_and(x.notice IS NOT NULL) AS notice,
                   bool_and(x.is_preprint) AS preprint
            FROM pool JOIN records x ON x.work_id = pool.work_id
            LEFT JOIN ed ON ed.record_id = x.id
            LEFT JOIN srcl ON srcl.id = x.id
            LEFT JOIN record_annotations la ON la.record_id = x.id AND la.kind = 'lang'
            GROUP BY pool.work_id, pool.rep""", (pid, pid, only, only))]
    user = {r["work_id"]: r for r in conn.execute(
        """SELECT x.work_id, d.decision, d.reason FROM research_decisions d JOIN records x ON x.id = d.record_id
           WHERE d.project_id = %s AND d.stage = 'auto' AND d.by_user""", (pid,))}
    gold_works = {x["work_id"] for x in gold.report(conn, pid)["items"] if x.get("work_id")}
    active = research.active_criteria(crit, proto)
    reasons: dict[str, int] = {}
    review: dict[str, int] = {}
    samples: dict[str, list] = {}
    auto, gold_lost, gold_keep = [], [], []
    excluded, over_inc, over_exc = 0, 0, 0
    for i in infos:
        i["langs_certain"] = _norm_langs(i["langs_certain"])
        i["year"], i["year_spread"] = research.work_year(i["published"], i["years"])
        why = research.screen_work(i, crit, proto, active)
        if why:
            reasons[why] = reasons.get(why, 0) + 1
            if len(samples.setdefault(why, [])) < SAMPLES_PER_REASON:
                samples[why].append(i["rep"])
        flag = None if why else research.review_flag(i, crit, proto, active)
        u = user.get(i["work_id"])
        if u:
            final_ex = u["decision"] == "exclude"
            over_inc += bool(why) and not final_ex
            over_exc += (not why) and final_ex
        elif why and i["work_id"] in gold_works and keep_gold:
            final_ex = False
            over_inc += 1
            gold_keep.append(i["rep"])
        else:
            final_ex = bool(why)
            auto.append((i["rep"], why or flag, bool(why)))
            if flag:
                review[flag] = review.get(flag, 0) + 1
        if final_ex and i["work_id"] in gold_works:
            gold_lost.append(i["rep"])
        excluded += final_ex
    total = len(infos)
    counts = {"total": total, "excluded": excluded, "included": total - excluded,
              "reasons": dict(sorted(reasons.items(), key=lambda x: -x[1])),
              "steps": research.waterfall(total, reasons, crit, proto),   # sırayla: çıkarılan / kalan (PRISMA)
              "review": review, "review_total": sum(review.values()),
              "overridden_include": over_inc, "overridden_exclude": over_exc,
              "gold_total": len(gold_works), "gold_lost": gold_lost, "gold_kept": len(gold_keep),
              "changed": research.overridden((rows.get("question") or {}).get("data"), crit.get("overrides"))}
    return {"counts": counts, "auto": auto, "samples": samples, "gold_keep": gold_keep}


def _norm_langs(values) -> list[str]:
    import lang
    return sorted({c for c in (lang.normalize(v[4:] if v.startswith("src:") else v) for v in values or [] if v) if c})


def _lang_stage(conn, pid: int, rows: dict, only: set[int] | None = None) -> dict:
    """m. Dil tespiti (yalnızca İngilizce) — havuzda kalan eserler. Dili kesin bilinen (elle
    düzeltilen / seçilen ya da kaynağın bildirdiği) eser buna göre kalır ya da dışlanır (i'de dil ölçütü kapatıldıysa
    kaynağa göre burada dışlanır; onay gerekmez). Kaynakta dili olmayan eserler fastText ve yapay zekâ önerisiyle
    kullanıcının kararına kalır: “Dışla” (desteklenmeyen dil işareti) dışlar, “Tut” kaydın dilini İngilizce yapar; karar
    verilmeyen eser havuzda kalır. Dönüş: auto [(temsilci, neden, dışlansın mı)], counts.

    3.1.8: eskiden havuzun tüm kayıtları birleştirilip her kaydın meta'sından dil okunuyordu (~7 dakika). Artık
    kümeler ayrı sorgularla: elle düzeltilen / seçilen dil, desteklenmeyen dil işareti ve dil tespiti sonucunun
    declared'ı (az satır), meta dili olan / İngilizce olan eserler (kısmi dizinler, db.ensure_lang_indexes). Dil
    değerleri yalnızca kaynak dili İngilizce olmayan eserler için okunur. Sonuç eskisiyle aynı (test_v318)."""
    ev = "(SELECT e.value #>> '{}' FROM record_edits e WHERE e.record_id = x.id AND e.field = 'language')"
    noann = "NOT EXISTS (SELECT 1 FROM record_annotations ya WHERE ya.record_id = x.id AND ya.kind = 'lang')"

    def groups(sql: str, params=()) -> dict[int, list]:
        g: dict[int, set] = {}
        for r in conn.execute(sql, params):
            if r["v"] is not None:
                g.setdefault(r["work_id"], set()).add(r["v"])
        return {w: sorted(v) for w, v in g.items()}

    cand = conn.execute(f"WITH {_rep_cte('lang')} SELECT work_id, rid FROM cand ORDER BY rid", (pid, pid)).fetchall()
    if only is not None:   # 4.3.4 artımlı işleme: yalnızca yeni eserler
        cand = [r for r in cand if r["work_id"] in only]
    explicit = groups(f"""SELECT x.work_id, CASE WHEN COALESCE({ev}, '') <> '' THEN {ev} WHEN la.label = 'manual' THEN la.value END AS v
        FROM records x LEFT JOIN record_annotations la ON la.record_id = x.id AND la.kind = 'lang'
        WHERE x.id IN (SELECT record_id FROM record_edits WHERE field = 'language'
                       UNION SELECT record_id FROM record_annotations WHERE kind = 'lang' AND label = 'manual')""")
    excluded = groups("""SELECT x.work_id, lx.value AS v FROM record_annotations lx JOIN records x ON x.id = lx.record_id
                         WHERE lx.kind = 'lang_excluded'""")
    declared = groups("""SELECT x.work_id, ya.data->>'declared' AS v FROM record_annotations ya JOIN records x ON x.id = ya.record_id
                         WHERE ya.kind = 'lang' AND NULLIF(ya.data->>'declared', '') IS NOT NULL""")
    meta_any = {r["work_id"] for r in conn.execute(
        f"SELECT DISTINCT x.work_id FROM records x WHERE {db.META_LANG_OK.format(m='x.meta')} AND {noann}")}
    meta_en = {r["work_id"] for r in conn.execute(
        f"SELECT DISTINCT x.work_id FROM records x WHERE {db.META_LANG_EN.format(m='x.meta')} AND {noann}")}
    out = []
    counts = {"pool": 0, "src_ok": 0, "src_excluded": 0, "kept": 0, "decided_excluded": 0, "uncertain": 0, "by_lang": {}}

    def decide(rid, ok, langs, key):
        if ok:
            counts[key[0]] += 1
            out.append((rid, None, False))
        else:
            counts[key[1]] += 1
            for x in langs:
                counts["by_lang"][x] = counts["by_lang"].get(x, 0) + 1
            out.append((rid, "language", True))

    need = {}   # kaynak dili var ama İngilizce olduğu dizinden bilinmeyen eserler: dil değerleri okunur
    for r in cand:
        w, rid = r["work_id"], r["rid"]
        counts["pool"] += 1
        exp = _norm_langs(explicit.get(w))
        if exp:
            decide(rid, "en" in exp, exp, ("kept", "decided_excluded"))
        elif excluded.get(w):
            decide(rid, False, [x for x in excluded[w] if x != "und"] or ["und"], (None, "decided_excluded"))
        elif w in meta_en or "en" in _norm_langs(declared.get(w)):
            decide(rid, True, [], ("src_ok", "src_excluded"))
        elif w in meta_any or w in declared:
            need[w] = rid
        else:
            counts["uncertain"] += 1
            out.append((rid, None, False))
    if need:
        vals: dict[int, list] = {w: list(declared.get(w) or []) for w in need}
        for r in conn.execute(f"""SELECT x.work_id, x.meta->>'language' AS v FROM records x
                                  WHERE x.work_id = ANY(%s) AND {db.META_LANG_OK.format(m='x.meta')} AND {noann}""",
                              (list(need),)):
            vals[r["work_id"]].append(r["v"])
        for w, rid in need.items():
            src = _norm_langs(vals[w])
            if src:
                decide(rid, "en" in src, src, ("src_ok", "src_excluded"))
            else:
                counts["uncertain"] += 1
                out.append((rid, None, False))
    counts["excluded"] = counts["src_excluded"] + counts["decided_excluded"]
    counts["certain_ok"] = counts["src_ok"] + counts["kept"]
    counts["languages"] = list(research.SUPPORTED_LANGS)
    return {"auto": out, "counts": counts}


def _lang_open_reps(pid: int) -> list[int]:
    """l. adımında fastText'e girecek eserler (temsilci kayıt): otomatik elemeden (rel / auto) geçmiş ve hiçbir
    kaydında kaynağın bildirdiği dil olmayan eserler. Kaynağa göre elenenler fastText ve yapay zekâya girmez.
    3.1.9: kaynak dili olan eserler kümesiyle karma birleştirme (db.src_lang_works_sql; eskiden kayıt başına ilişkili
    alt sorgu, 25 dakikayı aşıyordu)."""
    with db.connect() as conn:
        db.apply_tuning(conn)
        return [r["rid"] for r in conn.execute(
            f"""WITH pool AS MATERIALIZED ({db_research_pool_sql('%s')}),   -- 3.1.4: havuz (hiçbir aşamada dışlanmamış)
                src AS MATERIALIZED ({db.src_lang_works_sql()}),
                rep AS (SELECT x.work_id, min(rr.record_id) AS rid FROM research_records rr JOIN records x ON x.id = rr.record_id
                        WHERE rr.project_id = %s AND x.work_id IS NOT NULL GROUP BY x.work_id)
                SELECT rep.rid FROM rep JOIN pool ON pool.work_id = rep.work_id LEFT JOIN src ON src.work_id = rep.work_id
                WHERE src.work_id IS NULL ORDER BY rep.rid""", (pid, pid))]


@router.get("/api/research/{pid}/language/preview")
def language_preview(pid: int):
    """l. adımı: dil elemesinin sayıları (kaydetmeden): havuz, dili kesin ve uygun, dili kesin ve uygun değil (dile
    göre), dili belirsiz (yapay zekâya sorulabilir)."""
    def run():
        with db.connect() as conn:
            _, rows = _load(conn, pid)
            db.apply_tuning(conn)
            return _lang_stage(conn, pid, rows)["counts"]
    return _db_call(run)


def prisma_snapshot(conn, pid: int) -> dict:
    """Havuzun o anki PRISMA kutuları ve filtre satırları (research.prisma_snapshot) + zaman, altın setin durumu
    (4.1.1, gold.summary) ve araştırmada kullanılan yapay zekâ modelleri / istem sürümleri (ai_usage)."""
    # 4.1.2 kontrol noktalarında çalışma tablosundan çıkarılanlar (research_removed) da sayılır
    rows = conn.execute("""SELECT stage, reason, count(*) AS n FROM (
                               SELECT stage, reason FROM research_pool WHERE project_id = %s AND state = 'out'
                               UNION ALL SELECT stage, reason FROM research_removed WHERE project_id = %s) s
                           GROUP BY 1, 2""", (pid, pid)).fetchall()
    pool_in = conn.execute("SELECT count(*) AS n FROM research_pool WHERE project_id = %s AND state = 'in'",
                           (pid,)).fetchone()["n"]
    from datetime import datetime, timezone
    return {**research.prisma_snapshot([dict(r) for r in rows], pool_in),
            "gold": gold.summary(gold.report(conn, pid)), "ai": ai_usage(conn, pid),
            "at": datetime.now(timezone.utc).isoformat(timespec="seconds")}


def ai_usage(conn, pid: int) -> list[dict]:
    """Araştırmada üretilmiş yapay zekâ önerilerinin modeli ve istem sürümü (yöntem metni, tekrarlanabilirlik):
    araştırmanın tarama önerileri (aşama başına) ve araştırmanın kayıtlarındaki dil / ilişki / mükerrer önerileri."""
    rows = conn.execute(
        """SELECT stage AS task, model, prompt_version, count(*) AS n FROM research_ai_suggestions
           WHERE project_id = %s GROUP BY 1, 2, 3
           UNION ALL
           SELECT j.kind, j.model, j.prompt_version, count(*) FROM ai_judgments j
           WHERE EXISTS (SELECT 1 FROM research_records rr WHERE rr.project_id = %s AND rr.record_id = j.record_id)
           GROUP BY 1, 2, 3
           UNION ALL
           SELECT 'lang', substr(v.detector, 4), v.version, count(*) FROM lang_votes v
           WHERE v.detector LIKE 'ai:%%' AND EXISTS (SELECT 1 FROM research_records rr WHERE rr.project_id = %s AND rr.record_id = v.record_id)
           GROUP BY 1, 2, 3 ORDER BY 1, 4 DESC""", (pid, pid, pid)).fetchall()
    return [dict(r) for r in rows]


def _write_stage(conn, pid: int, stage: str, auto: list[tuple]) -> None:
    """Otomatik aşamanın (auto, topic, sim) kararları: kullanıcı kararları (by_user) korunur, diğerleri güncellenir;
    yeni listede olmayan otomatik kararlar silinir. 4.1.2: önce yazılır, sonra silinir (eskiden sil-yaz): arada
    kararsız kalan eser havuz tetikleyicisinde "in" sayılıp kontrol noktasında çıkarıldığı yerden geri dönüyordu."""
    db.insert_decisions(conn, [(pid, rid, stage, "exclude" if ex else "include", why, False, None) for rid, why, ex in auto],
                        "auto")
    conn.execute("""DELETE FROM research_decisions d WHERE d.project_id = %s AND d.stage = %s AND NOT d.by_user
                    AND NOT EXISTS (SELECT 1 FROM unnest(%s::bigint[]) u(id) WHERE u.id = d.record_id)""",
                 (pid, stage, [x[0] for x in auto]))


def _checkpoint_restore(conn, pid: int, step: str) -> int:
    """Kontrol noktası yeniden onaylanacak: o noktada çıkarılan eserler çalışma tablosuna döner (durumları günlükten
    yeniden hesaplanır). Dönüş: geri dönen eser sayısı."""
    works = [r["work_id"] for r in conn.execute(
        "DELETE FROM research_removed WHERE project_id = %s AND step = %s RETURNING work_id", (pid, step))]
    if works:
        conn.execute("SELECT pool_refresh(%s, %s::bigint[])", (pid, works))
        _progress_restored(conn, pid, step, works)
    return len(works)


def _progress_restored(conn, pid: int, step: str, works: list[int]) -> None:
    """4.3.4 kontrol noktasında çıkarılıp havuza dönen eserler (satırları yeniden oluştu): o noktadan önceki adımı
    geçmiş sayılır."""
    i = research.chain_pos(step)
    if works and i > 0:
        conn.execute("UPDATE research_pool SET step_done = %s WHERE project_id = %s AND work_id = ANY(%s) AND step_done IS NULL",
                     (research.CHAIN[i - 1], pid, works))


def _checkpoint_remove(conn, pid: int, step: str, works: list[int] | None = None) -> int:
    """Kontrol noktasında onaylanan dışlamalar: research_pool'da "out" olan eserler research_removed'a taşınır
    (aşama ve neden PRISMA için saklanır; karar günlüğü değişmez). works (4.3.4 artımlı işleme): yalnızca bu eserler."""
    return conn.execute(
        """WITH m AS (INSERT INTO research_removed (project_id, work_id, step, stage, reason)
                      SELECT project_id, work_id, %s, stage, reason FROM research_pool
                      WHERE project_id = %s AND state = 'out' AND (%s::bigint[] IS NULL OR work_id = ANY(%s))
                      ON CONFLICT (project_id, work_id) DO NOTHING RETURNING work_id)
           DELETE FROM research_pool p USING m WHERE p.project_id = %s AND p.work_id = m.work_id""",
        (step, pid, works, works, pid)).rowcount


def pool_freeze(conn, pid: int) -> dict:
    """4.3.2 (B10, v4 tasarımı §2) havuzun son hâli: o. adımı tamamlanınca havuzdaki eserler tarihli sürüm olarak
    saklanır (research_pool_versions). Havuz son sürümden beri değişmediyse yeni sürüm açılmaz. Dönüş: {version, at,
    works, added, removed} (added / removed: önceki sürüme göre)."""
    works = [r["work_id"] for r in conn.execute(
        "SELECT work_id FROM research_pool WHERE project_id = %s AND state = 'in' ORDER BY work_id", (pid,))]
    last = conn.execute("""SELECT version, created_at, work_ids FROM research_pool_versions WHERE project_id = %s
                           ORDER BY version DESC LIMIT 1""", (pid,)).fetchone()
    if last and list(last["work_ids"]) == works:
        return {"version": last["version"], "at": last["created_at"].isoformat(timespec="seconds"), "works": len(works),
                "added": 0, "removed": 0, "new": False}
    prev = set(last["work_ids"]) if last else set()
    cur = set(works)
    v = (last["version"] + 1) if last else 1
    r = conn.execute("""INSERT INTO research_pool_versions (project_id, version, works, work_ids, prisma)
                        VALUES (%s, %s, %s, %s, %s) RETURNING created_at""",
                     (pid, v, len(works), works, Jsonb(prisma_snapshot(conn, pid)))).fetchone()
    out = {"version": v, "at": r["created_at"].isoformat(timespec="seconds"), "works": len(works),
           "added": len(cur - prev) if last else 0, "removed": len(prev - cur), "new": True}
    _event(conn, pid, "edit", "pool_version", out)
    return out


def pool_versions(conn, pid: int) -> dict:
    """Havuzun sürümleri (yeniden eskiye) ve güncel havuzun son sürümden farkı."""
    rows = conn.execute("""SELECT version, created_at, works, work_ids FROM research_pool_versions WHERE project_id = %s
                           ORDER BY version DESC""", (pid,)).fetchall()
    cur = {r["work_id"] for r in conn.execute(
        "SELECT work_id FROM research_pool WHERE project_id = %s AND state = 'in'", (pid,))}
    diff = None
    if rows:
        last = set(rows[0]["work_ids"])
        diff = {"added": len(cur - last), "removed": len(last - cur)}
    return {"versions": [{"version": r["version"], "at": r["created_at"].isoformat(timespec="seconds"), "works": r["works"]}
                         for r in rows], "current": len(cur), "diff": diff}


@router.get("/api/research/{pid}/pool/versions")
def research_pool_versions(pid: int):
    """4.3.2 havuzun dondurulmuş sürümleri (o. adımı) ve güncel havuzun farkı (p. adımı bunu gösterir)."""
    def run():
        with db.connect() as conn:
            _load(conn, pid)
            return pool_versions(conn, pid)
    return _db_call(run)


def _stale_after(conn, pid: int, rows: dict, step: str) -> list[str]:
    """Adımdan sonraki tamamlanmış adımlar güncellenmeli olur (karar geçmişine yazılır)."""
    stale = [k for k in research.STEP_KEYS[research.STEP_KEYS.index(step) + 1:] if (rows.get(k) or {}).get("state") == "done"]
    if stale:
        conn.execute("UPDATE research_steps SET state = 'stale', updated_at = now() "
                     "WHERE project_id = %s AND step = ANY(%s)", (pid, stale))
        _event(conn, pid, step, "stale", {"steps": stale})
    return stale


class ScreenIn(BaseModel):
    criteria: dict[str, Any] = {}
    keep_gold: bool = False


@router.post("/api/research/{pid}/screen/preview")
def screen_preview(pid: int, body: ScreenIn):
    """h. ön eleme: ölçütlere göre sayılar, neden başına örnek dışlananlar ve altın setten elenecekler (kaydetmeden;
    kontrol noktasının onay penceresi bunu gösterir)."""
    def run():
        with db.connect() as conn:
            _, rows = _load(conn, pid)
            try:
                crit = research.screen_criteria(body.criteria)
            except research.StepError as e:
                raise HTTPException(e.status, str(e))
            sc = _screen_cached(conn, pid, rows, crit, keep_gold=body.keep_gold)
            why = {rid: w for rid, w, _ in sc["auto"]}
            ids = [rid for v in sc["samples"].values() for rid in v] + sc["counts"]["gold_lost"]
            info = {r["id"]: dict(r) for r in conn.execute(
                """SELECT id, work_id, meta->>'title' AS title, year, language, type_label, source FROM records
                   WHERE id = ANY(%s)""", (ids,))} if ids else {}
            samples = [{**info[rid], "reason": reason} for reason, v in sc["samples"].items() for rid in v if rid in info]
            lost = [{**info[rid], "reason": why.get(rid)} for rid in sc["counts"]["gold_lost"] if rid in info]
        return {**sc["counts"], "samples": samples, "gold_lost_items": lost,
                "running": [v["label"] for v in _prep_running().values()]}
    return _db_call(run)


@router.get("/api/research/{pid}/checkpoint")
def checkpoint_status(pid: int):
    """4.1.2 kontrol noktalarında çalışma tablosundan çıkarılan eserler: adım başına toplam ve PRISMA satırları."""
    def run():
        with db.connect() as conn:
            _load(conn, pid)
            out: dict = {}
            for r in conn.execute("""SELECT step, stage, reason, count(*) AS n, max(removed_at) AS at FROM research_removed
                                     WHERE project_id = %s GROUP BY 1, 2, 3 ORDER BY 4 DESC""", (pid,)):
                c = out.setdefault(r["step"], {"removed": 0, "lines": [], "at": None})
                _, key, label = research.prisma_line(r["stage"], r["reason"])
                c["removed"] += r["n"]
                c["lines"].append({"stage": r["stage"], "reason": r["reason"], "line": label, "n": r["n"]})
                c["at"] = max(filter(None, [c["at"], r["at"].isoformat()]))
        return {"checkpoints": out}
    return _db_call(run)


@router.get("/api/research/{pid}/screen/protocol")
def screen_protocol(pid: int):
    """h. adımı: protokoldeki (c) ölçütler (temizlenmiş; değiştirilebilen anahtarlar)."""
    def run():
        with db.connect() as conn:
            _, rows = _load(conn, pid)
        base = research.protocol((rows.get("question") or {}).get("data"))
        return {k: base.get(k) for k in research.PROTO_FILTERS}
    return _db_call(run)


@router.get("/api/research/{pid}/decisions")
def list_decisions(pid: int, stage: str = "auto", decision: str | None = None, reason: str | None = None,
                   review: bool = False, page: int = Query(1, ge=1), page_size: int = Query(50, ge=1, le=200)):
    """Eser başına kararlar (temsilci kayıt bilgisiyle). review: dahil kalan ama elle karar gerektiren (bilgisi eksik)."""
    def run():
        where, params = ["d.project_id = %s", "d.stage = %s"], [pid, stage]
        if review:
            where.append("d.reason LIKE 'review\\_%%' AND NOT d.by_user")
        if decision in ("include", "exclude"):
            where.append("d.decision = %s"); params.append(decision)
        if reason:
            where.append("d.reason = %s"); params.append(reason)
        cond = " AND ".join(where)
        with db.connect() as conn:
            _load(conn, pid)
            total = conn.execute(f"SELECT count(*) AS n FROM research_decisions d WHERE {cond}", params).fetchone()["n"]
            items = [dict(r) for r in conn.execute(
                f"""SELECT d.record_id, d.decision, d.reason, d.by_user, d.note, d.decided_at, r.work_id,
                           r.meta->>'title' AS title, r.year, r.language, r.type_label, r.source, r.meta->>'doi' AS doi
                    FROM research_decisions d JOIN records r ON r.id = d.record_id WHERE {cond}
                    ORDER BY d.by_user DESC, d.reason NULLS LAST, r.id LIMIT %s OFFSET %s""",
                params + [page_size, (page - 1) * page_size])]
        return {"total": total, "items": items, "page": page, "page_size": page_size}
    return _db_call(run)


class DecisionIn(BaseModel):
    record_ids: list[int] = Field(min_length=1, max_length=500)
    stage: str = "auto"
    decision: str = Field(pattern="^(include|exclude|reset)$")
    note: str | None = Field(None, max_length=1000)


@router.post("/api/research/{pid}/decisions")
def set_decisions(pid: int, body: DecisionIn):
    """Kullanıcının kararı (Dahil et / Dışla / otomatiğe dön) otomatik aşamalarda (h. ön eleme, j. anahtar kelime
    taraması, n. konu benzerliği). Adım tamamlanmışsa sayılar güncellenir, sonraki tamamlanmış adımlar güncellenmeli olur; kararlar karar
    geçmişine yazılır."""
    if body.stage not in research.AUTO_STAGES:
        raise HTTPException(422, "Bu aşama henüz hazır değil.")
    stage, step_key = body.stage, research.AUTO_STAGES[body.stage]

    def run():
        with db.connect() as conn:
            conn.execute("SELECT 1 FROM research_projects WHERE id = %s FOR UPDATE", (pid,))
            p, rows = _load(conn, pid)
            step = rows.get(step_key) or {}
            if step.get("state") not in ("done", "stale"):
                raise HTTPException(409, {"auto": "Önce ön elemeyi tamamlayın.",
                                          "sim": "Önce konu benzerliği adımını tamamlayın."}.get(stage,
                                                                                               "Önce anahtar kelime taramasını tamamlayın."))
            if stage == "sim" and (step.get("data") or {}).get("skipped"):
                raise HTTPException(409, "Konu benzerliği adımı atlandı; bu aşamada karar yok.")
            # eserin araştırmadaki kayıtları: eski kararları (otomatik ve kullanıcı) silinir, karar temsilciye yazılır
            reps = [r["rep"] for r in conn.execute(
                """SELECT min(rr.record_id) AS rep FROM research_records rr JOIN records x ON x.id = rr.record_id
                   WHERE rr.project_id = %s AND x.work_id IN (SELECT work_id FROM records WHERE id = ANY(%s))
                   GROUP BY x.work_id""", (pid, body.record_ids))]
            if not reps:
                raise HTTPException(404, "Kayıt araştırmada bulunamadı.")
            conn.execute("""DELETE FROM research_decisions d USING records x WHERE d.project_id = %s AND d.stage = %s
                            AND x.id = d.record_id AND x.work_id IN (SELECT work_id FROM records WHERE id = ANY(%s))""",
                         (pid, stage, reps))
            if body.decision != "reset":
                db.insert_decisions(conn, [(pid, rid, stage, body.decision, "user", True, body.note) for rid in reps])
            return _recompute_auto(conn, pid, rows, stage, {"decision": body.decision, "records": reps[:50], "n": len(reps)})
    return _db_call(run)


def _recompute_auto(conn, pid: int, rows: dict, stage: str, info: dict) -> dict:
    """Otomatik aşamada (auto, topic, sim) kullanıcı kararından sonra: adım tamamlanmışsa otomatik kararlar yeniden
    yazılır (otomatiğe dönen eserler), sayılar adımın verisinde güncellenir ve sonraki tamamlanmış adımlar güncellenmeli
    olur (ör. ön elemede dahil edilen eser anahtar kelime taramasında değerlendirilmemiştir). Tamamlanmamış adımda
    (j. adımında yapay zekâ önerisi uygulanırken) yalnızca karar geçmişine yazılır. Dönüş: sayılar."""
    step_key = research.AUTO_STAGES[stage]
    step = rows.get(step_key) or {}
    saved = ((step.get("data") or {}).get("criteria")) or {}
    if stage == "auto":
        sc = _screen_cached(conn, pid, rows, research.screen_criteria(saved), keep_gold=bool((step.get("data") or {}).get("keep_gold")))
    elif stage == "sim":
        import api_topic_sim
        sc = api_topic_sim.recompute_after_decision(conn, pid, rows, saved)
    else:
        sc = _kw_screen(conn, pid, _kw_criteria(rows, saved))
    if step.get("state") in ("done", "stale"):
        _write_stage(conn, pid, stage, sc["auto"])
        data = {**(step.get("data") or {}), "counts": sc["counts"]}
        conn.execute("UPDATE research_steps SET data = %s, updated_at = now() WHERE project_id = %s AND step = %s",
                     (Jsonb(data), pid, step_key))
        _stale_after(conn, pid, rows, step_key)
    _event(conn, pid, step_key, "decision", info)
    conn.execute("UPDATE research_projects SET updated_at = now() WHERE id = %s", (pid,))
    return sc["counts"]


# --- j. anahtar kelime taraması ----------------------------------------------------------------------------

INDEX_GEN = "search_index_gen"       # app_state: dizin her güncellendiğinde artar (terim önbelleğinin imzası)
_index_cache: dict[int, tuple] = {}  # araştırma → (imza, zaman, durum)
_pool_cache: dict[int, tuple] = {}   # araştırma → (imza, {eser: (temsilci, zengin)})
INDEX_TTL = 600   # sn; tamamlama ve dizin işinin bitişi taze okur


def _ts_version() -> str:
    return f"{textsearch.VERSION}.{DERIVE_VERSION}"


def _index_task():
    return next((j for j in scan_jobs.values() if j.kind == "search_index" and j.state == "running"), None)


def _index_gen(conn) -> str:
    row = conn.execute("SELECT value FROM app_state WHERE key = %s", (INDEX_GEN,)).fetchone()
    return row["value"] if row else "0"


def _topic_works_cte() -> str:
    """Anahtar kelime taramasının adayları w(work_id): rel ve auto (h. ön eleme) aşamalarında dışlanmamış eserler. Parametreler (pid, pid).
    _rep_cte('topic') ile aynı küme (eser × aşama başına tek karar: kararlar yazılırken eserin eski kararı silinir),
    ama tüm aşamaların kararlarını sıralamadığı için gerçek veride ~2,5 kat hızlı (1 milyon kayıtta 24 → 9 sn)."""
    return """w AS (SELECT DISTINCT x.work_id FROM research_records rr JOIN records x ON x.id = rr.record_id
                    WHERE rr.project_id = %s AND x.work_id IS NOT NULL
                  EXCEPT SELECT dx.work_id FROM research_decisions d JOIN records dx ON dx.id = d.record_id
                    WHERE d.project_id = %s AND d.stage IN ('rel', 'auto') AND d.decision = 'exclude')"""


def _index_status(conn, pid: int, fresh: bool = False) -> dict:
    """Anahtar kelime taramasının adaylarının dizin durumu eser başına (aday eser, güncel, eksik / eski; records: adayların kayıt
    sayısı). Kayıt sayısı, kararlar, dizin kuşağı değişince ya da INDEX_TTL saniyede yeniden hesaplanır. 3.1.10: dizin
    eser başına tek satırdır; eserin tüm kaynaklardaki kayıtlarının metni birleşir (ör. PubMed kaydındaki MeSH,
    Crossref kaydındaki özet)."""
    r = conn.execute("""SELECT (SELECT count(*) FROM research_records WHERE project_id = %s) AS n,
                               (SELECT count(*) FROM research_decisions WHERE project_id = %s AND stage IN ('rel', 'auto')) AS d,
                               (SELECT max(decided_at) FROM research_decisions WHERE project_id = %s AND stage IN ('rel', 'auto')) AS t,
                               (SELECT count(*) FROM works) AS w""", (pid, pid, pid)).fetchone()
    sig = (r["n"], r["d"], r["t"], r["w"], _index_gen(conn))
    hit = _index_cache.get(pid)
    if not fresh and hit and hit[0] == sig and time.time() - hit[1] < INDEX_TTL and _index_task() is None:
        return dict(hit[2])
    db.apply_tuning(conn)
    st = textsearch.status(conn, _topic_works_cte(), (pid, pid), _ts_version())
    _index_cache[pid] = (sig, time.time(), st)
    return dict(st)


def _leaf_sig(conn) -> tuple:
    r = conn.execute("""SELECT (SELECT count(*) FROM works) AS w, (SELECT max(id) FROM records) AS m,
                               (SELECT count(*) FROM fulltexts WHERE text IS NOT NULL) AS f""").fetchone()
    return (_index_gen(conn), r["w"], r["m"], r["f"])


def _topic_pool(conn, pid: int) -> dict[int, tuple[int, bool]]:
    """Anahtar kelime taramasının adayları (rel ve auto aşamalarında dışlanmamış eserler): eser → (temsilci kayıt, özeti ya da
    anahtar kelimesi var mı)."""
    sig = _stats_sig(conn, pid) + (_index_gen(conn),)
    hit = _pool_cache.get(pid)
    if hit and hit[0] == sig:
        return hit[1]
    db.apply_tuning(conn)
    pool = {r["work_id"]: (r["rid"], r["rich"]) for r in conn.execute(
        f"""WITH {_rep_cte('topic')}
            SELECT cand.work_id, cand.rid, COALESCE(s.rich, false) AS rich
            FROM cand LEFT JOIN work_search s ON s.work_id = cand.work_id""", (pid, pid))}
    _pool_cache.clear()   # tek araştırmanın kümesi tutulur (bellek)
    _pool_cache[pid] = (sig, pool)
    return pool


def _kw_groups(rows: dict) -> list:
    """d. Anahtar kelimeler adımının kavram grupları (j. adımda gruplar düzenlenmemişse kullanılır)."""
    return ((rows.get("keywords") or {}).get("data") or {}).get("groups") or []


def _kw_criteria(rows: dict, criteria: dict | None) -> dict:
    """j. ölçütleri; Bilgisiz sıralaması açıksa gömme modeli ve konu metninin özeti de (rank: puanlar buna bağlı,
    imzaya da girer)."""
    try:
        crit = research.keyword_criteria(criteria or {}, _kw_groups(rows))
    except research.StepError as e:
        raise HTTPException(e.status, str(e))
    if crit["sparse_rank"]:
        crit["rank"] = _kw_rank_key(rows)
    return crit


def _kw_rank_key(rows: dict) -> dict:
    """Bilgisiz sıralamasının gömme modeli (n. adımınkiyle aynı) ve konu metni (protokolden)."""
    import topic_sim
    try:
        model = research.sim_criteria(((rows.get("topic_ai") or {}).get("data") or {}).get("criteria") or {})["model"]
    except research.StepError:
        model = research.SIM_DEFAULT_MODEL
    text = research.sim_query_text(rows)
    return {"model": model, "query": text, "qhash": topic_sim.query_hash(model, text)}


def _kw_sig(crit: dict) -> str:
    """Ölçütlerin imzası: kaçak denetimi örneklemi buna bağlıdır (ölçüt değişince yeni örneklem gerekir)."""
    return hashlib.sha1(json.dumps(crit, sort_keys=True).encode()).hexdigest()[:16]


def _kw_screen(conn, pid: int, crit: dict, keep_gold: bool = False, only: set[int] | None = None,
               cut: float | None = None) -> dict:
    """j. anahtar kelime taraması (v4 tasarımı §3 B4): her kavram grubunun terimleri başlıkta (A) ve anahtar kelime /
    özette (B, C) ayrı aranır, eser research.keyword_class ile sınıflanır; hariç tutma sorgusu ve derleme işaretleri
    havuzda kalanlara uygulanır. Kullanıcının kararları (yapay zekâ önerisinden uygulananlar dahil) önce gelir.
    Dönüş: counts, auto [(temsilci, neden, dışlansın mı)], samples {sınıf / neden: [temsilci]}, gold_keep,
    candidates (kaçak denetiminin evreni: anahtar kelimeyle eleme adayları), band (yapay zekâ bandı: karar bekleyen kısmi
    eşleşmeler ve sıralamada en benzer dilimdeki Bilgisiz eserler [(eser, temsilci)]), sparse (Bilgisiz sınıfın eserleri).
    Bilgisiz sıralaması (4.1.5): puanı en benzer dilimde (research.sparse_cut) olan Bilgisiz eser havuzda kalır ve
    yapay zekâ bandına girer; puanı olmayan eleme adayı kalır (tamamlamak için sıralama tamamlanmalı)."""
    pool = _topic_pool(conn, pid)
    if only is not None:   # 4.3.4 artımlı işleme: yalnızca yeni eserler; Bilgisiz sıralamasının sınırı adımdaki (cut)
        pool = {w: v for w, v in pool.items() if w in only}
    universe = frozenset(pool)
    leaf = _leaf_sig(conn)
    db.apply_tuning(conn)
    groups, required = crit["groups"], [g for g in crit["groups"] if g["required"]]
    hits: dict[int, int] = {}
    title_any: set[int] = set()
    gstats = []
    for g in groups:
        t, b = set(), set()
        for term in g["terms"]:
            r = textsearch.term_fields(conn, term, universe, leaf)
            if r:
                t |= r[0]
                b |= r[1]
        title_any |= t
        both = t | b
        if g["required"]:
            for w in both:
                hits[w] = hits.get(w, 0) + 1
        gstats.append({"concept": g["concept"], "required": g["required"], "title": len(t), "body": len(b), "any": len(both)})
    cls: dict[int, tuple] = {}
    for w, (rid, rich) in pool.items():
        cls[w] = research.keyword_class(hits.get(w, 0), len(required), w in title_any, bool(rich), crit)
    sparse = [w for w, c in cls.items() if c[0] == "sparse"]
    rank = None
    if crit.get("rank"):
        scores = {r["work_id"]: r["score"] for r in conn.execute(
            "SELECT work_id, score FROM research_kw_scores WHERE project_id = %s AND model = %s AND qhash = %s",
            (pid, crit["rank"]["model"], crit["rank"]["qhash"]))}
        got = [scores[w] for w in sparse if w in scores]
        if only is None or cut is None:
            cut = research.sparse_cut(got, crit["sparse_top"])
        top = 0
        if cut is not None:
            for w in sparse:
                if scores.get(w, -2) >= cut:
                    cls[w] = ("sparse", "review_sparse", False)
                    top += 1
        rank = {"sparse": len(sparse), "scored": len(got), "missing": len(sparse) - len(got), "top": top,
                "cut": round(cut, 4) if cut is not None else None, "model": crit["rank"]["model"]}
    kept = frozenset(w for w, c in cls.items() if not c[2])
    try:
        xnode = textsearch.parse(crit.get("exclude_query"))
        if xnode is not None:
            textsearch.check_terms(conn, xnode)
        excl = textsearch.evaluate(conn, xnode, research.KW_FIELDS, kept, leaf) if xnode is not None and kept else frozenset()
    except textsearch.TopicQueryError as e:
        raise HTTPException(422, str(e))
    by_signal = textsearch.review_works(conn, kept - excl, crit["review_signals"], leaf) if crit["exclude_reviews"] else {}
    reviews = frozenset().union(*by_signal.values()) if by_signal else frozenset()
    user = {r["work_id"]: (r["decision"], r["reason"]) for r in conn.execute(
        """SELECT x.work_id, d.decision, d.reason FROM research_decisions d JOIN records x ON x.id = d.record_id
           WHERE d.project_id = %s AND d.stage = 'topic' AND d.by_user""", (pid,))}
    gold_works = {x["work_id"] for x in gold.report(conn, pid)["items"] if x.get("work_id")}
    classes = {k: 0 for k in research.KW_CLASSES}
    reasons: dict[str, int] = {}
    review: dict[str, int] = {}
    samples: dict[str, list] = {}
    auto, candidates, band, gold_lost, gold_keep = [], [], [], [], []
    excluded = over_inc = over_exc = ai_excluded = 0
    for w, (rid, _rich) in pool.items():
        c, why, ex = cls[w]
        classes[c] += 1
        if not ex and w in excl:
            why, ex = "topic_exclude", True
        elif not ex and w in reviews:
            why, ex = "topic_review", True
        if ex:
            reasons[why] = reasons.get(why, 0) + 1
        key = why if ex else c
        if len(samples.setdefault(key, [])) < SAMPLES_PER_REASON:
            samples[key].append(rid)
        u = user.get(w)
        if u:
            final_ex = u[0] == "exclude"
            over_inc += ex and not final_ex
            over_exc += (not ex) and final_ex and u[1] != "topic_ai"
            ai_excluded += final_ex and u[1] == "topic_ai"
        elif ex and w in gold_works and keep_gold:
            final_ex = False
            over_inc += 1
            gold_keep.append(rid)
        else:
            final_ex = ex
            auto.append((rid, why, ex))
            if why and not ex:
                review[why] = review.get(why, 0) + 1
            if ex and why in ("topic_nomatch", "topic_sparse"):
                candidates.append(rid)
            if why in ("review_partial", "review_sparse") and not ex:
                band.append((w, rid))
        if final_ex and w in gold_works:
            gold_lost.append(rid)
        excluded += final_ex
    if ai_excluded:
        reasons["topic_ai"] = ai_excluded
    total = len(pool)
    counts = {"total": total, "classes": classes, "groups": gstats, "excluded": excluded, "included": total - excluded,
              "reasons": dict(sorted(reasons.items(), key=lambda x: -x[1])),
              "steps": research.topic_waterfall(total, reasons, crit),
              "review": review, "review_total": sum(review.values()),
              "candidates": len(candidates), "band_open": len(band), "ai_excluded": ai_excluded, "rank": rank,
              "overridden_include": over_inc, "overridden_exclude": over_exc,
              "gold_total": len(gold_works), "gold_lost": gold_lost, "gold_kept": len(gold_keep),
              "reviews": {"total": len(reviews), **{k: len(v) for k, v in by_signal.items()}} if crit["exclude_reviews"] else None}
    return {"counts": counts, "auto": auto, "samples": samples, "gold_keep": gold_keep, "candidates": candidates,
            "band": band, "sparse": sparse}


def _kw_ctx(conn, pid: int, rows: dict, crit: dict, kw: dict | None, fresh: bool = False) -> dict:
    idx = _index_status(conn, pid, fresh=fresh)
    return {"groups": _kw_groups(rows), "sig": _kw_sig(crit), "counts": kw["counts"] if kw else {},
            "index": {**idx, "running": _index_task() is not None},
            "running": [v["label"] for v in _prep_running().values()]}


def _records_info(conn, rids: list[int], abstract: int = 0) -> dict[int, dict]:
    """Örnek eserlerin kısa bilgisi (temsilci kayıt; abstract > 0: eserin en uzun özetinden o kadar karakter)."""
    if not rids:
        return {}
    ab = (f""", left((SELECT y.meta->>'abstract' FROM records y WHERE y.work_id = r.work_id
                      ORDER BY length(COALESCE(y.meta->>'abstract', '')) DESC LIMIT 1), {int(abstract)}) AS abstract"""
          if abstract else "")
    return {r["id"]: dict(r) for r in conn.execute(
        f"SELECT r.id, r.work_id, r.title, r.year, r.container, r.source{ab} FROM records r WHERE r.id = ANY(%s)", (rids,))}


LEAK_ABSTRACT = 1500   # kaçak denetiminde gösterilen özet (karakter)


def _leak_view(conn, pid: int, leak: dict | None, sig: str) -> dict:
    """Kaçak denetiminin durumu (research.leak_result) ve örneklemdeki eserler (etiketiyle; 4.1.5: yapay zekânın
    görüşüyle; görüş işaretle çelişiyorsa disagree)."""
    lr = research.leak_result(leak, sig)
    info = _records_info(conn, lr["sample"], LEAK_ABSTRACT)
    ai = {r["record_id"]: {"decision": r["decision"], "confidence": r["confidence"], "rationale": r["rationale"],
                           "model": r["model"], "quote": (r["data"] or {}).get("quote")}
          for r in conn.execute("""SELECT record_id, decision, confidence, rationale, model, data FROM research_ai_suggestions
                                   WHERE project_id = %s AND stage = 'leak' AND record_id = ANY(%s)""", (pid, lr["sample"]))}
    lr["items"] = []
    for rid in lr["sample"]:
        if rid not in info:
            continue
        lab, a = lr["labels"].get(str(rid)), ai.get(rid)
        lr["items"].append({**info[rid], "label": lab, "ai": a,
                            "disagree": bool(lab and a and a["decision"] != "maybe"
                                             and (lab == "relevant") != (a["decision"] == "include"))})
    lr["ai_n"] = len(ai)
    lr["disagree"] = sum(x["disagree"] for x in lr["items"])
    return lr


class TopicIn(BaseModel):
    criteria: dict[str, Any] = {}
    keep_gold: bool = False


@router.get("/api/research/{pid}/topic")
def topic_status(pid: int, fresh: bool = False):
    """j. adımı: arama dizininin durumu ve süren dizin işi."""
    def run():
        with db.connect() as conn:
            _load(conn, pid)
            return _index_status(conn, pid, fresh=fresh)
    task = _index_task()
    import api_topic_sim
    rank = api_topic_sim.rank_task(pid)
    return {"index": _db_call(run), "task": task.snapshot() if task else None, "rank_task": rank.snapshot() if rank else None}


@router.post("/api/research/{pid}/topic/index")
def topic_index(pid: int):
    """Araştırmanın kayıtlarını arama dizinine alır / günceller (arka plan görevi; ilerleme /api/scans/{id})."""
    def run():
        with db.connect() as conn:
            p, _ = _load(conn, pid)
            return p
    p = _db_call(run)
    snap = _start_task("search_index", {"research_id": pid}, detail=f"{p['name'][:60]}: arama dizini", log=True)
    return {"task": snap}


@router.post("/api/research/{pid}/topic/preview")
def topic_preview(pid: int, body: TopicIn):
    """j. adımı: sınıfların ve eleme nedenlerinin sayıları, grup başına eşleşme, örnek eserler, altın setten elenecekler
    ve kaçak denetiminin durumu (kaydetmeden; kontrol noktasının onay penceresi bunu gösterir)."""
    def run():
        with db.connect() as conn:
            _, rows = _load(conn, pid)
            crit = _kw_criteria(rows, body.criteria)
            idx = _index_status(conn, pid)
            stored = (rows.get("topic_screen") or {}).get("data") or {}
            base = {"index": idx, "groups": crit["groups"], "sig": _kw_sig(crit),
                    "leak": _leak_view(conn, pid, stored.get("leak"), _kw_sig(crit))}
            if not crit["groups"]:
                return {**base, "total": len(_topic_pool(conn, pid)), "counts": None}
            kw = _kw_screen(conn, pid, crit, keep_gold=body.keep_gold)
            info = _records_info(conn, [r for v in kw["samples"].values() for r in v] + kw["counts"]["gold_lost"][:20])
            samples = {k: [info[r] for r in v if r in info] for k, v in kw["samples"].items()}
            return {**base, "counts": kw["counts"], "samples": samples,
                    "gold_lost": [info[r] for r in kw["counts"]["gold_lost"][:20] if r in info]}
    out = _db_call(run)
    task = _index_task()
    out["task"] = task.snapshot() if task else None
    out["running"] = [v["label"] for v in _prep_running().values()]
    return out


TERM_BROAD = 0.5   # havuzun yarısından çoğunda geçen terim "çok geniş" işaretlenir


@router.post("/api/research/{pid}/topic/terms")
def topic_terms(pid: int, body: TopicIn):
    """Terim başına havuzdaki eşleşme (başlıkta / anahtar kelime ve özette): hiç eşleşmeyen, aranamayan ve çok geniş
    terimler işaretlenir (yapay zekânın önerdiği terimler eklenmeden önce de sayılır)."""
    def run():
        with db.connect() as conn:
            _, rows = _load(conn, pid)
            crit = _kw_criteria(rows, body.criteria)
            pool = _topic_pool(conn, pid)
            universe, leaf = frozenset(pool), _leaf_sig(conn)
            db.apply_tuning(conn)
            out = []
            for g in crit["groups"]:
                terms = []
                for term in g["terms"]:
                    r = textsearch.term_fields(conn, term, universe, leaf)
                    n = len(r[0] | r[1]) if r else 0
                    terms.append({"term": term, "searchable": r is not None, "title": len(r[0]) if r else 0,
                                  "body": len(r[1]) if r else 0, "any": n,
                                  "broad": bool(pool) and n > TERM_BROAD * len(pool)})
                out.append({"concept": g["concept"], "required": g["required"], "terms": terms})
            return {"total": len(pool), "groups": out}
    return _db_call(run)


def _leak_save(conn, pid: int, leak: dict) -> None:
    """Kaçak denetimini adımın verisine yazar (adımın durumu ve diğer verisi değişmez)."""
    conn.execute("""INSERT INTO research_steps (project_id, step, state, data, updated_at)
                    VALUES (%s, 'topic_screen', 'draft', %s, now())
                    ON CONFLICT (project_id, step) DO UPDATE SET data = research_steps.data || EXCLUDED.data,
                      updated_at = now()""", (pid, Jsonb({"leak": leak})))


@router.post("/api/research/{pid}/topic/leak")
def topic_leak(pid: int, body: TopicIn):
    """Kaçak denetimi: anahtar kelimeyle eleme adaylarından kademeli örneklem (research.leak_size) çekilir; kullanıcı
    her eseri ilgili / ilgisiz işaretler. Ölçütler değişirse örneklem geçersiz olur."""
    import random

    def run():
        with db.connect() as conn:
            conn.execute("SELECT 1 FROM research_projects WHERE id = %s FOR UPDATE", (pid,))
            p, rows = _load(conn, pid)
            s = next(x for x in research.view(p, rows) if x["key"] == "topic_screen")
            if not s["accessible"]:
                raise HTTPException(409, "Önceki adımlar tamamlanmadan bu adımda işlem yapılamaz.")
            crit = _kw_criteria(rows, body.criteria)
            if not crit["groups"]:
                raise HTTPException(422, "Önce kavram gruplarına terim ekleyin.")
            kw = _kw_screen(conn, pid, crit, keep_gold=body.keep_gold)
            cand = kw["candidates"]
            if not cand:
                raise HTTPException(422, "Anahtar kelimeyle elenecek eser yok; kaçak denetimi gerekmez.")
            if (kw["counts"]["rank"] or {}).get("missing"):
                raise HTTPException(422, "Bilgisiz eserlerin benzerlik sıralaması bitmeden örneklem çekilmez (eleme "
                                         "adayları sıralamaya göre değişir).")
            n = research.leak_size(kw["counts"]["total"], len(cand))
            leak = {"sample": sorted(random.SystemRandom().sample(cand, n)), "labels": {}, "sig": _kw_sig(crit)}
            _leak_save(conn, pid, leak)
            _event(conn, pid, "topic_screen", "leak_sample", {"n": n, "candidates": len(cand)})
            return _leak_view(conn, pid, leak, leak["sig"])
    return _db_call(run)


@router.get("/api/research/{pid}/topic/leak")
def topic_leak_view(pid: int):
    """Kaçak denetiminin kayıtlı örneklemi, işaretler ve yapay zekânın görüşü (ölçütler yeniden hesaplanmaz: güncellik
    kaydedilmiş ölçütlerin imzasıyla)."""
    def run():
        with db.connect() as conn:
            _, rows = _load(conn, pid)
            data = (rows.get("topic_screen") or {}).get("data") or {}
            return _leak_view(conn, pid, data.get("leak"), _kw_sig(_kw_criteria(rows, data.get("criteria"))))
    return _db_call(run)


class LeakLabel(BaseModel):
    record_id: int
    label: str | None = Field(None, pattern="^(relevant|irrelevant)$")   # boş: işaret kaldırılır


@router.post("/api/research/{pid}/topic/leak/label")
def topic_leak_label(pid: int, body: LeakLabel):
    """Kaçak denetiminde bir eserin işareti (ilgili / ilgisiz)."""
    def run():
        with db.connect() as conn:
            conn.execute("SELECT 1 FROM research_projects WHERE id = %s FOR UPDATE", (pid,))
            _, rows = _load(conn, pid)
            leak = dict(((rows.get("topic_screen") or {}).get("data") or {}).get("leak") or {})
            if body.record_id not in [int(x) for x in leak.get("sample") or []]:
                raise HTTPException(404, "Eser kaçak denetimi örnekleminde değil.")
            labels = {k: v for k, v in (leak.get("labels") or {}).items() if k != str(body.record_id)}
            if body.label:
                labels[str(body.record_id)] = body.label
            leak = {"sample": leak["sample"], "labels": labels, "sig": leak.get("sig")}
            _leak_save(conn, pid, leak)
            return research.leak_result(leak, leak.get("sig") or "")
    return _db_call(run)


INDEX_BATCH = 1000   # eser (3.1.10; önceden 2000 kayıt)


@task("search_index")
def _task_search_index(params, progress, cancelled, state):
    """Anahtar kelime taramasının adaylarını (önceki aşamalarda dışlanmamış eserler) arama dizinine alır (eksik / eski olanlar;
    3.1.10: eser başına tek satır, eserin kayıtları birleşik). Eser grupları paralel bağlantılarla işlenir; idempotent
    (yarıda kalırsa kalan eserlerden sürer)."""
    from concurrent.futures import ThreadPoolExecutor, as_completed
    pid, ver = params["research_id"], _ts_version()
    t0 = time.time()
    progress("Dizine alınacak eserler belirleniyor", 0, 0)
    with db.connect() as conn:
        db.apply_tuning(conn)
        ids = textsearch.stale_ids(conn, _topic_works_cte(), (pid, pid), ver)
    total, done = len(ids), 0
    batches = [ids[i:i + INDEX_BATCH] for i in range(0, total, INDEX_BATCH)]

    def one(batch):
        with db.connect() as conn:
            textsearch.index_batch(conn, batch, ver)
        return len(batch)

    def bump():
        with db.connect() as conn:
            gen = int(_index_gen(conn) or 0) + 1
            db.set_state_conn(conn, INDEX_GEN, str(gen))
    workers = max(1, min(4, db.dup_workers()))
    with ThreadPoolExecutor(workers) as ex:
        futs = [ex.submit(one, b) for b in batches]
        for i, f in enumerate(as_completed(futs)):
            done += f.result()
            progress("Eserler dizine alınıyor", done, total)
            if (i + 1) % 100 == 0:
                bump()   # uzun işte ara sonuçlar önizlemede görünsün
            if cancelled():
                for x in futs:
                    x.cancel()
                break
    bump()
    textsearch.clear_cache()
    _index_cache.pop(pid, None)
    return {"summary": f"{done} / {total} eser arama dizinine alındı.", "indexed": done, "total": total,
            "duration_s": round(time.time() - t0, 1), "cancelled": cancelled()}


# --- r. tam metinlerin bulunması: açık erişim, eşleştirme sihirbazı (2.4.15'ten beri başlık-özetten sonra) --
# Adaylar: j, k, l ve o aşamalarında dışlanmamış eserler (_rep_cte('retrieval')). Dosyalar research_files'a kaydedilir,
# ftmatch ile eşleştirilir; kesin eşleşmeler (kimlik, ilk sayfadaki başlık) istenirse hemen bağlanır, diğerleri
# önerilir. Yüklenen dosyalar bağlanana kadar tam metin deposunda inbox/<araştırma>/ altında durur; kayıt
# klasöründen (exports/tam-metinler/arastirma-<no>/) taranan dosyalar yerinde okunur, silinmez.

ACCESS_FILES_MAX = 20                 # istek başına yüklenen dosya
ACCESS_FILE_BYTES = 100 * 1024 ** 2   # dosya başına
FOLDER_NAME = "tam-metinler"
_match_cache: dict[int, tuple] = {}   # araştırma → (imza, aday havuzu)
_access_cache: dict[int, tuple] = {}  # araştırma → (imza, {eser: temsilci kayıt})


def _access_task():
    return next((j for j in scan_jobs.values() if j.kind == "research_files" and j.state == "running"), None)


def _access_running() -> bool:
    return any(j.state == "running" for j in fetch_jobs.values()) or _access_task() is not None


def _decisions_sig(conn, pid: int) -> tuple:
    """Adayları belirleyen kararların imzası (tam metin aşamasından önceki aşamalar; "erişilemedi" kararları adayları
    değiştirmez)."""
    r = conn.execute("""SELECT (SELECT count(*) FROM research_records WHERE project_id = %s) AS n,
                               (SELECT count(*) FROM research_decisions WHERE project_id = %s AND stage IN ('rel', 'auto', 'lang', 'topic', 'sim', 'ta')) AS d,
                               (SELECT max(decided_at) FROM research_decisions WHERE project_id = %s AND stage IN ('rel', 'auto', 'lang', 'topic', 'sim', 'ta')) AS t,
                               (SELECT count(*) FROM works) AS w, (SELECT max(id) FROM records) AS m""",
                     (pid, pid, pid)).fetchone()
    return tuple(r.values())


def _access_pool(conn, pid: int) -> dict[int, int]:
    """Adaylar (eser → temsilci kayıt): j, k, l aşamalarında dışlanmamış eserler. Kararlar değişmedikçe önbellekten
    (gerçek veride _rep_cte ~5 sn; indirme sürerken durum birkaç saniyede bir yoklanır)."""
    sig = _decisions_sig(conn, pid)
    hit = _access_cache.get(pid)
    if hit and hit[0] == sig:
        return hit[1]
    db.apply_tuning(conn)
    pool = {r["work_id"]: r["rid"] for r in conn.execute(f"WITH {_rep_cte('retrieval')} SELECT work_id, rid FROM cand",
                                                          (pid, pid))}
    _access_cache.clear()
    _access_cache[pid] = (sig, pool)
    return pool


def _access_base(pool: dict[int, int]) -> tuple[str, list]:
    """Adayların CTE'leri: base(work_id, rid), ftw(work_id: tam metni olan adaylar). Parametreler: dönen liste."""
    works = list(pool)
    return ("""base AS (SELECT * FROM unnest(%s::bigint[], %s::bigint[]) AS b(work_id, rid)),
               ftw AS (SELECT DISTINCT fx.work_id FROM fulltexts ft JOIN records fx ON fx.id = ft.record_id
                       WHERE fx.work_id = ANY(%s))""", [works, [pool[w] for w in works], works])


def _access_summary(conn, pid: int) -> dict:
    """r. adımının sayıları: aday, tam metni olan, erişilemedi, eksik (tam metni ve kararı yok) ve eşleştirilecek
    dosyalar (_stage_summary('retrieval') ile aynı sayılar, önbellekli adaylarla)."""
    pool = _access_pool(conn, pid)
    cte, params = _access_base(pool)
    r = conn.execute(f"""WITH {cte}, nr AS (SELECT DISTINCT x.work_id FROM research_decisions d JOIN records x ON x.id = d.record_id
                                            WHERE d.project_id = %s AND d.stage = 'retrieval' AND d.decision = 'exclude'
                                              AND x.work_id = ANY(%s))
                         SELECT count(*) AS candidates, count(ftw.work_id) AS with_fulltext, count(nr.work_id) AS not_retrieved,
                                count(*) FILTER (WHERE ftw.work_id IS NULL AND nr.work_id IS NULL) AS missing
                         FROM base LEFT JOIN ftw ON ftw.work_id = base.work_id LEFT JOIN nr ON nr.work_id = base.work_id""",
                     params + [pid, params[0]]).fetchone()
    f = conn.execute("""SELECT count(*) FILTER (WHERE status = 'pending' AND record_id IS NULL) AS unmatched,
                               count(*) FILTER (WHERE status = 'pending' AND record_id IS NOT NULL) AS matched,
                               count(*) FILTER (WHERE status = 'linked') AS linked,
                               count(*) FILTER (WHERE status = 'error') AS error
                        FROM research_files WHERE project_id = %s""", (pid,)).fetchone()
    return {**dict(r), "inbox": dict(f)}


def _folder(pid: int) -> tuple[Path | None, str | None]:
    """Araştırmanın kayıt klasöründeki tam metin klasörü (konteynerdeki yol, bilgisayardaki yol)."""
    if not export_dir.root:
        return None, None
    sub = f"{FOLDER_NAME}/arastirma-{pid}"
    return export_dir.root / sub, f"{(export_dir.host_path or str(export_dir.root)).rstrip('/')}/{sub}"


def _inbox(pid: int) -> Path:
    return Path(fulltext_store.root) / "inbox" / str(pid)


def _match_pool(conn, pid: int) -> dict:
    """Eşleştirme adayları: eser başına temsilci kayıt, kayıtlarının (normalleştirilmiş) başlıkları ve kimlikleri."""
    sig = _decisions_sig(conn, pid)
    hit = _match_cache.get(pid)
    if hit and hit[0] == sig:
        return hit[1]
    rep = _access_pool(conn, pid)
    cte, params = _access_base(rep)
    cands, seen = [], set()
    for x in conn.execute(f"""WITH {cte} SELECT base.work_id, y.title FROM base
                              JOIN records y ON y.work_id = base.work_id""", params):
        t = ftmatch.norm(x["title"])
        if t and (x["work_id"], t) not in seen:
            seen.add((x["work_id"], t))
            cands.append({"work_id": x["work_id"], "title": t, "words": ftmatch._words(t)})
    ids: dict[str, dict] = {"doi": {}, "pmid": {}, "pmcid": {}}
    for x in conn.execute(f"""WITH {cte} SELECT base.work_id, ri.kind, ri.value FROM base
                              JOIN records y ON y.work_id = base.work_id JOIN record_identifiers ri ON ri.record_id = y.id
                              WHERE ri.kind IN ('doi', 'pmid', 'pmcid')""", params):
        v = x["value"].lower() if x["kind"] == "doi" else x["value"].upper() if x["kind"] == "pmcid" else x["value"]
        ids[x["kind"]].setdefault(v, x["work_id"])
    pool = {"rep": rep, "cands": cands, "ids": ids}
    _match_cache.clear()
    _match_cache[pid] = (sig, pool)
    return pool


FILE_COLS = """f.id, f.name, f.origin, f.size_bytes, f.pages, f.doi, f.pdf_title, f.record_id, f.method, f.score,
               f.alternatives, f.status, f.message, f.created_at, f.linked_at, r.title, r.year, r.container, r.doi AS record_doi,
               r.work_id, EXISTS (SELECT 1 FROM fulltexts ft JOIN records fx ON fx.id = ft.record_id
                                  WHERE fx.work_id = r.work_id) AS has_fulltext"""


def _file_row(conn, fid: int) -> dict:
    row = conn.execute(f"SELECT {FILE_COLS} FROM research_files f LEFT JOIN records r ON r.id = f.record_id WHERE f.id = %s",
                       (fid,)).fetchone()
    return dict(row) if row else {}


def _link_file(conn, pid: int, fid: int, record_id: int, method: str | None = None, data: bytes | None = None,
               info: dict | None = None) -> dict:
    """Dosyayı kaydın tam metni olarak bağlar (_attach_pdf: aynı eserde aynı dosya yeniden eklenmez)."""
    row = conn.execute("SELECT * FROM research_files WHERE id = %s AND project_id = %s", (fid, pid)).fetchone()
    if not row:
        raise HTTPException(404, "Dosya bulunamadı.")
    # 4.4.3: araştırmanın eserleri ya da referans havuzuna (v.) Kütüphane'den eklenmiş kaynaklar
    ok = conn.execute("""SELECT 1 FROM records x JOIN records y ON y.work_id = x.work_id
                         WHERE x.id = %s AND (EXISTS (SELECT 1 FROM research_records rr WHERE rr.record_id = y.id
                                                      AND rr.project_id = %s)
                                              OR EXISTS (SELECT 1 FROM research_refs f WHERE f.record_id = y.id
                                                         AND f.project_id = %s)) LIMIT 1""",
                      (record_id, pid, pid)).fetchone()
    if not ok:
        raise HTTPException(404, "Kayıt araştırmada bulunamadı.")
    try:
        data = data if data is not None else Path(row["path"]).read_bytes()
    except OSError as e:
        conn.execute("UPDATE research_files SET message = %s WHERE id = %s", (f"Dosya okunamadı: {e}", fid))
        return {"status": "error", "message": f"Dosya okunamadı: {e}"}
    res = _attach_pdf(record_id, row["name"], data, "upload", info)
    if res["status"] in ("added", "exists"):
        conn.execute("""UPDATE research_files SET status = 'linked', record_id = %s, linked_at = now(), message = NULL,
                        method = COALESCE(%s, method) WHERE id = %s""", (record_id, method, fid))
        if row["origin"] == "upload":
            Path(row["path"]).unlink(missing_ok=True)
    else:
        conn.execute("UPDATE research_files SET message = %s WHERE id = %s", (res.get("message"), fid))
    return {"status": res["status"], "message": res.get("message")}


def _register(conn, pid: int, name: str, origin: str, data: bytes, pool: dict, auto_link: bool,
              path: str | None = None) -> dict:
    """Dosyayı kaydeder ve eşleştirir; kesin eşleşme auto_link ile hemen bağlanır. Sonuç: dosya satırı + result
    (new | duplicate | linked | matched | unmatched | error)."""
    sha = hashlib.sha256(data).hexdigest()
    old = conn.execute("SELECT id FROM research_files WHERE project_id = %s AND sha256 = %s", (pid, sha)).fetchone()
    if old:
        return {**_file_row(conn, old["id"]), "result": "duplicate"}
    info, err = None, None
    try:
        info = extract_pdf(data)
    except FulltextError as e:
        err = str(e)
    if origin == "upload":
        box = _inbox(pid)
        box.mkdir(parents=True, exist_ok=True)
        target = box / f"{sha}.pdf"
        if not err:
            target.write_bytes(data)
        path = str(target)
    m = {"work_id": None, "method": None, "score": None, "alternatives": []}
    if info:
        m = ftmatch.match(ftmatch.file_info(info["text"], info.get("title"), name), pool["cands"], pool["ids"])
    rid = pool["rep"].get(m["work_id"]) if m["work_id"] else None
    alts = [pool["rep"][w] for w in m["alternatives"] if w in pool["rep"]]
    fid = conn.execute(
        """INSERT INTO research_files (project_id, name, origin, path, size_bytes, sha256, pages, doi, pdf_title,
                                       record_id, method, score, alternatives, status, message)
           VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING id""",
        (pid, name[:300], origin, path, len(data), sha, info["pages"] if info else None, info["doi"] if info else None,
         (info.get("title") or "")[:500] if info else None, rid, m["method"], m["score"], Jsonb(alts),
         "error" if err else "pending", err)).fetchone()["id"]
    result = "error" if err else "matched" if rid else "unmatched"
    if rid and auto_link and ftmatch.certain(m):
        res = _link_file(conn, pid, fid, rid, data=data, info=info)
        result = "linked" if res["status"] in ("added", "exists") else "matched"
    return {**_file_row(conn, fid), "result": result}


@router.get("/api/research/{pid}/access")
def access_status(pid: int):
    """r. adımı: adayların tam metin durumu, eşleştirilecek dosyalar, kayıt klasörü, süren işler."""
    def run():
        with db.connect() as conn:
            _load(conn, pid)
            return _access_summary(conn, pid)
    out = _db_call(run)
    folder, host = _folder(pid)
    files = None
    if folder and folder.is_dir():
        files = sum(1 for p in folder.rglob("*") if p.is_file() and p.suffix.lower() == ".pdf")
    job = next((j for j in fetch_jobs.values() if j.state == "running"), None)
    task_ = _access_task()
    return {**out, "folder": {"available": bool(folder), "host_path": host, "exists": bool(folder and folder.is_dir()),
                              "pdfs": files},
            "fetch_job": job.snapshot() if job else None, "task": task_.snapshot() if task_ else None}


@router.get("/api/research/{pid}/access/items")
def access_items(pid: int, filter: str = "missing", q: str | None = None, page: int = Query(1, ge=1),
                 page_size: int = Query(20, ge=1, le=100)):
    """Adaylar: missing (tam metni yok) | fulltext | all; q: başlıkta geçen metin ya da DOI (elle eşleştirme)."""
    conds = {"missing": "ftw.work_id IS NULL", "fulltext": "ftw.work_id IS NOT NULL", "all": "true"}
    if filter not in conds:
        raise HTTPException(422, "Bilinmeyen süzgeç.")

    def run():
        with db.connect() as conn:
            _load(conn, pid)
            cte, params = _access_base(_access_pool(conn, pid))
            cond = conds[filter]
            q2 = (q or "").strip()
            if q2:
                cond += " AND (r0.title ILIKE %s OR lower(r0.doi) = lower(%s))"
                params += [f"%{q2}%", q2]
            base = f"""WITH {cte}, sel AS (SELECT base.work_id, base.rid FROM base LEFT JOIN ftw ON ftw.work_id = base.work_id
                            JOIN records r0 ON r0.id = base.rid WHERE {cond})"""
            total = conn.execute(f"{base} SELECT count(*) AS n FROM sel", params).fetchone()["n"]
            rows = [dict(r) for r in conn.execute(
                f"""{base}, pg AS (SELECT * FROM sel ORDER BY work_id LIMIT %s OFFSET %s)
                    SELECT pg.work_id, r.id AS record_id, r.title, r.authors, r.year, r.container, r.doi,
                           r.meta->>'pmid' AS pmid, r.meta->>'url' AS url,
                           (SELECT json_agg(json_build_object('id', ft.id, 'kind', ft.kind, 'origin', ft.origin))
                              FROM fulltexts ft JOIN records fx ON fx.id = ft.record_id WHERE fx.work_id = pg.work_id) AS fulltexts
                    FROM pg JOIN records r ON r.id = pg.rid ORDER BY pg.work_id""",
                params + [page_size, (page - 1) * page_size])]
        return {"total": total, "items": rows, "page": page, "page_size": page_size}
    return _db_call(run)


@router.get("/api/research/{pid}/access/missing.csv")
def access_missing_csv(pid: int):
    """Tam metnine erişilemeyen eserlerin listesi (kütüphaneden / yazarlardan istemek için)."""
    def run():
        with db.connect() as conn:
            p, _ = _load(conn, pid)
            cte, params = _access_base(_access_pool(conn, pid))
            rows = conn.execute(f"""WITH {cte}
                SELECT r.id, r.title, r.authors, r.year, r.container, r.doi, r.meta->>'pmid' AS pmid,
                       (SELECT ri.value FROM record_identifiers ri JOIN records y ON y.id = ri.record_id
                         WHERE y.work_id = base.work_id AND ri.kind = 'pmcid' LIMIT 1) AS pmcid, r.meta->>'url' AS url
                FROM base LEFT JOIN ftw ON ftw.work_id = base.work_id JOIN records r ON r.id = base.rid
                WHERE ftw.work_id IS NULL ORDER BY r.year DESC NULLS LAST, r.id""", params).fetchall()
        return p, rows
    p, rows = _db_call(run)
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["record_id", "title", "authors", "year", "journal", "doi", "pmid", "pmcid", "url"])
    for r in rows:
        authors = r["authors"] or ""
        w.writerow([r["id"], r["title"], authors, r["year"], r["container"], r["doi"], r["pmid"], r["pmcid"],
                    r["url"] or (f"https://doi.org/{r['doi']}" if r["doi"] else "")])
    return Response("﻿" + buf.getvalue(), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="tam-metni-olmayanlar-{pid}.csv"'})


@router.post("/api/research/{pid}/access/upload")
async def access_upload(pid: int, files: list[UploadFile] = File(...), auto_link: bool = Form(True)):
    """Seçilen dosyaları (ya da tarayıcıda seçilen klasörün PDF'lerini) kaydeder ve eşleştirir. Arayüz büyük
    klasörleri ACCESS_FILES_MAX'lık gruplar hâlinde gönderir."""
    if len(files) > ACCESS_FILES_MAX:
        raise HTTPException(413, f"Bir seferde en fazla {ACCESS_FILES_MAX} dosya gönderilebilir.")
    uploads = []
    for f in files:
        data = await f.read(ACCESS_FILE_BYTES + 1)
        uploads.append((os.path.basename(f.filename or "dosya.pdf"), data))

    def run():
        with db.connect() as conn:
            _load(conn, pid)
            pool = _match_pool(conn, pid)
            out = []
            for name, data in uploads:
                if len(data) > ACCESS_FILE_BYTES:
                    out.append({"name": name, "result": "error", "message": "Dosya çok büyük (en fazla 100 MB)."})
                    continue
                out.append(_register(conn, pid, name, "upload", data, pool, auto_link))
                conn.commit()
            return out
    out = _db_call(run)
    counts = {k: sum(x["result"] == k for x in out) for k in ("linked", "matched", "unmatched", "duplicate", "error")}
    log_event("events", "research_files", f"Araştırma #{pid}: {len(out)} tam metin dosyası yüklendi — "
              f"{counts['linked']} bağlandı, {counts['matched']} öneri, {counts['unmatched']} eşleşmedi, {counts['error']} okunamadı",
              {"research_id": pid, **counts})
    return {"files": out, **counts}


@router.post("/api/research/{pid}/access/folder")
def access_folder(pid: int, auto_link: bool = True):
    """Kayıt klasöründeki (exports/tam-metinler/arastirma-<no>/) PDF'leri tarar ve eşleştirir (arka plan görevi)."""
    folder, host = _folder(pid)
    if not folder:
        raise HTTPException(409, "Kayıt klasörü bağlı değil (docker-compose.yml > exports).")
    try:
        folder.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        raise HTTPException(409, f"Klasör açılamadı: {e}")
    if not any(p.is_file() and p.suffix.lower() == ".pdf" for p in folder.rglob("*")):
        raise HTTPException(422, f"Klasörde PDF yok: {host}")
    if _access_task():
        raise HTTPException(429, "Eşleştirme işi zaten sürüyor.")

    def run():
        with db.connect() as conn:
            p, _ = _load(conn, pid)
            return p
    p = _db_call(run)
    return {"task": _start_task("research_files", {"research_id": pid, "auto_link": auto_link},
                                detail=f"{p['name'][:60]}: tam metin klasörü")}


@task("research_files")
def _task_research_files(params, progress, cancelled, state):
    """Klasördeki PDF'leri kaydeder ve eşleştirir (idempotent: aynı içerik ikinci kez işlenmez)."""
    pid, t0 = params["research_id"], time.time()
    folder, host = _folder(pid)
    paths = sorted(p for p in folder.rglob("*") if p.is_file() and p.suffix.lower() == ".pdf") if folder else []
    counts = {k: 0 for k in ("linked", "matched", "unmatched", "duplicate", "error")}
    progress("Aday eserler hazırlanıyor", 0, len(paths))
    with db.connect() as conn:
        pool = _match_pool(conn, pid)
    for i, path in enumerate(paths):
        progress(path.name, i, len(paths))
        if cancelled():
            break
        try:
            data = path.read_bytes()
        except OSError:
            counts["error"] += 1
            continue
        with db.connect() as conn:
            r = _register(conn, pid, str(path.relative_to(folder)), "folder", data, pool, params.get("auto_link", True),
                          path=str(path))
        counts[r["result"]] += 1
    progress("Bitti", len(paths), len(paths))
    msg = (f"{len(paths)} dosya: {counts['linked']} bağlandı, {counts['matched']} öneri, {counts['unmatched']} eşleşmedi, "
           f"{counts['duplicate']} daha önce eklenmiş, {counts['error']} okunamadı")
    log_event("events", "research_files", f"Araştırma #{pid} tam metin klasörü ({host}): {msg}",
              {"research_id": pid, **counts, "duration_s": round(time.time() - t0, 1)})
    return {"summary": msg, **counts, "files": len(paths), "duration_s": round(time.time() - t0, 1)}


@router.get("/api/research/{pid}/access/files")
def access_files(pid: int, status: str = "pending", page: int = Query(1, ge=1), page_size: int = Query(50, ge=1, le=200)):
    """Eşleştirilecek dosyalar: pending (önerisi olanlar önce) | matched | unmatched | linked | error | all."""
    conds = {"pending": "f.status = 'pending'", "matched": "f.status = 'pending' AND f.record_id IS NOT NULL",
             "unmatched": "f.status = 'pending' AND f.record_id IS NULL", "linked": "f.status = 'linked'",
             "error": "f.status = 'error'", "all": "true"}
    if status not in conds:
        raise HTTPException(422, "Bilinmeyen süzgeç.")

    def run():
        with db.connect() as conn:
            _load(conn, pid)
            where = f"f.project_id = %s AND {conds[status]}"
            total = conn.execute(f"SELECT count(*) AS n FROM research_files f WHERE {where}", (pid,)).fetchone()["n"]
            rows = [dict(r) for r in conn.execute(
                f"""SELECT {FILE_COLS} FROM research_files f LEFT JOIN records r ON r.id = f.record_id WHERE {where}
                    ORDER BY (f.record_id IS NULL), f.score DESC NULLS LAST, f.id LIMIT %s OFFSET %s""",
                (pid, page_size, (page - 1) * page_size))]
            alt = sorted({a for r in rows for a in (r["alternatives"] or [])})
            titles = {x["id"]: dict(x) for x in conn.execute(
                "SELECT id, title, year FROM records WHERE id = ANY(%s)", (alt,))} if alt else {}
            for r in rows:
                r["alternatives"] = [titles[a] for a in (r["alternatives"] or []) if a in titles]
        return {"total": total, "items": rows, "page": page, "page_size": page_size}
    return _db_call(run)


class LinkIn(BaseModel):
    ids: list[int] = Field(default=[], max_length=1000)
    all_matched: bool = False          # önerisi olan bekleyen tüm dosyalar


@router.post("/api/research/{pid}/access/files/link")
def access_link_many(pid: int, body: LinkIn):
    """Önerilen eşleşmeleri onaylayıp bağlar."""
    def run():
        with db.connect() as conn:
            _load(conn, pid)
            if body.all_matched:
                rows = conn.execute("""SELECT id, record_id FROM research_files WHERE project_id = %s
                                       AND status = 'pending' AND record_id IS NOT NULL ORDER BY id""", (pid,)).fetchall()
            else:
                rows = conn.execute("""SELECT id, record_id FROM research_files WHERE project_id = %s AND id = ANY(%s)
                                       AND status = 'pending' AND record_id IS NOT NULL""", (pid, body.ids)).fetchall()
            out = {"added": 0, "exists": 0, "error": 0}
            for r in rows:
                res = _link_file(conn, pid, r["id"], r["record_id"])
                out[res["status"] if res["status"] in out else "error"] += 1
                conn.commit()
            return out
    return _db_call(run)


class LinkOne(BaseModel):
    record_id: int


@router.post("/api/research/{pid}/access/files/{fid}/link")
def access_link_one(pid: int, fid: int, body: LinkOne):
    """Dosyayı seçilen kayda bağlar (öneriyi onaylama ya da elle eşleştirme)."""
    def run():
        with db.connect() as conn:
            _load(conn, pid)
            row = conn.execute("SELECT record_id FROM research_files WHERE id = %s AND project_id = %s",
                               (fid, pid)).fetchone()
            if not row:
                raise HTTPException(404, "Dosya bulunamadı.")
            method = None if row["record_id"] == body.record_id else "manual"
            res = _link_file(conn, pid, fid, body.record_id, method)
            if res["status"] == "error":
                raise HTTPException(422, res.get("message") or "Bağlanamadı.")
            return {**res, "file": _file_row(conn, fid)}
    return _db_call(run)


@router.delete("/api/research/{pid}/access/files/{fid}")
def access_file_delete(pid: int, fid: int):
    """Dosyayı eşleştirme listesinden çıkarır (yüklenmiş kopya silinir; kayıt klasöründeki dosyaya dokunulmaz; bağlanmış
    tam metin kalır)."""
    def run():
        with db.connect() as conn:
            _load(conn, pid)
            row = conn.execute("DELETE FROM research_files WHERE id = %s AND project_id = %s RETURNING origin, path, status",
                               (fid, pid)).fetchone()
            if not row:
                raise HTTPException(404, "Dosya bulunamadı.")
            if row["origin"] == "upload":
                Path(row["path"]).unlink(missing_ok=True)
            return {"ok": True}
    return _db_call(run)


# --- p–t: elle tarama (başlık-özet, tam metin), tam metinlerin bulunması, PRISMA ---------------------------------

SCREEN_STAGES = {"ta": "ta_screen", "retrieval": "fulltext", "ft": "ft_screen"}
POOL_FROM = "sim"   # _rep_cte adayları bu aşamadan itibaren çalışma tablosundan (son kontrol noktası: n. konu benzerliği)


def _rep_cte(stage: str | None) -> str:
    """Aşamanın adayları: araştırmanın eserleri (temsilci = en küçük kayıt), önceki aşamalarda dışlanmamış.
    stage None: tüm aşamalardan sonra kalanlar (kapsamda kalan eserler). Parametreler: (pid, pid).
    CTE'ler: rep(work_id, rid), dec (eser × aşama başına son karar: work_id, stage, decision, reason, note),
    ex (önceki aşamalarda dışlanan eserler), ftw (tam metni olan eserler), cand(work_id, rid).
    2.4.9: kararlar ve dışlananlar birleştirmeyle (hash join) kullanılır; eskiden her aday için CTE'de ilişkili alt
    sorgu (EXISTS / LATERAL) vardı ve 587 bin eserde sorgu 10 dakikada bitmiyordu.
    4.4.26: aşama verilince eserler araştırmanın bütün kayıtlarından değil, olabilecek adaylardan (u) hesaplanır:
    çalışma tablosundaki eserler (research_pool) ve bu aşamada ya da sonrasında kararı olanlar. Kontrol noktasında
    çıkarılan (research_pool'da olmayan) eserin bu aşamadan sonra kararı yoksa bütün dışlamaları önceki aşamalardadır,
    yani aday değildir; küme eskisiyle aynıdır. Eskiden p. adımının her isteği 2 milyon kaydı ve kararı tarıyordu
    (gerçek veride 15 sn – 2 dk; şimdi ~1 sn). Yalnızca son kontrol noktası aşamasından (n.) sonra: önceki aşamalarda
    bu aşamanın ve sonrasının kararları milyonlarcadır (u bütün araştırma kadar olur, eski sorgu daha hızlı). stage None
    (PRISMA sayımı bütün eserlerle) de eskisi gibi."""
    if stage is None or research.STAGES.index(stage) < research.STAGES.index(POOL_FROM):
        prior = research.STAGES if stage is None else research.STAGES[:research.STAGES.index(stage)]
        return f"""rep AS (SELECT x.work_id, min(rr.record_id) AS rid FROM research_records rr JOIN records x ON x.id = rr.record_id
                       WHERE rr.project_id = %s AND x.work_id IS NOT NULL GROUP BY x.work_id),
        dec AS MATERIALIZED (SELECT DISTINCT ON (dx.work_id, d.stage) dx.work_id, d.stage, d.decision, d.reason, d.note,
                       d.decided_at FROM research_decisions d JOIN records dx ON dx.id = d.record_id WHERE d.project_id = %s
                       ORDER BY dx.work_id, d.stage, d.decided_at DESC),
        ex AS (SELECT DISTINCT work_id FROM dec WHERE decision = 'exclude' AND stage = ANY(ARRAY{prior!r}::text[])),
        ftw AS (SELECT DISTINCT fx.work_id FROM fulltexts ft JOIN records fx ON fx.id = ft.record_id),
        cand AS (SELECT rep.* FROM rep LEFT JOIN ex ON ex.work_id = rep.work_id WHERE ex.work_id IS NULL)"""
    i = research.STAGES.index(stage)
    prior, later = research.STAGES[:i], research.STAGES[i:]
    return f"""pp AS (SELECT %s::bigint AS pid),
        u AS MATERIALIZED (SELECT rp.work_id FROM research_pool rp WHERE rp.project_id = (SELECT pid FROM pp)
                 UNION SELECT dx.work_id FROM research_decisions d JOIN records dx ON dx.id = d.record_id
                  WHERE d.project_id = %s AND d.stage = ANY(ARRAY{later!r}::text[]) AND dx.work_id IS NOT NULL),
        rep AS (SELECT x.work_id, min(rr.record_id) AS rid FROM u JOIN records x ON x.work_id = u.work_id
                  JOIN research_records rr ON rr.record_id = x.id AND rr.project_id = (SELECT pid FROM pp) GROUP BY x.work_id),
        dec AS MATERIALIZED (SELECT DISTINCT ON (dx.work_id, d.stage) dx.work_id, d.stage, d.decision, d.reason, d.note,
                       d.decided_at FROM u JOIN records dx ON dx.work_id = u.work_id
                       JOIN research_decisions d ON d.record_id = dx.id AND d.project_id = (SELECT pid FROM pp)
                       ORDER BY dx.work_id, d.stage, d.decided_at DESC),
        ex AS (SELECT DISTINCT work_id FROM dec WHERE decision = 'exclude' AND stage = ANY(ARRAY{prior!r}::text[])),
        ftw AS (SELECT DISTINCT fx.work_id FROM u JOIN records fx ON fx.work_id = u.work_id
                  JOIN fulltexts ft ON ft.record_id = fx.id),
        cand AS (SELECT rep.* FROM rep LEFT JOIN ex ON ex.work_id = rep.work_id WHERE ex.work_id IS NULL)"""


def _stage_join(stage: str) -> str:
    """cand'e aşamanın kararı (ds) ve tam metin (ftw) bilgisi."""
    return (f"cand LEFT JOIN dec ds ON ds.work_id = cand.work_id AND ds.stage = '{stage}' "
            "LEFT JOIN ftw ON ftw.work_id = cand.work_id")


def _stage_summary(conn, pid: int, stage: str) -> dict:
    """Aşamanın sayıları: aday, karar verilen, dahil / hariç / belirsiz, nedenler, karar bekleyen. retrieval (m):
    tam metni olan, erişilemedi, eksik."""
    cte, j = _rep_cte(stage), _stage_join(stage)
    if stage == "retrieval":
        r = conn.execute(f"""WITH {cte}
            SELECT count(*) AS candidates, count(ftw.work_id) AS with_fulltext,
                   count(*) FILTER (WHERE ds.decision = 'exclude') AS not_retrieved,
                   count(*) FILTER (WHERE ftw.work_id IS NULL AND ds.work_id IS NULL) AS missing FROM {j}""",
                         (pid, pid)).fetchone()
        return dict(r)
    rows = conn.execute(f"""WITH {cte}
        SELECT ds.decision, ds.reason, count(*) AS n FROM {j} GROUP BY 1, 2""", (pid, pid)).fetchall()
    out = {"candidates": 0, "include": 0, "exclude": 0, "maybe": 0, "reasons": {}}
    for r in rows:
        out["candidates"] += r["n"]
        if r["decision"] is None:
            continue
        out[r["decision"]] = out.get(r["decision"], 0) + r["n"]
        if r["decision"] == "exclude":
            out["reasons"][r["reason"] or "other"] = out["reasons"].get(r["reason"] or "other", 0) + r["n"]
    out["decided"] = out["include"] + out["exclude"] + out["maybe"]
    out["undecided"] = max(0, out["candidates"] - out["decided"])
    out["reasons"] = dict(sorted(out["reasons"].items(), key=lambda x: -x[1]))
    return out


def _stage_ctx(conn, pid: int, step: str) -> dict:
    stage = research.STAGE_OF_STEP[step]
    if stage == "retrieval":
        return {**_access_summary(conn, pid), "running": _access_running()}
    return _stage_summary(conn, pid, stage)


@router.get("/api/research/{pid}/screen/{stage}/summary")
def stage_summary(pid: int, stage: str):
    if stage not in SCREEN_STAGES:
        raise HTTPException(404, "Bilinmeyen aşama.")

    def run():
        with db.connect() as conn:
            _load(conn, pid)
            return _stage_summary(conn, pid, stage)
    out = _db_call(run)
    if stage == "retrieval":
        job = next((j for j in fetch_jobs.values() if j.state == "running"), None)
        out["fetch_job"] = job.snapshot() if job else None
    return out


@router.get("/api/research/{pid}/screen/{stage}/items")
def stage_items(pid: int, stage: str, filter: str = "undecided", page: int = Query(1, ge=1),
                page_size: int = Query(20, ge=1, le=100), q: str | None = None,
                order: str = Query("id", pattern="^(id|active)$")):
    """Aşamanın eserleri (temsilci kayıt: başlık, yazarlar, özet, dergi…; elle düzeltmeler uygulanmaz, özet eserin en
    uzun özetidir). filter: undecided | include | exclude | maybe | all; retrieval için missing | fulltext | not_retrieved.
    4.3.3 order=active (p., karar bekleyenler): aktif öğrenme sırası (api_active.ranking; en olası ilgili önce)."""
    if stage not in SCREEN_STAGES:
        raise HTTPException(404, "Bilinmeyen aşama.")

    def run():
        cte, j = _rep_cte(stage), _stage_join(stage)
        conds = {"undecided": "ds.work_id IS NULL", "include": "ds.decision = 'include'",
                 "exclude": "ds.decision = 'exclude'", "maybe": "ds.decision = 'maybe'", "all": "true"}
        if stage == "retrieval":
            conds = {"missing": "ftw.work_id IS NULL AND ds.work_id IS NULL", "fulltext": "ftw.work_id IS NOT NULL",
                     "not_retrieved": "ds.decision = 'exclude'", "all": "true"}
        cond = conds.get(filter)
        if not cond:
            raise HTTPException(422, "Bilinmeyen süzgeç.")
        params = [pid, pid]
        if (q or "").strip():   # başlıkta geçen metin ya da DOI
            cond = (f"({cond}) AND EXISTS (SELECT 1 FROM records r0 WHERE r0.id = cand.rid "
                    "AND (r0.title ILIKE %s OR lower(r0.doi) = lower(%s)))")
            params += [f"%{q.strip()}%", q.strip()]
        active = stage == "ta" and order == "active" and filter == "undecided" and not (q or "").strip()
        with db.connect() as conn:
            _load(conn, pid)
            if active:
                import api_active
                rk = api_active.ranking(conn, pid)
                ids = rk["order"][(page - 1) * page_size: page * page_size]
                prob = {w: p for w, _, p in ids}
                rows = _items_rows(conn, pid, stage, cte, j, f"({cond}) AND cand.work_id = ANY(%s)",
                                   params + [[w for w, _, _ in ids]], len(ids), 0)
                pos = {w: i for i, (w, _, _) in enumerate(ids)}
                rows.sort(key=lambda x: pos.get(x["work_id"], 1e9))
                for x in rows:
                    x["al_prob"] = prob.get(x["work_id"])
                return {"total": len(rk["order"]), "items": rows, "page": page, "page_size": page_size, "order": "active",
                        "mode": rk["mode"]}
            total = conn.execute(f"WITH {cte} SELECT count(*) AS n FROM {j} WHERE {cond}", params).fetchone()["n"]
            rows = _items_rows(conn, pid, stage, cte, j, cond, params, page_size, (page - 1) * page_size)
        return {"total": total, "items": rows, "page": page, "page_size": page_size}
    return _db_call(run)


def _items_rows(conn, pid: int, stage: str, cte: str, j: str, cond: str, params: list, limit: int, offset: int) -> list[dict]:
    """stage_items'ın satırları (eser sırasıyla)."""
    return [dict(r) for r in conn.execute(
                f"""WITH {cte}, pg AS (SELECT cand.*, ds.decision, ds.reason, ds.note FROM {j} WHERE {cond}
                                       ORDER BY cand.work_id LIMIT %s OFFSET %s)
                    SELECT pg.work_id, r.id AS record_id, r.title, r.authors, r.year, r.container, r.doi, r.source,
                           r.type_label, r.language, r.meta->>'pmid' AS pmid,
                           (SELECT y.meta->>'abstract' FROM records y WHERE y.work_id = pg.work_id
                             ORDER BY length(COALESCE(y.meta->>'abstract', '')) DESC LIMIT 1) AS abstract,
                           (SELECT json_agg(json_build_object('id', ft.id, 'kind', ft.kind, 'origin', ft.origin))
                              FROM fulltexts ft JOIN records fx ON fx.id = ft.record_id WHERE fx.work_id = pg.work_id) AS fulltexts,
                           CASE WHEN pg.decision IS NOT NULL THEN json_build_object('decision', pg.decision,
                                'reason', pg.reason, 'note', pg.note) END AS decision,
                           (SELECT json_build_object('decision', s.decision, 'reason', s.reason, 'confidence', s.confidence,
                                   'rationale', s.rationale, 'model', s.model, 'design', s.design, 'data', s.data)
                              FROM research_ai_suggestions s WHERE s.project_id = {int(pid)} AND s.stage = '{stage}'
                               AND s.record_id IN (SELECT y.id FROM records y WHERE y.work_id = pg.work_id)
                             ORDER BY s.created_at DESC LIMIT 1) AS ai,
                           -- çalışma türü son kontrolü için: başlık-özette yapay zekânın türü, kaynağın güvenilir türü
                           (SELECT s.design FROM research_ai_suggestions s WHERE s.project_id = {int(pid)} AND s.stage = 'ta'
                               AND s.design IS NOT NULL AND s.record_id IN (SELECT y.id FROM records y WHERE y.work_id = pg.work_id)
                             ORDER BY s.created_at DESC LIMIT 1) AS ai_design,
                           (SELECT array_agg(DISTINCT y.design_label) FROM records y WHERE y.work_id = pg.work_id
                               AND y.design_reliable AND y.design_label IS NOT NULL) AS designs_reliable
                    FROM pg JOIN records r ON r.id = pg.rid ORDER BY pg.work_id""",
                params + [limit, offset])]


class StageDecision(BaseModel):
    record_ids: list[int] = Field(default=[], max_length=1000)
    decision: str = Field(pattern="^(include|exclude|maybe|reset)$")
    reason: str | None = Field(None, max_length=200)
    note: str | None = Field(None, max_length=2000)
    rest: bool = False          # karar bekleyen tüm adaylar (toplu karar)


def _after_decision(conn, pid: int, rows: dict, step: str, info: dict) -> None:
    """Tamamlanmış aşamada karar değişirse: sayılar adımın verisinde güncellenir, sonraki tamamlanmış adımlar
    güncellenmeli olur; karar geçmişine yazılır."""
    row = rows.get(step) or {}
    if row.get("state") in ("done", "stale"):
        data = {**(row.get("data") or {}), "counts": {k: v for k, v in _stage_ctx(conn, pid, step).items() if k != "running"}}
        conn.execute("UPDATE research_steps SET data = %s, updated_at = now() WHERE project_id = %s AND step = %s",
                     (Jsonb(data), pid, step))
        _stale_after(conn, pid, rows, step)
    _event(conn, pid, step, "decision", info)
    conn.execute("UPDATE research_projects SET updated_at = now() WHERE id = %s", (pid,))


@router.post("/api/research/{pid}/screen/{stage}/decide")
def stage_decide(pid: int, stage: str, body: StageDecision):
    """Elle karar (l, n) ya da "erişilemedi" (m: decision exclude, reason not_retrieved). Eserin bu aşamadaki önceki
    kararı silinir, karar temsilci kayda yazılır. rest: karar bekleyen tüm adaylara aynı karar."""
    if stage not in SCREEN_STAGES:
        raise HTTPException(404, "Bilinmeyen aşama.")
    if stage == "retrieval" and body.decision not in ("exclude", "reset"):
        raise HTTPException(422, "Tam metin aşamasında yalnızca “erişilemedi” işaretlenir.")
    if body.decision == "exclude" and not body.reason:
        raise HTTPException(422, "Dışlama nedenini seçin.")
    if not body.rest and not body.record_ids:
        raise HTTPException(422, "Eser seçin.")
    step = SCREEN_STAGES[stage]

    def run():
        with db.connect() as conn:
            conn.execute("SELECT 1 FROM research_projects WHERE id = %s FOR UPDATE", (pid,))
            p, rows = _load(conn, pid)
            s = next(x for x in research.view(p, rows) if x["key"] == step)
            if not s["accessible"]:
                raise HTTPException(409, "Önceki adımlar tamamlanmadan bu aşamada karar verilemez.")
            cte, j = _rep_cte(stage), _stage_join(stage)
            if body.rest:
                pending = ("ftw.work_id IS NULL AND ds.work_id IS NULL" if stage == "retrieval" else "ds.work_id IS NULL")
                reps = [r["rid"] for r in conn.execute(f"WITH {cte} SELECT cand.rid FROM {j} WHERE {pending}", (pid, pid))]
            else:
                reps = [r["rid"] for r in conn.execute(
                    f"""WITH {cte} SELECT rid FROM cand WHERE work_id IN (SELECT work_id FROM records WHERE id = ANY(%s))""",
                    (pid, pid, body.record_ids))]
            if not reps:
                raise HTTPException(404, "Bu aşamada karar verilecek eser bulunamadı.")
            conn.execute("""DELETE FROM research_decisions d USING records x WHERE d.project_id = %s AND d.stage = %s
                            AND x.id = d.record_id AND x.work_id IN (SELECT work_id FROM records WHERE id = ANY(%s))""",
                         (pid, stage, reps))
            if body.decision != "reset":
                db.insert_decisions(conn, [(pid, rid, stage, body.decision, body.reason, True, body.note) for rid in reps])
            _after_decision(conn, pid, rows, step, {"stage": stage, "decision": body.decision, "reason": body.reason,
                                                    "n": len(reps), "rest": body.rest, "records": reps[:20]})
            return {**_stage_summary(conn, pid, stage), "changed": len(reps)}
    return _db_call(run)


def _flow_counts(conn, pid: int) -> dict:
    """Tüm aşamaların sayıları tek geçişte: eser başına aşama kararları yan yana (pv), tam metin var mı;
    sonra süzgeçli sayımlar. Aşama özetlerini ayrı ayrı hesaplamak 587 bin eserde ~45 sn sürüyordu."""
    base = f"""WITH {_rep_cte(None)},
        pv AS (SELECT rep.work_id,
                      max(dec.decision) FILTER (WHERE dec.stage = 'rel') AS rl,
                      max(dec.reason) FILTER (WHERE dec.stage = 'rel') AS rlr,
                      max(dec.decision) FILTER (WHERE dec.stage = 'auto') AS a,
                      max(dec.decision) FILTER (WHERE dec.stage = 'lang') AS lg,
                      max(dec.decision) FILTER (WHERE dec.stage = 'topic') AS tp,
                      max(dec.reason) FILTER (WHERE dec.stage = 'topic') AS tpr,
                      max(dec.decision) FILTER (WHERE dec.stage = 'sim') AS sm,
                      max(dec.reason) FILTER (WHERE dec.stage = 'sim') AS smr,
                      max(dec.decision) FILTER (WHERE dec.stage = 'ta') AS ta, max(dec.reason) FILTER (WHERE dec.stage = 'ta') AS tar,
                      max(dec.decision) FILTER (WHERE dec.stage = 'retrieval') AS rt,
                      max(dec.decision) FILTER (WHERE dec.stage = 'ft') AS ft, max(dec.reason) FILTER (WHERE dec.stage = 'ft') AS ftr,
                      bool_or(ftw.work_id IS NOT NULL) AS hasft
               FROM rep LEFT JOIN dec ON dec.work_id = rep.work_id LEFT JOIN ftw ON ftw.work_id = rep.work_id
               GROUP BY rep.work_id),
        s1 AS (SELECT pv.*, rl IS DISTINCT FROM 'exclude' AS in_auto,
                      rl IS DISTINCT FROM 'exclude' AND a IS DISTINCT FROM 'exclude' AS in_lang,
                      rl IS DISTINCT FROM 'exclude' AND a IS DISTINCT FROM 'exclude' AND lg IS DISTINCT FROM 'exclude' AS in_topic FROM pv),
        s2 AS (SELECT s1.*, in_topic AND tp IS DISTINCT FROM 'exclude' AS in_sim FROM s1),
        st AS (SELECT s2.*, in_sim AND sm IS DISTINCT FROM 'exclude' AS in_ta,
                      in_sim AND sm IS DISTINCT FROM 'exclude' AND ta IS DISTINCT FROM 'exclude' AS in_rt,
                      in_sim AND sm IS DISTINCT FROM 'exclude' AND ta IS DISTINCT FROM 'exclude'
                        AND rt IS DISTINCT FROM 'exclude' AS in_ft
               FROM s2),
        -- 4.1.13 ön eleme ölçütüyle aynı türden sonraki dışlamalar (research.CRITERION_MOVE): o ölçütün "taramadan önce
        -- çıkarılan" satırında sayılır, sonraki kutulara girmez (x.mv)
        x AS (SELECT st.*, CASE {{moves}} END AS mv FROM st)"""
    conds = {"topic": "in_topic AND tp = 'exclude' AND tpr", "ta": "in_ta AND ta = 'exclude' AND tar",
             "ft": "in_ft AND ft = 'exclude' AND ftr"}
    base = base.replace("{moves}", " ".join(f"WHEN {conds[st]} = '{r}' THEN '{k}'"
                                            for (st, r), k in research.CRITERION_MOVE.items()))
    c = dict(conn.execute(base + """
        SELECT count(*) AS works, count(*) FILTER (WHERE in_auto AND a = 'exclude') AS auto_excluded,
               count(*) FILTER (WHERE in_topic AND mv IS NULL) AS topic_pool,
               count(*) FILTER (WHERE in_lang AND lg = 'exclude') AS lang_excluded,
               count(*) FILTER (WHERE in_topic AND tp = 'exclude' AND mv IS NULL) AS topic_excluded,
               count(*) FILTER (WHERE in_sim AND sm = 'exclude' AND mv IS NULL) AS sim_excluded,
               count(*) FILTER (WHERE in_sim AND sm = 'exclude' AND smr = 'sim_ai_design' AND mv IS NULL) AS sim_design_excluded,
               count(*) FILTER (WHERE rl = 'exclude' AND rlr = 'retracted') AS rel_retracted,
               count(*) FILTER (WHERE rl = 'exclude' AND rlr = 'preprint_published') AS rel_preprint,
               count(*) FILTER (WHERE in_ta AND mv IS NULL) AS screened,
               count(*) FILTER (WHERE in_ta AND ta = 'exclude' AND mv IS NULL) AS screen_excluded,
               count(*) FILTER (WHERE in_ta AND ta = 'maybe' AND mv IS NULL) AS screen_maybe,
               count(*) FILTER (WHERE in_ta AND ta = 'include' AND mv IS NULL) AS screen_included,
               count(*) FILTER (WHERE in_ta AND ta IS NULL AND mv IS NULL) AS screen_undecided,
               count(*) FILTER (WHERE in_rt AND mv IS NULL) AS sought,
               count(*) FILTER (WHERE in_rt AND rt = 'exclude' AND mv IS NULL) AS not_retrieved,
               count(*) FILTER (WHERE in_rt AND hasft AND mv IS NULL) AS with_fulltext,
               count(*) FILTER (WHERE in_ft AND mv IS NULL) AS assessed,
               count(*) FILTER (WHERE in_ft AND ft = 'exclude' AND mv IS NULL) AS ft_excluded,
               count(*) FILTER (WHERE in_ft AND ft = 'include') AS included,
               count(*) FILTER (WHERE in_ft AND ft IS NULL) AS ft_undecided,
               count(*) FILTER (WHERE in_ft AND ft IS DISTINCT FROM 'exclude') AS remaining
        FROM x""", (pid, pid)).fetchone())
    reasons = {"ta": {}, "ft": {}, "mv": {}}
    for r in conn.execute(base + """
            SELECT 'ta' AS st, COALESCE(tar, 'other') AS reason, count(*) AS n FROM x
            WHERE in_ta AND ta = 'exclude' AND mv IS NULL GROUP BY 2
            UNION ALL
            SELECT 'ft', COALESCE(ftr, 'other'), count(*) FROM x WHERE in_ft AND ft = 'exclude' AND mv IS NULL GROUP BY 2
            UNION ALL
            SELECT 'mv', mv, count(*) FROM x WHERE mv IS NOT NULL GROUP BY 2""", (pid, pid)):
        reasons[r["st"]][r["reason"]] = r["n"]
    c["screen_reasons"] = dict(sorted(reasons["ta"].items(), key=lambda x: -x[1]))
    c["ft_reasons"] = dict(sorted(reasons["ft"].items(), key=lambda x: -x[1]))
    c["moved"] = reasons["mv"]
    return c


def _prisma(conn, pid: int, rows: dict) -> dict:
    """PRISMA 2020 akış şemasının sayıları (araştırmanın adımlarında saklanan ve güncel kararlardan)."""
    g = ((rows.get("merge") or {}).get("data") or {}).get("counts") or {}
    db.apply_tuning(conn)
    c = _flow_counts(conn, pid)
    works_now = c["works"]
    merged_later = max(0, int(g.get("final_works") or works_now) - works_now)   # h–i'de aynı esere bağlananlar
    reasons_auto, reasons_topic, uncertain = {}, {}, {}
    # 4.1.4 bilgi (şemada yok): h. ön elemede bilgisi kesin olmadığı için dışlanmayıp dahil kalan eserler (işaret
    # kararın nedeninde; kullanıcı karar verdiyse sayılmaz)
    for r in conn.execute(
            """SELECT d.stage, d.decision, d.reason, count(DISTINCT x.work_id) AS n FROM research_decisions d
               JOIN records x ON x.id = d.record_id
               WHERE d.project_id = %s AND d.stage IN ('auto', 'topic')
                 AND (d.decision = 'exclude' OR (d.stage = 'auto' AND d.decision = 'include' AND NOT d.by_user
                                                 AND d.reason = ANY(%s)))
               GROUP BY 1, 2, 3""", (pid, list(research.REVIEW_REASONS))):
        if r["decision"] == "include":
            uncertain[r["reason"]] = r["n"]
        else:
            (reasons_auto if r["stage"] == "auto" else reasons_topic)[r["reason"] or "other"] = r["n"]
    # PRISMA kuralları (kullanıcı): taramadan önce çıkarılanlar kalem kalem — mükerrer (g'deki kesin eşleşmeler +
    # j'de bağlananlar), geri çekilmiş (h / k), dil (l'de dil ölçütü; i'de desteklenmeyen dil olarak işaretlenenler
    # dahil), ön baskı (yayımlanmış sürümü olan + yalnızca ön baskı), tarih, çalışma türü, yayın türü (l); Tarama = m.
    # konu özelinde tarama (derlemeler dahil) + p. başlık-özet; Uygunluk = r / s.
    ar = dict(reasons_auto)
    mv = c["moved"]
    for (st, r), _k in research.CRITERION_MOVE.items():   # anahtar kelime taramasının derlemeleri yayın türü satırında
        if st == "topic":
            reasons_topic.pop(r, None)
    dup = int(g.get("duplicates_removed") or 0) + merged_later + mv.get("duplicates", 0)
    sets = int(g.get("removed_by_intersect") or 0) + int(g.get("removed_by_exclude") or 0)
    # dil: m. Dil tespiti aşaması (lang) + 2.6.9 öncesi otomatik elemenin dil nedeni
    # 4.1.2 h. ön eleme geri çekilmiş yayınları ve bildirimleri de dışlar (aşama auto)
    removed = {"duplicates": dup, "retracted": c["rel_retracted"] + ar.pop("retracted", 0) + ar.pop("notice", 0),
               "language": ar.pop("language", 0) + c["lang_excluded"] + mv.get("language", 0),
               "preprints": c["rel_preprint"] + ar.pop("preprint", 0), "date": ar.pop("year", 0),
               "format": ar.pop("format", 0) + mv.get("format", 0), "search_sets": sets}
    removed["other"] = sum(ar.values())
    removed_total = sum(removed.values())
    return {
        "removed_before": {k: v for k, v in removed.items() if v}, "removed_total": removed_total,
        "languages": list(research.SUPPORTED_LANGS),   # yalnızca İngilizce
        "removed_other_reasons": ar, "topic_reasons": reasons_topic,
        "identified": {"databases": g.get("by_database") or {}, "total": g.get("identified") or 0, "registers": 0},
        "duplicates_removed": dup,
        "preprints_removed": c["rel_preprint"], "retracted_removed": c["rel_retracted"],
        "other_removed": int(g.get("removed_by_intersect") or 0) + int(g.get("removed_by_exclude") or 0) + c["rel_retracted"],
        "other_reasons": {k: v for k, v in (("intersect", int(g.get("removed_by_intersect") or 0)),
                                             ("exclude", int(g.get("removed_by_exclude") or 0)),
                                             ("retracted", c["rel_retracted"])) if v},
        # PRISMA "otomatik araçla dışlanan": h. ön eleme + j. anahtar kelime taraması
        "automation_excluded": c["auto_excluded"] + c["topic_excluded"] + c["sim_excluded"], "automation_reasons": reasons_auto,
        "auto_excluded": c["auto_excluded"], "topic_excluded": c["topic_excluded"], "sim_excluded": c["sim_excluded"],
        # 4.3.2 Tarama kutusunda B9'un iki satırı: konu uygun değil / çalışma tipi uygun değil (YZ destekli)
        "sim_topic_excluded": c["sim_excluded"] - c["sim_design_excluded"], "sim_design_excluded": c["sim_design_excluded"],
        # PRISMA aşamaları kullanıcının kurallarıyla (research.PRISMA_STAGES): Tanımlama = aramalar, kümelerin
        # birleştirilmesi ve mükerrerlerin çıkarılması; Tarama = başlık / özet ve üst veriyle yapılan bütün elemeler
        # (geri çekilmiş, otomatik eleme ölçütleri, konu taraması ve derlemeler, başlık-özet taraması); Uygunluk = tam
        # metin; Dahil etme. records_screened: mükerrerlerden arındırılmış eserler (yayımlanmış ön baskılar mükerrer).
        "records_screened": c["topic_pool"],
        "identification_other": removed_total - dup,
        "screening_excluded": c["topic_excluded"] + c["sim_excluded"] + c["screen_excluded"],
        "screened": c["screened"], "screen_excluded": c["screen_excluded"], "screen_reasons": c["screen_reasons"],
        "screen_maybe": c["screen_maybe"], "screen_undecided": c["screen_undecided"],
        "sought": c["sought"], "not_retrieved": c["not_retrieved"], "with_fulltext": c["with_fulltext"],
        "assessed": c["assessed"], "ft_excluded": c["ft_excluded"], "ft_reasons": c["ft_reasons"],
        "ft_undecided": c["ft_undecided"], "included": c["included"], "works": works_now, "remaining": c["remaining"],
        "info": {"uncertain": uncertain, "uncertain_total": sum(uncertain.values())},
    }


_stats_cache: dict[int, tuple] = {}


def _stats_sig(conn, pid: int) -> tuple:
    r = conn.execute(
        """SELECT (SELECT count(*) FROM research_records WHERE project_id = %s) AS n,
                  (SELECT max(added_at) FROM research_records WHERE project_id = %s) AS a,
                  (SELECT count(*) FROM research_decisions WHERE project_id = %s) AS d,
                  (SELECT max(decided_at) FROM research_decisions WHERE project_id = %s) AS dt,
                  (SELECT max(updated_at) FROM research_steps WHERE project_id = %s) AS st,
                  (SELECT count(*) FROM fulltexts) AS f, (SELECT count(*) FROM works) AS w,
                  (SELECT max(id) FROM records) AS m""", (pid,) * 5).fetchone()
    return (*r.values(), research.PRISMA_RULE)


@router.get("/api/research/{pid}/pool")
def research_pool_state(pid: int):
    """4.1.0 havuzun durumu: havuzdaki eser sayısı ve dışlananların PRISMA kutu / filtre satırları (anlık)."""
    def run():
        with db.connect() as conn:
            if not conn.execute("SELECT 1 FROM research_projects WHERE id = %s", (pid,)).fetchone():
                raise HTTPException(404, "Araştırma bulunamadı.")
            return prisma_snapshot(conn, pid)
    return _db_call(run)


# --- 4.1.1 altın set (v4 tasarımı §7.4; gold.py) -------------------------------------------------------------------

class GoldIn(BaseModel):
    text: str = Field("", max_length=50_000)   # satır başına bir DOI ya da PMID


@router.get("/api/research/{pid}/gold")
def research_gold(pid: int):
    """Altın setin araştırmadaki durumu (eser başına: havuzda / dışlandı / aramalarda yok / kütüphanede yok)."""
    def run():
        with db.connect() as conn:
            if not conn.execute("SELECT 1 FROM research_projects WHERE id = %s", (pid,)).fetchone():
                raise HTTPException(404, "Araştırma bulunamadı.")
            return {**gold.report(conn, pid), "states": gold.STATES}
    return _db_call(run)


@router.put("/api/research/{pid}/gold")
def save_research_gold(pid: int, body: GoldIn):
    """Altın seti kaydeder (adımları güncellenmeli yapmaz); tanınmayan satırlar bildirilir, kaydedilmez."""
    try:
        items, bad = gold.parse(body.text)
    except research.StepError as e:
        raise HTTPException(e.status, str(e))

    def run():
        with db.connect() as conn:
            if not conn.execute("UPDATE research_projects SET gold = %s, updated_at = now() WHERE id = %s RETURNING id",
                                (Jsonb(items), pid)).fetchone():
                raise HTTPException(404, "Araştırma bulunamadı.")
            _event(conn, pid, "question", "gold", {"n": len(items)})
            return {**gold.report(conn, pid, items), "states": gold.STATES, "unrecognized": bad}
    return _db_call(run)


def _research_dups(pid: int) -> dict:
    """Araştırmadaki olası mükerrer grupları (db.research_duplicates; ilk hesap büyük kütüphanede ~80 sn): öneri
    imzası, kayıt kümesi imzası ve araştırmanın kayıt sayısıyla kalıcı önbellekli (4.1.4)."""
    with db.connect() as conn:
        sig = (db._suggest_sig(conn), db._records_sig(conn),
               conn.execute("SELECT count(*) AS n FROM research_records WHERE project_id = %s", (pid,)).fetchone()["n"])
    return _saved(f"research_dups:{pid}", sig, lambda: db.research_duplicates(pid))


@router.get("/api/research/{pid}/stats")
def research_stats(pid: int):
    """Araştırma ekranının sağ bölmesi: kapsamdaki güncel eser sayıları (birleştirilen, mükerrer, aşama aşama dışlanan,
    karar bekleyen, kapsamda kalan). Önbellekli (araştırmanın eserleri / kararları / adımları değişince yenilenir)."""
    def run():
        with db.connect() as conn:
            p, rows = _load(conn, pid)
            sig = _stats_sig(conn, pid)
            hit = _stats_cache.get(pid)
            if hit and hit[0] == sig:
                return hit[1]

            def compute():
                db.apply_tuning(conn)
                return _prisma(conn, pid, rows) if rows.get("merge") else None
            # 4.1.4: kalıcı önbellek (uygulama yeniden başlayınca büyük araştırmada dakikalarca yeniden hesaplanıyordu)
            pr = _saved(f"research_stats:{pid}", sig, compute)
            remaining = (pr or {}).get("remaining") or 0
        linked = _linked(rows)
        steps = research.view(p, rows)
        out = {"works": (pr or {}).get("works") or 0, "remaining": remaining, "linked": len(linked),
               "prisma": pr, "steps_done": sum(s["state"] == "done" for s in steps if s["ready"] and s["applicable"] and not s.get("optional")),
               "steps_total": sum(1 for s in steps if s["ready"] and s["applicable"] and not s.get("optional")),
               "stale": sum(s["state"] == "stale" for s in steps)}
        _stats_cache[pid] = (sig, out)
        return out
    out = _db_call(run)
    out = dict(out)
    # havuzdaki eser sayısı (Kütüphane'deki "Araştırma havuzu" süzgeciyle aynı)
    out["pool"] = _db_call(db.pool_count, pid) if out["works"] else 0
    out["duplicates"] = _db_call(_research_dups, pid) if out["works"] else {"groups": 0, "certain": 0}
    return out


@router.get("/api/research/{pid}/prisma")
def research_prisma(pid: int):
    """u. adımı: PRISMA 2020 sayıları ve dahil edilen eserlerin özet analizleri (yıl, dergi, kaynak, yayın türü)."""
    def run():
        with db.connect() as conn:
            _, rows = _load(conn, pid)
            sig = _stats_sig(conn, pid)

            def compute():   # sağ bölmeyle aynı kalıcı önbellek (4.1.13; büyük araştırmada istek başına ~1 dk)
                db.apply_tuning(conn)
                return _prisma(conn, pid, rows) if rows.get("merge") else None
            pr = _saved(f"research_stats:{pid}", sig, compute) or _prisma(conn, pid, rows)

            def analyses():   # dahil edilen eserlerin özetleri (aynı imzayla kalıcı önbellek)
                cte = _rep_cte("ft")
                inc = f"""WITH {cte}, inc AS (SELECT cand.* FROM cand JOIN dec ON dec.work_id = cand.work_id
                          AND dec.stage = 'ft' AND dec.decision = 'include')"""
                by_year = [dict(r) for r in conn.execute(f"""{inc} SELECT r.year AS value, count(*) AS n FROM inc
                            JOIN records r ON r.id = inc.rid WHERE r.year IS NOT NULL GROUP BY 1 ORDER BY 1""", (pid, pid))]
                by_journal = [dict(r) for r in conn.execute(f"""{inc} SELECT r.container AS value, count(*) AS n FROM inc
                              JOIN records r ON r.id = inc.rid WHERE COALESCE(r.container, '') <> '' GROUP BY 1
                              ORDER BY 2 DESC, 1 LIMIT 10""", (pid, pid))]
                by_type = [dict(r) for r in conn.execute(f"""{inc} SELECT COALESCE(r.type_label, '—') AS value, count(*) AS n
                           FROM inc JOIN records r ON r.id = inc.rid GROUP BY 1 ORDER BY 2 DESC""", (pid, pid))]
                by_source = [dict(r) for r in conn.execute(f"""{inc} SELECT y.source AS value, count(DISTINCT inc.work_id) AS n
                             FROM inc JOIN records y ON y.work_id = inc.work_id GROUP BY 1 ORDER BY 2 DESC""", (pid, pid))]
                return {"by_year": by_year, "by_journal": by_journal, "by_type": by_type, "by_source": by_source}
            an = _saved(f"research_prisma_inc:{pid}", sig, analyses)
        return {"prisma": pr, **an}
    return _db_call(run)


REMOVED_TR = {"duplicates": "Mükerrer kayıtlar", "retracted": "Geri çekilmiş yayınlar / düzeltme ve itiraz bildirimleri", "language": "Dil (İngilizce dışı)",
              "preprints": "Ön baskılar (yayımlanmış sürümü olan / yalnızca ön baskı)", "date": "Yayın yılı aralığı dışında",
              "format": "Yayın türü uygun değil",
              "search_sets": "Arama kümesi işlemleri (kesişim / fark)", "other": "Diğer nedenler"}


@router.get("/api/research/{pid}/prisma.csv")
def research_prisma_csv(pid: int):
    import csv
    import io
    from fastapi.responses import Response
    d = research_prisma(pid)["prisma"]
    out = io.StringIO()
    w = csv.writer(out)
    w.writerow(["Bölüm", "Kalem", "Sayı"])
    # aşamalar research.PRISMA_STAGES kurallarıyla (otomatik eleme ve konu taraması Tarama aşamasında)
    for db_name, n in d["identified"]["databases"].items():
        w.writerow(["Tanımlama", f"Veritabanı: {db_name}", n])
    reasons = research.catalog()["screen_reasons"]
    # taramadan önce çıkarılanlar kalem kalem; Tarama = konu taraması (derlemeler dahil) + başlık-özet
    rows = [("Tanımlama", "Tanımlanan kayıtlar (toplam)", d["identified"]["total"]),
            ("Tanımlama", "Taramadan önce çıkarılan (toplam)", d["removed_total"])]
    rows += [("Tanımlama", REMOVED_TR[k], n) for k, n in d["removed_before"].items()]
    info = d.get("info") or {}
    if info.get("uncertain_total"):   # 4.1.4 bilgi: şemada yok
        rows += [("Tanımlama (bilgi)", "Ön elemede bilgisi kesin olmayan, dahil kalan eserler (toplam)", info["uncertain_total"])]
        rows += [("Tanımlama (bilgi)", reasons.get(k, k), n) for k, n in info["uncertain"].items()]
    rows += [("Tarama", "Taranan kayıtlar", d["records_screened"]),
             ("Tarama", "Dışlanan kayıtlar (toplam)", d["screening_excluded"]),
             ("Tarama", "Anahtar kelime taramasında dışlanan", d["topic_excluded"]),
             ("Tarama", "Konu uygun değil", d.get("sim_topic_excluded", d.get("sim_excluded", 0))),
             ("Tarama", "Çalışma tipi uygun değil", d.get("sim_design_excluded", 0))]
    rows += [("Tarama", f"Anahtar kelime taraması nedeni: {reasons.get(k, k)}", n) for k, n in d["topic_reasons"].items()]
    rows += [("Tarama", "Başlık ve özet taramasında dışlanan", d["screen_excluded"])]
    rows += [("Tarama", f"Dışlama nedeni: {research.TA_REASONS.get(k, k[5:] if k.startswith('crit:') else k)}", n)
             for k, n in d["screen_reasons"].items()]
    rows += [("Uygunluk", "Erişimi istenen raporlar", d["sought"]), ("Uygunluk", "Erişilemeyen raporlar", d["not_retrieved"]),
             ("Uygunluk", "Uygunluğu değerlendirilen raporlar", d["assessed"]),
             ("Uygunluk", "Dışlanan raporlar", d["ft_excluded"])]
    rows += [("Uygunluk", f"Dışlama nedeni: {research.FT_REASONS.get(k, k[5:] if k.startswith('crit:') else k)}", n)
             for k, n in d["ft_reasons"].items()]
    rows += [("Dahil etme", "Derlemeye dahil edilen çalışmalar", d["included"])]
    for r in rows:
        w.writerow(r)
    return Response("\ufeff" + out.getvalue(), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="prisma-arastirma-{pid}.csv"'})


# --- Araştırma kümeleri (Kütüphane'de araştırma için işaretlenen eser grupları) ---------------------------------

class CollectionIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    description: str = Field("", max_length=2000)


class CollectionAdd(BaseModel):
    """Eklenecekler: ids (işaretli kayıtlar) ya da Kütüphane filtre alanları; collection_id yoksa name ile yeni küme.
    remove: kümeden çıkar."""
    collection_id: int | None = None
    name: str | None = Field(None, max_length=200)
    remove: bool = False
    ids: list[int] | None = Field(None, max_length=100_000)
    q: str | None = Field(None, max_length=200)
    search_id: int | None = None
    research_id: int | None = None
    research_included: bool = False
    source_collection_id: int | None = None   # Kütüphane'de seçili küme süzgeci
    year_from: int | None = None
    year_to: int | None = None
    types: list[str] = []
    designs: list[str] = []
    languages: list[str] = []
    sources: list[str] = []
    relations: list[str] = []
    tags: list[str] = []
    exclude: list[str] = []
    has_abstract: bool = False
    min_cited: int | None = Field(None, ge=1)
    lang_check: str | None = Field(None, max_length=20)
    fulltext: bool = False


def _collection(cid: int) -> dict:
    row = _db_call(db.collection, cid)
    if not row:
        raise HTTPException(404, "Araştırma kümesi bulunamadı.")
    return row


@router.get("/api/collections")
def list_collections():
    return _db_call(db.collections)


@router.post("/api/collections")
def create_collection(body: CollectionIn):
    return _db_call(db.create_collection, body.name.strip(), body.description.strip())


@router.put("/api/collections/{cid}")
def update_collection(cid: int, body: CollectionIn):
    _collection(cid)
    _db_call(db.update_collection, cid, body.name.strip(), body.description.strip())
    return _collection(cid)


@router.delete("/api/collections/{cid}")
def delete_collection(cid: int):
    row = _collection(cid)
    _db_call(db.delete_collection, cid)
    log_event("events", "collection_deleted", f"Araştırma kümesi silindi: {row['name']} ({row['works']} eser)", {"id": cid})
    return {"ok": True}


@router.post("/api/collections/add")
def add_to_collection(body: CollectionAdd):
    """Kütüphane'den araştırma kümesine ekleme / çıkarma (eser düzeyinde; kayıtlar Kütüphane'de kalır)."""
    if body.collection_id:
        row = _collection(body.collection_id)
    elif (body.name or "").strip() and not body.remove:
        row = _db_call(db.create_collection, body.name.strip(), "")
    else:
        raise HTTPException(422, "Araştırma kümesi seçin ya da yeni kümenin adını yazın.")
    params = body.model_dump()
    params["collection_id"] = body.source_collection_id   # filtre: kaynak küme (hedef değil)
    f = RecordFilter.from_params(params)
    fn = db.remove_from_collection if body.remove else db.add_to_collection
    n = _db_call(fn, row["id"], body.ids, f)
    row = _collection(row["id"])
    log_event("events", "collection_" + ("remove" if body.remove else "add"),
              f"Araştırma kümesi {row['name']}: {n} eser {'çıkarıldı' if body.remove else 'eklendi'} (toplam {row['works']})",
              {"id": row["id"], "n": n})
    return {"collection": row, "changed": n}


class RestartIn(BaseModel):
    step: str = Field(min_length=1, max_length=40)


def _research_busy(pid: int) -> str | None:
    """Araştırmanın süren işi (yeniden başlatmayı engeller): araştırmaya bağlı kalıcı görevler ve ön işlem."""
    for j in scan_jobs.values():
        if j.state == "running" and ((j.persist or {}).get("params") or {}).get("research_id") == pid:
            return j.detail or j.kind
    run = _prep_running()
    return next(iter(run.values()))["label"] if run else None


@router.post("/api/research/{pid}/restart")
def restart_research(pid: int, body: RestartIn):
    """4.0.1 Araştırmayı bir adımdan yeniden başlatır: o adım ve sonrakiler ilk hâline döner, adımların kararları,
    araştırmanın eserleri (g'den başlatılırsa), puanları, yapay zekâ önerileri ve dosyaları silinir, havuz etiketi
    sıfırlanır. Protokol (a–d), Kütüphane'nin verisi ve karar geçmişi korunur."""
    try:
        plan = research.restart_plan(body.step)
    except research.StepError as e:
        raise HTTPException(e.status, str(e))
    busy = _research_busy(pid)
    if busy:
        raise HTTPException(409, f"Araştırmanın süren bir işi var ({busy}); bitince ya da durdurulunca yeniden başlatın.")

    def run():
        with db.connect() as conn:
            conn.execute("SELECT 1 FROM research_projects WHERE id = %s FOR UPDATE", (pid,))
            p, _ = _load(conn, pid)
            n = {}
            # 4.1.2 kontrol noktalarında çıkarılanlar çalışma tablosuna döner (kararlar aşağıda silinir)
            back = conn.execute("DELETE FROM research_removed WHERE project_id = %s AND step = ANY(%s) RETURNING work_id, step",
                                (pid, plan["checkpoints"])).fetchall()
            n["removed"] = len(back)
            n["step_rows"] = conn.execute("DELETE FROM research_steps WHERE project_id = %s AND step = ANY(%s)",
                                      (pid, plan["steps"])).rowcount
            n["decisions"] = conn.execute("DELETE FROM research_decisions WHERE project_id = %s AND stage = ANY(%s)",
                                          (pid, plan["stages"])).rowcount
            n["records"] = conn.execute("DELETE FROM research_records WHERE project_id = %s",
                                        (pid,)).rowcount if plan["records"] else 0
            n["similarity"] = conn.execute("DELETE FROM research_similarity WHERE project_id = %s",
                                           (pid,)).rowcount if plan["similarity"] else 0
            n["kw_scores"] = conn.execute("DELETE FROM research_kw_scores WHERE project_id = %s",
                                          (pid,)).rowcount if plan["kw_scores"] else 0
            n["ai"] = conn.execute("DELETE FROM research_ai_suggestions WHERE project_id = %s AND stage = ANY(%s)",
                                   (pid, plan["ai_stages"])).rowcount
            n["files"] = conn.execute("DELETE FROM research_files WHERE project_id = %s",
                                      (pid,)).rowcount if plan["files"] else 0
            # 4.3.4 eserlerin geçtiği adım: yeniden başlatılan adımdan önceki adıma döner; kontrol noktasından dönenler
            # o noktadan önceki adımı geçmiştir
            for st in {b["step"] for b in back}:
                _progress_restored(conn, pid, st, [b["work_id"] for b in back if b["step"] == st])
            first = next((k for k in plan["steps"] if k in research.CHAIN), None)
            if first:
                prev = research.chain_prev(research.view(p, _), first) if first != research.CHAIN[0] else None
                conn.execute(f"""UPDATE research_pool SET step_done = %(prev)s WHERE project_id = %(pid)s
                                 AND COALESCE(array_position({CHAIN_ARR}, step_done), 0) >= %(f)s""",
                             {"prev": prev, "pid": pid, "chain": research.CHAIN, "f": research.chain_pos(first) + 1})
            # havuz satırları kararlar ve kayıtlar silinirken tetikleyicilerle güncellendi (research_pool)
            conn.execute("UPDATE research_projects SET updated_at = now() WHERE id = %s", (pid,))
            _event(conn, pid, body.step, "restarted", n)
            return p, n
    p, n = _db_call(run)
    if plan["files"]:
        import shutil
        shutil.rmtree(_inbox(pid), ignore_errors=True)
    letter = next(s[1] for s in research.STEPS if s[0] == body.step)
    log_event("events", "research_restart",
              f"Araştırma {letter}. adımdan yeniden başlatıldı: {p['name']} ({n['decisions']} karar, "
              f"{n['records']} eser kaydı silindi)", {"id": pid, "step": body.step, **n})
    return {**_db_call(_detail, pid), "restarted": n}


@router.delete("/api/research/{pid}")
def delete_research(pid: int):
    def run():
        with db.connect() as conn:
            p, _ = _load(conn, pid)
            conn.execute("DELETE FROM research_projects WHERE id = %s", (pid,))
            return p
    p = _db_call(run)
    import shutil
    shutil.rmtree(_inbox(pid), ignore_errors=True)   # r. adımında yüklenmiş, bağlanmamış dosyalar
    log_event("deleted", "research_delete", f"Araştırma silindi: {p['name']}", {"id": pid})
    return {"ok": True}
