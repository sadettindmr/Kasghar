"""Kayıtlar: liste, süzgeçler, ayrıntı, dışa aktarma, kaynakça, silme ve elle / toplu düzeltme."""

from __future__ import annotations

import io
import os
import re
import time
import zipfile
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

import bibliography
import catalog
import export
import pubtypes
import query as query_lang
import trash
from core import RESULT_DIR, _db_call, _deliver, _deliver_file, auto_maintain, log_event, MAX_SELECT_IDS, record_filter
from db import db, RecordFilter, SORTS
from fulltext import fulltext_store, FulltextError

router = APIRouter()


@router.get("/api/db/status")
def db_status():
    return db.status()


@router.get("/api/searches")
def list_searches():
    return _db_call(db.list_searches)


SortKey = Literal[tuple(SORTS)]  # type: ignore[valid-type]


@router.get("/api/records")
def list_records(f: RecordFilter = Depends(record_filter),
                 sort: SortKey = "created", desc: bool = True,
                 page: int = Query(1, ge=1),
                 page_size: int = Query(20, ge=1, le=200)):
    result = _db_call(db.list_records, f, sort, desc, page_size, (page - 1) * page_size)
    if f.q:  # sonucun nerede eşleştiği (başlık, yazar, dergi, özet, konular, tam metin) ve vurgulanacak terimler
        _add_matches(result, query_lang.positive_terms(f.q, any_field=True))
    if f.fulltext_only and f.q:  # tam metinden eşleşen parça
        terms = query_lang.positive_terms(f.q)
        snips = _db_call(db.snippets, [i["work_id"] for i in result["items"]], terms)
        for item in result["items"]:
            s = snips.get(item["work_id"])
            if s:
                item["snippet"] = s["passages"][0] if s["passages"] else None  # eski istemciler için
                item["snippets"], item["hit_counts"] = s["passages"], s["counts"]
                item.setdefault("match", {"fields": []})["fields"].append("fulltext")
    return {**result, "page": page, "page_size": page_size}


MATCH_FIELDS = [("title", "titles"), ("author", "authors"), ("journal", "containers"),
                ("abstract", "abstract"), ("keyword", "subjects")]


def _excerpt(text: str, terms: list[str], width: int = 90) -> str | None:
    low = text.lower()
    hits = [i for i in (low.find(t) for t in terms) if i >= 0]
    if not hits:
        return None
    i = min(hits)
    start, end = max(0, i - width), min(len(text), i + width)
    return ("…" if start else "") + " ".join(text[start:end].split()) + ("…" if end < len(text) else "")


def _add_matches(result: dict, terms: list[str]) -> None:
    terms = [t.lower() for t in terms if t and t.strip()]
    if not terms:
        return
    texts = _db_call(db.match_texts, [i["work_id"] for i in result["items"]])
    for item in result["items"]:
        tx = texts.get(item["work_id"]) or {}
        fields = []
        for name, col in MATCH_FIELDS:
            value = (tx.get(col) or "").lower()
            if value and any(t in value for t in terms):
                fields.append(name)
        if any(t in (item.get("doi") or "").lower() for t in terms):
            fields.append("doi")
        item["match"] = {"fields": fields}
        if "abstract" in fields:
            item["match"]["abstract"] = _excerpt(tx["abstract"], terms)
    result["highlight_terms"] = terms


@router.get("/api/records/ids")
def record_ids(f: RecordFilter = Depends(record_filter)):
    """Filtreye uyan tüm kayıtların kimlikleri ("tümünü seç" için)."""
    return _db_call(db.record_ids, f, MAX_SELECT_IDS)


@router.get("/api/records/sources")
def record_sources():
    """Kaynak filtresi için kayıtları olan kaynaklar (sayımsız, anında)."""
    return _db_call(db.record_sources)


@router.get("/api/records/facets")
def record_facets():
    f = _db_call(db.facets)
    groups = dict(pubtypes.FORMAT_GROUPS)
    order = {g: i for i, (g, _) in enumerate(pubtypes.FORMAT_GROUPS)}
    for t in f["types"]:  # yayın türleri sözlükteki gruplarıyla (filtrede gruplu gösterilir)
        g = pubtypes.group_of(t["value"]) if t["value"] else "other"
        t["group"], t["group_label"] = g, groups.get(g, "Diğer")
    f["types"].sort(key=lambda t: (order.get(t["group"], 99), -t["count"]))
    dgroups = dict(pubtypes.DESIGN_GROUPS)
    for t in f.get("designs") or []:  # çalışma türleri (derleme / özgün)
        k = pubtypes.design_key(t["value"]) if t["value"] else None
        g = pubtypes.DESIGNS[k][1] if k in pubtypes.DESIGNS else "none"
        t["group"], t["group_label"] = g, dgroups.get(g, "Belirtilmemiş")
    f["designs"] = sorted(f.get("designs") or [], key=lambda t: ({"review": 0, "original": 1}.get(t["group"], 2), -t["count"]))
    return f


class ExportRequest(BaseModel):
    # "pdf": eserlerin tam metin dosyaları (.zip)
    format: Literal[tuple(export.FORMATS) + ("pdf",)]  # type: ignore[valid-type]
    ids: list[int] | None = Field(None, max_length=MAX_SELECT_IDS)  # yoksa filtreye uyanlar
    q: str | None = Field(None, max_length=200)
    search_id: int | None = None
    research_id: int | None = None
    research_included: bool = False
    collection_id: int | None = None
    year_from: int | None = None
    year_to: int | None = None
    types: list[str] = []
    designs: list[str] = []
    languages: list[str] = []
    sources: list[str] = []
    relations: list[str] = []
    tags: list[str] = []
    exclude: list[str] = []          # hariç tutulan ilişki kümeleri
    has_abstract: bool = False
    min_cited: int | None = Field(None, ge=1)
    lang_check: str | None = Field(None, max_length=20)  # dil doğrulaması durumu (db.LANG_CHECKS)
    fulltext: bool = False
    sort: SortKey = "created"
    desc: bool = True
    label: str | None = Field(None, max_length=80)  # dosya adına eklenecek açıklama


@router.post("/api/export")
def export_records(req: ExportRequest):
    f = RecordFilter.from_params(req.model_dump())
    if req.format == "pdf":
        return _export_pdfs(req, f)
    # 3.2.1 eserler parça parça okunup geçici dosyaya yazılır (bellek sınırlı); ham veri yalnızca BibTeX'te temsilci için
    reps = _db_call(db.export_reps, req.ids, f, req.sort, req.desc)
    if not reps:
        raise HTTPException(404, "Dışa aktarılacak kayıt yok.")
    ext, mime, _ = export.FORMATS[req.format]
    name = export.filename(req.format, req.label)
    path = RESULT_DIR / f"export-{os.getpid()}-{time.time_ns()}.{ext}"
    t0 = time.time()
    try:
        with open(path, "w", encoding="utf-8", newline="") as fh:
            for part in export.render_iter(req.format, db.export_chunks(reps, raw=req.format == "bibtex"), len(reps)):
                fh.write(part)
    except BaseException:
        path.unlink(missing_ok=True)
        raise
    if len(reps) >= 10_000:
        log_event("events", "export", f"Dışa aktarma: {len(reps)} eser ({export.FORMATS[req.format][2]}), "
                  f"{round(time.time() - t0)} sn", {"count": len(reps), "format": req.format,
                                                     "duration_s": round(time.time() - t0, 1)})
    return _deliver_file(path, name, f"{mime}; charset=utf-8", len(reps))


class BibliographyRequest(ExportRequest):
    format: Literal["rtf", "html", "txt"] = "rtf"  # type: ignore[assignment]
    style: Literal[tuple(bibliography.STYLES)] = "apa"  # type: ignore[valid-type]


@router.get("/api/bibliography/styles")
def bibliography_styles():
    return {"styles": bibliography.STYLES, "formats": list(bibliography.FORMATS)}


@router.post("/api/bibliography")
def make_bibliography(req: BibliographyRequest):
    """Seçili ya da filtreye uyan eserlerden biçimlendirilmiş kaynakça (Word / EndNote / Zotero)."""
    f = RecordFilter.from_params(req.model_dump())
    rows = _db_call(db.export_works, req.ids, f, req.sort, req.desc)
    if not rows:
        raise HTTPException(404, "Kaynakçaya eklenecek kayıt yok.")
    text = bibliography.render(bibliography.build(export.summaries(rows), req.style), req.format, req.style)
    ext, mime = bibliography.FORMATS[req.format]
    name = f"kaynakca_{req.style}_{time.strftime('%Y%m%d-%H%M')}.{ext}"
    data = text.encode("cp1252", errors="replace") if req.format == "rtf" else text.encode("utf-8")
    return _deliver(data, name, mime + ("" if req.format == "rtf" else "; charset=utf-8"), len(rows))


def _export_pdfs(req: ExportRequest, f: RecordFilter):
    files = _db_call(db.fulltexts_for_export, req.ids, f)
    if not files:
        raise HTTPException(404, "Seçilen kayıtların tam metin dosyası yok.")
    buf, used = io.BytesIO(), set()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_STORED) as zf:  # PDF'ler zaten sıkıştırılmış
        for row in files:
            try:
                path = fulltext_store.abspath(row["path"])
            except FulltextError:
                continue
            if not path.exists():
                continue
            base, ext = os.path.splitext(os.path.basename(row["path"]))  # makale başlığından dosya adı
            name, n = f"{base}{ext}", 2
            while name in used:
                name, n = f"{base}-{n}{ext}", n + 1
            used.add(name)
            zf.write(path, name)
    if not used:
        raise HTTPException(404, "Tam metin dosyaları depoda bulunamadı (Ayarlar > Tam metin deposu > Depoyu denetle).")
    name = export.filename("bibtex", req.label).rsplit(".", 1)[0] + "_tam-metinler.zip"
    return _deliver(buf.getvalue(), name, "application/zip", len(used))


class DeleteRequest(BaseModel):
    ids: list[int] = Field(min_length=1, max_length=MAX_SELECT_IDS)


@router.post("/api/records/delete")
def delete_records(req: DeleteRequest):
    """Seçili eserleri tüm kaynak kayıtları ve tam metin dosyalarıyla birlikte siler."""
    result = _db_call(db.delete_works, req.ids)
    log_event("events", "records_deleted", f"{result['works']} eser ({result['records']} kaynak kaydı) silindi (çöp kutusunda)",
              {"works": result["works"], "records": result["records"], "trash_id": result["trash_id"]}, "warn")
    files = trash.move_files(fulltext_store, result["trash_id"], result.pop("paths"))
    auto_maintain("Kayıt silme", result["records"])
    return {**result, "files": files}


@router.get("/api/records/{record_id}")
def get_record(record_id: int):
    rec = _db_call(db.get_record, record_id)
    if not rec:
        raise HTTPException(404, "Kayıt bulunamadı.")
    # Aynı eserin diğer kayıtlarıyla birleştirilmiş özet (eksik alanlar onlardan)
    rec["merged_meta"] = catalog.merge_meta([rec["meta"], *rec.pop("member_metas")])
    # Elle düzeltmeler kaynak verinin üstüne uygulanır; kaynak değeri düzeltmeden sonra
    # değiştiyse "source_changed" işaretlenir
    rec["source_meta"] = dict(rec["merged_meta"])
    rec["edits"] = {}
    for field, e in rec.pop("edits_raw", {}).items():
        current = rec["source_meta"].get(field)
        rec["edits"][field] = {**e, "source_changed": e["source_value"] not in (None, current)
                               and e["source_value"] != current}
        catalog.apply_edit(rec["merged_meta"], field, e["value"])
    return rec


# --------------------------------------------------------------------------- #
# Elle ve toplu düzeltme
# --------------------------------------------------------------------------- #
class EditRequest(BaseModel):
    """ids: kayıtlar (her eser bir kez düzeltilir). field: düzeltilen alan.
    op: set (değeri yaz) | replace (find → value; metin alanları) | clear (boşalt) |
        append (listeye ekle: yazarlar, konular) | reset (düzeltmeyi kaldır, kaynaktaki değere dön)"""
    ids: list[int] = Field(min_length=1, max_length=MAX_SELECT_IDS)
    field: str
    op: Literal["set", "replace", "clear", "append", "reset"] = "set"
    value: Any = None
    find: str | None = None
    regex: bool = False


LIST_FIELDS = ("authors", "subjects", "tags")


def _edit_value(field: str, current, req: EditRequest):
    if req.op == "reset":
        return None
    if req.op == "clear":
        return [] if field in LIST_FIELDS else ""
    if req.op == "append":
        items = list(current or []) if field in LIST_FIELDS else []
        add = req.value if isinstance(req.value, list) else [x.strip() for x in str(req.value or "").split(";") if x.strip()]
        return items + [x for x in add if x not in items] if field in LIST_FIELDS else f"{current or ''}{req.value or ''}"
    if req.op == "replace":
        def sub(text):
            text = str(text or "")
            if req.regex:
                return re.sub(req.find or "", str(req.value or ""), text)
            return text.replace(req.find or "", str(req.value or ""))
        return [sub(x) for x in current or []] if field in LIST_FIELDS else sub(current)
    value = req.value
    if field in LIST_FIELDS and not isinstance(value, list):
        value = [x.strip() for x in str(value or "").split(";") if x.strip()]
    if field == "year":
        value = int(value) if str(value or "").strip().isdigit() else None
    return value


@router.post("/api/records/edit")
def edit_records(req: EditRequest):
    from db import EDITABLE_FIELDS
    if req.field not in EDITABLE_FIELDS:
        raise HTTPException(400, f"Bu alan düzeltilemez: {req.field}")
    if req.op == "replace" and not req.find:
        raise HTTPException(400, "Bul–değiştir için aranacak metin gerekli.")
    if req.regex:
        try:
            re.compile(req.find or "")
        except re.error as e:
            raise HTTPException(400, f"Geçersiz düzenli ifade: {e}")
    changed, source_values, per_record = 0, {}, {}
    seen_works = set()
    for rid in req.ids:
        rec = get_record(rid)  # birleştirilmiş özet + mevcut düzeltmeler
        if rec["work_id"] in seen_works:
            continue
        seen_works.add(rec["work_id"])
        current = rec["merged_meta"].get(req.field)
        new = _edit_value(req.field, current, req)
        if req.op != "reset" and new == current:
            continue
        target = (rec["edits"].get(req.field) or {}).get("record_id") or rid
        source_values[target] = {req.field: rec["source_meta"].get(req.field)}
        per_record[target] = new
    for rid, value in per_record.items():
        changed += _db_call(db.apply_edits, [rid], {req.field: value}, source_values)
    if changed:
        log_event("events", "records_edited",
                  f"{changed} eserde “{req.field}” alanı düzeltildi ({req.op})",
                  {"field": req.field, "op": req.op, "works": changed,
                   "value": req.value if not isinstance(req.value, str) else req.value[:200], "find": req.find})
    return {"changed": changed, "works": len(seen_works)}
