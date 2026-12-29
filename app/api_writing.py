"""z. Makale yazımı: 4.4.3 derleme (adım writing), 4.4.4 araştırma makalesi (adım writing_original; özgün çalışmalar).
Uçlar iki türde aynıdır; adım ve bölüm planı araştırmanın türünden gelir (writing.plan).

Kullanıcı yazımdan önce kaynak sayısını (varsayılan 50) ve kaynakça biçimini (APA 7 varsayılan) seçer; kaynaklar y.
adımının puanlarıyla seçilir (base ve "her zaman" önce, "hiç" atlanır). Yapay zekâ bölümleri tek tek yazar; her bölüm
taslaktır, kullanıcı düzenler ve onaylar; onaylanan bölümün üzerine yazılmaz. Derlemede tablolar (PRISMA akışı,
çalışmaların özellikleri, model performansı) veri çıkarımı değerlerinden kurulur. Araştırma makalesinde yöntem ve
bulgular yalnızca kullanıcının çalışma verisinden yazılır: seçilen raporlama kılavuzunun (STROBE, TRIPOD+AI, CONSORT)
maddelerine göre form ve dosyalar (CSV tablo makaleye olduğu gibi girer, metin dosyası modele bilgi olarak verilir);
bilgilerde olmayan sayılar bölümün sorunlarına yazılır. Makale Word (.docx) ya da Markdown olarak indirilir; atıflar
ilk geçişe göre yeniden numaralanır."""

from __future__ import annotations

import base64
import io
import zipfile
import json
import os
import re
import time

from fastapi import APIRouter, File, HTTPException, Query, UploadFile
from fastapi.responses import Response
from psycopg.types.json import Jsonb
from pydantic import BaseModel, Field

import ai
import api_ai
import api_dual
import api_probast
import bibliography
import checklist
import cite_check
import export
import figures
import ft_passages
import refscore
import research
import writing
from api_charms import _fields as _charms_fields
from api_charms import _values as _charms_values
from api_refpool import ROLES
from api_refscores import items as _scored_items
from api_research import _event, _load, _prisma
from api_research_ai import _step_data
from core import _db_call, _start_task, log_event, scan_jobs, task
from db import RecordFilter, db

router = APIRouter()
FACT_MAX = 6000            # bilgi bloğu başına karakter
PREVIOUS_MAX = 8000        # sonraki bölümlerin gördüğü önceki bölümler
FILES_MAX = 30             # araştırma makalesinde çalışma dosyası
FILE_BYTES = 1024 ** 2     # dosya başına (metin)
FILE_FACT_MAX = 8000       # bir dosyanın modele giden kısmı
FILE_EXT = {".csv": "table", ".tsv": "table", ".txt": "text", ".md": "text", ".png": "image", ".jpg": "image",
            ".jpeg": "image"}
IMAGE_BYTES = 5 * 1024 ** 2   # 4.4.22 şekil dosyası (PNG / JPEG; base64 olarak saklanır)


def _task():
    return next((j for j in scan_jobs.values() if j.kind == "writing" and j.state == "running"), None)


def _step(proj: dict) -> str:
    return "writing_original" if proj.get("kind") == "original" else "writing"


def _study(d: dict) -> dict:
    st = d.get("study") if isinstance(d.get("study"), dict) else {}
    g = st.get("guideline") if st.get("guideline") in writing.GUIDELINES else writing.GUIDELINE_DEFAULT
    keys = {f["key"] for f in writing.study_fields(g)}
    fields = {k: str(v)[:writing.STUDY_FIELD_MAX] for k, v in (st.get("fields") or {}).items() if k in keys and str(v).strip()}
    return {"guideline": g, "fields": fields}


def _settings(rows: dict, step: str) -> dict:
    d = _step_data(rows, step)
    style = d.get("style") if d.get("style") in bibliography.STYLES else "apa"
    out = {"refs": writing.clamp_refs(d.get("refs")) if d.get("refs") else None, "style": style,
           "ref_ids": [int(x) for x in d.get("ref_ids") or []]}
    if step == "writing_original":
        out["study"] = _study(d)
    else:
        out["checklist"] = checklist.clean(d.get("checklist"))   # 4.4.20 PRISMA 2020 kontrol listesi
    return out


def _plan(proj: dict, rows: dict) -> writing.Plan:
    st = _settings(rows, _step(proj))
    return writing.plan(proj.get("kind"), (st.get("study") or {}).get("guideline"))


def _sections(conn, pid: int) -> dict[str, dict]:
    return {r["section"]: dict(r) for r in conn.execute(
        "SELECT section, text, status, model, issues, cite_check, updated_at FROM research_writing WHERE project_id = %s",
        (pid,))}


def _files(conn, pid: int, content: bool = False) -> list[dict]:
    cols = "id, name, kind, title, section, length(content) AS chars, created_at" + (", content" if content else "")
    return [dict(r) for r in conn.execute(f"SELECT {cols} FROM research_study_files WHERE project_id = %s ORDER BY id",
                                          (pid,))]


def _selected(conn, pid: int, n: int) -> list[dict]:
    return refscore.select(_scored_items(conn, pid), n)


def _numbered(conn, ref_ids: list[int]) -> list[dict]:
    """Kaydedilmiş kaynak listesi (yazımdaki numaralar: 1..N, kayıt sırasıyla) ve özetleri."""
    if not ref_ids:
        return []
    rows = {r["id"]: dict(r) for r in conn.execute(
        """SELECT r.id, r.work_id, r.title, r.year, r.first_author, r.container, r.doi, r.type_label,
                  (SELECT y.meta->>'abstract' FROM records y WHERE y.work_id = r.work_id
                    ORDER BY length(COALESCE(y.meta->>'abstract', '')) DESC LIMIT 1) AS abstract
             FROM records r WHERE r.id = ANY(%s)""", (ref_ids,))}
    return [{**rows[rid], "record_id": rid, "n": i + 1} for i, rid in enumerate(ref_ids) if rid in rows]


def _cite_running():
    import api_cite_check
    return api_cite_check.running()


def step_ctx(conn, pid: int, rows: dict) -> dict:
    proj = _load(conn, pid)[0]
    pl, secs = _plan(proj, rows), _sections(conn, pid)
    return {"sections": len(pl.keys), "written": sum(bool((secs.get(k) or {}).get("text")) for k in pl.keys),
            "approved": sum((secs.get(k) or {}).get("status") == "approved" for k in pl.keys),
            "running": bool(_task() or _cite_running()), "settings": _settings(rows, _step(proj))}


def _open(conn, pid: int, msg: str = "Önceki adımlar tamamlanmadan düzenlenemez.") -> tuple[dict, dict, str]:
    proj, rows = _load(conn, pid)
    step = _step(proj)
    s = next(x for x in research.view(proj, rows) if x["key"] == step)
    if not s["accessible"]:
        raise HTTPException(409, msg)
    return proj, rows, step


@router.get("/api/research/{pid}/writing")
def writing_view(pid: int, refs: int | None = Query(None, ge=writing.REFS_MIN, le=writing.REFS_MAX)):
    import api_cite_check

    def run():
        with db.connect() as conn:
            p, rows = _load(conn, pid)
            step = _step(p)
            s = next(x for x in research.view(p, rows) if x["key"] == step)
            st, pl = _settings(rows, step), _plan(p, rows)
            secs = _sections(conn, pid)
            items = _scored_items(conn, pid)
            n = refs or st["refs"] or writing.REFS_DEFAULT
            sel = refscore.select(items, n)
            numbered = _numbered(conn, st["ref_ids"])
            cites = api_cite_check.view(secs)
            out = {"accessible": s["accessible"], "kind": pl.kind, "step": step, "settings": st, "pool": len(items),
                   "scored": sum(x["score"] is not None for x in items), "preview_refs": n,
                   "selected": [{k: x.get(k) for k in ("record_id", "work_id", "title", "year", "first_author", "role",
                                                       "score", "pinned")} for x in sel],
                   "refs": [{k: x.get(k) for k in ("n", "record_id", "title", "year", "first_author")} for x in numbered],
                   "sections": [{**{k: x[k] for k in ("key", "num", "title", "level")},
                                 **{k: (secs.get(x["key"]) or {}).get(k) for k in ("text", "status", "model", "issues",
                                                                                  "updated_at")},
                                 "cite": cites.get(x["key"])}
                                for x in pl.sections],
                   "styles": bibliography.STYLES}
            if pl.kind == "original":
                out["guidelines"] = {k: g["label"] for k, g in writing.GUIDELINES.items()}
                out["study_fields"] = writing.study_fields(pl.guideline)
                out["files"] = _files(conn, pid)
                out["section_titles"] = {x["key"]: f"{x['num']}. {x['title']}" for x in pl.sections
                                         if x["key"].startswith(("m_", "r_"))}
            return out
    out = _db_call(run)
    t = _task() or max((j for j in scan_jobs.values() if j.kind == "writing"), key=lambda j: j.started, default=None)
    try:
        p = api_ai.provider(task="writing")
        prov = {"name": p["name"], "model": p.get("model"), "cloud": bool(p.get("cloud")),
                "allow_data": bool(p.get("allow_data")), "ctx": ai.ctx_tokens(p)}
    except HTTPException:
        prov = None
    ct = api_cite_check.last()
    try:
        cp = api_ai.provider(task=api_cite_check.KIND)
        cprov = {"name": cp["name"], "model": cp.get("model"), "cloud": bool(cp.get("cloud")),
                 "allow_data": bool(cp.get("allow_data")), "per_s": api_ai.speed("citecheck", cp)["sec"]}
    except HTTPException:
        cprov = None
    return {**out, "task": t.snapshot() if t else None, "provider": prov,
            "estimate_s": round(api_ai.speed("writing", p)["sec"] * len(out["sections"])) if prov else None,
            "cite_task": ct.snapshot() if ct else None, "cite_provider": cprov,
            "cite_pairs": sum(len(cite_check.pairs(x.get("text") or "", len(out["settings"]["ref_ids"])))
                              for x in out["sections"])}


# --- 4.4.4 araştırma makalesi: çalışma verisi ve dosyaları -----------------------------------------------------------
class StudyIn(BaseModel):
    guideline: str = Field(..., pattern="^(" + "|".join(writing.GUIDELINES) + ")$")
    fields: dict[str, str] = Field(default_factory=dict)


def _save_data(conn, pid: int, step: str, rows: dict, data: dict) -> None:
    conn.execute("""INSERT INTO research_steps (project_id, step, state, data) VALUES (%s, %s, 'draft', %s)
                    ON CONFLICT (project_id, step) DO UPDATE SET data = EXCLUDED.data, updated_at = now()""",
                 (pid, step, Jsonb({**_step_data(rows, step), **data})))


@router.put("/api/research/{pid}/writing/study")
def writing_study(pid: int, body: StudyIn):
    """Çalışma verisi (kılavuz ve alanlar). Kılavuz değişirse bölümler değişir: onaylı bölüm varken değiştirilemez,
    eski kılavuzun taslakları silinir."""
    keys = {f["key"] for f in writing.study_fields(body.guideline)}
    bad = [k for k in body.fields if k not in keys]
    if bad:
        raise HTTPException(422, "Kılavuzda olmayan alan.")
    if any(len(v) > writing.STUDY_FIELD_MAX for v in body.fields.values()):
        raise HTTPException(422, f"Bir alan en çok {writing.STUDY_FIELD_MAX} karakter olabilir.")

    def run():
        with db.connect() as conn:
            conn.execute("SELECT 1 FROM research_projects WHERE id = %s FOR UPDATE", (pid,))
            proj, rows, step = _open(conn, pid)
            if step != "writing_original":
                raise HTTPException(409, "Çalışma verisi yalnızca araştırma makalesinde (özgün çalışma) girilir.")
            old = _settings(rows, step)["study"]["guideline"]
            if body.guideline != old:
                new_keys = set(writing.plan("original", body.guideline).keys)
                secs = _sections(conn, pid)
                gone = [k for k in secs if k not in new_keys]
                if any(secs[k]["status"] == "approved" for k in gone):
                    raise HTTPException(409, "Kılavuz değişince bazı bölümler kalkar ama onaylanmışlar; önce onaylarını "
                                             "kaldırın.")
                if gone:
                    conn.execute("DELETE FROM research_writing WHERE project_id = %s AND section = ANY(%s)", (pid, gone))
                    conn.execute("UPDATE research_study_files SET section = NULL WHERE project_id = %s AND section = ANY(%s)",
                                 (pid, gone))
            fields = {k: v.strip() for k, v in body.fields.items() if v.strip()}
            _save_data(conn, pid, step, rows, {"study": {"guideline": body.guideline, "fields": fields}})
            _event(conn, pid, step, "study_data", {"guideline": body.guideline, "fields": len(fields)})
            return {"guideline": body.guideline, "fields": fields}
    return _db_call(run)


def _decode(data: bytes) -> str:
    for enc in ("utf-8-sig", "cp1254", "latin-1"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace")


@router.post("/api/research/{pid}/writing/files")
async def writing_files_upload(pid: int, files: list[UploadFile] = File(...)):
    """Çalışma dosyaları: CSV / TSV (tablo) ya da TXT / MD (metin: istatistik çıktısı, yöntem / bulgu taslağı)."""
    up = []
    for f in files:
        name = os.path.basename(f.filename or "dosya.txt")
        ext = os.path.splitext(name)[1].lower()
        if ext not in FILE_EXT:
            raise HTTPException(422, f"Desteklenmeyen dosya: {name} (CSV, TSV, TXT, MD, PNG ya da JPEG).")
        if FILE_EXT[ext] == "image":
            data = await f.read(IMAGE_BYTES + 1)
            if len(data) > IMAGE_BYTES:
                raise HTTPException(413, f"Şekil dosyası çok büyük: {name} (en fazla 5 MB).")
            if not figures.image_kind(data):
                raise HTTPException(422, f"Şekil okunamadı: {name} (PNG ya da JPEG olmalı).")
            up.append((name, "image", base64.b64encode(data).decode("ascii")))
            continue
        data = await f.read(FILE_BYTES + 1)
        if len(data) > FILE_BYTES:
            raise HTTPException(413, f"Dosya çok büyük: {name} (en fazla 1 MB).")
        up.append((name, FILE_EXT[ext], _decode(data).replace("\x00", "")))

    def run():
        with db.connect() as conn:
            _, _, step = _open(conn, pid)
            if step != "writing_original":
                raise HTTPException(409, "Çalışma dosyaları yalnızca araştırma makalesinde (özgün çalışma) eklenir.")
            n = conn.execute("SELECT count(*) AS n FROM research_study_files WHERE project_id = %s", (pid,)).fetchone()["n"]
            if n + len(up) > FILES_MAX:
                raise HTTPException(413, f"Bir araştırmada en fazla {FILES_MAX} dosya olabilir.")
            for name, kind, text in up:
                if kind == "table" and not writing.csv_table(text, name):
                    raise HTTPException(422, f"Tablo okunamadı: {name} (başlık satırı ve en az bir satır olmalı).")
                conn.execute("""INSERT INTO research_study_files (project_id, name, kind, title, content)
                                VALUES (%s, %s, %s, %s, %s)""", (pid, name[:200], kind, os.path.splitext(name)[0][:300], text))
            _event(conn, pid, step, "study_files", {"n": len(up)})
            return {"added": len(up), "files": _files(conn, pid)}
    return _db_call(run)


class FileIn(BaseModel):
    title: str | None = Field(None, max_length=300)
    section: str | None = Field(None, max_length=40)


@router.put("/api/research/{pid}/writing/files/{fid}")
def writing_file_edit(pid: int, fid: int, body: FileIn):
    """Dosyanın başlığı (tablo başlığı) ve atandığı bölüm (boş: hiçbir bölüm)."""
    def run():
        with db.connect() as conn:
            proj, rows, _ = _open(conn, pid)
            keys = {k for k in _plan(proj, rows).keys if k.startswith(("m_", "r_"))}
            if body.section and body.section not in keys:
                raise HTTPException(422, "Bilinmeyen bölüm.")
            r = conn.execute("""UPDATE research_study_files SET title = COALESCE(%s, title), section = %s
                                 WHERE id = %s AND project_id = %s RETURNING id""",
                             (body.title.strip() if body.title else None, body.section or None, fid, pid)).fetchone()
            if not r:
                raise HTTPException(404, "Dosya bulunamadı.")
            return {"ok": True}
    return _db_call(run)


@router.delete("/api/research/{pid}/writing/files/{fid}")
def writing_file_delete(pid: int, fid: int):
    def run():
        with db.connect() as conn:
            _open(conn, pid)
            if not conn.execute("DELETE FROM research_study_files WHERE id = %s AND project_id = %s RETURNING id",
                                (fid, pid)).fetchone():
                raise HTTPException(404, "Dosya bulunamadı.")
            return {"ok": True}
    return _db_call(run)


# --- yazım ---------------------------------------------------------------------------------------------------------
class RunIn(BaseModel):
    refs: int = Field(..., ge=writing.REFS_MIN, le=writing.REFS_MAX)
    style: str = Field("apa", pattern="^(" + "|".join(bibliography.STYLES) + ")$")
    sections: list[str] | None = Field(None, max_length=60)
    overwrite: bool = False        # taslakların üzerine yaz (onaylananlara hiçbir zaman)


@router.post("/api/research/{pid}/writing/run")
def writing_run(pid: int, body: RunIn):
    """Kaynak listesini kaydeder ve bölümleri yazdırır (arka plan görevi). Kaynak listesi değişirse yazılmış bölümlerin
    numaraları eskir: o durumda bütün taslaklar yeniden yazılmalı (overwrite)."""
    p = api_ai.provider(task="writing")
    if not p.get("model"):
        raise HTTPException(409, f"“{p['name']}” sağlayıcısında model seçilmemiş (Admin > Ayarlar > Yapay zekâ).")
    if p.get("cloud") and not p.get("allow_data"):
        raise HTTPException(409, f"“{p['name']}” bulut sağlayıcısına kayıt verisi gönderme onayı verilmemiş (Admin > Ayarlar > Yapay zekâ).")
    import api_cite_check
    if _task() or api_cite_check.running():
        raise HTTPException(429, "Yazım ya da atıf denetimi sürüyor.")

    def run():
        with db.connect() as conn:
            conn.execute("SELECT 1 FROM research_projects WHERE id = %s FOR UPDATE", (pid,))
            proj, rows, step = _open(conn, pid, "Önceki adımlar tamamlanmadan makale yazılamaz.")
            pl = _plan(proj, rows)
            if [k for k in body.sections or [] if k not in pl.by_key]:
                raise HTTPException(422, "Bilinmeyen bölüm.")
            st = _settings(rows, step)
            if pl.kind == "original":
                f = st["study"]["fields"]
                files = _files(conn, pid)
                if not any(k.startswith("r_") and v for k, v in f.items()) and not any(
                        (x["section"] or "").startswith("r_") for x in files):
                    raise HTTPException(409, "Çalışma verisinde bulgu yok: Results alanlarından en az birini doldurun "
                                             "ya da bir dosyayı Results bölümüne atayın.")
            sel = [x["record_id"] for x in _selected(conn, pid, body.refs)]
            if not sel:
                raise HTTPException(409, "Referans havuzu boş.")
            secs = _sections(conn, pid)
            written = [k for k, v in secs.items() if v.get("text")]
            if st["ref_ids"] and sel != st["ref_ids"] and written:
                approved = [k for k in written if secs[k]["status"] == "approved"]
                if approved:
                    raise HTTPException(409, "Kaynak listesi değişti ama onaylanmış bölümler var; onlardaki atıf numaraları "
                                             "eskir. Önce onayları kaldırın ya da kaynak sayısını değiştirmeyin.")
                if not body.overwrite:
                    raise HTTPException(409, "Kaynak listesi değişti; yazılmış bölümlerin atıf numaraları eskir. Bütün "
                                             "taslakları yeniden yazmayı seçin.")
            _save_data(conn, pid, step, rows, {"refs": body.refs, "style": body.style, "ref_ids": sel})
            _event(conn, pid, step, "writing_run", {"refs": len(sel), "style": body.style, "model": p.get("model"),
                                                    "sections": body.sections})
            return proj
    proj = _db_call(run)
    params = {"research_id": pid, "provider": p["id"], "sections": body.sections, "overwrite": body.overwrite}
    return {"task": _start_task("writing", params, log=True,
                                detail=f"{proj['name'][:60]}: makale yazımı ({p.get('model')})")}


# --- bilgi blokları --------------------------------------------------------------------------------------------------
def _j(x, n: int = FACT_MAX) -> str:
    s = json.dumps(x, ensure_ascii=False, default=str)
    return s if len(s) <= n else s[:n] + "…"


def _protocol(rows: dict) -> dict:
    topic = _step_data(rows, "topic")
    q = research.protocol(_step_data(rows, "question"))
    return {"title": topic.get("title"), "topic": topic.get("topic"), "aim": topic.get("aim"),
            "research_question": q.get("question"), **{f"PICOTS_{k}": q.get(k) for k in research.PICOTS if q.get(k)},
            "inclusion_criteria": q.get("inclusion"), "exclusion_criteria": q.get("exclusion")}


def _facts_review(conn, pid: int, rows: dict, refs: list[dict]) -> tuple[dict[str, str], dict[str, list[dict]]]:
    """Derleme: bölümlerin bilgi blokları ve bölüm başına tablolar."""
    q = research.protocol(_step_data(rows, "question"))
    proto = {**_protocol(rows),
             "years": [q.get("year_from"), q.get("year_to")], "language": "English only",
             "publication_types_included": q.get("formats_include"), "publication_types_excluded": q.get("formats_exclude"),
             "study_designs_included": q.get("designs_include"), "study_designs_excluded": q.get("designs_exclude"),
             "preprints_excluded": q.get("exclude_preprints"), "retracted_excluded": q.get("exclude_retracted")}
    c = _prisma(conn, pid, rows)
    kw = _step_data(rows, "keywords")
    search = {"query": kw.get("query"), "search_field": kw.get("field"),
              "databases_and_records": (c.get("identified") or {}).get("databases"),
              "search_dates": "{{to be completed: date of the last search}}"}
    done = [{"step": f"{x['letter']}. {x['title']}", "settings": _j(x["data"], 500)}
            for x in research.view(_load(conn, pid)[0], rows)
            if x["key"] in ("filter", "enrich_light", "topic_screen", "dedup", "relations", "language", "topic_ai",
                            "ta_screen", "fulltext", "ft_screen") and x.get("state") == "done"]
    screening = {"pipeline": done, "ai_use": "AI suggestions (local language models) were shown as a second opinion; "
                                             "every AI decision was reviewed and confirmed by the reviewer before it "
                                             "was applied.",
                 "reviewers": api_dual.writing_text(conn, pid)   # 4.4.25 ikinci değerlendirici
                 or "{{to be completed: number of reviewers and how disagreements were resolved}}"}
    prisma = {k: c.get(k) for k in ("identified", "removed_total", "duplicates_removed", "records_screened",
                                    "screening_excluded", "sought", "not_retrieved", "assessed", "ft_excluded",
                                    "ft_reasons", "included", "automation_excluded")}
    fields = _charms_fields(rows)
    form = [f"{f['domain']}: {f['label']}" for f in fields]
    inc = [r for r in refs if r.get("role") == "included"]
    vals = _charms_values(conn, pid, [r["work_id"] for r in inc]) if inc else {}
    studies, lines = [], []
    for r in inc:
        v = {k: (x.get("value") or "") for k, x in (vals.get(r["work_id"]) or {}).items()}
        label = f"{(r.get('first_author') or 'Anon.').split(',')[0]} {r.get('year') or ''}".strip()
        studies.append({"n": r["n"], "label": label, "values": v})
        lines.append(f"[{r['n']}] {label}: " + "; ".join(f"{f['label']}: {writing.cell(v[f['key']])}"
                                                        for f in fields if (v.get(f["key"]) or "").strip()))
    reviews = [f"[{r['n']}] {r.get('title')}" for r in refs
               if r.get("role") != "included" and ("review" in (r.get("type_label") or "").lower()
                                                   or r.get("origin") == "reviews"
                                                   or "review" in (r.get("title") or "").lower())]
    facts = {"protocol": _j(proto), "search": _j(search), "screening": _j(screening), "prisma": _j(prisma),
             "extraction_form": _j({"template": _step_data(rows, "charms").get("template") or "charms", "fields": form}),
             "studies": f"{len(inc)} included studies (reference number, extracted values):\n" + "\n".join(lines)[:FACT_MAX * 3]
             if inc else "No included studies.",
             "reviews": ("Previous reviews in the reference list:\n" + "\n".join(reviews)) if reviews
             else "No previous reviews in the reference list."}
    rob_text, rob_table = api_probast.writing_facts(conn, pid, rows, refs)   # 4.4.5 ü. yanlılık riski
    facts["rob"] = rob_text[:FACT_MAX * 2] or "No risk of bias assessment data."
    keys = {f["key"] for f in fields}
    named = {"characteristics": writing.table("characteristics", studies, keys),
             "performance": writing.table("performance", studies, keys), "rob": rob_table,
             # 4.4.22 şekiller
             "fig_prisma": writing.figure("prisma", "PRISMA 2020 flow diagram of study selection", figures.prisma_data(c))}
    years = [r.get("year") for r in inc if r.get("year")]
    if years:
        named["fig_years"] = writing.figure("years", "Included studies by publication year", {"years": years})
    auc = figures.auc_rows(studies) if "discrimination" in keys else []
    if len(auc) >= 2:
        named["fig_auc"] = writing.figure("auc", "Discrimination (AUC / C-statistic) of the models in the included "
                                                 "studies, as extracted (first reported value per study)", rows=auc)
    rob_parts = api_probast.figure_parts(conn, pid, rows)
    if rob_parts:
        named["fig_rob"] = writing.figure("rob", "Summary of risk of bias and applicability judgements (percentage of "
                                                 "assessed studies)", {"parts": rob_parts})
    tables = {sec: [named[n] for n in names if named.get(n)] for sec, names in writing.REVIEW_TABLES.items()}
    pl = writing.plan("review")
    facts["figures"] = writing.figures_fact(writing.number_figures(tables, pl.keys), pl.by_key) or "No figures."
    return facts, tables


def _facts_original(conn, pid: int, rows: dict, pl: writing.Plan) -> tuple[dict[str, str], dict[str, list[dict]]]:
    """Araştırma makalesi: protokol, çalışma verisi (alanlar), bölüm başına alan + atanmış dosyalar; tablolar CSV'lerden
    (bölüm sırasıyla Table 1, 2…)."""
    st = _settings(rows, "writing_original")["study"]
    f = st["fields"]
    by_key = {x["key"]: x for x in writing.study_fields(pl.guideline)}
    files = _files(conn, pid, content=True)
    overview = {"reporting_guideline": writing.GUIDELINES[pl.guideline]["label"],
                **{by_key[k]["title"]: v if k == "overview" else writing.cell(v) for k, v in f.items() if k in by_key}}
    facts = {"protocol": _j(_protocol(rows)), "study": _j(overview, FACT_MAX),
             "key_findings": f.get("key_findings") or "", "limitations": f.get("limitations") or ""}
    tables: dict[str, list[dict]] = {}
    n_table = n_fig = 0
    for key in pl.keys:
        parts = [f[key]] if f.get(key) else []
        for x in (y for y in files if y["section"] == key):
            if x["kind"] == "image":   # 4.4.22 şekil: makaleye olduğu gibi, modele yalnızca başlığı
                n_fig += 1
                t = writing.figure("image", x["title"] or x["name"])
                t["image"] = base64.b64decode(x["content"])
                t["ext"] = "jpg" if figures.image_kind(t["image"]) == "jpeg" else "png"
                tables.setdefault(key, []).append(t)
                parts.append(f"Figure {n_fig}. {t['caption']} (inserted after this section; refer to it as Figure {n_fig})")
            elif x["kind"] == "table":
                t = writing.csv_table(x["content"], x["title"] or x["name"])
                if t:
                    n_table += 1
                    t["title"] = f"Table {n_table}. {t['title']}"
                    tables.setdefault(key, []).append(t)
                    parts.append(f"{t['title']} (inserted after this section; refer to it as Table {n_table}):\n"
                                 + x["content"][:FILE_FACT_MAX])
            else:
                parts.append(f"File “{x['title'] or x['name']}”:\n" + x["content"][:FILE_FACT_MAX])
        if parts:
            facts[f"section:{key}"] = "\n\n".join(parts)
    writing.number_figures(tables, pl.keys)
    return facts, tables


def _facts(conn, pid: int, proj: dict, rows: dict, refs: list[dict]) -> tuple[dict[str, str], dict[str, list[dict]]]:
    pl = _plan(proj, rows)
    return _facts_original(conn, pid, rows, pl) if pl.kind == "original" else _facts_review(conn, pid, rows, refs)


def _refs_full(conn, pid: int, ref_ids: list[int]) -> list[dict]:
    refs = _numbered(conn, ref_ids)
    roles = {x["work_id"]: x for x in _scored_items(conn, pid)}
    for r in refs:
        it = roles.get(r["work_id"]) or {}
        r["role"], r["origin"] = it.get("role") or "other", it.get("origin")
        r["role_label"] = ROLES.get(r["role"], r["role"])
        if r["role"] == "base":
            ft = conn.execute("""SELECT f.text FROM fulltexts f JOIN records y ON y.id = f.record_id WHERE y.work_id = %s
                                  ORDER BY length(COALESCE(f.text, '')) DESC LIMIT 1""", (r["work_id"],)).fetchone()
            r["passage"] = ft_passages.strip_references(ft["text"])[:6000] if ft and ft["text"] else None
    return refs


def _previous(pl: writing.Plan, key: str, texts: dict[str, str]) -> str:
    pref = pl.sees.get(key)
    if not pref:
        return ""
    out = [f"{pl.by_key[k]['num']}. {pl.by_key[k]['title']}\n{texts[k]}" for k in pl.keys
           if texts.get(k) and (k.startswith(tuple(p for p in pref if p.endswith("_"))) or k in pref)]
    s = "\n\n".join(out)
    return s if len(s) <= PREVIOUS_MAX else s[:PREVIOUS_MAX] + "…"


def _number_check(pl: writing.Plan, key: str, text: str, facts: dict[str, str], prev: str) -> list[str]:
    """Araştırma makalesinde yöntem / bulgu / özet bölümünde bilgilerde olmayan sayılar."""
    if pl.kind != "original" or not (key.startswith(("m_", "r_")) or key in ("abstract", "results")):
        return []
    bad = writing.unsupported_numbers(text, [v for v in facts.values() if v] + [prev])
    return [f"Çalışma verisinde olmayan sayılar (kontrol edin): {', '.join(bad[:12])}"] if bad else []


@task("writing")
def _task_writing(params, progress, cancelled, state):
    """Bölümleri plan sırasıyla yazar; onaylanan bölüm, overwrite yoksa yazılmış taslak atlanır. İdempotent
    (yazılan bölüm kaydedilir, yeniden başlayınca atlanır)."""
    pid, t0 = params["research_id"], time.time()
    p = api_ai.provider(pid=params["provider"])
    with db.connect() as conn:
        proj, rows = _load(conn, pid)
        step, pl = _step(proj), _plan(proj, rows)
        st = _settings(rows, step)
        refs = _refs_full(conn, pid, st["ref_ids"])
        facts, _tables = _facts(conn, pid, proj, rows, refs)
        secs = _sections(conn, pid)
    want = params.get("sections") or pl.order
    todo = [k for k in pl.order if k in want and (secs.get(k) or {}).get("status") != "approved"
            and (params.get("overwrite") or not (secs.get(k) or {}).get("text") or k in (params.get("sections") or []))
            and k not in state.get("done", [])]
    texts = {k: v["text"] for k, v in secs.items() if v.get("text")}
    done, errors = 0, []
    for i, key in enumerate(todo):
        if cancelled():
            break
        sec = pl.by_key[key]
        progress(f"{sec['num']}. {sec['title']}", i, len(todo))
        max_tokens = min(4096, int(sec["words"] * 2.2) + 400)
        prev = _previous(pl, key, texts)
        body_wo_refs = writing.prompt(sec, facts, "", prev)
        budget = ai.input_budget(p, max_tokens) - len(pl.system) - len(body_wo_refs) - 500
        text = writing.prompt(sec, facts, writing.ref_block(refs, max(2000, budget)), prev)
        api_ai.pace(p, progress, cancelled, i, len(todo), i == 0)
        try:
            r = api_ai.gateway.call(p, text, "writing", system=pl.system, max_tokens=max_tokens, record_data=True,
                                    temperature=0.3, keep_alive=ai.KEEP_ALIVE_TASK)
        except ai.AIError as e:
            errors.append(f"{sec['num']}. {sec['title']}: {e}")
            log_event("download_errors", "writing", f"Araştırma #{pid} {sec['title']}: {e}", {"research_id": pid}, "warn")
            if isinstance(e, ai.ConnectError):
                break
            continue
        api_ai.record_speed("writing", p, r["duration_s"], 1)
        out, issues = writing.validate(writing.clean(r["text"]), len(refs))
        if key == "abstract":
            out = writing.strip_citations(out)
        if not out:
            errors.append(f"{sec['num']}. {sec['title']}: boş yanıt")
            continue
        issues += _number_check(pl, key, out, facts, prev)
        texts[key] = out
        with db.connect() as conn:
            conn.execute("""INSERT INTO research_writing (project_id, section, text, status, model, issues)
                            VALUES (%s, %s, %s, 'draft', %s, %s)
                            ON CONFLICT (project_id, section) DO UPDATE SET text = EXCLUDED.text, status = 'draft',
                              model = EXCLUDED.model, issues = EXCLUDED.issues, updated_at = now()
                            WHERE research_writing.status <> 'approved'""",
                         (pid, key, out, p.get("model"), Jsonb(issues)))
        state.setdefault("done", []).append(key)
        done += 1
    ai.unload(p)
    msg = f"{done} / {len(todo)} bölüm yazıldı ({p.get('model')}); taslaklar onayınızı bekliyor." + (
        f" Yazılamayan: {'; '.join(errors[:3])}" if errors else "")
    with db.connect() as conn:
        _event(conn, pid, step, "writing_done", {"written": done, "todo": len(todo), "errors": len(errors)})
    return {"summary": msg, "written": done, "total": len(todo), "errors": errors,
            "duration_s": round(time.time() - t0, 1), "cancelled": cancelled()}


class SectionIn(BaseModel):
    text: str | None = Field(None, max_length=writing.SECTION_MAX)
    status: str | None = Field(None, pattern="^(draft|approved)$")


@router.put("/api/research/{pid}/writing/{key}")
def writing_section(pid: int, key: str, body: SectionIn):
    """Bölümü düzenler ya da onaylar (onay kaldırılınca taslak)."""
    def run():
        with db.connect() as conn:
            proj, rows, step = _open(conn, pid)
            if key not in _plan(proj, rows).by_key:
                raise HTTPException(404, "Bilinmeyen bölüm.")
            old = _sections(conn, pid).get(key) or {}
            text = body.text if body.text is not None else old.get("text") or ""
            status = body.status or old.get("status") or "draft"
            if status == "approved" and not text.strip():
                raise HTTPException(422, "Boş bölüm onaylanamaz.")
            issues = old.get("issues") or []
            if body.text is not None:
                text, issues = writing.validate(text, len(_settings(rows, step)["ref_ids"]))
            conn.execute("""INSERT INTO research_writing (project_id, section, text, status, model, issues)
                            VALUES (%s, %s, %s, %s, %s, %s)
                            ON CONFLICT (project_id, section) DO UPDATE SET text = EXCLUDED.text, status = EXCLUDED.status,
                              issues = EXCLUDED.issues, updated_at = now()""",
                         (pid, key, text, status, old.get("model"), Jsonb(issues)))
            _event(conn, pid, step, "writing_edit", {"section": key, "status": status, "edited": body.text is not None})
            return {"key": key, "text": text, "status": status, "issues": issues}
    return _db_call(run)


def _document(pid: int) -> tuple[str, writing.Plan, dict[str, str], dict, list[str], dict]:
    """(başlık, plan, yeniden numaralanmış metinler, bölüm başına tablolar, kaynakça satırları, durum sayıları)."""
    with db.connect() as conn:
        proj, rows = _load(conn, pid)
        step, pl = _step(proj), _plan(proj, rows)
        st = _settings(rows, step)
        secs = _sections(conn, pid)
        refs = _refs_full(conn, pid, st["ref_ids"])
        _f, tables = _facts(conn, pid, proj, rows, refs)
        title = _step_data(rows, "topic").get("title") or ("Original article" if pl.kind == "original" else "Systematic review")
    keys = pl.keys
    texts = {k: (secs.get(k) or {}).get("text") or "" for k in keys}
    # tablolardaki çalışma numaraları da sıraya girer (tablonun bulunduğu bölümün sonunda)
    tab_text = {s: "\n".join(" ".join(row) for t in ts for row in t["rows"]) for s, ts in tables.items()}
    order = writing.order({k: texts[k] + "\n" + tab_text.get(k, "") for k in keys}, keys)
    new = {k: writing.remap(texts[k], order) for k in keys}
    for ts in tables.values():
        for t in ts:
            t["rows"] = [[writing.remap(c, order) for c in row] for row in t["rows"]]
    by_n = {r["n"]: r for r in refs}
    lines = []
    for i, old in enumerate(order):
        r = by_n.get(old)
        if not r:
            continue
        w = db.export_works([r["record_id"]], RecordFilter(), "created", True)
        meta = export.summaries(w)[0] if w else {"title": r.get("title"), "year": r.get("year")}
        lines.append(writing.ref_entry(bibliography.entry(meta, st["style"], i + 1), i + 1)
                     .replace(bibliography.I0, "").replace(bibliography.I1, ""))
    counts = {"approved": sum((secs.get(k) or {}).get("status") == "approved" for k in keys),
              "written": sum(bool(texts[k]) for k in keys),
              "placeholders": sum(len(writing.PLACEHOLDER.findall(t)) for t in texts.values())}
    return title, pl, new, tables, lines, counts


def _docx(title: str, pl: writing.Plan, texts: dict[str, str], tables: dict[str, list[dict]], refs: list[str]) -> bytes:
    from docx import Document
    from docx.enum.text import WD_COLOR_INDEX
    from docx.shared import Inches, Pt

    doc = Document()
    st = doc.styles["Normal"]
    st.font.name, st.font.size = "Times New Roman", Pt(12)
    doc.add_heading(title, 0)

    def runs(par, text: str):
        for part in re.split(r"(\*\*[^*]+\*\*|\{\{[^}]*\}\})", text):
            if not part:
                continue
            if part.startswith("**") and part.endswith("**"):
                par.add_run(part[2:-2]).bold = True
            elif part.startswith("{{"):
                r = par.add_run(part)
                r.font.highlight_color = WD_COLOR_INDEX.YELLOW
            else:
                par.add_run(part)

    def add_table(header: list[str], body: list[list[str]], caption: str | None):
        if caption:
            runs(doc.add_paragraph(), f"**{caption}**")
        t = doc.add_table(rows=1, cols=len(header))
        t.style = "Table Grid"
        for i, h in enumerate(header):
            t.rows[0].cells[i].text = h
            for r in t.rows[0].cells[i].paragraphs[0].runs:
                r.bold = True
        for row in body:
            cells = t.add_row().cells
            for i, v in enumerate(row[:len(header)]):
                cells[i].text = v
        doc.add_paragraph()

    def body(text: str):
        block: list[str] = []
        for line in (text + "\n").split("\n"):
            if line.strip().startswith("|"):
                block.append(line)
                continue
            if block:
                cells = [[c.strip() for c in b.strip().strip("|").split("|")] for b in block
                         if not re.match(r"^\s*\|?\s*:?-{2,}", b)]
                if cells:
                    add_table(cells[0], cells[1:], None)
                block = []
            if line.strip():
                runs(doc.add_paragraph(), line.strip())
    for s in pl.sections:
        doc.add_heading(f"{s['num'] + '. ' if s['num'] != '0' else ''}{s['title']}", s["level"])
        body(texts.get(s["key"]) or "{{to be completed: section not written}}")
        for t in tables.get(s["key"]) or []:
            if t.get("kind") == "figure":
                png = figures.render(t)
                if png:
                    doc.add_picture(io.BytesIO(png), width=Inches(6.0))
                runs(doc.add_paragraph(), f"**{t['title']}**" + ("" if png else " {{to be completed: figure}}"))
                continue
            add_table(t["header"], t["rows"], t["title"])
    doc.add_heading("6. References", 1)
    for r in refs:
        doc.add_paragraph(r)
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


@router.get("/api/research/{pid}/writing/export")
def writing_export(pid: int, format: str = Query("docx", pattern="^(docx|md)$")):
    title, pl, texts, tables, refs, counts = _db_call(_document, pid)
    if not counts["written"]:
        raise HTTPException(409, "Henüz yazılmış bölüm yok.")
    stamp = time.strftime("%Y%m%d-%H%M")
    headers = {"X-Sections-Approved": str(counts["approved"]), "X-Placeholders": str(counts["placeholders"]),
               "X-Reference-Count": str(len(refs))}
    if format == "md":
        data = writing.markdown(title, pl, texts, tables, refs).encode("utf-8")
        return Response(data, media_type="text/markdown; charset=utf-8",
                        headers={**headers, "Content-Disposition": f'attachment; filename="makale_{pid}_{stamp}.md"'})
    data = _docx(title, pl, texts, tables, refs)
    return Response(data, media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                    headers={**headers, "Content-Disposition": f'attachment; filename="makale_{pid}_{stamp}.docx"'})


# --- 4.4.22 şekiller --------------------------------------------------------------------------------------------------
def _figures(pid: int) -> list[dict]:
    _title, pl, _texts, tables, _refs, _counts = _document(pid)
    return [t for k in pl.keys for t in tables.get(k) or [] if t.get("kind") == "figure"]


@router.get("/api/research/{pid}/writing/figures")
def writing_figures(pid: int):
    """Makalenin şekilleri (numara, başlık, bölüm); görüntü …/figures/{n}.png ile."""
    figs = _db_call(_figures, pid)
    return {"figures": [{"n": f["n"], "title": f["title"], "section": f["section"], "kind": f["fig"], "file": f["file"]}
                        for f in figs]}


@router.get("/api/research/{pid}/writing/figures.zip")
def writing_figures_zip(pid: int):
    figs = _db_call(_figures, pid)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for f in figs:
            png = figures.render(f)
            if png:
                z.writestr(f"figures/{f['file']}", png)
    return Response(buf.getvalue(), media_type="application/zip",
                    headers={"Content-Disposition": f'attachment; filename="makale_{pid}_figures.zip"'})


@router.get("/api/research/{pid}/writing/figures/{n}.png")
def writing_figure(pid: int, n: int):
    f = next((x for x in _db_call(_figures, pid) if x["n"] == n), None)
    png = figures.render(f) if f else None
    if not png:
        raise HTTPException(404, "Şekil bulunamadı.")
    return Response(png, media_type="image/jpeg" if f.get("ext") == "jpg" else "image/png")
