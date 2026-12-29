"""4.4.32: Admin menüsü üç başlıkta (Ayarlar, Veri, Bakım); eski adresler yeni bölümlere yönlenir; konum satırı;
fabrika ayarları ayrı ve kırmızı; menü ve yol metinleri EN sözlüğünde."""

from __future__ import annotations

import re


def test_admin_menu_groups_and_legacy_hashes(client):
    html = client.get("/admin").text
    groups = re.findall(r'\{ id: "(\w+)", name: "([^"]+)", icon: "\w+", items:', html)
    assert groups == [("settings", "Ayarlar"), ("data", "Veri"), ("maintenance", "Bakım")]
    # tek bölümlü başlık yok; günlük ve fabrika ayarları Bakım'ın içinde, sonuncusu ayrık
    assert 'id: "searches", name: "Aramalar"' not in html and 'id: "backup", name: "Yedekleme"' not in html
    assert '{ id: "logs", name: "Günlük", href: "/logs" }' in html and "danger: true" in html and "adm-sep" in html
    # eski adresler: #searches, #backup, #fulltext (artık Ayarlar > Tam metin deposu)
    assert 'head === "searches") { head = "data"; sub = "history"' in html
    assert 'head === "backup") { head = "data"; sub = "backup"' in html
    assert 'sections.push({ id: "fulltext", name: "Tam metin deposu"' in html
    assert "adm-crumb" in html


def test_admin_menu_texts_translated(client):
    i18n = client.get("/i18n.js").text
    for key in ("Veri", "Tam metin denetimi", "Admin bölümleri", "Arama geçmişi ve silme (Admin > Veri > Arama geçmişi)"):
        assert f'"{key}":' in i18n
    assert "Admin > Aramalar" not in i18n and "Yedekleme > Geri yükle" not in i18n
    assert 'href: "/admin#data/history"' in client.get("/records.js").text
