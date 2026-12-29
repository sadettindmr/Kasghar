"""4.5.2: başlık ve özetin Türkçeye çevirisi (özgün metin korunur, ayrı saklanır; sayılar ve uzunluk denetlenir) ve
Kütüphane'de anlamsal arama (seçilen eserlerin gömme dizini, arama metninden sıralama, benzer eserler). Ağ yok: dil
modeli ve gömme modeli sahte."""

from __future__ import annotations

import json
import re

import pytest

import ai
import ai_advisor
import backup
import library_ai as L
import semantic
import trash
from fake_source import article
from helpers import run_search, wait_for


# --- saf kurallar ---------------------------------------------------------------------------------------------------
def test_translate_finalize():
    src_t, src_a = "AUC of 0.81 in 120 patients", "We enrolled 120 patients. The AUC was 0.81 (95% CI 0.75-0.86). " * 4
    ok = L.translate_finalize(src_t, src_a, {"title": "120 hastada 0,81 AUC",
                                             "abstract": "120 hasta alındı. AUC 0,81 idi (%95 GA 0,75-0,86). " * 4})
    assert ok["flags"] == []                                     # ondalık ayırıcı farkı sayılmaz
    bad = L.translate_finalize(src_t, src_a, {"title": "120 hastada 0,81 AUC", "abstract": "130 hasta alındı."})
    assert "number" in bad["flags"] and "length" in bad["flags"]
    same = L.translate_finalize(src_t, src_a, {"title": src_t, "abstract": src_a})
    assert "same" in same["flags"]
    assert L.translate_finalize(src_t, src_a, None) is None
    assert L.translate_finalize(src_t, src_a, {"title": " ", "abstract": None}) is None
    # özeti olmayan kayıtta model özet uydursa da yalnızca başlık saklanır
    assert L.translate_finalize("A title", None, {"title": "Bir başlık", "abstract": "Uydurma"})["abstract"] is None
    assert L.source_hash("a", "b") != L.source_hash("a", "c")


def test_semantic_text_and_rank():
    import numpy as np
    t = L.semantic_text("Sepsis prediction", "Sepsis; Machine learning", "We built a model.", "Intro text. " * 50
                        + "\nReferences\n1. Smith J. Some paper. 2020.")
    assert t.startswith("Sepsis prediction. Keywords: Sepsis; Machine learning. We built a model.")
    assert "Intro text." in t and len(t) <= L.SEMANTIC_CHARS
    assert L.semantic_text(None, None, None, None) == ""
    with pytest.raises(L.InputError):
        L.semantic_query(" a ")
    ids = np.array([10, 11, 12])
    mat = np.array([[1, 0], [0.6, 0.8], [0, 1]], dtype=np.float32)
    assert [w for w, _ in semantic.rank(ids, mat, [1, 0], 2)] == [10, 11]
    assert [w for w, _ in semantic.rank(ids, mat, [0, 1], 5, exclude={12})] == [11, 10]
    assert semantic.rank(None, None, [1, 0], 5) == []
    with pytest.raises(ValueError):
        semantic.rank(ids, mat, [1, 0, 0], 2)


def test_registrations():
    for k in ("translate", "semantic"):
        assert k in ai.READY and k in ai.TASKS and k in ai_advisor.PROFILES
    assert ai_advisor.PROFILES["semantic"][0] == "embed"
    assert "record_translations" in backup.TABLE_ORDER and "record_translations" not in backup.DERIVED
    assert "work_semantic" in backup.TABLE_ORDER and "work_semantic" in backup.DERIVED
    assert ("record_translations", ("record_id",)) in trash.RECORD_TABLES
    assert "record_translations" in [t for t, _ in trash.RESTORE_ORDER]


# --- akış -----------------------------------------------------------------------------------------------------------
VOCAB = ("sepsis", "biomarker", "cohort", "children")


def _vec(text: str) -> list[float]:
    low = text.lower()
    return [float(low.count(w)) + 0.01 for w in VOCAB]


@pytest.fixture
def provider(client, monkeypatch):
    calls = {"generate": [], "embed": []}

    def generate(p, prompt, system=None, max_tokens=512, temperature=0.2, json_mode=False, keep_alive=None, schema=None):
        calls["generate"].append({"prompt": prompt, "system": system or ""})
        res = []
        for rid, body in re.findall(r"\[id (\d+)\]\n(.*?)(?=\n\[id |\Z)", prompt, re.S):
            title = re.search(r"Title: (.*)", body).group(1)
            abstract = re.search(r"Abstract: (.*)", body).group(1)
            res.append({"id": int(rid), "title": "TR: " + title, "abstract": "TR: " + abstract})
        return {"text": json.dumps({"results": res}), "input_tokens": 1, "output_tokens": 1}

    def embed(p, texts, keep_alive=None):
        calls["embed"].append(list(texts))
        return {"vectors": [_vec(x) for x in texts], "input_tokens": 1, "output_tokens": None}
    monkeypatch.setattr(ai, "generate", generate)
    monkeypatch.setattr(ai, "embed", embed)
    monkeypatch.setattr(ai, "unload", lambda p: None)
    view = client.post("/api/ai/providers", json={"values": {"preset": "ollama", "model": "fake-452"}}).json()
    pid = next(p["id"] for p in view["providers"] if p["model"] == "fake-452")
    old = view["default"]
    client.put("/api/ai/routing", json={"default": pid, "tasks": {}, "upper": {}})
    semantic.reset_cache()
    yield {"calls": calls, "id": pid}
    client.put("/api/ai/routing", json={"default": old if old != pid else None, "tasks": {}, "upper": {}})
    client.delete(f"/api/ai/providers/{pid}")


def _records(client, db, fake):
    fake.reset([article(1, abstract="A cohort of 120 adults with sepsis; biomarker AUC 0.81."),
                article(2, title="Pediatric sepsis in children", abstract="Children with sepsis in a cohort of 80."),
                article(3, title="Biomarker panels", abstract="Biomarker biomarker biomarker study.")])
    run_search(client)
    with db.connect() as conn:
        return [r["id"] for r in conn.execute(
            """SELECT DISTINCT ON (doi) id FROM records WHERE doi IN ('10.9999/fake.1', '10.9999/fake.2', '10.9999/fake.3')
               ORDER BY doi, id""")]


def _wait(client, r):
    assert r.status_code == 200, r.text
    tid = r.json()["task"]["id"]
    return wait_for(lambda: (s := client.get(f"/api/scans/{tid}").json())["state"] != "running" and s)


def test_translation_flow(client, db, fake, provider):
    rids = _records(client, db, fake)
    g = client.get("/api/library/translation", params={"record_id": rids[0]}).json()
    assert g["translation"] is None and not g["turkish"] and g["has_abstract"]
    with db.connect() as conn:
        conn.execute("UPDATE records SET language = 'tr' WHERE id = %s", (rids[2],))
    j = _wait(client, client.post("/api/library/ai/translate", json={"ids": rids}))
    assert j["state"] == "done", j
    assert j["result"]["translated"] == 2 and j["result"]["skipped"] == 1          # Türkçe olan atlandı
    g = client.get("/api/library/translation", params={"record_id": rids[0]}).json()
    tr = g["translation"]
    assert tr["title"].lower().startswith("tr: distinct study number 1") and "120" in tr["abstract"] and tr["flags"] == []
    assert not g["stale"]
    with db.connect() as conn:                                                     # özgün metin değişmedi
        assert "TR:" not in conn.execute("SELECT meta->>'abstract' AS a FROM records WHERE id = %s",
                                         (rids[0],)).fetchone()["a"]
    # yeniden çalıştırınca güncel çeviriler atlanır (istek gitmez)
    n = len(provider["calls"]["generate"])
    j = _wait(client, client.post("/api/library/ai/translate", json={"ids": rids[:2]}))
    assert j["result"]["translated"] == 0 and len(provider["calls"]["generate"]) == n
    # özgün metin değişirse çeviri eski görünür
    with db.connect() as conn:
        conn.execute("UPDATE record_translations SET src_hash = 'old' WHERE record_id = %s", (rids[0],))
    assert client.get("/api/library/translation", params={"record_id": rids[0]}).json()["stale"]
    assert client.delete("/api/library/translation", params={"record_id": rids[0]}).status_code == 200
    assert client.get("/api/library/translation", params={"record_id": rids[0]}).json()["translation"] is None
    assert client.delete("/api/library/translation", params={"record_id": rids[0]}).status_code == 404
    assert client.post("/api/library/ai/translate", json={"ids": [10 ** 12]}).status_code == 422


def test_semantic_flow(client, db, fake, provider):
    rids = _records(client, db, fake)
    st = client.get("/api/library/semantic/state").json()
    assert st["model"] == "fake-452"
    with db.connect() as conn:
        conn.execute("DELETE FROM work_semantic WHERE model = 'fake-452'")
    semantic.reset_cache()
    assert client.get("/api/library/semantic", params={"q": "sepsis"}).status_code == 409    # dizin boş
    j = _wait(client, client.post("/api/library/semantic/index", json={"ids": rids}))
    assert j["state"] == "done", j
    assert j["result"]["embedded"] == 3
    assert client.get("/api/library/semantic/state").json()["indexed"] == 3
    sent = [x for batch in provider["calls"]["embed"] for x in batch]
    assert any("Keywords" not in x and "A cohort of 120 adults" in x for x in sent)

    n = len(provider["calls"]["embed"])
    r = client.get("/api/library/semantic", params={"q": "biomarker panels", "limit": 3})
    assert r.status_code == 200, r.text
    items = r.json()["items"]
    assert items[0]["record_id"] == rids[2] and len(items) == 3 and items[0]["score"] >= items[1]["score"]
    assert provider["calls"]["embed"][n:] == [["biomarker panels"]]               # yalnızca arama metni gider

    sim = client.get("/api/library/semantic/similar", params={"record_id": rids[1], "limit": 5}).json()
    assert rids[1] not in [x["record_id"] for x in sim["items"]] and len(sim["items"]) == 2

    # güncel eserler yeniden gömülmez
    n = len(provider["calls"]["embed"])
    j = _wait(client, client.post("/api/library/semantic/index", json={"ids": rids}))
    assert j["result"]["total"] == 0 and len(provider["calls"]["embed"]) == n
    # süzgeçle dizine ekleme (listedekiler)
    j = _wait(client, client.post("/api/library/semantic/index", json={"filter": {"q": "sepsis"}}))
    assert j["state"] == "done", j
    assert client.get("/api/library/semantic", params={"q": "x"}).status_code == 422
    with db.connect() as conn:
        conn.execute("DELETE FROM work_semantic WHERE model = 'fake-452'")
    semantic.reset_cache()


def test_static_ui(client):
    js = client.get("/library-ai.js").text
    for s in ("/api/library/translation", "/api/library/ai/translate", "/api/library/semantic/index",
              "/api/library/semantic/similar", "aiCheckNote(TR_NOTE)", "aiCheckNote(SEM_NOTE)"):
        assert s in js
    rec = client.get("/records.js").text
    assert "LibraryAI.abstractSection(rec, m.abstract)" in rec and "LibraryAI.semanticDialog(" in rec
    assert "LibraryAI.translateDialog(" in rec and "LibraryAI.similarSection(rec, select)" in rec
    i18n = client.get("/i18n.js").text
    for key in ("Anlamsal arama…", "Türkçeye çevir", "Benzer eserler", "Seçilenleri Türkçeye çevir… ({})"):
        assert f'"{key}":' in i18n
