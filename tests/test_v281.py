"""2.8.1: Admin > Veri > Arama geçmişi literatür taramasına göre gruplu (multi_id, enrich_job); Admin tek sol menü."""

from __future__ import annotations


def test_list_searches_reports_multi_and_enrich(client, db, fake):
    from fake_source import article
    from helpers import run_search, start_multi, wait_multi
    fake.reset([article(1), article(2)])
    mid = start_multi(client)
    assert wait_multi(client, mid)["state"] == "done"
    fake.reset([article(3)])
    run_search(client)
    with db.connect() as conn:
        sid = db.create_search(conn, "fake", "Eksik metadata tamamlama", None, None, None, {"enrich_job": "j1"})
        conn.commit()
    rows = {r["id"]: r for r in client.get("/api/searches").json()}
    multi = [r for r in rows.values() if r["multi_id"] == mid]
    assert len(multi) == 1 and multi[0]["multi_keywords"] == "sepsis" and multi[0]["multi_state"] == "done"
    assert rows[sid]["enrich_job"] == "j1" and rows[sid]["multi_id"] is None
    assert any(r["multi_id"] is None and r["enrich_job"] is None for r in rows.values())


def test_admin_single_side_menu(client):
    html = client.get("/admin").text
    assert "function adminNav" in html and 'id="tabs"' not in html and "addTab(" not in html
    assert '{ id: "logs", name: "Günlük", href: "/logs" }' in html and "search-group" in html
    logs = client.get("/logs").text
    assert 'aria-label="Admin bölümleri"' not in logs and 'href="/admin">Admin</a>' in logs
