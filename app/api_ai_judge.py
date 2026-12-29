"""Kütüphane ön işleminde yapay zekâ karar önerileri: Ön işlem > Dil tespiti (kaynakta dili olmayan
kayıtlar), İlişkiler (öneriler), Mükerrer kayıtlar (kesin olmayan öneriler) ve 4.4.12'den yayın türü (türü güvenilir
bilinmeyen eserler; Admin > Ayarlar > Yayın türleri ve araştırmada h. Ön eleme). İstemler ai_judge.py'de;
sağlayıcı Admin > Ayarlar > Yapay zekâ > Görev yönlendirme (lang / relations / duplicates). İlişki / mükerrer önerileri
ai_judgments'ta; dil önerileri 4.1.11'den model başına lang_votes'ta (detector = "ai:<model>"; dil kararının üç
modeli api_ai.lang_models(): Görev yönlendirme'deki dil satırının üç sütunu, sayfada biri seçilir). Uygulama kullanıcının işlemiyle aynıdır (dil: elle dil kararı,
ilişki: onay / ret, mükerrer: bağla / mükerrer değil)."""

from __future__ import annotations

import json
import time

from fastapi import APIRouter, HTTPException, Query
from psycopg.types.json import Jsonb
from pydantic import BaseModel, Field

import ai
import ai_judge
import ai_layer
import api_ai
import dup_prob
import pubtypes
import research
import lang_detectors
from core import GRAPH_LOCK, _db_call, _start_task, log_event, scan_jobs, task
from db import db, research_pool_sql

router = APIRouter()
ROUTE = {"lang": "lang", "relation": "relations", "dup": "duplicates", "pubtype": "pubtype"}   # ai_judge türü → görev yönlendirme anahtarı
LABEL = {"lang": "dil kararı", "relation": "ilişki önerileri", "dup": "mükerrer önerileri", "pubtype": "yayın türü önerileri"}
FAILS_MAX = 5
WAIT_MAX = 3600   # bağlantı kesintisinde en çok bekleme (sn); sonra durur, yeniden başlatınca kaldığı yerden
APPLY_MAX = 5000
HIGH = 0.9   # yüksek güven eşiği (sayılarda parantez içi; listede / toplu uygulamada süzülür)


def _kind(kind: str) -> str:
    if kind not in ai_judge.KINDS:
        raise HTTPException(404, "Bilinmeyen öneri türü.")
    return kind


# Dil adaylarının sırası: önce fastText'in tespit edemediği, sonra tamamladığı kayıtlar (düşük olasılıklılar
# önce). yalnızca kaynakta dili olmayan kayıtlar sorulur (kaynağın dili varsa karar kaynağa göre: otomatik
# elemede ya da “Desteklenmeyen dil” bölümünde); kaynakla uyuşmayan / düzeltilen grupları artık yok.
LANG_GROUPS = ("unknown", "filled")


NOT_EXCLUDED = "NOT EXISTS (SELECT 1 FROM record_annotations lx WHERE lx.record_id = {r} AND lx.kind = 'lang_excluded')"
# yapay zekâ dil adayı (a = lang sonucu): elle seçilmemiş, kaynakta dili yok, dışlanmamış
LANG_CAND = "a.label NOT IN ('agree', 'manual') AND (a.data->>'declared') IS NULL AND " + NOT_EXCLUDED


def _lang_scope(alias: str) -> str:
    """Araştırmada dil adayları: otomatik elemeden geçen havuzun, hiçbir kaydında kaynak dili olmayan eserleri."""
    return f"{_pool_scope_sql(alias)} AND {db.WORK_NO_SRC_LANG.format(w=alias + '.work_id')}"


# 3.1.10 eser başına: yapay zekâya eser başına tek kayıt (temsilci) sorulur. Temsilci önce önerisi olan kayıt (eski,
# kayıt başına öneriler korunur), sonra özeti olan, en küçük numaralı kayıt. 4.4.10 öneri uygulanmaz: modelin oyu
# (lang_votes) uzlaşıya katılır, geçerli dil Dil tespiti panelinde kaydedilir (api_languages.decide).
LANG_REP_ORDER = "r.work_id, (j.record_id IS NOT NULL) DESC, r.has_abstract DESC, r.id"


def det_key(p: dict) -> str:
    """Yapay zekâ modelinin dil sonuçlarındaki araç anahtarı (lang_votes.detector)."""
    return f"ai:{p['model']}"


def _lang_reps_sql(scope: str) -> str:
    """Eser başına temsilci aday (c: work_id, id, label, conf, j.*). Parametreler: araç, istem sürümü + scope'unkiler."""
    return f"""SELECT DISTINCT ON (r.work_id) r.work_id, r.id, a.label,
                      COALESCE((a.data->>'confidence')::float, 0) AS conf, j.record_id AS jkey, j.data AS jdata,
                      j.confidence AS jconf, j.detector AS jmodel
               FROM records r JOIN record_annotations a ON a.record_id = r.id AND a.kind = 'lang'
               LEFT JOIN lang_votes j ON j.record_id = r.id AND j.detector = %s AND j.version = %s
               WHERE {LANG_CAND.format(r="r.id")}{scope} ORDER BY {LANG_REP_ORDER}"""


def _lang_rows(conn, research_id: int | None, det: str) -> list[tuple[str, str]]:
    """Dil adayları eser başına (temsilci kayıt, fastText sonucu): önce tespit edilemeyenler, düşük olasılıklılar."""
    scope, params = "", [det, ai_judge.prompt_version("lang")]
    if research_id:
        scope = " AND " + _lang_scope("r")
        params.append(research_id)
    return [(str(r["id"]), r["label"]) for r in conn.execute(
        f"""SELECT c.id, c.label FROM ({_lang_reps_sql(scope)}) c
            ORDER BY CASE c.label WHEN 'unknown' THEN 0 WHEN 'disagree' THEN 1 WHEN 'corrected' THEN 2 ELSE 3 END,
                     c.conf, c.id""", params)]


def _pool_scope_sql(alias: str) -> str:
    """araştırmanın ön eleme (h) ve konu taramasından (j) geçen havuzu — dil kademeli: yapay zekâ ve dil kuralları
    yalnızca bu adımlarda elenmemiş eserlerde (alias = records takma adı; tek parametre: araştırma)."""
    return (f"{alias}.work_id IN (SELECT x.work_id FROM research_records rr JOIN records x ON x.id = rr.record_id "
            "WHERE rr.project_id = %s AND NOT EXISTS (SELECT 1 FROM research_decisions d JOIN records dx ON dx.id = d.record_id "
            "WHERE d.project_id = rr.project_id AND dx.work_id = x.work_id AND d.stage IN ('rel', 'auto', 'topic') AND d.decision = 'exclude'))")


def _pool_has_work_sql(works: str) -> str:
    """_pool_scope_sql ile aynı havuz, satır başına: verilen eserlerden (virgüllü ifadeler) biri havuzda mı
    (tek parametre: araştırma). Az satırı büyük havuza karşı denetlerken havuz bütünüyle hesaplanmaz."""
    return ("EXISTS (SELECT 1 FROM records x JOIN research_records rr ON rr.record_id = x.id AND rr.project_id = %s "
            f"WHERE x.work_id IN ({works}) AND NOT EXISTS (SELECT 1 FROM research_decisions d JOIN records dx ON dx.id = d.record_id "
            "WHERE d.project_id = rr.project_id AND dx.work_id = x.work_id AND d.stage IN ('rel', 'auto', 'topic') AND d.decision = 'exclude'))")


_POOL_CACHE: dict[int, tuple] = {}


def _pool_works(conn, research_id: int) -> set[int]:
    """Araştırmanın rel / auto / topic aşamalarında elenmemiş (havuzda kalan) eserleri. 3.1.8: kesin imzayla önbellekli
    (kayıt / eser kümesi, araştırmanın kayıtları ve rel / auto kararları); eskiden havuzun ~1 milyon eseri her durum
    yoklamasında yeniden çekiliyordu (mükerrer panelinde ~15 sn)."""
    d = conn.execute("""SELECT (SELECT count(*) FROM research_records WHERE project_id = %s) AS n,
                               count(*) AS dn, max(decided_at) AS dm FROM research_decisions
                        WHERE project_id = %s AND stage IN ('rel', 'auto', 'topic')""", (research_id, research_id)).fetchone()
    sig = (db._records_sig(conn), d["n"], d["dn"], d["dm"])
    hit = _POOL_CACHE.get(research_id)
    if hit and hit[0] == sig:
        return hit[1]
    works = {r["work_id"] for r in conn.execute(
        """SELECT DISTINCT x.work_id FROM research_records rr JOIN records x ON x.id = rr.record_id
           WHERE rr.project_id = %s AND x.work_id IS NOT NULL
           EXCEPT SELECT dx.work_id FROM research_decisions d JOIN records dx ON dx.id = d.record_id
           WHERE d.project_id = %s AND d.stage IN ('rel', 'auto', 'topic') AND d.decision = 'exclude'""", (research_id, research_id))}
    _POOL_CACHE[research_id] = (sig, works)
    return works


# 4.3.1 (B6): mükerrer önerileri "aynı çalışma" olasılığının bandına göre (dup_prob: yüksek / orta / düşük); her bant
# ayrı toplu karara bağlanabilir. Araştırmada yapay zekâya yalnızca orta bant sorulur (yüksek bant topluca bağlanır,
# düşük bant büyük olasılıkla ayrı yayınlar; ikisi de kullanıcının listesinde)
DUP_BANDS = tuple((b, None) for b, _ in dup_prob.BANDS)
DUP_AI_BAND = "mid"


def _dup_pairs(conn, research_id: int | None) -> list[dict]:
    """Kesin olmayan mükerrer önerileri (olasılığı yüksek, kararı en olası çift önce). Araştırma kapsamında
    yalnızca havuzda kalan eserlerin orta bant çiftleri: k. adımı ön elemeden (h) ve anahtar kelime taramasından (j)
    sonra çalışır."""
    pairs = [p for p in db._suggestion_pairs(conn) if not p["certain"]]
    if research_id:
        works = _pool_works(conn, research_id)
        pairs = [p for p in pairs if p["work_a"] in works and p["work_b"] in works and p["band"] == DUP_AI_BAND]
    pairs.sort(key=lambda p: (-p["prob"], -p["score"], p["work_a"], p["work_b"]))
    return pairs


def _dup_bandof(conn, research_id: int | None) -> dict[str, str]:
    return {f"{p['record_a']}-{p['record_b']}": p["band"] for p in _dup_pairs(conn, research_id)}


# --- 4.4.12 yayın türü: türü güvenilir bilinmeyen eserler ----------------------------------------------------------
# Eserin hiçbir kaydında güvenilir yayın türü yok (format_reliable; kaynak yalnızca "dergi makalesi / diğer" demiş) ve
# türü elle düzeltilmemiş. Anahtar eser numarası; yapay zekâya eserin temsilci kaydı (özeti olan, en küçük numaralı)
# ve kaynakların bildirdiği türler sorulur. Öneri uygulanınca eserin türü elle düzeltme olarak yazılır (record_edits
# type_label): h. ön elemede güvenilir tür sayılır, eser listeden çıkar. Kısmi dizin records_fmt_reliable_idx.
# {base}: eser kümesi (w.id); kütüphanede bütün eserler, araştırmada havuz (havuzdan başlar: 1,3 milyon eser taranmaz)
PUBTYPE_WORKS = """SELECT w.id AS work_id FROM ({base}) w
    WHERE NOT EXISTS (SELECT 1 FROM records y WHERE y.work_id = w.id AND y.format_reliable)
      AND w.id NOT IN (SELECT x.work_id FROM record_edits e JOIN records x ON x.id = e.record_id
                       WHERE e.field = 'type_label' AND x.work_id IS NOT NULL)"""
PUBTYPE_TTL = 600   # imzaya girmeyen değişiklikler (yeniden türetme) için en çok bu kadar sn önbellek
_pubtype_cache: dict[int, tuple] = {}


def _pubtype_sig(conn, research_id: int | None) -> tuple:
    """Kayıt / eser kümesi, tür düzeltmeleri, kaynak eşlemeleri ve (araştırmada) havuz."""
    x = conn.execute("""SELECT (SELECT count(*) FROM record_edits WHERE field = 'type_label') AS e,
                               (SELECT max(edited_at) FROM record_edits WHERE field = 'type_label') AS et,
                               (SELECT count(*) FROM type_overrides) AS o, (SELECT max(updated_at) FROM type_overrides) AS ot""").fetchone()
    pool = None
    if research_id:
        pool = tuple(conn.execute("""SELECT count(*) FILTER (WHERE state = 'in') AS n, max(updated_at) AS u
                                     FROM research_pool WHERE project_id = %s""", (research_id,)).fetchone().values())
    return (db._records_sig(conn), *x.values(), pool)


def _pubtype_works(conn, research_id: int | None) -> list[int]:
    """Türü güvenilir bilinmeyen eserler (araştırmada havuzdakiler), eser numarasına göre; imzayla önbellekli
    (kütüphanede ~3 sn)."""
    sig = _pubtype_sig(conn, research_id)
    hit = _pubtype_cache.get(research_id or 0)
    if hit and hit[0] == sig and time.time() - hit[1] < PUBTYPE_TTL:
        return hit[2]
    base = research_pool_sql("%s").replace("rp.work_id", "rp.work_id AS id", 1) if research_id else (
        "SELECT w0.id FROM works w0 WHERE EXISTS (SELECT 1 FROM records y WHERE y.work_id = w0.id)")
    works = [r["work_id"] for r in conn.execute(PUBTYPE_WORKS.format(base=base) + " ORDER BY w.id",
                                                (research_id,) if research_id else ())]
    _pubtype_cache[research_id or 0] = (sig, time.time(), works)
    return works


def _pubtype_reps(conn, works: list[int]) -> dict[int, dict]:
    """Eser → temsilci kayıt (özeti olan, en küçük numaralı) ve kaynakların bildirdiği türler (istem için)."""
    reps = {r["work_id"]: dict(r) for r in conn.execute(
        """SELECT DISTINCT ON (r.work_id) r.work_id, r.id, r.title, r.container, r.year, r.type_label, r.source,
                  r.meta->>'abstract' AS abstract, r.meta->>'volume' AS volume, r.meta->>'issue' AS issue,
                  r.meta->>'pages' AS pages
           FROM records r WHERE r.work_id = ANY(%s) ORDER BY r.work_id, r.has_abstract DESC NULLS LAST, r.id""", (works,))}
    for r in conn.execute("""SELECT work_id, string_agg(DISTINCT source || ': ' || COALESCE(NULLIF(meta->>'source_type', ''),
                                                                                     type_label, '?'), '; ') AS t
                             FROM records WHERE work_id = ANY(%s) GROUP BY work_id""", (works,)):
        if r["work_id"] in reps:
            reps[r["work_id"]]["source_types"] = r["t"]
    return reps


def candidates(conn, kind: str, research_id: int | None = None, det: str | None = None, group: str | None = None) -> list:
    """Öneri bekleyen ya da önerisi olan, henüz kullanıcının karar vermediği öğelerin anahtarları (sıralı). det: dilde
    seçili modelin araç anahtarı (temsilci kayıt önce o modelin sonucu olan kayıttır). group (4.3.1, ilişkilerde):
    research.REL_GROUPS (preprint: k. ön baskı ↔ yayımlanmış sürüm; notice: l. bildirimlerin çözülemeyen kalıntısı)."""
    if kind == "lang":
        # fastText ile kaynağın uyuştuğu (doğru kabul edilen) ve kullanıcının elle seçtiği kayıtlar dışındakiler
        return [k for k, _ in _lang_rows(conn, research_id, det or "")]
    if kind == "pubtype":
        return [str(w) for w in _pubtype_works(conn, research_id)]
    if kind == "relation":
        cond, params = "rel.status = 'suggested' AND rel.earlier_id IS NOT NULL AND rel.later_id IS NOT NULL", []
        if research_id:   # araştırmada yalnızca otomatik elemeden (i) geçen havuzun eserlerine dokunan öneriler
            # öneri başına denetlenir (3.1.8): havuzu bütünüyle hesaplayan IN alt sorgusu her durum yoklamasında 6 sn
            # sürüyordu; öneriler az, havuz büyük
            cond += f" AND {_pool_has_work_sql('e.work_id, l.work_id')}"
            params.append(research_id)
        if group in research.REL_GROUPS:
            cond += " AND rel.kind = ANY(%s)"
            params.append(list(research.REL_GROUPS[group]))
        return [str(r["id"]) for r in conn.execute(
            f"""SELECT rel.id FROM relations rel JOIN records e ON e.id = rel.earlier_id
                JOIN records l ON l.id = rel.later_id WHERE {cond} ORDER BY rel.id""", params)]
    return [f"{p['record_a']}-{p['record_b']}" for p in _dup_pairs(conn, research_id)]


def _lang_votes(conn, det: str, keys: list[str] | None = None) -> dict[str, dict]:
    """Seçili modelin dil sonuçları öneri biçiminde (anahtar = temsilci kayıt; karar data.decision)."""
    q, params = ("SELECT record_id, value, confidence, detector, data, version, created_at FROM lang_votes "
                 "WHERE detector = %s", [det])
    if keys is not None:
        q += " AND record_id = ANY(%s)"
        params.append([int(k) for k in keys if str(k).isdigit()])
    return {str(r["record_id"]): {"key": str(r["record_id"]), "decision": (r["data"] or {}).get("decision") or "review",
                                  "value": None if r["value"] == "und" else r["value"], "confidence": r["confidence"],
                                  "rationale": (r["data"] or {}).get("rationale") or "", "model": r["detector"][3:],
                                  "data": r["data"] or {}, "prompt_version": r["version"], "created_at": r["created_at"]}
            for r in conn.execute(q, params)}


def _judgments(conn, kind: str, keys: list[str] | None = None, det: str | None = None) -> dict[str, dict]:
    if kind == "lang":
        return _lang_votes(conn, det or "", keys)
    q, params = ("SELECT key, record_id, decision, value, confidence, rationale, model, data, prompt_version, created_at "
                 "FROM ai_judgments WHERE kind = %s", [kind])
    if keys is not None:
        q += " AND key = ANY(%s)"
        params.append(keys)
    return {r["key"]: dict(r) for r in conn.execute(q, params)}


def _records(conn, ids: list[int]) -> dict[int, dict]:
    return {r["id"]: dict(r) for r in conn.execute(
        """SELECT r.id, r.title, r.year, r.container, r.type_label, r.authors, r.doi, r.source, r.is_preprint,
                  r.meta->>'abstract' AS abstract, r.meta->>'volume' AS volume, r.meta->>'issue' AS issue,
                  r.meta->>'pages' AS pages,
                  (SELECT min(ri.value) FROM record_identifiers ri WHERE ri.record_id = r.id AND ri.kind = 'pmid') AS pmid,
                  (SELECT min(ri.value) FROM record_identifiers ri WHERE ri.record_id = r.id AND ri.kind = 'pmcid') AS pmcid
           FROM records r WHERE r.id = ANY(%s)""", (ids,))}


def _items(conn, kind: str, keys: list[str]) -> list[dict]:
    """İstem için öğeler (anahtar sırasıyla; artık bulunmayanlar atlanır)."""
    if kind == "lang":
        ids = [int(k) for k in keys]
        rows = {r["id"]: r for r in conn.execute(
            """SELECT r.id, r.title, r.meta->>'abstract' AS abstract, a.data->>'declared' AS declared,
                      COALESCE(a.data->>'auto_value', a.value) AS detected
               FROM records r JOIN record_annotations a ON a.record_id = r.id AND a.kind = 'lang' WHERE r.id = ANY(%s)""",
            (ids,))}
        return [{**dict(rows[i]), "id": str(i), "record_id": i} for i in ids if i in rows]
    if kind == "pubtype":
        reps = _pubtype_reps(conn, [int(k) for k in keys])
        return [{**reps[int(k)], "id": k, "record_id": reps[int(k)]["id"]} for k in keys if int(k) in reps]
    if kind == "relation":
        rels = {r["id"]: r for r in conn.execute(
            "SELECT id, kind, earlier_id, later_id, score FROM relations WHERE id = ANY(%s) AND status = 'suggested'",
            ([int(k) for k in keys],))}
        recs = _records(conn, [x for r in rels.values() for x in (r["earlier_id"], r["later_id"])])
        return [{"id": k, "record_id": rels[int(k)]["later_id"], "kind": rels[int(k)]["kind"], "score": rels[int(k)]["score"],
                 "earlier": recs[rels[int(k)]["earlier_id"]], "later": recs[rels[int(k)]["later_id"]]}
                for k in keys if int(k) in rels and rels[int(k)]["earlier_id"] in recs and rels[int(k)]["later_id"] in recs]
    pairs = [tuple(int(x) for x in k.split("-")) for k in keys]
    recs = _records(conn, [x for p in pairs for x in p])
    return [{"id": k, "record_id": a, "a": recs[a], "b": recs[b]} for k, (a, b) in zip(keys, pairs) if a in recs and b in recs]


def _ai_task():
    return next((j for j in scan_jobs.values() if j.kind == "ai_judge" and j.state == "running"), None)


def _params(j) -> dict:
    return (j.persist or {}).get("params") or {}


def _provider(kind: str, pid: str | None = None) -> dict:
    """Görevin sağlayıcısı; dilde seçilen model (dil görevinin karşılaştırmalı modellerinden biri, varsayılan model 1)."""
    if kind == "lang":
        ms = api_ai.lang_ai_models()
        p = next((x for x in ms if x["id"] == pid), None) if pid else (ms[0] if ms else None)
        if pid and not p:
            raise HTTPException(422, "Seçilen model dil kararının modelleri arasında değil (Admin > Ayarlar > Yapay zekâ > Görev yönlendirme).")
        if p:
            return p
    p = api_ai.provider(task=ROUTE[kind])
    if not p.get("model"):
        raise HTTPException(409, f"“{p['name']}” sağlayıcısında model seçilmemiş (Admin > Ayarlar > Yapay zekâ).")
    return p


SCAN_KEY = "lang_scan:{rid}:{model}"   # app_state: araştırmada (0: kütüphane) bu modelle son dil taraması


def scan_name(m: dict) -> str:
    """Son tarama anahtarındaki ad: yapay zekâda model adı, yerleşik modelde araç anahtarı (millid, lingua)."""
    return m["id"] if m.get("builtin") else m["model"]


def _last_scans(rid: int | None, models: list[str]) -> dict[str, str | None]:
    """Model başına son tarama: kayıtlı zaman (SCAN_KEY), yoksa o aracın bu kapsamdaki (araştırmanın havuzu / kütüphane)
    en yeni sonucunun zamanı (ör. 4.1.11 öncesi ai_judgments'tan taşınan sonuçlar)."""
    def run():
        out = {}
        with db.connect() as conn:
            for m in models:
                v = db.get_state(SCAN_KEY.format(rid=rid or 0, model=m))
                if not v:
                    det = m if m in lang_detectors.DETECTORS else f"ai:{m}"
                    q = "SELECT max(lv.created_at) AS t FROM lang_votes lv"
                    if rid:
                        q += (" JOIN records r ON r.id = lv.record_id JOIN research_pool p ON p.work_id = r.work_id"
                              " AND p.project_id = %(rid)s")
                    t = conn.execute(q + " WHERE lv.detector = %(det)s", {"rid": rid, "det": det}).fetchone()["t"]
                    v = t.isoformat(timespec="seconds") if t else None
                out[m] = v
        return out
    return _db_call(run)


_sum_cache: dict[tuple, tuple] = {}
_lang_cache: dict[tuple, tuple] = {}   # 4.1.13 dil durumu / dışlama özeti: anahtar → (imza, sonuç)


def _lang_sig(conn, rid: int | None) -> tuple:
    """Dil sayımlarının imzası (~0,2 sn; sayım gerçek veride 5–15 sn): dil işaretleri (eklenen / silinen), araç sonuçları,
    araştırmanın kararları ve havuzu. Değişmedikçe sonuç önbellekten."""
    r = conn.execute(
        """SELECT (SELECT max(created_at) FROM record_annotations) AS a, (SELECT count(*) FROM record_annotations) AS an,
                  (SELECT count(*) FROM lang_votes) AS v, (SELECT max(created_at) FROM lang_votes) AS vt,
                  (SELECT max(decided_at) FROM research_decisions WHERE project_id = %(r)s) AS dt,
                  (SELECT count(*) FROM research_pool WHERE project_id = %(r)s AND state = 'in') AS p""",
        {"r": rid}).fetchone()
    return tuple(r.values())


def _lang_cached(conn, key: tuple, fn):
    sig = _lang_sig(conn, key[1])
    hit = _lang_cache.get(key)
    if hit and hit[0] == sig:
        return hit[1]
    out = fn()
    _lang_cache[key] = (sig, out)
    return out


def _reclassify_lang(conn) -> int:
    """Sınıflama kuralı değiştiyse (ai_judge.RULE_VERSION) güncel sürümdeki dil önerilerinin sınıfı kayıtlı alanlardan
    yeniden hesaplanır (model yeniden sorulmaz)."""
    ver = ai_judge.prompt_version("lang")
    rows = conn.execute("""SELECT record_id, detector, value, data FROM lang_votes WHERE detector LIKE 'ai:%%' AND version = %s
                           AND COALESCE(data->>'rule_v', '') <> %s LIMIT 50000""", (ver, ai_judge.RULE_VERSION)).fetchall()
    out = []
    for r in rows:
        d = dict(r["data"] or {})
        if "ai_title" not in d and "ai_abs" not in d:
            continue
        dec, nd = ai_judge.reclassify(d, r["value"])
        out.append((Jsonb({**nd, "decision": dec}), r["record_id"], r["detector"]))
    with conn.cursor() as cur:
        cur.executemany("UPDATE lang_votes SET data = %s WHERE record_id = %s AND detector = %s", out)
    return len(out)


def _backfill(conn, kind: str) -> int:
    """Sınıflama kuralı değişince önerilerin türetilmiş alanlarını (karar, sınıf, dayanak) yeniden yazar. Modelin yanıtı
    (dil, güven, gerekçe) değişmez."""
    if kind == "lang":
        return _reclassify_lang(conn)
    rows = conn.execute("""SELECT key, decision, value, confidence, rationale FROM ai_judgments
                           WHERE kind = %s AND data = '{}'::jsonb LIMIT 20000""", (kind,)).fetchall()
    if not rows:
        return 0
    items = {x["id"]: x for x in _items(conn, kind, [r["key"] for r in rows])}
    out = []
    for r in rows:
        x = items.get(r["key"])
        if not x:
            continue
        g = None if r["decision"] in ("und", "unsure") and not r["value"] else {
            "decision": r["value"] if kind == "lang" else r["decision"], "value": r["value"],
            "confidence": r["confidence"], "rationale": r["rationale"]}
        f = ai_judge.finalize(kind, x, g)
        out.append((f["decision"], Jsonb(f["data"]), kind, r["key"]))
    with conn.cursor() as cur:
        cur.executemany("UPDATE ai_judgments SET decision = %s, data = %s WHERE kind = %s AND key = %s", out)
    return len(out)


def _lang_status(conn, research_id: int | None, det: str) -> dict:
    """Dil durumu veritabanında (300 bin adayda Python'da sayım ~2 dk sürüyordu): sıra gruplarına göre aday /
    önerisi olan, sınıf × dayanak (seçili modelin sonuçları)."""
    params = [research_id] if research_id else []
    out = {"candidates": 0, "suggested": 0, "pending": 0, "matrix": {}, "models": set(),
           "groups": {g: 0 for g in LANG_GROUPS}}
    ver = ai_judge.prompt_version("lang")
    # 3.1.10 eser başına: aday / önerisi olan eserler (temsilci kayıt; _lang_reps_sql)
    rscope = f" AND r.id IN (SELECT rx.id FROM records rx WHERE {_lang_scope('rx')})" if research_id else ""
    conn.execute("DROP TABLE IF EXISTS _lang_c")
    conn.execute(f"CREATE TEMP TABLE _lang_c ON COMMIT DROP AS {_lang_reps_sql(rscope)}", [det, ver] + params)
    for r in conn.execute("SELECT label, count(*) AS n, count(jkey) AS judged FROM _lang_c GROUP BY 1"):
        out["candidates"] += r["n"]
        out["suggested"] += r["judged"]
        out["groups"][r["label"]] = r["n"] - r["judged"]
    out["pending"] = out["candidates"] - out["suggested"]
    # yapay zekâya gönderilmeyenler (eser): kaynağın bildirdiği dil İngilizce / İngilizce dışı (karar kaynağa göre),
    # elle seçilen, desteklenmeyen dil olarak dışlanan. Araştırmada kaynak dili olan eserler zaten kapsam dışında.
    sk_scope = f" AND a.record_id IN (SELECT rx.id FROM records rx WHERE {_pool_scope_sql('rx')})" if research_id else ""
    sk = conn.execute(f"""SELECT count(DISTINCT r.work_id) FILTER (WHERE lx.record_id IS NULL AND a.label <> 'manual' AND a.data->>'declared' = 'en') AS src_en,
                                 count(DISTINCT r.work_id) FILTER (WHERE lx.record_id IS NULL AND a.label <> 'manual' AND a.data->>'declared' <> 'en') AS src_other,
                                 count(DISTINCT r.work_id) FILTER (WHERE lx.record_id IS NULL AND a.label = 'manual') AS manual,
                                 count(DISTINCT r.work_id) FILTER (WHERE lx.record_id IS NOT NULL) AS excluded
                          FROM record_annotations a JOIN records r ON r.id = a.record_id
                          LEFT JOIN record_annotations lx ON lx.record_id = a.record_id AND lx.kind = 'lang_excluded'
                          WHERE a.kind = 'lang'{sk_scope}""", params).fetchone()
    out["skipped"] = dict(sk)
    for r in conn.execute("""SELECT COALESCE(jdata->>'cat', 'undecided') AS cat, COALESCE(jdata->>'basis', 'title_only') AS basis,
                                    count(*) AS n, count(*) FILTER (WHERE jconf >= 0.9) AS high,
                                    array_agg(DISTINCT jmodel) AS models
                             FROM _lang_c WHERE jkey IS NOT NULL GROUP BY 1, 2"""):
        out["matrix"].setdefault(r["cat"], {})[r["basis"]] = {"n": r["n"], "high": r["high"]}
        out["models"].update(m[3:] for m in r["models"] or [] if m)
    conn.execute("DROP TABLE IF EXISTS _lang_c")
    out["models"] = sorted(out["models"])
    return out


def _lang_choices(research_id: int | None, sel: dict | None) -> dict:
    """Dil modelleri menüsü: Görev yönlendirme'deki üç model (yerleşik model de olabilir) + seçilmemiş yerleşik modeller,
    bu kapsamda (araştırma / kütüphane) her modelle son tarama."""
    ms = api_ai.lang_models()
    ms += [b for b in api_ai.lang_builtins() if b["id"] not in {m["id"] for m in ms}]
    scans = _last_scans(research_id, [scan_name(m) for m in ms])
    return {"model_choices": [{"id": m["id"], "name": m["name"], "model": m["model"], "cloud": m.get("cloud"),
                               "slot": m.get("slot"), "builtin": bool(m.get("builtin")),
                               "last_scan": scans[scan_name(m)]} for m in ms],
            "selected": sel["id"] if sel else None}


@router.get("/api/ai/judge/lang/models")
def lang_models_menu(research_id: int | None = None, provider: str | None = Query(None, max_length=80)):
    """4.1.13 model menüsü hemen (ağır durum sayımını beklemeden; Dil tespiti sayfası önce bunu çizer)."""
    try:
        sel = _provider("lang", provider)
    except HTTPException:
        sel = None
    return _lang_choices(research_id, sel)


@router.get("/api/ai/judge/{kind}/status")
def judge_status(kind: str, research_id: int | None = None, provider: str | None = Query(None, max_length=80),
                 group: str | None = Query(None, pattern="^(preprint|notice)$")):
    """Aday / önerisi olan / önerisi olmayan sayıları, karara ve güvene göre öneriler, sağlayıcı ve görev. Dilde
    provider: seçili model (dil görevinin karşılaştırmalı modellerinden biri; boş: model 1)."""
    _kind(kind)
    t = _ai_task()
    sel = None
    if kind == "lang":
        try:
            sel = _provider("lang", provider)
        except HTTPException:
            sel = None
    det = det_key(sel) if sel else ""
    key = (kind, research_id, det, group)

    def run():
        hit = _sum_cache.get(key)
        if hit and t is not None and time.time() - hit[0] < 60:   # görev sürerken ağır sayım her yoklamada yapılmasın
            return hit[1]
        with db.connect() as conn:
            db.apply_tuning(conn)
            _backfill(conn, kind)
            if kind == "lang":
                out = _lang_cached(conn, ("status", research_id, det), lambda: _lang_status(conn, research_id, det))
                _sum_cache[key] = (time.time(), out)
                return out
            rows = None
            bandof = _dup_bandof(conn, research_id) if kind == "dup" else {}
            keys = list(bandof) if kind == "dup" else candidates(conn, kind, research_id, group=group)
            js = _judgments(conn, kind)
        # matrix: sınıf → dayanak → {n, high (güven ≥ 0,9)}; sınıf dilde fastText / kaynakla karşılaştırma, diğerlerinde karar
        out = {"candidates": len(keys), "suggested": 0, "pending": 0, "matrix": {}, "models": set()}
        for k in keys:
            j = js.get(k)
            if not j:
                out["pending"] += 1
                continue
            out["suggested"] += 1
            out["models"].add(j["model"])
            d = j.get("data") or {}
            cat = d.get("cat") or ("undecided" if j["decision"] in ("und", "unsure") else j["decision"])
            cell = out["matrix"].setdefault(cat, {}).setdefault(d.get("basis") or "title_only", {"n": 0, "high": 0})
            cell["n"] += 1
            cell["high"] += (j["confidence"] or 0) >= 0.9
        out["models"] = sorted(m for m in out["models"] if m)
        if kind == "dup":   # olasılık bantları (yüksek / orta / düşük; araştırmada yalnızca orta); her bant ayrı karara
            bands = {b: {"total": 0, "pending": 0, "decisions": {}} for b, _ in DUP_BANDS}
            for k in keys:
                bd = bands[bandof[k]]
                bd["total"] += 1
                j = js.get(k)
                if not j:
                    bd["pending"] += 1
                    continue
                cell = bd["decisions"].setdefault(j["decision"], {"n": 0, "high": 0})
                cell["n"] += 1
                cell["high"] += (j["confidence"] or 0) >= 0.9
            out["bands"] = bands
        if rows is not None:   # önerisi olmayanlar, sıra gruplarına göre
            out["groups"] = {g: 0 for g in LANG_GROUPS}
            for k, label in rows:
                if k not in js:
                    out["groups"][label] = out["groups"].get(label, 0) + 1
        _sum_cache[key] = (time.time(), out)
        return out
    out = dict(_db_call(run))
    if kind == "lang":
        out.update(_lang_choices(research_id, sel))
    try:
        p = sel or api_ai.provider(task=ROUTE[kind])
        out["provider"] = {"name": p["name"], "model": p.get("model"), "cloud": p.get("cloud"), "allow_data": p.get("allow_data"),
                           "rpd": p.get("rpd"), "ctx": ai.ctx_tokens(p), "used_today": _db_call(api_ai.gateway.used_today, p["id"])}
    except HTTPException as e:
        out["provider"], out["provider_error"] = None, e.detail
    mine = t if t and _params(t).get("kind") == kind else None
    if not mine:
        mine = max((j for j in scan_jobs.values() if j.kind == "ai_judge" and _params(j).get("kind") == kind),
                   key=lambda j: j.started, default=None)
    out["task"] = mine.snapshot() if mine else None
    out["interrupted"] = None if t and mine is t else api_ai.interrupted("ai_judge", lambda pr: pr.get("kind") == kind)
    out["task_other"] = bool(t and _params(t).get("kind") != kind)
    out["batch_default"] = ai_judge.BATCH[kind][1 if (out.get("provider") or {}).get("cloud") else 0]
    out["batch_max"] = ai_judge.BATCH_MAX[kind]
    out["cats"] = ai_judge.LANG_CATS if kind == "lang" else (
        {k: pubtypes.FORMATS[k][0] for k in ai_judge.PUBTYPE_FORMATS} if kind == "pubtype" else {})
    out["actions"] = ai_judge.LANG_ACTION if kind == "lang" else {}   # sınıfın önerdiği eylem (dışla / tut)
    out["applicable"] = list(ai_judge.APPLICABLE_CATS) if kind == "lang" else list(ai_judge.DECISIONS[kind])
    out["basis_labels"] = ai_judge.BASIS
    try:
        out["speed"] = api_ai.speed(kind, sel or api_ai.provider(task=ROUTE[kind]))
    except HTTPException:
        out["speed"] = None
    return out


@router.get("/api/ai/judge/{kind}/items")
def judge_items(kind: str, keys: str = Query(..., max_length=20000), provider: str | None = Query(None, max_length=80)):
    """Gösterilen öğelerin önerileri (anahtarlar virgülle; dilde seçili modelin)."""
    _kind(kind)
    ks = [k.strip() for k in keys.split(",") if k.strip()][:500]
    det = det_key(_provider("lang", provider)) if kind == "lang" else None

    def run():
        with db.connect() as conn:
            js = _judgments(conn, kind, ks, det)
        ver = ai_judge.prompt_version(kind)   # dilde eski (başlık / özet ayrımı olmayan) öneriler gösterilmez
        return {k: v for k, v in js.items() if kind != "lang" or v.get("prompt_version") == ver}
    return {"items": _db_call(run)}


class JudgeIn(BaseModel):
    limit: int | None = Field(None, ge=1, le=200_000)
    batch: int | None = Field(None, ge=1, le=25)
    research_id: int | None = None
    provider: str | None = Field(None, max_length=80)   # dilde seçilen model (karşılaştırmalı modellerden biri)
    group: str | None = Field(None, pattern="^(preprint|notice)$")   # ilişkilerde araştırma adımının grubu


@router.post("/api/ai/judge/{kind}")
def judge_start(kind: str, body: JudgeIn):
    _kind(kind)
    p = _provider(kind, body.provider)
    if p.get("cloud") and not p.get("allow_data"):
        raise HTTPException(409, f"“{p['name']}” bulut sağlayıcısına kayıt verisi gönderme onayı verilmemiş (Admin > Ayarlar > Yapay zekâ).")
    running = _ai_task()
    if running:
        if _params(running).get("kind") != kind:
            raise HTTPException(409, "Başka bir yapay zekâ öneri görevi sürüyor; bitmesini bekleyin.")
        return {"task": running.snapshot()}
    batch = min(ai_judge.BATCH_MAX[kind], body.batch or ai_judge.BATCH[kind][1 if p.get("cloud") else 0])
    api_ai.drop_interrupted("ai_judge", lambda pr: pr.get("kind") == kind)
    chain = api_ai.chain_ids(ROUTE[kind])
    if chain["main"] != p["id"]:   # dilde seçilen model ana model olur; aynı modeldeki üst kademe / ikinci hakem atlanır
        chain = {"main": p["id"], **{k: (v if v != p["id"] else None) for k, v in chain.items() if k != "main"}}
    snap = _start_task("ai_judge", {"kind": kind, "provider": p["id"], "chain": chain,
                                    "limit": body.limit, "batch": batch, "research_id": body.research_id,
                                    "group": body.group},
                       detail=f"Yapay zekâ {LABEL[kind]} ({p['name']} · {p['model']})", log=True)
    return {"task": snap}


@router.post("/api/ai/judge/{kind}/resume")
def judge_resume(kind: str):
    """Yarıda kalan görevi (uygulama / bilgisayar yeniden başladı) kaldığı yerden sürdürür."""
    _kind(kind)
    running = _ai_task()
    if running:
        if _params(running).get("kind") != kind:
            raise HTTPException(409, "Başka bir yapay zekâ öneri görevi sürüyor; bitmesini bekleyin.")
        return {"task": running.snapshot()}
    return {"task": api_ai.resume_interrupted("ai_judge", lambda pr: pr.get("kind") == kind)}


@task("ai_judge")
def _task_ai_judge(params, progress, cancelled, state):
    """Önerisi olmayan adayları yapay zekâya sorar; öneriler ai_judgments'a. İdempotent (önerisi olan atlanır);
    dakikalık sınırda bekler, günlük sınırda durur, art arda FAILS_MAX hatada durur; bitince yerel model boşaltılır."""
    kind, rid = params["kind"], params.get("research_id")
    ch = api_ai.chain(params.get("chain") or {"main": params["provider"]})   # ana, üst kademe, ikinci hakem
    p = ch["main"]
    det = det_key(p) if kind == "lang" else None
    t0, done, fails, stop = time.time(), int(state.get("done") or 0), 0, None
    progress("Sorulacak öğeler belirleniyor", done, 0)
    with db.connect() as conn:
        db.apply_tuning(conn)
        keys = candidates(conn, kind, rid, det, params.get("group"))
        have = {k for k, j in _judgments(conn, kind, keys, det).items() if j.get("prompt_version") == ai_judge.prompt_version(kind)}
    queue = [k for k in keys if k not in have]
    if params.get("limit"):
        queue = queue[:max(0, params["limit"] - done)]
    total, batch = done + len(queue), max(1, int(params.get("batch") or 1))
    spec = ai_judge.spec(kind)
    per = ai_judge.per_item(kind, ai.input_budget(p, spec.item_tokens * batch + 100) - len(spec.full_system()), batch)
    waited, first, kappa = 0, True, []   # bağlantı kesintisinde toplam bekleme (sn); ikili hakem karar çiftleri
    while queue and not cancelled():
        api_ai.pace(p, progress, cancelled, done, total, first)   # istekler arası bekleme, çalışma saatleri
        first = False
        if cancelled():
            break
        progress(f"Yapay zekâ önerileri hazırlanıyor ({LABEL[kind]})", done, total)
        with db.connect() as conn:
            items = _items(conn, kind, queue[:batch])
        if not items:
            del queue[:batch]
            total = done + len(queue)
            continue
        try:
            r = ai_layer.run(api_ai.gateway, ch, spec, [ai_judge.ask_item(kind, x, per) for x in items], api_ai.cache,
                             keep_alive=ai.KEEP_ALIVE_TASK)
            got = r["results"]
            if r["asked"] and not api_ai.guard_slow(kind, p, r["duration_s"], r["asked"], progress, cancelled, done, total):
                api_ai.record_speed(kind, p, r["duration_s"], r["asked"])
        except ai.ConnectError as e:   # Ollama kapalı / uykudan uyanma: durmadan bekler (en çok WAIT_MAX)
            if waited >= WAIT_MAX:
                stop = f"Sağlayıcıya {WAIT_MAX // 60} dakikadır bağlanılamıyor: {e}"
                break
            progress("Sağlayıcıya bağlanılamıyor (Ollama açık mı?); 1 dk sonra yeniden denenecek", done, total)
            for _ in range(60):
                if cancelled():
                    break
                time.sleep(1)
            waited += 60
            continue
        except ai.LimitReached as e:
            if e.retry_after is None:
                stop = str(e)
                break
            progress(f"Dakikalık istek sınırı: {int(e.retry_after)} sn bekleniyor", done, total)
            end = time.time() + e.retry_after
            while time.time() < end and not cancelled():
                time.sleep(1)
            continue
        except ai.AIError as e:
            fails += 1
            if fails >= FAILS_MAX:
                stop = f"Art arda {FAILS_MAX} istek başarısız oldu: {e}"
                break
            time.sleep(min(30, 2 ** fails))
            continue
        fails, waited = 0, 0
        kappa += r["pairs"]
        if kind == "lang":   # model başına sonuç (lang_votes); yanıtı üst kademe verse de seçili modelin sütununa yazılır
            rows = [(x["record_id"], det, f["value"] or "und", f["confidence"], (f["data"] or {}).get("ai_title"),
                     (f["data"] or {}).get("ai_abs"), ai_judge.prompt_version(kind),
                     Jsonb({**f["data"], "decision": f["decision"], "rationale": f["rationale"] or "", "provider": p["id"],
                            "answered_by": (g or {}).get("model") or p["model"]}))
                    for x in items for g in [got.get(x["id"])] for f in [ai_judge.finalize(kind, x, g)]]
            with db.connect() as conn, conn.cursor() as cur:
                cur.executemany("""INSERT INTO lang_votes (record_id, detector, value, confidence, title, abstract, version, data)
                                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                                   ON CONFLICT (record_id, detector) DO UPDATE SET value = EXCLUDED.value,
                                   confidence = EXCLUDED.confidence, title = EXCLUDED.title, abstract = EXCLUDED.abstract,
                                   version = EXCLUDED.version, data = EXCLUDED.data, created_at = now()""", rows)
            done += len(rows)
            state["done"] = done
            del queue[:batch]
            total = done + len(queue)
            continue
        rows = [(kind, x["id"], x["record_id"], f["decision"], f["value"], f["confidence"], f["rationale"], p["id"],
                 (g or {}).get("model") or p["model"], ai_judge.prompt_version(kind), Jsonb(f["data"]))
                for x in items for g in [got.get(x["id"])] for f in [ai_judge.finalize(kind, x, g)]]
        with db.connect() as conn, conn.cursor() as cur:
            cur.executemany("""INSERT INTO ai_judgments (kind, key, record_id, decision, value, confidence, rationale, provider,
                               model, prompt_version, data) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                               ON CONFLICT (kind, key) DO UPDATE SET record_id = EXCLUDED.record_id,
                               decision = EXCLUDED.decision, value = EXCLUDED.value, confidence = EXCLUDED.confidence,
                               rationale = EXCLUDED.rationale, provider = EXCLUDED.provider, model = EXCLUDED.model,
                               prompt_version = EXCLUDED.prompt_version, data = EXCLUDED.data, created_at = now()""", rows)
        done += len(rows)
        state["done"] = done
        del queue[:batch]
        total = done + len(queue)
    progress("Yapay zekâ önerileri hazırlandı", done, total)
    api_ai.unload_chain(ch)
    if kind == "lang" and done:   # bu kapsamda (araştırma / kütüphane) bu modelle son tarama
        from datetime import datetime, timezone
        _db_call(db.set_state, SCAN_KEY.format(rid=rid or 0, model=p["model"]), datetime.now(timezone.utc).isoformat(timespec="seconds"))
    _sum_cache.clear()
    if stop and not done:
        raise RuntimeError(stop)
    return {"summary": f"{done} / {total} öğeye yapay zekâ önerisi hazırlandı." + (f" {stop}" if stop else ""),
            "done": done, "total": total, "stopped": stop, "duration_s": round(time.time() - t0, 1),
            "cancelled": cancelled(), "model": p["model"], "upper": (ch["upper"] or {}).get("model"),
            "second": (ch["second"] or {}).get("model"), "kappa": ai_layer.kappa(kappa), "pairs": len(kappa)}


class ApplyIn(BaseModel):
    keys: list[str] = Field(default=[], max_length=APPLY_MAX)    # boş: süzgece uyan tüm açık öneriler
    decision: str | None = Field(None, max_length=20)            # karar (ilişki: confirm / dismiss; mükerrer: same / different)
    basis: str | None = Field(None, pattern="^(title_only|title_abstract)$")   # boş: ikisi de
    band: str | None = Field(None, pattern="^(high|mid|low)$")                 # mükerrer: olasılık bandı
    min_confidence: float = Field(0, ge=0, le=1)
    max_confidence: float | None = Field(None, gt=0, le=1)   # yalnızca güveni bunun altında kalanlar (ör. < %90)
    research_id: int | None = None
    group: str | None = Field(None, pattern="^(preprint|notice)$")      # ilişki: araştırma adımının grubu


@router.post("/api/ai/judge/{kind}/apply")
def judge_apply(kind: str, body: ApplyIn):
    """Önerileri kullanıcının işlemi olarak uygular (yalnızca hâlâ karar bekleyen öğelerde). 4.4.10 dilde öneriler
    burada uygulanmaz: geçerli dil Dil tespiti panelinde araçların uzlaşısıyla kaydedilir (api_languages.decide)."""
    _kind(kind)
    if kind == "lang":
        raise HTTPException(422, "Dil önerileri burada uygulanmaz; geçerli dili Dil tespiti panelinde (öneri dili) kaydedin.")
    if not body.keys and not body.decision:
        raise HTTPException(422, "Uygulanacak öneri türünü seçin.")
    if kind == "dup" and GRAPH_LOCK.locked():
        raise HTTPException(409, "Eserleri değiştiren bir iş sürüyor (mükerrer / ilişki taraması); bitince yeniden deneyin.")

    def pick():
        with db.connect() as conn:
            db.apply_tuning(conn)
            keys = body.keys or candidates(conn, kind, body.research_id, None, body.group)
            open_ = set(candidates(conn, kind, body.research_id, None, body.group)) if body.keys else set(keys)
            js = _judgments(conn, kind, [k for k in keys if k in open_])
            bandof = _dup_bandof(conn, body.research_id) if kind == "dup" and body.band else None
        out = []
        for k in keys:
            if bandof is not None and bandof.get(k) != body.band:
                continue
            j = js.get(k)
            if not j or (j["confidence"] or 0) < body.min_confidence or j["decision"] in ("und", "unsure"):
                continue
            if body.max_confidence is not None and (j["confidence"] or 0) >= body.max_confidence:
                continue
            d = j.get("data") or {}
            if body.basis and d.get("basis") != body.basis:
                continue
            if body.decision and j["decision"] != body.decision:
                continue
            out.append((k, j))
        return out
    allp = _db_call(pick)
    picked = allp[:APPLY_MAX]   # 4.4.8 kalanı "remaining" ile bildirilir: arayüz "Tümünü uygula"da yeniden ister
    if not picked:
        raise HTTPException(404, "Uygulanacak öneri bulunamadı.")
    models = sorted({j["model"] for _, j in picked if j["model"]})
    if kind == "pubtype":
        changed = _db_call(_apply_pubtype, picked)
        log_event("events", "pubtype_ai_apply", f"Yayın türü yapay zekâ önerisiyle: {changed} eser",
                  {"works": [int(k) for k, _ in picked][:200], "models": models,
                   "types": {t: sum(j["decision"] == t for _, j in picked) for t in {j["decision"] for _, j in picked}}})
        _sum_cache.clear()
        _pubtype_cache.clear()
        return {"changed": changed, "picked": len(picked), "remaining": len(allp) - len(picked)}
    if kind == "relation":
        ids = {d: [int(k) for k, j in picked if j["decision"] == d] for d in ("confirm", "dismiss")}

        def upd():
            n = 0
            with db.connect() as conn:
                for d, st in (("confirm", "confirmed"), ("dismiss", "dismissed")):
                    if ids[d]:
                        n += conn.execute("UPDATE relations SET status = %s, updated_at = now() WHERE id = ANY(%s) "
                                          "AND status = 'suggested'", (st, ids[d])).rowcount
            return n
        changed = _db_call(upd)
        log_event("events", "relations_ai_apply", f"İlişki önerileri yapay zekâ önerisiyle: {len(ids['confirm'])} onay, "
                  f"{len(ids['dismiss'])} ret", {"ids": [int(k) for k, _ in picked][:200], "models": models})
    else:
        changed = 0
        for k, j in picked:
            a, b = (int(x) for x in k.split("-"))
            try:
                _db_call(db.link if j["decision"] == "same" else db.dismiss, a, b)
                changed += 1
            except KeyError:
                continue
        log_event("events", "dup_ai_apply", f"Mükerrer önerileri yapay zekâ önerisiyle: {changed} çift "
                  f"({sum(j['decision'] == 'same' for _, j in picked)} aynı eser, "
                  f"{sum(j['decision'] == 'different' for _, j in picked)} mükerrer değil)",
                  {"pairs": [k for k, _ in picked][:200], "models": models}, "warn")
    _sum_cache.clear()
    return {"changed": changed, "picked": len(picked), "remaining": len(allp) - len(picked)}


def _apply_pubtype(picked: list[tuple[str, dict]]) -> int:
    """Önerilen yayın türü eserin türü olarak elle düzeltme kaydıyla yazılır (temsilci kayda; kaynaktaki değer
    korunur, Kayıt ayrıntısından geri alınabilir). Eser artık önerinin sorulduğu esere ait değilse atlanır."""
    with db.connect() as conn:
        cur = {r["id"]: r for r in conn.execute("SELECT id, work_id, type_label FROM records WHERE id = ANY(%s)",
                                                ([j["record_id"] for _, j in picked],))}
    n = 0
    for k, j in picked:
        rec, label = cur.get(j["record_id"]), (pubtypes.FORMATS.get(j["decision"]) or (None,))[0]
        if not rec or not label or rec["work_id"] != int(k):
            continue
        n += db.apply_edits([rec["id"]], {"type_label": label}, {rec["id"]: {"type_label": rec["type_label"]}})
    return n


# Kütüphane özeti (Admin > Ayarlar > Yayın türleri > Belirsiz türler): türü güvenilir bilinmeyen eserler, kaynağa ve
# kaynağın verdiği türe göre; "Diğer"e düşenler kaynağın kendi etiketiyle (eşlemesi düzeltilebilir). Büyük kütüphanede
# ~1 dk: kalıcı önbellekte imzasıyla (api_research._saved gibi), arayüz bölüm açılınca ister.
@router.get("/api/types/uncertain")
def types_uncertain(research_id: int | None = None):
    def run():
        with db.connect() as conn:
            db.apply_tuning(conn)
            sig = json.dumps(_pubtype_sig(conn, research_id), default=str)
            key = f"cache:types_uncertain:{research_id or 0}"
            try:
                hit = json.loads(db.get_state(key) or "null")
            except ValueError:
                hit = None
            if hit and hit.get("sig") == sig:
                return hit["value"]
            works = _pubtype_works(conn, research_id)
            conn.execute("CREATE TEMP TABLE pt_works (work_id bigint PRIMARY KEY) ON COMMIT DROP")
            with conn.cursor() as cur, cur.copy("COPY pt_works (work_id) FROM STDIN") as cp:
                for w in works:
                    cp.write_row((w,))
            conn.execute("ANALYZE pt_works")
            by_type = [dict(r) for r in conn.execute(
                """SELECT r.source, COALESCE(r.type_label, '') AS type_label, count(DISTINCT r.work_id) AS works
                   FROM records r JOIN pt_works u ON u.work_id = r.work_id GROUP BY 1, 2 ORDER BY 3 DESC, 1, 2""")]
            other = [dict(r) for r in conn.execute(
                """SELECT r.source, COALESCE(NULLIF(r.meta->>'source_type', ''), '?') AS source_label,
                          count(DISTINCT r.work_id) AS works
                   FROM records r JOIN pt_works u ON u.work_id = r.work_id
                   WHERE r.type_label IS NULL OR r.type_label = %s GROUP BY 1, 2 ORDER BY 3 DESC, 1, 2 LIMIT 200""",
                (pubtypes.FORMATS["other"][0],))]
            value = {"works": len(works), "by_type": by_type, "other_labels": other}
            db.set_state(key, json.dumps({"sig": sig, "value": value}, default=str))
            return value
    return _db_call(run)


# --- dil: tut / dışla ve desteklenmeyen dil listesi (2.6.11: yalnızca İngilizce) -----------------------------
# Dışlanan kayıt silinmez: record_annotations 'lang_excluded' (value = dil, label = kural: src | ai | manual) ile
# işaretlenir; Kütüphane'de varsayılan gizlenir, araştırmalarda m. Dil tespiti aşamasında dışlanır. Geri alınabilir.

def _exclude_rows(conn, rows: list[tuple[int, str, str, dict]]) -> int:
    """rows: (kayıt, dil, kural, veri). Zaten dışlanmış kayıt atlanır."""
    with conn.cursor() as cur:
        cur.executemany("""INSERT INTO record_annotations (record_id, kind, value, label, data, origin)
                           SELECT %s, 'lang_excluded', %s, %s, %s, 'rule'
                           WHERE NOT EXISTS (SELECT 1 FROM record_annotations WHERE record_id = %s AND kind = 'lang_excluded')""",
                        [(rid, lang or "und", rule, Jsonb(data), rid) for rid, lang, rule, data in rows])
    if len(rows) >= 500:   # toplu işaretten sonra istatistik tazelenir (planlayıcı 1 satır sanıp sorgular 10 sn sürüyordu)
        conn.execute("ANALYZE record_annotations")
    return len(rows)


_excl_cache: dict = {}


def _excl_scope(alias: str, research_id: int | None) -> tuple[str, list]:
    return (f" AND {alias} IN (SELECT rx.id FROM records rx WHERE {_pool_scope_sql('rx')})", [research_id]) if research_id else ("", [])


def _exclusion_candidates(conn, rule: str, research_id: int | None) -> list[tuple[int, str, dict]]:
    """Kurala uyan, henüz dışlanmamış ve elle karar verilmemiş kayıtlar: (kayıt, dil, veri). src_other =
    kaynağın bildirdiği dil İngilizce değil (kesin; araştırmada otomatik elemede onaysız uygulanır)."""
    ascope, asp = _excl_scope("a.record_id", research_id)
    return [(r["id"], r["src"], {"src": r["src"], "ft": r["ft"]}) for r in conn.execute(
        f"""SELECT a.record_id AS id, a.value AS ft, a.data->>'declared' AS src FROM record_annotations a
            WHERE a.kind = 'lang' AND a.label <> 'manual' AND (a.data->>'declared') IS NOT NULL AND a.data->>'declared' <> 'en'
              AND {NOT_EXCLUDED.format(r="a.record_id")}{ascope}""", asp)]


RULES = ("src_other",)


@router.get("/api/languages/exclusions")
def exclusions_summary(research_id: int | None = None):
    """Desteklenmeyen dil: kurala uyan adaylar (kaynağın dili İngilizce değil), dile göre; dışlanmış kayıtlar."""
    def run():
        with db.connect() as conn:
            db.apply_tuning(conn)
            return _lang_cached(conn, ("excl", research_id), lambda: _exclusions(conn, research_id))
    return _db_call(run)


def _exclusions(conn, research_id: int | None) -> dict:
    """Desteklenmeyen dil özeti (kural adayları dile göre, dışlanmışlar)."""
    out = {}
    for rule in RULES:
        rows = _exclusion_candidates(conn, rule, research_id)
        by: dict[str, int] = {}
        for _, lang, _ in rows:
            by[lang or "und"] = by.get(lang or "und", 0) + 1
        out[rule] = {"n": len(rows), "by_lang": dict(sorted(by.items(), key=lambda x: -x[1]))}
    scope, sp = _excl_scope("a.record_id", research_id)
    ex = conn.execute(f"""SELECT a.value, count(*) AS n FROM record_annotations a WHERE a.kind = 'lang_excluded'{scope}
                          GROUP BY 1 ORDER BY 2 DESC""", sp).fetchall()
    out["excluded"] = {"n": sum(r["n"] for r in ex), "by_lang": {r["value"]: r["n"] for r in ex},
                       "works": conn.execute(f"""SELECT count(DISTINCT x.work_id) AS n FROM record_annotations a
                           JOIN records x ON x.id = a.record_id WHERE a.kind = 'lang_excluded'{scope}""", sp).fetchone()["n"]}
    return out


class ExclusionIn(BaseModel):
    rule: str = Field(pattern="^src_other$")
    research_id: int | None = None


@router.post("/api/languages/exclusions/apply")
def exclusions_apply(body: ExclusionIn):
    """Kurala uyan kayıtları tek onayla desteklenmeyen dil olarak dışlar (Kütüphane'de gizlenir)."""
    def run():
        with db.connect() as conn:
            db.apply_tuning(conn)
            rows = _exclusion_candidates(conn, body.rule, body.research_id)
            if not rows:
                return 0, rows
            return _exclude_rows(conn, [(rid, lang, "src", data) for rid, lang, data in rows]), rows
    n, rows = _db_call(run)
    if not rows:
        raise HTTPException(404, "Bu kurala uyan kayıt yok.")
    log_event("events", "language_excluded", f"Desteklenmeyen dil: {n} kayıt dışlandı (kaynağın bildirdiği dil İngilizce değil)",
              {"records": [r[0] for r in rows][:200], "rule": body.rule}, "warn")
    _sum_cache.clear()
    return {"changed": n, "picked": len(rows)}


class UndoIn(BaseModel):
    record_ids: list[int] = Field(default=[], max_length=100_000)
    all: bool = False
    research_id: int | None = None


@router.post("/api/languages/exclusions/undo")
def exclusions_undo(body: UndoIn):
    """Desteklenmeyen dil işaretini kaldırır (kayıtlar yeniden görünür)."""
    if not body.record_ids and not body.all:
        raise HTTPException(422, "Kayıt seçin.")

    def run():
        with db.connect() as conn:
            if body.record_ids:
                return conn.execute("DELETE FROM record_annotations WHERE kind = 'lang_excluded' AND record_id = ANY(%s)",
                                    (body.record_ids,)).rowcount
            scope, sp = _excl_scope("record_id", body.research_id)
            return conn.execute(f"DELETE FROM record_annotations WHERE kind = 'lang_excluded'{scope}", sp).rowcount
    n = _db_call(run)
    log_event("events", "language_exclusion_undo", f"Desteklenmeyen dil işareti kaldırıldı: {n} kayıt",
              {"records": body.record_ids[:200], "all": body.all})
    _sum_cache.clear()
    return {"changed": n}


# --- sınıf / kural listeleri: sayıların arkasındaki kayıtlar (2.6.9, açılır pencerede) -------------------------------

def _rec_info(conn, ids: list[int]) -> dict[int, dict]:
    return {r["id"]: dict(r) for r in conn.execute(
        """SELECT r.id, r.title, r.year, r.source, r.container, r.language, r.type_label, a.value AS detected, a.data->>'declared' AS declared
           FROM records r LEFT JOIN record_annotations a ON a.record_id = r.id AND a.kind = 'lang' WHERE r.id = ANY(%s)""", (ids,))}


@router.get("/api/ai/judge/{kind}/records")
def judge_records(kind: str, cat: str | None = Query(None, max_length=40), basis: str | None = Query(None, max_length=20),
                  band: str | None = Query(None, max_length=10), research_id: int | None = None,
                  conf: str | None = Query(None, pattern="^(high|low)$"), provider: str | None = Query(None, max_length=80),
                  page: int = Query(1, ge=1), page_size: int = Query(25, ge=1, le=100),
                  group: str | None = Query(None, pattern="^(preprint|notice)$")):
    """Sınıfa (dilde kural sınıfı, diğerlerinde karar; mükerrer bantlarında "pending" = önerisi olmayanlar), karar
    dayanağına ve güvene (high = güven ≥ %90, low = altı) göre öneriler ve kayıtları."""
    _kind(kind)
    det = det_key(_provider("lang", provider)) if kind == "lang" else None

    def run():
        with db.connect() as conn:
            db.apply_tuning(conn)
            if kind == "lang":
                cond, params = ["j.detector = %s", "j.version = %s", LANG_CAND.format(r="j.record_id")], [det, ai_judge.prompt_version("lang")]
                if cat:
                    cond.append("j.data->>'cat' = %s")
                    params.append(cat)
                if basis:
                    cond.append("j.data->>'basis' = %s")
                    params.append(basis)
                if conf:
                    cond.append(f"COALESCE(j.confidence, 0) {'>=' if conf == 'high' else '<'} {HIGH}")
                if research_id:
                    cond.append(f"j.record_id IN (SELECT rx.id FROM records rx WHERE {_lang_scope('rx')})")
                    params.append(research_id)
                where = " AND ".join(cond)
                base = f"FROM lang_votes j JOIN record_annotations a ON a.record_id = j.record_id AND a.kind = 'lang' WHERE {where}"
                total = conn.execute(f"SELECT count(*) AS n {base}", params).fetchone()["n"]
                rows = conn.execute(f"SELECT j.record_id {base} ORDER BY j.record_id LIMIT %s OFFSET %s",
                                    params + [page_size, (page - 1) * page_size]).fetchall()
                js = _lang_votes(conn, det, [str(r["record_id"]) for r in rows])
                info = _rec_info(conn, [r["record_id"] for r in rows])
                return {"total": total, "items": [{"key": str(r["record_id"]), "judgment": {k: js[str(r["record_id"])][k] for k in ("decision", "value", "confidence", "rationale", "model", "data")},
                                                   "records": [info.get(r["record_id"])]} for r in rows if str(r["record_id"]) in js]}
            bandof = _dup_bandof(conn, research_id) if kind == "dup" else {}
            keys = list(bandof) if kind == "dup" else candidates(conn, kind, research_id, group=group)
            js = _judgments(conn, kind, keys)
            sel = []
            for k in keys:
                if band and bandof.get(k) != band:
                    continue
                j = js.get(k)
                if not j:
                    # cat verilmeden bant listesi önerisi olmayanları da gösterir (cat = pending: yalnızca onları)
                    if kind != "dup" or conf or (cat and cat != "pending"):
                        continue
                    sel.append((k, None))
                    continue
                if cat == "pending":
                    continue
                d = j.get("data") or {}
                if cat and (d.get("cat") or j["decision"]) != cat or basis and d.get("basis") != basis:
                    continue
                if conf and ((j["confidence"] or 0) >= HIGH) != (conf == "high"):
                    continue
                sel.append((k, j))
            chunk = sel[(page - 1) * page_size: page * page_size]
            if kind == "relation":
                rels = {r["id"]: r for r in conn.execute("SELECT id, kind, earlier_id, later_id FROM relations WHERE id = ANY(%s)",
                                                         ([int(k) for k, _ in chunk],))}
                ids = [x for r in rels.values() for x in (r["earlier_id"], r["later_id"])]
                pair = lambda k: (rels[int(k)]["earlier_id"], rels[int(k)]["later_id"]) if int(k) in rels else (None, None)
            elif kind == "pubtype":   # eser → temsilci kayıt (öneri varsa sorulan kayıt)
                reps = {w: r["id"] for w, r in _pubtype_reps(conn, [int(k) for k, _ in chunk]).items()}
                ids = [(j or {}).get("record_id") or reps.get(int(k)) for k, j in chunk]
                ids = [i for i in ids if i]
                pair = lambda k: ((dict(chunk).get(k) or {}).get("record_id") or reps.get(int(k)),)
            else:
                ids = [int(x) for k, _ in chunk for x in k.split("-")]
                pair = lambda k: tuple(int(x) for x in k.split("-"))
            info = _rec_info(conn, ids)
            return {"total": len(sel), "items": [{"key": k,
                                                  "judgment": {x: j.get(x) for x in ("decision", "value", "confidence", "rationale", "model", "data")} if j else None,
                                                  "records": [info.get(i) for i in pair(k) if i]} for k, j in chunk]}
    return _db_call(run)


@router.get("/api/languages/exclusions/records")
def exclusion_records(rule: str = Query(pattern="^(src_other|excluded)$"), research_id: int | None = None,
                      page: int = Query(1, ge=1), page_size: int = Query(25, ge=1, le=100)):
    """Desteklenmeyen dil kurallarına uyan (ya da dışlanmış) kayıtlar."""
    def run():
        with db.connect() as conn:
            db.apply_tuning(conn)
            if rule == "excluded":
                scope, sp = _excl_scope("a.record_id", research_id)
                rows = [(r["record_id"], r["value"], dict(r["data"] or {})) for r in conn.execute(
                    f"SELECT a.record_id, a.value, a.data FROM record_annotations a WHERE a.kind = 'lang_excluded'{scope} ORDER BY 1", sp)]
            else:
                rows = sorted(_exclusion_candidates(conn, rule, research_id))
            chunk = rows[(page - 1) * page_size: page * page_size]
            info = _rec_info(conn, [r[0] for r in chunk])
            return {"total": len(rows), "items": [{"key": str(rid), "lang": lang, "data": data, "records": [info.get(rid)]}
                                                  for rid, lang, data in chunk]}
    return _db_call(run)
