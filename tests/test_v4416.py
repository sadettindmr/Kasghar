"""4.4.16: bağlı aramaların araştırmadan güncellenmesi. Yeniden indirme aynı arama kaydına yazar (kayıt silinmez);
yalnızca g. Birleştirme güncellenmeli olur, yeniden tamamlanınca yeni eserler eklenir ve "Yeni eserleri işle" ile
geride kaldıkları adımlardan geçer; sonraki adımların durumu ve kararları korunur."""
from __future__ import annotations

from fake_source import article
from helpers import start_multi, wait_for, wait_multi
from test_v246 import _to_screening


def _states(client, pid):
    return {s["key"]: s["state"] for s in client.get(f"/api/research/{pid}").json()["steps"]}


def _search_id(db):
    with db.connect() as conn:
        return conn.execute("SELECT min(id) AS id FROM searches").fetchone()["id"]


def test_refresh_linked_search_keeps_later_steps(client, db, fake):
    pid = _to_screening(client, db, fake, n=4)
    sid = _search_id(db)
    key = f"search:{sid}"
    st = client.get(f"/api/research/{pid}/refresh").json()
    assert st["merge_state"] == "done"
    [it] = st["items"]
    assert it["key"] == key and it["refreshable"] and it["sources"][0]["id"] == "fake" and it["refreshed_at"] is None
    assert client.post(f"/api/research/{pid}/refresh", json={"keys": ["search:999999"]}).status_code == 422
    with db.connect() as conn:
        n_searches = conn.execute("SELECT count(*) AS n FROM searches").fetchone()["n"]
    # kaynakta artık eski 1–2 yok, iki yeni eser var: eskiler silinmez, yeniler aynı aramaya eklenir
    fake.reset([article(i, year=2020) for i in (3, 4, 20, 21)])
    r = client.post(f"/api/research/{pid}/refresh", json={"keys": [key]})
    assert r.status_code == 200, r.text
    assert r.json()["refresh"]["started"] == 1 and r.json()["refresh"]["items"][0]["status"] == "started"
    jid = r.json()["refresh"]["items"][0]["job"]
    assert wait_for(lambda: client.get(f"/api/jobs/{jid}").json()["state"] != "running") is True
    with db.connect() as conn:
        assert conn.execute("SELECT count(*) AS n FROM searches").fetchone()["n"] == n_searches   # yeni arama kaydı yok
        assert conn.execute("SELECT count(*) AS n FROM search_records WHERE search_id = %s", (sid,)).fetchone()["n"] == 7
    st = _states(client, pid)
    assert st["merge"] == "stale" and st["search"] == "done" and st["filter"] == "done" and st["edit"] == "done"
    r = client.put(f"/api/research/{pid}/steps/merge", json={"data": {"roles": {}}, "complete": True})
    assert r.status_code == 200, r.text
    assert r.json()["stale"] == [] and r.json()["current"] == "ta_screen"
    assert client.get(f"/api/research/{pid}/catchup").json()["new"] == 2
    it = client.get(f"/api/research/{pid}/refresh").json()["items"][0]
    assert it["refreshed_at"]
    with db.connect() as conn:
        ev = conn.execute("SELECT data FROM research_events WHERE project_id = %s AND action = 'refresh'", (pid,)).fetchone()
    assert ev["data"]["items"][0]["key"] == key


def test_refresh_skips_import_and_queues_multi(client, db, fake):
    fake.reset([article(i, year=2020) for i in range(1, 4)])
    mid = start_multi(client)
    wait_multi(client, mid)
    pid = client.post("/api/research", json={"name": "Yenile"}).json()["id"]
    put = lambda step, data: client.put(f"/api/research/{pid}/steps/{step}", json={"data": data, "complete": True})  # noqa: E731
    put("type", {"kind": "review", "design": "systematic"})
    put("topic", {"topic": "t", "title": "t"})
    put("question", {"question": "?", "population": "P", "outcome": "O", "year_from": 2015, "year_to": 2025})
    put("sources", {"types": ["existing", "collection"]})
    cid = client.post("/api/collections", json={"name": "Küme"}).json()["id"]
    assert put("search", {"sources": [{"kind": "multi", "id": mid}, {"kind": "collection", "id": cid}]}).status_code == 200
    items = {x["kind"]: x for x in client.get(f"/api/research/{pid}/refresh").json()["items"]}
    assert items["multi"]["refreshable"] and not items["collection"]["refreshable"] and items["collection"]["why"]
    fake.reset([article(i, year=2020) for i in range(1, 6)])
    r = client.post(f"/api/research/{pid}/refresh", json={"keys": [f"multi:{mid}", f"collection:{cid}"]}).json()
    by = {x["key"]: x for x in r["refresh"]["items"]}
    assert by[f"multi:{mid}"]["status"] == "started" and by[f"collection:{cid}"]["status"] == "skipped"
    run = wait_multi(client, mid)
    assert run["state"] == "done"
    with db.connect() as conn:
        sids = [int(v) for v in conn.execute("SELECT search_ids FROM multi_searches WHERE id = %s", (mid,)).fetchone()["search_ids"].values()]
        assert conn.execute("SELECT count(*) AS n FROM search_records WHERE search_id = ANY(%s)", (sids,)).fetchone()["n"] == 5
    assert client.get(f"/api/research/{pid}/refresh").json()["items"][0]["refreshed_at"]
