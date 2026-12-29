"""4.4.8: yapay zekâ öneri penceresinde "Tümünü onayla / reddet": süzgece uyan bütün öneriler tek onayla; sunucu bir
istekte en çok APPLY_MAX öneri uygular ve kalanı "remaining" ile bildirir (arayüz yeniden ister)."""

from __future__ import annotations

import json
import re
from pathlib import Path

from psycopg.types.json import Jsonb

import api_ai_judge
from fake_source import article
from helpers import run_search


def _setup(client, db, fake, n=8):
    fake.reset([article(i, doi=None) for i in range(1, n + 1)])
    run_search(client)
    with db.connect() as conn:
        ids = [r["id"] for r in conn.execute("SELECT id FROM records ORDER BY id")]
        rels = []
        for i in range(0, n, 2):
            rels.append(conn.execute("""INSERT INTO relations (kind, earlier_id, later_id, status, origin, score)
                                        VALUES ('preprint', %s, %s, 'suggested', 'title', 0.9) RETURNING id""",
                                     (ids[i], ids[i + 1])).fetchone()["id"])
        # ilk üçü Onayla, sonuncusu Reddet (biri güveni düşük)
        for k, (rid, dec, conf) in enumerate(zip(rels, ["confirm", "confirm", "confirm", "dismiss"], [0.95, 0.95, 0.5, 0.92])):
            conn.execute("""INSERT INTO ai_judgments (kind, key, record_id, decision, confidence, model, prompt_version, data)
                            VALUES ('relation', %s, %s, %s, %s, 'm', 'v', %s)""",
                         (str(rid), ids[2 * k], dec, conf, Jsonb({"basis": "title_abstract"})))
    return rels


def _status(db, rels):
    with db.connect() as conn:
        return {r["id"]: r["status"] for r in conn.execute("SELECT id, status FROM relations WHERE id = ANY(%s)", (rels,))}


def test_apply_all_reports_remaining_and_finishes_in_rounds(client, db, fake, monkeypatch):
    rels = _setup(client, db, fake)
    monkeypatch.setattr(api_ai_judge, "APPLY_MAX", 2)
    # penceredeki süzgeç: Onayla, tüm güven düzeyleri → 3 öneri; ilk istek 2'sini uygular, 1 kalır
    total = client.get("/api/ai/judge/relation/records", params={"cat": "confirm"}).json()["total"]
    assert total == 3
    r = client.post("/api/ai/judge/relation/apply", json={"decision": "confirm"}).json()
    assert r["changed"] == 2 and r["remaining"] == 1
    r = client.post("/api/ai/judge/relation/apply", json={"decision": "confirm"}).json()
    assert r["changed"] == 1 and r["remaining"] == 0
    st = _status(db, rels)
    assert [st[x] for x in rels] == ["confirmed", "confirmed", "confirmed", "suggested"]
    assert client.post("/api/ai/judge/relation/apply", json={"decision": "confirm"}).status_code == 404


def test_reject_all_dismisses_only_reject_suggestions(client, db, fake):
    rels = _setup(client, db, fake)
    # güven ≥ %90 süzgeciyle Reddet: yalnızca Reddet önerisi olan ilişki reddedilir
    r = client.post("/api/ai/judge/relation/apply", json={"decision": "dismiss", "min_confidence": 0.9}).json()
    assert r["changed"] == 1 and r["remaining"] == 0
    st = _status(db, rels)
    assert [st[x] for x in rels] == ["suggested", "suggested", "suggested", "dismissed"]
    # güveni düşük Onayla önerisi "güven < %90" süzgeciyle ayrı uygulanır
    r = client.post("/api/ai/judge/relation/apply", json={"decision": "confirm", "max_confidence": 0.9}).json()
    assert r["changed"] == 1 and _status(db, rels)[rels[2]] == "confirmed"
    # Reddedilenler yeniden önerilmez: karar bekleyen listede yok
    assert client.get("/api/ai/judge/relation/records", params={"cat": "dismiss"}).json()["total"] == 0


def test_dialog_has_apply_all_button():
    js = (Path(api_ai_judge.__file__).parent / "static" / "ai-judge.js").read_text(encoding="utf-8")
    assert 'c === "confirm" ? "Tümünü onayla" : c === "dismiss" ? "Tümünü reddet"' in js
    assert "if (!r.remaining || !r.changed) break;" in js and js.count("aiApplyAll(") >= 5   # panel, bantlar, pencereler
    i18n = (Path(api_ai_judge.__file__).parent / "static" / "i18n.js").read_text(encoding="utf-8")
    for k in ("Tümünü reddet ({})", "Tümüne “{}” uygula ({})"):
        assert json.dumps(k, ensure_ascii=False) in i18n
    assert re.search(r"Bu penceredeki süzgece uyan \{\} öğenin", i18n)
