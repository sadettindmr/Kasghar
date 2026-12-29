"""Dil tespiti: araçların karşılaştırması, süzgeç ve toplu geçerli dil kararı (4.1.11; Ön işlem > Dil tespiti).

- Karşılaştırma (POST /api/languages/compare): eser başına satır (temsilci kayıt); sütunlar kaynağın bildirdiği dil,
  fastText (dil tespitinin sonucu), MillID, Lingua (lang_detectors.py) ve dil kararının üç modelinden yapay zekâ
  olanlar (api_ai.lang_models(): Görev yönlendirme'deki dil satırının üç sütunu; MillID / Lingua da seçilebilir). Araç sonuçları lang_votes'tan (eser başına, temsilci kayıtta).
- Süzgeç: sabit şemalı JSON (lang_filter.py), SQL'i sunucu kurar; düz metin yapay zekâyla bu şemaya çevrilir
  (POST /api/languages/filter/parse; veri değiştiren istek çevrilmez).
- Hızlı modellerle tarama: kalıcı görev "lang_votes" (MillID, Lingua; fastText'in başlık / özet ayrı sonucu).
- 4.2.1 sonuç sekmeleri (set): "scanned" taranan eserler (MillID, Lingua ya da yapay zekâ sonucu olan), "included" bunlardan
  dahil olanlar (araştırmada havuzda; kütüphanede geçerli dili desteklenen), "excluded" dil kararıyla dışlananlar (araştırmada
  dil adımında havuzdan çıkan; kütüphanede geçerli dili desteklenmeyen ya da desteklenmeyen dil olarak işaretli), taranmış
  olsun olmasın. Sayılar POST /api/languages/tabs.
- Geçerli dil (POST /api/languages/decide): seçilen eserlerin bütün kayıtlarına elle dil kararı (db.set_language,
  kararın alındığı araç data.by). Araştırmadan açılınca aynı işlemde o araştırmaya m. aşaması (lang) kullanıcı kararı
  yazılır: geçerli dili desteklenmeyen (İngilizce dışı) eser havuzdan çıkar (PRISMA: "Dil uygun değil"), İngilizce olan
  havuza döner; tamamlanmış sonraki adımlar güncellenmeli olur. Altın setten eser çıkacaksa önce onay istenir. Her toplu
  işlem geri alınabilir (önceki hâl app_state lang_batch:<no>; son BATCH_KEEP işlem).
- 4.4.9 uzlaşı: eser başına araçların güven eşiğini geçen oylarından öneri dili ve kanıt sayıları (_detail: tv / ld / cs;
  düzeyler lang_filter.LEVELS), uzlaşı süzgeci (CompareIn.cons), düzey × dil dağılımı (POST /api/languages/consensus),
  "Öneri dilini kaydet" (source = consensus), önizleme (dry_run) ve karar geçmişi (son LOG_KEEP işlem; geri alma
  yalnızca son BATCH_KEEP işlemde)."""

from __future__ import annotations

import json
import time
import uuid
from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, HTTPException
from psycopg.types.json import Jsonb
from pydantic import BaseModel, Field

import ai
import ai_judge
import ai_layer
import api_ai
import gold
import lang
import lang_detectors
import lang_filter
import research
from api_ai_judge import LANG_CAND, NOT_EXCLUDED, SCAN_KEY, _lang_cached
from core import _db_call, _start_task, log_event, scan_jobs, task
from db import db

router = APIRouter()
MAX_DECIDE = 50_000     # bir toplu işlemde en çok eser
BATCH_KEEP = 10         # geri alınabilen son toplu işlem (önceki hâlin kopyası)
LOG_KEEP = 100          # karar geçmişinde listelenen son işlem
VOTE_DETECTORS = ("fasttext", "millid", "lingua")   # toplu taramada çalışan araçlar (fastText: başlık / özet ayrı)

# liste türleri (kayıt düzeyi koşul; satırlar eser başına): a = dil tespiti sonucu, r = kayıt
KINDS = {
    "pending": LANG_CAND.format(r="r.id"),   # karar bekleyen: kaynakta dili yok, elle seçilmemiş, dışlanmamış
    # 4.4.10 araştırmanın m. adımındaki panel: kaynakta dili olmayan, dışlanmamış eserler (kararı verilenler dahil)
    # (eser düzeyinde: eserin hiçbir kaydında kaynak dili yok; dili kaynaktan bilinen eserler m'de kendiliğinden karara bağlanır)
    "nosrc": db.WORK_NO_SRC_LANG.format(w="r.work_id") + " AND " + NOT_EXCLUDED.format(r="r.id"),
    **db.LANG_LISTS,
    "all": "TRUE",
}


def _columns() -> list[dict]:
    """Karşılaştırma sütunları: kaynak, yerleşik araçlar, yapay zekâ modelleri (Model 1–3)."""
    cols = [{"key": "source", "name": "Kaynaktan gelen", "kind": "none", "available": True}]
    models = api_ai.lang_models()
    slot = {m["id"]: m["slot"] for m in models if m.get("builtin")}
    for d in lang_detectors.DETECTORS.values():   # yerleşik model dil satırında seçildiyse etiketi "Model n"
        cols.append({**d.info(), "label": f"Model {slot[d.key]}" if d.key in slot else d.name})
    for p in models:
        if not p.get("builtin"):
            cols.append({"key": f"ai:{p['model']}", "name": p["model"], "label": f"Model {p['slot']}", "kind": "claim",
                         "available": True, "provider": p["id"], "cloud": bool(p.get("cloud"))})
    return cols


SCANNED = ("r.work_id IN (SELECT sx.work_id FROM lang_votes sv JOIN records sx ON sx.id = sv.record_id "
           "WHERE sv.detector <> 'fasttext')")
SETS = ("scanned", "included", "excluded")


def _set_cond(set_: str, research_id: int | None) -> tuple[str, list]:
    """Sonuç sekmesinin koşulu (kayıt r, dil sonucu a üzerinde)."""
    if set_ not in SETS:
        raise HTTPException(422, "Bilinmeyen sekme.")
    if research_id:
        if set_ == "scanned":
            return SCANNED, []
        if set_ == "included":
            return (SCANNED + " AND r.work_id IN (SELECT pi.work_id FROM research_pool pi WHERE pi.project_id = %s "
                    "AND pi.state = 'in')"), [research_id]
        return ("r.work_id IN (SELECT po.work_id FROM research_pool po WHERE po.project_id = %s AND po.state = 'out' "
                "AND po.stage = 'lang')"), [research_id]
    out = ("(EXISTS (SELECT 1 FROM record_annotations lx WHERE lx.record_id = r.id AND lx.kind = 'lang_excluded') "
           "OR (NULLIF(r.language, 'und') IS NOT NULL AND NOT r.language = ANY(%s)))")
    sup = list(research.SUPPORTED_LANGS)
    if set_ == "scanned":
        return SCANNED, []
    if set_ == "included":
        return SCANNED + f" AND NOT {out}", [sup]
    return out, [sup]


def _base(kind: str, q: str | None, research_id: int | None, works_of: list[int] | None = None, set_: str | None = None,
          batch: str | None = None) -> tuple[str, list]:
    """Eser başına temsilci satır (b): eserin listeye uyan kayıtlarından özeti olan, en küçük numaralı. works_of: yalnızca
    bu kayıtların eserleri; set_: sonuç sekmesi (SETS). Araştırmada eserin havuz durumu (pool_state) da gelir."""
    params: list = []
    if kind in KINDS:
        cond = KINDS[kind]
    else:
        raise HTTPException(422, "Bilinmeyen liste.")
    if research_id:   # araştırmanın havuzu; dil kararıyla çıkanlar da görünür
        cond += (" AND r.work_id IN (SELECT pl.work_id FROM research_pool pl WHERE pl.project_id = %s "
                 "AND (pl.state = 'in' OR pl.stage = 'lang'))")
        params.append(research_id)
    if set_:
        sc, sp = _set_cond(set_, research_id)
        cond += " AND " + sc
        params += sp
    if q:
        cond += " AND r.title ILIKE %s"
        params.append(f"%{q}%")
    if works_of is not None:
        cond += " AND r.work_id IN (SELECT wx.work_id FROM records wx WHERE wx.id = ANY(%s))"
        params.append(works_of)
    if batch:   # karar geçmişinde "Eserleri göster": bu toplu işlemle dili kaydedilen (ve hâlâ öyle olan) eserler
        cond += " AND a.label = 'manual' AND a.data->>'batch' = %s"
        params.append(batch)
    pool = ("(SELECT ps.state FROM research_pool ps WHERE ps.project_id = %s AND ps.work_id = r.work_id)"
            if research_id else "NULL::text")
    return (f"""SELECT DISTINCT ON (r.work_id) r.work_id, r.id AS rid, r.title, r.year, r.source, r.language,
                       r.has_abstract, a.label AS status, COALESCE(a.data->>'auto_value', a.value) AS ft_v,
                       (a.data->>'confidence')::float AS ft_c, a.data->'mixed' AS mixed, a.data->>'by' AS decided_by,
                       a.data->>'title' AS ft_t, a.data->>'batch' AS batch, {pool} AS pool_state
                FROM records r JOIN record_annotations a ON a.record_id = r.id AND a.kind = 'lang'
                WHERE {cond} ORDER BY r.work_id, r.has_abstract DESC, r.id""",
            ([research_id] if research_id else []) + params)


def _detail(base_sql: str, base_params: list, dets: list[str], thr: float = lang_filter.THRESHOLD) -> tuple[str, list, dict]:
    """b + araç sonuçları (eser başına, araç başına en yeni) + kaynağın bildirdiği diller + uzlaşı (4.4.9). Dönüş: (SQL,
    parametreler, süzgeç sütunları {araç: (dil, olasılık)}).

    Uzlaşı (thr = güven eşiği; doğrulanmış sayı, SQL'e sayı olarak girer): tv = araç başına oy (bütün, başlık, özet;
    yapay zekânın başlık / özet güveni modelin tek beyanı, fastText'in başlık dili yalnızca güçlüyse yazıldığı için
    eşiği geçmiş sayılır), ld = öneri dili (eşiği geçen en çok oy; eşitlikte toplam oy, güven toplamı, kod), cs = sayılar:
    c_tools (sonucu olan araç), c_agree (öneri dilini güvenle diyen), c_conf (güvenle başka dil diyen), c_tok / c_tbad
    (başlık), c_aok / c_abad (özet), c_split (başlığa ve özete güvenle farklı dil diyen araç)."""
    th = f"{float(thr):.4f}"
    vote_dets = [d for d in dets if d != "source"]
    piv = [d for d in vote_dets if d != "fasttext"]   # fastText'in sonucu dil tespitinden (b.ft_v)
    vcols = ", ".join(f"max(value) FILTER (WHERE detector = %s) AS v{i}, max(confidence) FILTER (WHERE detector = %s) AS c{i}"
                      for i in range(len(piv)))
    sql = f"""WITH b AS ({base_sql}),
        v AS (SELECT DISTINCT ON (x.work_id, lv.detector) x.work_id, lv.detector, lv.value, lv.confidence, lv.title,
                     lv.title_p, lv.abstract, lv.abstract_p, lv.data->>'rationale' AS why
              FROM lang_votes lv JOIN records x ON x.id = lv.record_id
              WHERE x.work_id IN (SELECT work_id FROM b) AND lv.detector = ANY(%s)
                AND (lv.detector NOT LIKE 'ai:%%' OR lv.version = %s)
              ORDER BY x.work_id, lv.detector, lv.created_at DESC),
        p AS (SELECT work_id{', ' + vcols if vcols else ''},
                     jsonb_object_agg(detector, jsonb_build_object('v', value, 'c', confidence, 't', title, 'tp', title_p,
                                                                   'a', abstract, 'ap', abstract_p, 'why', why)) AS votes
              FROM v GROUP BY work_id),
        s AS (SELECT x.work_id, array_agg(DISTINCT ya.data->>'declared') FILTER (WHERE NULLIF(ya.data->>'declared', '') IS NOT NULL) AS src
              FROM records x JOIN record_annotations ya ON ya.record_id = x.id AND ya.kind = 'lang'
              WHERE x.work_id IN (SELECT work_id FROM b) GROUP BY x.work_id),
        tv AS (SELECT work_id, detector AS det, value AS val, confidence AS conf, title AS t,
                      COALESCE(title_p, CASE WHEN detector LIKE 'ai:%%' THEN confidence END) AS tc, abstract AS a,
                      COALESCE(abstract_p, CASE WHEN detector LIKE 'ai:%%' THEN confidence END) AS ac
               FROM v WHERE detector <> 'fasttext'
               UNION ALL
               SELECT b.work_id, 'fasttext', b.ft_v, b.ft_c, COALESCE(fv.title, b.ft_t),
                      COALESCE(fv.title_p, CASE WHEN b.ft_t IS NOT NULL THEN 1.0 END), fv.abstract, fv.abstract_p
               FROM b LEFT JOIN v fv ON fv.work_id = b.work_id AND fv.detector = 'fasttext' WHERE b.ft_v IS NOT NULL),
        ld AS (SELECT DISTINCT ON (work_id) work_id, val AS lang FROM tv WHERE val IS NOT NULL AND val <> 'und'
               GROUP BY work_id, val
               ORDER BY work_id, count(*) FILTER (WHERE conf >= {th}) DESC, count(*) DESC, sum(COALESCE(conf, 0)) DESC, val),
        cs AS (SELECT tv.work_id, ld.lang AS c_lang,
                      count(*) FILTER (WHERE tv.val IS NOT NULL AND tv.val <> 'und') AS c_tools,
                      count(*) FILTER (WHERE tv.val = ld.lang AND tv.conf >= {th}) AS c_agree,
                      count(*) FILTER (WHERE tv.val <> ld.lang AND tv.val <> 'und' AND tv.conf >= {th}) AS c_conf,
                      count(*) FILTER (WHERE tv.t = ld.lang AND tv.tc >= {th}) AS c_tok,
                      count(*) FILTER (WHERE tv.t <> ld.lang AND tv.t <> 'und' AND tv.tc >= {th}) AS c_tbad,
                      count(*) FILTER (WHERE tv.a = ld.lang AND tv.ac >= {th}) AS c_aok,
                      count(*) FILTER (WHERE tv.a <> ld.lang AND tv.a <> 'und' AND tv.ac >= {th}) AS c_abad,
                      count(*) FILTER (WHERE tv.t <> tv.a AND tv.t <> 'und' AND tv.a <> 'und' AND tv.tc >= {th}
                                       AND tv.ac >= {th}) AS c_split
               FROM tv LEFT JOIN ld USING (work_id) GROUP BY tv.work_id, ld.lang)
        SELECT b.*, s.src, s.src[1] AS src_v, p.votes{''.join(f', p.v{i}, p.c{i}' for i in range(len(piv)))},
               cs.c_lang, COALESCE(cs.c_tools, 0) AS c_tools, COALESCE(cs.c_agree, 0) AS c_agree,
               COALESCE(cs.c_conf, 0) AS c_conf, COALESCE(cs.c_tok, 0) AS c_tok, COALESCE(cs.c_tbad, 0) AS c_tbad,
               COALESCE(cs.c_aok, 0) AS c_aok, COALESCE(cs.c_abad, 0) AS c_abad, COALESCE(cs.c_split, 0) AS c_split
        FROM b LEFT JOIN p USING (work_id) LEFT JOIN s USING (work_id) LEFT JOIN cs USING (work_id)"""
    params = list(base_params) + [vote_dets, ai_judge.prompt_version("lang")] + [x for d in piv for x in (d, d)]
    cols = {"source": ("z.src_v", None), "fasttext": ("z.ft_v", "z.ft_c"),
            **{d: (f"z.v{i}", f"z.c{i}") for i, d in enumerate(piv)}}
    return sql, params, {d: cols[d] for d in dets if d in cols}


class CompareIn(BaseModel):
    kind: str = Field("pending", max_length=20)
    q: str | None = Field(None, max_length=200)
    filter: dict[str, Any] | None = None
    research_id: int | None = None
    set: str | None = Field(None, max_length=20)           # sonuç sekmesi (SETS); yoksa listenin bütün eserleri
    cons: dict[str, Any] | None = None                     # 4.4.9 uzlaşı süzgeci (lang_filter.cons_clean)
    threshold: float | None = None                         # uzlaşıda güven eşiği (0,3–0,99; yüzde de olur)
    sort: str = Field("id", max_length=10)                 # id | strong (güçlü uzlaşı önce) | weak (zayıf önce)
    batch: str | None = Field(None, max_length=20)         # karar geçmişindeki toplu işlemin eserleri
    page: int = Field(1, ge=1)
    page_size: int = Field(50, ge=1, le=200)


def _prepare(body) -> tuple[list[dict], dict, str, list]:
    cols = _columns()
    keys = [c["key"] for c in cols]
    try:
        f = lang_filter.clean(body.filter, keys)
        body.cons = lang_filter.cons_clean(body.cons, len([k for k in keys if k != "source"]))
        body.threshold = lang_filter.threshold(body.threshold)
    except lang_filter.FilterError as e:
        raise HTTPException(422, str(e))
    if body.sort not in lang_filter.CONS_SORT:
        raise HTTPException(422, "Bilinmeyen sıralama.")
    base, bp = _base(body.kind, (body.q or "").strip() or None, body.research_id, set_=body.set or None,
                     batch=body.batch or None)
    return cols, f, base, bp


def _where(body, f: dict, cmap: dict, skip: tuple = ()) -> tuple[str, list]:
    """Gelişmiş süzgeç (koşullar) + uzlaşı süzgeci, z üzerinde."""
    cond, cp = lang_filter.compile(f, cmap, "z.has_abstract", "z.status = 'manual'")
    cc, ccp = lang_filter.cons_compile(body.cons or {}, "z", skip)
    return f"({cond}) AND ({cc})", cp + ccp


LEVEL_RANK = "array_position(ARRAY['strong','majority','single','conflict','none'], {lv})"


def _cells(r: dict, keys: list[str]) -> dict:
    votes = r.get("votes") or {}
    out = {"source": {"v": r.get("src_v"), "list": r.get("src") or []},
           "fasttext": {**(votes.get("fasttext") or {}), "v": r.get("ft_v"), "c": r.get("ft_c")}}
    for k in keys:
        if k not in out and k in votes:
            out[k] = votes[k]
    return out


def _row(r: dict, keys: list[str]) -> dict:
    return {"rid": r["rid"], "work_id": r["work_id"], "title": r["title"], "year": r["year"], "source": r["source"],
            "has_abstract": r["has_abstract"], "status": r["status"], "language": r["language"], "mixed": r.get("mixed"),
            "decided_by": r.get("decided_by"), "batch": r.get("batch"), "pool_state": r.get("pool_state"),
            "cells": _cells(r, keys),
            "cons": {"lang": r.get("c_lang"), "level": r.get("c_level"), "agree": r.get("c_agree", 0), "conflict": r.get("c_conf", 0),
                     "tools": r.get("c_tools", 0), "tok": r.get("c_tok", 0), "tbad": r.get("c_tbad", 0),
                     "aok": r.get("c_aok", 0), "abad": r.get("c_abad", 0), "split": r.get("c_split", 0)}}


@router.post("/api/languages/compare")
def compare(body: CompareIn):
    """Eser başına araç sonuçları; süzgeç verilirse yalnızca uyanlar (sayı süzgeçle)."""
    cols, f, base, bp = _prepare(body)
    keys = [c["key"] for c in cols]

    lv = lang_filter.level_sql("z")

    def run():
        with db.connect() as conn:
            db.apply_tuning(conn)
            off = (body.page - 1) * body.page_size
            if not f["conditions"] and not body.cons and body.sort == "id":
                # süzgeç yok: sayı ve sayfa temsilcilerden, ayrıntı yalnızca sayfanın eserlerine
                total = conn.execute(f"SELECT count(*) AS n FROM ({base}) b", bp).fetchone()["n"]
                sql, ps, _ = _detail(base + " LIMIT %s OFFSET %s", bp + [body.page_size, off], keys, body.threshold)
                rows = conn.execute(f"SELECT z.*, {lv} AS c_level FROM ({sql}) z ORDER BY z.work_id", ps).fetchall()
            else:
                sql, ps, cmap = _detail(base, bp, keys, body.threshold)
                cond, cp = _where(body, f, cmap)
                rank = LEVEL_RANK.format(lv=lv)
                order = {"id": "z.work_id", "strong": f"{rank}, z.c_agree DESC, z.work_id",
                         "weak": f"{rank} DESC, z.c_agree, z.work_id"}[body.sort]
                # sayı ve sayfa tek sorguda (ayrıntı sorgusu ağır: iki kez çalıştırmak süreyi ikiye katlıyordu)
                rows = conn.execute(f"SELECT z.*, {lv} AS c_level, count(*) OVER () AS total_n FROM ({sql}) z WHERE {cond} "
                                    f"ORDER BY {order} LIMIT %s OFFSET %s", ps + cp + [body.page_size, off]).fetchall()
                total = rows[0]["total_n"] if rows else (
                    conn.execute(f"SELECT count(*) AS n FROM ({sql}) z WHERE {cond}", ps + cp).fetchone()["n"] if off else 0)
            return total, rows
    total, rows = _db_call(run)
    return {"total": total, "columns": cols, "filter": f, "cons": body.cons, "threshold": body.threshold,
            "supported": list(research.SUPPORTED_LANGS), "items": [_row(dict(r), keys) for r in rows]}


@router.post("/api/languages/consensus")
def consensus(body: CompareIn):
    """Uzlaşı düzeyi × öneri dili dağılımı (eser sayısı): sekmenin, aramanın, gelişmiş süzgecin ve uzlaşı süzgecinin
    düzey ve dil dışındaki alanlarıyla. Arayüzde düzey kartları ve dil çipleri. Dil sayımlarının imzalı önbelleğinde."""
    cols, f, base, bp = _prepare(body)
    keys = [c["key"] for c in cols]
    lv = lang_filter.level_sql("z")
    sig = json.dumps(body.model_dump(exclude={"page", "page_size", "sort"}), sort_keys=True, default=str)

    def run():
        with db.connect() as conn:
            db.apply_tuning(conn)

            def count():
                sql, ps, cmap = _detail(base, bp, keys, body.threshold)
                cond, cp = _where(body, f, cmap, skip=("level", "lang"))
                return [(r["lv"], r["lang"], r["n"]) for r in conn.execute(
                    f"SELECT {lv} AS lv, z.c_lang AS lang, count(*) AS n FROM ({sql}) z WHERE {cond} GROUP BY 1, 2",
                    ps + cp)]
            return _lang_cached(conn, ("cons", body.research_id, sig), count)
    grid = _db_call(run)
    levels = {k: 0 for k in lang_filter.LEVELS}
    for lv_, _, n in grid:
        levels[lv_] += n
    return {"levels": levels, "grid": [{"level": a, "lang": b, "n": n} for a, b, n in grid],
            "threshold": body.threshold, "total": sum(levels.values())}


class TabsIn(BaseModel):
    research_id: int | None = None


@router.post("/api/languages/tabs")
def tabs(body: TabsIn):
    """Sonuç sekmelerinin eser sayıları (süzgeçsiz). Dil sayımlarının imzalı önbelleğinde (kütüphanede soğukken ~10 sn)."""
    def run():
        with db.connect() as conn:
            db.apply_tuning(conn)

            def count():
                out = {}
                for s_ in SETS:
                    base, bp = _base("all", None, body.research_id, set_=s_)
                    out[s_] = conn.execute(f"SELECT count(*) AS n FROM ({base}) b", bp).fetchone()["n"]
                return out
            return dict(_lang_cached(conn, ("tabs", body.research_id), count))
    return _db_call(run)


# --- düz metinden süzgeç ------------------------------------------------------------------------------------------

class ParseIn(BaseModel):
    text: str = Field(..., min_length=3, max_length=600)


@router.post("/api/languages/filter/parse")
def filter_parse(body: ParseIn):
    """Düz metni sabit şemalı süzgece çevirir (yapay zekâ; kayıt verisi gönderilmez). SQL üretilmez; veri değiştiren
    istek (silme, güncelleme…) çevrilmez: 422 "Uygunsuz metin"."""
    if lang_filter.WRITE_WORDS.search(body.text):
        raise HTTPException(422, "Uygunsuz metin: yalnızca hangi yayınların seçileceğini yazın; silme, güncelleme ya da "
                                 "değiştirme isteği çevrilmez.")
    cols = _columns()
    p = api_ai.provider(task="lang_filter")
    if not p.get("model"):
        raise HTTPException(409, f"“{p['name']}” sağlayıcısında model seçilmemiş (Admin > Ayarlar > Yapay zekâ).")
    dets = [(c["key"], f"{c.get('label') or c['name']}" + (f" ({c['name']})" if c.get("label") and c["label"] != c["name"] else ""),
             c["kind"]) for c in cols]
    try:
        r = api_ai.gateway.call(p, f"Request: {body.text.strip()}", "lang_filter", system=lang_filter.parse_system(dets),
                                max_tokens=700, schema=ai_layer.provider_schema(lang_filter.PARSE_SCHEMA), temperature=0)
    except ai.AIError as e:
        raise HTTPException(502, str(e))
    try:
        g = ai_layer.loads(r["text"])
    except ai_layer.SchemaError:
        g = None
    try:
        f = lang_filter.from_parsed(g, [c["key"] for c in cols])
    except lang_filter.FilterError as e:
        raise HTTPException(422, str(e))
    log_event("events", "language_filter_parse", f"Dil süzgeci düz metinden: {len(f['conditions'])} koşul",
              {"model": p["model"], "conditions": f["conditions"]})
    return {"filter": f, "provider": p["name"], "model": p["model"]}


# --- hızlı modellerle tarama (MillID, Lingua) ---------------------------------------------------------------------

class VotesIn(BaseModel):
    kind: str = Field("pending", max_length=20)
    q: str | None = Field(None, max_length=200)
    research_id: int | None = None
    detectors: list[str] | None = Field(None, max_length=3)   # yalnızca bunlar (Dil tespiti'nde seçilen yerleşik model)


def _vote_dets(keys: list[str] | None = None) -> list:
    return [lang_detectors.DETECTORS[k] for k in VOTE_DETECTORS
            if (not keys or k in keys) and lang_detectors.DETECTORS[k].available()]


def _vote_todo(conn, kind: str, q: str | None, rid: int | None,
               keys: list[str] | None = None) -> tuple[int, list[tuple[int, int]], set]:
    """Listedeki eserler ve hızlı araçların (güncel sürümüyle) sonucu olmayanlar: (eser sayısı, [(eser, temsilci)],
    var olan {(eser, araç)})."""
    dets = _vote_dets(keys)
    base, bp = _base(kind, q, rid)
    works = [(r["work_id"], r["rid"]) for r in conn.execute(f"SELECT work_id, rid FROM ({base}) b ORDER BY work_id", bp)]
    have = {(r["work_id"], r["detector"]) for r in conn.execute(
        """SELECT DISTINCT x.work_id, lv.detector FROM lang_votes lv JOIN records x ON x.id = lv.record_id
           WHERE x.work_id = ANY(%s) AND lv.detector || '|' || COALESCE(lv.version, '') = ANY(%s)""",
        ([w for w, _ in works], [f"{d.key}|{d.version}" for d in dets]))}
    todo = [(w, r) for w, r in works if any((w, d.key) not in have for d in dets)]
    return len(works), todo, have


@router.post("/api/languages/votes/status")
def votes_status(body: VotesIn):
    """Listedeki eserlerden hızlı modellerle taranmamış olanların sayısı ve süren görev."""
    if body.kind not in KINDS:
        raise HTTPException(422, "Bilinmeyen liste.")

    def run():
        with db.connect() as conn:
            db.apply_tuning(conn)
            n, todo, _ = _vote_todo(conn, body.kind, (body.q or "").strip() or None, body.research_id, body.detectors)
            return n, len(todo)
    n, missing = _db_call(run)
    t = next((j for j in scan_jobs.values() if j.kind == "lang_votes" and j.state == "running"), None)
    return {"works": n, "missing": missing, "detectors": [d.info() for d in _vote_dets(body.detectors)],
            "task": t.snapshot() if t else None}


@router.post("/api/languages/votes/run")
def votes_run(body: VotesIn):
    if body.kind not in KINDS:
        raise HTTPException(422, "Bilinmeyen liste.")
    if body.kind == "all" and not body.research_id:
        raise HTTPException(422, "Kütüphanenin bütün eserleri toplu taranmaz; bir liste seçin (ör. karar bekleyenler).")
    dets = [d for d in _vote_dets(body.detectors) if d.key != "fasttext"]
    if not dets:
        raise HTTPException(409, "Hızlı dil modelleri (MillID, Lingua) bu kurulumda yok.")
    snap = _start_task("lang_votes", body.model_dump(), detail=f"Dil tespiti: {', '.join(d.name for d in dets)}", log=True)
    return {"task": snap}


VOTE_BATCH = 200


@task("lang_votes")
def _task_lang_votes(params, progress, cancelled, state):
    """Listedeki eserler için MillID, Lingua ve fastText'in (başlık / özet ayrı) eser sonucu (lang_votes). İdempotent:
    güncel sürümle sonucu olan atlanır; görev bitince modeller bellekten bırakılır."""
    t0 = time.time()
    keys = params.get("detectors")
    dets = _vote_dets(keys)
    progress("Taranacak eserler belirleniyor", 0, 0)
    with db.connect() as conn:
        db.apply_tuning(conn)
        _, todo, have = _vote_todo(conn, params.get("kind") or "pending", params.get("q"), params.get("research_id"), keys)
    total, done = len(todo), 0
    label = "Dil tespiti: " + ", ".join(d.name for d in dets)
    try:
        for i in range(0, total, VOTE_BATCH):
            if cancelled():
                break
            chunk = todo[i:i + VOTE_BATCH]
            texts = db.lang_work_texts([w for w, _ in chunk])
            rows = []
            for d in dets:
                need = [{"rid": r, "title": texts[w]["title"], "abstract": texts[w]["abstract"]}
                        for w, r in chunk if (w, d.key) not in have and w in texts]
                rows += [(v["rid"], d.key, v["value"], v["confidence"], v["title"], v["title_p"], v["abstract"],
                          v["abstract_p"], d.version) for v in lang_detectors.vote_rows(d, need)]
            if rows:
                with db.connect() as conn, conn.cursor() as cur:
                    cur.executemany("""INSERT INTO lang_votes (record_id, detector, value, confidence, title, title_p, abstract,
                                       abstract_p, version) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                                       ON CONFLICT (record_id, detector) DO UPDATE SET value = EXCLUDED.value,
                                       confidence = EXCLUDED.confidence, title = EXCLUDED.title, title_p = EXCLUDED.title_p,
                                       abstract = EXCLUDED.abstract, abstract_p = EXCLUDED.abstract_p,
                                       version = EXCLUDED.version, data = '{}'::jsonb, created_at = now()""", rows)
            done += len(chunk)
            progress(label, done, total)
    finally:
        for d in dets:
            d.release()
    if not cancelled():   # Dil tespiti'ndeki model seçiminde "son tarama" (araştırma / kütüphane kapsamında)
        for d in dets:
            if d.key != "fasttext":
                db.set_state(SCAN_KEY.format(rid=params.get("research_id") or 0, model=d.key),
                             datetime.now(timezone.utc).isoformat(timespec="seconds"))
    return {"summary": f"{done:,} / {total:,} eser hızlı modellerle tarandı ({', '.join(d.name for d in dets)}).".replace(",", "."),
            "works": done, "total": total, "cancelled": cancelled(), "duration_s": round(time.time() - t0, 1),
            "detectors": [f"{d.key} {d.version}" for d in dets]}


# --- geçerli dil: toplu karar ve geri alma ------------------------------------------------------------------------

class DecideIn(CompareIn):
    rids: list[int] = Field(default=[], max_length=MAX_DECIDE)   # seçilen satırların temsilci kayıtları
    all: bool = False                                           # süzgece uyan bütün satırlar (kind, q, filter)
    source: str = Field(..., max_length=120)                    # araç anahtarı | "consensus" | "code" | "reset"
    code: str | None = Field(None, max_length=8)
    confirm_gold: bool = False
    dry_run: bool = False                                       # 4.4.9 önizleme: yazmadan eser sayısı ve dil dağılımı
    desc: str | None = Field(None, max_length=400)              # karar geçmişinde seçimin açıklaması (süzgeç)


def _targets(conn, body: DecideIn, cols: list[dict], f: dict, base: str, bp: list) -> list[dict]:
    """İşlenecek eserler ve seçilen aracın o eserdeki sonucu: [{work_id, rid, value}]."""
    keys = [c["key"] for c in cols]
    if body.all:
        sql, ps, cmap = _detail(base, bp, keys, body.threshold)
        cond, cp = _where(body, f, cmap)
    else:   # seçilen satırlar: listeden bağımsız, yalnızca o eserler (araştırma kapsamı korunur)
        if not body.rids:
            raise HTTPException(422, "Önce satır işaretleyin.")
        b2, bp2 = _base("all", None, body.research_id, works_of=body.rids)
        sql, ps, _ = _detail(b2, bp2, keys, body.threshold)
        cond, cp = "TRUE", []
    rows = conn.execute(f"SELECT * FROM ({sql}) z WHERE {cond} ORDER BY z.work_id LIMIT %s",
                        ps + cp + [MAX_DECIDE + 1]).fetchall()
    if len(rows) > MAX_DECIDE:
        raise HTTPException(422, f"Bir toplu işlemde en çok {MAX_DECIDE:,} eser işlenir; süzgeci daraltın.".replace(",", "."))
    out = []
    for r in rows:
        cells = _cells(dict(r), keys)
        if body.source == "code":
            v = lang.normalize(body.code)
        elif body.source == "consensus":   # öneri dili: en az bir araç eşiği geçen güvenle diyorsa
            v = r["c_lang"] if r["c_agree"] else None
        elif body.source == "reset":
            v = "reset"
        else:
            v = (cells.get(body.source) or {}).get("v")
        out.append({"work_id": r["work_id"], "rid": r["rid"], "value": None if v in (None, "", "und") else v})
    return out


def _batches() -> list[dict]:
    def run():
        with db.connect() as conn:
            return _batches_conn(conn)
    return _db_call(run)


@router.post("/api/languages/decide")
def decide(body: DecideIn):
    """Seçilen (ya da süzgece uyan) eserlerin geçerli dili: seçilen aracın sonucu, verilen kod ya da otomatik sonuca dönüş."""
    cols, f, base, bp = _prepare(body)
    keys = [c["key"] for c in cols]
    if body.source not in keys + ["code", "reset", "consensus"]:
        raise HTTPException(422, "Geçerli dilin alınacağı aracı seçin.")
    if body.source == "code" and not lang.normalize(body.code):
        raise HTTPException(422, "Geçerli bir dil kodu yazın (ör. en, tr, de).")
    supported = set(research.LANGUAGES)
    label = ("Öneri dili (uzlaşı)" if body.source == "consensus"
             else next((c.get("label") or c["name"] for c in cols if c["key"] == body.source), body.source))

    def run():
        with db.connect() as conn:
            db.apply_tuning(conn)
            targets = [t for t in _targets(conn, body, cols, f, base, bp) if t["value"]]
            if not targets:
                return {"empty": True}
            works = [t["work_id"] for t in targets]
            value_of = {t["work_id"]: t["value"] for t in targets}
            by_lang: dict[str, int] = {}
            for v in value_of.values():
                by_lang[v] = by_lang.get(v, 0) + 1
            by_lang = dict(sorted(by_lang.items(), key=lambda x: -x[1]))
            if body.dry_run:   # önizleme: araştırmada havuzdan çıkacak / kalacak eser sayısı (yalnızca havuzdakiler)
                out_n = in_n = 0
                if body.research_id:
                    pool = {r["work_id"]: r["state"] for r in conn.execute(
                        "SELECT work_id, state FROM research_pool WHERE project_id = %s AND work_id = ANY(%s)",
                        (body.research_id, works))}
                    for w, v in value_of.items():
                        if w in pool and v != "reset":
                            if v in supported:
                                in_n += 1
                            else:
                                out_n += 1
                return {"dry_run": True, "works": len(works), "by_lang": by_lang, "excluded": out_n, "included": in_n}
            recs = conn.execute("""SELECT x.id, x.work_id, x.language FROM records x JOIN record_annotations a
                                   ON a.record_id = x.id AND a.kind = 'lang' WHERE x.work_id = ANY(%s)""", (works,)).fetchall()
            reps = []
            if body.research_id:
                reps = conn.execute("""SELECT rr.record_id, x.work_id FROM research_records rr JOIN records x ON x.id = rr.record_id
                                       WHERE rr.project_id = %s AND x.work_id = ANY(%s)""", (body.research_id, works)).fetchall()
                out_works = {w for w, v in value_of.items() if v != "reset" and v not in supported}
                if out_works and not body.confirm_gold:
                    rep = gold.report(conn, body.research_id)
                    lost = [x for x in rep["items"] if x["state"] == "in" and x["work_id"] in out_works]
                    if lost:
                        return {"needs_confirm": True, "gold": len(lost), "titles": [x["title"] for x in lost[:10]]}
            batch = uuid.uuid4().hex[:12]
            ids = [r["id"] for r in recs]
            # geri alma için önceki hâl: dil sonuçları, kayıtların dili, araştırmada m. aşaması kararları
            snap = {"ann": [[r["record_id"], r["value"], r["label"], r["data"], r["origin"]] for r in conn.execute(
                        "SELECT record_id, value, label, data, origin FROM record_annotations WHERE kind = 'lang' AND record_id = ANY(%s)", (ids,))],
                    "lang": [[r["id"], r["language"]] for r in recs], "dec": [], "reps": [r["record_id"] for r in reps]}
            if reps:
                snap["dec"] = [[r["record_id"], r["decision"], r["reason"], r["by_user"], r["note"]] for r in conn.execute(
                    "SELECT record_id, decision, reason, by_user, note FROM research_decisions WHERE project_id = %s AND stage = 'lang' "
                    "AND record_id = ANY(%s)", (body.research_id, snap["reps"]))]
            by_val: dict[str, list[int]] = {}
            for r in recs:
                by_val.setdefault(value_of[r["work_id"]], []).append(r["id"])
            changed = 0
            for v, rs in by_val.items():
                if v == "reset":
                    changed += db.set_language(rs, "reset", conn=conn)
                else:
                    changed += db.set_language(rs, "code", v, {"by": body.source, "batch": batch}, conn)
            excluded = included = 0
            if reps:
                pid = body.research_id
                dec = [(pid, r["record_id"], "lang", "include" if value_of[r["work_id"]] in supported else "exclude",
                        None if value_of[r["work_id"]] in supported else "language", True,
                        f"Geçerli dil: {value_of[r['work_id']]} ({label})")
                       for r in reps if value_of[r["work_id"]] != "reset"]
                reset_reps = [r["record_id"] for r in reps if value_of[r["work_id"]] == "reset"]
                if reset_reps:   # otomatik sonuca dönen eserin elle verilmiş dil kararı kalkar
                    conn.execute("DELETE FROM research_decisions WHERE project_id = %s AND stage = 'lang' AND by_user "
                                 "AND record_id = ANY(%s)", (pid, reset_reps))
                db.insert_decisions(conn, dec, "update")
                excluded = sum(d[3] == "exclude" for d in dec)
                included = len(dec) - excluded
                import api_research
                _, steps = api_research._load(conn, pid)
                api_research._stale_after(conn, pid, steps, "language")
                api_research._event(conn, pid, "language", "lang_decide", {"batch": batch, "source": body.source,
                                                                           "works": len(works), "excluded": excluded})
            meta = {"id": batch, "at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "research_id": body.research_id,
                    "source": body.source, "label": label, "works": len(works), "records": len(ids),
                    "excluded": excluded, "included": included, "by_lang": dict(list(by_lang.items())[:8]),
                    "scope": "all" if body.all else "row" if len(body.rids) == 1 else "selected",
                    "desc": (body.desc or "").strip() or None, "code": value_of[works[0]] if body.source == "code" else None,
                    "threshold": body.threshold if body.source == "consensus" else None}
            conn.execute("""INSERT INTO app_state (key, value) VALUES (%s, %s)
                            ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, updated_at = now()""",
                         (f"lang_batch:{batch}", json.dumps(snap, default=str)))
            old = _batches_conn(conn)
            keep = ([meta] + old)[:LOG_KEEP]   # geçmiş uzun; önceki hâlin kopyası yalnızca son BATCH_KEEP işlemde
            for x in ([meta] + old)[BATCH_KEEP:]:
                conn.execute("DELETE FROM app_state WHERE key = %s", (f"lang_batch:{x['id']}",))
            conn.execute("""INSERT INTO app_state (key, value) VALUES ('lang_batches', %s)
                            ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, updated_at = now()""", (json.dumps(keep),))
            return {**meta, "changed": changed}
    res = _db_call(run)
    if res.get("empty"):
        raise HTTPException(404, "Seçilen eserlerde öneri dili yok (araçlar eşiği geçen güvenle bir dil demiyor)."
                            if body.source == "consensus" else "Seçilen eserlerde bu aracın sonucu yok (ya da belirlenemedi).")
    if res.get("needs_confirm") or res.get("dry_run"):
        return res
    log_event("events", "language_decide", f"Geçerli dil toplu kaydedildi ({res['label']}): {res['works']} eser, "
              f"{res['records']} kayıt" + (f"; araştırmada {res['excluded']} eser havuzdan çıktı, {res['included']} eser havuzda"
                                          if body.research_id else ""),
              {"batch": res["id"], "source": body.source, "research_id": body.research_id})
    return res


@router.get("/api/languages/decide/batches")
def decide_batches(research_id: int | None = None):
    """Karar geçmişi (yeniden eskiye; son LOG_KEEP işlem): undoable = önceki hâlin kopyası duruyor (son BATCH_KEEP
    işlem). manual: elle kaydedilmiş geçerli dillerin eser sayısı (dile göre; araştırmada havuzdaki ve dil adımında
    çıkan eserler)."""
    def run():
        with db.connect() as conn:
            db.apply_tuning(conn)
            items = [b for b in _batches_conn(conn) if b.get("research_id") == research_id]
            have = {r["key"] for r in conn.execute("SELECT key FROM app_state WHERE key = ANY(%s)",
                                                    ([f"lang_batch:{b['id']}" for b in items],))}
            base, bp = _base("manual", None, research_id)
            rows = conn.execute(f"SELECT b.language, b.batch IS NOT NULL AS here, count(*) AS n FROM ({base}) b "
                                "GROUP BY 1, 2 ORDER BY 3 DESC", bp).fetchall()
            manual: dict[str, int] = {}
            for r in rows:
                manual[r["language"] or "und"] = manual.get(r["language"] or "und", 0) + r["n"]
            here = sum(r["n"] for r in rows if r["here"])
            return [{**b, "undoable": f"lang_batch:{b['id']}" in have} for b in items], manual, here
    items, manual, here = _db_call(run)
    # here: bu sayfadaki işlemlerle (toplu / tek eser) kaydedilenler; kalanı yapay zekâ önerileri panelinin sınıf
    # uygulamasından ya da eski sürümlerden (işlem numarası yok, geçmişte listelenmez)
    return {"items": items, "manual": manual, "manual_here": here, "keep": BATCH_KEEP}


class UndoIn(BaseModel):
    batch: str = Field(..., max_length=20)


@router.post("/api/languages/decide/undo")
def decide_undo(body: UndoIn):
    """Toplu işlemden önceki hâle döner: dil sonuçları, kayıtların dili ve araştırmadaki m. aşaması kararları."""
    meta = next((b for b in _batches() if b["id"] == body.batch), None)
    if not meta:
        raise HTTPException(404, "Bu toplu işlem artık geri alınamıyor.")

    def run():
        with db.connect() as conn:
            row = conn.execute("SELECT value FROM app_state WHERE key = %s", (f"lang_batch:{body.batch}",)).fetchone()
            if not row:
                raise HTTPException(404, "Bu toplu işlem artık geri alınamıyor.")
            snap = json.loads(row["value"])
            ids = [x[0] for x in snap["lang"]]
            conn.execute("DELETE FROM record_annotations WHERE kind = 'lang' AND record_id = ANY(%s)", (ids,))
            with conn.cursor() as cur:
                cur.executemany("""INSERT INTO record_annotations (record_id, kind, value, label, data, origin)
                                   SELECT %s, 'lang', %s, %s, %s, %s WHERE EXISTS (SELECT 1 FROM records WHERE id = %s)""",
                                [(a[0], a[1], a[2], Jsonb(a[3] or {}), a[4], a[0]) for a in snap["ann"]])
                cur.executemany("UPDATE records SET language = %s WHERE id = %s AND language IS DISTINCT FROM %s",
                                [(x[1], x[0], x[1]) for x in snap["lang"]])
            pid = meta.get("research_id")
            if pid and snap.get("reps"):
                conn.execute("DELETE FROM research_decisions WHERE project_id = %s AND stage = 'lang' AND record_id = ANY(%s)",
                             (pid, snap["reps"]))
                db.insert_decisions(conn, [(pid, d[0], "lang", d[1], d[2], d[3], d[4]) for d in snap["dec"]], "update")
                import api_research
                _, steps = api_research._load(conn, pid)
                api_research._stale_after(conn, pid, steps, "language")
                api_research._event(conn, pid, "language", "lang_decide_undo", {"batch": body.batch})
            conn.execute("DELETE FROM app_state WHERE key = %s", (f"lang_batch:{body.batch}",))
            rest = [b for b in _batches_conn(conn) if b["id"] != body.batch]
            conn.execute("UPDATE app_state SET value = %s, updated_at = now() WHERE key = 'lang_batches'", (json.dumps(rest),))
            return len(ids)
    n = _db_call(run)
    log_event("events", "language_decide_undo", f"Geçerli dil toplu işlemi geri alındı ({meta['label']}): {n} kayıt",
              {"batch": body.batch, "research_id": meta.get("research_id")})
    return {"records": n, "works": meta["works"]}


def _batches_conn(conn) -> list[dict]:
    row = conn.execute("SELECT value FROM app_state WHERE key = 'lang_batches'").fetchone()
    try:
        return json.loads(row["value"]) if row else []
    except ValueError:
        return []
