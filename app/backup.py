"""Yedekleme ve geri yükleme (Ayarlar > Yedekleme).

Uygulama hazır Docker imajıyla kurulduğu ve kaynak koda / komut satırına erişim gerekmediği için
yedek tamamen uygulama içinden alınır ve geri yüklenir; pg_dump gibi dış araç gerekmez.

Yedek dosyası (.zip):
  manifest.json            uygulama, sürüm, tarih, tablolar ve satır sayıları, içerik seçenekleri
  db/<tablo>.csv           her tablonun tamamı (PostgreSQL COPY, CSV + başlık satırı)
  fulltext/records/…       tam metin dosyaları (isteğe bağlı)
  settings.json            ayarlar: e-posta ve API anahtarları (isteğe bağlı; dosyayı gizli tutun)

Geri yükleme tam değiştirmedir: önce o anki durumun güvenlik yedeği alınır, sonra tablolar tek
işlemde (transaction) boşaltılıp yedektekiyle doldurulur; bir hata olursa veritabanı değişmez.
"""

from __future__ import annotations

import datetime
import json
import os
import shutil
import time
import zipfile
from pathlib import Path

from version import __version__

# Bağımlılık sırası (önce başvurulan tablolar); listede olmayan yeni tablolar sona eklenir
TABLE_ORDER = ["searches", "works", "records", "search_records", "record_identifiers", "not_duplicates",
               "fulltexts", "jobs", "activity_log", "app_state", "relations", "dup_pairs", "record_edits",
               "reviews", "review_searches", "review_records",
               "citation_networks", "citation_nodes", "citation_edges", "citation_steps",
               "trash", "trash_rows", "type_overrides", "multi_searches", "multi_exclusions",
               "retraction_watch", "dup_scan_rows", "record_annotations", "prep_checks",
               "research_projects", "research_steps", "research_events", "research_records", "research_removed", "research_pool_versions", "research_merge_versions", "research_decisions", "research_collections",
               "research_collection_records", "work_search", "research_files",
               "research_ai_suggestions", "ai_judgments", "research_pool",
               "work_embeddings", "research_similarity", "research_kw_scores", "ai_cache", "lang_votes",
               "charms_values", "charms_ai", "research_refs",
               "research_ref_scores", "research_writing", "research_study_files", "research_rob", "research_rob_ai", "research_reviewer2", "oc_citations", "library_ai", "record_translations", "work_semantic", "dup_dirty", "table_writes"]
# Türetilmiş tablolar yedeğe girmez (geri yüklemede boşaltılır, gerektiğinde yeniden üretilir)
# dup_scope: mükerrer taramanın geçici tablosu (3.1.6); work_search (eser başına arama dizini) ve research_pool
# (araştırma havuzu; 4.1.0: kararlar ve kayıtlar yüklenirken tetikleyicilerle yeniden oluşur); ai_cache (4.1.1 yapay
# zekâ önbelleği); research_kw_scores (4.1.5 j. Bilgisiz eserlerin benzerliği)
DERIVED = {"work_search", "dup_scope", "research_pool", "work_embeddings", "work_semantic", "research_similarity", "research_kw_scores",
           "ai_cache", "dup_dirty", "table_writes"}   # table_writes: 4.4.29 yazma izi (önbellek imzaları)
# geri yüklemede boşaltılmayan türetilmiş tablolar (table_writes: numaraları sıfırlanırsa imza eski değere dönebilir)
KEEP_ON_RESTORE = {"table_writes"}
FORMAT = "kasghar-backup-1"
# kaldırılan tablolar (v3, 4.4.5): eski yedekte varsa geri yüklemede atlanır
RETIRED = {"studies", "study_records", "search_plans", "assessments"}   # assessments: 4.4.5


class BackupError(Exception):
    pass


def _tables(conn) -> list[str]:
    names = [r["table_name"] for r in conn.execute(
        "SELECT table_name FROM information_schema.tables WHERE table_schema = 'public' AND table_type = 'BASE TABLE'")]
    return [t for t in TABLE_ORDER if t in names] + sorted(t for t in names if t not in TABLE_ORDER)


class Cancelled(Exception):
    pass


def _noop(*_a) -> None:
    return None


def create(db, out_path: Path, fulltext_root: Path | None, settings_path: Path | None,
           include_fulltext: bool, include_settings: bool, progress=None, cancelled=None) -> dict:
    """progress(aşama, işlenen satır, toplam satır): 3.2.2 arka plan işi için (satır sayısı CSV'deki satır sonlarından
    yaklaşık; çok satırlı alanlar tablonun sayısıyla sınırlanır). cancelled() doğruysa Cancelled (yarım dosya silinir)."""
    progress, cancelled = progress or _noop, cancelled or (lambda: False)
    counts = {}
    try:
        return _create(db, out_path, fulltext_root, settings_path, include_fulltext, include_settings, progress,
                       cancelled, counts)
    except BaseException:
        out_path.unlink(missing_ok=True)
        raise


def _create(db, out_path, fulltext_root, settings_path, include_fulltext, include_settings, progress, cancelled,
            counts) -> dict:
    with zipfile.ZipFile(out_path, "w", zipfile.ZIP_DEFLATED, allowZip64=True) as zf:
        with db.connect() as conn:
            conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")  # tutarlı anlık görüntü
            tables = [t for t in _tables(conn) if t not in DERIVED]
            progress("Tablolar sayılıyor", 0, 0)
            for t in tables:
                counts[t] = conn.execute(f'SELECT count(*) AS n FROM "{t}"').fetchone()["n"]
            total, before = sum(counts.values()), 0
            for t in tables:
                rows, last = 0, 0.0
                progress(f"Yedekleniyor: {t}", before, total)
                with zf.open(f"db/{t}.csv", "w", force_zip64=True) as fh, conn.cursor() as cur:
                    with cur.copy(f'COPY "{t}" TO STDOUT (FORMAT csv, HEADER true)') as copy:
                        for chunk in copy:
                            b = bytes(chunk)
                            fh.write(b)
                            rows += b.count(b"\n")
                            if time.monotonic() - last > 1:
                                last = time.monotonic()
                                if cancelled():
                                    raise Cancelled()
                                progress(f"Yedekleniyor: {t}", before + min(rows, counts[t]), total)
                before += counts[t]
        files = 0
        if include_fulltext and fulltext_root and (fulltext_root / "records").is_dir():
            progress("Tam metin dosyaları ekleniyor", total, total)
            for path in sorted((fulltext_root / "records").rglob("*")):
                if path.is_file():
                    zf.write(path, "fulltext/" + path.relative_to(fulltext_root).as_posix())
                    files += 1
        if include_settings and settings_path and settings_path.exists():
            zf.write(settings_path, "settings.json")
        manifest = {"format": FORMAT, "app": "Kasghar", "version": __version__,
                    "created_at": datetime.datetime.now().isoformat(timespec="seconds"),
                    "tables": tables, "counts": counts, "fulltext_files": files,
                    "includes": {"fulltext": include_fulltext, "settings": bool(include_settings and settings_path
                                                                                and settings_path.exists())}}
        zf.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2))
    return manifest


def inspect(zip_path: Path) -> dict:
    try:
        with zipfile.ZipFile(zip_path) as zf:
            manifest = json.loads(zf.read("manifest.json"))
            names = set(zf.namelist())
    except (zipfile.BadZipFile, KeyError, json.JSONDecodeError):
        raise BackupError("Bu dosya bir Kasghar yedeği değil (manifest.json bulunamadı).") from None
    if manifest.get("format") != FORMAT:
        raise BackupError(f"Desteklenmeyen yedek biçimi: {manifest.get('format')}")
    missing = [t for t in manifest.get("tables", []) if f"db/{t}.csv" not in names]
    if missing:
        raise BackupError(f"Yedek eksik: {', '.join(missing)} tabloları yok.")
    manifest["has_settings"] = "settings.json" in names
    return manifest


def restore(db, zip_path: Path, fulltext_root: Path | None, settings_path: Path | None,
            restore_settings: bool, progress=None) -> dict:
    """progress(aşama, yüklenen satır, toplam satır) (3.2.2; satırlar yaklaşık, tablonun sayısıyla sınırlı)."""
    progress = progress or _noop
    manifest = inspect(zip_path)
    with zipfile.ZipFile(zip_path) as zf:
        with db.connect() as conn:  # tek işlem: hata olursa hiçbir şey değişmez
            current = _tables(conn)
            tables = [t for t in manifest["tables"] if t not in RETIRED or t in current]
            unknown = [t for t in tables if t not in current]
            if unknown:
                raise BackupError(f"Yedekteki tablolar bu sürümde yok: {', '.join(unknown)}")
            conn.execute("TRUNCATE " + ", ".join(f'"{t}"' for t in current if t not in KEEP_ON_RESTORE)
                         + " RESTART IDENTITY CASCADE")
            counts = manifest.get("counts") or {}
            total, before = sum(int(counts.get(t) or 0) for t in tables), 0
            for t in tables:
                n_t, rows, last = int(counts.get(t) or 0), 0, 0.0
                progress(f"Geri yükleniyor: {t}", before, total)
                # 3.2.1 tablo zip'ten akıtılır: eskiden CSV'nin tamamı belleğe okunuyordu (büyük kütüphanede kayıtlar
                # tablosu sıkıştırılmamış onlarca GB; geri yükleme belleği tüketiyordu)
                with zf.open(f"db/{t}.csv") as fh, conn.cursor() as cur:
                    header = fh.readline().decode("utf-8").strip()
                    cols = ", ".join(f'"{c.strip(chr(34))}"' for c in header.split(","))
                    with cur.copy(f'COPY "{t}" ({cols}) FROM STDIN (FORMAT csv)') as copy:
                        while chunk := fh.read(1 << 20):
                            copy.write(chunk)
                            rows += chunk.count(b"\n")
                            if time.monotonic() - last > 1:
                                last = time.monotonic()
                                progress(f"Geri yükleniyor: {t}", before + min(rows, n_t), total)
                before += n_t
            progress("Kimlik sayaçları güncelleniyor ve kaydediliyor", total, total)
            with_id = {r["table_name"] for r in conn.execute(
                "SELECT table_name FROM information_schema.columns WHERE table_schema = 'public' AND column_name = 'id'")}
            for t in (x for x in current if x in with_id and x not in KEEP_ON_RESTORE):  # kimlik sayaçları
                seq = conn.execute("SELECT pg_get_serial_sequence(%s, 'id') AS s", (t,)).fetchone()
                if seq and seq["s"]:
                    conn.execute(f"SELECT setval(%s, COALESCE((SELECT max(id) FROM \"{t}\"), 0) + 1, false)", (seq["s"],))
            # yedekte süren işler varsa açılışta dış servislere yeniden istek göndermesin
            conn.execute("UPDATE jobs SET state = 'cancelled' WHERE state IN ('running', 'interrupted')")
        files = 0
        if manifest["includes"].get("fulltext") and fulltext_root:
            records = fulltext_root / "records"
            if records.exists():
                shutil.rmtree(records)
            records.mkdir(parents=True, exist_ok=True)
            for name in zf.namelist():
                if name.startswith("fulltext/records/") and not name.endswith("/"):
                    rel = Path(name[len("fulltext/"):])
                    if ".." in rel.parts:
                        continue
                    dst = fulltext_root / rel
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    with zf.open(name) as src, open(dst, "wb") as out:
                        shutil.copyfileobj(src, out)
                    files += 1
        settings_restored = False
        if restore_settings and manifest.get("has_settings") and settings_path:
            settings_path.write_bytes(zf.read("settings.json"))
            os.chmod(settings_path, 0o600)
            settings_restored = True
    return {"manifest": manifest, "files": files, "settings_restored": settings_restored}
