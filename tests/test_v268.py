"""2.6.8: PRISMA kuralları — taramadan önce çıkarılanlar kalem kalem (mükerrer, geri çekilmiş, dil, ön baskı, tarih,
çalışma / yayın türü), Tarama = konu taraması + başlık-özet."""

from __future__ import annotations

import research
from fake_source import article
from helpers import complete_topic, run_search, pass_filter


def _put(client, pid, step, data, complete=True):
    return client.put(f"/api/research/{pid}/steps/{step}", json={"data": data, "complete": complete})


def test_prisma_removed_before_screening_itemized(client, db, fake):
    fake.reset([article(i, year=2020) for i in range(1, 6)] + [article(9, year=2001)])
    run_search(client)
    with db.connect() as conn:
        sid = conn.execute("SELECT id FROM searches ORDER BY id DESC LIMIT 1").fetchone()["id"]
    pid = client.post("/api/research", json={"name": "PRISMA"}).json()["id"]
    _put(client, pid, "type", {"kind": "review", "design": "systematic"})
    _put(client, pid, "topic", {"topic": "t", "title": "t"})
    _put(client, pid, "question", {"question": "?", "population": "P", "outcome": "O", "year_from": 2015, "year_to": 2025})
    _put(client, pid, "sources", {"types": ["existing"]})
    _put(client, pid, "search", {"sources": [{"kind": "search", "id": sid}]})
    _put(client, pid, "merge", {"roles": {}})
    with db.connect() as conn:
        rids = [r["record_id"] for r in conn.execute("""SELECT rr.record_id FROM research_records rr JOIN records x ON x.id = rr.record_id
                                                         WHERE rr.project_id = %s AND x.year = 2020 ORDER BY 1""", (pid,))]
        conn.execute("UPDATE records SET retracted = true WHERE id = %s", (rids[0],))
        conn.execute("""INSERT INTO record_annotations (record_id, kind, value, label, data, origin)
                        VALUES (%s, 'lang_excluded', 'de', 'ft_source', '{}', 'rule')""", (rids[1],))
    # 4.1.2: geri çekilmiş yayın h. ön elemede (aşama auto), desteklenmeyen dil m. Dil tespitinde dışlanır
    pass_filter(client, pid)
    complete_topic(client, pid, "sepsis")
    p = client.get(f"/api/research/{pid}/prisma").json()["prisma"]
    assert p["removed_before"] == {"retracted": 1, "language": 1, "date": 1} and p["removed_total"] == 3
    assert p["records_screened"] == 3 and p["screening_excluded"] == p["topic_excluded"] + p["screen_excluded"]
    keys = [s[0] for s in research.PRISMA_STAGES]
    assert keys == ["identification", "screening", "eligibility", "included"]
    assert any("Dil" in x for x in research.PRISMA_STAGES[0][3]) and research.PRISMA_STAGES[1][3][0].startswith("n.")
