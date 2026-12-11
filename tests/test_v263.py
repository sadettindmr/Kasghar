"""2.6.3: kütüphane ön işleminde yapay zekâ karar önerileri — dil, ilişki, mükerrer (gri bölge). Gerçek model
çağrılmaz: ai.generate sahte yanıt döndürür; veriler geçici test veritabanında."""

from __future__ import annotations

import json
import re

import pytest

import ai
import ai_judge
import ai_layer
from fake_source import article
from helpers import run_search, wait_for


def test_parsers():
    lang = ai_judge.spec("lang")
    got, _ = ai_layer.parse(lang, '{"results": [{"id": "5", "title": "TR", "confidence": 0.9}, {"id": "6", "title": "turkish"}]}', ["5", "6"])
    assert ai_judge.normalize("lang", got["5"])["value"] == "tr" and ai_judge.normalize("lang", got["5"])["abstract"] is None
    assert ai_judge.normalize("lang", got["6"]) is None                              # dil kodu değil
    got, _ = ai_layer.parse(ai_judge.spec("relation"), '{"decision": "confirm", "confidence": 2}', ["9"])   # tek öğe, kimliksiz
    assert got["9"]["decision"] == "confirm" and got["9"]["confidence"] == 1
    got, _ = ai_layer.parse(ai_judge.spec("dup"), '{"results": [{"id": "1-2", "decision": "SAME"}, {"id": "3-4", "decision": "maybe"}]}', ["1-2", "3-4"])
    assert set(got) == {"1-2"} and got["1-2"]["decision"] == "same"
    p = ai_judge.item_text("relation", {"id": "1", "kind": "preprint", "earlier": {"title": "A"}, "later": {"title": "B"}}, 4000)
    assert "published version" in p and "EARLIER record" in p
    assert "ISO 639-1" in ai_judge.spec("lang").full_system() and "conference abstract" in ai_judge.SYSTEM["dup"]
    assert '"decision": "same|different"' in ai_judge.spec("dup").full_system()     # biçim satırı şemadan


LANG_ANSWERS: dict = {}


@pytest.fixture
def fake_ai(client, monkeypatch):
    calls = []

    def generate(p, prompt, system=None, max_tokens=512, temperature=0.2, json_mode=False, keep_alive=None, schema=None):
        calls.append(prompt)
        ids = re.findall(r"\[id ([^\]]+)\]", prompt)
        if "language" in (system or ""):   # 2.6.6: başlık ve özet dili ayrı (LANG_ANSWERS ile kayıt başına)
            res = [{"id": i, **LANG_ANSWERS.get(int(i), {"title": "tr", "abstract": None}), "confidence": 0.95} for i in ids]
        elif "suggested links" in (system or ""):
            res = [{"id": i, "decision": "confirm", "confidence": 0.93, "rationale": "same study"} for i in ids]
        else:
            res = [{"id": i, "decision": "same", "confidence": 0.92, "rationale": "same article"} for i in ids]
        return {"text": json.dumps({"results": res}), "input_tokens": 1, "output_tokens": 1}
    monkeypatch.setattr(ai, "generate", generate)
    monkeypatch.setattr(ai, "unload", lambda p: None)
    view = client.post("/api/ai/providers", json={"values": {"preset": "ollama", "model": "judge-model"}}).json()
    pid = next(p["id"] for p in view["providers"] if p["model"] == "judge-model")
    old = view["default"]
    client.put("/api/ai/routing", json={"default": pid, "tasks": {}})
    yield calls
    client.delete(f"/api/ai/providers/{pid}")
    if old and old != pid:
        client.put("/api/ai/routing", json={"default": old, "tasks": {}})


def _run(client, kind, **body):
    r = client.post(f"/api/ai/judge/{kind}", json=body)
    assert r.status_code == 200, r.text
    wait_for(lambda: (client.get(f"/api/ai/judge/{kind}/status").json()["task"] or {}).get("state") not in (None, "running"))
    return client.get(f"/api/ai/judge/{kind}/status").json()


def test_language_relation_duplicate_suggestions(client, db, fake, fake_ai):
    # son iki kayıt DOI'siz: DOI'leri farklı çiftler mükerrer önerilmez (kimlik çelişkisi)
    fake.reset([article(i) for i in range(1, 5)] + [article(5, doi=None), article(6, doi=None, title="Distinct study number 5 on sepsis biomarkers in adult patients")])
    run_search(client)
    with db.connect() as conn:
        ids = [r["id"] for r in conn.execute("SELECT id FROM records ORDER BY id DESC LIMIT 6")][::-1]
        conn.execute("DELETE FROM record_annotations WHERE kind = 'lang' AND record_id = ANY(%s)", (ids,))
        conn.execute("""INSERT INTO record_annotations (record_id, kind, value, label, data, origin)
                        VALUES (%s, 'lang', 'und', 'unknown', '{}', 'detect'),
                               (%s, 'lang', 'de', 'filled', '{"confidence": 0.6}', 'detect')""",
                     (ids[0], ids[1]))
        conn.execute("""INSERT INTO relations (kind, earlier_id, later_id, status, origin, score)
                        VALUES ('preprint', %s, %s, 'suggested', 'title', 0.8)""", (ids[2], ids[3]))
        conn.execute("""INSERT INTO dup_pairs (record_a, record_b, similarity, same_year, same_author, score)
                        VALUES (%s, %s, 0.8, true, false, 0.7)""", (ids[4], ids[5]))
        db._suggest_cache = None
    # dil (2.6.11): yalnızca kaynakta dili olmayan kayıtlar yapay zekâya; kaynağın dili İngilizce değilse dışlama adayı
    with db.connect() as conn:
        conn.execute("DELETE FROM record_annotations WHERE kind IN ('lang', 'lang_excluded') AND record_id = ANY(%s)", (ids[2:4],))
        conn.execute("""INSERT INTO record_annotations (record_id, kind, value, label, data, origin)
                        VALUES (%s, 'lang', 'en', 'filled', '{}', 'detect'),
                               (%s, 'lang', 'es', 'agree', '{"declared": "es"}', 'detect')""", (ids[2], ids[3]))
    LANG_ANSWERS.clear()
    LANG_ANSWERS.update({ids[0]: {"title": "es", "abstract": None},       # başlık İngilizce değil, fastText tespit edemedi
                         ids[1]: {"title": "de", "abstract": "de"},       # başlık İngilizce değil, fastText de
                         ids[2]: {"title": "en", "abstract": "en"}})      # İngilizce, fastText uyuşuyor → tut
    st = client.get("/api/ai/judge/lang/status").json()
    assert st["pending"] == 3 and st["provider"]["model"] == "judge-model" and st["batch_default"] == 20
    assert st["skipped"]["src_other"] == 1                                         # kaynağın dili es: sorulmaz
    st = _run(client, "lang")
    assert st["pending"] == 0 and set(st["matrix"]) == {"ex_title", "ex_title_ft", "keep_ft"}
    assert st["actions"]["ex_title"] == "exclude" and st["actions"]["keep_ft"] == "keep" and "undecided" not in st["actions"]
    tg = client.get("/api/ai/judge/lang/items", params={"keys": f"{ids[0]},{ids[1]}"}).json()["items"]
    assert tg[str(ids[1])]["decision"] == "exclude" and tg[str(ids[1])]["data"]["ai_title"] == "de"
    assert tg[str(ids[0])]["decision"] == "exclude" and tg[str(ids[0])]["value"] == "es"
    ex = client.get("/api/languages/exclusions").json()
    assert ex["src_other"]["n"] == 1 and ex["src_other"]["by_lang"] == {"es": 1} and set(ex) == {"src_other", "excluded"}
    assert [x["rid"] for x in client.post("/api/languages/compare", json={"kind": "unsupported"}).json()["items"]] == [ids[3]]
    assert client.post("/api/languages/exclusions/apply", json={"rule": "src_other"}).json()["changed"] == 1
    assert client.post("/api/languages/exclusions/apply", json={"rule": "src_other"}).status_code == 404
    assert client.post("/api/languages/exclusions/apply", json={"rule": "ai_keep"}).status_code == 422
    # sınıf sınıf onay: önerilen eylemle
    assert client.post("/api/ai/judge/lang/apply", json={"decision": "ex_title_ft", "min_confidence": 0.9}).json()["changed"] == 1
    assert client.post("/api/ai/judge/lang/apply", json={"decision": "keep_ft"}).json()["picked"] == 1
    with db.connect() as conn:
        exc = {r["record_id"]: (r["label"], r["value"]) for r in conn.execute("SELECT record_id, label, value FROM record_annotations WHERE kind = 'lang_excluded'")}
        lang2 = conn.execute("SELECT language FROM records WHERE id = %s", (ids[2],)).fetchone()["language"]
        lab2 = conn.execute("SELECT label, value FROM record_annotations WHERE kind = 'lang' AND record_id = %s", (ids[2],)).fetchone()
    assert exc == {ids[3]: ("src", "es"), ids[1]: ("ai", "de")} and lang2 == "en" and (lab2["label"], lab2["value"]) == ("manual", "en")
    # Kütüphane: dışlananlar varsayılan gizli (exclude), istenince yalnızca onlar
    hid = client.get("/api/records", params={"exclude": "lang_excluded", "page_size": 50}).json()
    only = client.get("/api/records", params={"rel": "lang_excluded", "page_size": 50}).json()
    assert only["total"] == 2 and not ({ids[1], ids[3]} & {x["id"] for x in hid["items"]})
    # tek kayıt: önerinin tersi (Tut), sonra dışla ve geri al
    assert client.post("/api/ai/judge/lang/apply", json={"keys": [str(ids[0])], "action": "exclude"}).json()["changed"] == 1
    assert client.post("/api/languages/exclusions/undo", json={"record_ids": [ids[0]]}).json()["changed"] == 1
    assert client.get("/api/languages/exclusions").json()["excluded"]["n"] == 2
    # ilişki
    st = _run(client, "relation")
    assert list(st["matrix"]) == ["confirm"]
    rel = client.post("/api/ai/judge/relation/apply", json={"decision": "confirm", "min_confidence": 0.9}).json()
    assert rel["changed"] == 1
    with db.connect() as conn:
        assert conn.execute("SELECT status FROM relations WHERE earlier_id = %s", (ids[2],)).fetchone()["status"] == "confirmed"
    # mükerrer (kesin olmayan çift)
    st = _run(client, "dup")
    assert list(st["matrix"]) == ["same"]
    key = f"{min(ids[4], ids[5])}-{max(ids[4], ids[5])}"
    assert key in client.get("/api/ai/judge/dup/items", params={"keys": key}).json()["items"] or st["suggested"] == 1
    d = client.post("/api/ai/judge/dup/apply", json={"decision": "same", "min_confidence": 0.9}).json()
    assert d["changed"] == 1
    with db.connect() as conn:
        ws = {x["work_id"] for x in conn.execute("SELECT work_id FROM records WHERE id = ANY(%s)", (ids[4:6],))}
    assert len(ws) == 1                                                            # aynı esere bağlandı
    assert client.post("/api/ai/judge/dup/apply", json={"decision": "same"}).status_code == 404


def test_static_wiring(client):
    js = client.get("/ai-judge.js").text
    assert "function aiJudge" in js and "/api/ai/judge/" in js
    assert "aiJudge(\"relation\"" in client.get("/relations").text
    assert "aiJudge(\"dup\"" in client.get("/duplicates").text
    assert "aiJudge(\"lang\"" in client.get("/language.js").text
    assert {"lang", "relations", "duplicates"} <= set(client.get("/api/ai").json()["ready"])


def test_invalid_response_gives_no_answers():
    """4.1.1: yanıt uzunluğu sınırında kesilmiş / JSON olmayan yanıttan öğe kurtarılmaz; öğeler yanıtsız kalır."""
    text = '{"results": [{"id": 1, "title": "en", "confidence": 0.9}, {"id": 2, "title": "de", "confidence": 0.8}, {"id": 3, "ti'
    got, invalid = ai_layer.parse(ai_judge.spec("lang"), text, ["1", "2", "3"])
    assert got == {} and invalid
    assert ai_judge.finalize("lang", {"title": "T"}, None)["decision"] == "review"


def test_language_rules():
    r = ai_judge.lang_rule   # (kaynak, fastText, YZ başlık, YZ özet); 2.6.11: yalnızca İngilizce, kaynak etkilemez
    assert r(None, "de", "de", None) == "ex_title_ft" and r("en", "en", "es", "en") == "ex_title"
    assert r(None, "und", "tr", "tr") == "ex_title" and r(None, "tr", "tr", None) == "ex_title_ft"   # Türkçe de dışlanır
    assert r(None, "de", "en", "de") == "ex_abs_ft" and r(None, "en", "en", "de") == "ex_abs"
    assert r(None, "en", "en", "en") == "keep_ft" and r(None, "en", "en", None) == "keep_ft"
    assert r(None, None, "en", "en") == "keep_ft_und" and r(None, "fr", "en", None) == "keep_ft_differs"
    assert r(None, "en", "und", "en") == "keep_ft" and r(None, "en", "und", None) == "undecided"
    assert set(ai_judge.APPLICABLE_CATS) == set(ai_judge.LANG_CATS) - {"undecided"}
    got, _ = ai_layer.parse(ai_judge.spec("lang"), '{"results": [{"id": 1, "title": "ES", "abstract": "en", "confidence": 0.9}]}', ["1"])
    n = ai_judge.normalize("lang", got["1"])
    assert n["title"] == "es" and n["abstract"] == "en" and n["value"] == "en"
    f = ai_judge.finalize("lang", {"title": "T", "abstract": "x" * 100, "detected": "en", "declared": "es"}, got["1"])
    assert f["decision"] == "exclude" and f["data"]["cat"] == "ex_title" and f["data"]["basis"] == "title_abstract"
    assert f["value"] == "es"   # dışlamada İngilizce olmayan dil
    f = ai_judge.finalize("dup", {"a": {"abstract": "x" * 100}, "b": {}}, {"decision": "same", "confidence": 1, "rationale": ""})
    assert f["data"] == {"cat": "same", "basis": "title_only"}
    f = ai_judge.finalize("dup", {"a": {}, "b": {}}, {"decision": "same", "confidence": 0.6, "band": "low", "tier": "upper"})
    assert f["data"]["band"] == "low" and f["data"]["tier"] == "upper"                # katman bilgisi öneride saklanır
    assert "de" not in ai_judge.item_text("lang", {"id": "1", "title": "T", "declared": "en", "detected": "de"}, 300)
    assert ai_judge.prompt_version("lang") != ai_judge.prompt_version("dup")


def test_speed_average(client):
    import api_ai
    p = {"model": "speed-test-model", "cloud": False}
    assert api_ai.speed("lang", p) == {"sec": 2.5, "measured": False}
    api_ai.record_speed("lang", p, 40.0, 20)
    assert api_ai.speed("lang", p) == {"sec": 2.0, "measured": True}
    api_ai.record_speed("lang", p, 60.0, 20)
    assert api_ai.speed("lang", p)["sec"] == round(0.8 * 2.0 + 0.2 * 3.0, 3)
