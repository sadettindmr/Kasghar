"""2.2.2: çok dilli kayıtlarda dil tespiti (iki dilli özet → İngilizce değil), büyük harfli başlıklar, İngilizceye
otomatik düzeltme yok, kural değişince eski sonuçların bir kez yeniden değerlendirilmesi."""

from __future__ import annotations

from fake_source import article
from helpers import run_search

EN = ("Antibiotics play an important role in the prophylaxis and treatment of infections in orthopedic trauma surgery. "
      "However, there seem to be remarkable differences in the clinical antibiotic practice between hospitals. "
      "We conducted a nationwide survey among orthopedic trauma surgeons in German hospitals. "
      "Most respondents reported using a single dose of a first generation cephalosporin for prophylaxis.")
DE = ("Antibiotika spielen eine wichtige Rolle in der Prophylaxe und Therapie von Infektionen in der Unfallchirurgie. "
      "Allerdings scheint es deutliche Unterschiede in der klinischen Praxis zwischen den Kliniken zu geben. "
      "Wir haben eine bundesweite Umfrage unter Unfallchirurgen in deutschen Krankenhäusern durchgeführt. "
      "Die meisten Teilnehmer gaben an, zur Prophylaxe eine Einzeldosis eines Cephalosporins zu verwenden.")


def test_bilingual_abstract_is_not_english():
    import lang
    # önce İngilizce, sonra Almanca özet (Thieme dergileri): makale Almanca
    res = lang.validate({"title": "Antibiotic Use For Prophylaxis Of Fracture-Related Infections", "abstract": EN + " " + DE})
    assert res["status"] == "filled" and res["value"] == "de" and set(res["mixed"]) == {"en", "de"}
    # güvenilmeyen kaynak İngilizce demiş: Almancaya düzeltilir; güvenilir kaynakta yalnızca işaretlenir
    assert lang.validate({"title": "x", "abstract": EN + " " + DE, "language": "en"})["status"] == "corrected"
    kept = lang.validate({"title": "x", "abstract": EN + " " + DE, "language": "eng"}, reliable=True)
    assert kept["status"] == "disagree" and kept["value"] == "de"
    # kaynak Almanca diyor: uyuşuyor
    assert lang.validate({"title": "x", "abstract": DE + " " + EN, "language": "ger"})["status"] == "agree"
    # tek bir Almanca proje adı / yayıncı satırı çok dilli saymaz
    one = lang.validate({"title": "Antibiotic Prophylaxis In Trauma Surgery",
                         "abstract": EN + " Georg Thieme Verlag KG Stuttgart, alle Rechte vorbehalten.", "language": "en"})
    assert one["status"] == "agree" and "mixed" not in one


def test_foreign_title_with_english_abstract():
    import lang
    title = "Antibiotikaeinsatz Zu Prophylaxe Und Empirischer Therapie Von Frakturassoziierten Infektionen In Deutschland"
    res = lang.validate({"title": title, "abstract": EN})
    assert res["value"] == "de" and res["status"] == "filled" and res["title"] == "de"
    # kaynakta Almanca: İngilizce özete bakıp İngilizceye düzeltilmez
    assert lang.validate({"title": title, "abstract": EN, "language": "de"})["status"] == "agree"
    assert lang.validate({"title": "Antibiotic Use In Trauma Surgery", "abstract": EN, "language": "de"})["status"] == "disagree"


def test_title_case_does_not_mislead():
    import lang
    # "Her Kelime Büyük" başlıklar küçük harfe çevrilerek değerlendirilir (eskiden fi / it / de sanılıyordu)
    for title in ("Prognostic Value Of The Albumin-To-Prealbumin Ratio In Elderly Patients With Sepsis",
                  "Reply To Adelman Et Al"):
        assert lang.validate({"title": title, "language": "en"})["status"] == "agree", title
    for title in ("Rituximab Use And Hypogammaglobulinemia", "Precursors To Cholangiocarcinoma"):
        assert lang.title_language(title) is None, title          # kısa başlık başlık kuralına girmez
        assert lang.validate({"title": title, "language": "en"})["status"] in ("agree", "disagree")  # düzeltilmez


def _lang_row(db, doi):
    with db.connect() as conn:
        return conn.execute("""SELECT r.language, a.label, a.value, a.data FROM records r
                               JOIN record_annotations a ON a.record_id = r.id AND a.kind = 'lang'
                               WHERE r.meta->>'doi' = %s""", (doi,)).fetchone()


def test_old_rule_results_are_rechecked(client, db, fake, wait):
    fake.reset([article(1, title="Antibiotic Use In Trauma Surgery", abstract=EN + " " + DE, language=None, doi="10.1/mix"),
                article(2, title="Antibiotic Prophylaxis In Trauma Surgery", abstract=EN, language="en", doi="10.1/en")])
    run_search(client)

    def detect():
        job = client.post("/api/languages/detect", json={}).json()
        return wait(lambda: (s := client.get(f"/api/scans/{job['id']}").json())["state"] != "running" and s)

    assert detect()["result"]["records"] == 2
    row = _lang_row(db, "10.1/mix")
    assert row["language"] == "de" and row["data"]["rule"] >= 2 and row["data"]["mixed"]
    # eski kuralla (rule yok) "İngilizce" yazılmış gibi: rapor bekleyen sayar, yeniden çalıştırma düzeltir
    with db.connect() as conn:
        conn.execute("""UPDATE record_annotations SET value = 'en', data = data - 'rule' - 'mixed'
                        WHERE kind = 'lang' AND record_id IN (SELECT id FROM records WHERE meta->>'doi' = '10.1/mix')""")
        conn.execute("UPDATE records SET language = 'en' WHERE meta->>'doi' = '10.1/mix'")
    rep = client.get("/api/languages/report").json()
    assert rep["outdated"] == 1 and rep["mixed"] == 0
    assert detect()["result"]["records"] == 1          # yalnızca eski kurallı kayıt
    assert _lang_row(db, "10.1/mix")["language"] == "de"
    rep = client.get("/api/languages/report").json()
    assert rep["outdated"] == 0 and rep["mixed"] == 1
    lst = client.post("/api/languages/compare", json={"kind": "mixed"}).json()
    assert lst["total"] == 1 and set(lst["items"][0]["mixed"]) == {"en", "de"}
    assert detect()["result"]["records"] == 0


def test_withdrawn_correction_restores_source_language(client, db, fake, wait):
    """Eski kural İngilizceye düzeltmiş (corrected), yeni kural düzeltmiyor: kaynağın dili geri yazılır."""
    title = "Antibiotic Use In Trauma Surgery"
    fake.reset([article(1, title=title, abstract=EN, language="de", doi="10.1/de")])
    run_search(client)
    job = client.post("/api/languages/detect", json={}).json()
    wait(lambda: client.get(f"/api/scans/{job['id']}").json()["state"] != "running")
    assert _lang_row(db, "10.1/de")["label"] == "disagree"
    with db.connect() as conn:
        conn.execute("""UPDATE record_annotations SET label = 'corrected', value = 'en', data = data - 'rule'
                        WHERE kind = 'lang' AND record_id IN (SELECT id FROM records WHERE meta->>'doi' = '10.1/de')""")
        conn.execute("UPDATE records SET language = 'en' WHERE meta->>'doi' = '10.1/de'")
    job = client.post("/api/languages/detect", json={}).json()
    wait(lambda: client.get(f"/api/scans/{job['id']}").json()["state"] != "running")
    row = _lang_row(db, "10.1/de")
    assert row["label"] == "disagree" and row["language"] == "de"
