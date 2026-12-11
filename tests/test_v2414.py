"""2.4.14: otomatik elemede değiştirilebilen protokol ölçütleri, konu taramasında derlemeler ve aday kapsamlı arama
dizini, n. Tam metinlere erişim (açık erişim, erişilemeyenler, dosyaların eşleştirilmesi)."""

from __future__ import annotations

from pathlib import Path

from fake_source import article
from helpers import build_topic_index, complete_topic, make_pdf, run_search, wait_for, put_filter, pass_filter, kw_criteria


def _put(client, pid, step, data, complete=True):
    return client.put(f"/api/research/{pid}/steps/{step}", json={"data": data, "complete": complete})


def _steps(res):
    return {s["key"]: s for s in res["steps"]}


def _to_auto(client, db, fake, items, question=None):
    fake.reset(items)
    run_search(client)
    with db.connect() as conn:
        sid = conn.execute("SELECT id FROM searches").fetchone()["id"]
    pid = client.post("/api/research", json={"name": "Erişim"}).json()["id"]
    _put(client, pid, "type", {"kind": "review", "design": "systematic"})
    _put(client, pid, "topic", {"topic": "t", "title": "t"})
    _put(client, pid, "question", {"question": "?", "population": "P", "outcome": "O", **(question or {})})
    _put(client, pid, "sources", {"types": ["existing"]})
    _put(client, pid, "search", {"sources": [{"kind": "search", "id": sid}]})
    _put(client, pid, "merge", {"roles": {}})
    return pid   # 4.1.2: sıradaki adım h. ön eleme; k–m complete_topic'te atlanır


def test_ftmatch_rules():
    import ftmatch as fm
    info = fm.file_info("Journal X\nhttps://doi.org/10.1000/ABC.1. Machine Learning for Early Sepsis Detection\nPMID: 123456",
                        None, "10.2000_xyz.9.pdf")
    assert info["dois"] == ["10.1000/abc.1", "10.2000/xyz.9"] and info["pmids"] == ["123456"]
    cands = [{"work_id": 1, "title": fm.norm("Machine learning for early sepsis detection")},
             {"work_id": 2, "title": fm.norm("Lactate in septic shock: a cohort of adults")}]
    ids = {"doi": {"10.2000/xyz.9": 2}, "pmid": {}, "pmcid": {}}
    assert fm.match(info, cands, ids)["work_id"] == 2 and fm.match(info, cands, ids)["method"] == "doi"   # kaynakçadaki DOI atlanır
    r = fm.match(info, cands, {"doi": {}, "pmid": {}, "pmcid": {}})
    assert (r["work_id"], r["method"]) == (1, "title") and fm.certain(r)
    # benzer başlık (satır sonunda bölünmüş kelime), dosya adı (öneri; kesin değil)
    split = fm.file_info("Lactate in sep-\ntic shock: a cohort of adults in the ICU", None, "x.pdf")
    assert fm.match(split, cands, {})["method"] == "title"
    fuzzy = fm.file_info("Lactate in septic shock: a prospective cohort of adults", None, "x.pdf")
    r = fm.match(fuzzy, cands, {})
    assert (r["work_id"], r["method"]) == (2, "title_fuzzy") and not fm.certain(r)
    byname = fm.file_info("unrelated text", None, "Lactate_in_septic_shock_a_cohort.pdf")
    r = fm.match(byname, cands, {})
    assert (r["work_id"], r["method"]) == (2, "filename") and not fm.certain(r)
    assert fm.match(fm.file_info("nothing here", None, "scan001.pdf"), cands, {})["work_id"] is None


def test_filter_overrides(client, db, fake):
    items = [article(1, year=2010), article(2, type="paper-conference"), article(3), article(4)]
    pid = _to_auto(client, db, fake, items)
    with db.connect() as conn:
        conn.execute("""UPDATE research_steps SET data = data || '{"formats_include": ["journal_article"]}'::jsonb
                        WHERE project_id = %s AND step = 'question'""", (pid,))
    base = client.get(f"/api/research/{pid}/screen/protocol").json()
    assert base["formats_include"] == ["journal_article"] and base["year_from"] is None
    pv = client.post(f"/api/research/{pid}/screen/preview", json={"criteria": {}}).json()
    assert pv["reasons"] == {"format": 1} and pv["changed"] == []
    # h. adımında değiştirilen ölçütler (protokol değişmez): yıl sınırı eklenir, yayın türü kaldırılır
    crit = {"overrides": {"year_from": 2015, "formats_include": []}}
    pv = client.post(f"/api/research/{pid}/screen/preview", json={"criteria": crit}).json()
    assert pv["reasons"] == {"year": 1} and sorted(pv["changed"]) == ["formats_include", "year_from"]
    bad = client.post(f"/api/research/{pid}/screen/preview",
                      json={"criteria": {"overrides": {"formats_include": ["editorial"], "formats_exclude": ["editorial"]}}})
    assert bad.status_code == 422
    r = put_filter(client, pid, crit).json()
    saved = _steps(r)["filter"]["data"]
    assert saved["criteria"]["overrides"] == {"year_from": 2015, "formats_include": []} and saved["counts"]["excluded"] == 1
    assert _steps(r)["question"]["data"].get("year_from") is None
    # elle karar sonrası yeniden hesap aynı değişikliklerle yapılır
    rid = client.get(f"/api/research/{pid}/decisions", params={"decision": "exclude"}).json()["items"][0]["record_id"]
    c = client.post(f"/api/research/{pid}/decisions", json={"record_ids": [rid], "decision": "include"}).json()
    assert c["excluded"] == 0 and c["reasons"] == {"year": 1}


def test_topic_reviews_and_candidate_index(client, db, fake):
    items = [article(1, title="Machine learning for sepsis: a systematic review"),
             article(2, title="Deep learning sepsis cohort", abstract="We searched PubMed and Embase for cohorts."),
             article(3, title="A retrospective chart review of machine learning alerts in sepsis"),
             article(4, title="Neural network sepsis model", container="Critical Care Reviews"),
             article(5, title="AI sepsis prediction in adults"),
             article(6, title="Machine learning for sepsis triage", year=2005)]
    pid = _to_auto(client, db, fake, items, {"year_from": 2015})
    with db.connect() as conn:   # kaynağın bildirdiği tür derleme (ör. Europe PMC "review")
        conn.execute("UPDATE records SET design_label = 'Anlatı derlemesi' WHERE title ILIKE 'AI sepsis%%'")
    r = pass_filter(client, pid)
    assert _steps(r)["filter"]["data"]["counts"]["excluded"] == 1 and r["current"] == "topic_screen"
    # dizin yalnızca adayları kapsar (h. adımında dışlanan 6 numara girmez)
    idx = build_topic_index(client, pid)
    assert idx["works"] == 5 and idx["records"] == 5 and idx["missing"] == 0
    q = '"machine learning" OR "deep learning" OR "neural network" OR AI'
    crit = kw_criteria(q)

    def preview(c):
        return client.post(f"/api/research/{pid}/topic/preview", json={"criteria": c})
    pv = preview(crit).json()
    assert pv["counts"]["classes"]["full"] == 5 and pv["counts"]["reviews"] is None and pv["counts"]["excluded"] == 0
    pv = preview({**crit, "exclude_reviews": True}).json()
    # varsayılan işaretler: tür (5) ve başlık (1); "chart review" (3) derleme değildir
    assert pv["counts"]["reviews"] == {"total": 2, "type": 1, "title": 1} and pv["counts"]["reasons"] == {"topic_review": 2}
    assert len(pv["samples"]["topic_review"]) == 2 and pv["counts"]["included"] == 3
    pv = preview({**crit, "exclude_reviews": True, "review_signals": ["type", "title", "journal", "abstract"]}).json()
    assert pv["counts"]["reviews"]["total"] == 4 and pv["counts"]["reviews"]["journal"] == 1 and pv["counts"]["reviews"]["abstract"] == 1
    assert preview({**crit, "exclude_reviews": True, "review_signals": []}).status_code == 422
    r = complete_topic(client, pid, q, exclude_reviews=True)
    assert _steps(r)["topic_screen"]["data"]["counts"]["reasons"] == {"topic_review": 2} and r["current"] == "edit"
    p = client.get(f"/api/research/{pid}/prisma").json()["prisma"]
    # 4.1.13: derlemeler PRISMA'da yayın türü satırında (taramadan önce çıkarılan), konu taramasında değil
    assert p["removed_before"].get("date") == 1 and p["removed_before"].get("format") == 2 and p["topic_reasons"] == {}
    assert p["topic_excluded"] == 0 and p["automation_excluded"] == 1


def _to_access(client, db, fake, items):
    pid = _to_auto(client, db, fake, items)
    r = complete_topic(client, pid, "sepsis OR septic")
    assert r["current"] == "edit", r.get("detail")
    _put(client, pid, "edit", {})
    # 2.4.15: tam metinler başlık-özetten sonra (p): hepsi dahil
    client.post(f"/api/research/{pid}/screen/ta/decide", json={"rest": True, "decision": "include"})
    r = _put(client, pid, "ta_screen", {}).json()
    assert r["current"] == "fulltext", r.get("detail")
    return pid


def _upload(client, pid, files, auto_link=True):
    r = client.post(f"/api/research/{pid}/access/upload", data={"auto_link": str(auto_link).lower()},
                    files=[("files", (name, data, "application/pdf")) for name, data in files])
    assert r.status_code == 200, r.text
    return r.json()


def test_ft_access_upload_match_and_link(client, db, fake):
    items = [article(1, title="Machine learning for early sepsis detection in adults"),
             article(2, title="Lactate clearance and mortality in septic shock patients"),
             article(3, title="Procalcitonin guided antibiotic therapy in sepsis"),
             article(4, title="Fluid balance and outcomes of sepsis in the intensive care unit"),
             article(5, title="Vasopressor timing in sepsis: an observational cohort")]
    pid = _to_access(client, db, fake, items)
    s = client.get(f"/api/research/{pid}/access").json()
    assert (s["candidates"], s["with_fulltext"], s["missing"], s["not_retrieved"]) == (5, 0, 5, 0)
    assert s["folder"]["available"] and s["folder"]["host_path"].endswith(f"tam-metinler/arastirma-{pid}")
    files = [("a.pdf", make_pdf(["Original article", "doi: 10.9999/fake.1", "Some text"])),
             ("b.pdf", make_pdf(["Critical Care 2020", "Lactate clearance and mortality in", "septic shock patients", "Methods"])),
             ("Procalcitonin_guided_antibiotic_therapy_in_sepsis.pdf", make_pdf(["Scanned page"])),
             ("scan.pdf", make_pdf(["Nothing useful here"])),
             ("notes.pdf", b"not a pdf")]
    r = _upload(client, pid, files)
    assert (r["linked"], r["matched"], r["unmatched"], r["error"]) == (2, 1, 1, 1), r
    by = {f["name"]: f for f in r["files"]}
    assert by["a.pdf"]["method"] == "doi" and by["b.pdf"]["method"] == "title" and by["b.pdf"]["status"] == "linked"
    assert by["Procalcitonin_guided_antibiotic_therapy_in_sepsis.pdf"]["method"] == "filename"
    assert _upload(client, pid, files[:1])["duplicate"] == 1
    s = client.get(f"/api/research/{pid}/access").json()
    assert s["with_fulltext"] == 2 and s["inbox"] == {"unmatched": 1, "matched": 1, "linked": 2, "error": 1}
    # önerisi bağlanmamış dosya varken adım tamamlanmaz
    assert _put(client, pid, "fulltext", {}).status_code == 422
    assert client.post(f"/api/research/{pid}/access/files/link", json={"all_matched": True}).json()["added"] == 1
    # elle eşleştirme: aranan eser seçilip bağlanır
    un = client.get(f"/api/research/{pid}/access/files", params={"status": "unmatched"}).json()["items"]
    found = client.get(f"/api/research/{pid}/access/items", params={"filter": "missing", "q": "fluid balance"}).json()
    assert found["total"] == 1
    one = client.post(f"/api/research/{pid}/access/files/{un[0]['id']}/link", json={"record_id": found["items"][0]["record_id"]})
    assert one.status_code == 200 and one.json()["file"]["method"] == "manual"
    err = client.get(f"/api/research/{pid}/access/files", params={"status": "error"}).json()["items"]
    assert client.delete(f"/api/research/{pid}/access/files/{err[0]['id']}").status_code == 200
    s = client.get(f"/api/research/{pid}/access").json()
    assert s["with_fulltext"] == 4 and s["missing"] == 1
    csv = client.get(f"/api/research/{pid}/access/missing.csv").text.lower()
    assert "vasopressor timing" in csv and "lactate" not in csv
    # yüklenen kopyalar bağlanınca inbox'tan silinir
    with db.connect() as conn:
        paths = [r["path"] for r in conn.execute("SELECT path FROM research_files WHERE project_id = %s", (pid,))]
        assert conn.execute("SELECT count(*) AS n FROM fulltexts").fetchone()["n"] == 4
    assert not any(Path(p).exists() for p in paths)
    assert _put(client, pid, "fulltext", {}).status_code == 422          # 1 eser eksik
    found = client.get(f"/api/research/{pid}/screen/retrieval/items", params={"filter": "missing", "q": "vasopressor"}).json()
    assert found["total"] == 1
    client.post(f"/api/research/{pid}/screen/retrieval/decide",
                json={"record_ids": [found["items"][0]["record_id"]], "decision": "exclude", "reason": "not_retrieved"})
    s = client.get(f"/api/research/{pid}/access").json()
    assert (s["missing"], s["not_retrieved"]) == (0, 1)
    r = _put(client, pid, "fulltext", {}).json()
    assert r["current"] == "ft_screen" and _steps(r)["fulltext"]["data"]["counts"]["with_fulltext"] == 4


def test_ft_access_folder_scan(client, db, fake):
    from exportdir import export_dir
    items = [article(1, title="Machine learning for early sepsis detection in adults"), article(2)]
    pid = _to_access(client, db, fake, items)
    folder = Path(export_dir.root) / "tam-metinler" / f"arastirma-{pid}" / "alt"
    folder.mkdir(parents=True)
    (folder / "x.pdf").write_bytes(make_pdf(["Machine learning for early sepsis", "detection in adults"]))
    (folder / "ignore.txt").write_text("x")
    r = client.post(f"/api/research/{pid}/access/folder")
    assert r.status_code == 200, r.text
    wait_for(lambda: client.get(f"/api/research/{pid}/access").json()["task"] is None)
    s = client.get(f"/api/research/{pid}/access").json()
    assert s["with_fulltext"] == 1 and s["inbox"]["linked"] == 1 and s["folder"]["pdfs"] == 1
    assert (folder / "x.pdf").exists()                       # kayıt klasöründeki dosyaya dokunulmaz
    r = client.post(f"/api/research/{pid}/access/folder")   # ikinci tarama: aynı dosya yeniden eklenmez
    wait_for(lambda: client.get(f"/api/research/{pid}/access").json()["task"] is None)
    assert client.get(f"/api/research/{pid}/access").json()["inbox"]["linked"] == 1
