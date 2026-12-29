"""Kütüphane ve Literatür taramasında yapay zekâ (4.5.1; mantık library_ai.py'de).

- POST /api/multi/ai/parse: Literatür taramasında düz metin istek → form önerisi (görev search_chat; kayıt verisi
  gönderilmez). Öneri forma ancak kullanıcı uygulayınca girer.
- Kütüphane: tek eserin tam metinden özeti (kayıt ayrıntısı > Yapay zekâ; görev summary), işaretli eserlerden veri
  çıkarımı (lib_extract) ve rapor (lib_report). Hepsi tek kalıcı görev türünde ("library_ai"); aynı anda bir tane.
  Sonuçlar library_ai tablosunda (yedeğe girer; kayda yazılmaz, karar değildir), CSV / Markdown olarak indirilir.
- 4.5.2 başlık ve özet çevirisi (görev translate; aynı görev türü, kind "translate"): record_translations'a yazılır,
  özgün metnin yerine geçmez. Anlamsal arama (görev semantic): seçilen eserlerin dizini (kind "index", work_semantic),
  arama ve benzer eserler (semantic.py).
"""

from __future__ import annotations

import csv
import io
import time
from datetime import datetime

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import Response
from psycopg.types.json import Jsonb
from pydantic import BaseModel, Field

import ai
import ai_layer
import api_ai
import charms
import library_ai as L
import research
import semantic
import topic_sim
from api_charms import _Stop, _ask
from api_topic_sim import _embed_works
from core import MAX_SELECT_IDS, _db_call, _start_task, log_event, scan_jobs, settings_store, task
from db import RecordFilter, db
from textsearch import ABSTRACT, TITLE
from sources import SOURCES

router = APIRouter()
KIND = "library_ai"
TASK_OF = {"summary": "summary", "extract": "lib_extract", "report": "lib_report", "translate": "translate",
           "index": "semantic"}
NAMES = {"summary": "Tam metinden özet", "extract": "Veri çıkarımı", "report": "Rapor", "translate": "Çeviri",
         "index": "Anlamsal dizin"}
CHECK_NOTE = "Yapay zekâ çıktısıdır: kullanmadan önce kaynaklarla karşılaştırıp kontrol edin."


# --- sohbetle arama (Literatür taraması) ----------------------------------------------------------------------------
class ParseIn(BaseModel):
    text: str = Field(..., min_length=3, max_length=1500)


def _search_sources() -> list[tuple[str, str]]:
    out = []
    for src in SOURCES.values():
        if src.searchable and src.credentials_ready(settings_store.effective(src))[0]:
            out.append((src.id, src.name))
    return out


@router.post("/api/multi/ai/parse")
def search_parse(body: ParseIn):
    """Düz metin istek → {suggestion: {keywords, field, from_year, to_year, sources, tag, note, warnings}}. Yalnızca
    istek metni gönderilir (kayıt verisi yok); arama başlamaz, form değişmez."""
    p = api_ai.provider(task="search_chat")
    if not p.get("model"):
        raise HTTPException(409, f"“{p['name']}” sağlayıcısında model seçilmemiş (Admin > Ayarlar > Yapay zekâ).")
    srcs = _search_sources()
    schema = L.search_schema(research.QUERY_MAX)
    try:
        r = api_ai.gateway.call(p, f"Request: {body.text.strip()}", "search_chat",
                                system=L.search_system(srcs, datetime.now().year) + "\n" + ai_layer.answer_line(schema),
                                max_tokens=900, schema=ai_layer.provider_schema(schema), temperature=0)
    except ai.AIError as e:
        raise HTTPException(502, str(e))
    try:
        g = ai_layer.loads(r["text"])
    except ai_layer.SchemaError:
        g = None
    try:
        s = L.search_clean(g, [x for x, _ in srcs], research.QUERY_MAX)
    except L.InputError as e:
        raise HTTPException(422, str(e))
    log_event("events", "search_chat", f"Sohbetle arama önerisi: {s['keywords'][:120]}", {"model": p["model"]})
    return {"suggestion": s, "provider": p["name"], "model": p["model"], "sources": dict(srcs)}


# --- ortak: sağlayıcı, eserler, görev -------------------------------------------------------------------------------
def _embed_provider() -> dict:
    """Anlamsal aramanın gömme sağlayıcısı: Görev yönlendirme'deki "semantic" satırı, yoksa araştırmanın konu benzerliği
    (topic_ai) satırı (aynı gömme modeli; bge-m3), o da yoksa varsayılan sağlayıcı."""
    c = api_ai._cfg()
    ids = {x["id"] for x in c["providers"]}
    routed = next((c["tasks"][k] for k in ("semantic", "topic_ai") if c["tasks"].get(k) in ids), None)
    return api_ai.provider(pid=routed, task="semantic")


def _provider(kind: str) -> dict:
    p = _embed_provider() if kind == "index" else api_ai.provider(task=TASK_OF[kind])
    if not p.get("model"):
        raise HTTPException(409, f"“{p['name']}” sağlayıcısında model seçilmemiş (Admin > Ayarlar > Yapay zekâ).")
    if p.get("cloud") and not p.get("allow_data"):
        raise HTTPException(409, f"“{p['name']}” bulut sağlayıcısına kayıt verisi gönderme onayı verilmemiş "
                                 "(Admin > Ayarlar > Yapay zekâ).")
    return p


def _running():
    return next((j for j in scan_jobs.values() if j.kind == KIND and j.state == "running"), None)


def _works_of(conn, record_ids: list[int], limit: int) -> list[int]:
    """İşaretli kayıtların eserleri (işaret sırasıyla, tekrarsız)."""
    rows = {r["id"]: r["work_id"] for r in conn.execute(
        "SELECT id, work_id FROM records WHERE id = ANY(%s) AND work_id IS NOT NULL", (record_ids,))}
    out = []
    for rid in record_ids:
        w = rows.get(rid)
        if w is not None and w not in out:
            out.append(w)
    if not out:
        raise HTTPException(422, "İşaretli kayıt bulunamadı.")
    if len(out) > limit:
        raise HTTPException(422, f"En çok {limit} eser seçilebilir (işaretli: {len(out)}).")
    return out


def _work_text(conn, work_id: int) -> dict:
    """Eserin metni: kayıtlarının birleşimi (en uzun özet ve tam metin; künye en eski kayıttan)."""
    row = conn.execute("""SELECT r.id, r.title, r.authors, r.year, r.container, r.doi, r.work_id,
               (SELECT y.meta->>'abstract' FROM records y WHERE y.work_id = r.work_id
                 ORDER BY length(COALESCE(y.meta->>'abstract', '')) DESC LIMIT 1) AS abstract,
               (SELECT f.text FROM fulltexts f JOIN records y ON y.id = f.record_id WHERE y.work_id = r.work_id
                 ORDER BY length(COALESCE(f.text, '')) DESC LIMIT 1) AS fulltext,
               (SELECT array_agg(y.id ORDER BY y.id) FROM records y WHERE y.work_id = r.work_id) AS record_ids
          FROM records r WHERE r.work_id = %s ORDER BY r.id LIMIT 1""", (work_id,)).fetchone()
    if not row:
        raise LookupError(work_id)
    return dict(row)


def _start(kind: str, params: dict, detail: str) -> dict:
    p = _provider(kind)
    if _running():
        raise HTTPException(409, "Kütüphane'de bir yapay zekâ işi sürüyor; bitmesini bekleyin ya da durdurun.")
    snap = _start_task(KIND, {**params, "kind": kind, "provider": p["id"], "model": p["model"]},
                       detail=f"{NAMES[kind]}: {detail} ({p['name']} · {p['model']})", log=True)
    return {"task": snap}


def _save(conn, kind: str, title: str, works: list[dict], params: dict, result: dict, p: dict) -> int:
    rids = sorted({r for w in works for r in (w.get("record_ids") or [])})
    return conn.execute("""INSERT INTO library_ai (kind, title, work_ids, record_ids, params, result, model, provider,
                                                    prompt_version)
                           VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING id""",
                        (kind, title[:300], [w["work_id"] for w in works], rids, Jsonb(params), Jsonb(result),
                         p.get("model"), p.get("name"), L.PROMPT_VERSION)).fetchone()["id"]


def _summary_of(p: dict, x: dict, lang: str, progress, cancelled, done: int, total: int, st: dict) -> dict:
    spec = L.summary_spec(lang)
    parts = L.passages(x.get("fulltext"), L.SUMMARY_QUERIES,
                       L.budget(ai.input_budget(p, spec.item_tokens + 100), spec.full_system(), 3000))
    item = L.work_item(x, parts)
    r = _ask(p, spec, item, progress, cancelled, done, total, st)
    s = L.summary_finalize(r["results"].get(x["id"]), item["sources"])
    return {**s, "fulltext": bool(x.get("fulltext")), "duration_s": r.get("duration_s") or 0.0, "asked": r["asked"]}


def _meta(x: dict) -> dict:
    return {"work_id": x["work_id"], "record_id": x["id"], "title": x.get("title"), "year": x.get("year"),
            "doi": x.get("doi"), "fulltext": bool(x.get("fulltext"))}


# --- 4.5.2 çeviri ----------------------------------------------------------------------------------------------------
LANG = "tr"
_SRC = f"""SELECT r.id, r.work_id, {TITLE} AS title, {ABSTRACT} AS abstract, r.language FROM records r
           WHERE r.work_id = %s
           ORDER BY r.has_abstract DESC, length(r.meta->>'abstract') DESC NULLS LAST, r.id LIMIT 1"""
_HAVE = """SELECT t.*, y.work_id FROM record_translations t JOIN records y ON y.id = t.record_id
           WHERE y.work_id = %s AND t.lang = %s ORDER BY t.created_at DESC LIMIT 1"""


def _source(conn, work_id: int) -> dict | None:
    """Eserin çevrilecek metni: özeti en uzun kaydının başlığı ve özeti (düzeltmeler dahil) ve var olan çevirisi."""
    x = conn.execute(_SRC, (work_id,)).fetchone()
    if not x:
        return None
    have = conn.execute(_HAVE, (work_id, LANG)).fetchone()
    return {**dict(x), "hash": L.source_hash(x["title"], x["abstract"]), "have": dict(have) if have else None}


def _translate(p: dict, wids: list[int], progress, cancelled, t0: float) -> dict:
    """Eser başına bir istek; çevirisi güncel olan ve dili zaten Türkçe olan eser atlanır (idempotent)."""
    spec = L.translate_spec(LANG)
    total, done, made, same, flagged, failed, stop = len(wids), 0, 0, 0, 0, 0, None
    st = {"first": True}
    try:
        for w in wids:
            if cancelled():
                break
            progress("Başlık ve özetler çevriliyor", done, total)
            with db.connect() as conn:
                x = _source(conn, w)
            if not x or x["language"] == LANG or (x["have"] and x["have"]["src_hash"] == x["hash"]):
                same += 1
                done += 1
                continue
            r = _ask(p, spec, L.translate_item(x["id"], x["title"], x["abstract"]), progress, cancelled, done, total, st)
            res = L.translate_finalize(x["title"], x["abstract"], r["results"].get(x["id"]))
            if res:
                with db.connect() as conn:
                    conn.execute(
                        """INSERT INTO record_translations (record_id, lang, title, abstract, src_hash, flags, model,
                                                            provider, prompt_version)
                           VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                           ON CONFLICT (record_id, lang) DO UPDATE SET title = EXCLUDED.title, abstract = EXCLUDED.abstract,
                               src_hash = EXCLUDED.src_hash, flags = EXCLUDED.flags, model = EXCLUDED.model,
                               provider = EXCLUDED.provider, prompt_version = EXCLUDED.prompt_version, created_at = now()""",
                        (x["id"], LANG, res["title"], res["abstract"], x["hash"], res["flags"], p.get("model"),
                         p.get("name"), L.TRANSLATE_VERSION))
                made += 1
                flagged += bool(res["flags"])
                if r.get("asked"):
                    api_ai.record_speed("translate", p, r.get("duration_s") or 0.0, 1)
            else:
                failed += 1
            done += 1
    except _Stop as e:
        stop = e.args[0]
    ai.unload(p)
    if stop and not made:
        raise RuntimeError(stop)
    parts = [f"{made} eser çevrildi"]
    if same:
        parts.append(f"{same} eser atlandı (çevirisi güncel ya da zaten Türkçe)")
    if flagged:
        parts.append(f"{flagged} çeviride denetim uyarısı")
    if failed:
        parts.append(f"{failed} eserde geçerli çeviri gelmedi")
    return {"summary": "; ".join(parts) + ". Çevirileri özgün metinle karşılaştırın." + (f" {stop}" if stop else ""),
            "translated": made, "skipped": same, "flagged": flagged, "failed": failed, "done": done, "total": total,
            "duration_s": round(time.time() - t0, 1), "cancelled": cancelled()}


# --- 4.5.2 anlamsal dizin -------------------------------------------------------------------------------------------
def _index(p: dict, wids: list[int], progress, cancelled, state, t0: float) -> dict:
    done, total, stop, skipped = _embed_works(p, p["model"], wids, progress, cancelled, state,
                                              texts_of=semantic.work_texts, hash_of=semantic.text_hash,
                                              table="work_semantic", task_key="semantic")
    semantic.reset_cache()
    ai.unload(p)
    if stop and not done:
        raise RuntimeError(stop)
    msg = (f"{done} eser dizine eklendi ya da güncellendi" if total else "Seçilen eserlerin hepsi zaten dizinde (güncel)")
    if skipped:
        msg += f"; {skipped} eser vektöre çevrilemedi"
    return {"summary": msg + "." + (f" {stop}" if stop else ""), "embedded": done, "total": total, "skipped": skipped,
            "works": len(wids), "done": done, "duration_s": round(time.time() - t0, 1), "cancelled": cancelled()}


@task(KIND)
def _task_library_ai(params, progress, cancelled, state):
    """Özet / veri çıkarımı / rapor. Eser başına istekler ai_layer önbelleğinde (yeniden çalıştırma hızlıdır); sonuç
    library_ai'ye yazılır. Durdurulursa o ana kadarki sonuç "yarım" olarak saklanır (veri çıkarımı)."""
    kind, t0 = params["kind"], time.time()
    p = api_ai.provider(pid=params["provider"])
    p = {**p, "model": params.get("model") or p["model"]}
    lang = params.get("lang") if params.get("lang") in L.LANGS else "tr"
    wids = params["work_ids"]
    st, done, total, stop = {"first": True}, 0, len(wids), None
    works: list[dict] = []
    if kind == "translate":
        return _translate(p, wids, progress, cancelled, t0)
    if kind == "index":
        return _index(p, wids, progress, cancelled, state, t0)
    try:
        if kind == "summary":
            progress("Tam metin okunuyor", 0, 1)
            with db.connect() as conn:
                x = _work_text(conn, wids[0])
            progress("Özet hazırlanıyor", 0, 1)
            s = _summary_of(p, x, lang, progress, cancelled, 0, 1, st)
            if not s["answered"]:
                raise RuntimeError("Yapay zekâ geçerli bir özet döndürmedi; yeniden deneyin ya da başka model seçin.")
            res = {**_meta(x), **s, "lang": lang}
            with db.connect() as conn:
                rid = _save(conn, kind, x.get("title") or "", [x], {"lang": lang}, res, p)
            if s["asked"]:
                api_ai.record_speed("summary", p, s["duration_s"], 1)
            ai.unload(p)
            return {"summary": "Özet hazırlandı; kontrol edip kullanın.", "result_id": rid, "done": 1, "total": 1,
                    "duration_s": round(time.time() - t0, 1)}

        if kind == "extract":
            fields = params["fields"]
            out = []
            for w in wids:
                if cancelled():
                    break
                progress("Veri çıkarılıyor", done, total)
                with db.connect() as conn:
                    try:
                        x = _work_text(conn, w)
                    except LookupError:
                        done += 1
                        continue
                works.append(x)
                vals = []
                for i in range(0, len(fields), charms.FIELDS_PER_REQUEST):
                    chunk = fields[i:i + charms.FIELDS_PER_REQUEST]
                    spec = L.extract_spec(chunk, params.get("context") or "")
                    parts = L.passages(x.get("fulltext"), L.extract_queries(chunk),
                                       L.budget(ai.input_budget(p, spec.item_tokens + 100), spec.full_system(), 3000))
                    item = L.work_item(x, parts)
                    r = _ask(p, spec, item, progress, cancelled, done, total, st)
                    vals += charms.finalize(r["results"].get(x["id"]), chunk, item["sources"])
                out.append({**_meta(x), "values": vals})
                done += 1
            res = {"fields": fields, "context": params.get("context") or "", "works": out,
                   "partial": done < total}
            title = params.get("title") or f"{len(out)} eserden veri çıkarımı"
        else:  # report
            blocks, refs = [], []
            for w in wids:
                if cancelled():
                    break
                progress("Eserlerin özetleri hazırlanıyor", done, total + 1)
                with db.connect() as conn:
                    try:
                        x = _work_text(conn, w)
                    except LookupError:
                        done += 1
                        continue
                s = _summary_of(p, x, lang, progress, cancelled, done, total + 1, st)
                works.append(x)
                refs.append(x)
                blocks.append(L.study_block(len(refs), x, s))
                done += 1
            if cancelled() or not refs:
                raise _Stop(None if cancelled() else "Özet hazırlanabilen eser yok.")
            words = L.REPORT_WORDS.get(params.get("length"), L.REPORT_WORDS["medium"])
            system = L.report_system(lang, words)
            prompt = L.report_prompt(params["goal"], blocks)
            max_tokens = min(6000, int(words * 2.4) + 600)
            if len(system) + len(prompt) > ai.input_budget(p, max_tokens):
                raise _Stop("Seçilen eserlerin özetleri modelin bağlamına sığmıyor: daha az eser seçin ya da bağlamı "
                            "büyük bir model seçin.")
            progress("Rapor yazılıyor", total, total + 1)
            api_ai.pace(p, progress, cancelled, total, total + 1)
            try:
                r = api_ai.gateway.call(p, prompt, "lib_report", system=system, max_tokens=max_tokens, record_data=True,
                                        temperature=0.3, keep_alive=ai.KEEP_ALIVE_TASK)
            except ai.AIError as e:
                raise _Stop(str(e))
            try:
                rep = L.report_finalize(r["text"], refs, blocks)
            except L.InputError as e:
                raise _Stop(str(e))
            res = {**rep, "goal": params["goal"], "lang": lang, "length": params.get("length") or "medium",
                   "works": [_meta(x) for x in refs]}
            title = params.get("title") or L._txt(params["goal"], 120)
    except _Stop as e:
        stop = e.args[0]
        if kind != "extract" or not works:
            ai.unload(p)
            if stop:
                raise RuntimeError(stop)
            return {"summary": "Durduruldu.", "cancelled": True, "done": done, "total": total,
                    "duration_s": round(time.time() - t0, 1)}
        res = {"fields": params["fields"], "context": params.get("context") or "", "works": out, "partial": True}
        title = params.get("title") or f"{len(out)} eserden veri çıkarımı"
    ai.unload(p)
    with db.connect() as conn:
        rid = _save(conn, kind, title, works, {k: v for k, v in params.items() if k not in ("provider",)}, res, p)
    msg = (f"{len(res['works'])} eserden veri çıkarıldı" if kind == "extract" else f"Rapor yazıldı ({len(res['works'])} eser)")
    return {"summary": msg + (" (yarım: durduruldu)" if res.get("partial") else "") + "; kontrol edip kullanın."
                       + (f" {stop}" if stop else ""),
            "result_id": rid, "done": done, "total": total, "duration_s": round(time.time() - t0, 1),
            "cancelled": cancelled()}


# --- başlatma uçları ------------------------------------------------------------------------------------------------
class SummaryIn(BaseModel):
    record_id: int
    lang: str = Field("tr", pattern="^(tr|en)$")


@router.post("/api/library/ai/summary")
def summary_start(body: SummaryIn):
    def run():
        with db.connect() as conn:
            row = conn.execute("SELECT work_id, title FROM records WHERE id = %s", (body.record_id,)).fetchone()
        if not row or row["work_id"] is None:
            raise HTTPException(404, "Kayıt bulunamadı.")
        return row
    row = _db_call(run)
    return _start("summary", {"work_ids": [row["work_id"]], "lang": body.lang}, (row["title"] or "")[:60])


class ExtractIn(BaseModel):
    ids: list[int] = Field(..., min_length=1, max_length=5000)
    fields: list[dict] = Field(..., min_length=1, max_length=charms.FIELDS_MAX)
    context: str = Field("", max_length=1000)
    title: str | None = Field(None, max_length=200)


@router.post("/api/library/ai/extract")
def extract_start(body: ExtractIn):
    try:
        fields = L.extract_fields(body.fields)
    except L.InputError as e:
        raise HTTPException(422, str(e))

    def run():
        with db.connect() as conn:
            return _works_of(conn, body.ids, L.EXTRACT_MAX_WORKS)
    wids = _db_call(run)
    return _start("extract", {"work_ids": wids, "fields": fields, "context": body.context.strip(),
                              "title": (body.title or "").strip() or None},
                  f"{len(wids)} eser, {len(fields)} alan")


class ReportIn(BaseModel):
    ids: list[int] = Field(..., min_length=1, max_length=5000)
    goal: str = Field(..., max_length=L.GOAL_MAX)
    lang: str = Field("tr", pattern="^(tr|en)$")
    length: str = Field("medium", pattern="^(short|medium|long)$")
    title: str | None = Field(None, max_length=200)


@router.post("/api/library/ai/report")
def report_start(body: ReportIn):
    try:
        goal = L.report_goal(body.goal)
    except L.InputError as e:
        raise HTTPException(422, str(e))

    def run():
        with db.connect() as conn:
            return _works_of(conn, body.ids, L.REPORT_MAX_WORKS)
    wids = _db_call(run)
    return _start("report", {"work_ids": wids, "goal": goal, "lang": body.lang, "length": body.length,
                             "title": (body.title or "").strip() or None}, f"{len(wids)} eser")


class TranslateIn(BaseModel):
    ids: list[int] = Field(..., min_length=1, max_length=MAX_SELECT_IDS)


@router.post("/api/library/ai/translate")
def translate_start(body: TranslateIn):
    def run():
        with db.connect() as conn:
            return _works_of(conn, body.ids, L.TRANSLATE_MAX_WORKS)
    wids = _db_call(run)
    return _start("translate", {"work_ids": wids}, f"{len(wids)} eser")


@router.get("/api/library/translation")
def translation_get(record_id: int = Query(...)):
    """Kaydın eserinin Türkçe çevirisi (eserin herhangi bir kaydından çevrilmiş olabilir): {translation, stale,
    turkish}. stale: özgün başlık / özet çeviriden sonra değişmiş; turkish: eserin dili zaten Türkçe."""
    def run():
        with db.connect() as conn:
            row = conn.execute("SELECT work_id FROM records WHERE id = %s", (record_id,)).fetchone()
            if not row or row["work_id"] is None:
                raise HTTPException(404, "Kayıt bulunamadı.")
            x = _source(conn, row["work_id"])
        have = x and x["have"]
        return {"translation": {k: have[k] for k in ("record_id", "title", "abstract", "flags", "model", "provider",
                                                     "created_at")} if have else None,
                "stale": bool(have and have["src_hash"] != x["hash"]),
                "turkish": bool(x and x["language"] == LANG), "has_abstract": bool(x and (x["abstract"] or "").strip())}
    return _db_call(run)


@router.delete("/api/library/translation")
def translation_delete(record_id: int = Query(...)):
    """Eserin çevirilerini siler (özgün metin etkilenmez)."""
    def run():
        with db.connect() as conn:
            n = conn.execute("""DELETE FROM record_translations t USING records y, records r
                                WHERE y.id = t.record_id AND r.id = %s AND y.work_id = r.work_id""",
                             (record_id,)).rowcount
            conn.commit()
            return n
    n = _db_call(run)
    if not n:
        raise HTTPException(404, "Çeviri bulunamadı.")
    log_event("events", "translation_delete", f"Çeviri silindi (kayıt #{record_id})")
    return {"deleted": n}


# --- 4.5.2 anlamsal arama -------------------------------------------------------------------------------------------
class IndexIn(BaseModel):
    ids: list[int] | None = Field(None, max_length=MAX_SELECT_IDS)   # işaretliler; yoksa süzgece uyanlar
    filter: dict | None = None


@router.post("/api/library/semantic/index")
def index_start(body: IndexIn):
    """Seçilen eserleri anlamsal dizine ekler / günceller (dizinde güncel olan eser atlanır)."""
    def run():
        with db.connect() as conn:
            if body.ids:
                return _works_of(conn, body.ids, L.SEMANTIC_MAX_WORKS)
        reps = db.record_ids(RecordFilter.from_params(body.filter or {}), L.SEMANTIC_MAX_WORKS + 1)
        if not reps:
            raise HTTPException(422, "Süzgece uyan kayıt yok.")
        if len(reps) > L.SEMANTIC_MAX_WORKS:
            raise HTTPException(422, f"Dizine bir seferde en çok {L.SEMANTIC_MAX_WORKS:,} eser eklenebilir; "
                                     "süzgeci daraltın.".replace(",", "."))
        with db.connect() as conn:
            return [r["work_id"] for r in conn.execute(
                "SELECT DISTINCT work_id FROM records WHERE id = ANY(%s) AND work_id IS NOT NULL", (reps,))]
    wids = _db_call(run)
    return _start("index", {"work_ids": wids}, f"{len(wids)} eser")


def _hits(conn, ranked: list[tuple[int, float]], model: str) -> list[dict]:
    if not ranked:
        return []
    rows = {r["work_id"]: dict(r) for r in conn.execute(
        f"""SELECT DISTINCT ON (r.work_id) r.id, r.work_id, {TITLE} AS title, r.year, r.container, r.authors, r.doi,
                   w.sparse
            FROM records r LEFT JOIN work_semantic w ON w.work_id = r.work_id AND w.model = %s
            WHERE r.work_id = ANY(%s) ORDER BY r.work_id, r.has_abstract DESC, r.id""",
        (model, [w for w, _ in ranked]))}
    out = []
    for w, score in ranked:
        r = rows.get(w)
        if r:
            out.append({"record_id": r["id"], "work_id": w, "title": r["title"], "year": r["year"],
                        "container": r["container"], "authors": (r["authors"] or "")[:200], "doi": r["doi"],
                        "score": score, "sparse": bool(r["sparse"])})
    return out


def _semantic_provider() -> dict:
    p = _embed_provider()
    if not p.get("model"):
        raise HTTPException(409, f"“{p['name']}” sağlayıcısında model seçilmemiş (Admin > Ayarlar > Yapay zekâ).")
    return p


def _qvec(p: dict, text: str, record_data: bool):
    try:
        r = api_ai.gateway.embed(p, [text], "semantic", record_data=record_data)
    except ai.AIError as e:
        raise HTTPException(502, str(e))
    return topic_sim.unpack(topic_sim.pack(r["vectors"][0]))


@router.get("/api/library/semantic/state")
def semantic_state():
    """Dizindeki eser sayısı (seçili gömme modeliyle), sağlayıcı, süren dizin işi."""
    try:
        p = _embed_provider()
    except HTTPException:
        p = {}
    model = p.get("model")

    def run():
        with db.connect() as conn:
            n = conn.execute("SELECT count(*) AS n FROM work_semantic WHERE model = %s", (model,)).fetchone()["n"] \
                if model else 0
            other = conn.execute("SELECT model, count(*) AS n FROM work_semantic WHERE model IS DISTINCT FROM %s "
                                 "GROUP BY model ORDER BY n DESC LIMIT 5", (model,)).fetchall()
            return n, [dict(x) for x in other]
    n, other = _db_call(run)
    run_ = _running()
    return {"model": model, "provider": p.get("name"), "indexed": n, "other_models": other,
            "max_index": L.SEMANTIC_MAX_WORKS, "task": run_.snapshot() if run_ else None}


@router.get("/api/library/semantic")
def semantic_search(q: str = Query(..., max_length=1000), limit: int = Query(50, ge=1, le=200)):
    """Arama metnine anlam bakımından en yakın dizindeki eserler (puan: kosinüs benzerliği). Sağlayıcıya yalnızca arama
    metni gider."""
    try:
        text = L.semantic_query(q)
    except L.InputError as e:
        raise HTTPException(422, str(e))
    p = _semantic_provider()
    qv = _qvec(p, text, record_data=False)

    def run():
        with db.connect() as conn:
            ids, mat = semantic.matrix(conn, p["model"])
            if ids is None:
                raise HTTPException(409, "Anlamsal dizin boş: önce eserleri dizine ekleyin (Araçlar > Anlamsal arama).")
            try:
                ranked = semantic.rank(ids, mat, qv, limit)
            except ValueError as e:
                raise HTTPException(409, str(e))
            return {"items": _hits(conn, ranked, p["model"]), "indexed": len(ids)}
    return {**_db_call(run), "model": p["model"], "provider": p["name"]}


@router.get("/api/library/semantic/similar")
def semantic_similar(record_id: int = Query(...), limit: int = Query(10, ge=1, le=50)):
    """Kaydın eserine anlam bakımından en yakın dizindeki eserler. Eser dizinde yoksa metni vektöre çevrilip dizine
    eklenir (kayıt verisi sağlayıcıya gider: bulutta onay gerekir)."""
    p = _semantic_provider()

    def load():
        with db.connect() as conn:
            row = conn.execute("SELECT work_id FROM records WHERE id = %s", (record_id,)).fetchone()
            if not row or row["work_id"] is None:
                raise HTTPException(404, "Kayıt bulunamadı.")
            w = row["work_id"]
            v = conn.execute("SELECT vec, text_hash FROM work_semantic WHERE work_id = %s AND model = %s",
                             (w, p["model"])).fetchone()
            return w, (bytes(v["vec"]) if v else None), semantic.work_texts(conn, [w]).get(w)
    w, vec, tx = _db_call(load)
    if vec is None:
        if not tx:
            raise HTTPException(422, "Eserin başlığı ve özeti yok: benzer eser aranamaz.")
        if p.get("cloud") and not p.get("allow_data"):
            raise HTTPException(409, f"“{p['name']}” bulut sağlayıcısına kayıt verisi gönderme onayı verilmemiş "
                                     "(Admin > Ayarlar > Yapay zekâ).")
        qv = _qvec(p, tx[0], record_data=True)
        vec = topic_sim.pack(list(qv))

        def save():
            with db.connect() as conn:
                conn.execute("""INSERT INTO work_semantic (work_id, model, text_hash, sparse, vec) VALUES (%s, %s, %s, %s, %s)
                                ON CONFLICT (work_id, model) DO NOTHING""",
                             (w, p["model"], semantic.text_hash(tx[0]), tx[1], vec))
                conn.commit()
        _db_call(save)
    qv = topic_sim.unpack(vec)

    def run():
        with db.connect() as conn:
            ids, mat = semantic.matrix(conn, p["model"])
            try:
                ranked = semantic.rank(ids, mat, qv, limit, exclude={w})
            except ValueError as e:
                raise HTTPException(409, str(e))
            return {"items": _hits(conn, ranked, p["model"]), "indexed": 0 if ids is None else len(ids)}
    return {**_db_call(run), "model": p["model"], "provider": p["name"]}


# --- sonuçlar -------------------------------------------------------------------------------------------------------
@router.get("/api/library/ai/state")
def ai_state():
    """Süren iş, veri çıkarımı şablonları ve sınırlar (arayüz)."""
    run = _running()
    return {"task": run.snapshot() if run else None, "max_extract": L.EXTRACT_MAX_WORKS, "max_report": L.REPORT_MAX_WORKS,
            "templates": [{"key": k, "name": n, "fields": [dict(f) for f in fs]} for k, (n, fs) in charms.TEMPLATES.items()]}


@router.get("/api/library/ai/summary")
def summary_get(record_id: int = Query(...)):
    """Kaydın eserinin en son özeti (eserin herhangi bir kaydıyla yapılmış olabilir) ya da null."""
    def run():
        with db.connect() as conn:
            row = conn.execute("""SELECT a.id, a.result, a.model, a.provider, a.created_at FROM library_ai a
                                  WHERE a.kind = 'summary' AND a.record_ids && (SELECT array_agg(y.id) FROM records y
                                        WHERE y.work_id = (SELECT work_id FROM records WHERE id = %s))
                                  ORDER BY a.created_at DESC LIMIT 1""", (record_id,)).fetchone()
            return dict(row) if row else None
    return {"summary": _db_call(run)}


@router.get("/api/library/ai/results")
def results_list(kind: str | None = Query(None, pattern="^(summary|extract|report)$"), limit: int = Query(100, ge=1, le=500)):
    def run():
        with db.connect() as conn:
            return [dict(r) for r in conn.execute(
                """SELECT id, kind, title, cardinality(work_ids) AS works, model, provider, created_at,
                          COALESCE((result->>'partial')::boolean, false) AS partial
                   FROM library_ai WHERE %s::text IS NULL OR kind = %s ORDER BY created_at DESC LIMIT %s""",
                (kind, kind, limit))]
    return {"items": _db_call(run)}


def _one(rid: int) -> dict:
    def run():
        with db.connect() as conn:
            row = conn.execute("SELECT * FROM library_ai WHERE id = %s", (rid,)).fetchone()
            return dict(row) if row else None
    row = _db_call(run)
    if not row:
        raise HTTPException(404, "Sonuç bulunamadı.")
    return row


@router.get("/api/library/ai/results/{rid}/csv")
def result_csv(rid: int):
    row = _one(rid)
    if row["kind"] != "extract":
        raise HTTPException(422, "CSV yalnızca veri çıkarımında.")
    head, rows = L.extract_rows(row["result"])
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(head)
    w.writerows(rows)
    w.writerow([])
    w.writerow([CHECK_NOTE])
    return Response("﻿" + buf.getvalue(), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="kasghar_veri_cikarimi_{rid}.csv"'})


@router.get("/api/library/ai/results/{rid}/md")
def result_md(rid: int):
    row = _one(rid)
    r = row["result"]
    if row["kind"] == "report":
        text = L.report_markdown(row["title"], r, CHECK_NOTE + f" ({row['model']}, {row['created_at']:%Y-%m-%d})")
    elif row["kind"] == "summary":
        text = f"# {r.get('title') or ''}\n\n" + (f"{r['one_line']}\n\n" if r.get("one_line") else "") + "\n".join(
            f"## {s['label']}\n\n{s['text']}\n\n> {s['quote']}\n" for s in r.get("sections") or [] if s.get("text")) \
            + f"\n---\n{CHECK_NOTE} ({row['model']}, {row['created_at']:%Y-%m-%d})\n"
    else:
        raise HTTPException(422, "Markdown yalnızca özet ve raporda.")
    return Response(text, media_type="text/markdown; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="kasghar_{row["kind"]}_{rid}.md"'})


@router.get("/api/library/ai/results/{rid}")
def result_get(rid: int):
    return _one(rid)


@router.delete("/api/library/ai/results/{rid}")
def result_delete(rid: int):
    def run():
        with db.connect() as conn:
            n = conn.execute("DELETE FROM library_ai WHERE id = %s", (rid,)).rowcount
            conn.commit()
            return n
    if not _db_call(run):
        raise HTTPException(404, "Sonuç bulunamadı.")
    log_event("events", "library_ai_delete", f"Yapay zekâ sonucu silindi: #{rid}")
    return {"deleted": rid}
