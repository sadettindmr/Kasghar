"""Admin: tablo bakımı, kotalar, yayın türleri, yedekleme / geri yükleme, fabrika ayarları, testler, ayarlar,
günlük ve çöp kutusu."""

from __future__ import annotations

import json
import os
import re
import shutil
import tempfile
import time
from pathlib import Path
from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

import backup
import pubtypes
import trash
from common import RateLimiter, SourceError
from core import (
    _db_call, _no_running_jobs, _start_scan, _start_task, auto_maintain, AUTO_MAINTAIN_ROWS, DATA_DIR, DERIVE_VERSION,
    get_source, load_type_overrides, log_event, save_target, scan_jobs, SETTINGS_SECTIONS, settings_store,
)
from db import db, TYPE_EXPR
from exportdir import export_dir
from fulltext import fulltext_store
from settings import PERFORMANCE
from sources import SOURCES

router = APIRouter()


@router.get("/api/maintenance")
def maintenance_status():
    last = _db_call(db.get_state, "table_maintenance")
    running = next((j.snapshot() for j in scan_jobs.values() if j.kind == "maintenance" and j.state == "running"), None)
    return {"tables": _db_call(db.table_stats), "last": json.loads(last) if last else None, "running": running,
            "auto_rows": AUTO_MAINTAIN_ROWS}


@router.post("/api/maintenance")
def run_maintenance():
    _db_call(lambda: db.status())
    return _start_task("maintenance", {"reason": "elle"}, detail="elle")


# --------------------------------------------------------------------------- #
# Kaynak kotaları (Admin > Ayarlar > Kaynaklar)
# --------------------------------------------------------------------------- #
def _quota_view(src) -> dict:
    """Kaynağın kotaları ve kimlik bilgilerinin durumu (e-posta / API anahtarı girilmiş mi; değerlerin
    kendisi gösterilmez)."""
    raw, eff = settings_store.get(src.id), settings_store.effective(src)
    creds = []
    for f in src.settings_fields:
        if f.type == "email":
            value, ok = (("girilmiş", True) if raw.get(f.key) else
                         ("Genel'deki iletişim e-postası kullanılıyor", True) if eff.get(f.key) else ("girilmemiş", False))
        elif f.type == "secret":
            value, ok = ("girilmiş", True) if raw.get(f.key) else ("girilmemiş", False)
        else:
            continue
        creds.append({"label": f.label, "value": value, "status": "ok" if ok else "missing"})
    if not src.settings_fields:
        creds.append({"label": "Kimlik bilgisi", "value": "gerekmiyor", "status": "ok"})
    rows = creds + src.quota(eff)
    until = RateLimiter.blocked_until(src.id)
    if until:  # kaynak bütçe / kota dolduğu için bekletiyor (Retry-After): süre dolmadan istek gönderilmez
        rows.append({"label": "Kaynak bekletiyor", "value": "yeni istek gönderilmiyor; bekleme bitişi", "at": until,
                     "status": "missing",
                     "note": "Süre kaynağın bildirdiğidir (günlük bütçe / kota doldu). Veritabanı sıfırlaması bunu etkilemez; "
                             "yeni API anahtarı kaydedilirse bekleme kaldırılır."})
    return {"source": src.id, "name": src.name, "rows": rows}


@router.get("/api/quotas")
def quotas():
    return [_quota_view(s) for s in SOURCES.values() if s.searchable]


@router.post("/api/quotas/refresh")
def refresh_quotas():
    """Her kaynağa tek bir ucuz istek (bağlantı testi) göndererek gözlenen kota bilgilerini tazeler
    (OpenAlex'te yalnızca filtreli istek: 0,0001 $)."""
    out = []
    for src in SOURCES.values():
        if not src.searchable:
            continue
        error = None
        try:
            src.check(settings_store.effective(src))
        except Exception as e:
            # bekletme zaten "Kaynak bekletiyor" satırında gösterilir
            error = None if RateLimiter.blocked_until(src.id) and "kullanım sınırı" in str(e) else str(e)
        out.append({**_quota_view(src), "error": error})
    return out


@router.get("/api/types")
def publication_types():
    """Kasghar'ın yayın türü sözlüğü ve kaynakların terimleriyle eşlemesi (Admin > Ayarlar > Yayın türleri)."""
    return {"groups": [{"key": k, "label": l} for k, l in pubtypes.GROUPS], "types": pubtypes.vocabulary(),
            "formats": pubtypes.format_vocabulary(), "designs": pubtypes.design_vocabulary(),
            "format_groups": [{"key": k, "label": l} for k, l in pubtypes.FORMAT_GROUPS],
            "design_groups": [{"key": k, "label": l} for k, l in pubtypes.DESIGN_GROUPS],
            "sources": pubtypes.source_mappings(SOURCES.values())}


class TypeOverride(BaseModel):
    source: str
    source_label: str = Field(min_length=1, max_length=200)
    type: str | None = None   # None: varsayılan eşlemeye dön


@router.put("/api/types/mapping")
def set_type_mapping(req: TypeOverride):
    if req.source not in SOURCES or (req.type and req.type not in pubtypes.TYPES):
        raise HTTPException(400, "Geçersiz kaynak veya tür.")
    key = req.type if req.type and req.type != pubtypes.default_key(req.source_label) else None
    target = key or pubtypes.default_key(req.source_label)
    fmt, design = pubtypes.split_key(target)
    label, group = pubtypes.FORMATS[fmt]
    n = _db_call(db.set_type_override, req.source, req.source_label, key, label, group,
                 pubtypes.DESIGNS[design][0] if design else None)
    load_type_overrides()
    log_event("events", "type_mapping", f"Yayın türü eşlemesi: {SOURCES[req.source].name} “{req.source_label}” → {label} ({n} kayıt)",
              {"source": req.source, "source_label": req.source_label, "type": target, "records": n})
    return {"records": n, "type": target, "label": label}


@router.get("/api/analysis/types")
def analysis_types():
    """Analiz > Yayın türleri: Kasghar türlerine göre eser sayıları (toplam ve kaynaklara göre)."""
    return _db_call(_analysis_types)


def _analysis_types():
    """İki eksen: yayın türü (type_label) ve çalışma türü (design_label); eser sayıları, kaynaklara göre."""
    with db.connect() as conn:
        rows = conn.execute(
            f"""SELECT {TYPE_EXPR} AS type, r.source, count(DISTINCT r.work_id) AS n
                FROM records r GROUP BY 1, 2""").fetchall()
        totals = {r["type"]: r["n"] for r in conn.execute(
            f"SELECT {TYPE_EXPR} AS type, count(DISTINCT r.work_id) AS n FROM records r GROUP BY 1")}
        drows = conn.execute("""SELECT COALESCE(design_label, '') AS d, source, count(DISTINCT work_id) AS n,
                                       count(DISTINCT work_id) FILTER (WHERE design_reliable) AS reliable
                                FROM records GROUP BY 1, 2""").fetchall()
        works = conn.execute("SELECT count(DISTINCT work_id) AS n FROM records").fetchone()["n"]
    by_source: dict = {}
    for r in rows:
        by_source.setdefault(r["type"], {})[r["source"]] = r["n"]
    vocab = pubtypes.format_vocabulary()
    for v in vocab:
        v["count"], v["by_source"] = totals.get(v["label"], 0), by_source.get(v["label"], {})
    dvocab = pubtypes.design_vocabulary() + [{"key": "", "label": "Belirtilmemiş", "group": "none", "group_label": "Belirtilmemiş"}]
    dsrc: dict = {}
    for r in drows:
        x = dsrc.setdefault(r["d"], {"count": 0, "reliable": 0, "by_source": {}})
        x["by_source"][r["source"]] = r["n"]
        x["count"] += r["n"]
        x["reliable"] += r["reliable"]
    for v in dvocab:
        x = dsrc.get(v["label"] if v["key"] else "", {})
        v["count"], v["reliable"], v["by_source"] = x.get("count", 0), x.get("reliable", 0), x.get("by_source", {})
    return {"groups": [{"key": k, "label": l} for k, l in pubtypes.FORMAT_GROUPS], "types": vocab, "works": works,
            "design_groups": [{"key": k, "label": l} for k, l in pubtypes.DESIGN_GROUPS] + [{"key": "none", "label": "Belirtilmemiş"}],
            "designs": dvocab, "sources": [{"id": s.id, "name": s.name} for s in SOURCES.values()]}


# --------------------------------------------------------------------------- #
# Yedekleme / geri yükleme ve otomatik testler (Ayarlar)
# --------------------------------------------------------------------------- #
# --- 3.2.2 yedekleme arka plan işi: yedekler sunucudaki klasörde (DATA_DIR/backups) tutulur, tarayıcı bağlantıyla indirir
# (eskiden zip tek istekte hazırlanıp tarayıcının belleğine alınıyordu: 4 GB'lık yedek indirilemiyordu, 17 dakika
# ilerleme yoktu). Geri yükleme tek yüklemeyle (ya da kayıt klasöründeki dosyadan) ve arka planda, ilerlemeyle.
BACKUP_DIR = DATA_DIR / "backups"
KEEP = {"kasghar-yedek_": 3, "kasghar-guvenlik-yedegi_": 2, "yuklenen_": 1}   # önek → sunucuda tutulan son yedek


def _bdir() -> Path:
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    return BACKUP_DIR


def _prune(prefix: str, keep_also: Path | None = None) -> None:
    files = sorted((p for p in _bdir().glob(prefix + "*.zip") if p != keep_also), key=lambda p: p.stat().st_mtime,
                   reverse=True)
    for old in files[KEEP[prefix] - (1 if keep_also else 0):]:
        old.unlink(missing_ok=True)


def _bfile(name: str, source: str = "server") -> Path:
    """Listedeki yedeğin yolu (yalnızca dosya adı; sunucu klasörü ya da kayıt klasörü)."""
    if not re.fullmatch(r"[\w.\-]+\.zip", name or ""):
        raise HTTPException(422, "Geçersiz yedek adı.")
    root = export_dir.root if source == "folder" else _bdir()
    path = (root / name) if root else None
    if not path or not path.is_file():
        raise HTTPException(404, "Yedek bulunamadı.")
    return path


def _entry(path: Path, source: str) -> dict:
    st = path.stat()
    try:
        m = backup.inspect(path)
        info = {"version": m.get("version"), "created_at": m.get("created_at"), "records": (m.get("counts") or {}).get("records"),
                "works": (m.get("counts") or {}).get("works"), "has_settings": m.get("has_settings"),
                "fulltext_files": m.get("fulltext_files"), "error": None}
    except backup.BackupError as e:
        info = {"error": str(e)}
        try:   # Tam metin dosyaları yedeği (yalnızca dosyalar ve manifest.csv): listelenir, geri yüklenmez
            import zipfile
            if "manifest.csv" in zipfile.ZipFile(path).namelist():
                info = {"error": None, "kind": "fulltext"}
        except (zipfile.BadZipFile, OSError):
            pass
    return {"name": path.name, "source": source, "size": st.st_size, "mtime": st.st_mtime, **{"kind": "db", **info}}


def _backup_task() -> Any:
    return next((j for j in scan_jobs.values() if j.kind in ("backup", "restore") and j.state == "running"), None)


@router.get("/api/backups")
def list_backups():
    """Sunucudaki yedekler ve kayıt klasöründeki .zip dosyaları (en yeni önce), süren yedekleme / geri yükleme işi."""
    out = [_entry(p, "server") for p in _bdir().glob("*.zip")]
    if export_dir.root and export_dir.root.is_dir():
        out += [_entry(p, "folder") for p in sorted(export_dir.root.glob("*.zip"), key=lambda p: p.stat().st_mtime,
                                                     reverse=True)[:30]]
    out.sort(key=lambda x: -x["mtime"])
    t = _backup_task()
    last = max((j for j in scan_jobs.values() if j.kind in ("backup", "restore")), key=lambda j: j.started, default=None)
    return {"items": out, "task": t.snapshot() if t else None, "last": last.snapshot() if last and not t else None,
            "folder": export_dir.status(save_target())}


class BackupStart(BaseModel):
    include_fulltext: bool = True
    include_settings: bool = False


def _safety_needed() -> bool:
    """Veritabanında korunacak veri var mı (yeni kurulumda güvenlik yedeği gereksiz)."""
    def run():
        with db.connect() as conn:
            return bool(conn.execute("SELECT EXISTS (SELECT 1 FROM records) OR EXISTS (SELECT 1 FROM research_projects) AS x")
                        .fetchone()["x"])
    return _db_call(run)


def _make_backup(prefix: str, include_fulltext: bool, include_settings: bool, progress, cancelled) -> tuple[Path, dict, str | None]:
    path = _bdir() / f"{prefix}{time.strftime('%Y%m%d-%H%M%S')}.zip"
    part = path.with_suffix(".zip.part")
    m = backup.create(db, part, fulltext_store.root if fulltext_store.configured else None, settings_store.path,
                      include_fulltext, include_settings, progress, cancelled)
    os.replace(part, path)
    os.chmod(path, 0o600)
    _prune(prefix)
    saved = None
    if save_target() in ("folder", "both") and export_dir.root:
        progress("Kayıt klasörüne kopyalanıyor", 1, 1)
        try:
            saved = export_dir.save_file(path.name, path)
        except OSError as e:
            saved = f"(kayıt klasörüne yazılamadı: {e})"
    return path, m, saved


@router.post("/api/backups/start")
def start_backup(req: BackupStart):
    """Yedek alma arka plan işi (aynı anda tek yedekleme / geri yükleme). İlerleme /api/scans/{id}."""
    if _backup_task():
        raise HTTPException(409, "Süren bir yedekleme ya da geri yükleme var; bitmesini bekleyin.")

    def fn(progress, cancelled):
        t0 = time.time()
        try:
            path, m, saved = _make_backup("kasghar-yedek_", req.include_fulltext, req.include_settings, progress, cancelled)
        except backup.Cancelled:
            return {"cancelled": True, "summary": "Yedek alma durduruldu."}
        log_event("events", "backup_created", f"Yedek alındı: {path.name}",
                  {"counts": m["counts"], "fulltext_files": m["fulltext_files"], "settings": m["includes"]["settings"],
                   "size": path.stat().st_size, "duration_s": round(time.time() - t0, 1)})
        return {"summary": f"Yedek alındı: {path.name}", "name": path.name, "size": path.stat().st_size,
                "saved_to": saved, "records": m["counts"].get("records"), "duration_s": round(time.time() - t0, 1)}
    return {"task": _start_scan("backup", fn, log=False, detail="Yedek alma")}


@router.get("/api/backups/{name}/download")
def download_backup(name: str, source: str = "server"):
    """Tarayıcının kendi indirmesi (dosya belleğe alınmaz)."""
    path = _bfile(name, source)
    return FileResponse(path, media_type="application/zip", filename=path.name)


@router.delete("/api/backups/{name}")
def delete_backup(name: str):
    """Sunucudaki yedeği siler (kayıt klasöründeki dosyalara dokunulmaz)."""
    if _backup_task():
        raise HTTPException(409, "Süren bir yedekleme ya da geri yükleme var.")
    _bfile(name, "server").unlink()
    return {"deleted": name}


@router.put("/api/backups/upload")
async def upload_backup(request: Request, name: str = Query("yedek.zip", max_length=200)):
    """Yedek dosyasını tek seferde sunucuya yükler (istek gövdesi dosyanın kendisi; parça parça diske yazılır) ve
    yedek bilgisini döndürür. Geri yükleme listeden başlatılır."""
    if _backup_task():
        raise HTTPException(409, "Süren bir yedekleme ya da geri yükleme var.")
    safe = re.sub(r"[^\w.\-]+", "_", os.path.basename(name)).strip("._")[:80] or "yedek"
    path = _bdir() / f"yuklenen_{time.strftime('%Y%m%d-%H%M%S')}_{safe.removesuffix('.zip')}.zip"
    part = path.with_suffix(".zip.part")
    try:
        with open(part, "wb") as out:
            async for chunk in request.stream():
                out.write(chunk)
        os.replace(part, path)
        os.chmod(path, 0o600)
        entry = _entry(path, "server")
        if entry.get("error"):
            path.unlink(missing_ok=True)
            raise HTTPException(400, entry["error"])
    finally:
        part.unlink(missing_ok=True)
    _prune("yuklenen_", keep_also=path)
    return entry


class RestoreStart(BaseModel):
    name: str = Field(max_length=200)
    source: Literal["server", "folder"] = "server"
    restore_settings: bool = False


@router.post("/api/backups/restore")
def start_restore(req: RestoreStart):
    """Geri yükleme arka plan işi: önce (veritabanında veri varsa) güvenlik yedeği, sonra tablolar yedekten akıtılır.
    Tek işlem: hata olursa veritabanı değişmez. İlerleme /api/scans/{id}."""
    if _backup_task():
        raise HTTPException(409, "Süren bir yedekleme ya da geri yükleme var.")
    _no_running_jobs()
    path = _bfile(req.name, req.source)
    try:
        manifest = backup.inspect(path)
    except backup.BackupError as e:
        raise HTTPException(400, str(e))
    safety_needed = _safety_needed()

    def fn(progress, cancelled):
        t0, safety = time.time(), None
        if safety_needed:
            sp, _, saved = _make_backup("kasghar-guvenlik-yedegi_", True, True,
                                        lambda s, d, t: progress("Güvenlik yedeği · " + s, d, t), lambda: False)
            safety = saved if saved and not saved.startswith("(") else sp.name
        try:
            result = backup.restore(db, path, fulltext_store.root if fulltext_store.configured else None,
                                    settings_store.path, req.restore_settings, progress)
        except backup.BackupError as e:
            raise HTTPException(400, str(e))
        db._suggest_cache = None
        auto_maintain("Yedekten geri yükleme", AUTO_MAINTAIN_ROWS)
        log_event("events", "backup_restored",
                  f"Yedek geri yüklendi ({manifest['created_at']}, sürüm {manifest['version']}); güvenlik yedeği: {safety or 'gerekmedi (boş veritabanı)'}",
                  {"counts": manifest["counts"], "files": result["files"], "settings": result["settings_restored"],
                   "duration_s": round(time.time() - t0, 1)}, "warn")
        return {"summary": f"Geri yükleme tamamlandı: {manifest['counts'].get('records', 0)} kayıt.",
                "records": manifest["counts"].get("records", 0), "files": result["files"],
                "settings_restored": result["settings_restored"], "safety_backup": safety,
                "duration_s": round(time.time() - t0, 1)}
    return {"task": _start_scan("restore", fn, log=False, detail="Yedekten geri yükleme")}


class ResetRequest(BaseModel):
    confirm: str
    settings: bool = False


def _safety_backup(prefix: str) -> str:
    """Tam güvenlik yedeği (tam metinler ve ayarlar dahil): kayıt klasörüne, olmazsa /data/backups'a."""
    work = Path(tempfile.mkdtemp())
    try:
        safety = work / f"{prefix}_{time.strftime('%Y%m%d-%H%M%S')}.zip"
        backup.create(db, safety, fulltext_store.root if fulltext_store.configured else None,
                      settings_store.path, True, True)
        try:
            return export_dir.save_file(safety.name, safety)
        except OSError:
            keep = DATA_DIR / "backups"
            keep.mkdir(parents=True, exist_ok=True)
            shutil.copy(safety, keep / safety.name)
            os.chmod(keep / safety.name, 0o600)
            return str(keep / safety.name) + " (konteyner içi, app-data volume'ü)"
    finally:
        shutil.rmtree(work, ignore_errors=True)


@router.post("/api/factory-reset")
def factory_reset(req: ResetRequest):
    """Fabrika ayarlarına dön: önce güvenlik yedeği, sonra tüm tablolar tek işlemde boşaltılır, tam metin
    dosyaları ve çöp klasörü silinir; isteğe bağlı olarak ayar dosyası da silinir."""
    if req.confirm != "SIFIRLA":
        raise HTTPException(400, "Onay metni hatalı: SIFIRLA yazın.")
    _no_running_jobs()
    safety = _safety_backup("kasghar-sifirlama-oncesi")
    with db.connect() as conn:
        tables = backup._tables(conn)
        conn.execute("TRUNCATE " + ", ".join(f'"{t}"' for t in tables) + " RESTART IDENTITY CASCADE")
    db.set_state("derive_version", DERIVE_VERSION)
    db.set_state("flag_columns", "1")
    db.set_state("fulltext_names", "title-v1")
    db._suggest_cache = None
    if fulltext_store.configured:
        for sub in ("records", "trash"):
            shutil.rmtree(Path(fulltext_store.root) / sub, ignore_errors=True)
        fulltext_store.ensure_layout()
    if req.settings and settings_store.path.exists():
        settings_store.path.unlink()  # ayarlar her okumada dosyadan yüklenir
    pubtypes.OVERRIDES = {}
    log_event("events", "factory_reset", f"Fabrika ayarlarına dönüldü; güvenlik yedeği: {safety}",
              {"settings": req.settings}, "warn")
    return {"safety_backup": safety, "settings_reset": req.settings}


@router.post("/api/selftest")
def run_selftest(network: bool = False):
    import selftest
    result = selftest.run(db, fulltext_store, settings_store.path, export_dir, network=network)
    s = result["summary"]
    log_event("events", "selftest", f"Otomatik testler: {s['pass']} başarılı, {s['warn']} uyarı, {s['fail']} hata",
              s, "error" if s["fail"] else ("warn" if s["warn"] else "info"))
    return result


# --------------------------------------------------------------------------- #
# Ayarlar
# --------------------------------------------------------------------------- #
@router.get("/api/performance")
def performance_info():
    """Admin > Ayarlar > Performans: çekirdek sayısı, etkin paralellik ve PostgreSQL'in sunucu ayarları."""
    keys = ("shared_buffers", "effective_cache_size", "work_mem", "maintenance_work_mem",
            "max_parallel_workers_per_gather", "max_parallel_workers", "max_worker_processes")
    pg = {}
    try:
        with db.connect() as conn:
            pg = {k: conn.execute(f"SHOW {k}").fetchone()[k] for k in keys}
    except Exception:
        pass
    return {"cpu": os.cpu_count(), "dup_workers": db.dup_workers(), "default_dup_workers": db.DUP_WORKERS, "pg": pg}


@router.get("/api/settings")
def get_settings():
    return [settings_store.public_view(s, settings_store.get(s.id))
            for s in SETTINGS_SECTIONS.values()]


@router.put("/api/settings/{source_id}")
def save_settings(source_id: str, values: dict[str, Any]):
    source = SETTINGS_SECTIONS.get(source_id)
    if not source:
        raise HTTPException(404, f"Bilinmeyen ayar bölümü: {source_id}")
    before = settings_store.get(source_id)
    try:
        saved = settings_store.update(source, values)
    except ValueError as e:
        raise HTTPException(422, str(e))
    if source_id in SOURCES and any(before.get(f.key) != saved.get(f.key) for f in SOURCES[source_id].settings_fields
                                   if f.type == "secret"):
        RateLimiter.reset(source_id)  # yeni anahtar: yeni bütçe / kota, eski bekleme geçersiz
    if source_id == PERFORMANCE.id:
        db.tuning = saved  # yeniden başlatmadan uygulanır
    return settings_store.public_view(source, saved)


@router.post("/api/settings/{source_id}/check")
def check_settings(source_id: str, values: dict[str, Any]):
    """Formdaki (henüz kaydedilmemiş olabilecek) ayarlarla erişimi dener."""
    source = get_source(source_id)
    try:
        message = source.check(settings_store.effective(source, settings_store.merged(source, values)))
    except ValueError as e:
        raise HTTPException(422, str(e))
    except SourceError as e:
        return {"ok": False, "message": str(e)}
    return {"ok": True, "message": message}


class KeyRequest(BaseModel):
    email: str = Field(min_length=3, max_length=254)


@router.post("/api/settings/{source_id}/request-key")
def request_api_key(source_id: str, req: KeyRequest):
    """Kaynaktan e-postayla ücretsiz API anahtarı ister (yalnızca kullanıcı düğmeye
    bastığında; adres yalnızca ilgili kaynağa gönderilir). Anahtar hemen verilirse
    ayarlara kaydedilir."""
    source = get_source(source_id)
    field = getattr(source, "key_request_field", None)
    if not field:
        raise HTTPException(404, "Bu kaynak e-postayla anahtar vermiyor.")
    email = req.email.strip()
    if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email):
        raise HTTPException(422, "Geçerli bir e-posta adresi girin.")
    try:
        result = source.request_api_key(email)
    except SourceError as e:
        return {"ok": False, "message": str(e), "saved": False}
    if result.get("api_key"):
        settings_store.update(source, {field: result["api_key"]})
    return {"ok": True, "message": result["message"], "saved": bool(result.get("api_key"))}


@router.get("/api/logs/{category}")
def get_logs(category: Literal["deleted", "events", "download_errors", "scans"],
             q: str | None = Query(None, max_length=200), level: str | None = None,
             page: int = Query(1, ge=1), page_size: int = Query(50, ge=1, le=200)):
    return {**_db_call(db.list_logs, category, (q or "").strip() or None, level, page_size,
                       (page - 1) * page_size), "page": page, "page_size": page_size}


@router.delete("/api/logs/{category}")
def clear_logs(category: Literal["deleted", "events", "download_errors", "scans"]):
    return {"removed": _db_call(db.clear_logs, category)}


# --------------------------------------------------------------------------- #
# Çöp kutusu (trash.py): silinenler 30 gün geri yüklenebilir
# --------------------------------------------------------------------------- #
@router.get("/api/trash")
def trash_list():
    _db_call(trash.purge, db, fulltext_store, None, True)  # süresi dolanlar
    return {"items": _db_call(trash.list_entries, db), "retention_days": trash.RETENTION_DAYS}


@router.post("/api/trash/{trash_id}/restore")
def trash_restore(trash_id: int):
    r = _db_call(trash.restore, db, fulltext_store, trash_id)
    if not r:
        raise HTTPException(404, "Çöp kutusunda böyle bir girdi yok.")
    log_event("events", "trash_restored", f"Çöp kutusundan geri yüklendi: {r['label']}", r)
    auto_maintain("Çöp kutusundan geri yükleme", (r.get("rows") or {}).get("records", 0))
    return r


@router.delete("/api/trash/{trash_id}")
def trash_delete(trash_id: int):
    if not _db_call(trash.purge, db, fulltext_store, trash_id):
        raise HTTPException(404, "Çöp kutusunda böyle bir girdi yok.")
    log_event("deleted", "trash_purged", f"Çöp kutusundan kalıcı silindi (#{trash_id})", {"trash_id": trash_id}, "warn")
    return {"ok": True}


@router.delete("/api/trash")
def trash_empty():
    n = _db_call(trash.purge, db, fulltext_store)
    auto_maintain("Çöp kutusunu boşaltma", AUTO_MAINTAIN_ROWS if n else 0)
    log_event("deleted", "trash_emptied", f"Çöp kutusu boşaltıldı ({n} girdi)", {"entries": n}, "warn")
    return {"removed": n}
