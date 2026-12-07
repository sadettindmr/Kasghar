"""İçe aktarma: metaveri dosyaları ve tam metin (PDF) dosyaları."""

from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, File, HTTPException, UploadFile

import catalog
import importers
from core import (
    _attach_pdf, _db_call, _save_task_file, _start_task, auto_maintain, log_event, reconcile_after_import,
    task,
)
from db import db
from fulltext import extract_pdf, FulltextError
from sources import SOURCES

router = APIRouter()


# --------------------------------------------------------------------------- #
# İçe aktarma: metaveri dosyaları ve tam metin (PDF) dosyaları
# --------------------------------------------------------------------------- #
MAX_IMPORT_BYTES = 50 * 1024 ** 2


@router.post("/api/import/metadata")
async def import_metadata(file: UploadFile = File(...)):
    data = await file.read(MAX_IMPORT_BYTES + 1)
    if len(data) > MAX_IMPORT_BYTES:
        raise HTTPException(413, "Dosya çok büyük (en fazla 50 MB).")
    try:
        fmt, items = importers.parse(file.filename or "", data)
    except ValueError as e:
        raise HTTPException(422, str(e))
    if not items:
        raise HTTPException(422, "Dosyada kayıt bulunamadı.")
    name = file.filename or "dosya"
    path = _save_task_file(data, ".import")
    return _start_task("import_metadata", {"path": path, "name": name}, detail=name, single=False)


@task("import_metadata")
def _task_import_metadata(params, progress, cancelled, state):
    name = params["name"]
    fmt, items = importers.parse(name, Path(params["path"]).read_bytes())
    source, used, rows = SOURCES["import"], set(), []
    for i, item in enumerate(items):
        if i % 50 == 0:
            progress("Kayıtlar hazırlanıyor", i, len(items))
            if cancelled():
                return {"cancelled": True}
        meta, bibtex, identifiers, keys = catalog.derive("import", item, used)
        rows.append((source.item_id(item), item, meta, bibtex, identifiers, keys))
    progress("Veritabanına yazılıyor", len(items), len(items))
    result = _db_call(db.import_records, name, fmt, rows)
    reconcile_after_import()
    auto_maintain("İçe aktarma", result["total"])
    log_event("events", "import_metadata", f"“{name}” içe aktarıldı: {result['total']} kayıt ({result['new']} yeni)",
              {"format": fmt, "search_id": result["search_id"]})
    return {**result, "format": fmt, "existing": result["total"] - result["new"],
            "summary": f"{result['total']} kayıt içe aktarıldı ({result['new']} yeni)."}


@router.post("/api/records/{record_id}/fulltexts")
async def upload_fulltext(record_id: int, file: UploadFile = File(...)):
    """Seçili kayda PDF ekler."""
    if not _db_call(db.record_exists, record_id):
        raise HTTPException(404, "Kayıt bulunamadı.")
    data = await file.read()
    result = _attach_pdf(record_id, file.filename or "dosya.pdf", data, "upload")
    if result["status"] == "error":
        raise HTTPException(422, result["message"])
    return result


@router.post("/api/import/pdfs")
async def import_pdfs(files: list[UploadFile] = File(...)):
    """Birden fazla PDF'i, içlerindeki DOI ile veritabanındaki kayıtlarla eşleştirip bağlar
    (arka plan görevi; ilerleme /api/scans/{id})."""
    stored = [{"name": file.filename or "dosya.pdf", "path": _save_task_file(await file.read(), ".pdf")}
              for file in files[:200]]
    return _start_task("import_pdfs", {"files": stored}, detail=f"{len(stored)} PDF", single=False)


@task("import_pdfs")
def _task_import_pdfs(params, progress, cancelled, state):
    uploads = [(f["name"], f["path"]) for f in params["files"]]
    return _import_pdfs(uploads, progress, cancelled, state)


def _import_pdfs(uploads, progress, cancelled, state=None) -> dict:
    """uploads: (dosya adı, yol). state["results"]: kesilen görevde işlenmiş dosyalar (atlanır)."""
    state = state if state is not None else {}
    results = state.setdefault("results", [])
    for i, (name, path) in enumerate(uploads):
        if i < len(results):
            continue
        progress(name, i, len(uploads))
        if cancelled():
            break
        try:
            data = Path(path).read_bytes()
        except OSError as e:
            results.append({"file": name, "status": "error", "message": str(e)})
            continue
        try:
            doi = extract_pdf(data)["doi"]
        except FulltextError as e:
            results.append({"file": name, "status": "error", "message": str(e)})
            continue
        record_id = _db_call(db.record_by_identifier, "doi", doi) if doi else None
        if not record_id:
            results.append({"file": name, "status": "unmatched", "doi": doi})
            continue
        r = _attach_pdf(record_id, name, data, "import")
        results.append({"file": name, "doi": doi, **{k: v for k, v in r.items() if k != "fulltext"}})
    counts = {k: sum(r["status"] == k for r in results) for k in ("added", "exists", "unmatched", "error")}
    log_event("events", "import_pdfs", f"{len(results)} PDF içe aktarıldı: {counts['added']} eklendi, "
              f"{counts['unmatched']} eşleşmedi, {counts['error']} okunamadı", counts)
    for r in results:
        if r["status"] in ("unmatched", "error"):
            log_event("download_errors", "pdf_import_" + r["status"],
                      f"{r['file']}: " + (r.get("message") or (f"DOI {r['doi']} veritabanında yok" if r.get("doi") else "DOI bulunamadı")),
                      {"doi": r.get("doi")}, "warn")
    return {"results": results, **counts}
