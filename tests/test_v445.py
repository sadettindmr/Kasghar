"""4.4.5: ü. Yanlılık riski (PROBAST+AI / PROBAST): araç tanımları (soru sayıları), değerlendirmenin doğrulanması, alan
önerisi ve genel yargı kuralı; dahil edilen eserler üzerinde eser başına değerlendirme, araç başına ayrı saklama, adımın
tamamlanma koşulu, CSV, yazım için olgu metni ve Table 3, yedek / çöp kapsamı. Ağ yok."""

from __future__ import annotations

import pytest

import backup
import probast
import research
import trash


def _put(client, pid, step, data, complete=True):
    return client.put(f"/api/research/{pid}/steps/{step}", json={"data": data, "complete": complete})


# --- saf kurallar ---------------------------------------------------------------------------------------------------

def _n(tool, part):
    p = next(x for x in probast.TOOLS[tool]["parts"] if x["key"] == part)
    return len([q for d in p["domains"] for q in d["questions"]])


def test_tools_question_counts():
    assert _n("probast_ai", "dev") == 16 and _n("probast_ai", "eval") == 18   # PROBAST+AI: 34 sinyal sorusu
    assert _n("probast", "rob") == 20                                           # PROBAST-2019
    for t in probast.TOOLS.values():   # uygulanabilirlik yalnızca ilk üç alanda
        for p in t["parts"]:
            assert [d["key"] for d in p["domains"]] == ["d1", "d2", "d3", "d4"]
            assert [bool(d["app"]) for d in p["domains"]] == [True, True, True, False]
    rob = probast.TOOLS["probast"]["parts"][0]
    assert [q["id"] for q in probast.questions("probast", "val", rob["domains"][3])] == \
           ["4.1", "4.2", "4.3", "4.4", "4.6", "4.7"]   # 4.5, 4.8, 4.9 yalnızca geliştirmede
    assert [p["key"] for p in probast.parts("probast_ai", "both")] == ["dev", "eval"]
    assert [p["key"] for p in probast.parts("probast_ai", "eval")] == ["eval"] and probast.parts("probast_ai", None) == []
    assert probast.definition("bogus")["key"] == "probast_ai"
    import writing   # yazımda yanlılık riski bölümleri bu olgularla, Table 3 sonuç bölümünde
    sec = {x["key"]: x for x in writing.REVIEW_SECTIONS}
    assert "rob" in sec["m_rob"]["facts"] and sec["r_rob"]["facts"] == ("rob", "figures") and writing.REVIEW_TABLES["r_rob"] == ["rob", "fig_rob"]


def test_suggest_and_combine():
    assert probast.suggest([None, None]) is None
    assert probast.suggest(["Y", "PY", "NA"]) == "low"
    assert probast.suggest(["Y", "NI"]) == "unclear" and probast.suggest(["Y", None]) == "unclear"
    assert probast.suggest(["Y", "PN", "NI"]) == "high"
    assert probast.combine(["low", "low", "low", "low"]) == "low"
    assert probast.combine(["low", "unclear", "low", "low"]) == "unclear"
    assert probast.combine(["unclear", "high", "low", "low"]) == "high"
    assert probast.combine(["low", None, "low", "low"]) is None and probast.combine([]) is None


def _full(part, rob="low", app="low", d4="low"):
    j = {f"{part}.d{i}": rob for i in (1, 2, 3)}
    j |= {f"{part}.d{i}.app": app for i in (1, 2, 3)}
    j[f"{part}.d4"] = d4
    return j


def test_clean_and_summarize():
    d = probast.clean("probast_ai", {"type": "dev", "model": "  LR  model ", "eval_kinds": ["external", "x"],
                                     "answers": {"dev.1.1": "Y", "dev.4.5": "N", "dev.9.9": "Y", "eval.1.1": "maybe"},
                                     "notes": {"dev.d4": " small sample ", "zz": "x"},
                                     "judge": {**_full("dev"), "dev.d4.app": "low", "dev.d1": "bogus"}})
    assert d["model"] == "LR model" and d["eval_kinds"] == ["external"]
    assert d["answers"] == {"dev.1.1": "Y", "dev.4.5": "N"} and d["notes"] == {"dev.d4": "small sample"}
    assert "dev.d1" not in d["judge"] and "dev.d4.app" not in d["judge"]          # analizde uygulanabilirlik yok
    s = probast.summarize("probast_ai", d)
    assert not s["complete"] and s["missing"] == 1 and s["parts"]["dev"]["computed_rob"] is None
    assert s["parts"]["dev"]["domains"]["d4"]["suggest"] == "high"               # 4.5 hayır
    d["judge"]["dev.d1"] = "low"
    s = probast.summarize("probast_ai", d)
    assert s["complete"] and s["parts"]["dev"]["rob"] == "low" and s["questions"] == 16 and s["answered"] == 2
    assert "eval" not in s["parts"]
    # genel yargının gerekçeli değişikliği; gerekçesiz değişiklik reddedilir
    with pytest.raises(probast.RobError):
        probast.clean("probast_ai", {**d, "override": {"dev.rob": {"level": "high", "reason": "  "}}})
    d2 = probast.clean("probast_ai", {**d, "judge": {**d["judge"], "dev.d4": "high"},
                                      "override": {"dev.rob": {"level": "low", "reason": "Large data, bootstrap"}}})
    s = probast.summarize("probast_ai", d2)
    assert s["parts"]["dev"]["computed_rob"] == "high" and s["parts"]["dev"]["rob"] == "low"
    assert s["parts"]["dev"]["override_rob"]
    c = probast.counts("probast_ai", [s, probast.summarize("probast_ai", None)])
    assert c["dev"]["overall.rob"] == {"low": 1, "high": 0, "unclear": 0} and c["dev"]["d4.rob"]["high"] == 1
    # PROBAST-2019: tür "val" iken yalnızca geliştirme soruları sayılmaz; eval_kinds yok
    v = probast.clean("probast", {"type": "val", "eval_kinds": ["internal"], "judge": _full("rob")})
    assert v["eval_kinds"] == [] and probast.summarize("probast", v)["questions"] == 17


def test_backup_and_trash_cover_table():
    assert "research_rob" in backup.TABLE_ORDER and "research_rob" not in backup.DERIVED
    assert "research_rob" in {t for t, _ in trash.RECORD_TABLES} and "research_rob" in {t for t, _ in trash.RESTORE_ORDER}
    assert "assessments" in backup.RETIRED and "assessments" not in backup.TABLE_ORDER
    letters = {k: (l, ph, kinds) for k, l, _, ph, kinds, _ in research.STEPS}
    keys = [s[0] for s in research.STEPS]
    assert letters["rob"] == ("ü", 5, research.REVIEW) and keys.index("rob") == keys.index("charms") + 1


def pass_rob(client, pid) -> dict:
    """ü. adımını geçer (sonraki adımları sınayan testler için): her dahil edilen eser yalnızca değerlendirme, düşük."""
    for w in client.get(f"/api/research/{pid}/rob").json()["works"]:
        assert client.put(f"/api/research/{pid}/rob/{w['work_id']}",
                          json={"data": {"type": "eval", "judge": _full("eval")}}).status_code == 200
    r = _put(client, pid, "rob", {})
    assert r.status_code == 200, r.text
    return r.json()


# --- akış ---------------------------------------------------------------------------------------------------------

def _to_rob(client, db, fake):
    from test_v441 import _to_charms
    pid, rids = _to_charms(client, db, fake)
    r = _put(client, pid, "charms", {})
    assert r.status_code == 200, r.text
    assert r.json()["current"] == "rob", r.json()["current"]
    return pid, rids


def test_rob_flow(client, db, fake):
    from api_probast import writing_facts
    pid, rids = _to_rob(client, db, fake)
    base = f"/api/research/{pid}/rob"
    v = client.get(base).json()
    assert v["tool"] == "probast_ai" and len(v["works"]) == 2 and v["complete"] == 0
    assert {t["key"] for t in v["tools"]} == {"probast_ai", "probast"}
    assert [p["key"] for p in v["definition"]["parts"]] == ["dev", "eval"]
    w = {x["rid"]: x["work_id"] for x in v["works"]}
    wa, wb = w[rids[0]], w[rids[1]]
    # tamamlanmamış değerlendirmeyle adım tamamlanmaz
    r = _put(client, pid, "rob", {"tool": "probast_ai"})
    assert r.status_code == 422 and "2 eserin" in r.json()["detail"], r.text
    # dahil edilmeyen eser 404; gerekçesiz genel yargı değişikliği 422
    with db.connect() as conn:
        wx = conn.execute("SELECT work_id FROM records WHERE id = %s", (rids[2],)).fetchone()["work_id"]
    assert client.put(f"{base}/{wx}", json={"data": {"type": "dev"}}).status_code == 404
    bad = {"type": "dev", "judge": _full("dev"), "override": {"dev.rob": {"level": "high", "reason": ""}}}
    assert client.put(f"{base}/{wa}", json={"data": bad}).status_code == 422
    # a: geliştirme + değerlendirme; analiz yüksek (değerlendirmede)
    da = {"type": "both", "model": "LR", "eval_kinds": ["internal"], "answers": {"eval.4.1": "N", "dev.1.1": "Y"},
          "notes": {"eval.d4": "Only apparent performance."}, "judge": {**_full("dev"), **_full("eval", d4="high")}}
    r = client.put(f"{base}/{wa}", json={"data": da}).json()
    assert r["summary"]["complete"] and r["summary"]["parts"]["eval"]["rob"] == "high"
    assert r["summary"]["parts"]["eval"]["domains"]["d4"]["suggest"] == "high"
    # b: yalnızca değerlendirme, eksik
    r = client.put(f"{base}/{wb}", json={"data": {"type": "eval", "judge": _full("eval")}}).json()
    assert r["summary"]["complete"]
    r = client.put(f"{base}/{wb}", json={"data": {"type": "eval", "judge": {"eval.d1": "low"}}}).json()
    assert not r["summary"]["complete"] and r["summary"]["missing"] == 6
    r = _put(client, pid, "rob", {"tool": "probast_ai"})
    assert r.status_code == 422 and "1 eserin" in r.json()["detail"]
    client.put(f"{base}/{wb}", json={"data": {"type": "eval", "judge": _full("eval", rob="unclear")}})
    # araç başına ayrı saklanır: PROBAST'a geçince değerlendirme yok, geri dönünce aynı
    assert _put(client, pid, "rob", {"tool": "probast"}, complete=False).status_code == 200
    v = client.get(base).json()
    assert v["tool"] == "probast" and all(x["assessment"] is None for x in v["works"])
    assert _put(client, pid, "rob", {"tool": "probast"}).status_code == 422
    assert _put(client, pid, "rob", {"tool": "probast_ai"}, complete=False).status_code == 200
    v = client.get(base).json()
    assert v["complete"] == 2 and v["counts"]["eval"]["overall.rob"] == {"low": 0, "high": 1, "unclear": 1}
    # tamamlama: sayılar adımın verisinde
    r = _put(client, pid, "rob", {"tool": "probast_ai", "note": "Two reviewers"})
    assert r.status_code == 200, r.text
    st = {s["key"]: s for s in r.json()["steps"]}["rob"]
    assert st["state"] == "done" and st["data"]["counts"] == {**st["data"]["counts"], "works": 2, "complete": 2,
                                                             "incomplete": 0}
    assert st["data"]["tool"] == "probast_ai" and r.json()["current"] == "refpool"
    # CSV: eser ve bölüm başına satır, yargılar İngilizce
    csv = client.get(f"/api/research/{pid}/rob.csv")
    assert csv.status_code == 200 and "PROBAST+AI (2025)" in csv.text and "Only apparent performance." in csv.text
    assert csv.text.count("\n") == 1 + 3   # başlık + a (iki bölüm) + b (bir bölüm)
    # yazım için olgu metni ve Table 3: numaralar referans listesinden
    with db.connect() as conn:
        _, rows = __import__("api_research")._load(conn, pid)
        text, table = writing_facts(conn, pid, rows, [{"work_id": wa, "n": 7, "role": "included"}])
    assert "PROBAST+AI (2025)" in text and "Studies assessed: 2 of 2" in text and "[7]" in text
    assert "Model evaluation (risk of bias)" in text and "high 1" in text
    assert table["title"].startswith("Table 3.") and len(table["rows"]) == 3
    assert sum(r[0].endswith("[7]") for r in table["rows"]) == 2 and any("High" in r for r in table["rows"])


def test_rob_step_locked_and_empty(client, db, fake):
    from test_v441 import _to_charms
    pid, rids = _to_charms(client, db, fake)
    v = client.get(f"/api/research/{pid}/rob").json()
    assert v["accessible"] is False
    assert client.put(f"/api/research/{pid}/rob/{v['works'][0]['work_id']}", json={"data": {"type": "dev"}}).status_code == 409
    assert _put(client, pid, "charms", {}).json()["current"] == "rob"
    wid = client.get(f"/api/research/{pid}/rob").json()["works"][0]["work_id"]
    r = client.put(f"/api/research/{pid}/rob/{wid}", json={"data": {"type": "dev"}}).json()
    assert r["assessment"]["type"] == "dev"
    r = client.put(f"/api/research/{pid}/rob/{wid}", json={"data": {}}).json()
    assert r["assessment"] is None
    with db.connect() as conn:
        assert conn.execute("SELECT count(*) AS n FROM research_rob WHERE project_id = %s", (pid,)).fetchone()["n"] == 0
