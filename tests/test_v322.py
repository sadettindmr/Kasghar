"""3.2.2: yedekleme arka plan işi: yedekler sunucuda listelenir, bağlantıyla indirilir; geri yükleme tek yüklemeyle
(gövde olarak) ve arka planda; veritabanında veri varsa önce güvenlik yedeği; aynı anda tek yedekleme / geri yükleme."""

from __future__ import annotations

import api_admin
from fake_source import article
from helpers import run_search, wait_for


def _wait(client, task_id):
    return wait_for(lambda: (s := client.get(f"/api/scans/{task_id}").json())["state"] != "running" and s, timeout=120)


def _counts(db):
    with db.connect() as conn:
        return (conn.execute("SELECT count(*) AS n FROM records").fetchone()["n"],
                conn.execute("SELECT count(*) AS n FROM works").fetchone()["n"])


def test_backup_task_list_download_upload_restore(client, db, fake, tmp_path, monkeypatch):
    monkeypatch.setattr(api_admin, "BACKUP_DIR", tmp_path / "backups")
    fake.reset([article(i) for i in range(1, 6)])
    run_search(client)
    before = _counts(db)
    r = client.post("/api/backups/start", json={"include_fulltext": True, "include_settings": False})
    assert r.status_code == 200, r.text
    done = _wait(client, r.json()["task"]["id"])
    assert done["state"] == "done" and done["result"]["records"] == 5 and done["total"] > 0
    items = client.get("/api/backups").json()["items"]
    b = next(x for x in items if x["name"] == done["result"]["name"])
    assert b["source"] == "server" and b["records"] == 5 and b["version"] and not b["error"]
    # tarayıcının kendi indirmesi: dosyanın kendisi
    dl = client.get(f"/api/backups/{b['name']}/download")
    assert dl.status_code == 200 and dl.content[:2] == b"PK" and len(dl.content) == b["size"]
    assert client.get("/api/backups/..%2Fsecret.zip/download").status_code in (404, 422)
    # veriyi değiştir, yedeği "başka bilgisayardan" yükle ve geri yükle
    with db.connect() as conn:
        conn.execute("DELETE FROM records WHERE doi = '10.9999/fake.3'")
    up = client.put("/api/backups/upload", params={"name": "benim yedeğim.zip"}, content=dl.content,
                    headers={"Content-Type": "application/zip"})
    assert up.status_code == 200, up.text
    assert up.json()["name"].startswith("yuklenen_") and up.json()["records"] == 5
    r = client.post("/api/backups/restore", json={"name": up.json()["name"], "source": "server"})
    assert r.status_code == 200, r.text
    done = _wait(client, r.json()["task"]["id"])
    assert done["state"] == "done", done
    assert done["result"]["safety_backup"]                                   # veritabanında veri vardı
    assert _counts(db) == before
    names = [x["name"] for x in client.get("/api/backups").json()["items"]]
    assert any(n.startswith("kasghar-guvenlik-yedegi_") for n in names)
    # silme
    assert client.delete(f"/api/backups/{b['name']}").status_code == 200
    assert b["name"] not in [x["name"] for x in client.get("/api/backups").json()["items"]]


def test_upload_rejects_non_backup_and_prunes(client, db, tmp_path, monkeypatch):
    monkeypatch.setattr(api_admin, "BACKUP_DIR", tmp_path / "backups")
    r = client.put("/api/backups/upload", params={"name": "x.zip"}, content=b"not a zip")
    assert r.status_code == 400
    assert not list((tmp_path / "backups").glob("*.zip"))
    import os
    import time
    d = tmp_path / "backups"
    for i in range(5):                                                      # en yeni 3 yedek kalır
        p = d / f"kasghar-yedek_2026010{i}-000000.zip"
        p.write_bytes(b"x")
        os.utime(p, (time.time() + i, time.time() + i))
    api_admin._prune("kasghar-yedek_")
    assert sorted(p.name for p in d.glob("kasghar-yedek_*")) == [f"kasghar-yedek_2026010{i}-000000.zip" for i in (2, 3, 4)]


def test_restore_skips_safety_backup_on_empty_database(client, db, fake, tmp_path, monkeypatch):
    monkeypatch.setattr(api_admin, "BACKUP_DIR", tmp_path / "backups")
    fake.reset([article(1), article(2)])
    run_search(client)
    done = _wait(client, client.post("/api/backups/start", json={}).json()["task"]["id"])
    name = done["result"]["name"]
    with db.connect() as conn:                                              # "yeni kurulum": veri yok
        conn.execute("DELETE FROM records")
    done = _wait(client, client.post("/api/backups/restore", json={"name": name}).json()["task"]["id"])
    assert done["state"] == "done" and done["result"]["safety_backup"] is None
    assert _counts(db)[0] == 2
