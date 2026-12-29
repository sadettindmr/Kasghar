"""Çöp kutusu: silinen eserler, aramalar ve atıf ağları 30 gün boyunca geri yüklenebilir.

Silme işlemi tek veritabanı işleminde yapılır: silinecek satırlar (kayıtlar ve onlara bağlı tablolar)
önce trash_rows'a JSON olarak kopyalanır, sonra silinir. Tam metin dosyaları silinmez, depodaki
trash/<çöp kimliği>/ klasörüne taşınır. Geri yüklemede satırlar aynı kimlikleriyle tablolarına
döner (çakışanlar atlanır: ör. kayıt bu arada yeni bir aramayla tekrar geldiyse), dosyalar yerine
taşınır ve eserler yeniden eşitlenir. Süresi dolan girdiler açılışta ve listelemede kalıcı silinir.
"""

from __future__ import annotations

import shutil
from pathlib import Path

RETENTION_DAYS = 30

# Bir kayda bağlı tablolar: (tablo, kayıt kimliğini tutan sütunlar)
RECORD_TABLES = [
    ("record_identifiers", ("record_id",)),
    ("search_records", ("record_id",)),
    ("fulltexts", ("record_id",)),
    ("record_edits", ("record_id",)),
    ("relations", ("earlier_id", "later_id")),
    ("not_duplicates", ("record_a", "record_b")),
    ("review_records", ("record_id",)),
    ("multi_exclusions", ("record_id",)),
    ("research_records", ("record_id",)),
    ("research_decisions", ("record_id",)),
    ("research_ai_suggestions", ("record_id",)),
    ("ai_judgments", ("record_id",)),
    ("lang_votes", ("record_id",)),
    ("research_collection_records", ("record_id",)),
    ("record_annotations", ("record_id",)),
    ("charms_values", ("record_id",)),
    ("charms_ai", ("record_id",)),
    ("research_refs", ("record_id",)),
    ("research_ref_scores", ("record_id",)),
    ("research_rob", ("record_id",)),
    ("research_rob_ai", ("record_id",)),
    ("research_reviewer2", ("record_id",)),
    ("record_translations", ("record_id",)),
]
# Geri yükleme sırası ve her tablonun yabancı anahtar koşulları (alias d = geri yüklenen satır)
RESTORE_ORDER = [
    ("works", "true"),
    ("searches", "true"),
    ("citation_networks", "true"),
    ("records", "d.work_id IS NULL OR EXISTS (SELECT 1 FROM works w WHERE w.id = d.work_id)"),
    ("record_identifiers", "EXISTS (SELECT 1 FROM records x WHERE x.id = d.record_id)"),
    ("search_records", "EXISTS (SELECT 1 FROM records x WHERE x.id = d.record_id) "
                       "AND EXISTS (SELECT 1 FROM searches s WHERE s.id = d.search_id)"),
    ("fulltexts", "EXISTS (SELECT 1 FROM records x WHERE x.id = d.record_id)"),
    ("record_edits", "EXISTS (SELECT 1 FROM records x WHERE x.id = d.record_id)"),
    ("relations", "(d.earlier_id IS NULL OR EXISTS (SELECT 1 FROM records x WHERE x.id = d.earlier_id)) "
                  "AND (d.later_id IS NULL OR EXISTS (SELECT 1 FROM records x WHERE x.id = d.later_id))"),
    ("not_duplicates", "EXISTS (SELECT 1 FROM records x WHERE x.id = d.record_a) "
                       "AND EXISTS (SELECT 1 FROM records x WHERE x.id = d.record_b)"),
    ("review_records", "EXISTS (SELECT 1 FROM records x WHERE x.id = d.record_id) "
                       "AND EXISTS (SELECT 1 FROM reviews v WHERE v.id = d.review_id)"),
    ("multi_exclusions", "EXISTS (SELECT 1 FROM records x WHERE x.id = d.record_id) "
                         "AND EXISTS (SELECT 1 FROM multi_searches m WHERE m.id = d.multi_id)"),
    ("research_records", "EXISTS (SELECT 1 FROM records x WHERE x.id = d.record_id) "
                         "AND EXISTS (SELECT 1 FROM research_projects p WHERE p.id = d.project_id)"),
    ("research_decisions", "EXISTS (SELECT 1 FROM records x WHERE x.id = d.record_id) "
                           "AND EXISTS (SELECT 1 FROM research_projects p WHERE p.id = d.project_id)"),
    ("research_ai_suggestions", "EXISTS (SELECT 1 FROM records x WHERE x.id = d.record_id) "
                                "AND EXISTS (SELECT 1 FROM research_projects p WHERE p.id = d.project_id)"),
    ("ai_judgments", "EXISTS (SELECT 1 FROM records x WHERE x.id = d.record_id)"),
    ("lang_votes", "EXISTS (SELECT 1 FROM records x WHERE x.id = d.record_id)"),
    ("research_collection_records", "EXISTS (SELECT 1 FROM records x WHERE x.id = d.record_id) "
                                    "AND EXISTS (SELECT 1 FROM research_collections c WHERE c.id = d.collection_id)"),
    ("record_annotations", "EXISTS (SELECT 1 FROM records x WHERE x.id = d.record_id)"),
    ("charms_values", "EXISTS (SELECT 1 FROM records x WHERE x.id = d.record_id) "
                      "AND EXISTS (SELECT 1 FROM research_projects p WHERE p.id = d.project_id)"),
    ("charms_ai", "EXISTS (SELECT 1 FROM records x WHERE x.id = d.record_id) "
                  "AND EXISTS (SELECT 1 FROM research_projects p WHERE p.id = d.project_id)"),
    ("research_refs", "EXISTS (SELECT 1 FROM records x WHERE x.id = d.record_id) "
                      "AND EXISTS (SELECT 1 FROM research_projects p WHERE p.id = d.project_id)"),
    ("research_ref_scores", "EXISTS (SELECT 1 FROM records x WHERE x.id = d.record_id) "
                            "AND EXISTS (SELECT 1 FROM research_projects p WHERE p.id = d.project_id)"),
    ("research_rob", "EXISTS (SELECT 1 FROM records x WHERE x.id = d.record_id) "
                     "AND EXISTS (SELECT 1 FROM research_projects p WHERE p.id = d.project_id)"),
    ("research_rob_ai", "EXISTS (SELECT 1 FROM records x WHERE x.id = d.record_id) "
                        "AND EXISTS (SELECT 1 FROM research_projects p WHERE p.id = d.project_id)"),
    ("research_reviewer2", "EXISTS (SELECT 1 FROM records x WHERE x.id = d.record_id) "
                           "AND EXISTS (SELECT 1 FROM research_projects p WHERE p.id = d.project_id)"),
    ("record_translations", "EXISTS (SELECT 1 FROM records x WHERE x.id = d.record_id)"),
    ("citation_nodes", "EXISTS (SELECT 1 FROM citation_networks n WHERE n.id = d.network_id)"),
    ("citation_edges", "EXISTS (SELECT 1 FROM citation_networks n WHERE n.id = d.network_id)"),
    ("citation_steps", "EXISTS (SELECT 1 FROM citation_networks n WHERE n.id = d.network_id)"),
]


def open_entry(conn, kind: str, label: str) -> int:
    return conn.execute(
        f"""INSERT INTO trash (kind, label, expires_at) VALUES (%s, %s, now() + interval '{RETENTION_DAYS} days')
            RETURNING id""", (kind, label[:500])).fetchone()["id"]


def capture(conn, trash_id: int, table: str, where: str, params) -> int:
    """Koşula uyan satırları çöpe kopyalar (silme ayrıca yapılır)."""
    return conn.execute(
        f"INSERT INTO trash_rows (trash_id, tbl, data) SELECT %s, %s, to_jsonb(t) FROM {table} t WHERE {where}",
        (trash_id, table, *params)).rowcount


def capture_records(conn, trash_id: int, record_ids: list[int]) -> None:
    """Kayıtları ve onlara bağlı satırları çöpe kopyalar."""
    if not record_ids:
        return
    capture(conn, trash_id, "records", "t.id = ANY(%s)", (record_ids,))
    for table, cols in RECORD_TABLES:
        cond = " OR ".join(f"t.{c} = ANY(%s)" for c in cols)
        capture(conn, trash_id, table, cond, (record_ids,) * len(cols))


def finish_entry(conn, trash_id: int, summary: dict, files: list[str]) -> None:
    from psycopg.types.json import Jsonb
    conn.execute("UPDATE trash SET summary = %s, files = %s WHERE id = %s", (Jsonb(summary), Jsonb(files), trash_id))


def move_files(store, trash_id: int, paths: list[str], back: bool = False) -> int:
    """Tam metin dosyalarını depodaki çöp klasörüne (back=True ise yerine) taşır."""
    if not store.configured:
        return 0
    moved = 0
    for rel in paths:
        src, dst = Path(store.root) / rel, Path(store.root) / "trash" / str(trash_id) / rel
        if back:
            src, dst = dst, src
        try:
            if src.is_file():
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(src), str(dst))
                moved += 1
                try:
                    src.parent.rmdir()
                except OSError:
                    pass
        except OSError:
            pass
    return moved


def list_entries(db) -> list[dict]:
    with db.connect() as conn:
        return conn.execute(
            """SELECT id, kind, label, summary, jsonb_array_length(files) AS files, deleted_at, expires_at,
                      (SELECT count(*) FROM trash_rows r WHERE r.trash_id = t.id) AS rows
               FROM trash t ORDER BY deleted_at DESC""").fetchall()


def restore(db, store, trash_id: int) -> dict:
    with db.connect() as conn:
        entry = conn.execute("SELECT * FROM trash WHERE id = %s", (trash_id,)).fetchone()
        if not entry:
            return {}
        counts = {}
        for table, cond in RESTORE_ORDER:
            n = conn.execute(
                f"""INSERT INTO {table}
                    SELECT (jsonb_populate_record(NULL::{table}, r.data)).* FROM trash_rows r
                    WHERE r.trash_id = %s AND r.tbl = %s
                      AND (SELECT {cond} FROM jsonb_populate_record(NULL::{table}, r.data) d)
                    ON CONFLICT DO NOTHING""", (trash_id, table)).rowcount
            if n:
                counts[table] = n
        conn.execute("""UPDATE searches s SET saved_count = (SELECT count(*) FROM search_records sr WHERE sr.search_id = s.id)
                        WHERE s.id IN (SELECT (data->>'search_id')::bigint FROM trash_rows
                                       WHERE trash_id = %s AND tbl = 'search_records')""", (trash_id,))
        conn.execute("DELETE FROM trash WHERE id = %s", (trash_id,))
    files = move_files(store, trash_id, entry["files"] or [], back=True)
    _remove_dir(store, trash_id)
    db.reconcile_works()
    db._suggest_cache = None
    return {"label": entry["label"], "kind": entry["kind"], "rows": counts, "files": files}


def purge(db, store, trash_id: int | None = None, expired_only: bool = False) -> int:
    """Çöp girdilerini kalıcı siler (dosyalarıyla). trash_id yoksa tümü (expired_only: yalnızca süresi dolanlar)."""
    with db.connect() as conn:
        where, params = ("id = %s", (trash_id,)) if trash_id else (("expires_at < now()", ()) if expired_only else ("true", ()))
        ids = [r["id"] for r in conn.execute(f"DELETE FROM trash WHERE {where} RETURNING id", params)]
    for i in ids:
        _remove_dir(store, i)
    return len(ids)


def _remove_dir(store, trash_id: int) -> None:
    if store.configured:
        shutil.rmtree(Path(store.root) / "trash" / str(trash_id), ignore_errors=True)
