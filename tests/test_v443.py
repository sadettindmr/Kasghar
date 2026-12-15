"""4.4.3: makale yazımından önce w. Eksik tam metinler (referans havuzunda tam metni olmayan kaynaklar; dosya ile kesin
eşleşme, yapay zekâ önerisi onayla bağlanır, "Erişilemedi"), x. Base makaleler (PDF'ten kayıt ya da DOI ile mevcut
kayıt; havuza base rolüyle), y. Kaynak puanları (konuya yakınlık + önem; sabitleme), z. Makale yazımı (derleme): kaynak
sayısı ve biçim yazımdan önce, bölüm bölüm taslak, listede olmayan atıf numaraları atılır, onay, ilk geçişe göre yeniden
numaralanan Word / Markdown çıktısı. Ağ yok: dil modeli ve gömme sahte."""

from __future__ import annotations

import io
import json
import re

import pytest

import ai
import refscore
import writing
from api_reffiles import ai_pick
from fake_source import article
from helpers import make_pdf, run_search, wait_for
from test_v3112 import _fake_embed
from test_v441 import _put
from test_v442 import _to_refpool


# --- saf kurallar ---------------------------------------------------------------------------------------------------
def test_citations_validate_and_renumber():
    text, issues = writing.validate("A [1]. B [2, 9]. C [3–5]. D [12]. {{to be completed: date}}", 5)
    assert "[1]" in text and "[2]" in text and "[3–5]" in text and "[12]" not in text and "D." in text
    assert any("9, 12" in i for i in issues) and any("yer tutucu" in i for i in issues)
    texts = {"introduction": "x [3] y [1, 2]", "m_protocol": "z [2]"}
    order = writing.order(texts, writing.plan("review").keys)
    assert order == [3, 1, 2]                                  # giriş yöntemden önce gelir (belge sırası)
    assert writing.remap(texts["introduction"], order) == "x [1] y [2, 3]"
    assert writing.remap("[1, 2, 3]", [1, 2, 3]) == "[1–3]"
    assert writing.strip_citations("A [1]. B [2, 3], c.") == "A. B, c."
    assert writing.ref_entry("3. Smith J. Title.", 1) == "[1] Smith J. Title."
    assert writing.ref_entry("[7] A, “T,”", 2) == "[2] A, “T,”"
    pl = writing.plan("review")
    assert pl.order[-1] == "abstract" and set(pl.order) == set(pl.keys)
    assert [s["num"] for s in pl.sections][:3] == ["0", "1", "2"]


def test_refscore_rules():
    assert refscore.pct_rank([1, 2, None, 3]) == [0.0, 50.0, None, 100.0]
    imp = refscore.importance([{"year": 2020, "cited_by": 100}, {"year": 2020, "cited_by": 10},
                               {"year": 2024, "cited_by": None}], 2025)
    assert imp[0] > imp[1] and imp[2] < 50
    assert refscore.combine(10, 10, "base") == 100 and refscore.combine(50, 50, "included") == 60
    items = [{"role": "background", "score": 90}, {"role": "base", "score": 100}, {"role": "included", "score": 40},
             {"role": "other", "score": 95, "pinned": "never"}, {"role": "other", "score": 10, "pinned": "always"}]
    sel = refscore.select(items, 3)
    assert sel[0]["role"] == "base" and sel[1]["pinned"] == "always" and sel[2]["score"] == 90


def test_ai_pick_checks_quote():
    cands = [{"title": "Machine learning for sepsis mortality prediction"}, {"title": "Another topic entirely here"}]
    head = "Sepsis mortality prediction with machine learning: a cohort study\nAbstract ..."
    ok = {"candidate": 1, "quote": "Sepsis mortality prediction with machine learning", "confidence": 0.9}
    assert ai_pick(ok, cands, head)[0] is cands[0]
    assert ai_pick({**ok, "quote": "not in the pdf at all"}, cands, head) == (None, None)
    assert ai_pick({**ok, "candidate": 2}, cands, head) == (None, None)        # alıntı adayın başlığıyla örtüşmüyor
    assert ai_pick({**ok, "candidate": 7}, cands, head) == (None, None)


# --- akış -----------------------------------------------------------------------------------------------------------
@pytest.fixture
def fake_ai(client, monkeypatch):
    calls = []

    def generate(p, prompt, system=None, max_tokens=512, temperature=0.2, json_mode=False, keep_alive=None, schema=None):
        if "which bibliographic record a PDF" in (system or ""):
            calls.append("match")
            rid = re.search(r"\[id (\d+)\]", prompt).group(1)
            res = [{"id": int(rid), "candidate": 1, "quote": "Deep learning models predict sepsis mortality",
                    "confidence": 0.8}]
            return {"text": json.dumps({"results": res}), "input_tokens": 5, "output_tokens": 5}
        calls.append(re.search(r"Section to write: (\S+)", prompt).group(1))
        return {"text": "The models were reviewed [1] and compared [2, 99]. {{to be completed: search date}}",
                "input_tokens": 5, "output_tokens": 5}
    monkeypatch.setattr(ai, "generate", generate)
    monkeypatch.setattr(ai, "embed", lambda p, texts, keep_alive=None: _fake_embed(p, texts))
    monkeypatch.setattr(ai, "unload", lambda p: None)
    view = client.post("/api/ai/providers", json={"values": {"preset": "ollama", "model": "fake-writer"}}).json()
    pid_ = next(p["id"] for p in view["providers"] if p["model"] == "fake-writer")
    old = view["default"]
    client.put("/api/ai/routing", json={"default": pid_, "tasks": {}, "upper": {}})
    yield calls
    client.put("/api/ai/routing", json={"default": old if old != pid_ else None, "tasks": {}, "upper": {}})
    client.delete(f"/api/ai/providers/{pid_}")


def _upload(client, url, files):
    return client.post(url, files=[("files", (n, d, "application/pdf")) for n, d in files])


def test_ref_fulltext_base_scores_writing(client, db, fake, fake_ai):
    pid, rids = _to_refpool(client, db, fake)
    fake.reset([article(77, title="Septic shock definitions revisited", year=2016),
                article(78, title="Machine learning for sepsis mortality prediction", year=2021)])
    run_search(client)
    with db.connect() as conn:
        r77, r78 = (conn.execute("SELECT id FROM records WHERE doi = %s", (f"10.9999/fake.{n}",)).fetchone()["id"]
                    for n in (77, 78))
    assert client.post(f"/api/research/{pid}/refpool", json={"record_ids": [r77, r78], "role": "background",
                                                            "origin": "library"}).json()["added"] == 2
    assert _put(client, pid, "refpool", {}).json()["current"] == "ref_fulltext"

    # w. eksik tam metinler: iki kütüphane kaynağı
    base = f"/api/research/{pid}/reffiles"
    v = client.get(base).json()
    assert v["total"] == 4 and {x["record_id"] for x in v["missing"]} == {r77, r78}
    assert _put(client, pid, "ref_fulltext", {}).status_code >= 400          # eksik var
    # DOI'si olan PDF kesin eşleşir ve bağlanır; başlığı farklı yazılmış PDF eşleşmez
    r = _upload(client, f"{base}/upload", [("a.pdf", make_pdf(["Septic shock", "doi:10.9999/fake.77", "Text."])),
                                          ("b.pdf", make_pdf(["Deep learning models predict sepsis mortality in adults",
                                                              "Abstract. Unrelated words."]))]).json()
    assert r["linked"] == 1 and r["unmatched"] == 1, r
    assert [x["record_id"] for x in client.get(base).json()["missing"]] == [r78]
    # yapay zekâ önerisi: dosyaya yazılır, bağlanmaz
    assert client.post(f"{base}/ai").status_code == 200
    wait_for(lambda: (client.get(base).json()["task"] or {}).get("state") not in (None, "running"))
    files = client.get(f"/api/research/{pid}/access/files", params={"status": "matched"}).json()["items"]
    sug = [x for x in files if x["method"] == "ai"]
    assert len(sug) == 1 and sug[0]["record_id"] == r78 and "match" in fake_ai
    assert client.get(base).json()["missing"][0]["record_id"] == r78           # onaylanmadı: hâlâ eksik
    # "Erişilemedi" işareti tamamlamaya yeter; kaldırınca yine eksik
    w78 = client.get(base).json()["missing"][0]["work_id"]
    client.post(f"{base}/unavailable", json={"work_ids": [w78]})
    assert client.get(base).json()["missing"][0]["unavailable"] is True
    client.post(f"{base}/unavailable", json={"work_ids": [w78], "unavailable": False})
    assert client.post(f"/api/research/{pid}/access/files/{sug[0]['id']}/link", json={"record_id": r78}).status_code == 200
    assert client.get(base).json()["missing"] == []
    r = _put(client, pid, "ref_fulltext", {"note": "ok"})
    assert r.json()["current"] == "base_articles", r.text

    # x. base makaleler: Kütüphane'de olmayan PDF yeni kayıt olur; DOI'si olan mevcut kayda bağlanır
    r = _upload(client, f"/api/research/{pid}/base/upload",
                [("base1.pdf", make_pdf(["Foundations of clinical prediction models", "doi:10.5555/base.1", "Intro text."],
                                        title="Foundations of clinical prediction models")),
                 ("dup.pdf", make_pdf(["Septic shock definitions revisited", "doi:10.9999/fake.77"]))]).json()
    assert r["added"] == 2 and r["created"] == 1, r
    bv = client.get(f"/api/research/{pid}/base").json()
    assert len(bv["items"]) == 2 and all(x["has_fulltext"] for x in bv["items"])
    assert any(x["title"].startswith("Foundations") for x in bv["items"])
    assert _put(client, pid, "base_articles", {}).json()["current"] == "ref_scores"

    # y. kaynak puanları
    sb = f"/api/research/{pid}/refscores"
    assert _put(client, pid, "ref_scores", {}).status_code >= 400            # puan yok
    assert client.post(f"{sb}/run").status_code == 200
    wait_for(lambda: (client.get(sb).json()["task"] or {}).get("state") not in (None, "running"))
    items = client.get(sb).json()["items"]
    assert len(items) == 5 and all(x["score"] is not None for x in items), items
    assert items[0]["role"] == "base" and items[0]["score"] == 100
    other = next(x for x in items if x["role"] == "background")
    assert client.post(f"{sb}/pin", json={"work_ids": [other["work_id"]], "pinned": "never"}).status_code == 200
    assert _put(client, pid, "ref_scores", {}).json()["current"] == "writing"

    # z. makale yazımı
    wb = f"/api/research/{pid}/writing"
    v = client.get(wb, params={"refs": 5}).json()
    assert len(v["sections"]) == len(writing.REVIEW_SECTIONS) and len(v["selected"]) == 4      # "Kullanma" atlandı
    assert client.post(f"{wb}/run", json={"refs": 5, "style": "apa"}).status_code == 200
    wait_for(lambda: (client.get(wb).json()["task"] or {}).get("state") not in (None, "running"))
    v = client.get(wb).json()
    assert all(x["text"] and x["status"] == "draft" for x in v["sections"]), v["task"]
    assert v["settings"]["ref_ids"] and len(v["refs"]) == 4
    m = next(x for x in v["sections"] if x["key"] == "m_search")
    assert "99" not in m["text"] and any("99" in i for i in m["issues"])
    sec_calls = [c for c in fake_ai if c != "match"]
    assert sec_calls[0] == "2a." and sec_calls[-1] == "0."                   # yöntem önce, özet en son
    # düzenleme ve onay; onaylanan bölüme yeniden yazım dokunmaz
    assert client.put(f"{wb}/introduction", json={"text": "Edited intro [2] and [1].", "status": "approved"}).status_code == 200
    n_before = len(fake_ai)
    assert client.post(f"{wb}/run", json={"refs": 5, "style": "apa", "sections": ["introduction"], "overwrite": True}).status_code == 200
    wait_for(lambda: (client.get(wb).json()["task"] or {}).get("state") not in (None, "running"))
    assert len(fake_ai) == n_before
    assert next(x for x in client.get(wb).json()["sections"] if x["key"] == "introduction")["text"] == "Edited intro [2] and [1]."
    # onaylı bölüm varken kaynak listesi değiştirilemez ("Kullanma" kaldırılınca liste 5 kaynak olur)
    assert client.post(f"{sb}/pin", json={"work_ids": [other["work_id"]], "pinned": None}).status_code == 200
    assert client.post(f"{wb}/run", json={"refs": 5, "style": "apa", "overwrite": True}).status_code == 409
    client.post(f"{sb}/pin", json={"work_ids": [other["work_id"]], "pinned": "never"})
    # dışa aktarma: atıflar ilk geçişe göre (giriş: [2] → [1]), kaynakça [n] ile
    md = client.get(f"{wb}/export", params={"format": "md"})
    assert md.status_code == 200 and "Edited intro [1] and [2]." in md.text and "6. References" in md.text
    assert re.search(r"^\[1\] ", md.text, re.M) and "Figure 1. PRISMA" in md.text
    dx = client.get(f"{wb}/export", params={"format": "docx"})
    assert dx.status_code == 200 and dx.content[:2] == b"PK"
    from docx import Document
    doc = Document(io.BytesIO(dx.content))
    assert any(p.text.startswith("1. Introduction") for p in doc.paragraphs)
    # tamamlama: bütün bölümler onaylı olmalı
    assert _put(client, pid, "writing", {}).status_code >= 400
    for x in client.get(wb).json()["sections"]:
        if x["status"] != "approved":
            client.put(f"{wb}/{x['key']}", json={"status": "approved"})
    r = _put(client, pid, "writing", {"note": "done"})
    st = {s["key"]: s for s in r.json()["steps"]}["writing"]
    assert st["state"] == "done" and st["data"]["ref_ids"] and st["data"]["style"] == "apa"
