"""4.4.20 z. Makale yazımı (derleme): PRISMA 2020 kontrol listesi. Maddeler ve öneri kuralı checklist.py'de;
kullanıcının işaretleri (raporlandı / raporlanmadı / uygulanmaz, yer, not) yazım adımının verisinde (checklist).
Öneriler kendiliğinden uygulanmaz: "Önerileri boş maddelere uygula" yalnızca işaretsiz maddeleri doldurur. Liste Word
(.docx) ya da CSV olarak indirilir (dergiye gönderimde istenen ek)."""

from __future__ import annotations

import io

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import Response
from pydantic import BaseModel, Field

import checklist
from api_research import _event
from api_research_ai import _step_data
from api_writing import _open, _plan, _save_data, _sections, _settings
from core import _db_call
from db import db

router = APIRouter()


def _ctx(conn, pid: int, lock: bool = False):
    if lock:
        conn.execute("SELECT 1 FROM research_projects WHERE id = %s FOR UPDATE", (pid,))
    proj, rows, step = _open(conn, pid)
    pl = _plan(proj, rows)
    if pl.kind != "review":
        raise HTTPException(404, "PRISMA 2020 kontrol listesi yalnızca derlemede.")
    texts = {k: v.get("text") or "" for k, v in _sections(conn, pid).items()}
    texts["title"] = _step_data(rows, "topic").get("title") or ""
    marks = _settings(rows, step)["checklist"]
    return proj, rows, step, pl, texts, marks


def _view(pl, texts, marks) -> dict:
    rs = checklist.rows(marks, texts, pl.by_key)
    return {"rows": rs, "counts": checklist.counts(rs), "statuses": list(checklist.STATUSES)}


@router.get("/api/research/{pid}/writing/checklist")
def checklist_view(pid: int):
    def run():
        with db.connect() as conn:
            _p, _r, _s, pl, texts, marks = _ctx(conn, pid)
            return _view(pl, texts, marks)
    return _db_call(run)


class MarkIn(BaseModel):
    status: str | None = Field(None, pattern="^(yes|no|na)$")
    location: str = Field("", max_length=checklist.LOCATION_MAX)
    note: str = Field("", max_length=checklist.NOTE_MAX)


@router.put("/api/research/{pid}/writing/checklist/{item}")
def checklist_mark(pid: int, item: str, body: MarkIn):
    if item not in checklist.BY_ID:
        raise HTTPException(404, "Bilinmeyen madde.")

    def run():
        with db.connect() as conn:
            _p, rows, step, pl, texts, marks = _ctx(conn, pid, lock=True)
            marks = checklist.clean({**marks, item: body.model_dump()})
            _save_data(conn, pid, step, rows, {"checklist": marks})
            _event(conn, pid, step, "checklist_mark", {"item": item, "status": body.status})
            return _view(pl, texts, marks)
    return _db_call(run)


@router.post("/api/research/{pid}/writing/checklist/apply")
def checklist_apply(pid: int):
    """Önerisi kesin olan (raporlandı / makalede yeri yok) işaretsiz maddelere öneriyi yazar; yeri boşsa önerilen yer."""
    def run():
        with db.connect() as conn:
            _p, rows, step, pl, texts, marks = _ctx(conn, pid, lock=True)
            n = 0
            for r in checklist.rows(marks, texts, pl.by_key):
                sg = r["suggestion"]
                if r["status"] or not sg["status"]:
                    continue
                marks[r["id"]] = {"status": sg["status"], "location": r["location"] or sg["location"], "note": r["note"]}
                n += 1
            marks = checklist.clean(marks)
            _save_data(conn, pid, step, rows, {"checklist": marks})
            _event(conn, pid, step, "checklist_apply", {"filled": n})
            return {**_view(pl, texts, marks), "filled": n}
    return _db_call(run)


def _docx(title: str, rs: list[dict]) -> bytes:
    from docx import Document
    from docx.enum.section import WD_ORIENT
    from docx.shared import Pt

    doc = Document()
    sec = doc.sections[0]
    sec.orientation, sec.page_width, sec.page_height = WD_ORIENT.LANDSCAPE, sec.page_height, sec.page_width
    doc.styles["Normal"].font.name, doc.styles["Normal"].font.size = "Times New Roman", Pt(10)
    doc.add_heading("PRISMA 2020 Checklist", 1)
    if title:
        doc.add_paragraph(title)
    header, body = checklist.table(rs)
    t = doc.add_table(rows=1, cols=len(header))
    t.style = "Table Grid"
    for i, h in enumerate(header):
        t.rows[0].cells[i].text = h
        for r in t.rows[0].cells[i].paragraphs[0].runs:
            r.bold = True
    for row in body:
        cells = t.add_row().cells
        for i, v in enumerate(row):
            cells[i].text = v
    doc.add_paragraph("From: Page MJ, McKenzie JE, Bossuyt PM, et al. The PRISMA 2020 statement: an updated guideline "
                      "for reporting systematic reviews. BMJ 2021;372:n71. doi: 10.1136/bmj.n71. "
                      "This work is licensed under CC BY 4.0.")
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


@router.get("/api/research/{pid}/writing/checklist/export")
def checklist_export(pid: int, format: str = Query("docx", pattern="^(docx|csv)$")):
    def run():
        with db.connect() as conn:
            _p, _r, _s, pl, texts, marks = _ctx(conn, pid)
            return texts.get("title") or "", checklist.rows(marks, texts, pl.by_key)
    title, rs = _db_call(run)
    if format == "csv":
        return Response(("﻿" + checklist.to_csv(rs)).encode(), media_type="text/csv; charset=utf-8",
                        headers={"Content-Disposition": 'attachment; filename="prisma_2020_checklist.csv"'})
    return Response(_docx(title, rs), headers={"Content-Disposition": 'attachment; filename="prisma_2020_checklist.docx"'},
                    media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document")
