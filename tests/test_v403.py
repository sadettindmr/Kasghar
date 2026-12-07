"""4.0.3: görev başına yerel model önerisi (donanım + yüklü Ollama modelleri), YZ kararı kontrol notu, d. sorgu sınırı
1.000 karakter ve yapay zekâ önerisinin sınıra sığdırılması, e. adımında not alanı yok."""

from __future__ import annotations

import ai_advisor
import research

MAC16 = {"cpus": 8, "mem_gb": 7.8, "used_gb": 2.0, "arch": "aarch64", "apple": True, "docker_desktop": True}
TAGS = [
    {"name": "qwen3.5:9b", "size": int(6.1 * 2**30), "details": {"parameter_size": "9.0B", "family": "qwen35"}},
    {"name": "gemma3:4b", "size": int(3.1 * 2**30), "details": {"parameter_size": "3.9B", "family": "gemma3"}},
    {"name": "bge-m3:latest", "size": int(1.1 * 2**30), "details": {"parameter_size": "566.70M", "family": "bert"}},
]


def test_host_memory_and_budget():
    assert ai_advisor.host_memory(MAC16, None) == (16.0, "estimate")          # Docker Desktop: yarısı ayrılır
    assert ai_advisor.host_memory(MAC16, 32) == (32.0, "user")
    native = {**MAC16, "docker_desktop": False, "apple": False, "mem_gb": 31.4}
    assert ai_advisor.host_memory(native, None) == (31.0, "container")
    assert ai_advisor.model_budget(MAC16, 16.0) == 8.1                        # 16 − 4 − 7,8 / 2
    assert ai_advisor.model_budget(MAC16, None) is None


def test_recommend_by_profile_prefers_installed():
    r = ai_advisor.recommend(MAC16, 16.0, TAGS)["tasks"]
    assert r["lang"]["model"] == "gemma3:4b" and r["lang"]["installed"] and "pull" not in r["lang"]
    assert r["keywords"]["model"] == "qwen3.5:9b"                              # büyük görev: belleğe sığan en büyük
    assert r["ta_screen"]["model"] == "gemma3:4b"                              # toplu: pay %75, 9B sığmaz
    assert r["topic_ai"]["model"].startswith("bge-m3") and r["topic_ai"]["installed"]
    assert r["ft_screen"]["ctx"] == 32768 and r["ft_screen"]["model"] == "gemma3:4b" and r["ft_screen"]["better"] == "qwen3:8b"
    assert set(r) == set(ai_advisor.PROFILES)


def test_recommend_without_ollama_or_memory():
    r = ai_advisor.recommend(MAC16, 16.0, None)["tasks"]
    assert not r["lang"]["installed"] and r["lang"]["pull"].startswith("ollama pull ")
    assert r["topic_ai"]["model"] == "bge-m3" and r["topic_ai"]["pull"] == "ollama pull bge-m3"
    assert ai_advisor.recommend({**MAC16, "mem_gb": None}, None, TAGS)["tasks"]["lang"]["model"] is None
    tiny = ai_advisor.recommend({**MAC16, "mem_gb": 2}, 4.0, [])["tasks"]["keywords"]
    assert tiny["model"] and (tiny.get("tight") or tiny["need_gb"] <= 1.6)


def test_current_provider_warnings():
    provs = [{"id": "a", "cloud": True, "model": "x"}, {"id": "b", "cloud": False, "model": "qwen3.5:9b"}]
    r = ai_advisor.recommend(MAC16, 16.0, TAGS, {"keywords": "a", "ft_screen": "b", "lang": "b"}, provs)["tasks"]
    assert r["keywords"]["current"] == "cloud"
    assert r["ft_screen"]["current"] == "too_big"                              # 32k bağlamla 9B 8 GB'a sığmaz
    assert "current" not in r["lang"]                                           # sığıyor (küçük olmasa da uyarı yok)


def test_advice_endpoint_and_hardware_override(client, monkeypatch):
    import api_ai
    monkeypatch.setattr(api_ai, "_ollama_info", lambda c: {"url": "x", "models": TAGS, "version": "0.1", "loaded": []})
    a = client.get("/api/ai/advice").json()
    assert set(a["tasks"]) == set(ai_advisor.PROFILES) and a["ollama"]["version"] == "0.1"
    assert {"cpus", "arch", "host_gb", "host_source"} <= set(a["hardware"])
    a = client.put("/api/ai/hardware", json={"host_mem_gb": 64}).json()
    assert a["hardware"]["host_gb"] == 64 and a["hardware"]["host_source"] == "user"
    assert client.get("/api/ai/advice").json()["hardware"]["host_gb"] == 64      # ayarlarda kalır
    assert client.put("/api/ai/hardware", json={"host_mem_gb": 1}).status_code == 422
    client.put("/api/ai/hardware", json={"host_mem_gb": None})
    monkeypatch.setattr(api_ai, "_ollama_info", lambda c: None)
    assert client.get("/api/ai/advice").json()["ollama"] is None


def test_fit_groups_and_prompt_limit():
    long = [{"concept": "A", "terms": [f"term number {i}" for i in range(40)]}, {"concept": "B", "terms": ["sepsis", "septic shock"]}]
    groups, dropped = research.fit_groups(long, 200)
    assert len(research.build_query(groups)) <= 200 and dropped and groups[1]["terms"] == ["sepsis", "septic shock"]
    assert research.fit_groups([{"concept": "x", "terms": ["a"]}], 200) == ([{"concept": "x", "terms": ["a"]}], [])
    import ai_tasks
    assert "under 1000 characters" in ai_tasks.keywords_prompt({"topic": "x"}, {}, None, 1000)


def test_query_limit_is_1000(client):
    assert research.QUERY_MAX == 1000
    q = "(" + " OR ".join(["sepsis"] * 99) + ")"                               # ~1.000 karakter
    assert 500 < len(q) <= 1000
    research.clean("keywords", {"manual": True, "query": q}, False)
    import api_multi
    import core
    assert api_multi.MultiRequest.model_json_schema()["properties"]["keywords"]["maxLength"] == 1000
    assert core.SearchRequest.model_json_schema()["properties"]["keywords"]["maxLength"] == 1000


def test_sources_step_has_no_note(client):
    assert research.clean("sources", {"types": ["new"], "note": "x"}, True) == {"types": ["new"]}
    js = client.get("/research.js").text
    assert "rsSrcNote" not in js


def test_ai_check_note_on_ai_pages(client):
    assert "function aiCheckNote" in client.get("/common.js").text
    assert "aiCheckNote()" in client.get("/ai-judge.js").text                 # dil, mükerrer, ilişki önerileri
    js = client.get("/research.js").text
    assert js.count("aiCheckNote(") >= 3                                       # anahtar kelime, konu benzerliği, tarama
    assert "aiCheckNote(" in client.get("/").text                   # PRISMA rapor metni
    assert "loadAdvice" in client.get("/ai-settings.js").text
    i18n = client.get("/i18n.js").text
    assert "Yapay zekâ kararları hatalı olabilir: uygulamadan önce kontrol edin." in i18n


def test_stats_pane_skips_empty_sections(client):
    js = client.get("/research.js").text
    assert "pane.replaceChildren(...[" in js and "sideExtra].filter(Boolean));" in js
