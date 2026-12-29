"""4.2.1: Dil tespiti sayfası sekmeli — Tarama ve sonuç sekmeleri (taranan, dahil edilen, dışlanan eserler; süzgeç, toplu
ve satırda tek tek geçerli dil kararı; satır kararıyla eser sekmeler arasında yer değiştirir)."""

from __future__ import annotations

import pytest

from test_v4111 import _providers, _research, _vote


@pytest.fixture(autouse=True)
def _clean_votes(db):
    """Araç sonuçları ve toplu işlemler sonraki testlerin hesabına karışmasın."""
    yield
    with db.connect() as conn:
        conn.execute("DELETE FROM lang_votes")
        conn.execute("DELETE FROM app_state WHERE key = 'lang_batches' OR key LIKE 'lang_batch:%%'")


def _tab(client, set_, **kw):
    r = client.post("/api/languages/compare", json={"kind": "all", "set": set_, **kw})
    assert r.status_code == 200, r.text
    return r.json()


def test_result_tabs_in_research_and_row_decision_moves_work(client, db, fake):
    pid, ids = _research(client, db, fake)
    a, = _providers(client, "m1")
    client.put("/api/ai/routing", json={"default": a, "tasks": {"lang": a}, "upper": {}, "second": {}})
    with db.connect() as conn:   # 3. ve 4. eser taranmış (yapay zekâ / MillID); 1. yalnızca fastText
        _vote(conn, ids[2], "ai:m1", "es", 0.9, "es", None)
        _vote(conn, ids[3], "millid", "en", 0.95, "en", None)
    tabs = client.post("/api/languages/tabs", json={"research_id": pid}).json()
    assert tabs == {"scanned": 2, "included": 2, "excluded": 0}
    sc = _tab(client, "scanned", research_id=pid)
    assert [x["rid"] for x in sc["items"]] == [ids[2], ids[3]] and {x["pool_state"] for x in sc["items"]} == {"in"}
    assert sc["supported"] == ["en"]
    # satırda tek eser: İspanyolca → havuzdan çıkar, Dışlananlar'a geçer
    r = client.post("/api/languages/decide", json={"kind": "all", "research_id": pid, "rids": [ids[2]], "source": "code", "code": "es"}).json()
    assert r["excluded"] == 1
    assert client.post("/api/languages/tabs", json={"research_id": pid}).json() == {"scanned": 2, "included": 1, "excluded": 1}
    ex = _tab(client, "excluded", research_id=pid)
    assert [(x["rid"], x["pool_state"], x["language"]) for x in ex["items"]] == [(ids[2], "out", "es")]
    # süzgeç sekmeyle birlikte: dışlananlarda Model 1 = es
    flt = {"conditions": [{"type": "lang", "detector": "ai:m1", "op": "eq", "lang": "es"}]}
    assert _tab(client, "excluded", research_id=pid, filter=flt)["total"] == 1
    assert _tab(client, "included", research_id=pid, filter=flt)["total"] == 0
    # toplu: sekme + süzgece uyan tümü İngilizce → havuza döner, Dahil edilenler'e geçer
    r = client.post("/api/languages/decide", json={"kind": "all", "set": "excluded", "research_id": pid, "filter": flt,
                                                   "all": True, "source": "code", "code": "en"}).json()
    assert (r["works"], r["included"]) == (1, 1)
    assert client.post("/api/languages/tabs", json={"research_id": pid}).json() == {"scanned": 2, "included": 2, "excluded": 0}
    assert client.post("/api/languages/compare", json={"kind": "all", "set": "nope"}).status_code == 422


def test_result_tabs_in_library(client, db, fake):
    _, ids = _research(client, db, fake)
    with db.connect() as conn:
        _vote(conn, ids[2], "lingua", "fr", 0.8, "fr", None)
        _vote(conn, ids[3], "lingua", "en", 0.9, "en", None)
    before = client.post("/api/languages/tabs", json={}).json()
    assert before["scanned"] == 2
    # kütüphanede dışlanan: geçerli dili desteklenmeyen
    client.post("/api/languages/decide", json={"kind": "all", "rids": [ids[2]], "source": "lingua"})
    assert ids[2] in [x["rid"] for x in _tab(client, "excluded")["items"]]
    after = client.post("/api/languages/tabs", json={}).json()
    assert after["excluded"] == before["excluded"] + 1 and after["included"] == before["included"] - 1
    assert all(x["pool_state"] is None for x in _tab(client, "scanned")["items"])


def test_static_ui_tabs(client):
    js = client.get("/language.js").text
    assert "/api/languages/tabs" in js and "Taranan eserler" in js and "Dahil edilenler" in js and "Dışlananlar" in js
    assert "langDecide(" in js and "set: setOf()" in js and "ai_provider" not in js
    assert "function rowActions" in client.get("/lang-decide.js").text
    aj = client.get("/ai-judge.js").text
    assert "opts.resultsHint" in aj and "onModel" not in aj
