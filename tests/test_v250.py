"""2.5.0: araştırma ekranında kayıt ayrıntısı (Kütüphane'nin gömülü görünümü: yan bölme / pencere)."""

from __future__ import annotations


def test_library_embed_view_and_research_record_pane(client):
    page = client.get("/library", params={"record": 1, "embed": 1})
    assert page.status_code == 200 and 'classList.add("embed")' in page.text
    rec = client.get("/records.js").text
    assert "const EMBED" in rec and "if (EMBED) return;" in rec          # gömülü görünümde liste / sayım yüklenmez
    js = client.get("/research.js").text
    assert "function openRecord" in js and "&embed=1" in js and "REC_PANE_MIN" in js
    css = client.get("/style.css").text
    assert ".rs-app.rec-open" in css and "html.embed .list-pane" in css
    assert "setTimeout(poll, 300)" in client.get("/common.js").text      # yoklama yalnızca gömülü değilse
