"""2.6.1: e. adımı yalnızca mevcut kaynaklarla isteğe bağlı (açılır, sonrakileri beklemez); model seçiminde tek kutu."""

from __future__ import annotations

import research


def _rows(**states):
    return {k: {"state": v, "data": {"types": ["existing"]} if k == "sources" else {}} for k, v in states.items()}


def test_keywords_optional_without_new_search():
    rows = _rows(type="done", topic="done", question="done", sources="done")
    steps = {s["key"]: s for s in research.view({"kind": "review"}, rows)}
    kw = steps["keywords"]
    assert kw["optional"] and kw["accessible"] and kw["applicable"]
    assert steps["search"]["accessible"]                                  # e. beklenmez
    assert research.current_step(list(steps.values())) == "search"
    required = [k for k, s in steps.items() if s["ready"] and s["applicable"] and k != "keywords"]
    assert research.summary({"kind": "review"}, rows)["total"] == len(required)   # e. toplamda sayılmaz
    rows["search"] = {"state": "done", "data": {}}
    out = research.save({"kind": "review"}, rows, "keywords",
                        {"groups": [{"concept": "x", "terms": ["sepsis"]}], "query": "sepsis"}, True)
    assert out["state"] == "done" and out["stale"] == []                  # sonraki adımlar güncellenmeli olmaz
    rows["sources"]["data"]["types"] = ["new"]
    kw = {s["key"]: s for s in research.view({"kind": "review"}, rows)}["keywords"]
    assert not kw["optional"]                                            # yeni taramada zorunlu


def test_single_model_control(client):
    js = client.get("/ai-settings.js").text
    assert "datalist" not in js and "Listede yok, elle yaz…" in js and "useList(true)" in js
