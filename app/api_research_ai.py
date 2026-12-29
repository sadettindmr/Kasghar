"""Araştırma sihirbazında yapay zekâ: d. anahtar kelime / sorgu önerisi, j. anahtar kelime taramasının yapay zekâ
bandında (kısmi eşleşmeler, en benzer Bilgisiz dilim) ve p. başlık-özet taramasında karar önerisi, j. kaçak denetimi
örnekleminde ikinci görüş ve kaçan eserlerden terim önerisi, s. tam metin taramasında ölçüt başına karar önerisi (4.2.3;
tam metnin ilgili bölümleri ft_passages ile) (kalıcı görev ai_screen). İstemler ve doğrulama ai_tasks.py'de; sağlayıcı seçimi Admin > Ayarlar > Yapay zekâ >
Görev yönlendirme (api_ai.provider). Öneriler karar değildir: kullanıcı uygulayınca karar olarak yazılır."""

from __future__ import annotations

import time

from fastapi import APIRouter, HTTPException, Query
from psycopg.types.json import Jsonb
from pydantic import BaseModel, Field

import ai
import ai_layer
import ai_tasks
import api_ai
import ft_passages
import research
import topic_sim
from api_research import (_after_decision, _event, _kw_criteria, _kw_screen, _load, _recompute_auto, _rep_cte,
                          _stage_join, _stage_summary)
from core import _db_call, _start_task, scan_jobs, task
from db import db

router = APIRouter()
# yapay zekâ önerisi açık aşamalar → adım (ft: s. tam metin taraması, 4.2.3). topic: j. anahtar kelime taramasının yapay
# zekâ bandı (adaylar ölçütlerden hesaplanır; açık = kullanıcı kararı olmayan); leak (4.1.5): j. kaçak denetimi
# örneklemi (ikinci görüş: karar yazılmaz, işaretleri kullanıcı koyar)
# simai (4.3.2): n. konu benzerliğinin eşik bandı (adaylar kaydedilmiş eşiklerden; açık = kullanıcı kararı olmayan;
# kararlar aşama sim'e yazılır)
AI_STAGES = {"ta": "ta_screen", "ft": "ft_screen", "topic": "topic_screen", "leak": "topic_screen", "simai": "topic_ai"}
AI_TASKS = {"ta": "ta_screen", "ft": "ft_screen", "topic": "topic_screen", "leak": "topic_leak",   # görev yönlendirme anahtarı
            "simai": "sim_judge"}
BATCH_MAX = 10
FAILS_MAX = 5                            # art arda başarısız istek: görev durur


def _provider(task_key: str) -> dict:
    p = api_ai.provider(task=task_key)
    if not p.get("model"):
        raise HTTPException(409, f"“{p['name']}” sağlayıcısında model seçilmemiş (Admin > Ayarlar > Yapay zekâ).")
    return p


def _pinfo(p: dict) -> dict:
    return {"id": p["id"], "name": p["name"], "model": p.get("model"), "cloud": p.get("cloud"),
            "allow_data": p.get("allow_data"), "rpm": p.get("rpm"), "rpd": p.get("rpd"), "ctx": ai.ctx_tokens(p),
            "used_today": _db_call(api_ai.gateway.used_today, p["id"])}


def _step_data(rows: dict, step: str) -> dict:
    return (rows.get(step) or {}).get("data") or {}


# --- e. anahtar kelime ve arama sorgusu önerisi ----------------------------------------------------------------------

class KeywordsIn(BaseModel):
    groups: list[dict] = Field(default=[], max_length=12)   # mevcut taslak (geliştirilsin)


@router.post("/api/research/{pid}/ai/keywords")
def ai_keywords(pid: int, body: KeywordsIn):
    """b. ve c. adımlarından kavram grupları, eş anlamlılar ve MeSH önerisi (tek istek; kayıt verisi gönderilmez)."""
    def ctx():
        with db.connect() as conn:
            _, rows = _load(conn, pid)
            return _step_data(rows, "topic"), research.protocol(_step_data(rows, "question"))
    topic, question = _db_call(ctx)
    if not (topic.get("topic") or question.get("question")):
        raise HTTPException(422, "Önce b. Konu ve başlık ile c. Araştırma sorusu adımlarını doldurun.")
    p = _provider("keywords")
    try:
        r = api_ai.gateway.call(p, ai_tasks.keywords_prompt(topic, question, body.groups, research.QUERY_MAX), "keywords",
                                system=ai_tasks.keywords_system(), max_tokens=ai_tasks.KEYWORDS_MAX_TOKENS,
                                schema=ai_layer.provider_schema(ai_tasks.KEYWORDS_SCHEMA), temperature=0)
        out = ai_tasks.parse_keywords(r["text"])
    except ai.AIError as e:
        raise HTTPException(502, str(e))

    def log():
        with db.connect() as conn:
            _event(conn, pid, "keywords", "ai_suggest", {"provider": p["name"], "model": p["model"],
                                                         "groups": len(out["groups"]), "prompt_version": ai_tasks.PROMPT_VERSION})
    _db_call(log)
    # model sınırı aşan sorgu önerebilir: en çok terimli grupların son terimleri çıkarılır, kullanıcıya gösterilir
    groups, dropped = research.fit_groups(out["groups"])
    return {**out, "groups": groups, "dropped": dropped, "query_max": research.QUERY_MAX,
            "provider": p["name"], "model": p["model"], "duration_s": r["duration_s"]}


# --- 4.1.5 j. kaçak denetiminde ilgili bulunan eserlerden terim önerisi -------------------------------------------------

class LeakTermsIn(BaseModel):
    groups: list[dict] = Field(default=[], max_length=12)   # formdaki kavram grupları (kaydedilmemiş olabilir)


LEAK_TERMS_RECORDS = 20   # isteme giren kaçan eser


@router.post("/api/research/{pid}/topic/leak/terms")
def topic_leak_terms(pid: int, body: LeakTermsIn):
    """Kaçak denetiminde ilgili işaretlenen eserlerin (anahtar kelimeyle kaçanlar) metninden gruplara yeni terim önerir;
    terim bu eserlerin başlığında / özetinde geçmeli (geçmeyen gösterilmez). Kayıt verisi gönderilir: bulutta izin
    gerekir."""
    def ctx():
        with db.connect() as conn:
            _, rows = _load(conn, pid)
            leak = _step_data(rows, "topic_screen").get("leak") or {}
            rids = [int(k) for k, v in (leak.get("labels") or {}).items() if v == "relevant"
                    and int(k) in [int(x) for x in leak.get("sample") or []]][:LEAK_TERMS_RECORDS]
            recs = [dict(r) for r in conn.execute("""SELECT r.id, r.title,
                       (SELECT y.meta->>'abstract' FROM records y WHERE y.work_id = r.work_id
                         ORDER BY length(COALESCE(y.meta->>'abstract', '')) DESC LIMIT 1) AS abstract
                    FROM records r WHERE r.id = ANY(%s) ORDER BY r.id""", (rids,))] if rids else []
            return _kw_criteria(rows, {"groups": body.groups} if body.groups else _step_data(rows, "topic_screen").get("criteria")), recs
    crit, recs = _db_call(ctx)
    if not recs:
        raise HTTPException(422, "Kaçak denetiminde ilgili işaretlenen eser yok.")
    if not crit["groups"]:
        raise HTTPException(422, "Önce kavram gruplarına terim ekleyin.")
    p = _provider("topic_leak")
    if p.get("cloud") and not p.get("allow_data"):
        raise HTTPException(409, f"“{p['name']}” bulut sağlayıcısına kayıt verisi gönderme onayı verilmemiş (Admin > Ayarlar > Yapay zekâ).")
    try:
        r = api_ai.gateway.call(p, ai_tasks.leak_terms_prompt(crit["groups"], recs), "topic_leak",
                                system=ai_tasks.leak_terms_system(), max_tokens=ai_tasks.LEAK_TERMS_MAX_TOKENS,
                                schema=ai_layer.provider_schema(ai_tasks.LEAK_TERMS_SCHEMA), temperature=0)
        out = ai_tasks.parse_leak_terms(r["text"], crit["groups"], recs)
    except ai.AIError as e:
        raise HTTPException(502, str(e))

    def log():
        with db.connect() as conn:
            _event(conn, pid, "topic_screen", "ai_leak_terms", {"provider": p["name"], "model": p["model"], "records": len(recs),
                                                                "terms": sum(len(g["terms"]) for g in out["groups"]),
                                                                "prompt_version": ai_tasks.LEAK_PROMPT_VERSION})
    _db_call(log)
    return {**out, "records": len(recs), "provider": p["name"], "model": p["model"], "duration_s": r["duration_s"]}


# --- p. başlık-özet taramasında karar önerisi ------------------------------------------------------------------------

def _task_pid(j) -> int | None:
    return ((j.persist or {}).get("params") or {}).get("research_id")


def _ai_task():
    """Süren öneri görevi (aynı anda bir tane: yerel model tek iş görür, bulut kotası paylaşılır)."""
    return next((j for j in scan_jobs.values() if j.kind == "ai_screen" and j.state == "running"), None)


def _pending_cte(stage: str) -> str:
    """Karar bekleyen ve önerisi olmayan adaylar (pend: work_id, rid)."""
    return f"""{_rep_cte(stage)},
        sug AS (SELECT DISTINCT sx.work_id FROM research_ai_suggestions s JOIN records sx ON sx.id = s.record_id
                WHERE s.project_id = %s AND s.stage = '{stage}'),
        pend AS (SELECT cand.work_id, cand.rid FROM {_stage_join(stage)}
                 LEFT JOIN sug ON sug.work_id = cand.work_id WHERE ds.work_id IS NULL AND sug.work_id IS NULL)"""


def _ai_summary(conn, pid: int, stage: str) -> dict:
    """Önerilerin sayıları (karar bekleyen eserlerde): karar ve güven aralığına göre; önerisi olmayan bekleyenler."""
    rows = conn.execute(f"""WITH {_rep_cte(stage)},
        s AS (SELECT DISTINCT ON (sx.work_id) sx.work_id, s.decision, s.confidence, s.model FROM research_ai_suggestions s
              JOIN records sx ON sx.id = s.record_id WHERE s.project_id = %s AND s.stage = '{stage}'
              ORDER BY sx.work_id, s.created_at DESC)
        SELECT s.decision, (ds.work_id IS NULL) AS open, (s.confidence >= 0.9) AS high, count(*) AS n,
               array_agg(DISTINCT s.model) AS models
        FROM {_stage_join(stage)} JOIN s ON s.work_id = cand.work_id GROUP BY 1, 2, 3""", (pid, pid, pid)).fetchall()
    out = {"suggested": 0, "open": {d: 0 for d in ai_tasks.SCREEN_DECISIONS},
           "open_high": {d: 0 for d in ai_tasks.SCREEN_DECISIONS}, "models": set()}
    for r in rows:
        out["suggested"] += r["n"]
        out["models"].update(m for m in r["models"] or [] if m)
        if r["open"]:
            out["open"][r["decision"]] += r["n"]
            if r["high"]:
                out["open_high"][r["decision"]] += r["n"]
    out["models"] = sorted(out["models"])
    out["pending"] = conn.execute(f"WITH {_pending_cte(stage)} SELECT count(*) AS n FROM pend", (pid, pid, pid)).fetchone()["n"]
    return out


def _topic_open(conn, pid: int) -> tuple[dict, list[tuple[int, int]]]:
    """j. adımın kaydedilmiş ölçütleriyle yapay zekâ bandında karar bekleyen eserler [(eser, temsilci)] (taslak da
    kaydedilmiş olmalı: öneriler kaydedilen kavram gruplarıyla istenir)."""
    _, rows = _load(conn, pid)
    crit = _kw_criteria(rows, _step_data(rows, "topic_screen").get("criteria"))
    return crit, (_kw_screen(conn, pid, crit)["band"] if crit["groups"] else [])


def _sim_open(conn, pid: int) -> tuple[dict, list[tuple[int, int]]]:
    """4.3.2 n. adımının kaydedilmiş ölçütleriyle eşik bandında kullanıcı kararı olmayan eserler [(eser, temsilci)]
    (eşik ve bant kaydedilmiş olmalı: öneriler kaydedilen ölçütlerle istenir)."""
    import api_topic_sim
    _, rows = _load(conn, pid)
    crit = research.sim_criteria(_step_data(rows, "topic_ai").get("criteria") or {})
    return crit, api_topic_sim.sim_screen(conn, pid, rows, crit)["band"]


def _open_band(conn, pid: int, stage: str):
    return _topic_open(conn, pid) if stage == "topic" else _sim_open(conn, pid)


def _topic_suggestions(conn, pid: int, stage: str = "topic") -> dict[int, dict]:
    return {r["work_id"]: dict(r) for r in conn.execute(
        """SELECT DISTINCT ON (sx.work_id) sx.work_id, s.decision, s.reason, s.confidence, s.model, s.rationale, s.data
           FROM research_ai_suggestions s JOIN records sx ON sx.id = s.record_id
           WHERE s.project_id = %s AND s.stage = %s ORDER BY sx.work_id, s.created_at DESC""", (pid, stage))}


def _topic_summary(conn, pid: int, stage: str = "topic") -> dict:
    """_ai_summary'nin j. (ve 4.3.2 n. eşik bandı) karşılığı: açık eserler bantta kullanıcı kararı olmayanlardır."""
    _, part = _open_band(conn, pid, stage)
    sug = _topic_suggestions(conn, pid, stage)
    out = {"suggested": len(sug), "open": {d: 0 for d in ai_tasks.SCREEN_DECISIONS},
           "open_high": {d: 0 for d in ai_tasks.SCREEN_DECISIONS}, "models": sorted({x["model"] for x in sug.values() if x["model"]}),
           "pending": 0, "band": len(part)}
    for w, _rid in part:
        x = sug.get(w)
        if not x:
            out["pending"] += 1
            continue
        out["open"][x["decision"]] += 1
        if (x["confidence"] or 0) >= 0.9:
            out["open_high"][x["decision"]] += 1
    return out


_sum_cache: dict[tuple, tuple] = {}   # (araştırma, aşama) → (imza, zaman, özet)
SUM_TTL_RUNNING = 120                 # görev sürerken sayılar en çok bu kadar eski (yoklama ağır sorguyu tekrarlamasın)


def _leak_rids(rows: dict) -> list[int]:
    return [int(x) for x in (_step_data(rows, "topic_screen").get("leak") or {}).get("sample") or []]


def _leak_suggestions(conn, pid: int, rids: list[int]) -> dict[int, dict]:
    """Kaçak denetimi örneklemindeki eserlere yapay zekânın görüşü: temsilci kayıt → öneri."""
    return {r["record_id"]: dict(r) for r in conn.execute(
        """SELECT record_id, decision, confidence, rationale, model, data FROM research_ai_suggestions
           WHERE project_id = %s AND stage = 'leak' AND record_id = ANY(%s)""", (pid, rids))}


def _leak_summary(conn, pid: int) -> dict:
    """Örneklemde görüşü olan / olmayan eser ve görüşe göre sayılar; kullanıcının işaretiyle çelişenler."""
    _, rows = _load(conn, pid)
    rids = _leak_rids(rows)
    labels = (_step_data(rows, "topic_screen").get("leak") or {}).get("labels") or {}
    sug = _leak_suggestions(conn, pid, rids)
    out = {"suggested": len(sug), "pending": len(rids) - len(sug), "sample": len(rids), "models": sorted({x["model"] for x in sug.values() if x["model"]}),
           "open": {d: 0 for d in ai_tasks.SCREEN_DECISIONS}, "open_high": {d: 0 for d in ai_tasks.SCREEN_DECISIONS},
           "disagree": 0}
    for rid, x in sug.items():
        out["open"][x["decision"]] += 1
        lab = labels.get(str(rid))
        out["disagree"] += bool(lab) and (lab == "relevant") != (x["decision"] == "include") and x["decision"] != "maybe"
    return out


def _sig(conn, pid: int, stage: str) -> tuple:
    r = conn.execute("""SELECT (SELECT count(*) FROM research_records WHERE project_id = %s) AS n,
                               (SELECT count(*) FROM research_decisions WHERE project_id = %s) AS d,
                               (SELECT max(decided_at) FROM research_decisions WHERE project_id = %s) AS dt,
                               (SELECT count(*) FROM research_ai_suggestions WHERE project_id = %s AND stage = %s) AS s,
                               (SELECT max(created_at) FROM research_ai_suggestions WHERE project_id = %s AND stage = %s) AS st,
                               (SELECT count(*) FROM works) AS w,
                               (SELECT updated_at FROM research_steps WHERE project_id = %s AND step = %s) AS su""",
                     (pid, pid, pid, pid, stage, pid, stage, pid, AI_STAGES[stage])).fetchone()
    return tuple(r.values())


@router.get("/api/research/{pid}/ai/screen/{stage}")
def ai_screen_status(pid: int, stage: str):
    """Öneri sayıları (önbellekli: kararlar ve öneriler değişmedikçe; görev sürerken en çok 2 dk eski) ve görev."""
    if stage not in AI_STAGES:
        raise HTTPException(404, "Bu aşamada yapay zekâ önerisi yok.")
    key, hit, t = (pid, stage), _sum_cache.get((pid, stage)), _ai_task()

    def run():
        with db.connect() as conn:
            _load(conn, pid)
            if hit and t is not None and time.time() - hit[1] < SUM_TTL_RUNNING:
                return hit[2]
            sig = _sig(conn, pid, stage)
            if hit and hit[0] == sig:
                return hit[2]
            db.apply_tuning(conn)
            out = (_topic_summary(conn, pid, stage) if stage in ("topic", "simai") else _leak_summary(conn, pid) if stage == "leak"
                   else _ai_summary(conn, pid, stage))
            _sum_cache[key] = (sig, time.time(), out)
            return out
    out = dict(_db_call(run))
    try:
        out["provider"] = _pinfo(api_ai.provider(task=AI_TASKS[stage]))
        out["speed"] = api_ai.speed(stage, api_ai.provider(task=AI_TASKS[stage]))
    except HTTPException as e:
        out["provider"], out["provider_error"] = None, e.detail
    t = _ai_task()
    out["task_other"] = bool(t and _task_pid(t) != pid)
    if not t or out["task_other"]:   # süren yoksa bu araştırmanın son görevi (sonuç özeti arayüzde görünsün)
        t = max((j for j in scan_jobs.values() if j.kind == "ai_screen" and _task_pid(j) == pid),
                key=lambda j: j.started, default=None)
    out["task"] = t.snapshot() if t else None
    out["interrupted"] = None if t and t.state == "running" else api_ai.interrupted("ai_screen", lambda pr: pr.get("research_id") == pid and pr.get("stage") == stage)
    return out


class AIScreenIn(BaseModel):
    limit: int | None = Field(None, ge=1, le=100_000)    # boş: karar bekleyenlerin hepsi
    batch: int | None = Field(None, ge=1, le=BATCH_MAX)  # bir istekte eser (boş: yerelde 1, bulutta 5)


@router.post("/api/research/{pid}/ai/screen/{stage}")
def ai_screen_start(pid: int, stage: str, body: AIScreenIn):
    """Karar bekleyen (ve önerisi olmayan) eserler için öneri üretir (arka plan görevi; kaldığı yerden sürer)."""
    if stage not in AI_STAGES:
        raise HTTPException(404, "Bu aşamada yapay zekâ önerisi yok.")
    p = _provider(AI_TASKS[stage])
    if p.get("cloud") and not p.get("allow_data"):
        raise HTTPException(409, f"“{p['name']}” bulut sağlayıcısına kayıt verisi gönderme onayı verilmemiş (Admin > Ayarlar > Yapay zekâ).")
    running = _ai_task()
    if running:
        if _task_pid(running) != pid:
            raise HTTPException(409, "Başka bir araştırmada yapay zekâ önerileri hazırlanıyor; bitmesini bekleyin.")
        return {"task": running.snapshot()}

    def run():
        with db.connect() as conn:
            pr, rows = _load(conn, pid)
            s = next(x for x in research.view(pr, rows) if x["key"] == AI_STAGES[stage])
            if not s["accessible"]:
                raise HTTPException(409, "Önceki adımlar tamamlanmadan bu aşamada öneri hazırlanamaz.")
            return pr
    pr = _db_call(run)
    batch = body.batch or (5 if p.get("cloud") else 1)
    api_ai.drop_interrupted("ai_screen", lambda pr: pr.get("research_id") == pid and pr.get("stage") == stage)
    snap = _start_task("ai_screen", {"research_id": pid, "stage": stage, "provider": p["id"], "limit": body.limit,
                                     "batch": batch, "chain": api_ai.chain_ids(AI_TASKS[stage])},
                       detail=f"{pr['name'][:60]}: yapay zekâ tarama önerileri ({p['name']} · {p['model']})", log=True)
    return {"task": snap}


def _queue(conn, pid: int, stage: str, n: int | None) -> list[int]:
    """Sorulacak eserlerin temsilci kayıtları (görevin başında bir kez: aday sorgusu büyük araştırmada ~10 sn)."""
    db.apply_tuning(conn)
    if stage == "leak":
        _, rows = _load(conn, pid)
        rids = _leak_rids(rows)
        have = _leak_suggestions(conn, pid, rids)
        return [r for r in rids if r not in have]
    if stage in ("topic", "simai"):
        sug = _topic_suggestions(conn, pid, stage)
        rids = [rid for w, rid in sorted(_open_band(conn, pid, stage)[1]) if w not in sug]
        return rids[:n] if n else rids
    q = f"WITH {_pending_cte(stage)} SELECT rid FROM pend ORDER BY work_id" + (" LIMIT %s" if n else "")
    return [r["rid"] for r in conn.execute(q, (pid, pid, pid, *([n] if n else [])))]


@router.post("/api/research/{pid}/ai/screen/{stage}/resume")
def ai_screen_resume(pid: int, stage: str):
    """Yarıda kalan tarama önerisi görevini kaldığı yerden sürdürür."""
    if stage not in AI_STAGES:
        raise HTTPException(404, "Bu aşamada yapay zekâ önerisi yok.")
    running = _ai_task()
    if running:
        if _task_pid(running) != pid:
            raise HTTPException(409, "Başka bir araştırmada yapay zekâ önerileri hazırlanıyor; bitmesini bekleyin.")
        return {"task": running.snapshot()}
    return {"task": api_ai.resume_interrupted("ai_screen", lambda pr: pr.get("research_id") == pid and pr.get("stage") == stage)}


def _batch_items(conn, pid: int, stage: str, rids: list[int]) -> list[dict]:
    """Gruptaki eserler (bu arada kullanıcının karar verdiği ya da önerisi yazılan eserler atlanır; j. aşamasında
    otomatik kararlar sayılmaz; kaçak denetiminde karar yoktur, öneri kayıt başına)."""
    by_user = " AND d.by_user" if stage in ("topic", "simai") else ""
    dstage = "sim" if stage == "simai" else stage   # kararın aşaması (n. eşik bandının önerisi aşama sim'e yazılır)
    if stage == "leak":
        return [dict(r) for r in conn.execute("""SELECT r.id, r.title, r.year, r.container, r.type_label,
                   (SELECT y.meta->>'abstract' FROM records y WHERE y.work_id = r.work_id
                     ORDER BY length(COALESCE(y.meta->>'abstract', '')) DESC LIMIT 1) AS abstract
            FROM records r WHERE r.id = ANY(%s)
              AND NOT EXISTS (SELECT 1 FROM research_ai_suggestions s WHERE s.record_id = r.id AND s.project_id = %s
                              AND s.stage = 'leak')
            ORDER BY r.id""", (rids, pid))]
    # s. tam metin: eserin en uzun metinli tam metni (kayıtlarından birine bağlı)
    ft = (""", (SELECT f.text FROM fulltexts f JOIN records y ON y.id = f.record_id WHERE y.work_id = r.work_id
                  ORDER BY length(COALESCE(f.text, '')) DESC LIMIT 1) AS fulltext""" if stage == "ft" else "")
    return [dict(r) for r in conn.execute(f"""SELECT r.id, r.title, r.year, r.container, r.type_label,
               (SELECT y.meta->>'abstract' FROM records y WHERE y.work_id = r.work_id
                 ORDER BY length(COALESCE(y.meta->>'abstract', '')) DESC LIMIT 1) AS abstract{ft}
        FROM records r WHERE r.id = ANY(%s)
          AND NOT EXISTS (SELECT 1 FROM records y JOIN research_decisions d ON d.record_id = y.id
                          WHERE y.work_id = r.work_id AND d.project_id = %s AND d.stage = %s{by_user})
          AND NOT EXISTS (SELECT 1 FROM records y JOIN research_ai_suggestions s ON s.record_id = y.id
                          WHERE y.work_id = r.work_id AND s.project_id = %s AND s.stage = %s)
        ORDER BY r.work_id""", (rids, pid, dstage, pid, stage))]


class _FtFinder:
    """s. tam metin: eser başına ilgili bölümler (ft_passages). Bölümler, n. Konu benzerliğinin gömme sağlayıcısı ve
    modeliyle ölçüt metinlerine benzerliğe göre seçilir; gömme kullanılamazsa (sağlayıcı yok / gömme desteklemiyor /
    bulut onayı yok / hata) kelime örtüşmesiyle."""

    def __init__(self, rows: dict, crits: list[dict], progress):
        self.queries = [c["text"] for c in crits] or [research.sim_query_text(rows)]
        self.p, self.qv = None, None
        try:
            prov = api_ai.provider(task="topic_ai")
            model = research.sim_criteria(((rows.get("topic_ai") or {}).get("data") or {}).get("criteria") or {})["model"]
            if prov["kind"] != "anthropic" and not (prov.get("cloud") and not prov.get("allow_data")):
                self.p = {**prov, "model": model}
                progress("Ölçüt metinleri vektöre çevriliyor", 0, 0)
                self.qv = self._embed(self.queries)
        except (HTTPException, ai.AIError, research.StepError):
            self.p = self.qv = None

    def _embed(self, texts: list[str]):
        import numpy as np
        out = []
        for i in range(0, len(texts), 16):
            r = api_ai.gateway.embed(self.p, texts[i:i + 16], "topic_ai", keep_alive=ai.KEEP_ALIVE_TASK)
            out += [np.frombuffer(topic_sim.pack(v), dtype=np.float32) for v in r["vectors"]]
        return np.vstack(out)

    def scored(self, x: dict) -> tuple[list[str], list[list[float]]]:
        """Tam metnin parçaları ve parça × sorgu benzerlikleri (4.4.1: u. adımında alan grupları sütun alt kümesiyle)."""
        parts = ft_passages.chunks(ft_passages.strip_references(x.get("fulltext") or ""))
        if not parts:
            return [], []
        scores = None
        if self.qv is not None:
            try:
                scores = (self._embed(parts) @ self.qv.T).tolist()
            except ai.AIError:
                scores = None
        if scores is None:
            scores = ft_passages.lexical_scores(parts, self.queries)
        return parts, scores

    def passages(self, x: dict, budget: int) -> list[str]:
        parts, scores = self.scored(x)
        return ft_passages.select(parts, scores, budget) if parts else []

    def unload(self):
        if self.p:
            ai.unload(self.p)


@task("ai_screen")
def _task_ai_screen(params, progress, cancelled, state):
    """Karar bekleyen eserleri yapay zekâya sorar, önerileri research_ai_suggestions'a yazar. İdempotent: önerisi olan
    eser atlanır (yarıda kalırsa kalanlarla sürer). Dakikalık sınırda bekler; günlük sınırda durur (ertesi gün
    yeniden başlatılınca kaldığı yerden)."""
    pid, stage = params["research_id"], params["stage"]
    ch = api_ai.chain(params.get("chain") or {"main": params["provider"]})   # ana, üst kademe, ikinci hakem
    p = ch["main"]
    t0, done, fails, stop = time.time(), int(state.get("done") or 0), 0, None
    progress("Sorulacak eserler belirleniyor", done, 0)
    with db.connect() as conn:
        pr, rows = _load(conn, pid)
        proto = research.effective_protocol(_step_data(rows, "question"), None)
        topic = _step_data(rows, "topic")
        queue = _queue(conn, pid, stage, max(0, params["limit"] - done) if params.get("limit") else None)
        crit = _kw_criteria(rows, _step_data(rows, "topic_screen").get("criteria")) if stage == "topic" else None
    if stage == "topic":
        spec, finalize, version = ai_tasks.keyword_spec(crit["groups"], topic, proto), ai_tasks.finalize_keyword, ai_tasks.KEYWORD_PROMPT_VERSION
    elif stage == "leak":
        spec, finalize, version = ai_tasks.leak_spec(topic, proto), ai_tasks.finalize_leak, ai_tasks.LEAK_PROMPT_VERSION
    elif stage == "simai":
        crits = ai_tasks.sim_criteria(proto)
        if not crits:
            raise RuntimeError("c. adımında PICOS öğesi ya da çalışma tipi ölçütü yok: eşik bandında sorulacak ölçüt yok.")
        spec, version = ai_tasks.sim_spec(proto, topic, crits), ai_tasks.SIM_PROMPT_VERSION
        finalize = lambda g: ai_tasks.finalize_sim(g, crits)
    elif stage == "ft":
        crits = ai_tasks.ft_criteria(proto)
        spec, version = ai_tasks.ft_spec(proto, topic, crits), ai_tasks.FT_PROMPT_VERSION
        finalize = lambda g: ai_tasks.finalize_ft(g, crits)
        finder = _FtFinder(rows, crits, progress)
    else:
        reasons = ai_tasks.screen_reasons(research.TA_REASONS, proto.get("exclusion") or [])
        spec, finalize, version = ai_tasks.screen_spec(proto, topic, reasons, AI_STAGES[stage]), ai_tasks.finalize_screen, ai_tasks.PROMPT_VERSION
    total = done + len(queue)
    batch = 1 if stage == "ft" else max(1, min(BATCH_MAX, int(params.get("batch") or 1)))   # tam metin: eser başına istek
    per = ai_tasks.screen_per(ai.input_budget(p, spec.item_tokens * batch + 100) - len(spec.full_system()), batch)
    budget_ft = max(2000, min(ai_tasks.FT_TEXT_MAX, ai.input_budget(p, spec.item_tokens + 100) - len(spec.full_system()) - 3000))
    waited, first, pairs = 0, True, []
    while queue and not cancelled():
        api_ai.pace(p, progress, cancelled, done, total, first)   # istekler arası bekleme, çalışma saatleri
        first = False
        if cancelled():
            break
        progress("Yapay zekâ önerileri hazırlanıyor", done, total)
        with db.connect() as conn:
            items = _batch_items(conn, pid, stage, queue[:batch])
        if not items:
            del queue[:batch]
            total = done + len(queue)
            continue
        try:
            asks = ([ai_tasks.ft_item_ask(x, finder.passages(x, budget_ft)) for x in items] if stage == "ft"
                    else [ai_tasks.screen_item_ask(x, per) for x in items])
            r = ai_layer.run(api_ai.gateway, ch, spec, asks, api_ai.cache, keep_alive=ai.KEEP_ALIVE_TASK)
            got = r["results"]
            if r["asked"] and not api_ai.guard_slow(stage, p, r["duration_s"], r["asked"], progress, cancelled, done, total):
                api_ai.record_speed(stage, p, r["duration_s"], r["asked"])
        except ai.ConnectError as e:   # Ollama kapalı / uykudan uyanma: durmadan bekler (en çok 1 saat)
            if waited >= 3600:
                stop = f"Sağlayıcıya 60 dakikadır bağlanılamıyor: {e}"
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
        except ai.AIError as e:   # geçici hata: aynı eserler yeniden denenir; art arda FAILS_MAX hatada durur
            fails += 1
            if fails >= FAILS_MAX:
                stop = f"Art arda {FAILS_MAX} istek başarısız oldu: {e}"
                break
            time.sleep(min(30, 2 ** fails))
            continue
        fails, waited = 0, 0
        pairs += r["pairs"]
        # yanıtta eksik kalan eser "maybe" önerisiyle yazılır (yeniden sorulup takılmasın; gerekçede belirtilir)
        rows_out = [(pid, x["id"], stage, f["decision"], f["reason"], f["confidence"], f["rationale"], p["id"],
                     (g or {}).get("model") or p["model"], version, f["design"], Jsonb(data))
                    for x in items for g in [got.get(x["id"])] for f, data in [finalize(g)]]
        if rows_out:
            with db.connect() as conn, conn.cursor() as cur:
                cur.executemany("""INSERT INTO research_ai_suggestions (project_id, record_id, stage, decision, reason, confidence,
                                   rationale, provider, model, prompt_version, design, data)
                                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                                   ON CONFLICT (project_id, record_id, stage) DO UPDATE SET decision = EXCLUDED.decision,
                                   reason = EXCLUDED.reason, confidence = EXCLUDED.confidence, rationale = EXCLUDED.rationale,
                                   provider = EXCLUDED.provider, model = EXCLUDED.model, prompt_version = EXCLUDED.prompt_version,
                                   design = EXCLUDED.design, data = EXCLUDED.data, created_at = now()""", rows_out)
            done += len(rows_out)
            state["done"] = done
        del queue[:batch]
        total = done + len(queue)
    progress("Yapay zekâ önerileri hazırlandı", done, total)
    api_ai.unload_chain(ch)   # yerel model belleği hemen boşaltsın
    if stage == "ft":
        finder.unload()
    kappa = ai_layer.kappa(pairs)
    with db.connect() as conn:
        _event(conn, pid, AI_STAGES[stage], "ai_suggest", {"provider": p["name"], "model": p["model"], "n": done,
                                                           "upper": (ch["upper"] or {}).get("model"),
                                                           "second": (ch["second"] or {}).get("model"), "kappa": kappa,
                                                           "prompt_version": version, "stopped": stop})
    if stop and not done:
        raise RuntimeError(stop)
    return {"summary": f"{done} / {total} esere yapay zekâ önerisi hazırlandı." + (f" {stop}" if stop else ""),
            "done": done, "total": total, "stopped": stop, "duration_s": round(time.time() - t0, 1),
            "cancelled": cancelled(), "kappa": kappa, "pairs": len(pairs)}


@router.get("/api/research/{pid}/ai/screen/{stage}/records")
def ai_screen_records(pid: int, stage: str, cat: str | None = Query(None, pattern="^(include|maybe|exclude)$"),
                      conf: str | None = Query(None, pattern="^(high|low)$"),
                      page: int = Query(1, ge=1), page_size: int = Query(25, ge=1, le=100)):
    """4.1.9 Karar bekleyen eserlerin yapay zekâ önerileri tek tek (öneriye ve güvene göre): kullanıcı inceleyip
    seçtiklerini uygular (apply, record_ids). Anahtar: eserin temsilci kaydı."""
    if stage not in AI_STAGES or stage == "leak":
        raise HTTPException(404, "Bu aşamada yapay zekâ önerisi yok.")

    def run():
        with db.connect() as conn:
            _load(conn, pid)
            db.apply_tuning(conn)
            sig = _sig(conn, pid, stage)
            hit = _rec_cache.get((pid, stage))
            rows = hit[1] if hit and hit[0] == sig else _open_rows(conn, pid, stage)
            _rec_cache[(pid, stage)] = (sig, rows)
            sel = [r for r in rows if (not cat or r["decision"] == cat)
                   and (not conf or ((r["confidence"] or 0) >= 0.9) == (conf == "high"))]
            sel.sort(key=lambda r: (-(r["confidence"] or 0), r["rid"]))
            chunk = sel[(page - 1) * page_size: page * page_size]
            info = {r["id"]: dict(r) for r in conn.execute(
                "SELECT id, title, year, source, container FROM records WHERE id = ANY(%s)", ([r["rid"] for r in chunk],))}
        return {"total": len(sel), "items": [
            {"key": r["rid"], "records": [info.get(r["rid"])],
             "judgment": {"decision": r["decision"], "confidence": r["confidence"], "rationale": r.get("rationale"),
                          "model": r["model"], "reason": r.get("reason"),
                          "quote": (r.get("data") or {}).get("quote")}} for r in chunk]}
    return _db_call(run)


# öneri satırları imzayla önbellekte (j.'de anahtar kelime taraması pahalı: her sayfa / süzgeç için yeniden yapılmasın)
_rec_cache: dict[tuple, tuple] = {}


def _open_rows(conn, pid: int, stage: str) -> list[dict]:
    """Karar bekleyen eserlerin son yapay zekâ önerileri [{rid, decision, reason, confidence, model, rationale}]."""
    if stage in ("topic", "simai"):
        _, part = _open_band(conn, pid, stage)
        sug = _topic_suggestions(conn, pid, stage)
        rows = [{"rid": rid, **sug[w]} for w, rid in part if w in sug]
    else:
        rows = [dict(r) for r in conn.execute(f"""WITH {_rep_cte(stage)},
            s AS (SELECT DISTINCT ON (sx.work_id) sx.work_id, s.decision, s.reason, s.confidence, s.model, s.rationale
                  FROM research_ai_suggestions s JOIN records sx ON sx.id = s.record_id
                  WHERE s.project_id = %s AND s.stage = '{stage}' ORDER BY sx.work_id, s.created_at DESC)
            SELECT cand.rid, s.decision, s.reason, s.confidence, s.model, s.rationale FROM {_stage_join(stage)}
            JOIN s ON s.work_id = cand.work_id WHERE ds.work_id IS NULL""", [pid, pid, pid])]
    return rows


class ApplyIn(BaseModel):
    record_ids: list[int] = Field(default=[], max_length=1000)   # boş: süzgece uyan tüm öneriler
    decision: str | None = Field(None, pattern="^(include|maybe|exclude)$")
    min_confidence: float = Field(0, ge=0, le=1)


@router.post("/api/research/{pid}/ai/screen/{stage}/apply")
def ai_screen_apply(pid: int, stage: str, body: ApplyIn):
    """Önerileri kullanıcının kararı olarak yazar (yalnızca karar bekleyen eserlerde; notta model adı ve güven)."""
    if stage not in AI_STAGES:
        raise HTTPException(404, "Bu aşamada yapay zekâ önerisi yok.")
    if not body.record_ids and not body.decision:
        raise HTTPException(422, "Uygulanacak öneri türünü seçin.")
    if stage == "leak":
        raise HTTPException(422, "Kaçak denetiminde yapay zekâ görüşü uygulanmaz: her eseri siz işaretlersiniz.")
    if stage in ("topic", "simai") and body.decision == "maybe":
        raise HTTPException(422, "Belirsiz öneri uygulanmaz: eser havuzda kalır, başlık-özet taramasında değerlendirilir.")
    if stage == "ta" and not body.record_ids:   # 4.3.3 aktif öğrenme: öneri ikinci gözden geçiren, toplu uygulanmaz
        raise HTTPException(422, "Başlık-özet taramasında yapay zekâ önerileri toplu uygulanmaz (aktif öğrenme): öneriyi "
                                 "kartta ya da tek tek seçerek uygulayın.")
    if stage == "ft" and body.decision == "maybe":
        raise HTTPException(422, "Tam metin taramasında belirsiz karar yok: belirsiz önerili eserlere siz karar verin.")
    step = AI_STAGES[stage]

    def run():
        with db.connect() as conn:
            conn.execute("SELECT 1 FROM research_projects WHERE id = %s FOR UPDATE", (pid,))
            pr, rows = _load(conn, pid)
            s = next(x for x in research.view(pr, rows) if x["key"] == step)
            if not s["accessible"]:
                raise HTTPException(409, "Önceki adımlar tamamlanmadan bu aşamada karar verilemez.")
            if stage == "topic":
                return _topic_apply(conn, pid, rows, body)
            if stage == "simai":
                return _sim_apply(conn, pid, rows, body)
            conds, params = ["ds.work_id IS NULL", "COALESCE(s.confidence, 0) >= %s"], [body.min_confidence]
            if stage == "ft":   # tam metinde belirsiz karar yok: seçilenler arasındaki belirsiz öneriler uygulanmaz
                conds.append("s.decision <> 'maybe'")
            if body.decision:
                conds.append("s.decision = %s")
                params.append(body.decision)
            if body.record_ids:
                conds.append("cand.work_id IN (SELECT work_id FROM records WHERE id = ANY(%s))")
                params.append(body.record_ids)
            picked = conn.execute(f"""WITH {_rep_cte(stage)},
                s AS (SELECT DISTINCT ON (sx.work_id) sx.work_id, s.decision, s.reason, s.confidence, s.model
                      FROM research_ai_suggestions s JOIN records sx ON sx.id = s.record_id
                      WHERE s.project_id = %s AND s.stage = '{stage}' ORDER BY sx.work_id, s.created_at DESC)
                SELECT cand.rid, s.decision, s.reason, s.confidence, s.model FROM {_stage_join(stage)}
                JOIN s ON s.work_id = cand.work_id WHERE {' AND '.join(conds)}""", [pid, pid, pid, *params]).fetchall()
            if not picked:
                raise HTTPException(404, "Uygulanacak öneri bulunamadı.")
            note = lambda r: f"AI suggestion accepted ({r['model']}" + (f", confidence {r['confidence']:.2f}" if r["confidence"] is not None else "") + ")"
            db.insert_decisions(conn, [(pid, r["rid"], stage, r["decision"], (r["reason"] or "other") if r["decision"] == "exclude" else None,
                                        True, note(r)) for r in picked], "update")
            _after_decision(conn, pid, rows, step, {"stage": stage, "decision": body.decision or "ai", "ai": True,
                                                    "n": len(picked), "min_confidence": body.min_confidence,
                                                    "models": sorted({r["model"] for r in picked if r["model"]}),
                                                    "records": [r["rid"] for r in picked][:20]})
            return {**_stage_summary(conn, pid, stage), "changed": len(picked)}
    return _db_call(run)


def _topic_apply(conn, pid: int, rows: dict, body: ApplyIn) -> dict:
    """j. önerilerinin uygulanması: yalnızca kaydedilmiş ölçütlere göre hâlâ kısmi ve kullanıcı kararı olmayan eserlerde;
    dışla (neden topic_ai) ya da dahil (havuzda kalır, kesinleşir). Belirsiz öneri uygulanmaz."""
    _, part = _topic_open(conn, pid)
    sug = _topic_suggestions(conn, pid)
    want = None
    if body.record_ids:
        want = {r["work_id"] for r in conn.execute("SELECT work_id FROM records WHERE id = ANY(%s)", (body.record_ids,))}
    picked = [(rid, sug[w]) for w, rid in part if w in sug and sug[w]["decision"] != "maybe"
              and (sug[w]["confidence"] or 0) >= body.min_confidence
              and (not body.decision or sug[w]["decision"] == body.decision) and (want is None or w in want)]
    if not picked:
        raise HTTPException(404, "Uygulanacak öneri bulunamadı.")
    note = lambda x: f"AI suggestion accepted ({x['model']}" + (f", confidence {x['confidence']:.2f}" if x["confidence"] is not None else "") + ")"
    db.insert_decisions(conn, [(pid, rid, "topic", x["decision"], "topic_ai" if x["decision"] == "exclude" else None, True, note(x))
                               for rid, x in picked], "update")
    info = {"stage": "topic", "decision": body.decision or "ai", "ai": True, "n": len(picked),
            "min_confidence": body.min_confidence, "models": sorted({x["model"] for _, x in picked if x["model"]}),
            "records": [rid for rid, _ in picked][:20]}
    counts = _recompute_auto(conn, pid, rows, "topic", info)
    return {**_topic_summary(conn, pid), "counts": counts, "changed": len(picked)}


def _sim_apply(conn, pid: int, rows: dict, body: ApplyIn) -> dict:
    """4.3.2 n. eşik bandındaki önerilerin uygulanması: yalnızca kaydedilmiş ölçütlere göre hâlâ bantta ve kullanıcı
    kararı olmayan eserlerde; dışla (sim_ai_topic / sim_ai_design) ya da dahil (eşiğin altında olsa da havuzda kalır).
    Belirsiz öneri uygulanmaz: eser eşiğe göre kalır ya da dışlanır."""
    _, part = _sim_open(conn, pid)
    sug = _topic_suggestions(conn, pid, "simai")
    want = None
    if body.record_ids:
        want = {r["work_id"] for r in conn.execute("SELECT work_id FROM records WHERE id = ANY(%s)", (body.record_ids,))}
    picked = [(rid, sug[w]) for w, rid in part if w in sug and sug[w]["decision"] != "maybe"
              and (sug[w]["confidence"] or 0) >= body.min_confidence
              and (not body.decision or sug[w]["decision"] == body.decision) and (want is None or w in want)]
    if not picked:
        raise HTTPException(404, "Uygulanacak öneri bulunamadı.")
    note = lambda x: f"AI suggestion accepted ({x['model']}" + (f", confidence {x['confidence']:.2f}" if x["confidence"] is not None else "") + ")"
    db.insert_decisions(conn, [(pid, rid, "sim", x["decision"], (x["reason"] or "sim_ai_topic") if x["decision"] == "exclude" else None,
                                True, note(x)) for rid, x in picked], "update")
    info = {"stage": "sim", "decision": body.decision or "ai", "ai": True, "n": len(picked),
            "min_confidence": body.min_confidence, "models": sorted({x["model"] for _, x in picked if x["model"]}),
            "records": [rid for rid, _ in picked][:20]}
    counts = _recompute_auto(conn, pid, rows, "sim", info)
    return {**_topic_summary(conn, pid, "simai"), "counts": counts, "changed": len(picked)}
