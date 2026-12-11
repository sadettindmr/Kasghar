"""2.2.0: yerleşik dil tespiti ve doğrulaması (fastText), kalıcı sonuç (yeniden üretim / kaynaktan güncelleme
sıfırlamaz), Kütüphane süzgeci, Ön işlem > İş akışı adımı ve adım bazlı ilerleme / süre bilgisi."""

from __future__ import annotations

from fake_source import article
from helpers import run_search

EN_LONG = ("We trained a recurrent neural network on electronic health records of forty thousand adult patients "
           "admitted to intensive care units to predict the onset of sepsis several hours earlier than the clinical "
           "criteria currently used at the bedside, and we validated the model in two external hospitals.")
DE_LONG = ("Wir haben ein rekurrentes neuronales Netz mit den elektronischen Patientenakten von vierzigtausend "
           "erwachsenen Patienten trainiert, die auf Intensivstationen aufgenommen wurden, um den Beginn einer Sepsis "
           "mehrere Stunden früher vorherzusagen als die derzeit verwendeten klinischen Kriterien.")
TR_TITLE = "Yoğun bakımda sepsis hastalarında mortaliteyi öngören biyobelirteçler: geriye dönük bir çalışma"


def test_validate_rules():
    import lang
    filled = lang.validate({"title": TR_TITLE})
    assert filled["status"] == "filled" and filled["value"] == "tr"
    assert lang.validate({"title": "Deep learning for sepsis", "abstract": EN_LONG, "language": "eng"})["status"] == "agree"
    # güvenilir kaynak (PubMed): İngilizce özetli Almanca makale düzeltilmez, yalnızca işaretlenir
    kept = lang.validate({"title": "Deep learning for sepsis", "abstract": EN_LONG, "language": "ger"}, reliable=True)
    assert kept["status"] == "disagree" and kept["declared"] == "de"
    fixed = lang.validate({"title": "Tiefes Lernen zur Vorhersage der Sepsis", "abstract": DE_LONG, "language": "en"},
                          reliable=False)
    assert fixed["status"] == "corrected" and fixed["value"] == "de"
    # İngilizce dışında bildirilmiş dil İngilizceye düzeltilmez (2.2.2: İngilizce başlık / özet çoğu zaman çeviridir)
    assert lang.validate({"title": "Deep learning for sepsis", "abstract": EN_LONG, "language": "es"})["status"] == "disagree"
    # kısa metin: düzeltme yapılmaz
    assert lang.validate({"title": "Sepsis in adults", "language": "es"})["status"] in ("disagree", "unknown")
    assert lang.validate({"title": "x"})["status"] == "unknown"


def _languages(db):
    with db.connect() as conn:
        return {r["k"]: r["language"] for r in conn.execute(
            "SELECT split_part(meta->>'doi', '/', 2) AS k, language FROM records")}


def _run_detect(client, wait, body=None):
    job = client.post("/api/languages/detect", json=body or {}).json()
    return wait(lambda: (s := client.get(f"/api/scans/{job['id']}").json())["state"] != "running" and s)


def test_detection_is_persistent(client, db, fake, wait, app_main):
    items = [article(1, title=TR_TITLE, abstract=None, language=None, doi="10.1/tr"),
             article(2, title="Tiefes Lernen zur Vorhersage der Sepsis", abstract=DE_LONG, language="en", doi="10.1/es"),
             article(3, title="Deep learning for sepsis prediction in adults", abstract=EN_LONG, language="en", doi="10.1/en")]
    fake.reset(items)
    run_search(client)
    with db.connect() as conn:
        conn.execute("UPDATE records SET language = 'xx' WHERE meta->>'doi' = '10.1/tr'")  # tahmin edilmiş eski dil gibi
    s = _run_detect(client, wait)
    assert s["state"] == "done", s
    assert s["result"]["filled"] == 1 and s["result"]["corrected"] == 1 and s["result"]["agree"] == 1
    assert _languages(db) == {"tr": "tr", "es": "de", "en": "en"}

    # kaynaktan yeniden gelme (UPSERT), ham veriden yeniden üretim ve update_derived tespit edilen dili ezmez
    fake.reset(items)
    run_search(client)
    assert _languages(db) == {"tr": "tr", "es": "de", "en": "en"}
    db.rebuild_records(app_main.rebuild_record)
    with db.connect() as conn:
        rid = conn.execute("SELECT id, raw FROM records WHERE meta->>'doi' = '10.1/es'").fetchone()
        meta, bib, ids, keys = app_main.rebuild_record("fake", rid["raw"], None)
        db.update_derived(conn, rid["id"], meta, bib, ids, {**keys, "language": "es"})
    assert _languages(db) == {"tr": "tr", "es": "de", "en": "en"}

    # ikinci çalıştırma: dil tespiti yapılmış kayıtlara bir daha bakılmaz
    assert _run_detect(client, wait)["result"]["records"] == 0

    # Kütüphane süzgeci ve ayrıntıdaki tespit bilgisi
    r = client.get("/api/records", params={"lang_check": "corrected"}).json()
    assert r["total"] == 1
    assert client.get("/api/records", params={"lang_check": "changed"}).json()["total"] == 2
    assert client.get("/api/records", params={"lang_check": "unchecked"}).json()["total"] == 0
    rec = client.get(f"/api/records/{r['items'][0]['id']}").json()
    ann = [a for a in rec["annotations"] if a["kind"] == "lang"]
    assert ann and ann[0]["label"] == "corrected" and ann[0]["data"]["declared"] == "en"
    summary = client.get("/api/languages/summary").json()
    assert summary["checked"] == 3 and summary["model"] in ("fasttext-lid176", "langdetect")


def test_language_report_and_manual_choice(client, db, fake, wait):
    items = [article(1, title=TR_TITLE, abstract=None, language=None, doi="10.1/tr"),
             article(2, title="Tiefes Lernen zur Vorhersage der Sepsis", abstract=DE_LONG, language="en", doi="10.1/es"),
             article(3, title="Sepsis", abstract=None, language="en", doi="10.1/short"),
             article(4, title="Deep learning for sepsis prediction in adults", abstract=EN_LONG, language="en", doi="10.1/en")]
    fake.reset(items)
    run_search(client)
    _run_detect(client, wait)
    r = client.get("/api/languages/report").json()
    assert r["differs_works"] == 1 and r["corrected"] == 1 and r["filled"] == 1 and r["unknown"] == 1
    assert r["unchecked"] == 0 and r["agree"] == 1
    lst = client.post("/api/languages/compare", json={"kind": "differs"}).json()   # 4.1.11 eser başına karşılaştırma
    x = lst["items"][0]
    assert lst["total"] == 1 and x["cells"]["source"]["list"] == ["en"] and x["cells"]["fasttext"]["v"] == "de"
    rid = x["rid"]
    # elle kaynağın dilini seç: kalıcı (yeniden arama ve yeni dil tespiti değiştirmez)
    assert client.post("/api/languages/decide", json={"rids": [rid], "source": "source"}).json()["changed"] == 1
    assert _languages(db)["es"] == "en"
    fake.reset(items)
    run_search(client)
    _run_detect(client, wait)
    assert _languages(db)["es"] == "en"
    r = client.get("/api/languages/report").json()
    assert r["manual"] == 1 and r["corrected"] == 0 and r["differs_works"] == 1
    assert client.get("/api/records", params={"lang_check": "manual"}).json()["total"] == 1
    # otomatik sonuca dön
    client.post("/api/languages/decide", json={"rids": [rid], "source": "reset"})
    assert _languages(db)["es"] == "de"
    assert client.post("/api/languages/decide", json={"rids": [rid], "source": "code", "code": "??"}).status_code == 422
    client.post("/api/languages/decide", json={"rids": [rid], "source": "code", "code": "fra"})
    assert _languages(db)["es"] == "fr"


def test_preprocess_child_jobs_are_nested():
    """Ön işlemin başlattığı metadata işi Hakkında / logoda ayrı iş değil, ön işlemin alt işi olarak görünür."""
    import api_search
    import core

    class FakeEnrich:
        id, state = "enr1", "running"

        def snapshot(self):
            return {"id": "enr1", "done": 1, "total": 10, "added": 0, "elapsed": 1.0, "eta": 9.0}

    job = core.ScanJob.__new__(core.ScanJob)
    job.id, job.kind, job.state, job.stage, job.done, job.total = "pre1", "research_prep", "running", "1/2 · x", 1, 10
    job.result = job.error = None
    job.started, job.finished, job.detail = 0.0, None, "Ön işlem"
    job._eta = core.EtaMeter(1, 10)
    job.task_state, job.persist = {"sub_abstracts": {"job": "enr1"}}, None
    core.enrich_jobs["enr1"], core.scan_jobs["pre1"] = FakeEnrich(), job
    try:
        bg = api_search.active_jobs()["background"]
        assert [b["id"] for b in bg] == ["pre1"] and [c["id"] for c in bg[0]["children"]] == ["enr1"]
    finally:
        core.enrich_jobs.pop("enr1", None)
        core.scan_jobs.pop("pre1", None)
