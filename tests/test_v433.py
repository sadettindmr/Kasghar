"""4.3.3 (v4 Faz 7, ilk bölüm): p. adımında aktif öğrenme (sıralama, durma kuralı), yapay zekâ ikinci gözden geçiren."""
from __future__ import annotations

import numpy as np

import active_learning as al
from test_v246 import _to_screening


# --- saf işlevler -----------------------------------------------------------------------------------------------------

def test_fit_score_and_calibrate_rank_positives_first():
    rng = np.random.default_rng(1)
    pos = rng.normal([2, 0], 0.3, (6, 2))
    neg = rng.normal([0, 2], 0.3, (20, 2))
    X = np.vstack([pos, neg])
    y = [True] * 6 + [False] * 20
    m = al.fit(X, y)
    s = al.score(X, m)
    assert s[:6].min() > s[6:].max()
    p = al.prob(s, al.calibrate(s, y))
    assert ((p >= 0) & (p <= 1)).all() and p[:6].mean() > 0.5 > p[6:].mean()
    # boyuttan az örnek (ikili çözüm) de çalışır
    Xw = rng.normal(0, 1, (8, 50))
    yw = [True] * 4 + [False] * 4
    Xw[:4] += 1.5
    sw = al.score(Xw, al.fit(Xw, yw))
    assert sw[:4].mean() > sw[4:].mean()


def test_streak_and_stopping_rule():
    assert al.streak_needed(100) == 20 and al.streak_needed(1000) == 50 and al.streak_needed(5000) == 100
    assert al.streak_needed(7) == 7
    assert al.streak(["exclude", "exclude", "include", "exclude"]) == 2 and al.streak([]) == 0
    st = al.stopping(100, 40, ["exclude"] * 20, 2, 2, 0.4)
    assert st["met"] and st["needed"] == 20 and st["est_remaining"] == 0.4
    assert not al.stopping(100, 40, ["exclude"] * 19 + ["include"], 0, 0, None)["met"]
    assert not al.stopping(100, 40, ["exclude"] * 30, 2, 1, None)["met"]       # altın set bulunmadan durulmaz
    assert not al.stopping(100, 0, ["exclude"] * 30, 0, 0, None)["met"]        # karar bekleyen yok


# --- akış ---------------------------------------------------------------------------------------------------------------

def _embed(client, db, pid, model, n_pos):
    """p. adaylarından ilk n_pos eser "ilgili" yönde, kalanlar "ilgisiz" yönde vektör alır."""
    rids = [x["record_id"] for x in _undecided(client, pid, "id")["items"]]
    with db.connect() as conn:
        works = [r["work_id"] for r in conn.execute(
            "SELECT DISTINCT work_id FROM records WHERE id = ANY(%s) ORDER BY work_id", (rids,))]
        for i, w in enumerate(works):
            v = np.array([1.0, 0.1 * (i % 3)] if i < n_pos else [0.1 * (i % 3), 1.0], dtype=np.float32)
            conn.execute("""INSERT INTO work_embeddings (work_id, model, text_hash, vec) VALUES (%s, %s, 'x', %s)
                            ON CONFLICT DO NOTHING""", (w, model, v.tobytes()))
        conn.commit()
    return works


def _undecided(client, pid, order="active"):
    return client.get(f"/api/research/{pid}/screen/ta/items", params={"filter": "undecided", "order": order,
                                                                      "page_size": 50}).json()


def test_active_ranking_stop_and_no_bulk_ai(client, db, fake):
    pid = _to_screening(client, db, fake, n=14)
    base = f"/api/research/{pid}/screen/ta"
    st = client.get(f"{base}/active").json()
    assert st["mode"] == "order" and st["n_pos"] == 0 and not st["stop"]["met"]
    model = st["model"]
    works = _embed(client, db, pid, model, 6)
    with db.connect() as conn:
        rid = {r["work_id"]: r["id"] for r in conn.execute("SELECT id, work_id FROM records WHERE work_id = ANY(%s)", (works,))}
    # soğuk başlangıç: etiket yok, sıra eser sırası
    r = _undecided(client, pid)
    assert r["order"] == "active" and r["mode"] == "order" and r["total"] == 14
    # 3 ilgili + 3 ilgisiz kararla model eğitilir
    for w in works[:3]:
        assert client.post(f"{base}/decide", json={"record_ids": [rid[w]], "decision": "include"}).status_code == 200
    for w in works[-3:]:
        assert client.post(f"{base}/decide", json={"record_ids": [rid[w]], "decision": "exclude", "reason": "population"}).status_code == 200
    r = _undecided(client, pid)
    assert r["mode"] == "active" and r["total"] == 8
    probs = [x["al_prob"] for x in r["items"]]
    assert probs == sorted(probs, reverse=True)
    top3 = {x["record_id"] for x in r["items"][:3]}
    assert top3 == {rid[w] for w in works[3:6]}                    # "ilgili" yöndekiler önce
    st = client.get(f"{base}/active").json()
    assert st["mode"] == "active" and st["n_pos"] == 3 and st["n_neg"] == 3 and st["embedded"] == 14
    assert 1.0 < st["est_remaining"] < 6.0
    # eklenme sırası seçilebilir
    assert "al_prob" not in (_undecided(client, pid, "id")["items"][0])
    # durma kuralı sağlanmadan dışlanmaz
    assert client.post(f"{base}/active/stop", json={"confirm": 8}).status_code == 409
    # küçük havuzda gereken seri havuz kadar: denemek için en az seriyi 3'e indiriyoruz
    import active_learning
    old = active_learning.STREAK_MIN
    active_learning.STREAK_MIN = 3
    try:
        for w in works[3:6]:
            client.post(f"{base}/decide", json={"record_ids": [rid[w]], "decision": "include"})
        for w in works[6:8]:
            client.post(f"{base}/decide", json={"record_ids": [rid[w]], "decision": "exclude", "reason": "population"})
        st = client.get(f"{base}/active").json()["stop"]
        assert not st["met"] and st["streak"] == 2 and st["needed"] == 3
        client.post(f"{base}/decide", json={"record_ids": [rid[works[8]]], "decision": "exclude", "reason": "population"})
        st = client.get(f"{base}/active").json()["stop"]
        assert st["met"] and st["undecided"] == 2
        assert client.post(f"{base}/active/stop", json={"confirm": 1}).status_code == 409    # sayı onaydakiyle aynı olmalı
        r = client.post(f"{base}/active/stop", json={"confirm": 2})
        assert r.status_code == 200, r.text
        assert r.json()["changed"] == 2 and r.json()["undecided"] == 0
    finally:
        active_learning.STREAK_MIN = old
    with db.connect() as conn:
        rows = conn.execute("""SELECT reason, by_user FROM research_decisions WHERE project_id = %s AND stage = 'ta'
                               AND reason = 'stopped'""", (pid,)).fetchall()
    assert len(rows) == 2 and all(x["by_user"] for x in rows)
    # yapay zekâ önerileri p.'de toplu uygulanmaz
    assert client.post(f"/api/research/{pid}/ai/screen/ta/apply", json={"decision": "exclude"}).status_code == 422


def test_ui_wiring(client):
    js = client.get("/research.js").text
    assert "/screen/ta/active" in js and "order=active" in js and "noBulk" in js and 'k !== "stopped"' in js
