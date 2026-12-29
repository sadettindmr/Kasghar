"""4.4.13: OpenCitations Index atıf sayıları (enrich_ids "occount"; Kütüphane, araştırmada k. alt adımı, y. düğmesi).
Kaydın atıf sayısı kaynağın bildirdiği sayı ile OpenCitations sayısının en büyüğü; yeniden aramada / türetmede
korunur. Ağ yok: enrich_ids.http_get_json sahte."""

from __future__ import annotations

import enrich_ids
import research
from db import RecordFilter
from fake_source import article
from helpers import run_search


def test_oc_count_parse():
    assert enrich_ids.oc_count([{"count": "34"}]) == 34 and enrich_ids.oc_count([{"count": 7}]) == 7
    assert enrich_ids.oc_count([]) is None and enrich_ids.oc_count(None) is None
    assert enrich_ids.oc_count([{"count": "x"}]) is None
    assert "occount" in enrich_ids.STEPS and research.STEP_SUBS["dedup"][-1] == "citations"
    assert "citations" in research.PREP_KEYS


def _run(db, ids, monkeypatch, answers, calls):
    def fake_get(url, headers, limiter, progress, name, **kw):
        doi = url.rsplit("doi:", 1)[1]
        calls.append(doi)
        return [{"count": str(answers[doi])}] if doi in answers else []
    monkeypatch.setattr(enrich_ids, "http_get_json", fake_get)
    return enrich_ids.run(db, ids, RecordFilter(), ["occount"], lambda *a: None, lambda: False, {})


def _cited(db):
    with db.connect() as conn:
        return {r["doi"]: r["cited_by"] for r in conn.execute("SELECT doi, cited_by FROM records")}


def test_occount_max_recheck_and_persist(client, db, fake, monkeypatch):
    fake.reset([article(1), article(2), article(3, doi=None)])
    run_search(client)
    with db.connect() as conn:
        ids = [r["id"] for r in conn.execute("SELECT id FROM records ORDER BY id")]
        # kaynağın bildirdiği sayı: 2'de 100 (OpenCitations'tan büyük)
        conn.execute("""UPDATE records SET meta = meta || '{"cited_by": 100}'::jsonb, cited_by = 100
                        WHERE doi = '10.9999/fake.2'""")
    calls: list = []
    r = _run(db, ids, monkeypatch, {"10.9999/fake.1": 50, "10.9999/fake.2": 40}, calls)
    assert sorted(calls) == ["10.9999/fake.1", "10.9999/fake.2"]          # DOI'siz eser sorulmaz
    assert r["occount"] == 2 and r["oc_updated"] == 1 and "OpenCitations" in r["summary"]
    c = _cited(db)
    assert c["10.9999/fake.1"] == 50 and c["10.9999/fake.2"] == 100       # en büyüğü
    # 30 gün içinde yeniden sorulmaz
    calls.clear()
    _run(db, ids, monkeypatch, {"10.9999/fake.1": 60}, calls)
    assert calls == []
    # yeniden arama (kayıtlar yeniden yazılır) OpenCitations sayısını korur
    run_search(client)
    assert _cited(db)["10.9999/fake.1"] == 50
    # kayıt ayrıntısında OpenCitations sayısı; listede atıf sayısı sütundan, sıralama
    with db.connect() as conn:
        rid = conn.execute("SELECT id FROM records WHERE doi = '10.9999/fake.1'").fetchone()["id"]
    rec = client.get(f"/api/records/{rid}").json()
    assert [x["count"] for x in rec["oc_citations"]] == [50]
    lst = client.get("/api/records", params={"sort": "cited", "desc": True}).json()["items"]
    # yeniden aramada kaynak 2 için sayı bildirmedi (sahte kaynak): kalan OpenCitations sayısı (40)
    assert [x["cited_by"] for x in lst][:2] == [50, 40]


def test_occount_job_limit(client, db, fake, monkeypatch):
    fake.reset([article(1), article(2), article(3)])
    run_search(client)
    with db.connect() as conn:
        ids = [r["id"] for r in conn.execute("SELECT id FROM records ORDER BY id")]
    monkeypatch.setattr(enrich_ids, "OC_MAX", 2)
    calls: list = []
    r = _run(db, ids, monkeypatch, {}, calls)
    assert len(calls) == 2 and r["oc_skipped"] == 1 and "sonraki işe kaldı" in r["summary"]
    calls.clear()
    _run(db, ids, monkeypatch, {}, calls)                                  # sorulmayan eser sonraki işte sorulur
    assert len(calls) == 1


def test_enrich_ids_endpoint_accepts_occount(client, db, fake):
    assert client.post("/api/enrich-ids", json={"steps": ["occount", "x"]}).status_code == 422
