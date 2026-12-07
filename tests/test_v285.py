"""2.8.5: sonuç sayıları sorgu kartındaki kaynak kutularında; hata veren kaynak tek başına yeniden sayılır."""

from __future__ import annotations


def test_counts_are_in_source_boxes(client):
    html = client.get("/").text
    for gone in ('id="countBox"', 'id="countRows"', 'id="recountBtn"', "Kaynaklara göre sonuçlar"):
        assert gone not in html
    form = html[html.index('<form id="mform"'):html.index("</form>")]
    assert form.index('id="msrc"') < form.index('id="countBtn"') < form.index('id="runBtn"')   # iki düğme yan yana, formda
    assert 'id="runBtn" disabled' in form
    assert "countOne(id)" in html and "seq !== countSeq" in html


def test_count_of_single_source(client, fake):
    """Yeniden say bağlantısı yalnızca o kaynağı ister; kaynağa özel sorgu da gider."""
    from fake_source import article
    fake.reset([article(i) for i in range(4)])
    r = client.post("/api/multi/count", json={"keywords": "sepsis", "criteria": {"field": "title_abstract", "exclude_retracted": False},
                                              "sources": [{"id": "fake", "keywords": "septic"}]})
    assert r.status_code == 200, r.text
    rows = r.json()["sources"]
    assert [x["id"] for x in rows] == ["fake"] and rows[0]["total"] == 4 and rows[0]["keywords"] == "septic"


def test_new_texts_are_translated(client):
    i18n = client.get("/i18n.js").text
    for key in ("{} sonuç", "Say", "sayılmadı", "sorgu değişti", "Önce sonuç sayılarını alın.", "Kaydedilecek sonuç yok."):
        assert f'"{key}":' in i18n
