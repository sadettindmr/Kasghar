"""Retraction Watch veritabanı: geri çekilen, düzeltilen ve hakkında endişe bildirimi yayımlanan yayınlar.

Crossref'in açık yayımladığı tam döküm (günlük güncellenir; Kasım 2026'da ~68 MB CSV):
https://gitlab.com/crossref/retraction-watch-data/-/raw/main/retraction_watch.csv
Sütunlar: Record ID, Title, …, RetractionDate, RetractionDOI, RetractionPubMedID, OriginalPaperDate,
OriginalPaperDOI, OriginalPaperPubMedID, RetractionNature (Retraction | Correction | Expression of
concern | Reinstatement), Reason, …

Döküm retraction_watch tablosuna yüklenir; veritabanındaki kayıtlar DOI / PMID ile eşleştirilir ve
İlişkiler yapısına doğrulanmış ilişki olarak yazılır (origin 'retraction-watch'): geri çekme → retraction,
düzeltme → correction, endişe bildirimi → concern. Böylece liste süzgeçleri ("Geri çekilmiş"), satır
işaretleri ve literatür taramasındaki "geri çekilmişleri dışla" ölçütü kaynaktan bağımsız çalışır.
Crossref kayıtları aynı bilgiyi zaten updated-by alanında (source: retraction-watch) getirir; döküm
PubMed, OpenAlex, Scopus, Semantic Scholar ve içe aktarılan kayıtlar için gereklidir.
"""

from __future__ import annotations

import csv
import datetime
import os
import tempfile
import urllib.request

from version import __version__

URL = "https://gitlab.com/crossref/retraction-watch-data/-/raw/main/retraction_watch.csv"
KINDS = {"retraction": "retraction", "correction": "correction", "expression of concern": "concern"}
COLUMNS = ("rw_id", "nature", "original_doi", "original_pmid", "notice_doi", "notice_pmid", "notice_date",
           "original_date", "title", "journal", "publisher", "reasons", "urls")


def _doi(value: str | None) -> str | None:
    v = (value or "").strip().lower()
    return v if v.startswith("10.") else None


def _pmid(value: str | None) -> str | None:
    v = (value or "").strip()
    return v if v.isdigit() and v != "0" else None


def _date(value: str | None) -> str | None:
    try:
        return datetime.datetime.strptime((value or "").split()[0], "%m/%d/%Y").date().isoformat()
    except (ValueError, IndexError):
        return None


def parse(fh) -> list[tuple]:
    """CSV satırları -> tablo satırları (yalnızca eşleştirilebilir, desteklenen türler)."""
    rows = []
    for r in csv.DictReader(fh):
        nature = (r.get("RetractionNature") or "").strip()
        if nature.lower() not in KINDS:
            continue
        odoi, opmid = _doi(r.get("OriginalPaperDOI")), _pmid(r.get("OriginalPaperPubMedID"))
        if not (odoi or opmid) or not (r.get("Record ID") or "").strip().isdigit():
            continue
        ndoi = _doi(r.get("RetractionDOI"))
        rows.append((int(r["Record ID"]), nature, odoi, opmid, ndoi if ndoi != odoi else None,
                     _pmid(r.get("RetractionPubMedID")), _date(r.get("RetractionDate")),
                     _date(r.get("OriginalPaperDate")), (r.get("Title") or "")[:1000] or None,
                     r.get("Journal") or None, r.get("Publisher") or None,
                     (r.get("Reason") or "").strip(";") or None, r.get("URLS") or None))
    return rows


def download(progress, cancelled, url: str = URL) -> str:
    """Dökümü geçici dosyaya indirir (ilerleme bayt cinsinden); dosya yolu."""
    req = urllib.request.Request(url, headers={"User-Agent": f"Kasghar/{__version__} (Python urllib)"})
    fd, path = tempfile.mkstemp(suffix=".csv", prefix="rw_")
    try:
        with urllib.request.urlopen(req, timeout=120) as resp, os.fdopen(fd, "wb") as out:
            total, got = int(resp.headers.get("Content-Length") or 0), 0
            while chunk := resp.read(1 << 20):
                out.write(chunk)
                got += len(chunk)
                progress("Retraction Watch verisi indiriliyor", got // 1024, total // 1024)
                if cancelled():
                    raise InterruptedError
    except BaseException:
        os.unlink(path)
        raise
    return path


def load(db, path: str) -> int:
    """Dökümü tabloya yükler (eski içerik tek işlemde değiştirilir)."""
    with open(path, encoding="utf-8-sig", newline="") as fh:
        rows = parse(fh)
    with db.connect() as conn:
        conn.execute("TRUNCATE retraction_watch")
        with conn.cursor() as cur:
            with cur.copy(f"COPY retraction_watch ({', '.join(COLUMNS)}) FROM STDIN") as copy:
                for row in rows:
                    copy.write_row(row)
    return len(rows)


# Eşleşen kayıtlara ilişki: özgün yayın earlier_id, bildirim veritabanındaysa later_id, değilse dış kimlik
APPLY_SQL = """
WITH m AS (
    SELECT rw.*, ri.record_id FROM retraction_watch rw
    JOIN record_identifiers ri ON ri.kind = 'doi' AND ri.value = rw.original_doi
    UNION
    SELECT rw.*, ri.record_id FROM retraction_watch rw
    JOIN record_identifiers ri ON ri.kind = 'pmid' AND ri.value = rw.original_pmid
)
INSERT INTO relations (kind, earlier_id, later_id, external, status, origin, evidence)
SELECT CASE lower(m.nature) WHEN 'retraction' THEN 'retraction' WHEN 'correction' THEN 'correction' ELSE 'concern' END,
       m.record_id, n.record_id,
       CASE WHEN n.record_id IS NULL THEN jsonb_strip_nulls(jsonb_build_object('doi', m.notice_doi, 'pmid', m.notice_pmid)) END,
       'confirmed', 'retraction-watch',
       jsonb_strip_nulls(jsonb_build_object('rw_id', m.rw_id, 'reasons', m.reasons, 'date', m.notice_date,
                                            'source', 'Retraction Watch'))
FROM m
LEFT JOIN LATERAL (SELECT x.record_id FROM record_identifiers x
                   WHERE x.kind = 'doi' AND x.value = m.notice_doi AND x.record_id <> m.record_id LIMIT 1) n ON true
WHERE {scope}
ON CONFLICT DO NOTHING"""


def apply(db, record_ids: list[int] | None = None) -> int:
    """Retraction Watch kayıtlarını veritabanındaki kayıtlarla eşleştirir; eklenen ilişki sayısı.
    record_ids verilirse yalnızca bu kayıtlar (ör. yeni bir aramayla gelenler)."""
    with db.connect() as conn:
        if not conn.execute("SELECT 1 FROM retraction_watch LIMIT 1").fetchone():
            return 0
        if record_ids is None:
            n = conn.execute(APPLY_SQL.format(scope="true")).rowcount
        else:
            n = conn.execute(APPLY_SQL.format(scope="m.record_id = ANY(%s)"), (record_ids,)).rowcount
    if n:
        db._suggest_cache = None
    return n


def status(db) -> dict:
    with db.connect() as conn:
        n = conn.execute("SELECT count(*) AS n FROM retraction_watch").fetchone()["n"]
        matched = conn.execute(
            """SELECT count(DISTINCT x.work_id) AS works, count(*) AS relations FROM relations rel
               JOIN records x ON x.id = rel.earlier_id WHERE rel.origin = 'retraction-watch'""").fetchone()
    import json
    state = db.get_state("retraction_watch")
    return {"rows": n, "matched_works": matched["works"], "relations": matched["relations"],
            **(json.loads(state) if state else {})}
