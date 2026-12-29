"""4.4.9: Dil tespitinde uzlaşıya dayalı karar — eser başına araçların güven eşiğini geçen oylarından öneri dili ve uzlaşı
düzeyi, uzlaşı süzgeci, düzey × dil dağılımı, "Öneri dilini kaydet" (önizleme, süzgece uyan tümü / işaretlenenler), karar
geçmişi (eserleri göster, geri alma son işlemlerde)."""

from __future__ import annotations

import pytest

import lang_filter
from test_v4111 import _research, _vote


@pytest.fixture(autouse=True)
def _clean_votes(db):
    yield
    with db.connect() as conn:
        conn.execute("DELETE FROM lang_votes")
        conn.execute("DELETE FROM app_state WHERE key = 'lang_batches' OR key LIKE 'lang_batch:%%'")


def _vote_p(conn, rid, det, value, conf, title=None, title_p=None, abstract=None, abstract_p=None):
    conn.execute("""INSERT INTO lang_votes (record_id, detector, value, confidence, title, title_p, abstract, abstract_p, version)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, '1')""", (rid, det, value, conf, title, title_p, abstract, abstract_p))


def test_cons_clean_and_compile():
    c = lang_filter.cons_clean({"level": ["majority", "strong"], "lang": "!EN", "min_agree": 2, "text": "same",
                                "source": "none", "decided": False}, 4)
    assert c["level"] == ["strong", "majority"] and c["lang"] == "!en"
    sql, params = lang_filter.cons_compile(c)
    assert sql.count("%s") == len(params) and params == [["strong", "majority"], "en", 2]
    assert "z.c_split" not in sql and "z.src_v IS NULL" in sql and "IS DISTINCT FROM 'manual'" in sql
    sql2, p2 = lang_filter.cons_compile(c, skip=("level", "lang"))
    assert p2 == [2] and "ANY(%s)" not in sql2
    assert lang_filter.cons_compile({}) == ("TRUE", [])
    assert lang_filter.threshold(80) == 0.8 and lang_filter.threshold(None) == lang_filter.THRESHOLD
    for bad in ({"level": ["nope"]}, {"lang": "??"}, {"min_agree": 9}, {"text": "x"}, {"decided": "yes"}):
        with pytest.raises(lang_filter.FilterError):
            lang_filter.cons_clean(bad, 4)
    with pytest.raises(lang_filter.FilterError):
        lang_filter.threshold(0.1)


def _setup(client, db, fake):
    """3. eser: MillID, Lingua, fastText İspanyolca, başlık ve özet de → güçlü uzlaşı (es). 4. eser: MillID en, Lingua fr
    (ikisi de güvenli), fastText en → çoğunluk (en) ama 1 karşı oy; düşük güvenle (eşik altı) Lingua → tek araç değil."""
    pid, ids = _research(client, db, fake)
    with db.connect() as conn:
        conn.execute("UPDATE record_annotations SET value = 'es', data = (data - 'title') || '{\"confidence\": 0.95}' WHERE kind = 'lang' AND record_id = %s", (ids[2],))
        conn.execute("UPDATE record_annotations SET value = 'en', data = data || '{\"confidence\": 0.9}' WHERE kind = 'lang' AND record_id = %s", (ids[3],))
        _vote_p(conn, ids[2], "millid", "es", 0.97, "es", 0.96, "es", 0.97)
        _vote_p(conn, ids[2], "lingua", "es", 0.99, "es", 0.99, "es", 0.99)
        _vote_p(conn, ids[3], "millid", "en", 0.95, "en", 0.95)
        _vote_p(conn, ids[3], "lingua", "fr", 0.85, "fr", 0.85)
    return pid, ids


def _cmp(client, **kw):
    r = client.post("/api/languages/compare", json={"kind": "all", "set": "scanned", **kw})
    assert r.status_code == 200, r.text
    return r.json()


def test_consensus_levels_filter_summary(client, db, fake):
    pid, ids = _setup(client, db, fake)
    d = _cmp(client, research_id=pid)
    cons = {x["rid"]: x["cons"] for x in d["items"]}
    assert cons[ids[2]]["lang"] == "es" and cons[ids[2]]["level"] == "strong" and cons[ids[2]]["agree"] == 3
    assert cons[ids[2]]["tok"] == 2 and cons[ids[2]]["aok"] == 2                 # fastText'in başlık dili yok (örnekte)
    assert cons[ids[3]]["lang"] == "en" and cons[ids[3]]["level"] == "majority" and cons[ids[3]]["conflict"] == 1
    # eşik yükselince Lingua'nın (%85) karşı oyu sayılmaz, fastText (%90) ve MillID (%95) kalır
    d = _cmp(client, research_id=pid, threshold=0.88)
    assert {x["rid"]: x["cons"]["conflict"] for x in d["items"]}[ids[3]] == 0
    # süzgeç: düzey, dil, sıralama
    assert [x["rid"] for x in _cmp(client, research_id=pid, cons={"level": ["strong"]})["items"]] == [ids[2]]
    assert [x["rid"] for x in _cmp(client, research_id=pid, cons={"lang": "!en"})["items"]] == [ids[2]]
    assert _cmp(client, research_id=pid, cons={"min_agree": 3})["total"] == 1
    assert [x["rid"] for x in _cmp(client, research_id=pid, sort="weak")["items"]] == [ids[3], ids[2]]
    assert client.post("/api/languages/compare", json={"cons": {"level": ["x"]}}).status_code == 422
    # dağılım: düzey ve dil süzgeci dışarıda tutulur (kartlar ve çipler)
    s = client.post("/api/languages/consensus", json={"kind": "all", "set": "scanned", "research_id": pid,
                                                      "cons": {"level": ["strong"]}}).json()
    assert s["levels"]["strong"] == 1 and s["levels"]["majority"] == 1 and s["total"] == 2
    assert {(g["level"], g["lang"]) for g in s["grid"]} == {("strong", "es"), ("majority", "en")}


def test_save_consensus_preview_history_and_undo(client, db, fake):
    pid, ids = _setup(client, db, fake)
    body = {"kind": "all", "set": "scanned", "research_id": pid, "all": True, "source": "consensus",
            "cons": {"level": ["strong", "majority"]}, "desc": "Güçlü / Çoğunluk"}
    pv = client.post("/api/languages/decide", json={**body, "dry_run": True}).json()
    assert pv["dry_run"] and pv["works"] == 2 and pv["by_lang"] == {"es": 1, "en": 1}
    assert (pv["excluded"], pv["included"]) == (1, 1)
    with db.connect() as conn:   # önizleme yazmaz
        assert conn.execute("SELECT count(*) AS n FROM record_annotations WHERE kind = 'lang' AND label = 'manual'").fetchone()["n"] == 0
    r = client.post("/api/languages/decide", json=body).json()
    assert (r["works"], r["excluded"], r["included"], r["scope"]) == (2, 1, 1, "all")
    assert r["by_lang"] == {"es": 1, "en": 1} and r["threshold"] == lang_filter.THRESHOLD
    with db.connect() as conn:
        ann = conn.execute("SELECT value, data FROM record_annotations WHERE kind = 'lang' AND record_id = %s", (ids[2],)).fetchone()
    assert ann["value"] == "es" and ann["data"]["by"] == "consensus"
    # karar bekleyen süzgeci: kaydedilenler çıkar
    assert _cmp(client, research_id=pid, cons={"decided": False})["total"] == 0
    # tek eser: başka dil (geçmişte "tek eser")
    client.post("/api/languages/decide", json={"kind": "all", "research_id": pid, "rids": [ids[3]], "source": "code", "code": "de"})
    h = client.get("/api/languages/decide/batches", params={"research_id": pid}).json()
    assert [b["scope"] for b in h["items"]] == ["row", "all"] and h["items"][1]["desc"] == "Güçlü / Çoğunluk"
    assert all(b["undoable"] for b in h["items"]) and h["manual"] == {"es": 1, "de": 1} and h["manual_here"] == 2
    # eserleri göster: o işlemle kaydedilen ve hâlâ öyle olan (4. eser sonra değişti)
    shown = client.post("/api/languages/compare", json={"kind": "all", "research_id": pid, "batch": h["items"][1]["id"]}).json()
    assert [x["rid"] for x in shown["items"]] == [ids[2]]
    # geri alma yalnızca son BATCH_KEEP işlemde; geçmiş daha uzun
    import api_languages
    for _ in range(api_languages.BATCH_KEEP):
        client.post("/api/languages/decide", json={"kind": "all", "research_id": pid, "rids": [ids[3]], "source": "code", "code": "en"})
    h = client.get("/api/languages/decide/batches", params={"research_id": pid}).json()
    assert len(h["items"]) == api_languages.BATCH_KEEP + 2 and not h["items"][-1]["undoable"] and h["items"][0]["undoable"]
    assert client.post("/api/languages/decide/undo", json={"batch": h["items"][-1]["id"]}).status_code == 404


def test_save_consensus_skips_works_without_confident_vote(client, db, fake):
    pid, ids = _research(client, db, fake)
    with db.connect() as conn:   # tek oy, eşik altında: öneri dili var ama güvenli değil → kaydedilmez
        conn.execute("UPDATE record_annotations SET data = data || '{\"confidence\": 0.2}' WHERE kind = 'lang' AND record_id = %s", (ids[2],))
        _vote(conn, ids[2], "millid", "es", 0.3, "es", None)
    d = _cmp(client, research_id=pid)
    x = next(i for i in d["items"] if i["rid"] == ids[2])
    assert x["cons"]["level"] == "none" and x["cons"]["agree"] == 0
    r = client.post("/api/languages/decide", json={"kind": "all", "research_id": pid, "rids": [ids[2]], "source": "consensus"})
    assert r.status_code == 404 and "öneri dili" in r.json()["detail"]


def test_static_ui_consensus(client):
    js = client.get("/language.js").text + client.get("/lang-decide.js").text   # 4.4.10 sonuç görünümü ortak bileşende
    for s in ("/api/languages/consensus", "Öneri dilini kaydet", "Karar geçmişi", "Güçlü uzlaşı", "dry_run: true", "Gelişmiş süzgeç",
              "Eserleri göster", "aiCheckNote()"):
        assert s in js, s
    i18n = client.get("/i18n.js").text
    for s in ("Güçlü uzlaşı", "Öneri dilini kaydet ({})", "Karar geçmişi", "Uzlaşı düzeyi"):
        assert f'"{s}"' in i18n, s
