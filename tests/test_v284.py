"""2.8.4: tarama özetinde Tekil sütunu yok; analiz tablolarında ve raporlarda kolon açıklamaları var."""

from __future__ import annotations

import io
import zipfile


def test_summary_has_no_unique_column(client):
    html = client.get("/").text
    assert '"Tekil"' not in html and "only_here" not in html


def test_analysis_tables_have_translated_column_help(client):
    import re
    js, i18n = client.get("/search-analysis.js").text, client.get("/i18n.js").text
    assert "colHelp(PRISMA_COLS)" in js and "colHelp(OVERLAP_COLS)" in js
    block = js[js.index("const PRISMA_COLS"):js.index("const colHelp")]
    pairs = re.findall(r'\["([^"]+)", "([^"]+)"\]', block)
    assert len(pairs) == 7
    for label, text in pairs:
        assert f'"{label}":' in i18n and f'"{text}":' in i18n


def test_reports_have_column_help(client, db, fake):
    from fake_source import article
    from helpers import start_multi, wait_multi
    fake.reset([article(i) for i in range(3)])
    mid = start_multi(client, prisma=True)
    wait_multi(client, mid)
    report = client.get(f"/api/multi/runs/{mid}/report").text
    assert "Kolon açıklamaları" in report and "<b>Yalnızca bu kaynakta:</b>" in report
    x = client.get(f"/api/analysis/selection/report.xlsx?m={mid}")
    z = zipfile.ZipFile(io.BytesIO(x.content))
    texts = [z.read(n).decode("utf-8") for n in z.namelist()]
    assert any("Only in this search: " in s for s in texts) and any("Only in this source: " in s for s in texts)
