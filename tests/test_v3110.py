"""3.1.10: havuzdan dışlanan eser sonraki adımlara girmez; adımlar eser başına çalışır. Arama dizini eser başına tek satır
(work_search: eserin kayıtlarının metni birleşik). 4.1.0: araştırma havuzu (research_pool, durum sütunu) tetikleyicilerle
her yazmada kararların günlüğüyle aynı kalır; Kütüphane süzgeci ve istatistik aynı sayıyı verir."""

from __future__ import annotations

import psycopg

import api_research
import textsearch
from db import research_pool_sql
from fake_source import article
from helpers import build_topic_index
from test_v314 import _exclude, _research, _work


# 3.x tanımı (kararlardan hesap): tetikleyicilerin güncel tuttuğu research_pool'un sınanacağı ölçü
LOG_POOL = """SELECT x.work_id FROM research_records rr JOIN records x ON x.id = rr.record_id
              WHERE rr.project_id = %(pid)s AND x.work_id IS NOT NULL
              EXCEPT SELECT z.work_id FROM (SELECT DISTINCT ON (dx.work_id, d.stage) dx.work_id, d.decision
                                            FROM research_decisions d JOIN records dx ON dx.id = d.record_id
                                            WHERE d.project_id = %(pid)s ORDER BY dx.work_id, d.stage, d.decided_at DESC) z
              WHERE z.decision = 'exclude'"""


def _pool_live(db, pid) -> set[int]:
    with db.connect() as conn:
        return {r["work_id"] for r in conn.execute(LOG_POOL, {"pid": pid})}


def _pool_tag(db, pid) -> set[int]:
    with db.connect() as conn:
        return {r["work_id"] for r in conn.execute(research_pool_sql("%s"), (pid,))}


def _library(client, pid) -> dict:
    return client.get("/api/records", params={"research_id": pid, "research_included": 1, "page_size": 200}).json()


def _merge(db, doi_a, doi_b):
    """Test: b'nin kaydını a'nın eserine bağlar (mükerrer birleştirmesi gibi)."""
    with db.connect() as conn:
        wa = conn.execute("SELECT work_id FROM records WHERE doi = %s", (doi_a,)).fetchone()["work_id"]
        conn.execute("UPDATE records SET work_id = %s WHERE doi = %s", (wa, doi_b))
        conn.execute("DELETE FROM works WHERE NOT EXISTS (SELECT 1 FROM records r WHERE r.work_id = works.id)")


def _check_equal(client, db, pid):
    live = _pool_live(db, pid)
    lib = _library(client, pid)
    stats = client.get(f"/api/research/{pid}/stats").json()
    assert lib["total"] == len(live) == stats["pool"] == len(_pool_tag(db, pid))
    assert _pool_tag(db, pid) == live
    assert {x["work_id"] for x in lib["items"]} == live
    return live


def test_pool_tag_follows_decisions_and_merges(client, db, fake):
    fake.reset([article(i) for i in range(1, 7)])
    pid = _research(client, db, None)
    assert len(_check_equal(client, db, pid)) == 6
    w2 = _work(db, "10.9999/fake.2")
    _exclude(db, pid, "10.9999/fake.2")
    _exclude(db, pid, "10.9999/fake.3", stage="lang")
    live = _check_equal(client, db, pid)
    assert len(live) == 4 and w2 not in _pool_tag(db, pid)              # dışlanınca etiket silinir
    with db.connect() as conn:                                          # sonradan dahil kararı: etiket geri gelir
        conn.execute("""UPDATE research_decisions SET decision = 'include', decided_at = now()
                        WHERE project_id = %s AND stage = 'auto'""", (pid,))
    assert w2 in _check_equal(client, db, pid)
    _merge(db, "10.9999/fake.4", "10.9999/fake.5")                     # birleşen eser tek etiket
    assert len(_check_equal(client, db, pid)) == 4
    # rapor: sayfanın Araştırma havuzu seçimi son eşitlenen sayıyı gösterir
    pools = {p["id"]: p for p in client.get("/api/research/pools").json()}
    assert pools[pid]["works"] == 4 and pools[pid]["name"] == "Havuz"


def test_pool_state_rows_and_reasons(client, db, fake):
    """Dışlanan eserin satırı kalır (state out, dışlayan son kararın aşaması ve nedeni); dahil kararı geri getirir."""
    fake.reset([article(1), article(2)])
    pid = _research(client, db, None)
    w1 = _work(db, "10.9999/fake.1")
    _exclude(db, pid, "10.9999/fake.1")
    with db.connect() as conn:
        row = conn.execute("SELECT state, stage, reason FROM research_pool WHERE project_id = %s AND work_id = %s",
                           (pid, w1)).fetchone()
        assert (row["state"], row["stage"]) == ("out", "auto")
        conn.execute("DELETE FROM research_decisions WHERE project_id = %s", (pid,))   # geri alma: günlükten silinir
        assert conn.execute("SELECT state FROM research_pool WHERE project_id = %s AND work_id = %s",
                            (pid, w1)).fetchone()["state"] == "in"
    assert db.pool_count(pid) == 2


def test_pool_follows_uncommitted_write_after_commit(client, db, fake):
    """Karar yazan işlem kaydedilmeden havuz değişmez; kaydedilince aynı işlemde güncellenmiş olur."""
    fake.reset([article(1), article(2), article(3)])
    pid = _research(client, db, None)
    with psycopg.connect(db.url) as other:
        other.execute("""INSERT INTO research_decisions (project_id, record_id, stage, decision, reason)
                         SELECT %s, id, 'auto', 'exclude', 'year' FROM records WHERE doi = '10.9999/fake.1'""", (pid,))
        assert db.pool_count(pid) == 3                                  # henüz görünmüyor
        other.commit()
    assert db.pool_count(pid) == 2 and _pool_tag(db, pid) == _pool_live(db, pid)


def test_pool_follows_record_delete_and_unlink(client, db, fake):
    fake.reset([article(1), article(2), article(3)])
    pid = _research(client, db, None)
    _merge(db, "10.9999/fake.1", "10.9999/fake.2")                     # iki kayıt tek eser
    assert len(_pool_tag(db, pid)) == 2 and _pool_tag(db, pid) == _pool_live(db, pid)
    with db.connect() as conn:
        rid = conn.execute("SELECT id FROM records WHERE doi = '10.9999/fake.2'").fetchone()["id"]
    db.unlink(rid)                                                       # kayıt kendi eserine ayrılır
    assert len(_pool_tag(db, pid)) == 3 and _pool_tag(db, pid) == _pool_live(db, pid)
    with db.connect() as conn:
        conn.execute("DELETE FROM records WHERE doi = '10.9999/fake.3'")
    assert len(_pool_tag(db, pid)) == 2 and _pool_tag(db, pid) == _pool_live(db, pid)
    with db.connect() as conn:                                           # silinen kaydın eserinin satırı kalmaz
        assert conn.execute("SELECT count(*) AS n FROM research_pool WHERE project_id = %s", (pid,)).fetchone()["n"] == 2


def test_pool_tag_removed_with_research(client, db, fake):
    fake.reset([article(1)])
    pid = _research(client, db, None)
    assert db.pool_count(pid) == 1
    assert client.delete(f"/api/research/{pid}").status_code == 200
    with db.connect() as conn:
        assert conn.execute("SELECT count(*) AS n FROM research_pool").fetchone()["n"] == 0


# --- eser başına arama dizini -------------------------------------------------------------------------------------

OLD_TSV_WORKS = f"""SELECT DISTINCT r.work_id FROM records r
                    WHERE ({textsearch.TSV}) @@ to_tsquery('{textsearch.CONFIG}', %s) AND r.work_id IS NOT NULL"""


def _items():
    return [
        article(1, title="Machine learning for early sepsis", abstract="Gradient boosting predicted shock.",
                keywords=["Artificial Intelligence"]),
        article(2, title="Prediction of mortality in adults", abstract="", keywords=[]),
        article(3, title="Deep learning sepsis triage", abstract="Neural networks in emergency care.",
                container="Journal of AI in Medicine"),
        article(4, title="Lactate clearance", abstract="Machine learning was not used."),
        article(5, title="Fluid therapy trial", abstract="", keywords=[]),
    ]


def test_work_index_matches_record_index(client, db, fake):
    fake.reset(_items())
    pid = _research(client, db, None)
    _merge(db, "10.9999/fake.1", "10.9999/fake.2")   # eser: "…early sepsis" + "Prediction of mortality…"
    idx = build_topic_index(client, pid)
    assert idx["works"] == 4 and idx["records"] == 5 and idx["missing"] == 0
    with db.connect() as conn:
        assert conn.execute("SELECT count(*) AS n FROM work_search").fetchone()["n"] == 4
        for q in ["'sepsis'", "'sepsis' <-> 'prediction'", "'machine' <-> 'learning'", "'predict':*", "'artifici':B",
                  "'mortal' | 'boost'", "'learn':AC", "'ai':D", "'neural' <-> 'network'", "'shock' <-> 'predict'"]:
            old = {r["work_id"] for r in conn.execute(OLD_TSV_WORKS, (q,))}
            assert textsearch._tsv_works(conn, q) == old, q
        w1 = _work(db, "10.9999/fake.1")
        # ifade iki kaydın sınırını aşmaz: "sepsis" bir kaydın sonu, "prediction" ötekinin başı
        assert w1 not in textsearch._tsv_works(conn, "'sepsis' <-> 'prediction'")
        # uygulama tek terim / ifade arar, AND'i eser kümelerinde uygular (evaluate); dizinde & da eser düzeyinde
        assert w1 in textsearch._tsv_works(conn, "'sepsis' & 'mortal'")


def test_term_fields_and_rich_per_work(client, db, fake):
    fake.reset(_items())
    pid = _research(client, db, None)
    _merge(db, "10.9999/fake.1", "10.9999/fake.2")
    build_topic_index(client, pid)
    w1, w4, w5 = _work(db, "10.9999/fake.1"), _work(db, "10.9999/fake.4"), _work(db, "10.9999/fake.5")
    with db.connect() as conn:
        uni = frozenset({w1, w4, w5})
        title, body = textsearch.term_fields(conn, "machine", uni, "t")   # 4.1.4: başlık / anahtar kelime + özet ayrı
        assert w1 in title and w4 in body and w4 not in title
        assert textsearch.term_fields(conn, "the", uni, "t") is None       # aranamayan terim
        pool = api_research._topic_pool(conn, pid)
    assert pool[w1][1] and not pool[w5][1]                               # özet / anahtar kelime: kayıtlardan biri yeter


def test_index_goes_stale_per_work(client, db, fake):
    fake.reset(_items())
    pid = _research(client, db, None)
    build_topic_index(client, pid)
    st = lambda: client.get(f"/api/research/{pid}/topic", params={"fresh": True}).json()["index"]
    assert st()["missing"] == 0
    _merge(db, "10.9999/fake.3", "10.9999/fake.4")                      # kayıt kümesi değişti
    assert st()["missing"] == 1
    build_topic_index(client, pid)
    w3 = _work(db, "10.9999/fake.3")
    with db.connect() as conn:
        assert w3 in textsearch._tsv_works(conn, "'lactat'")              # birleşen kaydın metni de dizinde
        rid = conn.execute("SELECT id FROM records WHERE doi = '10.9999/fake.5'").fetchone()["id"]
    fix = client.post("/api/records/edit", json={"ids": [rid], "field": "abstract", "op": "set", "value": "Transformer."})
    assert fix.status_code == 200
    assert st()["missing"] == 1


# --- kural: dışlanan eser sonraki adımlara girmez --------------------------------------------------------------

def test_excluded_work_skipped_by_later_steps(client, db, fake):
    fake.reset([article(i, language=None) for i in range(1, 5)])
    pid = _research(client, db, None)
    wx = _work(db, "10.9999/fake.1")
    _exclude(db, pid, "10.9999/fake.1", stage="rel")
    _exclude(db, pid, "10.9999/fake.2", stage="auto")   # 4.1.2: h. ön eleme, konu taramasından önce
    w2 = _work(db, "10.9999/fake.2")
    with db.connect() as conn:
        topic = api_research._topic_pool(conn, pid)
        reps = set(api_research._lang_open_reps(pid))
        rec_works = {r["work_id"] for r in conn.execute("SELECT work_id FROM records WHERE id = ANY(%s)", (list(reps),))}
        st = textsearch.status(conn, api_research._topic_works_cte(), (pid, pid), api_research._ts_version())
    assert wx not in topic and w2 not in topic and st["works"] == 2       # konu taraması ve dizini
    assert wx not in rec_works and w2 not in rec_works                     # dil tespiti
    assert {wx, w2}.isdisjoint(_pool_tag(db, pid) | {x["work_id"] for x in _library(client, pid)["items"]})
    r = db.scan_duplicates(lambda *a: None, lambda: False, research_id=pid)
    assert r["scoped"] == 2                                                # mükerrer taraması


# --- dil tespiti ve yapay zekâ eser başına --------------------------------------------------------------------

EN_ABS = ("We conducted a prospective cohort study of adult patients admitted to intensive care units with suspected "
          "sepsis and evaluated whether machine learning models improve early recognition compared with usual care.")


def _lang_work(client, db, fake):
    from helpers import run_search
    fake.reset([article(1, language=None, title="Zq", abstract=""),
                article(2, language=None, title="Early sepsis recognition in adults", abstract=EN_ABS)])
    run_search(client)
    _merge(db, "10.9999/fake.2", "10.9999/fake.1")
    with db.connect() as conn:
        return [r["id"] for r in conn.execute("SELECT id FROM records ORDER BY id")]


def test_lang_detect_once_per_work(client, db, fake):
    import lang_detect
    from db import RecordFilter
    a, b = _lang_work(client, db, fake)
    r = lang_detect.run(db, None, RecordFilter(), lambda *x: None, lambda: False, {})
    assert r["records"] == 2 and r["works"] == 1
    with db.connect() as conn:
        res = {x["record_id"]: (x["label"], x["value"]) for x in conn.execute(
            "SELECT record_id, label, value FROM record_annotations WHERE kind = 'lang'")}
    # yalnızca başlığı "Zq" olan kayıt da eserin dolu kaydının metniyle İngilizce
    assert res == {a: ("filled", "en"), b: ("filled", "en")}


def test_lang_ai_asks_once_per_work_and_applies_to_all(client, db, fake):
    import ai_judge
    import api_ai_judge
    import lang_detect
    from db import RecordFilter
    from psycopg.types.json import Jsonb
    a, b = _lang_work(client, db, fake)
    lang_detect.run(db, None, RecordFilter(), lambda *x: None, lambda: False, {})
    client.post("/api/ai/providers", json={"values": {"preset": "ollama", "model": "m"}})
    det = api_ai_judge.det_key(api_ai_judge._provider("lang"))
    with db.connect() as conn:
        assert api_ai_judge.candidates(conn, "lang", det=det) == [str(b)]          # eser başına tek: özeti olan kayıt
        # seçili modelin sonucu olan kayıt temsilci olur (4.1.11: model başına lang_votes)
        conn.execute("""INSERT INTO lang_votes (record_id, detector, value, confidence, title, version, data)
                        VALUES (%s, %s, 'en', 0.95, 'en', %s, %s)""",
                     (a, det, ai_judge.prompt_version("lang"),
                      Jsonb({"cat": "keep_ft_und", "action": "keep", "decision": "keep", "basis": "title_only",
                             "rationale": "t", "rule_v": ai_judge.RULE_VERSION})))
        assert api_ai_judge.candidates(conn, "lang", det=det) == [str(a)]
    st = client.get("/api/ai/judge/lang/status").json()
    assert st["candidates"] == 1 and st["suggested"] == 1 and st["pending"] == 0
    # 4.4.10 geçerli dil uzlaşı panelinden: temsilci kayda verilen karar eserin bütün kayıtlarına yazılır
    r = client.post("/api/languages/decide", json={"kind": "all", "rids": [a], "source": "code", "code": "en"}).json()
    assert r["works"] == 1 and r["records"] == 2
    with db.connect() as conn:
        labels = {x["record_id"]: x["label"] for x in conn.execute(
            "SELECT record_id, label FROM record_annotations WHERE kind = 'lang'")}
        assert labels == {a: "manual", b: "manual"}                       # eserin iki kaydına da
        assert api_ai_judge.candidates(conn, "lang", det=det) == []
