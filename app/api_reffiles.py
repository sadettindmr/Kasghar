"""4.4.3 makale yazımından önce kaynakların tam metinleri:
w. Eksik tam metinler: referans havuzunda (v.) tam metni olmayan eserler listelenir; araştırmanın tam metin klasörü
   (r. adımındakiyle aynı: kayıt klasörü/tam-metinler/arastirma-<no>/) taranır ya da dosyalar / klasör tarayıcıdan
   seçilir; PDF'ler DOI, PMID / PMCID ve başlıkla eşleşir (ftmatch), kesinler bağlanır. Eşleşmeyen dosyalar için yapay
   zekâ önerisi (görev ref_match): PDF'in ilk sayfası ve en olası adaylar sorulur, yanıttaki alıntı PDF'te ve adayın
   başlığıyla örtüşüyorsa öneri yazılır; bağlamak kullanıcının onayıyla (r. adımının dosya listesi uçları).
   Bulunamayan eser "Erişilemedi" işaretlenir (adımın verisi: unavailable).
x. Base makaleler (4.4.4: iki türde): makalenin dayandığı temel makalelerin PDF'leri yüklenir; Kütüphane'de (DOI ile) varsa o
   kayda, yoksa PDF'ten oluşturulan yeni kayda bağlanır ve referans havuzuna "base" rolüyle girer (yazımda öncelikli)."""

from __future__ import annotations

import os
import time
from pathlib import Path

from fastapi import APIRouter, File, HTTPException, UploadFile
from psycopg.types.json import Jsonb
from pydantic import BaseModel, Field

import ai
import ai_layer
import api_ai
import catalog
import ftmatch
import research
from api_refpool import _pool
from api_research import (ACCESS_FILE_BYTES, ACCESS_FILES_MAX, _event, _folder, _link_file, _load,
                          _register)
from core import _attach_pdf, _db_call, _start_task, log_event, reconcile_after_import, scan_jobs, task
from db import db
from fulltext import FulltextError, extract_pdf
from sources import SOURCES

router = APIRouter()
STEP, BASE_STEP = "ref_fulltext", "base_articles"
BASE_SUB = "base"                 # tam metin klasöründe base makalelerin alt klasörü
AI_CANDS = 8                      # yapay zekâya bir dosya için gösterilen aday eser
AI_HEAD = 2500                    # PDF'in istemdeki ilk karakterleri
MATCH_PROMPT_VERSION = "4.4.3"


def _unavailable(rows: dict) -> set[int]:
    return {int(x) for x in ((rows.get(STEP) or {}).get("data") or {}).get("unavailable") or []}


def _missing(conn, pid: int) -> tuple[list[dict], list[dict]]:
    """(havuzun bütün kaynakları, tam metni olmayanlar)."""
    inc, refs = _pool(conn, pid)
    items = inc + refs
    if not items:
        return [], []
    have = {r["work_id"] for r in conn.execute("""SELECT DISTINCT y.work_id FROM fulltexts f JOIN records y ON y.id = f.record_id
                                                   WHERE y.work_id = ANY(%s)""", ([x["work_id"] for x in items],))}
    for x in items:
        x["has_fulltext"] = x["work_id"] in have
    return items, [x for x in items if not x["has_fulltext"]]


def _ref_pool(conn, pid: int, works: list[dict]) -> dict:
    """ftmatch adayları (api_research._match_pool biçimi) yalnızca verilen eserlerden."""
    rep = {x["work_id"]: x["record_id"] for x in works}
    wids = list(rep)
    cands, seen = [], set()
    for x in conn.execute("SELECT work_id, title FROM records WHERE work_id = ANY(%s)", (wids,)):
        t = ftmatch.norm(x["title"])
        if t and (x["work_id"], t) not in seen:
            seen.add((x["work_id"], t))
            cands.append({"work_id": x["work_id"], "title": t, "words": ftmatch._words(t)})
    ids: dict[str, dict] = {"doi": {}, "pmid": {}, "pmcid": {}}
    for x in conn.execute("""SELECT y.work_id, ri.kind, ri.value FROM records y JOIN record_identifiers ri ON ri.record_id = y.id
                              WHERE y.work_id = ANY(%s) AND ri.kind IN ('doi', 'pmid', 'pmcid')""", (wids,)):
        v = x["value"].lower() if x["kind"] == "doi" else x["value"].upper() if x["kind"] == "pmcid" else x["value"]
        ids[x["kind"]].setdefault(v, x["work_id"])
    return {"rep": rep, "cands": cands, "ids": ids}


def _files_counts(conn, pid: int) -> dict:
    return dict(conn.execute("""SELECT count(*) FILTER (WHERE status = 'pending' AND record_id IS NULL) AS unmatched,
                                       count(*) FILTER (WHERE status = 'pending' AND record_id IS NOT NULL) AS matched,
                                       count(*) FILTER (WHERE status = 'linked') AS linked,
                                       count(*) FILTER (WHERE status = 'error') AS error
                                  FROM research_files WHERE project_id = %s""", (pid,)).fetchone())


def _task_running(kind: str | None = None):
    """Süren eşleştirme işi (tür başına tek iş çalışır, _start_task single)."""
    kinds = (kind,) if kind else ("ref_files", "ref_match")
    return next((j for j in scan_jobs.values() if j.kind in kinds and j.state == "running"), None)


def step_ctx(conn, pid: int, rows: dict) -> dict:
    items, miss = _missing(conn, pid)
    un = _unavailable(rows)
    return {"total": len(items), "with_fulltext": len(items) - len(miss), "unavailable": sum(x["work_id"] in un for x in miss),
            "missing": sum(x["work_id"] not in un for x in miss), "files": _files_counts(conn, pid),
            "unavailable_ids": sorted(un),
            "running": bool(_task_running())}


@router.get("/api/research/{pid}/reffiles")
def reffiles_view(pid: int):
    def run():
        with db.connect() as conn:
            p, rows = _load(conn, pid)
            s = next(x for x in research.view(p, rows) if x["key"] == STEP)
            items, miss = _missing(conn, pid)
            un = _unavailable(rows)
            for x in miss:
                x["unavailable"] = x["work_id"] in un
            return {"accessible": s["accessible"], "total": len(items), "missing": miss, "files": _files_counts(conn, pid)}
    out = _db_call(run)
    folder, host = _folder(pid)
    pdfs = sum(1 for p in folder.rglob("*") if p.is_file() and p.suffix.lower() == ".pdf") if folder and folder.is_dir() else None
    task_ = _task_running() or max((j for j in scan_jobs.values() if j.kind in ("ref_files", "ref_match")),
                                   key=lambda j: j.started, default=None)
    try:
        prov = api_ai.provider(task="ref_match")
        prov = {"name": prov["name"], "model": prov.get("model"), "cloud": bool(prov.get("cloud")),
                "allow_data": bool(prov.get("allow_data"))} if prov.get("model") else None
    except HTTPException:
        prov = None
    return {**out, "folder": {"available": bool(folder), "host_path": host, "exists": bool(folder and folder.is_dir()), "pdfs": pdfs},
            "task": task_.snapshot() if task_ else None, "provider": prov}


def _accessible(conn, pid: int, step: str = STEP) -> tuple[dict, dict]:
    p, rows = _load(conn, pid)
    s = next(x for x in research.view(p, rows) if x["key"] == step)
    if not s["accessible"]:
        raise HTTPException(409, "Önceki adımlar tamamlanmadan bu adım düzenlenemez.")
    return p, rows


class MarkIn(BaseModel):
    work_ids: list[int] = Field(..., min_length=1, max_length=1000)
    unavailable: bool = True


@router.post("/api/research/{pid}/reffiles/unavailable")
def reffiles_mark(pid: int, body: MarkIn):
    """Tam metni bulunamayan kaynakları "Erişilemedi" işaretler (ya da işareti kaldırır); yazımda yalnızca özetleri
    kullanılır."""
    def run():
        with db.connect() as conn:
            conn.execute("SELECT 1 FROM research_projects WHERE id = %s FOR UPDATE", (pid,))
            _, rows = _accessible(conn, pid)
            un = _unavailable(rows)
            un = (un | set(body.work_ids)) if body.unavailable else (un - set(body.work_ids))
            data = {**((rows.get(STEP) or {}).get("data") or {}), "unavailable": sorted(un)}
            conn.execute("""INSERT INTO research_steps (project_id, step, state, data) VALUES (%s, %s, 'draft', %s)
                            ON CONFLICT (project_id, step) DO UPDATE SET data = EXCLUDED.data, updated_at = now()""",
                         (pid, STEP, Jsonb(data)))
            return {"unavailable": len(un)}
    return _db_call(run)


@router.post("/api/research/{pid}/reffiles/upload")
async def reffiles_upload(pid: int, files: list[UploadFile] = File(...)):
    """Seçilen dosyalar (ya da tarayıcıda seçilen klasörün PDF'leri) havuzun tam metni eksik eserleriyle eşleşir;
    kesin eşleşmeler hemen bağlanır."""
    if len(files) > ACCESS_FILES_MAX:
        raise HTTPException(413, f"Bir seferde en fazla {ACCESS_FILES_MAX} dosya gönderilebilir.")
    uploads = [(os.path.basename(f.filename or "dosya.pdf"), await f.read(ACCESS_FILE_BYTES + 1)) for f in files]

    def run():
        with db.connect() as conn:
            _accessible(conn, pid)
            pool = _ref_pool(conn, pid, _missing(conn, pid)[1])
            out = []
            for name, data in uploads:
                if len(data) > ACCESS_FILE_BYTES:
                    out.append({"name": name, "result": "error", "message": "Dosya çok büyük (en fazla 100 MB)."})
                    continue
                out.append(_register(conn, pid, name, "upload", data, pool, True))
                conn.commit()
            return out
    out = _db_call(run)
    counts = {k: sum(x["result"] == k for x in out) for k in ("linked", "matched", "unmatched", "duplicate", "error")}
    return {"files": out, **counts}


@router.post("/api/research/{pid}/reffiles/folder")
def reffiles_folder(pid: int):
    """Tam metin klasörünü tarar (base alt klasörü hariç) ve daha önce eşleşmemiş dosyaları havuza göre yeniden eşleştirir."""
    folder, host = _folder(pid)
    if not folder:
        raise HTTPException(409, "Kayıt klasörü bağlı değil (docker-compose.yml > exports).")
    folder.mkdir(parents=True, exist_ok=True)
    if _task_running():
        raise HTTPException(429, "Eşleştirme işi zaten sürüyor.")
    p = _db_call(lambda: _accessible_conn(pid))
    return {"task": _start_task("ref_files", {"research_id": pid}, detail=f"{p['name'][:60]}: kaynakların tam metinleri")}


def _accessible_conn(pid: int, step: str = STEP) -> dict:
    with db.connect() as conn:
        return _accessible(conn, pid, step)[0]


def _pdfs(folder: Path | None) -> list[Path]:
    if not folder or not folder.is_dir():
        return []
    return sorted(p for p in folder.rglob("*") if p.is_file() and p.suffix.lower() == ".pdf"
                  and BASE_SUB not in p.relative_to(folder).parts[:1])


def _rematch(conn, pid: int, pool: dict) -> int:
    """Daha önce (r. adımında ya da başka havuzla) eşleşmemiş dosyalar havuzun eksiklerine göre yeniden eşleşir."""
    n = 0
    for f in conn.execute("""SELECT id, name, path FROM research_files WHERE project_id = %s AND status = 'pending'
                              AND record_id IS NULL""", (pid,)).fetchall():
        try:
            info = extract_pdf(Path(f["path"]).read_bytes())
        except (OSError, FulltextError):
            continue
        m = ftmatch.match(ftmatch.file_info(info["text"], info.get("title"), f["name"]), pool["cands"], pool["ids"])
        rid = pool["rep"].get(m["work_id"]) if m["work_id"] else None
        if not rid:
            continue
        conn.execute("""UPDATE research_files SET record_id = %s, method = %s, score = %s WHERE id = %s""",
                     (rid, m["method"], m["score"], f["id"]))
        if ftmatch.certain(m):
            _link_file(conn, pid, f["id"], rid, info=info)
        n += 1
        conn.commit()
    return n


@task("ref_files")
def _task_ref_files(params, progress, cancelled, state):
    pid, t0 = params["research_id"], time.time()
    folder, host = _folder(pid)
    paths = _pdfs(folder)
    counts = {k: 0 for k in ("linked", "matched", "unmatched", "duplicate", "error")}
    progress("Kaynaklar hazırlanıyor", 0, len(paths))
    with db.connect() as conn:
        pool = _ref_pool(conn, pid, _missing(conn, pid)[1])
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
            r = _register(conn, pid, str(path.relative_to(folder)), "folder", data, pool, True, path=str(path))
        counts[r["result"]] += 1
    progress("Eşleşmeyen dosyalar yeniden eşleştiriliyor", len(paths), len(paths))
    with db.connect() as conn:
        pool = _ref_pool(conn, pid, _missing(conn, pid)[1])
        re_n = _rematch(conn, pid, pool)
    msg = (f"{len(paths)} dosya: {counts['linked']} bağlandı, {counts['matched']} öneri, {counts['unmatched']} eşleşmedi, "
           f"{counts['duplicate']} daha önce eklenmiş, {counts['error']} okunamadı; {re_n} eski dosya yeniden eşleşti")
    log_event("events", "research_files", f"Araştırma #{pid} kaynakların tam metinleri ({host}): {msg}",
              {"research_id": pid, **counts, "rematched": re_n, "duration_s": round(time.time() - t0, 1)})
    return {"summary": msg, **counts, "rematched": re_n, "files": len(paths), "duration_s": round(time.time() - t0, 1)}


# --- yapay zekâ ile eşleştirme (öneri; bağlamak kullanıcının onayıyla) --------------------------------------------
def match_spec() -> ai_layer.Spec:
    system = ("You identify which bibliographic record a PDF file is. You get the beginning of the PDF text and a "
              "numbered list of candidate records (title, first author, year, journal). Answer \"candidate\": the number of "
              "the candidate that is clearly the same article, or null when none is clearly the same (another article "
              "citing it is NOT the same). \"quote\": copy the article title exactly as it appears in the PDF text "
              "(verbatim). Never guess.")
    item = {"type": "object", "properties": {"candidate": {"type": ["integer", "null"]},
                                             "quote": {"type": ["string", "null"], "maxLength": 400},
                                             "confidence": ai_layer.CONFIDENCE}}
    return ai_layer.Spec(task="ref_match", version=MATCH_PROMPT_VERSION, system=system, item=item, item_tokens=160,
                         lead="Which candidate is this PDF?")


def _overlap(a: str, b: str) -> float:
    wa, wb = set(ftmatch._words(ftmatch.norm(a))), set(ftmatch._words(ftmatch.norm(b)))
    return len(wa & wb) / len(wb) if wb else 0.0


def ai_pick(g: dict | None, cands: list[dict], head: str) -> tuple[dict | None, float | None]:
    """Yanıtı denetler: aday numarası geçerli, alıntı PDF'te birebir ve adayın başlığıyla kelimelerinin en az %60'ı
    örtüşüyorsa (aday, güven)."""
    if not g or not g.get("candidate"):
        return None, None
    i = g["candidate"] - 1
    if not 0 <= i < len(cands) or not ai_layer.verify_quote(g.get("quote"), [head]):
        return None, None
    if _overlap(g["quote"], cands[i]["title"] or "") < 0.6:
        return None, None
    return cands[i], g.get("confidence")


@router.post("/api/research/{pid}/reffiles/ai")
def reffiles_ai(pid: int):
    p = api_ai.provider(task="ref_match")
    if not p.get("model"):
        raise HTTPException(409, f"“{p['name']}” sağlayıcısında model seçilmemiş (Admin > Ayarlar > Yapay zekâ).")
    if p.get("cloud") and not p.get("allow_data"):
        raise HTTPException(409, f"“{p['name']}” bulut sağlayıcısına kayıt verisi gönderme onayı verilmemiş (Admin > Ayarlar > Yapay zekâ).")
    if _task_running():
        raise HTTPException(429, "Eşleştirme işi zaten sürüyor.")
    pr = _db_call(lambda: _accessible_conn(pid))
    return {"task": _start_task("ref_match", {"research_id": pid, "provider": p["id"]}, log=True,
                                detail=f"{pr['name'][:60]}: tam metinlerin yapay zekâyla eşleştirilmesi ({p['model']})")}


@task("ref_match")
def _task_ref_match(params, progress, cancelled, state):
    """Eşleşmemiş dosyalar için öneri: en olası AI_CANDS aday (başlık kelimesi örtüşmesi) sorulur; denetimi geçen
    öneri dosyanın önerisi olarak yazılır (method = ai), bağlanmaz."""
    pid = params["research_id"]
    p = api_ai.provider(pid=params["provider"])
    spec = match_spec()
    with db.connect() as conn:
        files = conn.execute("""SELECT id, name, path FROM research_files WHERE project_id = %s AND status = 'pending'
                                 AND record_id IS NULL ORDER BY id""", (pid,)).fetchall()
        miss = _missing(conn, pid)[1]
    found, asked = 0, 0
    for i, f in enumerate(files):
        if cancelled():
            break
        progress(f["name"], i, len(files))
        try:
            info = extract_pdf(Path(f["path"]).read_bytes())
        except (OSError, FulltextError):
            continue
        head = (info["text"] or "")[:AI_HEAD]
        cands = sorted(miss, key=lambda x: -_overlap(head, x["title"] or ""))[:AI_CANDS]
        if not cands:
            break
        lines = [f"{j + 1}. {c['title']} — {c.get('first_author') or ''} {c.get('year') or ''} — {c.get('container') or ''}"
                 for j, c in enumerate(cands)]
        text = f"PDF file name: {f['name']}\nPDF text (beginning):\n{head}\n\nCandidates:\n" + "\n".join(lines)
        api_ai.pace(p, progress, cancelled, i, len(files), i == 0)
        try:
            r = ai_layer.ask(api_ai.gateway, p, spec, [{"id": f["id"], "text": text, "sources": [head]}], api_ai.cache,
                             keep_alive=ai.KEEP_ALIVE_TASK)
        except ai.AIError as e:
            log_event("download_errors", "ref_match", f"{f['name']}: {e}", {"research_id": pid}, "warn")
            continue
        asked += 1
        api_ai.record_speed("refmatch", p, r["duration_s"], 1)
        c, conf = ai_pick(r["results"].get(f["id"]), cands, head)
        if c:
            with db.connect() as conn:
                conn.execute("""UPDATE research_files SET record_id = %s, method = 'ai', score = %s
                                 WHERE id = %s AND status = 'pending' AND record_id IS NULL""", (c["record_id"], conf, f["id"]))
            found += 1
    ai.unload(p)
    msg = f"{len(files)} eşleşmemiş dosyadan {found} dosyaya yapay zekâ önerisi yazıldı ({p['model']}); öneriler onayınızla bağlanır."
    with db.connect() as conn:
        _event(conn, pid, STEP, "ai_match", {"files": len(files), "asked": asked, "found": found, "model": p["model"]})
    return {"summary": msg, "files": len(files), "found": found}


# --- x. base makaleler -----------------------------------------------------------------------------------------------
def _base_refs(conn, pid: int) -> list[dict]:
    _, refs = _pool(conn, pid)
    out = [x for x in refs if x["role"] == "base"]
    if out:
        have = {r["work_id"] for r in conn.execute("""SELECT DISTINCT y.work_id FROM fulltexts f JOIN records y ON y.id = f.record_id
                                                       WHERE y.work_id = ANY(%s)""", ([x["work_id"] for x in out],))}
        for x in out:
            x["has_fulltext"] = x["work_id"] in have
    return out


@router.get("/api/research/{pid}/base")
def base_view(pid: int):
    def run():
        with db.connect() as conn:
            p, rows = _load(conn, pid)
            s = next(x for x in research.view(p, rows) if x["key"] == BASE_STEP)
            return {"accessible": s["accessible"], "items": _base_refs(conn, pid)}
    out = _db_call(run)
    folder, host = _folder(pid)
    sub = folder / BASE_SUB if folder else None
    out["folder"] = {"available": bool(folder), "host_path": f"{host}/{BASE_SUB}" if host else None,
                     "pdfs": sum(1 for p in sub.rglob("*.pdf")) if sub and sub.is_dir() else None}
    return out


def _new_record(info: dict, name: str) -> int:
    """PDF'ten Kütüphane kaydı (Dosyadan içe aktarma): başlık PDF üst verisinden ya da ilk satırdan, DOI PDF'ten."""
    title = (info.get("title") or "").strip()
    if len(title) < 8:
        lines = [x.strip() for x in (info.get("text") or "").splitlines() if len(x.strip()) > 20]
        title = lines[0][:300] if lines else os.path.splitext(name)[0]
    item = {"format": "pdf", "type": "article-journal", "title": title, "authors": [], "doi": info.get("doi")}
    src = SOURCES["import"]
    meta, bibtex, identifiers, keys = catalog.derive("import", item, set())
    res = db.import_records(f"Base makale: {name}"[:200], "pdf", [(src.item_id(item), item, meta, bibtex, identifiers, keys)])
    reconcile_after_import()
    with db.connect() as conn:
        return conn.execute("SELECT min(record_id) AS id FROM search_records WHERE search_id = %s",
                            (res["search_id"],)).fetchone()["id"]


def add_base(pid: int, name: str, data: bytes) -> dict:
    """Base makale: PDF → kayıt (DOI ile Kütüphane'de varsa o, yoksa yeni) + tam metin + havuzda base rolü."""
    try:
        info = extract_pdf(data)
    except FulltextError as e:
        return {"name": name, "status": "error", "message": str(e)}
    rid = _db_call(db.record_by_identifier, "doi", info["doi"]) if info.get("doi") else None
    created = not rid
    if created:
        rid = _db_call(_new_record, info, name)
    res = _attach_pdf(rid, name, data, "upload", info)
    if res["status"] == "error":
        return {"name": name, "status": "error", "message": res.get("message")}

    def run():
        with db.connect() as conn:
            w = conn.execute("SELECT work_id FROM records WHERE id = %s", (rid,)).fetchone()["work_id"]
            old = conn.execute("""SELECT x.record_id FROM research_refs x JOIN records r ON r.id = x.record_id
                                   WHERE x.project_id = %s AND r.work_id = %s""", (pid, w)).fetchall()
            if old:
                conn.execute("UPDATE research_refs SET role = 'base' WHERE project_id = %s AND record_id = ANY(%s)",
                             (pid, [o["record_id"] for o in old]))
            else:
                conn.execute("INSERT INTO research_refs (project_id, record_id, role, origin) VALUES (%s, %s, 'base', 'base')",
                             (pid, rid))
    _db_call(run)
    return {"name": name, "status": "added", "record_id": rid, "created": created, "doi": info.get("doi")}


@router.post("/api/research/{pid}/base/upload")
async def base_upload(pid: int, files: list[UploadFile] = File(...)):
    if len(files) > ACCESS_FILES_MAX:
        raise HTTPException(413, f"Bir seferde en fazla {ACCESS_FILES_MAX} dosya gönderilebilir.")
    uploads = [(os.path.basename(f.filename or "dosya.pdf"), await f.read(ACCESS_FILE_BYTES + 1)) for f in files]
    _db_call(lambda: _accessible_conn(pid, BASE_STEP))
    out = [add_base(pid, n, d) if len(d) <= ACCESS_FILE_BYTES else {"name": n, "status": "error", "message": "Dosya çok büyük (en fazla 100 MB)."}
           for n, d in uploads]
    with db.connect() as conn:
        _event(conn, pid, BASE_STEP, "base_add", {"n": sum(x["status"] == "added" for x in out)})
    return {"files": out, "added": sum(x["status"] == "added" for x in out), "created": sum(bool(x.get("created")) for x in out),
            "error": sum(x["status"] == "error" for x in out)}


@router.post("/api/research/{pid}/base/folder")
def base_folder(pid: int):
    """Tam metin klasörünün base alt klasöründeki PDF'ler base makale olarak eklenir."""
    folder, host = _folder(pid)
    if not folder:
        raise HTTPException(409, "Kayıt klasörü bağlı değil (docker-compose.yml > exports).")
    sub = folder / BASE_SUB
    sub.mkdir(parents=True, exist_ok=True)
    paths = sorted(p for p in sub.rglob("*") if p.is_file() and p.suffix.lower() == ".pdf")
    if not paths:
        raise HTTPException(422, f"Klasörde PDF yok: {host}/{BASE_SUB}")
    _db_call(lambda: _accessible_conn(pid, BASE_STEP))
    out = [add_base(pid, p.name, p.read_bytes()) for p in paths]
    with db.connect() as conn:
        _event(conn, pid, BASE_STEP, "base_add", {"n": sum(x["status"] == "added" for x in out), "folder": True})
    return {"files": out, "added": sum(x["status"] == "added" for x in out), "created": sum(bool(x.get("created")) for x in out),
            "error": sum(x["status"] == "error" for x in out)}


def base_ctx(conn, pid: int) -> dict:
    items = _base_refs(conn, pid)
    return {"base": len(items), "with_fulltext": sum(x["has_fulltext"] for x in items)}

