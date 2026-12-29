"""4.4.11: l. adımında geri çekilen yayınla ilişkili yayınlar: geri çekilmeden önce yayımlananlar birlikte havuzdan
çıkarılır, sonra yayımlananlar ve tarihi karşılaştırılamayanlar kalır (eser başına; bildirimin kendisi sayılmaz)."""

from __future__ import annotations

import json
from datetime import date

import api_research
import research
from fake_source import article
from test_v2410 import _put
from test_v314 import _research


def test_date_range_and_verdict():
    assert research.date_range("2019-03-05") == (date(2019, 3, 5), date(2019, 3, 5))
    assert research.date_range("2020-02") == (date(2020, 2, 1), date(2020, 2, 29))
    assert research.date_range("2019") == (date(2019, 1, 1), date(2019, 12, 31))
    assert research.date_range("2019-02-30", 2019) == (date(2019, 1, 1), date(2019, 12, 31))   # geçersiz gün → yıl
    assert research.date_range(None, 2018) == (date(2018, 1, 1), date(2018, 12, 31))
    assert research.date_range("", None) is None
    ret = research.date_range("2021-06-15")
    assert research.retraction_related_verdict(research.date_range("2021-06-14"), ret) == "before"
    assert research.retraction_related_verdict(research.date_range("2021-07"), ret) == "after"
    assert research.retraction_related_verdict(research.date_range("2021"), ret) == "unknown"   # aynı yıl, gün yok
    assert research.retraction_related_verdict(None, ret) == "unknown"
    assert research.retraction_related_verdict(research.date_range("2019"), None) == "unknown"
    assert research.prisma_line("rel", "retracted_related")[:2] == ("removed", "retracted")


def _ids(db):
    with db.connect() as conn:
        return {int(r["doi"].rsplit(".", 1)[1]): r["id"] for r in conn.execute("SELECT id, doi FROM records")}


def test_related_removed_only_if_published_before_retraction(client, db, fake):
    # 1 geri çekilmiş makale; 2 ön baskısı (önce), 3 yeni sürüm (sonra), 4 düzeltme (aynı yıl, gün yok: belirsiz),
    # 5 geri çekme bildirimi (ilişkili yayın sayılmaz), 6 ilgisiz
    fake.reset([article(i) for i in range(1, 7)])
    pid = _research(client, db, None)
    ids = _ids(db)
    with db.connect() as conn:
        for n, pub in {1: "2020-01-10", 2: "2019-05-01", 3: "2023-01", 4: "2021", 5: "2021-06-15"}.items():
            conn.execute("UPDATE records SET meta = meta || %s::jsonb WHERE id = %s",
                         (json.dumps({"published": pub}), ids[n]))
        rows = [("retraction", 1, 5, {"date": "2021-06-15"}), ("preprint", 2, 1, {}), ("version", 1, 3, {}),
                ("correction", 1, 4, {})]
        for kind, e, l, ev in rows:
            conn.execute("""INSERT INTO relations (kind, earlier_id, later_id, status, origin, evidence)
                            VALUES (%s, %s, %s, 'confirmed', 'manual', %s)""", (kind, ids[e], ids[l], json.dumps(ev)))
    res = api_research._auto_relations(pid, group="notice")
    assert res["excluded"]["retracted"] == 1 and res["excluded"]["retracted_related"] == 1
    rr = res["retracted_related"]
    assert (rr["kept_after"], rr["unknown"]) == (1, 1)
    kept = {w["verdict"]: w for w in rr["kept"]}
    assert set(kept) == {"after", "unknown"} and kept["after"]["retracted_on"] == "2021-06-15"
    with db.connect() as conn:
        state = {r["doi"]: (r["state"], r["reason"]) for r in conn.execute(
            """SELECT x.doi, p.state, p.reason FROM research_pool p JOIN records x ON x.work_id = p.work_id
               WHERE p.project_id = %s""", (pid,))}
    assert state["10.9999/fake.1"] == ("out", "retracted")
    assert state["10.9999/fake.2"] == ("out", "retracted_related")
    for n in (3, 4, 5, 6):
        assert state[f"10.9999/fake.{n}"][0] == "in"
    # yeniden çalıştırma aynı sonucu verir (rel aşamasının otomatik kararları baştan yazılır)
    again = api_research._auto_relations(pid, group="notice")
    assert again["excluded"] == res["excluded"]
    # protokolde geri çekilmişler hariç tutulmuyorsa ilişkili yayınlar da çıkarılmaz
    _put(client, pid, "question", {"question": "?", "population": "P", "outcome": "O", "exclude_retracted": False})
    off = api_research._auto_relations(pid, group="notice")
    assert "retracted" not in off["excluded"] and "retracted_related" not in off["excluded"]
