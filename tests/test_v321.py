"""3.2.1: dışa aktarma parça parça ve saklanan özetle (meta): ham veriden yeniden özetleyen eski yolla aynı dosya; ham veri
yalnızca BibTeX'te temsilci için okunur; dosya geçici dosyadan gönderilir."""

from __future__ import annotations

import export
from db import RecordFilter
from fake_source import article
from helpers import run_search


def _setup(client, db, fake):
    fake.reset([article(1, title="Machine learning for sepsis", abstract="An abstract.", keywords=["Sepsis", "AI"]),
                article(2, title="Machine learning for sepsis", year=2021, doi="10.9999/other.2"),
                article(3, title="Fluid therapy", abstract="", container="Critical Care")] +
               [article(i) for i in range(10, 25)])
    run_search(client)
    with db.connect() as conn:
        a, b = [r["work_id"] for r in conn.execute(
            "SELECT work_id FROM records WHERE doi IN ('10.9999/fake.1', '10.9999/other.2') ORDER BY id")]
        conn.execute("UPDATE records SET work_id = %s WHERE work_id = %s", (a, b))   # aynı eserin iki kaydı (test)
        conn.execute("DELETE FROM works WHERE NOT EXISTS (SELECT 1 FROM records r WHERE r.work_id = works.id)")
        rid = conn.execute("SELECT id FROM records WHERE doi = '10.9999/fake.3'").fetchone()["id"]
    assert client.post("/api/records/edit", json={"ids": [rid], "field": "title", "op": "set",
                                                  "value": "Edited fluid title"}).status_code == 200


def _old_works(db, works):
    """3.2.0'daki girdi: her kaydın ham verisi, meta yok (catalog.export_meta ham veriden özetler)."""
    ids = [r["id"] for w in works for r in w]
    with db.connect() as conn:
        raws = {r["id"]: r["raw"] for r in conn.execute("SELECT id, raw FROM records WHERE id = ANY(%s)", (ids,))}
    return [[{**r, "meta": None, "raw": raws[r["id"]]} for r in w] for w in works]


def test_export_same_as_raw_based_and_chunked(client, db, fake, monkeypatch):
    _setup(client, db, fake)
    reps = db.export_reps(None, RecordFilter(), "created", True)
    assert len(reps) == 17
    for fmt in export.FORMATS:
        works = db.export_works(None, RecordFilter(), "created", True, raw=fmt == "bibtex")
        old = export.render(fmt, _old_works(db, works))
        assert export.render(fmt, works) == old, fmt
        monkeypatch.setattr(db, "EXPORT_CHUNK", 4)                          # parçalı üretim aynı metin
        chunked = "".join(export.render_iter(fmt, db.export_chunks(reps, raw=fmt == "bibtex"), len(reps)))
        monkeypatch.setattr(db, "EXPORT_CHUNK", 5000)
        assert chunked == old, fmt
    # ham veri yalnızca BibTeX'te ve yalnızca temsilcide
    w = db.export_works(None, RecordFilter(), "created", True, raw=False)
    assert all("raw" not in r for x in w for r in x)
    w = db.export_works(None, RecordFilter(), "created", True, raw=True)
    assert all("raw" in x[0] and all("raw" not in r for r in x[1:]) for x in w)


def test_export_endpoint_streams_file(client, db, fake):
    _setup(client, db, fake)
    import core
    before = set(core.RESULT_DIR.iterdir())
    for fmt, marker in (("ris", "TY  - "), ("csljson", '"title"'), ("csv", "Başlık"), ("bibtex", "@article{")):
        r = client.post("/api/export", json={"format": fmt})
        assert r.status_code == 200 and r.headers["X-Record-Count"] == "17" and marker in r.text, fmt
        assert 'filename="kasghar_' in r.headers["Content-Disposition"]
    assert client.post("/api/export", json={"format": "csljson"}).json()[0]["id"]
    assert set(core.RESULT_DIR.iterdir()) == before                         # geçici dosyalar silindi
    assert "Edited fluid title" in client.post("/api/export", json={"format": "ris"}).text


def test_backup_restore_roundtrip_streams_tables(client, db, fake, tmp_path, monkeypatch):
    """Geri yükleme tabloyu zip'ten akıtır (belleğe okumaz); satır sonu içeren alanlar ve büyük tablolar aynı döner."""
    import zipfile

    import backup
    long_abs = "First line.\nSecond line with, comma and \"quotes\".\n" + "x" * 3_000_000   # 1 MB parçaları aşar
    fake.reset([article(1, abstract=long_abs), article(2), article(3)])
    run_search(client)

    def snap():
        with db.connect() as conn:
            return (conn.execute("SELECT count(*) AS n FROM records").fetchone()["n"],
                    conn.execute("SELECT meta->>'abstract' AS a FROM records WHERE doi = '10.9999/fake.1'").fetchone()["a"],
                    sorted(r["id"] for r in conn.execute("SELECT id FROM works")))
    before = snap()
    info = backup.create(db, tmp_path / "b.zip", None, None, False, False)
    assert info["counts"]["records"] == 3
    with db.connect() as conn:
        conn.execute("DELETE FROM records WHERE doi = '10.9999/fake.2'")
    read_all = []
    orig = zipfile.ZipFile.read
    monkeypatch.setattr(zipfile.ZipFile, "read", lambda self, name, *a: read_all.append(name) or orig(self, name, *a))
    backup.restore(db, tmp_path / "b.zip", None, None, False)
    assert not [n for n in read_all if n.startswith("db/")]                 # tablolar bütünüyle okunmadı
    assert snap() == before
