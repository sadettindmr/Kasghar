"""2.6.9: otomatik eleme dilden önce + kademeli dil aşaması (lang), yapay zekâ sınıflarının kayıt listeleri, başlık-özet
tarama önerisinde çalışma türü, PRISMA dil kalemi protokolün dilleriyle."""

from __future__ import annotations

import json

import ai_judge
import ai_layer
import ai_tasks
import api_ai_judge
import research
from fake_source import article
from helpers import run_search


def test_step_order_and_lang_stage():
    keys = [k for k, *_ in research.STEPS]
    assert keys.index("filter") < keys.index("topic_screen") < keys.index("language")   # 4.1.2
    assert research.STAGES[:4] == ["rel", "auto", "topic", "lang"]
    assert "languages" not in research.screen_criteria({})           # ön elemede yalnızca kaynağın bildirdiği dil


def test_screen_design_classification():
    sysmsg = ai_tasks.screen_spec({"question": "Q", "designs_include": ["cohort"], "designs_exclude": ["case_report"]}, {"title": "T"}, {"design": "x"}).full_system()
    assert "cohort study" in sysmsg and "case report / case series" in sysmsg and '"design"' in sysmsg
    spec = ai_tasks.screen_spec({"question": "Q"}, {"title": "T"}, {"design": "x"})
    got, _ = ai_layer.parse(spec, json.dumps({"results": [{"id": 1, "decision": "exclude", "reason": "design", "design": "CASE_REPORT"},
                                                          {"id": 2, "decision": "include", "design": "unknown_thing"}]}), [1, 2])
    assert got[1]["design"] == "case_report" and got[2]["design"] is None


def test_records_lists_for_classes_and_rules(client, db, fake):
    fake.reset([article(i) for i in range(1, 4)])
    run_search(client)
    client.post("/api/ai/providers", json={"values": {"preset": "ollama", "model": "m"}})
    det = api_ai_judge.det_key(api_ai_judge._provider("lang"))
    with db.connect() as conn:
        ids = [r["id"] for r in conn.execute("SELECT id FROM records ORDER BY id DESC LIMIT 3")][::-1]
        conn.execute("DELETE FROM record_annotations WHERE kind IN ('lang', 'lang_excluded') AND record_id = ANY(%s)", (ids,))
        conn.execute("DELETE FROM lang_votes WHERE record_id = ANY(%s)", (ids,))
        conn.execute("""INSERT INTO record_annotations (record_id, kind, value, label, data, origin) VALUES
                        (%s, 'lang', 'und', 'unknown', '{}', 'detect'), (%s, 'lang', 'fr', 'agree', '{"declared": "fr"}', 'detect')""",
                     (ids[0], ids[1]))
        data = {"cat": "ex_title", "action": "exclude", "basis": "title_only", "ft": "und", "src": None,
                "ai_title": "es", "ai_abs": None, "rule_v": ai_judge.RULE_VERSION}
        # 4.1.11: dil önerileri model başına lang_votes'ta (araç = seçili modelin anahtarı)
        conn.execute("""INSERT INTO lang_votes (record_id, detector, value, confidence, title, version, data)
                        VALUES (%s, %s, 'es', 0.9, 'es', %s, %s)""",
                     (ids[0], det, ai_judge.prompt_version("lang"), json.dumps({**data, "decision": "exclude"})))
    try:
        r = client.get("/api/ai/judge/lang/records", params={"cat": "ex_title"}).json()
        assert r["total"] == 1 and r["items"][0]["records"][0]["id"] == ids[0] and r["items"][0]["judgment"]["data"]["ai_title"] == "es"
        assert client.get("/api/ai/judge/lang/records", params={"cat": "ex_title", "basis": "title_abstract"}).json()["total"] == 0
        e = client.get("/api/languages/exclusions/records", params={"rule": "src_other"}).json()
        assert [x["records"][0]["id"] for x in e["items"]] == [ids[1]] and e["items"][0]["lang"] == "fr"
        assert client.get("/api/languages/exclusions/records", params={"rule": "excluded"}).json()["total"] >= 0
    finally:
        with db.connect() as conn:
            conn.execute("DELETE FROM lang_votes WHERE record_id = ANY(%s)", (ids,))


def test_static_ui(client):
    js = client.get("/ai-judge.js").text
    assert "function aiRecordsDialog" in js and "/api/languages/exclusions/records" in js and "pending = st" in js
    rjs = client.get("/research.js").text
    assert "/language/preview" in rjs and "designCheck" in rjs and "aiPending" in rjs and "src_language" in rjs
