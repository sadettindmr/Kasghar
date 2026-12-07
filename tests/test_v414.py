"""4.1.4: h. ön elemede bilgisi kesin olmayan eserler (dahil kalır, karar isteğe bağlı; raporda bilgi satırı) ve
Faz 4 B4 anahtar kelime taraması."""

from __future__ import annotations

import json
import re

import pytest

from fake_source import article
from helpers import build_topic_index, pass_filter, run_search, wait_for


def _put(client, pid, step, data, complete=True):
    return client.put(f"/api/research/{pid}/steps/{step}", json={"data": data, "complete": complete})


def _to_filter(client, db, fake, items, **question):
    fake.reset(items)
    run_search(client)
    with db.connect() as conn:
        sid = conn.execute("SELECT id FROM searches ORDER BY id DESC LIMIT 1").fetchone()["id"]
    pid = client.post("/api/research", json={"name": "B4"}).json()["id"]
    _put(client, pid, "type", {"kind": "review", "design": "systematic"})
    _put(client, pid, "topic", {"topic": "t", "title": "t"})
    _put(client, pid, "question", {"question": "?", "population": "P", "outcome": "O", **question})
    _put(client, pid, "sources", {"types": ["existing"]})
    _put(client, pid, "search", {"sources": [{"kind": "search", "id": sid}]})
    _put(client, pid, "merge", {"roles": {}})
    return pid


def test_uncertain_works_stay_included_and_reported(client, db, fake):
    pid = _to_filter(client, db, fake, [article(1, year=None), article(2), article(3, year=2001)],
                     year_from=2015, year_to=2025)
    pv = client.post(f"/api/research/{pid}/screen/preview", json={"criteria": {}}).json()
    assert pv["review"] == {"review_year": 1} and pv["excluded"] == 1 and pv["included"] == 2   # yılı yok: dahil
    pass_filter(client, pid)
    p = client.get(f"/api/research/{pid}/prisma").json()["prisma"]
    assert p["info"] == {"uncertain": {"review_year": 1}, "uncertain_total": 1}
    assert "review_year" not in p["removed_before"] and p["removed_before"].get("date") == 1
    csv = client.get(f"/api/research/{pid}/prisma.csv").text
    assert "Tanımlama (bilgi)" in csv and "Yılı bilinmiyor" in csv
    # elle karar verilirse bilgi satırından düşer
    rid = client.get(f"/api/research/{pid}/decisions", params={"stage": "auto", "review": True}).json()["items"][0]["record_id"]
    client.post(f"/api/research/{pid}/decisions", json={"record_ids": [rid], "stage": "auto", "decision": "include"})
    assert client.get(f"/api/research/{pid}/prisma").json()["prisma"]["info"]["uncertain_total"] == 0


GROUPS = [{"concept": "Sepsis", "terms": ["sepsis"]}, {"concept": "AI", "terms": ["machine learning"]}]


@pytest.fixture
def fake_ai(client, monkeypatch):
    import ai
    calls = []

    def generate(p, prompt, system=None, max_tokens=512, temperature=0.2, json_mode=False, keep_alive=None, schema=None):
        calls.append({"prompt": prompt, "system": system, "schema": schema})
        res = []
        for i, title in re.findall(r"\[id (\d+)\]\nTitle: ([^\n]+)", prompt):
            if title.lower().startswith("antibiotic"):    # kavram yok: birebir alıntıyla dışla
                res.append({"id": int(i), "decision": "exclude", "concepts": {"g2": "no"}, "quote": title.split(" ")[0],
                            "confidence": 0.95, "rationale": "t"})
            elif "neonat" in title.lower():               # alıntısız dışlama: "maybe" olur
                res.append({"id": int(i), "decision": "exclude", "concepts": {"g2": "no"}, "quote": "deep model",
                            "confidence": 0.95})
            else:
                res.append({"id": int(i), "decision": "include", "concepts": {"g1": "yes", "g2": "yes"}, "confidence": 0.92})
        return {"text": json.dumps({"results": res}), "input_tokens": 10, "output_tokens": 10}
    monkeypatch.setattr(ai, "generate", generate)
    monkeypatch.setattr(ai, "unload", lambda p: None)
    view = client.post("/api/ai/providers", json={"values": {"preset": "ollama", "model": "fake-kw"}}).json()
    prov = next(p["id"] for p in view["providers"] if p["model"] == "fake-kw")
    old = view["default"]
    client.put("/api/ai/routing", json={"default": prov, "tasks": {}})
    yield calls
    client.delete(f"/api/ai/providers/{prov}")
    if old and old != prov:
        client.put("/api/ai/routing", json={"default": old, "tasks": {}})


def test_keyword_ai_band_suggests_and_user_applies(client, db, fake, fake_ai):
    """Kısmi eşleşmelerde (özeti yok, bir kavram eksik) yapay zekâ önerir; kullanıcı uygulayınca dışlama (topic_ai)
    kontrol noktasında onaylanır, PRISMA'da otomatik araç (yapay zekâ destekli) olarak sayılır."""
    items = [article(1, title="Machine learning for sepsis", abstract="A model."),
             article(2, title="Antibiotic timing in sepsis", abstract="", keywords=[]),
             article(3, title="Sepsis in neonatal units", abstract="", keywords=[]),
             article(4, title="Sepsis mortality prediction", abstract="", keywords=[])]
    pid = _to_filter(client, db, fake, items)
    pass_filter(client, pid)
    build_topic_index(client, pid)
    crit = {"groups": GROUPS}
    assert _put(client, pid, "topic_screen", {"criteria": crit}, complete=False).status_code == 200   # taslak
    base = f"/api/research/{pid}/ai/screen/topic"
    st = client.get(base).json()
    assert st["pending"] == 3 and st["band"] == 3 and st["provider"]["model"] == "fake-kw"
    assert client.post(base, json={"batch": 2}).status_code == 200
    wait_for(lambda: client.get(base).json()["task"]["state"] != "running")
    st = client.get(base).json()
    assert st["pending"] == 0 and st["open"] == {"include": 1, "maybe": 1, "exclude": 1}
    system = next(c["system"] for c in fake_ai if c["system"])
    assert "g2 AI: machine learning" in system and "verbatim" in system
    assert client.post(f"{base}/apply", json={"decision": "maybe"}).status_code == 422   # belirsiz uygulanmaz
    r = client.post(f"{base}/apply", json={"decision": "exclude", "min_confidence": 0.9}).json()
    assert r["changed"] == 1 and r["counts"]["ai_excluded"] == 1 and r["counts"]["reasons"] == {"topic_ai": 1}
    assert r["band"] == 2 and r["open"]["exclude"] == 0
    with db.connect() as conn:
        d = conn.execute("""SELECT d.reason, d.by_user, d.note FROM research_decisions d JOIN records x ON x.id = d.record_id
                            WHERE d.project_id = %s AND d.stage = 'topic'""", (pid,)).fetchone()
    assert d["reason"] == "topic_ai" and d["by_user"] and d["note"].startswith("AI suggestion accepted (fake-kw")
    # eleme adayı yok (hepsinde sepsis var): kaçak denetimi gerekmez; onay: yapay zekâ ile dışlanan 1 eser
    pv = client.post(f"/api/research/{pid}/topic/preview", json={"criteria": crit}).json()["counts"]
    assert pv["candidates"] == 0 and pv["excluded"] == 1 and pv["review"] == {"review_partial": 2}
    r = _put(client, pid, "topic_screen", {"criteria": crit, "confirm": 1})
    assert r.status_code == 200, r.text
    assert {s["key"]: s for s in r.json()["steps"]}["topic_screen"]["data"]["checkpoint"]["removed"] == 1
    p = client.get(f"/api/research/{pid}/prisma").json()["prisma"]
    assert p["topic_reasons"] == {"topic_ai": 1} and p["topic_excluded"] == 1
    with db.connect() as conn:
        pv_ = conn.execute("SELECT DISTINCT prompt_version FROM research_ai_suggestions WHERE project_id = %s", (pid,)).fetchall()
    assert [x["prompt_version"] for x in pv_] == ["4.1.4"]


def test_records_sig_without_counting_records(client, db, fake):
    """Kayıt kümesi imzası kayıtları saymaz (18 GB'lık tabloda count(*) ~100 sn): ekleme max(id), silme tetikleyicinin
    damgası ile değişir; içerik güncellemesi değiştirmez."""
    fake.reset([article(1), article(2, doi="10.9999/other")])
    run_search(client)
    with db.connect() as conn:
        s0 = db._records_sig(conn)
        conn.execute("UPDATE records SET title = title || ' x' WHERE id = (SELECT min(id) FROM records)")
        assert db._records_sig(conn) == s0
        conn.execute("DELETE FROM records WHERE id = (SELECT max(id) FROM records)")
        s1 = db._records_sig(conn)
    assert s1 != s0 and s1[2] is not None


def test_screen_result_cached_until_data_changes(client, db, fake, monkeypatch):
    """h. ön eleme sonucu önbellekte: önizleme / onay / tamamlama aynı ölçütle yeniden hesaplamaz; ölçüt ya da veri
    değişince yeniden hesaplanır."""
    import api_research
    pid = _to_filter(client, db, fake, [article(1), article(2, year=2001)], year_from=2015, year_to=2025)
    calls = []
    real = api_research._screen
    monkeypatch.setattr(api_research, "_screen", lambda *a, **k: calls.append(1) or real(*a, **k))
    url = f"/api/research/{pid}/screen/preview"
    a = client.post(url, json={"criteria": {}}).json()
    assert client.post(url, json={"criteria": {}}).json() == a and len(calls) == 1
    client.post(url, json={"criteria": {"years": False}})
    assert len(calls) == 2
    with db.connect() as conn:
        conn.execute("DELETE FROM records WHERE id = (SELECT max(id) FROM records)")
    client.post(url, json={"criteria": {"years": False}})
    assert len(calls) == 3
