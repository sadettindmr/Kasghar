"""2.6.10: otomatik eleme veri tamamlamanın hemen ardından (i); mükerrer önerilerinde yapay zekâ bantları (4.3.1: olasılık)."""

from __future__ import annotations

import ai_judge
import api_ai_judge
import research
from fake_source import article
from helpers import run_search, pass_filter
from psycopg.types.json import Jsonb


def _put(client, pid, step, data, complete=True):
    return client.put(f"/api/research/{pid}/steps/{step}", json={"data": data, "complete": complete})


def test_step_order_and_stage_precedence():
    letters = {s[0]: s[1] for s in research.STEPS}
    # 4.1.2 (v4 Faz 3): ucuz adımlar önce: h. ön eleme, i. hafif tamamlama, j. konu taraması; pahalılar sonra
    assert (letters["filter"], letters["enrich_light"], letters["topic_screen"], letters["dedup"], letters["relations"],
            letters["language"], letters["topic_ai"]) == ("h", "i", "j", "k", "l", "m", "n")
    assert "preprocess" not in letters and "auto_screen" not in letters
    # aşama önceliği adım sırasından bağımsız: rel her zaman önce sayılır; konu (j) dilden (m) önce
    assert research.STAGES == ["rel", "auto", "topic", "lang", "sim", "ta", "retrieval", "ft"]   # 3.1.12: sim = n


def test_dup_band_classification():
    """4.3.1: bantlar "aynı çalışma" olasılığına göre (dup_prob)."""
    import dup_prob
    assert dup_prob.band(0.99) == "high" and dup_prob.band(0.95) == "high"
    assert dup_prob.band(0.6) == "mid" and dup_prob.band(0.3) == "mid" and dup_prob.band(0.1) == "low"
    assert [b for b, _ in api_ai_judge.DUP_BANDS] == ["high", "mid", "low"]


def test_dup_bands_status_records_and_banded_apply(client, db, fake):
    fake.reset([article(1, doi=None), article(2, doi=None, title="Distinct study number 1 about sepsis biomarkers in adult"),
                article(3, doi=None), article(4, doi=None, title="Distinct study number 3 on sepsis biomarkers in grown adults")])
    run_search(client)
    with db.connect() as conn:
        ids = [r["id"] for r in conn.execute("SELECT id FROM records ORDER BY id")]
        conn.execute("""INSERT INTO dup_pairs (record_a, record_b, similarity, same_year, same_author, score)
                        VALUES (%s, %s, 1.0, true, true, 0.99), (%s, %s, 0.9, true, false, 0.7)""",
                     (ids[0], ids[1], ids[2], ids[3]))
        db._suggest_cache = None
        # öneriler doğrudan yazılır (model yerine): ilk çift aynı eser, ikinci mükerrer değil
        for key, rec, dec in ((f"{ids[0]}-{ids[1]}", ids[0], "same"), (f"{ids[2]}-{ids[3]}", ids[2], "different")):
            conn.execute("""INSERT INTO ai_judgments (kind, key, record_id, decision, value, confidence, rationale,
                            provider, model, prompt_version, data)
                            VALUES ('dup', %s, %s, %s, NULL, 0.95, 'test', 'p', 'm', %s, %s)""",
                         (key, rec, dec, ai_judge.prompt_version("dup"), Jsonb({"cat": dec, "basis": "title_abstract"})))
    with db.connect() as conn:
        band = {(p["record_a"], p["record_b"]): p["band"] for p in db._suggestion_pairs(conn)}
    b1, b2 = band[(ids[0], ids[1])], band[(ids[2], ids[3])]
    st = client.get("/api/ai/judge/dup/status").json()
    assert sum(b["total"] for b in st["bands"].values()) == 2
    assert st["bands"][b1]["decisions"]["same"] == {"n": 1, "high": 1}
    assert st["bands"][b2]["decisions"]["different"]["n"] == 1
    recs = client.get("/api/ai/judge/dup/records", params={"band": b1, "cat": "same"}).json()
    assert recs["total"] == 1 and len(recs["items"][0]["records"]) == 2
    assert recs["items"][0]["judgment"]["decision"] == "same"
    # bant süzgeciyle uygulama: bantta olmayan öneri uygulanmaz; "same" kayıtları tek esere bağlar
    other = next(b for b in ("high", "mid", "low") if b not in (b1, b2))
    assert client.post("/api/ai/judge/dup/apply", json={"decision": "same", "band": other}).status_code == 404
    r = client.post("/api/ai/judge/dup/apply", json={"decision": "same", "band": b1, "min_confidence": 0.9}).json()
    assert r["changed"] == 1
    with db.connect() as conn:
        w = [x["work_id"] for x in conn.execute("SELECT work_id FROM records WHERE id = ANY(%s)", ([ids[0], ids[1]],))]
    assert w[0] == w[1]
    r = client.post("/api/ai/judge/dup/apply", json={"decision": "different", "band": b2}).json()
    assert r["changed"] == 1


def test_dup_candidates_scoped_to_research_pool(client, db, fake):
    """Araştırma kapsamında mükerrer adayları yalnızca rel / auto aşamalarından geçen havuzdan (2.6.10)."""
    fake.reset([article(1, doi=None, year=2010), article(2, doi=None, year=2010, title="Distinct study number 1 about sepsis biomarkers in adult"),
                article(3, doi=None), article(4, doi=None, title="Distinct study number 3 on sepsis biomarkers in grown adults")])
    run_search(client)
    with db.connect() as conn:
        sid = conn.execute("SELECT id FROM searches").fetchone()["id"]
        ids = [r["id"] for r in conn.execute("SELECT id FROM records ORDER BY id")]
        conn.execute("""INSERT INTO dup_pairs (record_a, record_b, similarity, same_year, same_author, score)
                        VALUES (%s, %s, 1.0, true, true, 0.99), (%s, %s, 0.9, true, false, 0.7)""",
                     (ids[0], ids[1], ids[2], ids[3]))
        db._suggest_cache = None
    pid = client.post("/api/research", json={"name": "Bant"}).json()["id"]
    _put(client, pid, "type", {"kind": "review", "design": "systematic"})
    _put(client, pid, "topic", {"topic": "t", "title": "t"})
    _put(client, pid, "question", {"question": "?", "population": "P", "outcome": "O", "year_from": 2015, "year_to": 2025})
    _put(client, pid, "sources", {"types": ["existing"]})
    _put(client, pid, "search", {"sources": [{"kind": "search", "id": sid}]})
    _put(client, pid, "merge", {"roles": {}})
    r = pass_filter(client, pid)
    assert r["current"] == "topic_screen"
    with db.connect() as conn:
        # yıl ölçütüyle elenen ilk çiftin eserleri havuzda değil; yalnızca ikinci çift aday
        keys = api_ai_judge.candidates(conn, "dup", pid)
    assert keys == [f"{ids[2]}-{ids[3]}"]
    st = client.get(f"/api/ai/judge/dup/status", params={"research_id": pid}).json()
    # 4.3.1: araştırmada yapay zekâya yalnızca orta bant sorulur
    assert st["candidates"] == 1 and st["bands"]["mid"]["total"] == 1 and st["bands"]["high"]["total"] == 0


def test_dup_prompt_includes_issue_and_identifiers():
    rec = {"title": "T", "year": 2020, "container": "J", "volume": "12", "issue": "3", "pages": "45-50",
           "doi": "10.1/x", "pmid": "123", "source": "pubmed", "abstract": None}
    p = ai_judge.item_text("dup", {"id": "1-2", "a": rec, "b": {**rec, "pmid": None, "source": "crossref"}}, 700)
    assert "Issue: vol. 12 · no. 3 · pp. 45-50" in p and "PMID: 123" in p and "Database: crossref" in p
