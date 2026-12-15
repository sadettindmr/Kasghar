"""4.4.3 z. Makale yazımı (derleme). Kullanıcı yazımdan önce kaynak sayısını (varsayılan 50) ve kaynakça biçimini (APA 7
varsayılan) seçer; kaynaklar y. adımının puanlarıyla seçilir (base ve "her zaman" önce, "hiç" atlanır). Yapay zekâ
bölümleri tek tek yazar (writing modülü); her bölüm taslaktır, kullanıcı düzenler ve onaylar. Onaylanan bölümün üzerine
yazılmaz. Tablolar (PRISMA akışı, çalışmaların özellikleri, model performansı) veri çıkarımı değerlerinden kodla
kurulur. Makale Word (.docx) ya da Markdown olarak indirilir; atıflar ilk geçişe göre yeniden numaralanır."""

from __future__ import annotations

import io
import json
import re
import time

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import Response
from psycopg.types.json import Jsonb
from pydantic import BaseModel, Field

import ai
import api_ai
import bibliography
import export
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
STEP = "writing"
FACT_MAX = 6000            # bilgi bloğu başına karakter
PREVIOUS_MAX = 8000        # sonraki bölümlerin gördüğü önceki bölümler


def _task():
    return next((j for j in scan_jobs.values() if j.kind == "writing" and j.state == "running"), None)


def _settings(rows: dict) -> dict:
    d = _step_data(rows, STEP)
    style = d.get("style") if d.get("style") in bibliography.STYLES else "apa"
    return {"refs": writing.clamp_refs(d.get("refs")) if d.get("refs") else None, "style": style,
            "ref_ids": [int(x) for x in d.get("ref_ids") or []]}


def _sections(conn, pid: int) -> dict[str, dict]:
    return {r["section"]: dict(r) for r in conn.execute(
        "SELECT section, text, status, model, issues, updated_at FROM research_writing WHERE project_id = %s", (pid,))}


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


def step_ctx(conn, pid: int, rows: dict) -> dict:
    secs = _sections(conn, pid)
    return {"sections": len(writing.KEYS), "written": sum(bool((secs.get(k) or {}).get("text")) for k in writing.KEYS),
            "approved": sum((secs.get(k) or {}).get("status") == "approved" for k in writing.KEYS),
            "running": bool(_task()), "settings": _settings(rows)}


@router.get("/api/research/{pid}/writing")
def writing_view(pid: int, refs: int | None = Query(None, ge=writing.REFS_MIN, le=writing.REFS_MAX)):
    def run():
        with db.connect() as conn:
            p, rows = _load(conn, pid)
            s = next(x for x in research.view(p, rows) if x["key"] == STEP)
            st = _settings(rows)
            secs = _sections(conn, pid)
            items = _scored_items(conn, pid)
            n = refs or st["refs"] or writing.REFS_DEFAULT
            sel = refscore.select(items, n)
            numbered = _numbered(conn, st["ref_ids"])
            return {"accessible": s["accessible"], "settings": st, "pool": len(items),
                    "scored": sum(x["score"] is not None for x in items), "preview_refs": n,
                    "selected": [{k: x.get(k) for k in ("record_id", "work_id", "title", "year", "first_author", "role",
                                                        "score", "pinned")} for x in sel],
                    "refs": [{k: x.get(k) for k in ("n", "record_id", "title", "year", "first_author")} for x in numbered],
                    "sections": [{**{k: x[k] for k in ("key", "num", "title", "level")},
                                  **{k: (secs.get(x["key"]) or {}).get(k) for k in ("text", "status", "model", "issues",
                                                                                   "updated_at")}}
                                 for x in writing.SECTIONS],
                    "styles": bibliography.STYLES}
    out = _db_call(run)
    t = _task() or max((j for j in scan_jobs.values() if j.kind == "writing"), key=lambda j: j.started, default=None)
    try:
        p = api_ai.provider(task="writing")
        prov = {"name": p["name"], "model": p.get("model"), "cloud": bool(p.get("cloud")),
                "allow_data": bool(p.get("allow_data")), "ctx": ai.ctx_tokens(p)}
    except HTTPException:
        prov = None
    return {**out, "task": t.snapshot() if t else None, "provider": prov,
            "estimate_s": round(api_ai.speed("writing", p)["sec"] * len(writing.KEYS)) if prov else None}


class RunIn(BaseModel):
    refs: int = Field(..., ge=writing.REFS_MIN, le=writing.REFS_MAX)
    style: str = Field("apa", pattern="^(" + "|".join(bibliography.STYLES) + ")$")
    sections: list[str] | None = Field(None, max_length=len(writing.KEYS))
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
    if _task():
        raise HTTPException(429, "Yazım zaten sürüyor.")
    bad = [k for k in body.sections or [] if k not in writing.BY_KEY]
    if bad:
        raise HTTPException(422, "Bilinmeyen bölüm.")

    def run():
        with db.connect() as conn:
            conn.execute("SELECT 1 FROM research_projects WHERE id = %s FOR UPDATE", (pid,))
            proj, rows = _load(conn, pid)
            s = next(x for x in research.view(proj, rows) if x["key"] == STEP)
            if not s["accessible"]:
                raise HTTPException(409, "Önceki adımlar tamamlanmadan makale yazılamaz.")
            sel = [x["record_id"] for x in _selected(conn, pid, body.refs)]
            if not sel:
                raise HTTPException(409, "Referans havuzu boş.")
            st = _settings(rows)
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
            data = {**_step_data(rows, STEP), "refs": body.refs, "style": body.style, "ref_ids": sel}
            conn.execute("""INSERT INTO research_steps (project_id, step, state, data) VALUES (%s, %s, 'draft', %s)
                            ON CONFLICT (project_id, step) DO UPDATE SET data = EXCLUDED.data, updated_at = now()""",
                         (pid, STEP, Jsonb(data)))
            _event(conn, pid, STEP, "writing_run", {"refs": len(sel), "style": body.style, "model": p.get("model"),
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


def _facts(conn, pid: int, rows: dict, refs: list[dict]) -> tuple[dict[str, str], dict]:
    """Bölümlerin bilgi blokları ve tablolar."""
    topic = _step_data(rows, "topic")
    q = research.protocol(_step_data(rows, "question"))
    proto = {"title": topic.get("title"), "topic": topic.get("topic"), "aim": topic.get("aim"),
             "review_question": q.get("question"),
             **{f"PICOTS_{k}": q.get(k) for k in research.PICOTS if q.get(k)},
             "inclusion_criteria": q.get("inclusion"), "exclusion_criteria": q.get("exclusion"),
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
                 "reviewers": "{{to be completed: number of reviewers and how disagreements were resolved}}"}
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
    keys = {f["key"] for f in fields}
    tables = {"prisma": writing.prisma_table(c), "characteristics": writing.table("characteristics", studies, keys),
              "performance": writing.table("performance", studies, keys)}
    return facts, tables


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


def _previous(key: str, texts: dict[str, str]) -> str:
    pref = writing.SEES.get(key)
    if not pref:
        return ""
    out = [f"{writing.BY_KEY[k]['num']}. {writing.BY_KEY[k]['title']}\n{texts[k]}" for k in writing.KEYS
           if texts.get(k) and (k.startswith(tuple(p for p in pref if p.endswith("_"))) or k in pref)]
    s = "\n\n".join(out)
    return s if len(s) <= PREVIOUS_MAX else s[:PREVIOUS_MAX] + "…"


@task("writing")
def _task_writing(params, progress, cancelled, state):
    """Bölümleri writing.ORDER sırasıyla yazar; onaylanan bölüm, overwrite yoksa yazılmış taslak atlanır. İdempotent
    (yazılan bölüm kaydedilir, yeniden başlayınca atlanır)."""
    pid, t0 = params["research_id"], time.time()
    p = api_ai.provider(pid=params["provider"])
    with db.connect() as conn:
        _, rows = _load(conn, pid)
        st = _settings(rows)
        refs = _refs_full(conn, pid, st["ref_ids"])
        facts, _tables = _facts(conn, pid, rows, refs)
        secs = _sections(conn, pid)
    want = params.get("sections") or writing.ORDER
    todo = [k for k in writing.ORDER if k in want and (secs.get(k) or {}).get("status") != "approved"
            and (params.get("overwrite") or not (secs.get(k) or {}).get("text") or k in (params.get("sections") or []))
            and k not in state.get("done", [])]
    texts = {k: v["text"] for k, v in secs.items() if v.get("text")}
    done, errors = 0, []
    for i, key in enumerate(todo):
        if cancelled():
            break
        sec = writing.BY_KEY[key]
        progress(f"{sec['num']}. {sec['title']}", i, len(todo))
        max_tokens = min(4096, int(sec["words"] * 2.2) + 400)
        prev = _previous(key, texts)
        body_wo_refs = writing.prompt(sec, facts, "", prev)
        budget = ai.input_budget(p, max_tokens) - len(writing.SYSTEM) - len(body_wo_refs) - 500
        text = writing.prompt(sec, facts, writing.ref_block(refs, max(2000, budget)), prev)
        api_ai.pace(p, progress, cancelled, i, len(todo), i == 0)
        try:
            r = api_ai.gateway.call(p, text, "writing", system=writing.SYSTEM, max_tokens=max_tokens, record_data=True,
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
        _event(conn, pid, STEP, "writing_done", {"written": done, "todo": len(todo), "errors": len(errors)})
    return {"summary": msg, "written": done, "total": len(todo), "errors": errors,
            "duration_s": round(time.time() - t0, 1), "cancelled": cancelled()}


class SectionIn(BaseModel):
    text: str | None = Field(None, max_length=writing.SECTION_MAX)
    status: str | None = Field(None, pattern="^(draft|approved)$")


@router.put("/api/research/{pid}/writing/{key}")
def writing_section(pid: int, key: str, body: SectionIn):
    """Bölümü düzenler ya da onaylar (onay kaldırılınca taslak)."""
    if key not in writing.BY_KEY:
        raise HTTPException(404, "Bilinmeyen bölüm.")

    def run():
        with db.connect() as conn:
            proj, rows = _load(conn, pid)
            s = next(x for x in research.view(proj, rows) if x["key"] == STEP)
            if not s["accessible"]:
                raise HTTPException(409, "Önceki adımlar tamamlanmadan düzenlenemez.")
            old = _sections(conn, pid).get(key) or {}
            text = body.text if body.text is not None else old.get("text") or ""
            status = body.status or old.get("status") or "draft"
            if status == "approved" and not text.strip():
                raise HTTPException(422, "Boş bölüm onaylanamaz.")
            issues = old.get("issues") or []
            if body.text is not None:
                text, issues = writing.validate(text, len(_settings(rows)["ref_ids"]))
            conn.execute("""INSERT INTO research_writing (project_id, section, text, status, model, issues)
                            VALUES (%s, %s, %s, %s, %s, %s)
                            ON CONFLICT (project_id, section) DO UPDATE SET text = EXCLUDED.text, status = EXCLUDED.status,
                              issues = EXCLUDED.issues, updated_at = now()""",
                         (pid, key, text, status, old.get("model"), Jsonb(issues)))
            _event(conn, pid, STEP, "writing_edit", {"section": key, "status": status, "edited": body.text is not None})
            return {"key": key, "text": text, "status": status, "issues": issues}
    return _db_call(run)


def _document(pid: int) -> tuple[str, dict[str, str], dict, list[str], dict]:
    """(başlık, yeniden numaralanmış metinler, tablolar, kaynakça satırları, durum sayıları)."""
    with db.connect() as conn:
        _, rows = _load(conn, pid)
        st = _settings(rows)
        secs = _sections(conn, pid)
        refs = _refs_full(conn, pid, st["ref_ids"])
        _f, tables = _facts(conn, pid, rows, refs)
        title = _step_data(rows, "topic").get("title") or "Systematic review"
    texts = {k: (secs.get(k) or {}).get("text") or "" for k in writing.KEYS}
    # tablolardaki çalışma numaraları da sıraya girer (tablonun bulunduğu bölümün sonunda)
    tab_text = {s: "\n".join(" ".join(row) for row in tables[name]["rows"])
                for s, name in writing.TABLES.items() if tables.get(name)}
    order = writing.order({k: texts[k] + "\n" + tab_text.get(k, "") for k in writing.KEYS})
    new = {k: writing.remap(texts[k], order) for k in writing.KEYS}
    for name, t in tables.items():
        if t:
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
    counts = {"approved": sum((secs.get(k) or {}).get("status") == "approved" for k in writing.KEYS),
              "written": sum(bool(texts[k]) for k in writing.KEYS),
              "placeholders": sum(len(writing.PLACEHOLDER.findall(t)) for t in texts.values())}
    return title, new, tables, lines, counts


def _docx(title: str, texts: dict[str, str], tables: dict, refs: list[str]) -> bytes:
    from docx import Document
    from docx.enum.text import WD_COLOR_INDEX
    from docx.shared import Pt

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
    for s in writing.SECTIONS:
        doc.add_heading(f"{s['num'] + '. ' if s['num'] != '0' else ''}{s['title']}", s["level"])
        body(texts.get(s["key"]) or "{{to be completed: section not written}}")
        name = writing.TABLES.get(s["key"])
        if name and tables.get(name):
            t = tables[name]
            add_table(t["header"], t["rows"], t["title"])
    doc.add_heading("6. References", 1)
    for r in refs:
        doc.add_paragraph(r)
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


@router.get("/api/research/{pid}/writing/export")
def writing_export(pid: int, format: str = Query("docx", pattern="^(docx|md)$")):
    title, texts, tables, refs, counts = _db_call(_document, pid)
    if not counts["written"]:
        raise HTTPException(409, "Henüz yazılmış bölüm yok.")
    stamp = time.strftime("%Y%m%d-%H%M")
    headers = {"X-Sections-Approved": str(counts["approved"]), "X-Placeholders": str(counts["placeholders"]),
               "X-Reference-Count": str(len(refs))}
    if format == "md":
        data = writing.markdown(title, texts, tables, refs).encode("utf-8")
        return Response(data, media_type="text/markdown; charset=utf-8",
                        headers={**headers, "Content-Disposition": f'attachment; filename="makale_{pid}_{stamp}.md"'})
    data = _docx(title, texts, tables, refs)
    return Response(data, media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                    headers={**headers, "Content-Disposition": f'attachment; filename="makale_{pid}_{stamp}.docx"'})
