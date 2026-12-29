"""n. Konu benzerliği (yapay zekâ) adımı: durum, önizleme (eşik), hesaplama görevi (topic_sim) ve adımın kararları;
j. Bilgisiz eserlerin gömme benzerliğiyle sıralanması (görev kw_rank, 4.1.5).

Adaylar konu taramasından (m) geçen eserler (_rep_cte('sim')). Görev eksik / metni değişmiş eserleri gömer, konu metnini
gömer ve puanları research_similarity'ye yazar. Adımı tamamlamak eşiğin altındakilerin dışlanmasını onaylamaktır
(research._clean_topic_ai: dışlanacak sayı istekte aynen gelmeli); kararlar aşama "sim" (by_user kararları korunur).
"""

from __future__ import annotations

import json
import time

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

import ai
import api_ai
import gold
import research
import sim_calib
import textsearch
import topic_sim
from psycopg.types.json import Jsonb

from api_research import _event, _load, _records_info, _rep_cte
from core import _db_call, _start_task, scan_jobs, task
from db import db

router = APIRouter()
EMBED_BATCH = 16          # bir istekte gömülen eser
TEXT_CHUNK = 500          # metinleri okurken bir sorgudaki eser
WAIT_MAX = 3600           # sağlayıcıya bağlanılamazsa en çok bekleme (sn)
FAILS_MAX = 5
SINGLE_TRIES = 2       # tek eserlik istekte deneme (sonra eser atlanır)
SAMPLES = 8


def _task():
    return next((j for j in scan_jobs.values() if j.kind == "topic_sim" and j.state == "running"), None)


def _provider() -> dict:
    return api_ai.provider(task="topic_ai")


def _effective(rows: dict, crit: dict) -> tuple[str, str]:
    """(konu metni, puanların özeti): boş konu metni protokolden kurulur. 4.2.3: özet bütün sinyalleri (konu metni,
    PICOS öğeleri, kavram grupları) kapsar; biri değişirse puanlar güncel sayılmaz (vektörler yeniden çevrilmez)."""
    sig = research.sim_signals(rows, crit)
    return sig[0]["text"], _signals_hash(crit["model"], sig)


def _signals_hash(model: str, sig: list[dict]) -> str:
    return topic_sim.text_hash(json.dumps([model, [[x["kind"], x.get("text"), x.get("terms")] for x in sig]],
                                          ensure_ascii=False))


_CAND_CACHE: dict[int, tuple] = {}
PRIOR = [x for x in research.STAGES[:research.STAGES.index("sim")]]


def _cands(conn, pid: int) -> dict[int, int]:
    """Aşamanın adayları: eser → temsilci kayıt. Önceki aşamaların kararları, araştırmanın kayıtları ve eser kümesiyle
    kesin imzalı önbellek (büyük araştırmada hesap ~17 sn; eşik değiştikçe yinelenmesin)."""
    r = conn.execute("""SELECT (SELECT count(*) FROM research_records WHERE project_id = %s) AS n,
                               (SELECT max(added_at) FROM research_records WHERE project_id = %s) AS a,
                               count(*) AS d, max(decided_at) AS t FROM research_decisions
                        WHERE project_id = %s AND stage = ANY(%s)""", (pid, pid, pid, PRIOR)).fetchone()
    sig = (r["n"], r["a"], r["d"], r["t"], db._records_sig(conn))
    hit = _CAND_CACHE.get(pid)
    if hit and hit[0] == sig:
        return hit[1]
    db.apply_tuning(conn)
    out = {x["work_id"]: x["rid"] for x in conn.execute(
        f"WITH {_rep_cte('sim')} SELECT work_id, rid FROM cand ORDER BY work_id", (pid, pid))}
    _CAND_CACHE.clear()
    _CAND_CACHE[pid] = (sig, out)
    return out


def calib_data(rows: dict) -> dict:
    """4.3.2 doğrulama örneklemi (adımın verisinde: sample, labels, classifier)."""
    return dict(((rows.get("topic_ai") or {}).get("data") or {}).get("calib") or {})


def classifier(rows: dict, crit: dict) -> dict | None:
    """Kayıtlı sınıflandırıcı, puanları (model, konu metni ve sinyaller) değişmediyse."""
    c = calib_data(rows).get("classifier")
    return c if c and c.get("coef") and c.get("qhash") == _effective(rows, crit)[1] else None


def sim_screen(conn, pid: int, rows: dict, crit: dict) -> dict:
    """Adayların puanları ve eşikle sonuçları (sayılar, otomatik kararlar). Puanı güncel olmayan eser puansız sayılır.
    Puan yönteme göre: fused (birleşik, 0–1 sıra), cosine ya da 4.3.2 classifier (doğrulama örnekleminde eğitilen
    sınıflandırıcının olasılığı; sınıflandırıcı geçersizse bütün eserler puansız). Altın setteki eser eşiğin altında
    kalırsa keep_gold açıkken havuzda tutulur (tamamlarken kullanıcı kararı olarak yazılır: gold_keep), kapalıyken
    kaybedilir (gold_lost). band (4.3.2): eşiğe ai_band kadar yakın, kullanıcı kararı olmayan eserler (yapay zekâya
    sorulur)."""
    _, qh = _effective(rows, crit)
    cands = _cands(conn, pid)
    method = crit.get("method")
    clf = classifier(rows, crit) if method == "classifier" else None
    col = "score" if method == "cosine" else "fused"
    scores = {}
    if method != "classifier" or clf:
        for r in conn.execute(f"""SELECT work_id, {col} AS v, sparse, parts FROM research_similarity
                                  WHERE project_id = %s AND model = %s AND qhash = %s AND {col} IS NOT NULL""",
                              (pid, crit["model"], qh)):
            v = sim_calib.predict(clf["coef"], sim_calib.features(r["parts"], r["sparse"])) if clf else r["v"]
            if v is not None:
                scores[r["work_id"]] = (round(v, 5) if clf else v, r["sparse"], r["parts"])
    pool = {w: (rid, *(scores.get(w) or (None, None, None))) for w, rid in cands.items()}
    user = {r["work_id"]: r["decision"] for r in conn.execute(
        """SELECT x.work_id, d.decision FROM research_decisions d JOIN records x ON x.id = d.record_id
           WHERE d.project_id = %s AND d.stage = 'sim' AND d.by_user""", (pid,))}
    golds = {x["work_id"] for x in gold.report(conn, pid)["items"] if x.get("work_id")} & set(pool)
    auto, excluded, over_inc, over_exc, auto_ex, gold_keep, gold_lost, band = [], 0, 0, 0, 0, [], [], []
    width = crit.get("ai_band") or research.SIM_AI_BAND
    st = {g: {"scored": 0, "excluded": 0, "gold": 0, "gold_below": 0} for g in ("abstract", "title")}
    for w, (rid, score, sparse, _) in pool.items():
        why, ex = research.sim_work(score, bool(sparse), crit)
        u = user.get(w)
        th = crit.get("threshold_title") if sparse else crit.get("threshold")
        if not u and score is not None and th is not None and abs(score - th) <= width:
            band.append((w, rid))
        if u:
            final = u == "exclude"
            over_inc += ex and not final
            over_exc += (not ex) and final
        elif ex and w in golds and crit.get("keep_gold"):
            final = False
            gold_keep.append(rid)
        else:
            final = ex
            auto.append((rid, why, ex))
            auto_ex += ex
        excluded += final
        if final and w in golds:
            gold_lost.append(rid)
        if score is not None:
            g = st["title" if sparse else "abstract"]
            g["scored"] += 1
            g["excluded"] += final
            g["gold"] += w in golds
            g["gold_below"] += ex and w in golds
    scored = st["abstract"]["scored"] + st["title"]["scored"]
    # puansız (metni yok, gömülemedi ya da henüz hesaplanmadı) eser dışlanmaz, havuzda kalır
    counts = {"total": len(pool), "scored": scored, "missing": len(pool) - scored, "excluded": excluded,
              "auto_excluded": auto_ex, "included": len(pool) - excluded, "stages": st,
              "overridden_include": over_inc, "overridden_exclude": over_exc, "threshold": crit["threshold"],
              "threshold_title": crit["threshold_title"], "method": crit["method"], "gold_total": len(golds),
              "gold_kept": len(gold_keep), "gold_lost": len(gold_lost), "band": len(band),
              "ai_band": width, "classifier": bool(clf)}
    return {"counts": counts, "auto": auto, "pool": pool, "golds": golds, "gold_keep": gold_keep, "gold_lost": gold_lost,
            "band": sorted(band)}


def step_ctx(conn, pid: int, rows: dict, data: dict) -> dict:
    """save_step için (api_research): sayılar, süren görev, puanlar güncel mi."""
    calib = calib_data(rows)
    if data.get("skipped"):
        return {"counts": {}, "running": False, "current": True, "calib": calib}
    crit = research.sim_criteria(data.get("criteria") or {})
    sc = sim_screen(conn, pid, rows, crit)
    return {"counts": sc["counts"], "running": _task() is not None, "auto": sc["auto"], "gold_keep": sc["gold_keep"],
            "calib": calib, "classifier": classifier(rows, crit) is not None}


def _status(conn, pid: int, rows: dict, crit: dict) -> dict:
    text, qh = _effective(rows, crit)
    sc = sim_screen(conn, pid, rows, crit)
    emb = conn.execute("SELECT count(*) AS n FROM work_embeddings WHERE model = %s AND work_id = ANY(%s)",
                       (crit["model"], list(sc["pool"]))).fetchone()["n"]
    return {"counts": sc["counts"], "embedded": emb, "query_default": research.sim_query_text(rows), "query": text,
            "model": crit["model"], "sc": sc}


class SimIn(BaseModel):
    criteria: dict = {}
    limit: int | None = Field(None, ge=1, le=10_000_000)


def _crit(body: SimIn) -> dict:
    try:
        return research.sim_criteria(body.criteria or {})
    except research.StepError as e:
        raise HTTPException(e.status, str(e))


def _provider_info() -> dict:
    try:
        p = _provider()
    except HTTPException as e:
        return {"provider": None, "provider_error": e.detail}
    return {"provider": {"name": p["name"], "kind": p["kind"], "model": p.get("model"), "cloud": p.get("cloud"),
                         "allow_data": p.get("allow_data")},
            "speed": api_ai.speed("sim", p)}


@router.post("/api/research/{pid}/sim/status")
def sim_status(pid: int, body: SimIn):
    """n. adımı: adaylar, puanı güncel olan / eksik, gömülmüş eser, dağılım ve eşiğin sonucu, örnekler."""
    crit = _crit(body)

    def run():
        with db.connect() as conn:
            _, rows = _load(conn, pid)
            st = _status(conn, pid, rows, crit)
            sc = st.pop("sc")
            th = {"abstract": crit["threshold"], "title": crit["threshold_title"]}
            golds = sc["golds"]
            groups, rids = {}, set()
            for g in ("abstract", "title"):   # 4.2.2 iki aşama: her birinin dağılımı ve örnekleri ayrı
                scored = sorted(((v[1], w, v[0], v[3]) for w, v in sc["pool"].items()
                                 if v[1] is not None and bool(v[2]) == (g == "title")), key=lambda x: x[0])
                picks: dict[str, list] = {}
                if scored:
                    picks["lowest"] = scored[:SAMPLES]
                    picks["highest"] = scored[-SAMPLES:][::-1]
                    if th[g] is not None:
                        picks["below"] = [x for x in scored if x[0] < th[g]][-SAMPLES:][::-1]
                        picks["above"] = [x for x in scored if x[0] >= th[g]][:SAMPLES]
                    picks["gold"] = [x for x in scored if x[1] in golds][:50]   # 4.2.3 altın set, en düşükten
                groups[g] = (topic_sim.histogram([x[0] for x in scored]), picks)
                rids |= {x[2] for v in picks.values() for x in v}
            info = {r["id"]: dict(r) for r in conn.execute(
                "SELECT id, title, year, container FROM records WHERE id = ANY(%s)", (sorted(rids),))} if rids else {}
            item = lambda x: {**info.get(x[2], {"id": x[2]}), "score": round(x[0], 4), "gold": x[1] in golds,
                              "parts": [round(v, 3) for v in x[3]] if x[3] else None}
            st["stages"] = {g: {"histogram": h, "samples": {k: [item(x) for x in v] for k, v in picks.items()}}
                            for g, (h, picks) in groups.items()}
            st["signals"] = [{k: x[k] for k in ("kind", "key", "label")} for x in research.sim_signals(rows, crit)]
            st["calib"] = calib_eval(conn, pid, rows, crit, sc)
        return st
    out = _db_call(run)
    t = _task()
    return {**out, "task": t.snapshot() if t else None, **_provider_info()}


@router.post("/api/research/{pid}/sim/run")
def sim_run(pid: int, body: SimIn):
    """Eksik eserleri gömer ve puanları hesaplar (arka plan görevi; limit: önce bu kadar eserle dene)."""
    crit = _crit(body)
    if _task():
        raise HTTPException(409, "Konu benzerliği hesaplaması zaten sürüyor.")
    p = _provider()
    if p["kind"] == "anthropic":
        raise HTTPException(409, f"“{p['name']}” gömme desteklemiyor; Admin > Ayarlar > Yapay zekâ > Görev yönlendirme'de "
                                 "Konu benzerliği için Ollama, OpenAI uyumlu ya da Gemini sağlayıcısı seçin.")
    if p.get("cloud") and not p.get("allow_data"):
        raise HTTPException(409, f"“{p['name']}” bulut sağlayıcısına kayıt verisi gönderme onayı verilmemiş.")

    def run():
        with db.connect() as conn:
            proj, rows = _load(conn, pid)
            step = next(x for x in research.view(proj, rows) if x["key"] == "topic_ai")
            if not step["accessible"]:
                raise HTTPException(409, "Önceki adımlar tamamlanmadan konu benzerliği hesaplanamaz.")
            return proj, research.sim_signals(rows, crit)
    proj, sig = _db_call(run)
    text = sig[0]["text"]
    if not text:
        raise HTTPException(422, "Konu metni boş: c. Araştırma sorusu adımını doldurun ya da konu metnini yazın.")
    params = {"research_id": pid, "provider": p["id"], "model": crit["model"], "query": text, "signals": sig,
              "limit": body.limit}
    snap = _start_task("topic_sim", params, detail=f"{proj['name'][:60]}: konu benzerliği", log=True)
    return {"task": snap}


def _embed_works(p: dict, model: str, works: list[int], progress, cancelled, state, limit: int | None = None,
                 texts_of=topic_sim.work_texts, hash_of=topic_sim.text_hash, table: str = "work_embeddings",
                 task_key: str = "topic_ai") -> tuple[int, int, str | None, int]:
    """Eksik ya da metni değişmiş eserleri gömer, work_embeddings'e yazar (n. konu benzerliği ve j. Bilgisiz sıralaması).
    4.5.2: Kütüphane'nin anlamsal dizini de kullanır (texts_of / hash_of / table / task_key: semantic.py, work_semantic).
    İdempotent: gömülmüş eser atlanır; bağlantı kesilirse bekler. 4.2.2: toplu istek başarısız olursa eserler tek tek
    denenir; yine gömülemeyen eser atlanır (puansız kalır, dışlanmaz); art arda FAILS_MAX eser atlanırsa durur.
    Dönüş: (gömülen, toplam, durma nedeni, atlanan)."""
    todo: list[tuple[int, str, bool, str]] = []
    for i in range(0, len(works), TEXT_CHUNK):
        if cancelled():
            break
        chunk = works[i:i + TEXT_CHUNK]
        progress("Eserlerin metinleri hazırlanıyor", min(i + TEXT_CHUNK, len(works)), len(works))
        with db.connect() as conn:
            texts = texts_of(conn, chunk)
            have = {r["work_id"]: r["text_hash"] for r in conn.execute(
                f"SELECT work_id, text_hash FROM {table} WHERE model = %s AND work_id = ANY(%s)", (model, chunk))}
        for w in chunk:
            if w in texts:
                txt, sparse = texts[w]
                h = hash_of(txt)
                if have.get(w) != h:
                    todo.append((w, txt, sparse, h))
    if limit:
        todo = todo[:limit]
    total, done, fails, waited, stop = len(todo), 0, 0, 0, None
    size, single_left, skipped, bad_run = EMBED_BATCH, 0, 0, 0
    budget_chars = max(500, ai.ctx_tokens(p) * 3)   # bir metin bağlam penceresini aşmasın (kabaca 3 karakter / belirteç)
    while todo and not cancelled():
        batch = todo[:size]
        progress(f"Eserler vektöre çevriliyor ({model})", done, total)
        try:
            r = api_ai.gateway.embed(p, [x[1][:budget_chars] for x in batch], task_key, keep_alive=ai.KEEP_ALIVE_TASK)
        except ai.ConnectError as e:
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
            if size > 1:                       # sorunlu metni ayıklamak için bu dilim tek tek
                size, single_left = 1, len(batch)
                continue
            fails += 1
            if fails < SINGLE_TRIES:
                time.sleep(min(30, 2 ** fails))
                continue
            # bu eser gömülemedi: atlanır, puansız kalır (havuzda kalır)
            skipped += 1
            bad_run += 1
            fails = 0
            del todo[:1]
            single_left -= 1
            if single_left <= 0:
                size = EMBED_BATCH
            if bad_run >= FAILS_MAX:
                stop = f"Art arda {FAILS_MAX} eser vektöre çevrilemedi: {e}"
                break
            continue
        fails = waited = bad_run = 0
        api_ai.record_speed("sim", p, r["duration_s"], len(batch))
        with db.connect() as conn, conn.cursor() as cur:
            cur.executemany(
                f"""INSERT INTO {table} (work_id, model, text_hash, sparse, vec) VALUES (%s, %s, %s, %s, %s)
                   ON CONFLICT (work_id, model) DO UPDATE SET text_hash = EXCLUDED.text_hash, sparse = EXCLUDED.sparse,
                   vec = EXCLUDED.vec, created_at = now()
                   WHERE EXISTS (SELECT 1 FROM works w WHERE w.id = EXCLUDED.work_id)""",
                [(w, model, h, sparse, topic_sim.pack(v)) for (w, _, sparse, h), v in zip(batch, r["vectors"])])
        done += len(batch)
        state["done"] = done
        del todo[:len(batch)]
        if size == 1:
            single_left -= 1
            if single_left <= 0:
                size = EMBED_BATCH
    return done, total, stop, skipped


def _query_vec(p: dict, text: str):
    return topic_sim.unpack(topic_sim.pack(api_ai.gateway.embed(p, [text], "topic_ai")["vectors"][0]))


@task("topic_sim")
def _task_topic_sim(params, progress, cancelled, state):
    """Adayları (eksik ya da metni değişmiş olanları) gömer, konu metnini ve PICOS öğelerini gömer, kavram gruplarının
    kelime puanını hesaplar, puanları yazar. İdempotent: gömülmüş eser atlanır (kaldığı yerden sürer); bitince yerel
    model boşalır."""
    pid, model, qtext = params["research_id"], params["model"], params["query"]
    sig = params.get("signals") or [{"kind": "query", "key": "query", "label": "Konu metni", "text": qtext}]
    p = {**api_ai.provider(pid=params["provider"]), "model": model}
    t0 = time.time()
    progress("Konu benzerliğine girecek eserler belirleniyor", 0, 0)
    with db.connect() as conn:
        works = sorted(_cands(conn, pid))
    done, total, stop, skipped = _embed_works(p, model, works, progress, cancelled, state, params.get("limit"))
    scored = 0
    if not cancelled() and not stop:
        progress("Konu metni ve PICOS öğeleri vektöre çevriliyor, benzerlikler hesaplanıyor", done, total)
        dense = [x for x in sig if x["kind"] in ("query", "element")]
        try:
            r = api_ai.gateway.embed(p, [x["text"] for x in dense], "topic_ai")
            qvs = [topic_sim.unpack(topic_sim.pack(v)) for v in r["vectors"]]
        except ai.AIError as e:
            stop = f"Konu metni vektöre çevrilemedi: {e}"
        else:
            scored = _write_scores(pid, model, _signals_hash(model, sig), sig, qvs)
    ai.unload(p)
    if stop and not done and not scored:
        raise RuntimeError(stop)
    return {"summary": f"{done} / {total} eser vektöre çevrildi; {scored} eserin konu benzerliği hesaplandı."
                       + (f" {skipped} eser vektöre çevrilemedi (puansız, havuzda kalır)." if skipped else "")
                       + (f" {stop}" if stop else ""),
            "embedded": done, "total": total, "scored": scored, "skipped": skipped, "stopped": stop, "model": model,
            "duration_s": round(time.time() - t0, 1), "cancelled": cancelled()}


# --- 4.1.5 j. Bilgisiz eserlerin sıralaması ---------------------------------------------------------------------------
# Özeti olmayan ve başlığında hiçbir kavram grubu geçmeyen eserlerin başlığı gömülür, araştırma konusuna (protokolden)
# benzerliği research_kw_scores'a yazılır; j. hesabı en benzer dilimi yapay zekâ bandına alır (api_research._kw_screen).

def rank_task(pid: int | None = None):
    return next((j for j in scan_jobs.values() if j.kind == "kw_rank" and j.state == "running"
                 and (pid is None or ((j.persist or {}).get("params") or {}).get("research_id") == pid)), None)


@router.post("/api/research/{pid}/topic/rank")
def topic_rank(pid: int):
    """j. adımın kaydedilmiş ölçütleriyle Bilgisiz eserleri sıralar (arka plan görevi; kaldığı yerden sürer)."""
    from api_research import _kw_criteria
    try:
        p = _provider()
    except HTTPException as e:
        raise HTTPException(e.status_code, e.detail)
    if p.get("cloud") and not p.get("allow_data"):
        raise HTTPException(409, f"“{p['name']}” bulut sağlayıcısına kayıt verisi gönderme onayı verilmemiş (Admin > Ayarlar > Yapay zekâ).")
    if rank_task() or _task():
        raise HTTPException(409, "Başka bir gömme işi sürüyor; bitmesini bekleyin.")

    def run():
        with db.connect() as conn:
            pr, rows = _load(conn, pid)
            s = next(x for x in research.view(pr, rows) if x["key"] == "topic_screen")
            if not s["accessible"]:
                raise HTTPException(409, "Önceki adımlar tamamlanmadan bu adımda işlem yapılamaz.")
            crit = _kw_criteria(rows, ((rows.get("topic_screen") or {}).get("data") or {}).get("criteria"))
            if not crit.get("rank"):
                raise HTTPException(422, "Önce “Bilgisiz eserleri benzerliğe göre sırala” seçeneğini açıp taslağı kaydedin.")
            return pr, crit["rank"]
    pr, rk = _db_call(run)
    snap = _start_task("kw_rank", {"research_id": pid, "provider": p["id"], "model": rk["model"], "query": rk["query"]},
                       detail=f"{pr['name'][:60]}: Bilgisiz eserlerin sıralaması ({rk['model']})", log=True)
    return {"task": snap}


@task("kw_rank")
def _task_kw_rank(params, progress, cancelled, state):
    """Bilgisiz eserleri gömer ve konu metnine benzerliklerini yazar (araştırmanın eski puanları silinir)."""
    from api_research import _kw_criteria, _kw_screen
    pid, model, qtext = params["research_id"], params["model"], params["query"]
    p = {**api_ai.provider(pid=params["provider"]), "model": model}
    t0 = time.time()
    progress("Bilgisiz eserler belirleniyor", 0, 0)
    with db.connect() as conn:
        _, rows = _load(conn, pid)
        crit = _kw_criteria(rows, ((rows.get("topic_screen") or {}).get("data") or {}).get("criteria"))
        works = sorted(_kw_screen(conn, pid, crit)["sparse"]) if crit["groups"] else []
    done, total, stop, _ = _embed_works(p, model, works, progress, cancelled, state)
    scored = 0
    if works and not cancelled() and not stop:
        progress("Konu metni vektöre çevriliyor ve benzerlikler hesaplanıyor", done, total)
        try:
            qv = _query_vec(p, qtext)
        except ai.AIError as e:
            stop = f"Konu metni vektöre çevrilemedi: {e}"
        else:
            qh = topic_sim.query_hash(model, qtext)
            with db.connect() as conn:
                vecs = conn.execute("SELECT work_id, vec FROM work_embeddings WHERE model = %s AND work_id = ANY(%s)",
                                    (model, works)).fetchall()
                conn.execute("DELETE FROM research_kw_scores WHERE project_id = %s", (pid,))
                with conn.cursor() as cur:
                    cur.executemany("INSERT INTO research_kw_scores (project_id, work_id, score, model, qhash) VALUES (%s, %s, %s, %s, %s)",
                                    [(pid, r["work_id"], topic_sim.similarity(topic_sim.unpack(r["vec"]), qv), model, qh) for r in vecs])
            scored = len(vecs)
    ai.unload(p)
    if stop and not done and not scored:
        raise RuntimeError(stop)
    return {"summary": f"{len(works)} Bilgisiz eserden {done} tanesi vektöre çevrildi; {scored} eser sıralandı."
                       + (f" {stop}" if stop else ""),
            "embedded": done, "total": len(works), "scored": scored, "stopped": stop, "model": model,
            "duration_s": round(time.time() - t0, 1), "cancelled": cancelled()}


def _lexical(conn, works: list[int], groups: list[list[str]]):
    """Kavram gruplarının kelime puanı (eser × grup): grubun terimlerinden biri (OR) için ts_rank_cd, eserin arama
    dizinindeki (work_search: başlık, anahtar kelime / MeSH, özet ağırlıklı) metninde. Dizinde olmayan eser 0."""
    import numpy as np
    out = np.zeros((len(works), len(groups)))
    pos = {w: i for i, w in enumerate(works)}
    for j, terms in enumerate(groups):
        tsq = " | ".join(f"({q})" for q in (textsearch.tsquery_text(t) for t in terms) if q)
        if not tsq:
            continue
        for r in conn.execute(f"""SELECT ws.work_id, ts_rank_cd(ws.tsv, q) AS v
                                  FROM work_search ws, to_tsquery('{textsearch.CONFIG}', %s) q
                                  WHERE ws.work_id = ANY(%s) AND ws.tsv @@ q""", (tsq, works)):
            out[pos[r["work_id"]], j] = r["v"]
    return out


def _write_scores(pid: int, model: str, qh: str, sig: list[dict], qvs: list) -> int:
    """Adayların (vektörü olanların) puanları: kosinüs (konu metni) ve 4.2.3 birleşik puan, aşama (özetli / yalnızca
    başlık) içinde ayrı sıralanır. Araştırmanın eski puanları silinir."""
    import numpy as np
    with db.connect() as conn:
        db.apply_tuning(conn)
        rows = conn.execute("SELECT work_id, sparse, vec FROM work_embeddings WHERE model = %s AND work_id = ANY(%s)",
                            (model, sorted(_cands(conn, pid)))).fetchall()
        works = [r["work_id"] for r in rows]
        cos = topic_sim.cosines([r["vec"] for r in rows], qvs)
        lex = [x["terms"] for x in sig if x["kind"] == "lexical"]
        mat = np.hstack([cos, _lexical(conn, works, lex)]) if lex else cos
        kinds = [x["kind"] for x in sig if x["kind"] != "lexical"] + ["lexical"] * len(lex)
        fused, parts = np.zeros(len(works)), np.zeros(mat.shape)
        for sparse in (False, True):
            idx = [i for i, r in enumerate(rows) if bool(r["sparse"]) == sparse]
            if idx:
                fused[idx], parts[idx] = topic_sim.fuse(mat[idx], kinds)
        out = [(pid, w, float(cos[i, 0]), rows[i]["sparse"], model, qh, round(float(fused[i]), 5),
                [round(float(v), 4) for v in parts[i]]) for i, w in enumerate(works)]
        conn.execute("DELETE FROM research_similarity WHERE project_id = %s", (pid,))
        with conn.cursor() as cur:
            cur.executemany("""INSERT INTO research_similarity (project_id, work_id, score, sparse, model, qhash, fused, parts)
                               VALUES (%s, %s, %s, %s, %s, %s, %s, %s)""", out)
    return len(out)


def recompute_after_decision(conn, pid: int, rows: dict, saved: dict) -> dict:
    """set_decisions (api_research) için: kaydedilmiş ölçütlerle sonuç."""
    return sim_screen(conn, pid, rows, research.sim_criteria(saved or {}))



# --- 4.3.2 doğrulama örneklemi ve sınıflandırıcı (v4 tasarımı §7.4, B9) -------------------------------------------------

def calib_eval(conn, pid: int, rows: dict, crit: dict, sc: dict) -> dict:
    """Örneklemin durumu ve aşama başına değerlendirme (sim_calib.evaluate) seçili yöntemin puanlarıyla; puanlama
    yöntemlerinin işaretli eserlerde AUC'si (birleşik, kosinüs, sınıflandırıcı)."""
    cal = calib_data(rows)
    sample = cal.get("sample") or []
    labels = cal.get("labels") or {}
    out = {"size": len(sample), "labeled": sum(1 for x in sample if str(x["rid"]) in labels), "at": cal.get("at"),
           "target": crit["target_recall"], "stages": {}, "classifier": None}
    clf = cal.get("classifier")
    if clf:
        out["classifier"] = {k: clf.get(k) for k in ("n_pos", "n_neg", "auc_cv", "auc_fused", "at", "gold")} | {
            "cv": "oof" in clf,
            "valid": classifier(rows, crit) is not None}
    if not sample:
        return out
    th = {"abstract": crit["threshold"], "title": crit["threshold_title"]}
    # 4.4.18 sınıflandırıcıyla ölçüm: eğitimde kullanılan eser için çapraz doğrulama tahmini (kendi işaretini görmemiş
    # model), eğitimden sonra işaretlenen eser için sınıflandırıcının puanı (o da işaretini görmemiş)
    oof = (clf.get("oof") or {}) if crit["method"] == "classifier" and out["classifier"] and out["classifier"]["valid"] else {}
    out["cv_scores"] = bool(oof)
    for g in ("abstract", "title"):
        items = []
        for x in sample:
            lab = labels.get(str(x["rid"]))
            v = sc["pool"].get(x["work"])
            if not lab or not v or v[1] is None or bool(v[2]) != (g == "title"):
                continue
            score = oof.get(str(x["work"]), v[1])
            items.append({"score": score, "rel": lab == "relevant", "weight": x["weight"], "stratum": x["stratum"]})
        if items:
            out["stages"][g] = sim_calib.evaluate(items, th[g], crit["target_recall"])
    # yöntemlerin ayırma gücü (işaretli eserlerde)
    work_of = {str(x["rid"]): x["work"] for x in sample}
    lab = {work_of[k]: v == "relevant" for k, v in labels.items() if k in work_of}
    if lab:
        sims = {r["work_id"]: (r["score"], r["fused"]) for r in conn.execute(
            """SELECT work_id, score, fused FROM research_similarity WHERE project_id = %s AND model = %s AND qhash = %s
               AND work_id = ANY(%s)""", (pid, crit["model"], _effective(rows, crit)[1], list(lab)))}
        ws = [w for w in lab if w in sims]
        out["auc"] = {"cosine": sim_calib.auc([sims[w][0] for w in ws], [lab[w] for w in ws]),
                      "fused": sim_calib.auc([sims[w][1] or 0 for w in ws], [lab[w] for w in ws])}
    return out


def _calib_save(conn, pid: int, calib: dict) -> None:
    """Doğrulama örneklemini adımın verisine yazar (adımın durumu ve diğer verisi değişmez)."""
    conn.execute("""INSERT INTO research_steps (project_id, step, state, data, updated_at)
                    VALUES (%s, 'topic_ai', 'draft', %s, now())
                    ON CONFLICT (project_id, step) DO UPDATE SET data = research_steps.data || EXCLUDED.data,
                      updated_at = now()""", (pid, Jsonb({"calib": calib})))


CALIB_ABSTRACT = 1200


def _calib_view(conn, pid: int, rows: dict) -> dict:
    cal = calib_data(rows)
    sample = cal.get("sample") or []
    labels = cal.get("labels") or {}
    info = _records_info(conn, [x["rid"] for x in sample], CALIB_ABSTRACT)
    items = [{**info[x["rid"]], "label": labels.get(str(x["rid"])), "stratum": x["stratum"]}
             for x in sample if x["rid"] in info]
    return {"size": len(sample), "labeled": sum(1 for x in items if x["label"]), "items": items, "at": cal.get("at")}


class SampleIn(BaseModel):
    criteria: dict = {}
    size: int = Field(sim_calib.SIZE_DEFAULT, ge=20, le=500)


@router.post("/api/research/{pid}/sim/sample")
def sim_sample(pid: int, body: SampleIn):
    """Doğrulama örneklemi çeker (katmanlı: aşama × puan dilimi, seçili yöntemin puanlarıyla). Önceki örneklemdeki
    işaretler örneklemde kalan eserler için korunur; sınıflandırıcı silinir (yeniden eğitilir)."""
    crit = _crit(body)

    def run():
        with db.connect() as conn:
            conn.execute("SELECT 1 FROM research_projects WHERE id = %s FOR UPDATE", (pid,))
            p, rows = _load(conn, pid)
            s = next(x for x in research.view(p, rows) if x["key"] == "topic_ai")
            if not s["accessible"]:
                raise HTTPException(409, "Önceki adımlar tamamlanmadan bu adımda işlem yapılamaz.")
            if crit["method"] == "classifier":   # örneklem sınıflandırıcıdan bağımsız: birleşik puanla katmanlanır
                crit["method"] = "fused"
            sc = sim_screen(conn, pid, rows, crit)
            scored = [(w, v[0], v[1], v[2]) for w, v in sc["pool"].items() if v[1] is not None]
            if not scored:
                raise HTTPException(422, "Önce benzerliği hesaplayın: örneklem puanı olan eserlerden çekilir.")
            sample = sim_calib.draw(scored, body.size)
            old = calib_data(rows).get("labels") or {}
            keep = {str(x["rid"]) for x in sample}
            from datetime import datetime, timezone
            cal = {"sample": sample, "labels": {k: v for k, v in old.items() if k in keep},
                   "at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "pool": len(scored)}
            _calib_save(conn, pid, cal)
            _event(conn, pid, "topic_ai", "calib_sample", {"n": len(sample), "pool": len(scored)})
            return _calib_view(conn, pid, {**rows, "topic_ai": {**(rows.get("topic_ai") or {}),
                                                                "data": {**((rows.get("topic_ai") or {}).get("data") or {}), "calib": cal}}})
    return _db_call(run)


@router.get("/api/research/{pid}/sim/sample")
def sim_sample_view(pid: int):
    """Doğrulama örneklemindeki eserler (başlık, özet) ve işaretleri."""
    def run():
        with db.connect() as conn:
            _, rows = _load(conn, pid)
            return _calib_view(conn, pid, rows)
    return _db_call(run)


class CalibLabel(BaseModel):
    record_id: int
    label: str | None = Field(None, pattern="^(relevant|irrelevant)$")   # boş: işaret kaldırılır


@router.post("/api/research/{pid}/sim/sample/label")
def sim_sample_label(pid: int, body: CalibLabel):
    """Doğrulama örnekleminde bir eserin işareti (ilgili / ilgisiz). Karar değildir: eser havuzda olduğu gibi kalır."""
    def run():
        with db.connect() as conn:
            conn.execute("SELECT 1 FROM research_projects WHERE id = %s FOR UPDATE", (pid,))
            _, rows = _load(conn, pid)
            cal = calib_data(rows)
            if body.record_id not in {int(x["rid"]) for x in cal.get("sample") or []}:
                raise HTTPException(404, "Eser doğrulama örnekleminde değil.")
            labels = {k: v for k, v in (cal.get("labels") or {}).items() if k != str(body.record_id)}
            if body.label:
                labels[str(body.record_id)] = body.label
            cal["labels"] = labels
            _calib_save(conn, pid, cal)
            return {"labeled": len(labels), "size": len(cal.get("sample") or [])}
    return _db_call(run)


@router.post("/api/research/{pid}/sim/classifier")
def sim_classifier(pid: int, body: SimIn):
    """Sınıflandırıcıyı örneklemin işaretleriyle (ve altın setle: ilgili) eğitir; adımın verisine yazar. Puanlar
    (model, konu metni, sinyaller) değişirse geçersiz olur."""
    crit = _crit(body)

    def run():
        with db.connect() as conn:
            conn.execute("SELECT 1 FROM research_projects WHERE id = %s FOR UPDATE", (pid,))
            _, rows = _load(conn, pid)
            cal = calib_data(rows)
            labels = cal.get("labels") or {}
            work_of = {str(x["rid"]): x["work"] for x in cal.get("sample") or []}
            lab = {work_of[k]: v == "relevant" for k, v in labels.items() if k in work_of}
            golds = {x["work_id"] for x in gold.report(conn, pid)["items"] if x.get("work_id")} - set(lab)
            qh = _effective(rows, crit)[1]
            sims = {r["work_id"]: r for r in conn.execute(
                """SELECT work_id, sparse, parts, fused FROM research_similarity WHERE project_id = %s AND model = %s
                   AND qhash = %s AND work_id = ANY(%s)""", (pid, crit["model"], qh, sorted(set(lab) | golds)))}
            ws = [w for w in lab if w in sims]
            data = [(sim_calib.features(sims[w]["parts"], sims[w]["sparse"]), lab[w], "sample") for w in ws]
            data += [(sim_calib.features(sims[w]["parts"], sims[w]["sparse"]), True, "gold") for w in golds if w in sims]
            res = sim_calib.train(data)
            if res.get("error"):
                raise HTTPException(422, res["error"])
            # 4.4.18 örneklem eserlerinin çapraz doğrulama tahmini (duyarlılık ve önerilen eşik bunlarla ölçülür);
            # birleşik puanın AUC'si sınıflandırıcınınkiyle aynı eserlerde (tahmini olan örneklem eserleri)
            oof = res.pop("oof")
            res["oof"] = {str(w): round(oof[i], 5) for i, w in enumerate(ws) if oof[i] is not None}
            wa = [w for w in ws if str(w) in res["oof"]]
            from datetime import datetime, timezone
            cal["classifier"] = {**res, "qhash": qh, "model": crit["model"], "gold": sum(1 for x in data if x[2] == "gold"),
                                 "auc_fused": sim_calib.auc([sims[w]["fused"] or 0 for w in wa], [lab[w] for w in wa]),
                                 "at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
            _calib_save(conn, pid, cal)
            _event(conn, pid, "topic_ai", "classifier", {k: cal["classifier"][k] for k in ("n_pos", "n_neg", "auc_cv", "auc_fused", "gold")})
            return {k: cal["classifier"][k] for k in ("n_pos", "n_neg", "auc_cv", "auc_fused", "gold", "at")}
    return _db_call(run)
