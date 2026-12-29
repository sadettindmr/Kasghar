"""3.1.7: ilişki taraması: aşamalı ilerleme (kaç eser / kayıt / bildirim / ön baskı), bildirim araması geçici trigram
dizinli tabloda, araştırmanın ilişki sayımı ve kesin ilişki onayı havuzla karma birleştirmeyle (sonuç eskisiyle aynı)."""

from __future__ import annotations

import api_research
import relations as relations_scan
from fake_source import article
from test_v314 import _exclude, _research

ORIG = "Machine learning models for early sepsis prediction in adult intensive care units"


def _cases():
    return [
        article(1, title=ORIG, year=2020),
        article(2, title="Correction to: " + ORIG, year=2021, doi="10.9999/corr.2"),
        article(3, title="Erratum: Deep learning for acute kidney injury prediction in hospitalised adults", year=2021,
                doi="10.9999/err.3"),
        article(4, title="Deep learning for acute kidney injury prediction in hospitalised adults", year=2019,
                doi="10.9999/orig.4"),
        article(5, title=ORIG + " (preprint)", type="posted-content", container="medRxiv", year=2019,
                doi="10.1101/pre.5"),
    ] + [article(i) for i in range(10, 20)]


def _rels(db):
    with db.connect() as conn:
        return sorted((r["kind"], r["earlier_id"], r["later_id"], r["status"], r["score"]) for r in conn.execute(
            "SELECT kind, earlier_id, later_id, status, score FROM relations"))


OLD_REL_IN_RESEARCH = f"""WITH {api_research.WORKS_CTE}, rid AS MATERIALIZED (SELECT y.id FROM records y JOIN w ON w.work_id = y.work_id)
    SELECT rel.status, count(*) AS n FROM relations rel
    LEFT JOIN records ea ON ea.id = rel.earlier_id LEFT JOIN records la ON la.id = rel.later_id
    WHERE (rel.earlier_id IN (SELECT id FROM rid) OR rel.later_id IN (SELECT id FROM rid))
      AND (ea.work_id IS NULL OR la.work_id IS NULL OR ea.work_id <> la.work_id) GROUP BY rel.status"""


def test_research_scan_stages_and_counts(client, db, fake):
    fake.reset(_cases())
    pid = _research(client, db, None)
    stages = []
    st = relations_scan.scan(db, lambda s, d, t: stages.append((s, d, t)), lambda: False, research_id=pid)
    with db.connect() as conn:
        works = conn.execute("SELECT count(DISTINCT work_id) AS n FROM records").fetchone()["n"]
    assert st["works"] == works and st["notices_searched"] == 2 and "preprints_scanned" in st
    names = [s for s, _, _ in stages]
    assert names[0] == "Araştırmanın havuzu hesaplanıyor"
    assert any(s.startswith("1/3 Kaynakların bildirdiği ilişkiler") for s in names)
    assert "2/3 Bildirimler için özgün makale aranıyor (2 bildirim)" in names
    assert any(s.startswith("3/3 Ön baskıların yayımlanmış sürümleri aranıyor (") for s in names)
    assert st["notices"] == 2                                            # iki bildirimin özgün makalesi bulundu


def test_notice_search_same_with_temp_index(client, db, fake, monkeypatch):
    """Geçici trigram dizinli tabloyla bulunan öneriler records'ta dizinsiz aramayla aynı."""
    fake.reset(_cases())
    pid = _research(client, db, None)
    monkeypatch.setattr(relations_scan, "NOTICE_INDEX_MIN", 10_000)     # records'ta
    relations_scan.scan(db, lambda *a: None, lambda: False, research_id=pid)
    plain = _rels(db)
    with db.connect() as conn:
        conn.execute("DELETE FROM relations")
    stages = []
    monkeypatch.setattr(relations_scan, "NOTICE_INDEX_MIN", 1)          # geçici dizinle
    relations_scan.scan(db, lambda s, d, t: stages.append(s), lambda: False, research_id=pid)
    assert plain and _rels(db) == plain
    assert any("başlık dizini hazırlanıyor" in s for s in stages)
    # kütüphanenin tam taraması da aynı yolu kullanır
    with db.connect() as conn:
        conn.execute("DELETE FROM relations")
    relations_scan.scan(db, lambda *a: None, lambda: False, full=True)
    assert _rels(db) == plain


def test_relation_counts_match_old_query(client, db, fake):
    fake.reset(_cases())
    pid = _research(client, db, None)
    relations_scan.scan(db, lambda *a: None, lambda: False, research_id=pid)
    _exclude(db, pid, "10.9999/orig.4")
    with db.connect() as conn:
        old = {r["status"]: r["n"] for r in conn.execute(OLD_REL_IN_RESEARCH, (pid,))}
        new = api_research._relation_counts(conn, pid)
    assert old and new == old


def test_auto_relations_reports_progress(client, db, fake):
    fake.reset(_cases())
    pid = _research(client, db, None)
    relations_scan.scan(db, lambda *a: None, lambda: False, research_id=pid)
    stages = []
    r = api_research._auto_relations(pid, lambda s, d=0, t=0: stages.append(s))
    assert stages == ["Kesin ilişkiler onaylanıyor",
                      "Geri çekilmiş yayınlar ve yayımlanmış sürümü olan ön baskılar havuzdan çıkarılıyor",
                      "İlişkiler sayılıyor"]
    assert set(r) == {"confirmed", "excluded", "suggested", "retracted_related"}
