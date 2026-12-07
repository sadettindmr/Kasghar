"""3.1.5: d. Anahtar kelimeler protokolde (c'nin hemen ardında); kaynak türü seçilmeden önerilir ama akışı kilitlemez,
yeni literatür taraması seçilince zorunlu olur."""

from __future__ import annotations

import research


def _put(client, pid, step, data, complete=True):
    return client.put(f"/api/research/{pid}/steps/{step}", json={"data": data, "complete": complete})


def _steps(r):
    return {s["key"]: s for s in r["steps"]}


def test_keywords_follow_question_in_protocol(client, db):
    keys = [s[0] for s in research.STEPS]
    assert keys.index("keywords") == keys.index("question") + 1 and keys.index("sources") == keys.index("keywords") + 1
    letters = {s[0]: (s[1], s[3]) for s in research.STEPS}
    assert letters["keywords"] == ("d", 1) and letters["sources"] == ("e", 2) and letters["search"][0] == "f"
    pid = client.post("/api/research", json={"name": "Protokol"}).json()["id"]
    _put(client, pid, "type", {"kind": "review", "design": "systematic"})
    _put(client, pid, "topic", {"topic": "t", "title": "t"})
    r = _put(client, pid, "question", {"question": "?", "population": "P", "outcome": "O"}).json()
    st = _steps(r)
    assert r["current"] == "keywords" and st["keywords"]["suggested"] and st["sources"]["accessible"]   # önerilir, kilitlemez
    # yeni literatür taraması: anahtar kelimeler zorunlu; tamamlanmadan aramalar açılmaz
    r = _put(client, pid, "sources", {"types": ["new"]}).json()
    st = _steps(r)
    assert not st["keywords"]["optional"] and not st["search"]["accessible"] and r["current"] == "keywords"
    r = _put(client, pid, "keywords", {"groups": [{"concept": "Sepsis", "terms": ["sepsis"]}]}).json()
    assert r["current"] == "search" and _steps(r)["search"]["accessible"]


def test_keywords_optional_when_only_existing_sources(client, db):
    pid = client.post("/api/research", json={"name": "Mevcut"}).json()["id"]
    _put(client, pid, "type", {"kind": "review", "design": "systematic"})
    _put(client, pid, "topic", {"topic": "t", "title": "t"})
    _put(client, pid, "question", {"question": "?", "population": "P", "outcome": "O"})
    r = _put(client, pid, "sources", {"types": ["existing"]}).json()
    st = _steps(r)
    assert st["keywords"]["optional"] and not st["keywords"]["suggested"] and r["current"] == "search"
