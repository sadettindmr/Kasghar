"""v. Referans havuzu (4.4.2): makalenin kaynakları. Derlemede s. Tam metin taramasında dahil edilen çalışmalar
kendiliğinden havuzdadır (canlı okunur); kullanıcı bunlara araştırmanın eserlerinden (tam metinde ayrılan konuyla
ilgili derlemeler, konu benzerliğine göre sıralı eserler) ya da Kütüphane'den kaynak ekler, rolünü (giriş / yöntem /
tartışma / diğer) ve notunu yazar. Havuz BibTeX, RIS… ve biçimlendirilmiş kaynakça (APA, Vancouver…) olarak indirilir;
makale yazımında atıflar bu havuzdan yapılır."""

from __future__ import annotations

import re
import time

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import Response
from pydantic import BaseModel, Field

import bibliography
import export
import research
from api_charms import _works as _included_works
from api_research import _event, _load
from core import _db_call
from db import RecordFilter, db

router = APIRouter()
STEP = "refpool"
ROLES = {"included": "Dahil edilen çalışma", "base": "Base makale", "background": "Giriş / arka plan", "methods": "Yöntem",
         "discussion": "Tartışma", "other": "Diğer"}
USER_ROLES = tuple(k for k in ROLES if k != "included")
SOURCES = ("reviews", "research", "library")
LIMIT = 50
_COLS = "r.id AS record_id, r.work_id, r.title, r.year, r.first_author, r.container, r.doi, r.citation_key, r.type_label"


def _refs(conn, pid: int) -> list[dict]:
    """Kullanıcının eklediği kaynaklar (eser başına; kaydın güncel eseriyle)."""
    return [dict(r) for r in conn.execute(f"""SELECT DISTINCT ON (r.work_id) {_COLS}, x.role, x.note, x.origin, x.added_at
              FROM research_refs x JOIN records r ON r.id = x.record_id WHERE x.project_id = %s
             ORDER BY r.work_id, x.added_at""", (pid,))]


def _pool(conn, pid: int) -> tuple[list[dict], list[dict]]:
    """(dahil edilen çalışmalar, eklenen kaynaklar); dahil edilen bir eser eklenenlerde de varsa bir kez (dahil)."""
    inc = _included_works(conn, pid)
    if inc:
        meta = {r["record_id"]: dict(r) for r in conn.execute(f"SELECT {_COLS} FROM records r WHERE r.id = ANY(%s)",
                                                              ([w["rid"] for w in inc],))}
        inc = [{**meta[w["rid"]], "role": "included", "note": None, "origin": "included"} for w in inc]
    seen = {w["work_id"] for w in inc}
    refs = sorted((x for x in _refs(conn, pid) if x["work_id"] not in seen),
                  key=lambda x: ((x["first_author"] or "").lower(), x["year"] or 0))
    return inc, refs


def _counts(inc: list[dict], refs: list[dict]) -> dict:
    roles = {"included": len(inc)} if inc else {}
    for x in refs:
        roles[x["role"]] = roles.get(x["role"], 0) + 1
    return {"included": len(inc), "refs": len(refs), "total": len(inc) + len(refs), "roles": roles}


def step_ctx(conn, pid: int) -> dict:
    return _counts(*_pool(conn, pid))


def _accessible(conn, pid: int) -> dict:
    p, rows = _load(conn, pid)
    s = next(x for x in research.view(p, rows) if x["key"] == STEP)
    if not s["accessible"]:
        raise HTTPException(409, "Önceki adımlar tamamlanmadan referans havuzu düzenlenemez.")
    return p


@router.get("/api/research/{pid}/refpool")
def refpool_view(pid: int):
    def run():
        with db.connect() as conn:
            p, rows = _load(conn, pid)
            s = next(x for x in research.view(p, rows) if x["key"] == STEP)
            inc, refs = _pool(conn, pid)
            has_sim = bool(conn.execute("SELECT 1 FROM research_similarity WHERE project_id = %s LIMIT 1", (pid,)).fetchone())
        return {"included": inc, "refs": refs, "counts": _counts(inc, refs), "roles": ROLES, "accessible": s["accessible"],
                "kind": p.get("kind"), "has_similarity": has_sim,
                "formats": {k: v[2] for k, v in export.FORMATS.items()}, "styles": bibliography.STYLES}
    return _db_call(run)


def _like(q: str) -> str:
    return "%" + re.sub(r"([%_\\])", r"\\\1", q) + "%"


@router.get("/api/research/{pid}/refpool/candidates")
def refpool_candidates(pid: int, source: str = Query("research", pattern="^(reviews|research|library)$"),
                       q: str | None = Query(None, max_length=200)):
    """Eklenebilecek eserler (havuzda olmayanlar, en çok LIMIT): reviews = s. adımında "Konuyla ilgili derleme"
    nedeniyle ayrılanlar; research = araştırmanın eserleri (konu benzerliği varsa ona göre, q ile başlıkta);
    library = Kütüphane'de başlık / yazar / DOI araması (q en az 3 karakter)."""
    q = (q or "").strip()

    def run():
        with db.connect() as conn:
            inc, refs = _pool(conn, pid)
            have = {x["work_id"] for x in inc + refs}
            sim: dict[int, float] = {}
            if source == "reviews":
                rows = conn.execute(f"""WITH fd AS (SELECT DISTINCT ON (x.work_id) x.work_id, d.decision, d.reason
                          FROM research_decisions d JOIN records x ON x.id = d.record_id
                         WHERE d.project_id = %(pid)s AND d.stage = 'ft' AND x.work_id IS NOT NULL
                         ORDER BY x.work_id, d.decided_at DESC)
                    SELECT DISTINCT ON (r.work_id) {_COLS} FROM fd
                      JOIN research_records rr ON rr.project_id = %(pid)s
                      JOIN records r ON r.id = rr.record_id AND r.work_id = fd.work_id
                     WHERE fd.decision = 'exclude' AND fd.reason = 'review_article'
                       AND (%(q)s = '' OR r.title ILIKE %(like)s)
                     ORDER BY r.work_id, r.id""", {"pid": pid, "q": q, "like": _like(q)}).fetchall()
            elif source == "library":
                if len(q) < 3:
                    return {"items": [], "need_query": True}
                doi = q.lower().removeprefix("https://doi.org/").removeprefix("doi:").strip()
                where = ("lower(r.doi) = %(doi)s" if doi.startswith("10.") else
                         "(r.title ILIKE %(like)s OR r.authors ILIKE %(like)s)")
                db.apply_tuning(conn)
                rows = conn.execute(f"""SELECT * FROM (SELECT DISTINCT ON (r.work_id) {_COLS} FROM records r
                                         WHERE r.work_id IS NOT NULL AND {where} ORDER BY r.work_id, r.id LIMIT 400) t
                                        ORDER BY t.year DESC NULLS LAST LIMIT 200""",
                                    {"doi": doi, "like": _like(q)}).fetchall()
            elif q:   # araştırmanın eserlerinde başlık araması
                db.apply_tuning(conn)
                rows = conn.execute(f"""SELECT DISTINCT ON (r.work_id) {_COLS} FROM records r
                          WHERE r.title ILIKE %s AND r.work_id IS NOT NULL
                            AND EXISTS (SELECT 1 FROM research_records rr WHERE rr.project_id = %s AND rr.record_id = r.id)
                          ORDER BY r.work_id, r.id LIMIT 400""", (_like(q), pid)).fetchall()
            else:     # konu benzerliğine göre (yoksa havuzdaki eserler)
                sim = {r["work_id"]: r["s"] for r in conn.execute("""SELECT work_id, COALESCE(fused, score) AS s
                          FROM research_similarity WHERE project_id = %s ORDER BY 2 DESC LIMIT 400""", (pid,))}
                works = list(sim) or [r["work_id"] for r in conn.execute(
                    "SELECT work_id FROM research_pool WHERE project_id = %s AND state = 'in' ORDER BY work_id LIMIT 400", (pid,))]
                rows = conn.execute(f"""SELECT DISTINCT ON (r.work_id) {_COLS} FROM records r WHERE r.work_id = ANY(%s)
                                        ORDER BY r.work_id, r.id""", (works,)).fetchall()
            if source == "research" and not sim and rows:
                sim = {r["work_id"]: r["s"] for r in conn.execute("""SELECT work_id, COALESCE(fused, score) AS s
                          FROM research_similarity WHERE project_id = %s AND work_id = ANY(%s)""",
                                                                  (pid, [r["work_id"] for r in rows]))}
        items = [dict(r) | ({"sim": sim[r["work_id"]]} if r["work_id"] in sim else {}) for r in rows if r["work_id"] not in have]
        if sim:
            items.sort(key=lambda x: -(x.get("sim") or -1))
        return {"items": items[:LIMIT], "more": len(items) > LIMIT}
    return _db_call(run)


class AddIn(BaseModel):
    record_ids: list[int] = Field(..., min_length=1, max_length=500)
    role: str = Field("background", pattern="^(" + "|".join(USER_ROLES) + ")$")
    origin: str = Field("research", pattern="^(" + "|".join(SOURCES) + ")$")


@router.post("/api/research/{pid}/refpool")
def refpool_add(pid: int, body: AddIn):
    """Kaynak ekler (eser başına bir kez; havuzda zaten olan eser atlanır)."""
    def run():
        with db.connect() as conn:
            conn.execute("SELECT 1 FROM research_projects WHERE id = %s FOR UPDATE", (pid,))
            _accessible(conn, pid)
            inc, refs = _pool(conn, pid)
            have = {x["work_id"] for x in inc + refs}
            added = []
            for r in conn.execute("""SELECT DISTINCT ON (work_id) id, work_id FROM records
                                      WHERE id = ANY(%s) AND work_id IS NOT NULL ORDER BY work_id, id""", (body.record_ids,)):
                if r["work_id"] in have:
                    continue
                have.add(r["work_id"])
                added.append(r["id"])
            if added:
                with conn.cursor() as cur:
                    cur.executemany("""INSERT INTO research_refs (project_id, record_id, role, origin) VALUES (%s, %s, %s, %s)
                                       ON CONFLICT DO NOTHING""", [(pid, rid, body.role, body.origin) for rid in added])
                _event(conn, pid, STEP, "ref_add", {"n": len(added), "role": body.role, "origin": body.origin})
            return {"added": len(added), "skipped": len(body.record_ids) - len(added)}
    return _db_call(run)


class RefIn(BaseModel):
    role: str | None = Field(None, pattern="^(" + "|".join(USER_ROLES) + ")$")
    note: str | None = Field(None, max_length=1000)


def _ref_row(conn, pid: int, work_id: int):
    return conn.execute("""SELECT x.record_id FROM research_refs x JOIN records r ON r.id = x.record_id
                            WHERE x.project_id = %s AND r.work_id = %s""", (pid, work_id)).fetchall()


@router.put("/api/research/{pid}/refpool/{work_id}")
def refpool_update(pid: int, work_id: int, body: RefIn):
    def run():
        with db.connect() as conn:
            _accessible(conn, pid)
            ids = [r["record_id"] for r in _ref_row(conn, pid, work_id)]
            if not ids:
                raise HTTPException(404, "Kaynak referans havuzunda değil.")
            if body.role is not None:
                conn.execute("UPDATE research_refs SET role = %s WHERE project_id = %s AND record_id = ANY(%s)", (body.role, pid, ids))
            if body.note is not None:
                conn.execute("UPDATE research_refs SET note = %s WHERE project_id = %s AND record_id = ANY(%s)",
                             (body.note.strip() or None, pid, ids))
            return {"ok": True}
    return _db_call(run)


@router.delete("/api/research/{pid}/refpool/{work_id}")
def refpool_remove(pid: int, work_id: int):
    """Eklenen kaynağı çıkarır (dahil edilen çalışmalar çıkarılamaz: s. adımındaki kararla değişir)."""
    def run():
        with db.connect() as conn:
            _accessible(conn, pid)
            ids = [r["record_id"] for r in _ref_row(conn, pid, work_id)]
            if not ids:
                raise HTTPException(404, "Kaynak referans havuzunda değil.")
            conn.execute("DELETE FROM research_refs WHERE project_id = %s AND record_id = ANY(%s)", (pid, ids))
            _event(conn, pid, STEP, "ref_remove", {"work_id": work_id})
            return {"ok": True}
    return _db_call(run)


def _ids(pid: int, role: str | None) -> list[int]:
    def run():
        with db.connect() as conn:
            inc, refs = _pool(conn, pid)
        return [x["record_id"] for x in inc + refs if not role or x["role"] == role]
    ids = _db_call(run)
    if not ids:
        raise HTTPException(404, "Referans havuzunda kaynak yok.")
    return ids


@router.get("/api/research/{pid}/refpool/export")
def refpool_export(pid: int, format: str = Query("bibtex"), role: str | None = Query(None, max_length=20)):
    """Havuzun kaynakları seçilen biçimde (Kütüphane'deki dışa aktarmayla aynı)."""
    if format not in export.FORMATS:
        raise HTTPException(422, "Bilinmeyen biçim.")
    reps = _db_call(db.export_reps, _ids(pid, role), RecordFilter(), "created", True)
    text = "".join(export.render_iter(format, db.export_chunks(reps, raw=format == "bibtex"), len(reps)))
    ext, mime, _ = export.FORMATS[format]
    name = f"referans_havuzu_{pid}_{time.strftime('%Y%m%d-%H%M')}.{ext}"
    return Response(text.encode("utf-8"), media_type=f"{mime}; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="{name}"', "X-Record-Count": str(len(reps))})


@router.get("/api/research/{pid}/refpool/bibliography")
def refpool_bibliography(pid: int, style: str = Query("apa"), format: str = Query("rtf", pattern="^(rtf|html|txt)$"),
                         role: str | None = Query(None, max_length=20)):
    """Biçimlendirilmiş kaynakça (Word için RTF, HTML ya da düz metin)."""
    if style not in bibliography.STYLES:
        raise HTTPException(422, "Bilinmeyen kaynakça biçimi.")
    rows = _db_call(db.export_works, _ids(pid, role), RecordFilter(), "created", True)
    text = bibliography.render(bibliography.build(export.summaries(rows), style), format, style)
    ext, mime = bibliography.FORMATS[format]
    data = text.encode("cp1252", errors="replace") if format == "rtf" else text.encode("utf-8")
    name = f"kaynakca_{style}_{pid}_{time.strftime('%Y%m%d-%H%M')}.{ext}"
    return Response(data, media_type=mime + ("" if format == "rtf" else "; charset=utf-8"),
                    headers={"Content-Disposition": f'attachment; filename="{name}"', "X-Record-Count": str(len(rows))})
