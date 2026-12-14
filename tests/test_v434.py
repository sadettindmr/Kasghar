"""4.3.4 (v4 Faz 7, artımlı işleme): sonradan eklenen aramanın eserleri araştırma baştan çalışmadan yalnızca geride
kaldıkları hazırlık adımlarından geçer (önizleme + tek onay); eserlerin geçtiği adım research_pool.step_done."""
from __future__ import annotations

from fake_source import article
from helpers import build_topic_index, run_search
from test_v246 import _to_screening


def _put(client, pid, step, data, complete=True):
    return client.put(f"/api/research/{pid}/steps/{step}", json={"data": data, "complete": complete})


def _states(client, pid):
    return {s["key"]: s["state"] for s in client.get(f"/api/research/{pid}").json()["steps"]}


def _step_done(db, pid):
    with db.connect() as conn:
        return {r["step_done"]: r["n"] for r in conn.execute(
            "SELECT step_done, count(*) AS n FROM research_pool WHERE project_id = %s AND state = 'in' GROUP BY 1", (pid,))}


def test_added_search_goes_only_through_steps_behind(client, db, fake):
    pid = _to_screening(client, db, fake, n=4)
    assert _step_done(db, pid) == {"edit": 4}                         # her adım tamamlanınca eserler ilerledi
    assert client.get(f"/api/research/{pid}/catchup").json() == {"available": True, "new": 0, "last": "edit"}
    with db.connect() as conn:
        sid1 = conn.execute("SELECT id FROM searches ORDER BY id").fetchone()["id"]
    # yeni arama: 3 uygun eser, 1 yıl dışı (h.), 1 konu dışı (j.)
    fake.reset([article(i, year=2021) for i in (10, 11, 12)] + [article(98, year=2001)]
               + [article(13, title="Cardiology trial of statins", abstract="Statins and lipids.")])
    run_search(client)
    with db.connect() as conn:
        sid2 = conn.execute("SELECT max(id) AS id FROM searches").fetchone()["id"]
    r = _put(client, pid, "search", {"sources": [{"kind": "search", "id": sid1}, {"kind": "search", "id": sid2}]})
    assert r.status_code == 200, r.text
    assert r.json()["stale"] == ["merge"]                              # yalnızca birleştirme yenilenmeli
    st = _states(client, pid)
    assert st["merge"] == "stale" and st["filter"] == "done" and st["edit"] == "done"
    r = _put(client, pid, "merge", {"roles": {}})
    assert r.status_code == 200, r.text
    assert r.json()["stale"] == [] and r.json()["current"] == "ta_screen"
    assert _step_done(db, pid) == {"edit": 4, None: 5}
    assert client.get(f"/api/research/{pid}/catchup").json()["new"] == 5
    # dizin yeni eserler için eksik: önizleme uygulamayı engeller
    pv = client.post(f"/api/research/{pid}/catchup/preview").json()
    assert pv["blocked"] and pv["blocked"][0]["step"] == "topic_screen"
    assert client.post(f"/api/research/{pid}/catchup", json={"confirm": 5}).status_code == 409
    build_topic_index(client, pid)
    pv = client.post(f"/api/research/{pid}/catchup/preview").json()
    assert not pv["blocked"] and pv["new"] == 5 and pv["excluded"] == 2 and pv["kept"] == 3
    by = {s["step"]: s for s in pv["steps"]}
    assert by["filter"]["excluded"] == 1 and by["filter"]["before"] == 5 and by["filter"]["after"] == 4
    assert by["topic_screen"]["excluded"] == 1 and by["topic_screen"]["after"] == 3
    assert by["topic_ai"]["note"] and not by["dedup"]["auto"] and by["dedup"]["note"]
    assert "writes" not in pv and "works" not in pv
    assert client.post(f"/api/research/{pid}/catchup", json={"confirm": 4}).status_code == 409   # sayı onaydakiyle aynı olmalı
    r = client.post(f"/api/research/{pid}/catchup", json={"confirm": 5})
    assert r.status_code == 200, r.text
    assert r.json()["catchup"]["kept"] == 3 and r.json()["catchup"]["removed"] == 2
    assert _step_done(db, pid) == {"edit": 7}
    assert client.get(f"/api/research/{pid}/catchup").json()["new"] == 0
    items = client.get(f"/api/research/{pid}/screen/ta/items", params={"filter": "undecided", "page_size": 50}).json()
    assert items["total"] == 7
    with db.connect() as conn:
        ev = conn.execute("SELECT data FROM research_events WHERE project_id = %s AND action = 'catchup'", (pid,)).fetchone()
    assert ev["data"]["new"] == 5
    # yeniden başlatma: o adımdan sonrakileri geçmiş eserler önceki adıma döner
    assert client.post(f"/api/research/{pid}/restart", json={"step": "topic_screen"}).status_code == 200
    assert set(_step_done(db, pid)) == {"enrich_light"}


def test_removed_search_makes_later_steps_stale(client, db, fake):
    pid = _to_screening(client, db, fake, n=3)
    fake.reset([article(30, year=2021)])
    run_search(client)
    with db.connect() as conn:
        sid2 = conn.execute("SELECT max(id) AS id FROM searches").fetchone()["id"]
    r = _put(client, pid, "search", {"sources": [{"kind": "search", "id": sid2}]})   # eski arama çıkarıldı
    assert r.status_code == 200, r.text
    assert "filter" in r.json()["stale"] and "edit" in r.json()["stale"]


def test_ui_wiring(client):
    js = client.get("/research.js").text
    assert "/catchup/preview" in js and "Yeni eserleri işle" in js
