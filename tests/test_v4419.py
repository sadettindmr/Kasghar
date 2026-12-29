"""4.4.19: z. Makale yazımında atıf denetimi — atıflı cümle × kaynak çiftleri yapay zekâya sorulur (destekliyor /
kısmen / desteklemiyor / belirsiz; destekleyen yargının alıntısı kaynakta yoksa belirsiz), sonuç bölüm metninin
imzasıyla saklanır (metin değişince eskir), metne kendiliğinden dokunulmaz; kullanıcı atıfı kaldırır ya da uygun sayar.
Ağ yok: dil modeli sahte."""

from __future__ import annotations

import json
import re

import pytest

import ai
import cite_check
from helpers import wait_for
from test_v3112 import _fake_embed
from test_v444 import _to_writing_original


# --- saf kurallar ---------------------------------------------------------------------------------------------------
def test_sentences_pairs_and_remove():
    text = ("Sepsis is common [1]. Models, e.g. gradient boosting, were used by Smith et al. [2, 3]. "
            "Accuracy was 0.85 in one cohort [4–6].\nNo citation here.")
    ss = cite_check.sentences(text)
    assert ss[1].startswith("Models, e.g. gradient") and ss[1].endswith("[2, 3].") and len(ss) == 4
    ps = cite_check.pairs(text, 5)                                     # 6 listede yok: sayılmaz
    assert [(p["n"]) for p in ps] == [1, 2, 3, 4, 5]
    assert cite_check.claim(ss[1]) == "Models, e.g. gradient boosting, were used by Smith et al."
    assert cite_check.remove_number("A [1–3].", 2) == "A [1, 3]."
    assert cite_check.remove_number("A [2].", 2) == "A."
    assert cite_check.remove_number("Smith et al. [2].", 2) == "Smith et al."
    new, sent = cite_check.remove(text, ss[0], 1)
    assert sent == "Sepsis is common." and new.startswith("Sepsis is common. Models")
    assert cite_check.remove(text, "Not in the text [1].", 1) is None
    # alıntısı doğrulanmayan "destekliyor" belirsize düşer
    sp = cite_check.spec()
    it = cite_check.item("c0", ss[0], {"n": 1, "title": "Sepsis epidemiology", "abstract": "Sepsis is a common cause "
                                       "of death."}, [])
    r = sp.item and {"verdict": "supported", "quote": "invented words"}
    from ai_layer import apply_quotes
    assert apply_quotes(sp, dict(r), it["sources"])["verdict"] == "unclear"
    assert apply_quotes(sp, {"verdict": "supported", "quote": "a common cause of death"}, it["sources"])["verdict"] == "supported"
    c = cite_check.counts([{"verdict": "supported"}, {"verdict": None}, {"verdict": "partial", "dismissed": True}])
    assert c["supported"] == 1 and c["error"] == 1 and c["partial"] == 1 and c["dismissed"] == 1


# --- akış -----------------------------------------------------------------------------------------------------------
@pytest.fixture
def fake_ai(client, monkeypatch):
    calls = []

    def generate(p, prompt, system=None, max_tokens=512, temperature=0.2, json_mode=False, keep_alive=None, schema=None):
        if "You check citations" in (system or ""):
            res = []
            for block in re.split(r"\n\n(?=\[id )", prompt):
                m = re.search(r"\[id (\w+)\]\nClaim: .*\nReference \[(\d+)\]: (.+?)(?: \(|\n)", block)
                if not m:
                    continue
                calls.append(("cite", m.group(2)))
                if m.group(2) == "1":
                    res.append({"id": m.group(1), "verdict": "supported", "quote": m.group(3)[:20], "reason": "ok"})
                else:
                    res.append({"id": m.group(1), "verdict": "not_supported", "quote": None,
                                "reason": "The reference is about another topic."})
            return {"text": json.dumps({"results": res}), "input_tokens": 5, "output_tokens": 5}
        calls.append(("write", re.search(r"Section to write: (\S+)", prompt).group(1)))
        return {"text": "Sepsis is common [1]. Mortality was high in cohorts [1, 2].", "input_tokens": 5,
                "output_tokens": 5}
    monkeypatch.setattr(ai, "generate", generate)
    monkeypatch.setattr(ai, "embed", lambda p, texts, keep_alive=None: _fake_embed(p, texts))
    monkeypatch.setattr(ai, "unload", lambda p: None)
    view = client.post("/api/ai/providers", json={"values": {"preset": "ollama", "model": "fake-checker"}}).json()
    pid_ = next(p["id"] for p in view["providers"] if p["model"] == "fake-checker")
    old = view["default"]
    client.put("/api/ai/routing", json={"default": pid_, "tasks": {}, "upper": {}})
    yield calls
    client.put("/api/ai/routing", json={"default": old if old != pid_ else None, "tasks": {}, "upper": {}})
    client.delete(f"/api/ai/providers/{pid_}")


def test_cite_check_flow(client, db, fake, fake_ai):
    pid = _to_writing_original(client, db, fake)
    wb = f"/api/research/{pid}/writing"
    assert client.post(f"{wb}/cite-check", json={}).status_code == 409             # henüz yazılmış bölüm yok
    client.put(f"{wb}/study", json={"guideline": "strobe", "fields": {"r_main": "Among 412 patients mortality was 23%."}})
    assert client.post(f"{wb}/run", json={"refs": 5, "sections": ["introduction", "discussion"]}).status_code == 200
    wait_for(lambda: (client.get(wb).json()["task"] or {}).get("state") not in (None, "running"))
    v = client.get(wb).json()
    assert v["cite_pairs"] == 6 and v["cite_provider"]["model"] == "fake-checker"
    intro_text = next(x for x in v["sections"] if x["key"] == "introduction")["text"]

    r = client.post(f"{wb}/cite-check", json={})
    assert r.status_code == 200 and r.json()["pairs"] == 6
    wait_for(lambda: (client.get(wb).json()["cite_task"] or {}).get("state") not in (None, "running"))
    v = client.get(wb).json()
    assert v["cite_task"]["result"]["flagged"] == 2, v["cite_task"]
    intro = next(x for x in v["sections"] if x["key"] == "introduction")
    c = intro["cite"]
    assert c["pairs"] == 3 and c["counts"]["supported"] == 2 and c["counts"]["not_supported"] == 1 and not c["stale"]
    assert [(x["n"], x["verdict"]) for x in c["items"]] == [(2, "not_supported")]   # yalnızca sorunlular gösterilir
    assert intro["text"] == intro_text                                               # metne dokunulmadı
    n_cite = sum(1 for k, _ in fake_ai if k == "cite")
    assert n_cite == 3                                     # iki bölümde aynı cümleler: önbellek yeniden sormaz

    # yeniden denetim: önbellekten, yeni istek yok
    client.post(f"{wb}/cite-check", json={"sections": ["introduction"]})
    wait_for(lambda: (client.get(wb).json()["cite_task"] or {}).get("state") not in (None, "running"))
    assert sum(1 for k, _ in fake_ai if k == "cite") == n_cite

    # uygun say / geri al
    i = c["items"][0]["i"]
    assert client.post(f"{wb}/introduction/cite", json={"i": i, "action": "dismiss"}).status_code == 200
    c2 = next(x for x in client.get(wb).json()["sections"] if x["key"] == "introduction")["cite"]
    assert c2["counts"]["dismissed"] == 1 and c2["items"][0]["dismissed"] is True
    client.post(f"{wb}/introduction/cite", json={"i": i, "action": "undismiss"})

    # onaylı bölümde kaldırma yok
    client.put(f"{wb}/discussion", json={"status": "approved"})
    di = next(x for x in client.get(wb).json()["sections"] if x["key"] == "discussion")["cite"]["items"][0]["i"]
    assert client.post(f"{wb}/discussion/cite", json={"i": di, "action": "remove"}).status_code == 409

    # kaldırma: yalnızca o numara çıkar, denetim güncel kalır
    r = client.post(f"{wb}/introduction/cite", json={"i": i, "action": "remove"})
    assert r.status_code == 200 and r.json()["text"] == "Sepsis is common [1]. Mortality was high in cohorts [1]."
    c3 = next(x for x in client.get(wb).json()["sections"] if x["key"] == "introduction")["cite"]
    assert not c3["stale"] and c3["pairs"] == 2 and c3["items"] == []
    with db.connect() as conn:
        ev = [r["action"] for r in conn.execute("SELECT action FROM research_events WHERE project_id = %s", (pid,))]
    assert {"cite_check_run", "cite_check_done", "cite_dismiss", "cite_remove"} <= set(ev)

    # metin elle değişince denetim eskir; eskimiş denetimde kaldırma yok
    client.put(f"{wb}/introduction", json={"text": "Sepsis is common [2]."})
    c4 = next(x for x in client.get(wb).json()["sections"] if x["key"] == "introduction")["cite"]
    assert c4["stale"] is True
