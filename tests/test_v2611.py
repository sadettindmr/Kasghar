"""2.6.11: yalnızca İngilizce; otomatik elemede kaynağın bildirdiği dile göre onaysız eleme; l. Dil tespitinde yalnızca
kaynakta dili olmayan eserler (fastText, sonra yapay zekâ; sınıf sınıf onay); mükerrer / ilişki / dil adımlarında not yok."""

from __future__ import annotations

import time

import ai_judge
import api_ai_judge
from fake_source import article
from helpers import run_search, put_filter, complete_topic
from psycopg.types.json import Jsonb


def _put(client, pid, step, data, complete=True):
    return client.put(f"/api/research/{pid}/steps/{step}", json={"data": data, "complete": complete})


def _steps(res):
    return {s["key"]: s for s in res["steps"]}


def _wait(client, pid):
    end = time.monotonic() + 60
    while time.monotonic() < end and client.get(f"/api/research/{pid}/prep").json()["task"]:
        time.sleep(0.3)


def _project(client, db, fake):
    fake.reset([article(1), article(2, language="de"), article(3, language=None), article(4, language=None)])
    run_search(client)
    with db.connect() as conn:
        sid = conn.execute("SELECT id FROM searches").fetchone()["id"]
        ids = [r["id"] for r in conn.execute("SELECT id FROM records ORDER BY id")]
    pid = client.post("/api/research", json={"name": "EN"}).json()["id"]
    _put(client, pid, "type", {"kind": "review", "design": "systematic"})
    _put(client, pid, "topic", {"topic": "t", "title": "t"})
    _put(client, pid, "question", {"question": "?", "population": "P", "outcome": "O", "languages": ["en", "tr"]})
    _put(client, pid, "sources", {"types": ["existing"]})
    _put(client, pid, "search", {"sources": [{"kind": "search", "id": sid}]})
    _put(client, pid, "merge", {"roles": {}})
    return pid, ids   # 4.1.2: sıradaki adım h. ön eleme


def test_english_only_flow(client, db, fake):
    pid, ids = _project(client, db, fake)
    q = _steps(client.get(f"/api/research/{pid}").json())["question"]["data"]
    assert q["languages"] == ["en"]                                   # Türkçe artık seçilemez
    # h: kaynağın dili 'de' olan eser elenir; kaynakta dili olmayanlar kalır (elle karar listesine düşmez)
    r = put_filter(client, pid).json()
    c = _steps(r)["filter"]["data"]["counts"]
    assert c["reasons"] == {"language": 1} and c["excluded"] == 1 and "review_language" not in c["review"]
    _put(client, pid, "enrich_light", {"skipped": ["abstracts", "ids", "dedup_ids"]})
    complete_topic(client, pid, "sepsis", skip_rest=False)   # 4.1.2: j. konu taraması k–m'den önce
    # j / k: not alanı yok (gönderilse de saklanmaz)
    r = _put(client, pid, "dedup", {"note": "x", "skipped": ["enrich_full", "duplicates", "preprints", "citations"]}).json()
    assert "note" not in _steps(r)["dedup"]["data"]
    r = _put(client, pid, "relations", {"note": "x", "skipped": ["relations"]}).json()
    assert "note" not in _steps(r)["relations"]["data"] and r["current"] == "language"
    # l: fastText yalnızca kaynakta dili olmayan eserlerde (3 ve 4); İngilizce (1) ve elenen (2) taranmaz
    client.post(f"/api/research/{pid}/prep/lang")
    _wait(client, pid)
    client.post("/api/ai/providers", json={"values": {"preset": "ollama", "model": "m"}})
    det = api_ai_judge.det_key(api_ai_judge._provider("lang"))
    with db.connect() as conn:
        checked = {r["record_id"] for r in conn.execute("SELECT record_id FROM record_annotations WHERE kind = 'lang'")}
        assert checked == {ids[2], ids[3]}
        assert sorted(int(k) for k in api_ai_judge.candidates(conn, "lang", pid)) == [ids[2], ids[3]]
        # yapay zekâ önerileri (model yerine doğrudan; 4.1.11 model başına lang_votes): 3 başlık İngilizce değil → dışla,
        # 4 İngilizce → tut
        for rid, cat, val, t, a in ((ids[2], "ex_title", "es", "es", None), (ids[3], "keep_ft_und", "en", "en", "en")):
            conn.execute("""INSERT INTO lang_votes (record_id, detector, value, confidence, title, abstract, version, data)
                            VALUES (%s, %s, %s, 0.95, %s, %s, %s, %s)""",
                         (rid, det, val, t, a, ai_judge.prompt_version("lang"),
                          Jsonb({"cat": cat, "action": ai_judge.LANG_ACTION[cat], "decision": ai_judge.LANG_ACTION[cat],
                                 "basis": "title_only", "ft": None, "src": None, "ai_title": t, "ai_abs": a,
                                 "rationale": "t", "rule_v": ai_judge.RULE_VERSION})))
    lp = client.get(f"/api/research/{pid}/language/preview").json()
    assert (lp["pool"], lp["src_ok"], lp["uncertain"], lp["excluded"]) == (3, 1, 2, 0)
    st = client.get("/api/ai/judge/lang/status", params={"research_id": pid}).json()
    assert st["candidates"] == 2 and set(st["matrix"]) == {"ex_title", "keep_ft_und"}
    # 4.4.10 öneriler sınıfa göre uygulanmaz; geçerli dil Dil tespiti panelinde kaydedilir (3 İspanyolca, 4 İngilizce)
    assert client.post("/api/ai/judge/lang/apply", json={"decision": "ex_title", "research_id": pid}).status_code == 422
    for rid, code in ((ids[2], "es"), (ids[3], "en")):
        assert client.post("/api/languages/decide", json={"kind": "nosrc", "research_id": pid, "rids": [rid],
                                                          "source": "code", "code": code}).json()["works"] == 1
    lp = client.get(f"/api/research/{pid}/language/preview").json()
    assert (lp["kept"], lp["decided_excluded"], lp["uncertain"], lp["by_lang"]) == (1, 1, 0, {"es": 1})
    r = _put(client, pid, "language", {"note": "x"}).json()
    assert "note" not in _steps(r)["language"]["data"] and r["current"] == "topic_ai"
    pr = client.get(f"/api/research/{pid}/prisma").json()["prisma"]
    assert pr["removed_before"]["language"] == 2 and pr["languages"] == ["en"]   # i'de 1 + l'de 1


def test_language_criterion_off_excludes_in_language_step(client, db, fake):
    """h'de yayın dili ölçütü kapatılırsa kaynağın dili İngilizce olmayan eser m'de (onaysız) dışlanır."""
    pid, ids = _project(client, db, fake)
    r = put_filter(client, pid, {"src_language": False}).json()
    assert _steps(r)["filter"]["data"]["counts"]["excluded"] == 0
    _put(client, pid, "enrich_light", {"skipped": ["abstracts", "ids", "dedup_ids"]})
    complete_topic(client, pid, "sepsis", skip_rest=False)   # 4.1.2: j. konu taraması k–m'den önce
    _put(client, pid, "dedup", {"skipped": ["enrich_full", "duplicates", "preprints", "citations"]})
    _put(client, pid, "relations", {"skipped": ["relations"]})
    lp = client.get(f"/api/research/{pid}/language/preview").json()
    assert (lp["pool"], lp["src_ok"], lp["src_excluded"], lp["uncertain"]) == (4, 1, 1, 2) and lp["by_lang"] == {"de": 1}


def test_unsupported_list_uses_source_language(client, db, fake):
    fake.reset([article(1), article(2, language="tr")])
    run_search(client)
    with db.connect() as conn:
        ids = [r["id"] for r in conn.execute("SELECT id FROM records ORDER BY id")]
        conn.execute("""INSERT INTO record_annotations (record_id, kind, value, label, data, origin) VALUES
                        (%s, 'lang', 'en', 'agree', '{"declared": "en"}', 'detect'),
                        (%s, 'lang', 'tr', 'agree', '{"declared": "tr"}', 'detect')""", (ids[0], ids[1]))
    ex = client.get("/api/languages/exclusions").json()
    assert ex["src_other"] == {"n": 1, "by_lang": {"tr": 1}}                   # Türkçe de desteklenmiyor
    assert [x["rid"] for x in client.post("/api/languages/compare", json={"kind": "unsupported"}).json()["items"]] == [ids[1]]
    assert client.get("/api/ai/judge/lang/status").json()["candidates"] == 0   # kaynağın dili olan kayıt sorulmaz


def test_static_ui(client):
    rjs = client.get("/research.js").text
    assert 'row("src_language"' in rjs and "Yalnızca İngilizce" in rjs and "Kontrol noktası: ön eleme" in rjs and "preprocess" not in rjs
    js = client.get("/ai-judge.js").text
    assert "function langCats" not in js and "opts.rules === false" in js and "src_other" in js
