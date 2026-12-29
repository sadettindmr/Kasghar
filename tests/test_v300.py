"""3.0.0: ad Kasghar; menüde Atıf ağı ve Analiz ayrı başlık; Çalışmalar ve Ön işlem menüleri yok; lisans MIT
(4.1.8; önce PolyForm Noncommercial); yapılacaklar notları imaja girmez."""

from __future__ import annotations

import re

import pytest

PAGES = ["/", "/library", "/research", "/citations", "/analysis", "/admin", "/logs", "/help", "/language", "/duplicates", "/relations", "/login"]


@pytest.mark.parametrize("path", PAGES)
def test_top_menu(client, path):
    html = client.get(path).text
    nav = re.search(r'<nav class="tb-nav".*?</nav>', html, re.S)[0]
    assert re.findall(r'href="([^"]+)"', nav) == ["/", "/library", "/research", "/citations", "/analysis", "/admin"]
    assert "KatipCelebi" not in html and "<title>" in html and "Kasghar</title>" in html


def test_removed_pages_and_endpoints(client):
    for path in ("/studies", "/studies/analysis", "/studies/citations", "/preprocess", "/preprocess/enrich", "/multi",
                 "/api/studies", "/api/preprocess/status"):
        assert client.get(path).status_code == 404, path


def test_current_menu_item(client):
    for path, href in (("/citations", "/citations"), ("/analysis", "/analysis"), ("/language", "/research"), ("/duplicates", "/research")):
        assert f'href="{href}" aria-current="page"' in client.get(path).text


def test_study_tables_dropped_only_when_empty(db):
    from db import SCHEMA
    with db.connect() as conn:
        assert conn.execute("SELECT to_regclass('public.studies') AS t").fetchone()["t"] is None
        conn.execute("CREATE TABLE studies (id bigserial PRIMARY KEY, name text)")
        conn.execute("INSERT INTO studies (name) VALUES ('x')")
        conn.execute(SCHEMA)
        assert conn.execute("SELECT count(*) AS n FROM studies").fetchone()["n"] == 1     # dolu tablo silinmez
        conn.execute("DELETE FROM studies")
        conn.execute(SCHEMA)
        assert conn.execute("SELECT to_regclass('public.studies') AS t").fetchone()["t"] is None


def test_backup_with_retired_tables_restores(client, db, fake, tmp_path):
    """v2 yedeğindeki Çalışmalar tabloları atlanır."""
    import json
    import zipfile
    import backup
    from fake_source import article
    from helpers import run_search
    fake.reset([article(1), article(2)])
    run_search(client)
    src, dst = tmp_path / "a.zip", tmp_path / "b.zip"
    backup.create(db, src, None, None, False, False)
    with zipfile.ZipFile(src) as a, zipfile.ZipFile(dst, "w") as b:
        for n in a.namelist():
            data = a.read(n)
            if n == "manifest.json":
                m = json.loads(data)
                m["tables"] += ["studies", "study_records"]
                data = json.dumps(m).encode()
            b.writestr(n, data)
        b.writestr("db/studies.csv", "id,name\n1,x\n")
        b.writestr("db/study_records.csv", "study_id,record_id\n")
    backup.restore(db, dst, None, None, False)
    with db.connect() as conn:
        assert conn.execute("SELECT count(*) AS n FROM records").fetchone()["n"] == 2


def test_license_and_about(client):
    a = client.get("/api/about").json()
    assert a["name"] == "Kasghar" and a["version"] == __import__("version").__version__ and a["license_name"] == "MIT License"
    assert a["next_version"] == []                                    # NOTES_FILE yoksa notlar yok
    text = client.get("/LICENSE.txt").text
    assert text.startswith("MIT License") and "Copyright (c) 2026 Sadettin Demir" in text
    i18n = client.get("/i18n.js").text
    for k in ("summary", "license", "license_notice", "credits", "citation_terms"):
        assert a[k] in i18n, k                                        # arayüz İngilizceye çevrilir


def test_notes_file(monkeypatch, tmp_path):
    import about
    p = tmp_path / "n.json"
    p.write_text('{"groups": [{"id": "genel", "title": "G"}], "items": [{"group": "genel", "title": "T", "detail": "D"}]}', encoding="utf-8")
    monkeypatch.setenv("NOTES_FILE", str(p))
    assert [x["title"] for x in about.about()["next_version"]] == ["T"]


def test_result_count_is_bold(client):
    assert 'el("b", { class: "msrc-n"' in client.get("/").text
