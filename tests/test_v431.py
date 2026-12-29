"""4.3.1 (v4 Faz 5, B5–B7): mükerrer önerilerinde "aynı çalışma" olasılığı ve bantları, ön baskı ↔ yayımlanmış sürüm
k. adımında, l.'de yalnızca bildirimler (yapay zekâ kalıntıda), tam zenginleştirmeden sonra ön eleme yeniden."""

from __future__ import annotations

import api_ai_judge
import api_research
import dup_prob
import relations as relations_scan
import research
from fake_source import article
from helpers import pass_filter, run_search
from test_v2410 import _put
from test_v314 import _exclude, _research
from test_v317 import _cases

T = "early warning scores for sepsis detection in emergency departments a multicentre cohort"


def _pair(**kw):
    p = {"sim": 1.0, "ta": T, "tb": T, "ya": 2020, "yb": 2020, "fa": "smith", "fb": "smith", "ca": "Crit Care",
         "cb": "crit care", "pa": "10-19", "pb": "10", "xa": "Dergi makalesi", "xb": "Dergi makalesi",
         "da": set(), "db": set(), "aba": True, "abb": True, "generic": False}
    p.update(kw)
    return p


def test_probability_orders_evidence():
    same = dup_prob.probability(_pair())
    assert same >= dup_prob.HIGH and dup_prob.band(same) == "high"
    # çelişen sayfa, dergi ve yıl olasılığı düşürür; yaygın başlık da
    assert dup_prob.probability(_pair(pb="200")) < same
    worst = dup_prob.probability(_pair(sim=0.82, tb=T + " x", pb="200", cb="Lancet", yb=2021, fb="jones", generic=True))
    assert worst < dup_prob.LOW and dup_prob.band(worst) == "low"
    # bilinmeyen alanlar (boş) çelişki sayılmaz
    assert dup_prob.probability(_pair(pa=None, pb=None, ca="", cb=None)) > dup_prob.probability(_pair(pb="200", cb="Lancet"))
    assert len(dup_prob.features(_pair())) == len(dup_prob.FEATURES) == len(dup_prob.COEF)


def test_suggestions_carry_probability_and_band_filter(client, db, fake):
    fake.reset([article(1, doi=None), article(2, doi=None, title="Distinct study number 1 about sepsis biomarkers in adult"),
                article(3, doi=None), article(4, doi=None, title="Distinct study number 3 on sepsis biomarkers in grown adults",
                                                  container="Other Journal", year=2021)])
    run_search(client)
    with db.connect() as conn:
        ids = [r["id"] for r in conn.execute("SELECT id FROM records ORDER BY id")]
        conn.execute("""INSERT INTO dup_pairs (record_a, record_b, similarity, same_year, same_author, score)
                        VALUES (%s, %s, 0.98, true, false, 0.9), (%s, %s, 0.81, false, false, 0.5)""",
                     (ids[0], ids[1], ids[2], ids[3]))
        db._suggest_cache = None
    r = client.get("/api/duplicates/suggested").json()
    assert r["total"] == 2 and sum(r["bands"].values()) == 2
    probs = {tuple(sorted(w["members"][0]["id"] for w in g["works"])): (g["prob"], g["band"]) for g in r["items"]}
    p1, p2 = probs[(ids[0], ids[1])], probs[(ids[2], ids[3])]
    assert p1[0] > p2[0]                                              # dergi ve yıl çelişen çift daha düşük
    for prob, band in (p1, p2):
        assert band == dup_prob.band(prob)
    only = client.get("/api/duplicates/suggested", params={"band": p2[1]}).json()
    assert all(g["band"] == p2[1] for g in only["items"]) and only["bands"] == r["bands"]
    assert client.get("/api/duplicates/suggested", params={"band": "x"}).status_code == 422


def _preprint_research(client, db, fake):
    fake.reset(_cases())
    pid = _research(client, db, None)
    with db.connect() as conn:   # sahte kaynağın türü ön baskı etiketine çevrilmiyor: kaydı ön baskı yap
        conn.execute("UPDATE records SET is_preprint = true WHERE doi = '10.1101/pre.5'")
    return pid


def test_scan_parts_split_preprints_from_notices(client, db, fake):
    pid = _preprint_research(client, db, fake)
    st = relations_scan.scan(db, lambda *a: None, lambda: False, research_id=pid, parts=("sources", "notices"))
    with db.connect() as conn:
        kinds = {r["kind"] for r in conn.execute("SELECT kind FROM relations")}
    assert st["notices"] == 2 and st["preprints_scanned"] == 0 and "preprint" not in kinds
    st = relations_scan.scan(db, lambda *a: None, lambda: False, research_id=pid, parts=("sources", "preprints"))
    assert st["preprints_scanned"] >= 1 and st["notices_searched"] == 0
    with db.connect() as conn:
        kinds = {r["kind"] for r in conn.execute("SELECT kind FROM relations")}
    assert "preprint" in kinds


def test_preprint_group_in_k_and_notices_in_l(client, db, fake):
    pid = _preprint_research(client, db, fake)
    relations_scan.scan(db, lambda *a: None, lambda: False, research_id=pid)
    pre = client.get(f"/api/research/{pid}/relations", params={"group": "preprint"}).json()
    note = client.get(f"/api/research/{pid}/relations", params={"group": "notice"}).json()
    assert pre["total"] >= 1 and {x["kind"] for x in pre["items"]} <= set(research.REL_GROUPS["preprint"])
    assert note["total"] >= 1 and {x["kind"] for x in note["items"]} <= set(research.REL_GROUPS["notice"])
    # B7: l.'nin yapay zekâ adayları yalnızca bildirimler; k.'nınkiler yalnızca ön baskılar
    with db.connect() as conn:
        kinds = lambda keys: {r["kind"] for r in conn.execute("SELECT kind FROM relations WHERE id = ANY(%s)",
                                                               ([int(k) for k in keys],))}
        assert kinds(api_ai_judge.candidates(conn, "relation", pid, group="notice")) <= set(research.REL_GROUPS["notice"])
        assert kinds(api_ai_judge.candidates(conn, "relation", pid, group="preprint")) == {"preprint"}
    st = client.get("/api/ai/judge/relation/status", params={"research_id": pid, "group": "preprint"}).json()
    assert st["candidates"] == len(pre["items"])
    # k.'da onaylanan ön baskı havuzdan çıkar (aşama rel, PRISMA: mükerrer kayıt); bildirim önerileri değişmez
    r = client.post(f"/api/research/{pid}/relations/actions", json={"action": "confirm", "all": True, "group": "preprint"}).json()
    assert r["changed"] >= 1 and r["excluded_after"] == r["excluded_before"] + 1
    with db.connect() as conn:
        row = conn.execute("""SELECT p.state, p.stage, p.reason FROM research_pool p JOIN records x ON x.work_id = p.work_id
                              WHERE p.project_id = %s AND x.doi = '10.1101/pre.5'""", (pid,)).fetchone()
        assert (row["state"], row["stage"], row["reason"]) == ("out", "rel", "preprint_published")
    assert research.prisma_line("rel", "preprint_published")[:2] == ("removed", "duplicate")
    assert client.get(f"/api/research/{pid}/relations", params={"group": "notice"}).json()["total"] == note["total"]
    # l.'nin otomatik işlemi ön baskı önerisini onaylamaz, yalnızca bildirimleri
    res = api_research._auto_relations(pid, group="notice")
    assert res["suggested"] == client.get(f"/api/research/{pid}/relations", params={"group": "notice"}).json()["total"]


def test_step_k_subs_and_titles():
    assert research.STEP_SUBS["dedup"] == ["enrich_full", "duplicates", "preprints", "citations"]
    assert research.STEP_SUBS["relations"] == ["relations"]
    titles = {k: t for k, t, _ in research.PREP_SUBS}
    assert "enrich_full" in titles and "preprints" in titles
    assert dict((s[0], s[2]) for s in research.STEPS)["dedup"] == "Tam zenginleştirme ve mükerrer kayıtlar"


def test_refilter_after_full_enrichment(client, db, fake):
    """B5: tam zenginleştirmeyle gelen bilgi (burada yıl) h. ölçütüne uymuyorsa eser h.'nin aşamasında (auto) dışlanır;
    altın setteki eser tutulur, havuzdan önceden dışlanmış eser işe girmez, kullanıcı kararı korunur."""
    fake.reset([article(i) for i in range(1, 7)])
    run_search(client)
    with db.connect() as conn:
        sid = conn.execute("SELECT id FROM searches").fetchone()["id"]
    pid = client.post("/api/research", json={"name": "B5"}).json()["id"]
    _put(client, pid, "type", {"kind": "review", "design": "systematic"})
    _put(client, pid, "topic", {"topic": "t", "title": "t"})
    _put(client, pid, "question", {"question": "?", "population": "P", "outcome": "O", "year_from": 2015, "year_to": 2025})
    _put(client, pid, "sources", {"types": ["existing"]})
    _put(client, pid, "search", {"sources": [{"kind": "search", "id": sid}]})
    _put(client, pid, "merge", {"roles": {}})
    assert pass_filter(client, pid)["current"] == "topic_screen"
    assert client.put(f"/api/research/{pid}/gold", json={"text": "10.9999/fake.3"}).status_code == 200
    _exclude(db, pid, "10.9999/fake.4", stage="topic")                  # j.'de dışlanmış
    with db.connect() as conn:
        # kullanıcı fake.5'i h.'de elle dahil etmiş
        conn.execute("""INSERT INTO research_decisions (project_id, record_id, stage, decision, reason, by_user)
                        SELECT %s, id, 'auto', 'include', NULL, true FROM records WHERE doi = '10.9999/fake.5'
                        ON CONFLICT (project_id, record_id, stage) DO UPDATE SET decision = 'include', by_user = true""", (pid,))
        conn.execute("UPDATE records SET year = 2005 WHERE doi = ANY(%s)",
                     (["10.9999/fake.2", "10.9999/fake.3", "10.9999/fake.4", "10.9999/fake.5"],))
    r = api_research._refilter(pid)
    assert r["excluded"] == 1 and r["gold_kept"] >= 1
    with db.connect() as conn:
        rows = {x["doi"]: (x["state"], x["stage"], x["reason"]) for x in conn.execute(
            """SELECT x.doi, p.state, p.stage, p.reason FROM research_pool p JOIN records x ON x.work_id = p.work_id
               WHERE p.project_id = %s""", (pid,))}
        dec = conn.execute("""SELECT d.by_user FROM research_decisions d JOIN records x ON x.id = d.record_id
                              WHERE d.project_id = %s AND d.stage = 'auto' AND x.doi = '10.9999/fake.2'""", (pid,)).fetchone()
        topic_auto = conn.execute("""SELECT count(*) AS n FROM research_decisions d JOIN records x ON x.id = d.record_id
                                     WHERE d.project_id = %s AND d.stage = 'auto' AND d.decision = 'exclude'
                                       AND x.doi = '10.9999/fake.4'""",
                                  (pid,)).fetchone()["n"]
    assert rows["10.9999/fake.2"] == ("out", "auto", "year") and dec["by_user"] is False
    assert rows["10.9999/fake.3"][0] == "in" and rows["10.9999/fake.5"][0] == "in" and rows["10.9999/fake.1"][0] == "in"
    assert rows["10.9999/fake.4"][1] == "topic" and topic_auto == 0
    assert research.prisma_line("auto", "year")[:2] == ("removed", "date")
    # ikinci çalıştırma yeni karar yazmaz
    assert api_research._refilter(pid)["excluded"] == 0
