"""4.4.14 Veri kalitesi raporu (eser düzeyinde): eksik bilgiler, şüpheli mükerrerler, geri çekilme ve düzeltmeler.

Kapsam: araştırmanın havuzu (Araştırmalar > Veri durumu) ya da Kütüphane'de işaretli / süzülmüş eserler (Kütüphane >
Araçlar > Veri kalitesi raporu; bütün kütüphanede ~3 dk, kalıcı görev). Tek geçiş: eser başına toplama, sorunlu eserler
isteğe bağlı CSV'ye yazılır. Eksik bilgi koşulları db.gap_conds'ta (Kütüphane'nin ?missing= süzgeciyle aynı)."""
from __future__ import annotations

import csv

from db import GAPS, RELATION_SETS

# (anahtar, grup, etiket): rapor satırları, sırasıyla. Grup: missing (eksik bilgi), dup (şüpheli mükerrer),
# retraction (geri çekilme ve düzeltme)
ROWS = [
    ("no_abstract", "missing", "Özeti yok"),
    ("no_authors", "missing", "Yazarı yok"),
    ("no_year", "missing", "Yayın yılı yok"),
    ("no_container", "missing", "Dergi / yayın yeri yok"),
    ("no_doi", "missing", "DOI'si yok"),
    ("no_language", "missing", "Dili belirlenmemiş"),
    ("no_type", "missing", "Yayın türü belirsiz"),
    ("dup", "dup", "Şüpheli mükerrer (karar bekleyen öneri)"),
    ("retracted", "retraction", "Geri çekilmiş"),
    ("corrected", "retraction", "Düzeltme / endişe bildirimi olan"),
    ("notice", "retraction", "Bildirim kaydı (geri çekme, düzeltme…)"),
]
LABELS = {k: label for k, _, label in ROWS}
REL_KEYS = ("retracted", "corrected", "notice")
CSV_HEAD = ["work_id", "title", "year", "doi", "problems"]


def compute(conn, scope_sql: str | None, params: tuple | list, dup_works: set[int], csv_file=None,
            progress=None, cancelled=None) -> dict | None:
    """Kapsamdaki eserlerin sayıları ({works, counts, problem_works}). scope_sql: work_id sütunu döndüren sorgu (None:
    bütün kütüphane). dup_works: mükerrer önerisindeki eserler (kapsamla kesişimi sayılır). csv_file: açık metin dosyası
    verilirse sorunlu eserler (en az bir sorunu olan) satır satır yazılır. İptalde None."""
    progress = progress or (lambda *a: None)
    conn.execute("DROP TABLE IF EXISTS q_scope")
    if scope_sql:   # kapsam bir kez geçici tabloya (istatistikli): planlayıcı satır sayısını bilir
        conn.execute(f"CREATE TEMP TABLE q_scope ON COMMIT DROP AS SELECT DISTINCT s.work_id FROM ({scope_sql}) s "
                     "WHERE s.work_id IS NOT NULL", params)
        conn.execute("ANALYZE q_scope")
        src = "records y JOIN q_scope s ON s.work_id = y.work_id"
    else:
        src = "records y WHERE y.work_id IS NOT NULL"
    cols = ", ".join(f"bool_or({c}) AS {k}" for k, c in GAPS.items())
    rels = ", ".join(f"a.work_id IN ({RELATION_SETS[k]}) AS {k}" for k in REL_KEYS)
    sql = f"""WITH a AS (SELECT y.work_id, {cols}, min(y.title) AS title, max(y.year) AS year, min(y.doi) AS doi
                         FROM {src} GROUP BY y.work_id)
              SELECT a.*, {rels}, d.w IS NOT NULL AS dup
              FROM a LEFT JOIN unnest(%s::bigint[]) d(w) ON d.w = a.work_id"""
    counts = {k: 0 for k in LABELS}
    works = problem = 0
    out = csv.writer(csv_file) if csv_file is not None else None
    if out:
        out.writerow(CSV_HEAD)
    progress("Eserler denetleniyor", 0, 0)
    with conn.cursor(name="quality_rows") as cur:   # sunucu tarafı imleç: bütün kütüphane belleğe alınmaz
        cur.itersize = 5000
        cur.execute(sql, (sorted(dup_works),))
        for row in cur:
            works += 1
            issues = [k for k in GAPS if not row[k]] + [k for k in ("dup", *REL_KEYS) if row[k]]
            for k in issues:
                counts[k] += 1
            if issues:
                problem += 1
                if out:
                    out.writerow([row["work_id"], row["title"] or "", row["year"] or "", row["doi"] or "",
                                  "; ".join(LABELS[k] for k in issues)])
            if works % 20000 == 0:
                if cancelled and cancelled():
                    return None
                progress("Eserler denetleniyor", works, 0)
    return {"works": works, "counts": counts, "problem_works": problem}


def summary_text(r: dict) -> str:
    c = r["counts"]
    return (f"{r['works']} eser denetlendi; {r['problem_works']} eserde en az bir sorun (özeti yok {c['no_abstract']}, "
            f"DOI'si yok {c['no_doi']}, şüpheli mükerrer {c['dup']}, geri çekilmiş {c['retracted']}).")


def rows_meta() -> list[dict]:
    """Arayüz için satır tanımları (anahtar, grup, etiket)."""
    return [{"key": k, "group": g, "label": label} for k, g, label in ROWS]
