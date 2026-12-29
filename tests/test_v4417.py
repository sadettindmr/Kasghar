"""4.4.17: g. birleştirmenin geri alma geçmişi. Her tamamlanış bir sürüm (roller, sayılar, araştırmanın eserleri);
eski sürüme dönmek f. kümelerini, g. rollerini ve eserleri geri getirir. Eser çıkarsa sonraki adımlar güncellenmeli
olur; yalnızca eklenirse geçerli kalır (yeni eserler "Yeni eserleri işle" ile). Kararlar silinmez."""
from __future__ import annotations

from fake_source import article
from helpers import run_search
from test_v246 import _to_screening


def _put(client, pid, step, data, complete=True):
    return client.put(f"/api/research/{pid}/steps/{step}", json={"data": data, "complete": complete})


def _states(client, pid):
    return {s["key"]: s["state"] for s in client.get(f"/api/research/{pid}").json()["steps"]}


def _works(db, pid):
    with db.connect() as conn:
        return conn.execute("SELECT count(*) AS n FROM research_records WHERE project_id = %s", (pid,)).fetchone()["n"]


def test_merge_versions_and_restore(client, db, fake):
    pid = _to_screening(client, db, fake, n=4)
    with db.connect() as conn:
        sid1 = conn.execute("SELECT min(id) AS id FROM searches").fetchone()["id"]
    vs = client.get(f"/api/research/{pid}/merge/versions").json()
    assert [(v["version"], v["action"], v["works"], v["current"]) for v in vs["items"]] == [(1, "merge", 5, True)]
    # aynı sonuçla yeniden tamamlamak yeni sürüm açmaz
    # ikinci arama: 3 yeni eser; eklenince yalnızca g. güncellenmeli
    fake.reset([article(i, year=2021) for i in (10, 11, 12)])
    run_search(client)
    with db.connect() as conn:
        sid2 = conn.execute("SELECT max(id) AS id FROM searches").fetchone()["id"]
    k1, k2 = f"search:{sid1}", f"search:{sid2}"
    _put(client, pid, "search", {"sources": [{"kind": "search", "id": sid1}, {"kind": "search", "id": sid2}]})
    assert _put(client, pid, "merge", {"roles": {}}).status_code == 200
    assert _works(db, pid) == 8
    vs = client.get(f"/api/research/{pid}/merge/versions").json()["items"]
    assert [(v["version"], v["works"], v["current"]) for v in vs] == [(2, 8, True), (1, 5, False)]
    assert set(vs[0]["roles"]) == {k1, k2}
    # 1. sürüme dön: 3 eser çıkar → sonraki tamamlanmış adımlar güncellenmeli
    pv = client.get(f"/api/research/{pid}/merge/versions/1").json()
    assert (pv["added"], pv["removed"], pv["missing"]) == (0, 3, 0) and "filter" in pv["stale"] and "edit" in pv["stale"]
    assert client.post(f"/api/research/{pid}/merge/versions/1/restore", json={"confirm": 0}).status_code == 409
    r = client.post(f"/api/research/{pid}/merge/versions/1/restore", json={"confirm": 3})
    assert r.status_code == 200, r.text
    assert r.json()["restore"]["removed"] == 3 and r.json()["restore"]["new_version"] == 3
    assert _works(db, pid) == 5
    st = _states(client, pid)
    assert st["merge"] == "done" and st["search"] == "done" and st["filter"] == "stale"
    d = client.get(f"/api/research/{pid}").json()
    f = next(s for s in d["steps"] if s["key"] == "search")
    assert f["data"]["sources"] == [{"kind": "search", "id": sid1}]
    g = next(s for s in d["steps"] if s["key"] == "merge")
    assert set(g["data"]["roles"]) == {k1} and g["data"]["restored_from"] == 1
    vs = client.get(f"/api/research/{pid}/merge/versions").json()["items"]
    assert [(v["version"], v["action"], v["restored_from"], v["current"]) for v in vs][:2] == [(3, "restore", 1, True), (2, "merge", None, False)]
    # 2. sürüme dön: yalnızca eklenir → güncellenmeli adım yok
    pv = client.get(f"/api/research/{pid}/merge/versions/2").json()
    assert (pv["added"], pv["removed"], pv["stale"]) == (3, 0, [])
    r = client.post(f"/api/research/{pid}/merge/versions/2/restore", json={"confirm": 0})
    assert r.status_code == 200 and r.json()["stale"] == []
    assert _works(db, pid) == 8
    with db.connect() as conn:
        assert conn.execute("SELECT count(*) AS n FROM research_events WHERE project_id = %s AND action = 'merge_restore'",
                            (pid,)).fetchone()["n"] == 2
    assert client.get(f"/api/research/{pid}/merge/versions/99").status_code == 404


def test_seed_keeps_merge_done_before_history(client, db, fake):
    pid = _to_screening(client, db, fake, n=3)
    with db.connect() as conn:   # 4.4.17'den önce birleştirilmiş araştırma gibi: sürüm yok
        conn.execute("DELETE FROM research_merge_versions WHERE project_id = %s", (pid,))
        sid = conn.execute("SELECT min(id) AS id FROM searches").fetchone()["id"]
    fake.reset([article(20, year=2021)])
    run_search(client)
    with db.connect() as conn:
        sid2 = conn.execute("SELECT max(id) AS id FROM searches").fetchone()["id"]
    _put(client, pid, "search", {"sources": [{"kind": "search", "id": sid}, {"kind": "search", "id": sid2}]})
    assert _put(client, pid, "merge", {"roles": {}}).status_code == 200
    vs = client.get(f"/api/research/{pid}/merge/versions").json()["items"]
    assert [(v["version"], v["action"], v["works"]) for v in vs] == [(2, "merge", 5), (1, "initial", 4)]
