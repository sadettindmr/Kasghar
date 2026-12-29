"""4.4.14: veri kalitesi raporu (eser düzeyinde): eksik bilgiler (düzeltmeler dahil), şüpheli mükerrerler (karar bekleyen
öneriler), geri çekilme / düzeltme. Araştırmada havuzla (Veri durumu), Kütüphane'de kalıcı görevle (son rapor + CSV);
Kütüphane'nin ?missing= süzgeci aynı koşulları kullanır. Veri yazılmaz."""

from __future__ import annotations

import csv
import io

import quality
from fake_source import article
from helpers import wait_for
from test_v314 import _exclude, _research


def _case(fake):
    fake.reset([
        article(1),
        article(2, abstract=None),                               # özeti yok
        article(3, abstract=None),                               # özeti yok ama elle eklenecek
        article(4, doi=None),                                    # DOI'si yok
        article(5, authors=[], container=None),                  # yazarı ve dergisi yok
        article(6),                                              # geri çekilmiş (kaynak işareti)
        article(7, abstract=None),                               # havuzdan dışlanacak
    ])


def _works(db) -> dict[int, int]:
    with db.connect() as conn:
        return {int(r["title"].lower().split("number ")[1].split()[0]): r["work_id"]
                for r in conn.execute("SELECT title, work_id FROM records")}


def _setup(client, db, fake, monkeypatch):
    _case(fake)
    pid = _research(client, db, None)
    w = _works(db)
    with db.connect() as conn:
        conn.execute("UPDATE records SET retracted = true WHERE work_id = %s", (w[6],))
        conn.execute("UPDATE records SET format_reliable = true WHERE work_id <> %s", (w[1],))   # 1: türü belirsiz
        rid3 = conn.execute("SELECT id FROM records WHERE work_id = %s", (w[3],)).fetchone()["id"]
    r = client.post("/api/records/edit", json={"ids": [rid3], "field": "abstract", "op": "set", "value": "Elle eklenen özet."})
    assert r.status_code == 200, r.text
    _exclude(db, pid, "10.9999/fake.7")
    # şüpheli mükerrer: 1 ile 2 arasında karar bekleyen öneri (mükerrer taramasının sonucu yerine)
    monkeypatch.setattr(db, "_suggestion_pairs", lambda conn: [{"work_a": w[1], "work_b": w[2], "certain": False}])
    return pid, w


def test_research_quality_counts_links_and_csv(client, db, fake, monkeypatch):
    pid, w = _setup(client, db, fake, monkeypatch)
    q = client.get(f"/api/research/{pid}/quality").json()
    c = q["counts"]
    assert q["works"] == 6                                       # 7 havuzdan dışlandı
    assert c["no_abstract"] == 1                                 # 2 (3'ün özeti elle eklendi, 7 havuzda değil)
    assert c["no_doi"] == 1 and c["no_authors"] == 1 and c["no_container"] == 1 and c["no_year"] == 0
    assert c["no_type"] == 1 and c["retracted"] == 1 and c["dup"] == 2 and c["corrected"] == 0
    assert q["problem_works"] == 6 - 1                           # 3 sorunsuz (özeti elle eklendi)
    assert [r["key"] for r in q["rows"]] == [k for k, _, _ in quality.ROWS]
    # CSV: sorunlu eserler ve sorunları
    r = client.get(f"/api/research/{pid}/quality.csv")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/csv")
    rows = list(csv.reader(io.StringIO(r.text.lstrip("﻿"))))
    assert rows[0] == quality.CSV_HEAD
    probs = {int(x[0]): x[4] for x in rows[1:]}
    assert set(probs) == {w[1], w[2], w[4], w[5], w[6]}
    assert "Özeti yok" in probs[w[2]] and "Şüpheli mükerrer" in probs[w[2]] and probs[w[6]] == "Geri çekilmiş"
    # Veri durumu'nun ön işlem sayıları da yeni eksik bilgi türlerini taşır
    m = client.get(f"/api/research/{pid}/prep/metrics").json()
    assert m["no_authors"] == 1 and m["no_type"] == 1


def test_library_missing_filter(client, db, fake, monkeypatch):
    pid, w = _setup(client, db, fake, monkeypatch)

    def works(**q):
        r = client.get("/api/records", params={"page_size": 50, **q})
        assert r.status_code == 200, r.text
        return {i["work_id"] for i in r.json()["items"]}
    assert works(missing="no_abstract") == {w[2], w[7]}           # 3'ün özeti elle eklendi
    assert works(missing="no_abstract", research_id=pid, research_included="true") == {w[2]}
    assert works(missing="no_doi") == {w[4]} and works(missing="no_type") == {w[1]}
    assert works(missing="bilinmeyen") == set(w.values())         # bilinmeyen anahtar yok sayılır


def test_library_quality_task_last_report_and_csv(client, db, fake, monkeypatch):
    pid, w = _setup(client, db, fake, monkeypatch)
    with db.connect() as conn:
        before = conn.execute("SELECT count(*) AS n, max(updated_at) AS u FROM records").fetchone()
    job = client.post("/api/quality", json={"scope_label": "tüm eserler"}).json()
    wait_for(lambda: client.get(f"/api/scans/{job['id']}").json()["state"] != "running")
    snap = client.get(f"/api/scans/{job['id']}").json()
    assert snap["state"] == "done", snap
    d = client.get("/api/quality").json()
    rep = d["report"]
    assert rep["works"] == 7 and rep["scope"] == "tüm eserler" and rep["csv"]
    assert rep["counts"]["no_abstract"] == 2 and rep["counts"]["dup"] == 2 and rep["counts"]["retracted"] == 1
    rows = list(csv.reader(io.StringIO(client.get("/api/quality/report.csv").text.lstrip("﻿"))))
    assert rows[0] == quality.CSV_HEAD and {int(x[0]) for x in rows[1:]} == {w[1], w[2], w[4], w[5], w[6], w[7]}
    # filtreyle (araştırma havuzu) ve işaretlilerle
    job = client.post("/api/quality", json={"research_id": pid, "research_included": True, "missing": "no_abstract"}).json()
    wait_for(lambda: client.get(f"/api/scans/{job['id']}").json()["state"] != "running")
    rep = client.get("/api/quality").json()["report"]
    assert rep["works"] == 1 and rep["counts"]["no_abstract"] == 1 and rep["counts"]["dup"] == 1
    with db.connect() as conn:
        ids = [r["id"] for r in conn.execute("SELECT id FROM records WHERE work_id = ANY(%s)", ([w[4], w[6]],))]
    job = client.post("/api/quality", json={"ids": ids}).json()
    wait_for(lambda: client.get(f"/api/scans/{job['id']}").json()["state"] != "running")
    rep = client.get("/api/quality").json()["report"]
    assert rep["works"] == 2 and rep["counts"]["no_doi"] == 1 and rep["counts"]["retracted"] == 1
    # veri yazılmaz
    with db.connect() as conn:
        after = conn.execute("SELECT count(*) AS n, max(updated_at) AS u FROM records").fetchone()
    assert after == before
