"""2.5.1: yapay zekâ sağlayıcı formunda model kutusu boş gelir; liste alınınca seçim kutusu açılır."""

from __future__ import annotations


def test_ai_provider_form_model_box_starts_empty(client):
    js = client.get("/ai-settings.js").text
    assert 'value: v.model || ""' in js                       # önerilen model kutuya yazılmaz
    assert "öneri: ${p.model}" in js                          # ipucu olarak görünür
    assert "modelPick" in js and "r.models[0]" not in js      # liste ayrı seçim kutusunda; ilk model kendiliğinden seçilmez
    assert "model.value || p.model" in js                     # sınırlar önerilen modele göre dolar
    i18n = client.get("/i18n.js").text
    assert "— model seçin —" in i18n and "{} model bulundu; listeden seçin." in i18n
