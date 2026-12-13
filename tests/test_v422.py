"""4.2.2: n. Konu benzerliğinde iki aşamalı eleme (1. başlık ve özeti olanlar, 2. yalnızca başlığı olanlar; aşama
başına eşik); puanı olmayan ya da değerlendirilemeyen eser (metni yok, gömülemedi, henüz hesaplanmadı) havuzda kalır."""

from __future__ import annotations

import ai
import api_topic_sim
import research
from fake_source import article
from helpers import complete_topic, wait_for
from test_v2413 import _put, _to_topic
from test_v3112 import _fake_embed, _setup

Q = "machine learning sepsis"


def _items():
    return [
        article(1, title="Machine learning for sepsis", abstract="Machine learning predicted sepsis mortality."),
        article(2, title="Fluid therapy in sepsis", abstract="Fluid and lactate in septic shock; sepsis outcomes."),
        article(3, title="Sepsis in mice", abstract="Mice sepsis model with antibiotic treatment of mice."),
        article(4, title="Machine learning sepsis alerts", abstract=""),                # yalnızca başlık
        article(5, title="Antibiotic timing in sepsis", abstract=""),                   # yalnızca başlık
        article(6, title="Sepsis poison lactate", abstract="Sepsis poison text that the provider rejects."),
    ]


def test_work_without_text_is_not_embedded(db):
    """Başlığı da özeti de olmayan eser gömülmez (puansız kalır), "(untitled)" diye puanlanıp dışlanmaz."""
    import topic_sim

    class Conn:
        def execute(self, sql, params):
            return [{"work_id": 1, "title": "", "abstract": None}, {"work_id": 2, "title": "T", "abstract": ""},
                    {"work_id": 3, "title": "", "abstract": "Only abstract"}]
    assert topic_sim.work_texts(Conn(), [1, 2, 3]) == {2: ("T", True), 3: ("Only abstract", False)}


def _status(client, pid, **crit):
    crit.setdefault("method", "cosine")   # 4.2.3: bu testler kosinüs eşiğiyle
    crit.setdefault("query", Q)
    r = client.post(f"/api/research/{pid}/sim/status", json={"criteria": crit})
    assert r.status_code == 200, r.text
    return r.json()


def test_criteria_and_rule():
    c = research.sim_criteria({"threshold": 0.5, "threshold_title": "0.3"})
    assert (c["threshold"], c["threshold_title"]) == (0.5, 0.3)
    assert research.sim_work(0.4, False, c) == ("sim_low", True)
    assert research.sim_work(0.4, True, c) == (None, False)                     # 2. aşamanın eşiğinin üstünde
    assert research.sim_work(0.2, True, c) == ("sim_low_title", True)
    assert research.sim_work(None, True, c) == (None, False)                    # puansız: havuzda kalır
    # 4.2.2 öncesi kayıt: keep_sparse kapalıysa aynı eşik iki aşamaya
    assert research.sim_criteria({"threshold": 0.5, "keep_sparse": False})["threshold_title"] == 0.5
    assert research.sim_criteria({"threshold": 0.5})["threshold_title"] is None
    assert research.sim_work(0.1, True, research.sim_criteria({"threshold": 0.5})) == (None, False)
    assert "sim_low_title" in research.SIM_REASONS
    assert research.prisma_line("sim", "sim_low_title")[:2] == ("screening", "topic_ai")


def test_two_stages_and_unscored_stay(client, db, fake, monkeypatch):
    _setup(monkeypatch)

    def emb(p, texts, keep_alive=None):   # "poison" içeren metni sağlayıcı reddeder (toplu istek de başarısız olur)
        if any("poison" in t for t in texts):
            raise ai.AIError("rejected")
        return _fake_embed(p, texts)
    monkeypatch.setattr(ai, "embed", emb)
    monkeypatch.setattr(api_topic_sim.time, "sleep", lambda s: None)
    pid = _to_topic(client, db, fake, _items())
    assert complete_topic(client, pid, query="sepsis", skip_sim=False)["current"] == "topic_ai"
    r = client.post(f"/api/research/{pid}/sim/run", json={"criteria": {"query": Q, "method": "cosine"}})
    assert r.status_code == 200, r.text
    wait_for(lambda: (x := _status(client, pid)["task"]) is None or x["state"] != "running")
    st = _status(client, pid)
    cn = st["counts"]
    # gömülemeyen eser atlandı, diğerleri puanlandı; puansız eser havuzda
    assert cn["total"] == 6 and cn["scored"] == 5 and cn["missing"] == 1
    assert cn["stages"]["abstract"]["scored"] == 3 and cn["stages"]["title"]["scored"] == 2
    ab = sorted(x["score"] for x in st["stages"]["abstract"]["samples"]["highest"])
    ti = sorted(x["score"] for x in st["stages"]["title"]["samples"]["highest"])
    # eşik seçilmeden tamamlanamaz
    r = _put(client, pid, "topic_ai", {"criteria": {"query": Q, "method": "cosine"}})
    assert r.status_code == 422 and "En az bir aşamanın" in r.json()["detail"]
    th, tt = round(ab[0] + 0.001, 3), round(ti[0] + 0.001, 3)
    st = _status(client, pid, threshold=th, threshold_title=tt)
    cn = st["counts"]
    assert cn["stages"]["abstract"]["excluded"] == 1 and cn["stages"]["title"]["excluded"] == 1
    assert cn["excluded"] == 2 and cn["included"] == 4                         # puansız eser kalanlarda
    crit = {"query": Q, "threshold": th, "threshold_title": tt}
    r = _put(client, pid, "topic_ai", {"criteria": crit, "confirm": 2})
    assert r.status_code == 200, r.text                                        # puansız eser tamamlamayı engellemez
    with db.connect() as conn:
        rows = conn.execute("""SELECT reason FROM research_decisions WHERE project_id = %s AND stage = 'sim'
                               AND decision = 'exclude' ORDER BY reason""", (pid,)).fetchall()
        assert [x["reason"] for x in rows] == ["sim_low", "sim_low_title"]
        n = conn.execute("""SELECT count(*) AS n FROM research_pool WHERE project_id = %s AND state <> 'out'""",
                         (pid,)).fetchone()["n"]
    assert n == 4

