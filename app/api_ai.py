"""Yapay zekâ sağlayıcıları (Admin > Ayarlar > Yapay zekâ; 2.4.15). Kurallar ve istekler ai.py'de."""

from __future__ import annotations

import json
import os
import threading
import time
from typing import Any

from fastapi import APIRouter, HTTPException
from psycopg.types.json import Jsonb
from pydantic import BaseModel

import ai
import ai_advisor
import lang_detectors
from core import _db_call, log_event, settings_store
from db import db

router = APIRouter()
KEY = "ai"                      # settings.json bölümü
_lock = threading.Lock()


def _cfg() -> dict:
    c = settings_store.get(KEY)
    c.setdefault("providers", [])
    c.setdefault("tasks", {})
    c.setdefault("default", None)
    c.setdefault("upper", {})     # 4.1.1 görev → üst kademe sağlayıcısı (ai_layer.run)
    c.setdefault("second", {})    # 4.1.1 görev → ikinci hakem sağlayıcısı
    return c


def _save(c: dict) -> None:
    settings_store.put(KEY, c)


gateway = ai.Gateway(lambda k: _db_call(db.get_state, k), lambda k, v: _db_call(db.set_state, k, v),
                     lambda action, msg, details, level: log_event("events", action, msg, details, level))


def provider(pid: str | None = None, task: str | None = None) -> dict:
    """Kayıtlı sağlayıcı: kimliğiyle, ya da görevin yönlendirildiği / varsayılan sağlayıcı (diğer modüller için)."""
    c = _cfg()
    ids = {x["id"] for x in c["providers"]}
    routed = c["tasks"].get(task) if task else None
    pid = pid or (routed if routed in ids else None) or c["default"]   # dilde yerleşik model seçiliyse varsayılan
    p = next((x for x in c["providers"] if x["id"] == pid), None)
    if not p:
        raise HTTPException(409, "Yapay zekâ sağlayıcısı seçilmemiş (Admin > Ayarlar > Yapay zekâ).")
    return p


# 4.1.1 ortak katmanın kademeli görevleri (üst kademe ve ikinci hakem seçilebilir)
LAYERED = ("lang", "relations", "duplicates", "pubtype", "ta_screen", "charms")


# Dil kararının üç modeli (4.1.11): Görev yönlendirme'deki dil satırının üç sütunu (Sağlayıcı · model = Model 1,
# Üst kademe = Model 2, İkinci hakem = Model 3). Bu satırda yerleşik dil modelleri (MillID, Lingua) de seçilebilir;
# dil görevinde üst kademe / ikinci hakem zinciri yoktur, Dil tespiti sayfasında modellerden biri seçilip çalıştırılır.
LANG_TASK = "lang"
LANG_SLOTS = ("tasks", "upper", "second")
# 4.4.1 u. Veri çıkarımı (CHARMS) da üç modellidir (aynı sütunlar Model 1–3; yerleşik model yok): u. adımında modellerden
# biri seçilip çalıştırılır, yanıtlar model başına saklanıp yan yana karşılaştırılır.
CHARMS_TASK = "charms"
MULTI_TASKS = (LANG_TASK, CHARMS_TASK)


def lang_builtins() -> list[dict]:
    """Dil satırında seçilebilen yerleşik modeller (kurulumda olanlar)."""
    return [{"id": k, "name": d.name, "model": d.name, "builtin": True, "note": d.note}
            for k, d in ((k, lang_detectors.DETECTORS[k]) for k in lang_detectors.EXTRA) if d.available()]


def lang_models() -> list[dict]:
    """Dil kararının modelleri, sütun sırasıyla (slot 1–3): sağlayıcı (modeli seçilmiş ve açık) ya da yerleşik model
    ({builtin: True}). Model 1 seçilmemişse varsayılan sağlayıcı. Aynı model bir kez."""
    return slot_models(LANG_TASK, {b["id"]: b for b in lang_builtins()})


def slot_models(task: str, builtins: dict | None = None) -> list[dict]:
    """Üç modelli görevin (MULTI_TASKS) modelleri, sütun sırasıyla (slot 1–3)."""
    c = _cfg()
    builtins = builtins or {}
    out, seen = [], set()
    for i, key in enumerate(LANG_SLOTS, 1):
        v = c[key].get(task) or (c["default"] if key == "tasks" else None)
        m = builtins.get(v) or next((x for x in c["providers"] if x["id"] == v), None)
        if not m or (not m.get("builtin") and not (m.get("model") and m.get("enabled", True))):
            continue
        ident = m["id"] if m.get("builtin") else m["model"]
        if ident in seen:
            continue
        seen.add(ident)
        out.append({**m, "slot": i})
    return out


def lang_ai_models() -> list[dict]:
    """Dil kararının yapay zekâ modelleri (yerleşikler hariç)."""
    return [m for m in lang_models() if not m.get("builtin")]


def chain_ids(task: str) -> dict:
    """Görevin sağlayıcı zinciri (kimlikler): ana, üst kademe, ikinci hakem; görev başlarken params'a yazılır."""
    c = _cfg()
    main = provider(task=task)["id"]
    ids = {x["id"] for x in c["providers"]}
    pick = lambda k: (lambda v: v if v in ids and v != main else None)(c[k].get(task))
    if task in MULTI_TASKS:   # dilde ve CHARMS'ta üst kademe / ikinci hakem sütunları Model 2 / 3'tür, zincir değil
        return {"main": main, "upper": None, "second": None}
    return {"main": main, "upper": pick("upper"), "second": pick("second")}


def chain(ids: dict) -> dict:
    """Kimliklerden sağlayıcılar (silinmiş üst kademe / ikinci hakem atlanır; ana sağlayıcı yoksa 409)."""
    c = _cfg()
    get = lambda pid: next((x for x in c["providers"] if x["id"] == pid and x.get("model")), None) if pid else None
    out = {"main": provider(pid=ids["main"]), "upper": get(ids.get("upper")), "second": get(ids.get("second"))}
    return out


def unload_chain(ch: dict) -> None:
    for p in {x["id"]: x for x in ch.values() if x}.values():
        ai.unload(p)


class _Cache:
    """ai_layer önbelleği (ai_cache tablosu; türetilmiş, yedeğe girmez)."""

    def get(self, keys: list[str]) -> dict:
        if not keys:
            return {}
        def run():
            with db.connect() as conn:
                return {r["key"]: r["result"] for r in conn.execute("SELECT key, result FROM ai_cache WHERE key = ANY(%s)", (keys,))}
        return _db_call(run)

    def put(self, rows: list[tuple]) -> None:
        def run():
            with db.connect() as conn, conn.cursor() as cur:
                cur.executemany("""INSERT INTO ai_cache (key, task, model, prompt_version, result) VALUES (%s, %s, %s, %s, %s)
                                   ON CONFLICT (key) DO UPDATE SET result = EXCLUDED.result, created_at = now()""",
                                [(k, t, m, v, Jsonb({x: y for x, y in g.items() if x != "cached"})) for k, t, m, v, g in rows])
        _db_call(run)


cache = _Cache()


# Öğe başına süre: görev başlamadan önce tahmini süre için. Ölçülen değer (görev × model, üstel ortalama)
# app_state ai_speed'de; ölçüm yoksa varsayılan (16 GB M1 Pro'da qwen3.5:9b ile ölçülen değerler).
SPEED_DEFAULT = {"lang": 2.5, "relation": 8.0, "dup": 7.5, "pubtype": 3.0, "ta": 8.0, "topic": 5.0, "leak": 20.0, "sim": 0.3, "ft": 45.0, "simai": 8.0, "charms": 90.0, "writing": 120.0, "refmatch": 12.0, "citecheck": 10.0, "probast": 120.0}   # sim: eser başına gömme (3.1.12); ft: tam metin (4.2.3)
SPEED_KEY = "ai_speed"


def _speeds() -> dict:
    try:
        return json.loads(_db_call(db.get_state, SPEED_KEY) or "{}")
    except ValueError:
        return {}


def speed(kind: str, p: dict) -> dict:
    """{sec: öğe başına saniye, measured: ölçüldü mü}."""
    v = _speeds().get(f"{kind}|{p.get('model')}")
    if v:
        return {"sec": float(v), "measured": True}
    base = SPEED_DEFAULT.get(kind, 8.0)
    return {"sec": base / 3 if p.get("cloud") else base, "measured": False}


def record_speed(kind: str, p: dict, seconds: float, items: int) -> None:
    """Bir isteğin öğe başına süresini ortalamaya katar (bekleme süreleri katılmaz)."""
    if items <= 0 or seconds <= 0:
        return
    s, k = _speeds(), f"{kind}|{p.get('model')}"
    cur = seconds / items
    s[k] = round(cur if k not in s else 0.8 * float(s[k]) + 0.2 * cur, 3)
    _db_call(db.set_state, SPEED_KEY, json.dumps(s))


def _now_hour() -> int:
    """Kullanıcının yerel saati (çalışma saatleri penceresi için; konteyner UTC olabilir)."""
    from datetime import datetime, timedelta, timezone
    try:
        from zoneinfo import ZoneInfo
        tz = ZoneInfo(os.environ.get("TZ") or "Europe/Istanbul")
    except Exception:
        tz = timezone(timedelta(hours=3))
    return datetime.now(tz).hour


SLOW_FACTOR, SLOW_MIN, REST = 3.0, 15.0, 180   # aşırı yavaşlama: ortalamanın 3 katı ve öğe başına ≥ 15 sn → 3 dk dinlen


def guard_slow(kind: str, p: dict, seconds: float, items: int, progress, cancelled, done: int, total: int) -> bool:
    """istek ölçülen ortalamanın çok üstünde sürdüyse (bellek dolup bilgisayar swap'a düştüğünde olur) yerel model
    bellekten boşaltılır ve görev dinlenir; bilgisayar toparlanınca sürer. Bulutta uygulanmaz."""
    if p.get("cloud") or items <= 0:
        return False
    avg = _speeds().get(f"{kind}|{p.get('model')}")
    per = seconds / items
    if not avg or per < SLOW_MIN or per < SLOW_FACTOR * float(avg):
        return False
    ai.unload(p)
    progress(f"Bilgisayar yavaşladı (bellek dolmuş olabilir): model bellekten boşaltıldı, {REST // 60} dk dinleniyor",
             done, total)
    for _ in range(REST):
        if cancelled():
            break
        time.sleep(1)
    return True   # aykırı süre ortalamaya katılmaz


# 4.4.6 kullanıcının durdurduğu ve bitmemiş görev de sürdürülebilir (önceden yalnızca açılışta yarıda kalan; paneldeki
# "Durdurup sonra kaldığı yerden sürdürebilirsiniz" notuna karşın durdurulan görevin devam düğmesi yoktu). Yalnızca bu
# kapsamın en son görevi: sonra başlayan / biten görev varsa eskisi sürdürülmez. Yeni görev başlarken kapatılan
# (drop_interrupted) görev "superseded" işaretlenir.
_LAST_STATES = ("interrupted", "cancelled", "done", "error", "running")


def interrupted_row(task_kind: str, match) -> dict | None:
    for row in _db_call(db.jobs_in_state, _LAST_STATES, f"task:{task_kind}"):
        if not match(((row["params"] or {}).get("params")) or {}):
            continue
        pr = row["progress"] or {}
        if row["state"] == "interrupted":
            return row
        if (row["state"] == "cancelled" and not pr.get("superseded")
                and pr.get("total") and (pr.get("done") or 0) < pr["total"]):
            return row
        return None
    return None


def resume_interrupted(task_kind: str, match) -> dict:
    """yarıda kalan yapay zekâ görevini aynı iş kimliği ve kontrol noktasıyla (işlenen sayısı korunur) sürdürür."""
    from core import _start_task
    row = interrupted_row(task_kind, match)
    if not row:
        raise HTTPException(404, "Sürdürülecek yarım görev yok.")
    saved = row["params"] or {}
    return _start_task(task_kind, saved.get("params") or {}, saved.get("detail"), log=saved.get("log", True),
                       job_id=row["id"], state=(row["progress"] or {}).get("state"))


def drop_interrupted(task_kind: str, match) -> None:
    """Yeni görev başlarken eski yarım görev kaydı kapatılır (uyarı ve devam düğmesi kalmasın)."""
    def run():
        with db.connect() as conn:
            for row in conn.execute("SELECT id, params FROM jobs WHERE kind = %s AND state IN ('interrupted', 'cancelled')",
                                    (f"task:{task_kind}",)):
                if match(((row["params"] or {}).get("params")) or {}):
                    conn.execute("""UPDATE jobs SET state = 'cancelled', progress = progress || '{"superseded": true}'::jsonb
                                    WHERE id = %s""", (row["id"],))
    _db_call(run)


def interrupted(task_kind: str, match) -> dict | None:
    """Sürdürülebilir son yapay zekâ görevi: açılışta yarıda kalan ya da kullanıcının durdurduğu (stopped);
    {done, total, message, stopped}; match(params) -> bool."""
    row = interrupted_row(task_kind, match)
    if not row:
        return None
    pr = row["progress"] or {}
    return {"done": pr.get("done"), "total": pr.get("total"), "message": row["error"], "at": row["updated_at"],
            "stopped": row["state"] == "cancelled"}


def pace(p: dict, progress, cancelled, done: int, total: int, first: bool = False) -> None:
    """Toplu görevde her istekten önce: yerel modelde istekler arası bekleme (bilgisayar soğusun, başka işler
    nefes alsın) ve çalışma saatleri dışında duraklama. Ayarlar her seferinde yeniden okunur (görev sürerken
    değiştirilebilir)."""
    try:
        p = provider(pid=p["id"])
    except HTTPException:
        pass
    cd = p.get("cooldown")
    if cd is None and not p.get("cloud"):
        cd = ai.COOLDOWN_DEFAULT
    if not first:
        for _ in range(int(cd or 0)):
            if cancelled():
                return
            time.sleep(1)
    while p.get("hours") and not ai.in_hours(p["hours"], _now_hour()) and not cancelled():
        progress(f"Çalışma saatleri dışında ({p['hours'].replace('-', '.00–')}.00); pencere açılınca kendiliğinden sürecek",
                 done, total)
        for _ in range(60):
            if cancelled():
                return
            time.sleep(1)
        try:
            p = provider(pid=p["id"])
        except HTTPException:
            return


def _view() -> dict:
    c = _cfg()
    used = {p["id"]: _db_call(gateway.used_today, p["id"]) for p in c["providers"]}
    presets = {k: {x: v for x, v in p.items() if x != "limits"} | {"limits": [list(x) for x in p.get("limits", [])]}
               for k, p in ai.PRESETS.items()}
    return {"presets": presets, "kinds": ai.KINDS, "tasks": ai.TASKS, "ready": sorted(ai.READY), "default": c["default"], "routing": c["tasks"],
            "layered": list(LAYERED), "upper": c["upper"], "second": c["second"], "lang_task": LANG_TASK, "multi_tasks": list(MULTI_TASKS), "lang_builtins": lang_builtins(),
            "providers": [{**ai.public(p), "used_today": used[p["id"]]} for p in c["providers"]]}


@router.get("/api/ai")
def ai_settings():
    return _view()


class ProviderIn(BaseModel):
    values: dict[str, Any] = {}


@router.post("/api/ai/providers")
def add_provider(body: ProviderIn):
    with _lock:
        c = _cfg()
        try:
            p = ai.clean_provider(body.values)
        except ai.AIError as e:
            raise HTTPException(422, str(e))
        c["providers"].append(p)
        c["default"] = c["default"] or p["id"]
        _save(c)
    log_event("events", "ai_provider_added", f"Yapay zekâ sağlayıcısı eklendi: {p['name']} ({p['kind']})", {"provider": p["id"]})
    return _view()


@router.put("/api/ai/providers/{pid}")
def update_provider(pid: str, body: ProviderIn):
    with _lock:
        c = _cfg()
        i = next((n for n, x in enumerate(c["providers"]) if x["id"] == pid), None)
        if i is None:
            raise HTTPException(404, "Sağlayıcı bulunamadı.")
        try:
            c["providers"][i] = ai.clean_provider(body.values, c["providers"][i])
        except ai.AIError as e:
            raise HTTPException(422, str(e))
        _save(c)
    return _view()


@router.delete("/api/ai/providers/{pid}")
def delete_provider(pid: str):
    with _lock:
        c = _cfg()
        if not any(x["id"] == pid for x in c["providers"]):
            raise HTTPException(404, "Sağlayıcı bulunamadı.")
        c["providers"] = [x for x in c["providers"] if x["id"] != pid]
        c["tasks"] = {k: v for k, v in c["tasks"].items() if v != pid}
        c["upper"] = {k: v for k, v in c["upper"].items() if v != pid}
        c["second"] = {k: v for k, v in c["second"].items() if v != pid}
        if c["default"] == pid:
            c["default"] = c["providers"][0]["id"] if c["providers"] else None
        _save(c)
    return _view()


class ProbeIn(BaseModel):
    id: str | None = None          # kayıtlı sağlayıcı (değerler üzerine uygulanır; kaydedilmez)
    values: dict[str, Any] = {}


def _probe(body: ProbeIn) -> dict:
    old = next((x for x in _cfg()["providers"] if x["id"] == body.id), None) if body.id else None
    if body.id and not old:
        raise HTTPException(404, "Sağlayıcı bulunamadı.")
    try:
        return ai.clean_provider(body.values, old)
    except ai.AIError as e:
        raise HTTPException(422, str(e))


@router.post("/api/ai/models")
def provider_models(body: ProbeIn):
    """Sağlayıcının model listesi (kaydetmeden; anahtar kayıtlıysa yeniden girmek gerekmez)."""
    p = _probe(body)
    try:
        models = ai.list_models(p)
    except ai.AIError as e:
        raise HTTPException(502, str(e))
    return {"models": models, "limits": {m["id"]: ai.default_limits(p["preset"], m["id"]) for m in models}}


@router.post("/api/ai/test")
def provider_test(body: ProbeIn):
    """Bağlantı testi: kısa bir istek (kayıt verisi gönderilmez; sağlayıcının günlük sayacına 1 istek yazılır)."""
    p = _probe(body)
    try:
        r = gateway.call(p, "Reply with the single word OK.", "test", max_tokens=16)
    except ai.AIError as e:
        raise HTTPException(502, str(e))
    return {"ok": True, "text": (r.get("text") or "").strip()[:200], "duration_s": r["duration_s"], "model": p["model"],
            "used_today": _db_call(gateway.used_today, p["id"]) if body.id else None}


class RoutingIn(BaseModel):
    default: str | None = None
    tasks: dict[str, str | None] = {}
    upper: dict[str, str | None] | None = None     # None: değişmez
    second: dict[str, str | None] | None = None


@router.put("/api/ai/routing")
def save_routing(body: RoutingIn):
    with _lock:
        c = _cfg()
        ids = {x["id"] for x in c["providers"]}
        if body.default and body.default not in ids:
            raise HTTPException(422, "Bilinmeyen sağlayıcı.")
        c["default"] = body.default
        lang_ids = ids | {b["id"] for b in lang_builtins()}   # dil satırında yerleşik modeller de
        ok = lambda k, v: v in (lang_ids if k == LANG_TASK else ids)
        c["tasks"] = {k: v for k, v in body.tasks.items() if k in ai.TASKS and ok(k, v)}
        for key in ("upper", "second"):
            if getattr(body, key) is not None:
                c[key] = {k: v for k, v in getattr(body, key).items() if k in LAYERED and ok(k, v)}
        c.pop("multi", None)   # 4.1.11'in ayrı Model 2 / 3 seçimi kaldırıldı (dilde üç sütun)
        _save(c)
    return _view()


# --- model önerisi (4.0.3): donanım ve yüklü Ollama modellerine göre görev başına yerel model ------------------------

def _ollama_info(c: dict) -> dict | None:
    """Kayıtlı (açık) ilk Ollama sağlayıcısının ya da varsayılan adresin sürümü, yüklü ve bellekteki modelleri."""
    p = next((x for x in c["providers"] if x["kind"] == "ollama" and x.get("enabled", True)), None)
    base = (p or {}).get("base_url") or ai.PRESETS["ollama"]["base_url"]
    try:
        tags = ai._request(base + "/api/tags", {}, timeout=3)
    except ai.AIError:
        return None
    info = {"url": base, "models": tags.get("models") or [], "version": None, "loaded": []}
    for path, key in (("/api/version", "version"), ("/api/ps", "loaded")):
        try:
            r = ai._request(base + path, {}, timeout=3)
            info[key] = r.get("version") if key == "version" else [
                {"name": m.get("name"), "gpu": round(100 * (m.get("size_vram") or 0) / m["size"]) if m.get("size") else None}
                for m in r.get("models") or []]
        except ai.AIError:
            pass
    return info


@router.get("/api/ai/advice")
def ai_advice():
    c = _cfg()
    hw = ai_advisor.detect()
    host, src = ai_advisor.host_memory(hw, c.get("host_mem_gb"))
    oi = _ollama_info(c)
    routing = {k: c["tasks"].get(k) or c["default"] for k in ai.TASKS}
    r = ai_advisor.recommend(hw, host, oi["models"] if oi else None, routing, c["providers"])
    return {"hardware": {**hw, "host_gb": host, "host_source": src}, "ollama": None if oi is None else {
        "version": oi["version"], "models": ai_advisor.installed(oi["models"]), "loaded": oi["loaded"]}, **r}


class HardwareIn(BaseModel):
    host_mem_gb: float | None = None   # boş: kendiliğinden (tahmin)


@router.put("/api/ai/hardware")
def save_hardware(body: HardwareIn):
    if body.host_mem_gb is not None and not 2 <= body.host_mem_gb <= 2048:
        raise HTTPException(422, "Bellek 2 ile 2048 GB arasında olmalı (boş: kendiliğinden).")
    with _lock:
        c = _cfg()
        c["host_mem_gb"] = body.host_mem_gb
        _save(c)
    return ai_advice()
