"""4.2.0: yerleşik dil modeliyle (MillID, Lingua) taramada ilerleme çubuğu görünür; panel yoklamayla yeniden çizilip
düğme / ilerleme silinmez, yerleşik model seçiliyken ağır yapay zekâ öneri sayımı istenmez."""

from __future__ import annotations


def test_builtin_panel_not_redrawn_while_scanning(client):
    aj = client.get("/ai-judge.js").text
    assert "box.dataset.builtin === m.id" in aj            # aynı modelin paneli yeniden çizilmez
    assert "(!shown || builtin)" in aj and "{ draw(m); return m; }" in aj   # yerleşikte yalnızca hafif uç
    assert aj.count("Görev başlatılıyor…") == 1
    js = client.get("/language.js").text
    assert "Görev başlatılıyor…" in js
    assert '"Görev başlatılıyor…"' in client.get("/i18n.js").text
