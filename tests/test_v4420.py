"""4.4.20: z. Makale yazımı (derleme) — PRISMA 2020 kontrol listesi: 42 satır özgün metinle, madde başına makalenin
bölümüne göre kurallı öneri (raporlanmış görünüyor / yer tutucu / işaret yok / yazılmadı / yeri yok), kullanıcının
işaretleri yazım adımının verisinde (adım tamamlanınca da korunur), öneriler yalnızca işaretsiz maddelere ve
kullanıcının isteğiyle, Word / CSV çıktısı kullanıcının işaretleriyle. Özgün çalışmada liste yok."""

from __future__ import annotations

import io

import checklist
import writing
from test_v240 import KEYWORDS, QUESTION, TOPIC
from test_v441 import _put
from test_v444 import _to_writing_original

AFTER_KEYWORDS = ("search", "merge", "filter", "enrich_light", "topic_screen", "dedup", "relations", "language",
                  "topic_ai", "edit", "ta_screen", "fulltext", "ft_screen", "prisma", "charms", "rob", "refpool",
                  "ref_fulltext", "base_articles", "ref_scores")


def test_items_and_suggestions():
    assert len(checklist.PRISMA_2020) == 42 and len(set(checklist.IDS)) == 42
    assert checklist.IDS[:3] == ["1", "2", "3"] and checklist.IDS[-1] == "27"
    by_key = writing.plan("review").by_key
    for it in checklist.PRISMA_2020:                       # eşlenen bölümler planda var
        assert all(k == "title" or k in by_key for k in it["sections"]), it["id"]
    it = checklist.BY_ID
    assert checklist.suggest(it["1"], {"title": "ML for sepsis: a systematic review"}, by_key)["state"] == "reported"
    assert checklist.suggest(it["1"], {"title": "ML for sepsis"}, by_key)["state"] == "check"
    s = checklist.suggest(it["6"], {"m_search": "PubMed was searched up to {{to be completed: date}}."}, by_key)
    assert s["state"] == "placeholder" and s["status"] is None and s["location"].startswith("Section 2b")
    assert checklist.suggest(it["7"], {"m_search": "sepsis or shock were searched"}, by_key)["state"] == "check"
    assert checklist.suggest(it["7"], {"m_search": "sepsis AND mortality"}, by_key)["state"] == "reported"
    assert checklist.suggest(it["14"], {}, by_key) == {"state": "missing", "status": "no", "location": ""}
    assert checklist.suggest(it["3"], {}, by_key)["state"] == "unwritten"
    assert checklist.clean({"1": {"status": "bad", "location": "x"}, "99": {"status": "yes"}, "2": {}}) == \
        {"1": {"status": None, "location": "x", "note": ""}}
    rs = checklist.rows({"3": {"status": "yes"}, "14": {"status": "na"}, "15": {"status": "no", "note": "not done"}},
                        {"introduction": "Background [1]."}, by_key)
    loc = {r["id"]: checklist.export_location(r) for r in rs}
    assert loc["3"] == "Section 1 (Introduction)" and loc["14"] == "Not applicable"
    assert loc["15"] == "Not reported (not done)" and loc["5"].endswith("[to be checked]")
    assert checklist.counts(rs)["open"] == 39
    csv_text = checklist.to_csv(rs)
    assert csv_text.splitlines()[0].startswith("Section and Topic,Item #") and len(csv_text.splitlines()) >= 43


def _to_writing_review(client, db) -> int:
    """Derleme: protokol API ile; sonraki adımlar test veritabanında tamamlanmış sayılır (kendi testleri var)."""
    pid = client.post("/api/research", json={"name": "Kontrol listesi"}).json()["id"]
    _put(client, pid, "type", {"kind": "review", "design": "systematic"})
    _put(client, pid, "topic", {**TOPIC, "title": "Machine learning for sepsis mortality: a systematic review"})
    _put(client, pid, "question", QUESTION)
    _put(client, pid, "sources", {"types": ["new"]})
    assert _put(client, pid, "keywords", KEYWORDS).status_code == 200
    with db.connect() as conn:
        for step in AFTER_KEYWORDS:
            conn.execute("INSERT INTO research_steps (project_id, step, state, data) VALUES (%s, %s, 'done', '{}') "
                         "ON CONFLICT (project_id, step) DO UPDATE SET state = 'done'", (pid, step))
        for key, text in (("introduction", "Sepsis is common [1]. We aimed to review models."),
                          ("m_search", "PubMed was searched with sepsis AND mortality up to {{to be completed: date}}."),
                          ("m_criteria", "We included cohort studies and excluded reviews.")):
            conn.execute("INSERT INTO research_writing (project_id, section, text) VALUES (%s, %s, %s)", (pid, key, text))
    assert client.get(f"/api/research/{pid}").json()["current"] == "writing"
    return pid


def test_checklist_flow(client, db):
    pid = _to_writing_review(client, db)
    base = f"/api/research/{pid}/writing/checklist"
    v = client.get(base).json()
    by = {r["id"]: r for r in v["rows"]}
    assert len(v["rows"]) == 42 and v["counts"]["open"] == 42
    assert by["1"]["suggestion"]["state"] == "reported" and by["4"]["suggestion"]["state"] == "reported"
    assert by["6"]["suggestion"]["state"] == "placeholder" and by["5"]["suggestion"]["state"] == "reported"
    assert by["17"]["suggestion"]["state"] == "unwritten" and by["26"]["suggestion"]["state"] == "missing"

    # elle işaret; bilinmeyen madde, geçersiz durum
    assert client.put(f"{base}/6", json={"status": "yes", "location": "Section 2b and Supplementary S1"}).status_code == 200
    assert client.put(f"{base}/99", json={"status": "yes"}).status_code == 404
    assert client.put(f"{base}/6", json={"status": "maybe"}).status_code == 422
    # öneriler yalnızca işaretsiz ve kesin öneriye (raporlanmış / yeri yok) yazılır
    r = client.post(f"{base}/apply").json()
    by = {x["id"]: x for x in r["rows"]}
    assert by["6"]["status"] == "yes" and by["6"]["location"] == "Section 2b and Supplementary S1"
    assert by["1"]["status"] == "yes" and by["1"]["location"] == "Title"
    assert by["26"]["status"] == "no" and by["17"]["status"] is None
    assert r["filled"] == r["counts"]["yes"] + r["counts"]["no"] - 1

    # çıktılar kullanıcının işaretleriyle
    c = client.get(f"{base}/export", params={"format": "csv"})
    assert c.status_code == 200 and "Section 2b and Supplementary S1" in c.text and "Not reported" in c.text
    d = client.get(f"{base}/export", params={"format": "docx"})
    assert d.status_code == 200 and d.content[:2] == b"PK"
    from docx import Document
    doc = Document(io.BytesIO(d.content))
    assert doc.tables[0].rows[0].cells[3].text == "Location where item is reported" and len(doc.tables[0].rows) == 43

    # işaretler adımın taslak kaydı ve tamamlanmasıyla kaybolmaz
    _put(client, pid, "writing", {"note": "x"}, complete=False)
    assert client.get(base).json()["counts"]["yes"] == r["counts"]["yes"]
    with db.connect() as conn:
        ev = {x["action"] for x in conn.execute("SELECT action FROM research_events WHERE project_id = %s", (pid,))}
    assert {"checklist_mark", "checklist_apply"} <= ev


def test_checklist_only_review(client, db, fake):
    pid = _to_writing_original(client, db, fake)
    assert client.get(f"/api/research/{pid}/writing/checklist").status_code == 404
