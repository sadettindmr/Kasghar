"""2.4.10: iki eksenli tür (yayın türü / çalışma türü), güvenilirlik, ilişki adımında havuzdan otomatik çıkarma."""

from __future__ import annotations

import time

from fake_source import article
from helpers import run_search, pass_filter, complete_topic


def _put(client, pid, step, data, complete=True):
    return client.put(f"/api/research/{pid}/steps/{step}", json={"data": data, "complete": complete})


def test_two_axis_classification():
    import pubtypes as p
    c = p.classify("Derleme", "openalex")
    assert c == {"type_label": "Dergi makalesi", "design_label": "Anlatı derlemesi", "format_reliable": False,
                 "design_reliable": False}
    c = p.classify("Dergi makalesi", "pubmed", (["Journal Article", "Review", "Meta-Analysis"], ["Prognosis"]), True)
    assert c["design_label"] == "Meta-analiz" and c["design_reliable"] and c["format_reliable"]
    c = p.classify("Dergi makalesi", "pubmed", (["Journal Article"], ["Retrospective Studies", "Prognosis"]), True)
    assert c["design_label"] == "Kohort çalışması"
    c = p.classify("Dergi makalesi", "pubmed", (["Journal Article"], ["Prognosis", "Humans"]), True)
    assert c["design_label"] is None and not c["design_reliable"]          # konu başlığı tasarım değildir
    assert p.classify("Editöryal", "pubmed", (["Editorial"], []), True)["type_label"] == "Editöryal"
    assert p.classify("Bildiri", "crossref")["format_reliable"]               # dergi makalesi dışı biçim güvenilir
    assert not p.classify("Dergi makalesi", "crossref")["format_reliable"]    # journal-article geniş
    assert p.design_key("Derleme") == "narrative_review" and p.format_key("Randomize kontrollü çalışma") == "journal_article"


def test_library_design_filter_and_facets(client, db, fake):
    fake.reset([article(1, type="review"), article(2)])
    run_search(client)
    f = client.get("/api/records/facets").json()
    assert {x["value"] for x in f["designs"]} >= {""} and any(x["group"] in ("review", "none") for x in f["designs"])
    assert client.get("/api/records", params={"design": ""}).status_code == 200


def test_relations_step_excludes_retracted(client, db, fake):
    fake.reset([article(1, title="Retracted: Machine learning for sepsis prediction in adults"), article(2)])
    run_search(client)
    with db.connect() as conn:
        sid = conn.execute("SELECT id FROM searches").fetchone()["id"]
        assert conn.execute("SELECT count(*) AS n FROM records WHERE retracted").fetchone()["n"] == 1
    pid = client.post("/api/research", json={"name": "Geri çekilmiş"}).json()["id"]
    _put(client, pid, "type", {"kind": "review", "design": "systematic"})
    _put(client, pid, "topic", {"topic": "t", "title": "t"})
    _put(client, pid, "question", {"question": "?", "population": "P", "outcome": "O"})
    _put(client, pid, "sources", {"types": ["existing"]})
    _put(client, pid, "search", {"sources": [{"kind": "search", "id": sid}]})
    _put(client, pid, "merge", {"roles": {}})
    # 4.1.2: geri çekilmiş yayınlar h. ön elemede dışlanır; burada ön elemede kapatılır, l. İlişkili kayıtlar dışlar
    pv = client.post(f"/api/research/{pid}/screen/preview", json={"criteria": {}}).json()
    assert pv["reasons"] == {"retracted": 1}
    pass_filter(client, pid, {"retracted": False})
    complete_topic(client, pid, "sepsis OR machine", skip_rest=False)
    _put(client, pid, "dedup", {"skipped": ["enrich_full", "duplicates", "preprints", "citations"]})
    client.post(f"/api/research/{pid}/prep/run", json={"step": "relations"})
    end = time.monotonic() + 60
    while time.monotonic() < end and client.get(f"/api/research/{pid}/prep").json()["task"]:
        time.sleep(0.3)
    r = _put(client, pid, "relations", {}).json()
    res = {s["key"]: s for s in r["steps"]}["relations"]["data"]["results"]["relations"]
    assert res["excluded"]["retracted"] == 1
    pv = client.post(f"/api/research/{pid}/screen/preview", json={"criteria": {}}).json()
    assert pv["total"] == 1                                    # geri çekilmiş eser elemeye girmez
    p = client.get(f"/api/research/{pid}/prisma").json()["prisma"]
    assert p["retracted_removed"] == 1 and p["other_removed"] == 1


def test_rebuild_batched_resumable_and_keeps_links(client, db, fake):
    """2.4.10: yeniden üretim grup halinde yazar, kaldığı yerden sürer, kimliği değişmeyen kaydın eserini korur ve
    değişen kimlikle yeniden bağlar; ilerleme her gruptan sonra bildirilir."""
    import main
    fake.reset([article(i, pmid=str(500 + i)) for i in range(1, 6)])
    run_search(client)
    with db.connect() as conn:
        before = {r["id"]: r["work_id"] for r in conn.execute("SELECT id, work_id FROM records ORDER BY id")}
        conn.execute("UPDATE records SET design_label = 'bogus', format_reliable = NOT format_reliable")
    ids = sorted(before)
    seen = []
    n = db.rebuild_records(main.rebuild_record, batch=2, after=ids[1], progress=lambda last, done: seen.append((last, done)))
    assert n == 3 and seen[-1] == (ids[-1], 3) and len(seen) == 2
    with db.connect() as conn:
        rows = {r["id"]: r for r in conn.execute("SELECT id, work_id, design_label, format_reliable FROM records")}
    assert all(rows[i]["work_id"] == before[i] for i in ids)
    assert rows[ids[0]]["design_label"] == "bogus" and rows[ids[-1]]["design_label"] != "bogus"
    assert rows[ids[0]]["format_reliable"] != rows[ids[-1]]["format_reliable"]


def test_schema_not_reapplied_when_unchanged(db):
    """2.4.10: şema değişmediyse yeni süreç ALTER TABLE çalıştırmaz (süren bakımla kilitlenmesin)."""
    import psycopg
    from db import Database
    with psycopg.connect(db.url) as conn:
        Database._ensure_schema(conn)       # şema özeti kayıtlı: dokunmadan döner
        conn.execute("SELECT 1")
        locks = conn.execute("SELECT count(*) FROM pg_locks WHERE pid = pg_backend_pid() AND mode = 'AccessExclusiveLock'").fetchone()[0]
    assert locks == 0
