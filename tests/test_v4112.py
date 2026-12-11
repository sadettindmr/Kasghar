"""4.1.12: ön elemede ön baskı ölçütü yayın türünden önce (yalnızca ön baskısı olan eser "ön baskı" nedeniyle sayılır),
eski kararların nedeninin bir kez düzeltilmesi, PRISMA şemasında konu sorgusu satırı."""

from __future__ import annotations

import api_research
import research


def test_preprint_only_work_counts_as_preprint_not_format():
    crit = research.screen_criteria({"preprints": True, "formats": True})
    proto = {"exclude_preprints": True, "formats_include": ["article"]}
    info = {"preprint": True, "formats": ["preprint"]}
    assert research.screen_work(info, crit, proto) == "preprint"
    assert research.screen_work({"preprint": False, "formats": ["preprint"]}, crit, proto) == "format"
    assert research.SCREEN_ORDER.index("preprint") < research.SCREEN_ORDER.index("format")


def test_relabel_preprint_reasons_once(db, monkeypatch):
    """Ön baskı ölçütü açık araştırmada yalnızca ön baskısı olan eserin otomatik "format" dışlaması "preprint" olur;
    ölçüt kapalı araştırma, kullanıcı kararı ve ön baskı olmayan eser değişmez; bakım bir kez çalışır."""
    with db.connect() as conn:
        conn.execute("DELETE FROM app_state WHERE key = %s", (api_research.PREPRINT_FIX_KEY,))
        recs = []
        for i, pp in enumerate((True, True, False)):
            w = conn.execute("INSERT INTO works DEFAULT VALUES RETURNING id").fetchone()["id"]
            recs.append(conn.execute(
                """INSERT INTO records (source, source_id, work_id, title, is_preprint, meta, raw, bibtex)
                   VALUES ('fake', %s, %s, 't', %s, '{}', '{}', '') RETURNING id""", (f"pp4112-{i}", w, pp)).fetchone()["id"])
        on = conn.execute("INSERT INTO research_projects (name, kind) VALUES ('a', 'review') RETURNING id").fetchone()["id"]
        off = conn.execute("INSERT INTO research_projects (name, kind) VALUES ('b', 'review') RETURNING id").fetchone()["id"]
    monkeypatch.setattr(api_research, "_load", lambda conn, pid: ({}, {
        "filter": {"data": {"criteria": {"preprints": pid == on, "formats": True}}},
        "question": {"data": {"exclude_preprints": True}}}))
    monkeypatch.setattr(research, "effective_protocol", lambda q, o=None: dict(q or {}))
    with db.connect() as conn:
        for pid in (on, off):
            for rid, by_user in ((recs[0], False), (recs[1], True), (recs[2], False)):
                conn.execute("""INSERT INTO research_decisions (project_id, record_id, stage, decision, reason, by_user)
                                VALUES (%s, %s, 'auto', 'exclude', 'format', %s)""", (pid, rid, by_user))
    assert api_research.relabel_preprint_reasons() == 1
    assert api_research.relabel_preprint_reasons() == 0   # bir kez
    with db.connect() as conn:
        got = {(r["project_id"], r["record_id"]): r["reason"] for r in conn.execute(
            "SELECT project_id, record_id, reason FROM research_decisions WHERE project_id = ANY(%s)", ([on, off],))}
        conn.execute("DELETE FROM research_projects WHERE id = ANY(%s)", ([on, off],))
    assert got[(on, recs[0])] == "preprint"
    assert got[(on, recs[1])] == got[(on, recs[2])] == got[(off, recs[0])] == "format"


def test_prisma_flow_labels(client):
    js = client.get("/research.js").text
    assert "Topic query (title + abstract)" in js and "AI embeddings" not in js
    assert "Retracted / correction / concern notices" in js


def test_last_scan_falls_back_to_vote_time(client, db):
    """Kayıtlı tarama zamanı yoksa son tarama, aracın en yeni sonucunun zamanı (taşınan eski sonuçlar)."""
    import api_ai_judge
    with db.connect() as conn:
        conn.execute("DELETE FROM app_state WHERE key LIKE 'lang_scan:0:%%'")   # başka testlerin taramaları
        conn.execute("DELETE FROM lang_votes WHERE detector = 'millid'")
        w = conn.execute("INSERT INTO works DEFAULT VALUES RETURNING id").fetchone()["id"]
        rid = conn.execute("""INSERT INTO records (source, source_id, work_id, title, meta, raw, bibtex)
                              VALUES ('fake', 'ls4112', %s, 't', '{}', '{}', '') RETURNING id""", (w,)).fetchone()["id"]
        conn.execute("""INSERT INTO lang_votes (record_id, detector, value, confidence, version, created_at)
                        VALUES (%s, 'ai:old-model', 'en', 0.9, 'v', '2026-11-28T20:00:00+00:00')""", (rid,))
    got = api_ai_judge._last_scans(None, ["old-model", "millid"])
    assert got["old-model"].startswith("2026-11-28") and got["millid"] is None
    with db.connect() as conn:
        conn.execute("DELETE FROM records WHERE id = %s", (rid,))
