"""2.8.0: literatür taraması sayım sonuçları kaynak kutularında (ayrıntı açılır pencerede), Raporlama bölümü kaldırıldı
(PRISMA kaydı her taramada); ön işlemde İptal düğmesi iş bitene kadar pasif."""

from __future__ import annotations


def test_multi_count_boxes_and_no_report_section(client):
    html = client.get("/").text
    assert "function paintDetail" in html and "msrc-detail" in html   # 2.8.5: sayılar kaynak kutusunda
    assert 'id="mprisma"' not in html and 'id="mprospero"' not in html and "Raporlama" not in html
    assert "prisma: !research" in html


def test_multi_run_keeps_prisma_by_default(client, fake):
    from fake_source import article
    from helpers import start_multi, wait_multi
    fake.reset([article(1)])
    mid = start_multi(client)
    r = wait_multi(client, mid)
    assert r["state"] == "done" and r["params"].get("prisma") is True
