"""2.6.6: yalnızca Türkçe / İngilizce; araştırmada ayrı i. Dil tespiti adımı (sonraki adımlar birer harf kaydı),
desteklenmeyen dil işaretinin otomatik elemede dil ölçütüne girmesi, mevcut araştırmaların geçişi."""

from __future__ import annotations

import research
from fake_source import article
from helpers import run_search, pass_filter, complete_topic


def _put(client, pid, step, data, complete=True):
    return client.put(f"/api/research/{pid}/steps/{step}", json={"data": data, "complete": complete})


def test_languages_and_step_letters():
    assert research.LANGUAGES == ["en"]   # 2.6.11: yalnızca İngilizce
    assert research.protocol_languages([]) == ["en"] and research.protocol_languages(["de", "tr"]) == ["en"]
    letters = {k: l for k, l, *_ in research.STEPS}
    assert (letters["filter"], letters["enrich_light"], letters["dedup"], letters["relations"], letters["language"]) == ("h", "i", "k", "l", "m")   # 4.1.2
    assert (letters["ta_screen"], letters["fulltext"], letters["prisma"], letters["writing"]) == ("p", "r", "t", "z")
    assert research.STEP_SUBS["language"] == ["lang"] and research.STEP_SUBS["filter"] == ["retraction"]
    assert research.STEP_SUBS["enrich_light"] == ["abstracts", "ids", "dedup_ids"]


def test_unsupported_language_excluded_by_language_criterion(client, db, fake):
    fake.reset([article(i, year=2020) for i in range(1, 4)])
    run_search(client)
    with db.connect() as conn:
        sid = conn.execute("SELECT id FROM searches ORDER BY id DESC LIMIT 1").fetchone()["id"]
    pid = client.post("/api/research", json={"name": "Dil"}).json()["id"]
    _put(client, pid, "type", {"kind": "review", "design": "systematic"})
    _put(client, pid, "topic", {"topic": "t", "title": "t"})
    r = _put(client, pid, "question", {"question": "?", "population": "P", "outcome": "O", "year_from": 2015, "year_to": 2025, "languages": ["de"]}).json()
    q = next(s for s in r["steps"] if s["key"] == "question")["data"]
    assert q["languages"] == ["en"]                       # İngilizce her zaman; desteklenmeyen dil yok sayılır
    _put(client, pid, "sources", {"types": ["existing"]})
    _put(client, pid, "search", {"sources": [{"kind": "search", "id": sid}]})
    _put(client, pid, "merge", {"roles": {}})
    with db.connect() as conn:
        rid = conn.execute("""SELECT rr.record_id FROM research_records rr WHERE rr.project_id = %s ORDER BY 1 LIMIT 1""",
                           (pid,)).fetchone()["record_id"]
        conn.execute("""INSERT INTO record_annotations (record_id, kind, value, label, data, origin)
                        VALUES (%s, 'lang_excluded', 'es', 'ft_source', '{}', 'rule')""", (rid,))
    pv = client.post(f"/api/research/{pid}/screen/preview", json={"criteria": {}}).json()
    assert "language" not in pv["reasons"]                 # 2.6.9: desteklenmeyen dil işareti ön elemede değil
    r = pass_filter(client, pid)
    assert r["current"] == "topic_screen"
    complete_topic(client, pid, "sepsis", skip_rest=False)
    _put(client, pid, "dedup", {"skipped": ["enrich_full", "duplicates", "preprints", "citations"]})
    r = _put(client, pid, "relations", {"skipped": ["relations"]}).json()
    assert r["current"] == "language"
    lp = client.get(f"/api/research/{pid}/language/preview").json()
    assert lp["excluded"] == 1 and lp["by_lang"] == {"es": 1} and lp["languages"] == ["en"]
    r = _put(client, pid, "language", {"skipped": ["lang"]}).json()
    assert r["current"] == "topic_ai"
    with db.connect() as conn:
        n = conn.execute("""SELECT count(*) AS n FROM research_decisions WHERE project_id = %s AND stage = 'lang'
                            AND decision = 'exclude' AND reason = 'language'""", (pid,)).fetchone()["n"]
    assert n == 1                                          # desteklenmeyen dil işareti l. adımında dışlanır
