"""3.1.8: araştırmada yapay zekâ ilişki adayları öneri başına havuz denetimiyle seçilir (sonuç eski IN alt sorgusuyla
aynı); panel durum gelmeden de başlığıyla görünür."""

from __future__ import annotations

import api_ai_judge
import relations as relations_scan
from test_v314 import _exclude, _research
from test_v317 import _cases


def _old(conn, pid):
    s = api_ai_judge._pool_scope_sql
    return [str(r["id"]) for r in conn.execute(
        f"""SELECT rel.id FROM relations rel JOIN records e ON e.id = rel.earlier_id JOIN records l ON l.id = rel.later_id
            WHERE rel.status = 'suggested' AND rel.earlier_id IS NOT NULL AND rel.later_id IS NOT NULL
              AND ({s('e')} OR {s('l')}) ORDER BY rel.id""", (pid, pid))]


def test_relation_candidates_match_pool_scope(client, db, fake):
    fake.reset(_cases())
    pid = _research(client, db, None)
    relations_scan.scan(db, lambda *a: None, lambda: False, research_id=pid)
    with db.connect() as conn:
        conn.execute("UPDATE relations SET status = 'suggested'")       # tüm ilişkiler aday olsun
        first = api_ai_judge.candidates(conn, "relation", pid)
        assert first and first == _old(conn, pid)
    for doi in ("10.9999/orig.4", "10.9999/err.3"):                     # iki ucu da havuzdan çıkan öneri düşer
        _exclude(db, pid, doi)
        with db.connect() as conn:
            assert api_ai_judge.candidates(conn, "relation", pid) == _old(conn, pid)
    with db.connect() as conn:
        assert len(api_ai_judge.candidates(conn, "relation", pid)) < len(first)
        assert len(api_ai_judge.candidates(conn, "relation")) == len(first)   # kütüphanede kapsam yok


def test_panel_has_summary_before_status(client):
    js = client.get("/ai-judge.js").text
    assert 'el("details", { class: "rs-new rs-ai-panel ai-judge" },\n    el("summary"' in js


# --- dil adımı: kısmi dizinli sorgular eskisiyle aynı sonucu verir ---
import api_research   # noqa: E402
from fake_source import article   # noqa: E402

OLD_SRC_LANG = ("CASE WHEN {a}.record_id IS NOT NULL THEN NULLIF({a}.data->>'declared', '') "
                "WHEN lower(split_part(replace(COALESCE({x}.meta->>'language', ''), '_', '-'), '-', 1)) "
                "NOT IN ('', 'und', 'mul', 'zxx', 'mis') THEN {x}.meta->>'language' END")
OLD_NO_SRC = ("NOT EXISTS (SELECT 1 FROM records ys LEFT JOIN record_annotations ya ON ya.record_id = ys.id "
              "AND ya.kind = 'lang' WHERE ys.work_id = {w} AND (" + OLD_SRC_LANG.format(x="ys", a="ya") + ") IS NOT NULL)")
LANGS = ["eng", "en-US", "de", None, "", "und", " en", "english", "ger", "fr", "EN_gb", "tr", "mul", "zh-Hans"]


def _old_lang_stage(conn, pid):
    ev = "(SELECT e.value #>> '{}' FROM record_edits e WHERE e.record_id = x.id AND e.field = 'language')"
    out, counts = [], {"pool": 0, "src_ok": 0, "src_excluded": 0, "kept": 0, "decided_excluded": 0, "uncertain": 0, "by_lang": {}}
    for r in conn.execute(f"""WITH {api_research._rep_cte('lang')}
        SELECT cand.rid,
               array_remove(array_agg(DISTINCT CASE WHEN COALESCE({ev}, '') <> '' THEN {ev}
                                                    WHEN la.label = 'manual' THEN la.value END), NULL) AS explicit,
               array_remove(array_agg(DISTINCT lx.value), NULL) AS excluded,
               array_remove(array_agg(DISTINCT {OLD_SRC_LANG.format(x='x', a='la')}), NULL) AS src
        FROM cand JOIN records x ON x.work_id = cand.work_id
        LEFT JOIN record_annotations la ON la.record_id = x.id AND la.kind = 'lang'
        LEFT JOIN record_annotations lx ON lx.record_id = x.id AND lx.kind = 'lang_excluded'
        GROUP BY cand.rid""", (pid, pid)):
        counts["pool"] += 1
        explicit, src = api_research._norm_langs(r["explicit"]), api_research._norm_langs(r["src"])
        if explicit:
            ok, langs, key = "en" in explicit, explicit, ("kept", "decided_excluded")
        elif r["excluded"]:
            ok, langs, key = False, [x for x in r["excluded"] if x != "und"] or ["und"], (None, "decided_excluded")
        elif src:
            ok, langs, key = "en" in src, src, ("src_ok", "src_excluded")
        else:
            counts["uncertain"] += 1
            out.append((r["rid"], None, False))
            continue
        if ok:
            counts[key[0]] += 1
            out.append((r["rid"], None, False))
        else:
            counts[key[1]] += 1
            for x in langs:
                counts["by_lang"][x] = counts["by_lang"].get(x, 0) + 1
            out.append((r["rid"], "language", True))
    return sorted(out), counts


def _old_open_reps(conn, pid):
    import db as dbmod
    return sorted(r["rid"] for r in conn.execute(
        f"""SELECT min(rr.record_id) AS rid FROM research_records rr JOIN records x ON x.id = rr.record_id
            WHERE rr.project_id = %s AND x.work_id IS NOT NULL AND {OLD_NO_SRC.format(w='x.work_id')}
              AND x.work_id IN ({dbmod.research_pool_sql('%s')}) GROUP BY x.work_id""", (pid, pid)))


def _compare(db, pid):
    with db.connect() as conn:
        new = api_research._lang_stage(conn, pid, {})
        old_out, old_counts = _old_lang_stage(conn, pid)
        assert sorted(new["auto"]) == old_out
        for k, v in old_counts.items():
            assert new["counts"][k] == v, k
        assert api_research._lang_open_reps(pid) == _old_open_reps(conn, pid)
        return new["counts"]


def test_lang_stage_and_open_reps_match_old(client, db, fake):
    fake.reset([article(i, language=lg) for i, lg in enumerate(LANGS, 1)] + [article(i, language=None) for i in range(40, 46)])
    pid = _research(client, db, None)
    first = _compare(db, pid)
    assert first["src_ok"] and first["src_excluded"] and first["uncertain"]
    with db.connect() as conn:
        rid = lambda n: conn.execute("SELECT id FROM records WHERE doi = %s", (f"10.9999/fake.{n}",)).fetchone()["id"]
        wid = lambda n: conn.execute("SELECT work_id FROM records WHERE doi = %s", (f"10.9999/fake.{n}",)).fetchone()["work_id"]
        # aynı eserde İngilizce ve Almanca kayıt; dili olmayan kayıt İngilizce kayıtla aynı esere
        conn.execute("UPDATE records SET work_id = %s WHERE id = %s", (wid(1), rid(3)))
        conn.execute("UPDATE records SET work_id = %s WHERE id = %s", (wid(9), rid(40)))
        # dil tespiti sonucu (declared dolu / boş), elle seçim, desteklenmeyen dil işareti, elle düzeltme
        conn.execute("""INSERT INTO record_annotations (record_id, kind, value, label, data, origin) VALUES
            (%s, 'lang', 'en', 'agree', '{"declared": "de"}', 't'),
            (%s, 'lang', 'fr', 'filled', '{}', 't'),
            (%s, 'lang', 'en', 'manual', '{}', 't'),
            (%s, 'lang', 'es', 'filled', '{"declared": "eng"}', 't'),
            (%s, 'lang_excluded', 'ru', NULL, '{}', 't'),
            (%s, 'lang_excluded', 'und', NULL, '{}', 't')""",
                     (rid(2), rid(41), rid(42), rid(43), rid(44), rid(10)))
        conn.execute("""INSERT INTO record_edits (record_id, field, value) VALUES (%s, 'language', '"de"'), (%s, 'language', '""')""",
                     (rid(45), rid(11)))
    second = _compare(db, pid)
    assert second["kept"] and second["decided_excluded"] and second != first
    _exclude(db, pid, "10.9999/fake.4")                                  # havuzdan çıkan eser
    _compare(db, pid)


def test_lang_indexes_built_and_used(db):
    assert set(db.ensure_lang_indexes()) <= {"records_srclang_idx", "records_srclang_en_idx"}
    assert db.ensure_lang_indexes() == []                               # kuruluysa dokunmaz
    with db.connect() as conn:
        conn.execute("SET enable_seqscan = off")
        plan = "\n".join(r["QUERY PLAN"] for r in conn.execute(
            f"EXPLAIN SELECT 1 FROM records x WHERE x.work_id = 1 AND {db.META_LANG_OK.format(m='x.meta')}"))
        assert "records_srclang_idx" in plan, plan
        plan = "\n".join(r["QUERY PLAN"] for r in conn.execute(
            f"EXPLAIN SELECT DISTINCT x.work_id FROM records x WHERE {db.META_LANG_EN.format(m='x.meta')}"))
        assert "records_srclang_en_idx" in plan, plan


def test_lang_detect_reads_batches_by_id(client, db, fake, monkeypatch):
    """Dil tespiti numaraları bir kez bulur, 1.000'lik grupları numarayla okur; yarıda kesilirse kaldığı yerden sürer."""
    import lang_detect
    from db import RecordFilter
    fake.reset([article(i, language=None) for i in range(1, 12)])
    pid = _research(client, db, None)
    reps = api_research._lang_open_reps(pid)
    assert len(reps) == 11
    monkeypatch.setattr(lang_detect, "BATCH", 3)
    state, seen = {}, []

    def progress(stage, done, total):
        seen.append(done)
        if done >= 6:
            raise RuntimeError("kesildi")
    try:
        lang_detect.run(db, reps, RecordFilter(), progress, lambda: False, state)
    except RuntimeError:
        pass
    assert state["done"] == 6 and state["total"] == 11
    r = lang_detect.run(db, reps, RecordFilter(), lambda *a: None, lambda: False, state)
    assert r["records"] == 11
    with db.connect() as conn:
        assert conn.execute("SELECT count(*) AS n FROM record_annotations WHERE kind = 'lang'").fetchone()["n"] == 11
    assert api_research._lang_open_reps(pid) == reps   # tespit sonucu declared boş: eserler hâlâ kaynakta dilsiz
    assert db.lang_targets(reps, RecordFilter()) == []
