"""3.1.12: n. Konu benzerliği (yapay zekâ): gömme vektörleriyle araştırma sorusuna benzerlik; eşiğin altındakiler
yalnızca kullanıcı onayıyla dışlanır (aşama sim, PRISMA: otomatik araçla dışlanan). Ağ yok: gömme sahte."""

from __future__ import annotations

import ai
import api_ai
import research
import topic_sim
from fake_source import article
from helpers import complete_topic, wait_for
from test_v2413 import _put, _to_topic

WORDS = ["machine", "learning", "sepsis", "mice", "fluid", "antibiotic", "lactate", "neural"]


def _fake_embed(p, texts, keep_alive=None):
    """Kelime sayısı vektörü (sahte gömme): ortak kelime çok olan metinler benzer."""
    vecs = [[t.lower().count(w) + 0.01 for w in WORDS] for t in texts]
    return {"vectors": vecs, "input_tokens": None, "output_tokens": None}


def _setup(monkeypatch):
    calls = []

    def emb(p, texts, keep_alive=None):
        calls.append(len(texts))
        return _fake_embed(p, texts)
    monkeypatch.setattr(ai, "embed", emb)
    prov = {"id": "fake", "name": "Sahte", "kind": "openai", "cloud": False, "base_url": "http://x", "model": "chat",
            "enabled": True, "rpm": None, "rpd": None}
    monkeypatch.setattr(api_ai, "provider", lambda pid=None, task=None: dict(prov))
    return calls


def _items():
    return [
        article(1, title="Machine learning for sepsis", abstract="Machine learning predicted sepsis mortality."),
        article(2, title="Neural machine learning in sepsis", abstract="Deep neural learning models for sepsis."),
        article(3, title="Fluid therapy in sepsis", abstract="Fluid and lactate in septic shock; sepsis outcomes."),
        article(4, title="Sepsis in mice", abstract="Mice sepsis model with antibiotic treatment of mice."),
        article(5, title="Antibiotic timing in sepsis", abstract=""),                      # yalnızca başlık
    ]


def _ready(client, db, fake, monkeypatch):
    calls = _setup(monkeypatch)
    pid = _to_topic(client, db, fake, _items())
    r = complete_topic(client, pid, query="sepsis", skip_sim=False)
    assert r["current"] == "topic_ai", r.get("current")
    return pid, calls


def _status(client, pid, **crit):
    crit.setdefault("method", "cosine")   # 4.2.3: bu testler kosinüs eşiğiyle
    crit.setdefault("query", "machine learning sepsis")
    r = client.post(f"/api/research/{pid}/sim/status", json={"criteria": crit})
    assert r.status_code == 200, r.text
    return r.json()


def _run(client, pid, limit=None, **crit):
    crit.setdefault("method", "cosine")
    crit.setdefault("query", "machine learning sepsis")
    r = client.post(f"/api/research/{pid}/sim/run", json={"criteria": crit, "limit": limit})
    assert r.status_code == 200, r.text
    wait_for(lambda: (x := _status(client, pid, **crit)["task"]) is None or x["state"] != "running")
    return _status(client, pid, **crit)


def test_query_text_from_protocol():
    rows = {"topic": {"data": {"topic": "AI in sepsis", "aim": "Summarise models"}},
            "question": {"data": {"question": "Does ML predict sepsis?", "population": "Adults in ICU", "outcome": "Mortality"}}}
    q = research.sim_query_text(rows)
    assert q.startswith("Does ML predict sepsis?") and "Population: Adults in ICU" in q and "Outcome: Mortality" in q
    assert research.sim_work(0.2, False, {"threshold": 0.5}) == ("sim_low", True)
    assert research.sim_work(0.2, True, {"threshold": 0.5, "threshold_title": None}) == (None, False)   # 2. aşamanın eşiği yok
    assert research.sim_work(0.6, False, {"threshold": 0.5}) == (None, False)
    assert research.sim_work(None, False, {"threshold": 0.5}) == (None, False)        # puansız dışlanmaz


def test_pack_and_similarity():
    a = topic_sim.unpack(topic_sim.pack([3.0, 4.0]))
    assert abs(topic_sim.similarity(a, a) - 1.0) < 1e-6
    assert topic_sim.histogram([0.1, 0.11, 0.15], 0.02)[0]["n"] == 2


def test_similarity_step_requires_confirmation(client, db, fake, monkeypatch):
    pid, calls = _ready(client, db, fake, monkeypatch)
    st = _status(client, pid)
    assert st["counts"]["total"] == 5 and st["counts"]["missing"] == 5 and st["provider"]["name"] == "Sahte"
    # puanlar hesaplanmadan tamamlanamaz
    Q = "machine learning sepsis"
    assert _put(client, pid, "topic_ai", {"criteria": {"threshold": 0.5, "query": Q}}).status_code == 422
    # önce 2 eserle dene: kalanlar eksik
    st = _run(client, pid, limit=2)
    assert st["embedded"] == 2
    st = _run(client, pid)
    assert st["embedded"] == 5 and st["counts"]["scored"] == 5 and st["counts"]["missing"] == 0
    n_calls = len(calls)
    _run(client, pid)                                                     # metin değişmedi: yeniden gömülmez
    assert len(calls) == n_calls + 1                                      # yalnızca konu metni
    hi = st["stages"]["abstract"]["samples"]["highest"]                  # 1. aşama: başlık ve özeti olan 4 eser
    scores = sorted((x["score"], x["title"]) for x in hi)
    assert "sepsis" in scores[-1][1].lower() and "machine" in scores[-1][1].lower()
    all_scores = sorted(x["score"] for x in hi)
    th = round(all_scores[1] + 0.001, 3)                                 # eşik üç basamağa yuvarlanır
    st = _status(client, pid, threshold=th)
    assert st["counts"]["excluded"] == sum(x < th for x in all_scores) == 2 and st["counts"]["included"] == 3
    # yalnızca başlığı olan eser 2. aşamada; o aşamanın eşiği seçilmediği için dışlanmaz
    assert {k: st["counts"]["stages"]["title"][k] for k in ("scored", "excluded")} == {"scored": 1, "excluded": 0}
    # onaysız tamamlanamaz; onay sayısı tutmalı
    r = _put(client, pid, "topic_ai", {"criteria": {"threshold": th, "query": Q}})
    assert r.status_code == 422 and "onaylayın" in r.json()["detail"]
    r = _put(client, pid, "topic_ai", {"criteria": {"threshold": th, "query": Q}, "confirm": st["counts"]["excluded"]})
    assert r.status_code == 200, r.text
    with db.connect() as conn:
        ex = conn.execute("""SELECT count(*) AS n FROM research_decisions WHERE project_id = %s AND stage = 'sim'
                             AND decision = 'exclude'""", (pid,)).fetchone()["n"]
        assert ex == st["counts"]["excluded"]
    pr = client.get(f"/api/research/{pid}/prisma").json()["prisma"]
    assert pr["sim_excluded"] == ex and pr["screened"] == 5 - ex           # başlık-özete yalnızca kalanlar
    # karar tek tek değiştirilebilir
    d = client.get(f"/api/research/{pid}/decisions", params={"stage": "sim", "decision": "exclude"}).json()["items"]
    r = client.post(f"/api/research/{pid}/decisions", json={"record_ids": [d[0]["record_id"]], "stage": "sim", "decision": "include"})
    assert r.status_code == 200 and r.json()["excluded"] == ex - 1
    assert client.get(f"/api/research/{pid}/prisma").json()["prisma"]["sim_excluded"] == ex - 1
    # konu metni değişince puanlar güncel sayılmaz
    assert _status(client, pid, query="Fluid therapy")["counts"]["missing"] == 5


def test_skip_writes_no_exclusions(client, db, fake, monkeypatch):
    pid, _ = _ready(client, db, fake, monkeypatch)
    r = _put(client, pid, "topic_ai", {"skipped": True})
    assert r.status_code == 200, r.text
    assert r.json()["current"] != "topic_ai"
    with db.connect() as conn:
        assert conn.execute("SELECT count(*) AS n FROM research_decisions WHERE stage = 'sim'").fetchone()["n"] == 0


def test_backup_skips_embeddings(db, tmp_path):
    import backup
    info = backup.create(db, tmp_path / "b.zip", None, None, False, False)
    assert "work_embeddings" not in info["tables"] and "research_similarity" not in info["tables"]
