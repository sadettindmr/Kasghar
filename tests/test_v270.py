"""2.7.0: PRISMA kaynak tablosu — kaynak başına aranan terim, arama zamanı, sonuç, veritabanına yazılan, mükerrer elenen
ve mükerrer elemesinden sonra kalan (eser ilk bulunduğu kaynağa; toplam = tekil eser); tarama özeti, PRISMA raporu,
Arama analizi ve Excel raporu."""

from __future__ import annotations

import io
import zipfile

import pytest


@pytest.fixture
def fake2():
    from fake_source import FakeSource
    from sources import SOURCES

    class Fake2(FakeSource):
        id, name, abbr = "fake2", "Sahte kaynak 2", "F2"
        items: list[dict] = []
    src = Fake2()
    SOURCES[src.id] = src
    yield src
    SOURCES.pop(src.id, None)


def _run(client, fake, fake2):
    from fake_source import article
    from helpers import start_multi, wait_multi
    fake.reset([article(1), article(2), article(3)])
    fake2.reset([article(2), article(3), article(4)])   # 2 ve 3 ortak (aynı DOI → aynı eser)
    mid = start_multi(client, sources=[{"id": "fake"}, {"id": "fake2"}], prisma=True)
    r = wait_multi(client, mid)
    assert r["state"] == "done", r
    return mid, r


def test_multi_summary_has_prisma_source_table(client, db, fake, fake2):
    mid, r = _run(client, fake, fake2)
    pt = r["summary"]["prisma_table"]
    rows = {x["id"]: x for x in pt["rows"]}
    assert [x["id"] for x in pt["rows"]] == ["fake", "fake2"]
    assert (rows["fake"]["saved"], rows["fake"]["kept"], rows["fake"]["duplicates"], rows["fake"]["only_here"]) == (3, 3, 0, 1)
    assert (rows["fake2"]["saved"], rows["fake2"]["kept"], rows["fake2"]["duplicates"], rows["fake2"]["only_here"]) == (3, 1, 2, 1)
    assert rows["fake"]["keywords"] == "sepsis" and rows["fake"]["started"] and rows["fake"]["results"] == 3
    p = r["summary"]["prisma"]
    assert pt["total"]["kept"] == p["unique_works"] == 4 and pt["total"]["duplicates"] == p["duplicates_removed"] == 2
    html = client.get(f"/api/multi/runs/{mid}/report").text
    assert "Kaynaklara göre arama ve mükerrer eleme" in html and "Mükerrer elemesinden sonra kalan" in html


def test_report_builds_table_for_older_runs(client, db, fake, fake2):
    mid, r = _run(client, fake, fake2)
    with db.connect() as conn:   # 2.7.0 öncesi özet: tablo yok → rapor anlık hesaplar
        conn.execute("UPDATE multi_searches SET summary = summary - 'prisma_table' WHERE id = %s", (mid,))
    html = client.get(f"/api/multi/runs/{mid}/report").text
    assert "Kaynaklara göre arama ve mükerrer eleme" in html


def test_analysis_and_excel_have_prisma_source_table(client, db, fake, fake2):
    mid, _ = _run(client, fake, fake2)
    a = client.get(f"/api/analysis/selection?m={mid}").json()
    pt = a["prisma_table"]
    assert [x["id"] for x in pt["rows"]] == ["fake", "fake2"] and pt["total"]["kept"] == a["prisma"]["unique"] == 4
    assert pt["total"]["saved"] == a["prisma"]["identified"]
    x = client.get(f"/api/analysis/selection/report.xlsx?m={mid}")
    names = zipfile.ZipFile(io.BytesIO(x.content)).read("xl/workbook.xml").decode()
    assert "PRISMA_Sources" in names
