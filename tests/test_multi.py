"""Literatür taraması uçtan uca: eleme (B yöntemi), etiketler, PRISMA/PROSPERO raporu, sürdürme, tek arama kuralı."""

from __future__ import annotations

from fake_source import article
from helpers import start_multi, wait_for, wait_multi


def test_screening_after_save_marks_not_deletes(client, db, fake):
    fake.reset([article(1), article(2, abstract=None), article(3, abstract=""), article(4)])
    mid = start_multi(client, criteria={"require_abstract": True}, tag="rev1",
                      prospero={"title": "Test review", "population": "adults"})
    r = wait_multi(client, mid)
    assert r["state"] == "done", r
    p = r["summary"]["prisma"]
    assert p["identified"] == 4 and p["excluded_automation"] == 2 and p["screened"] == 2
    assert p["excluded_by_reason"] == {"require_abstract": 2}
    with db.connect() as conn:
        assert conn.execute("SELECT count(*) AS n FROM records").fetchone()["n"] == 4  # dışlananlar silinmedi
        tags = {r["v"]: r["n"] for r in conn.execute(
            "SELECT jsonb_array_elements_text(value) AS v, count(*) AS n FROM record_edits WHERE field = 'tags' GROUP BY 1")}
        assert tags == {"rev1": 2, "rev1 (dışlanan)": 2}
        assert r["review_id"] and conn.execute(
            "SELECT count(*) AS n FROM review_records WHERE review_id = %s AND decision = 'exclude'",
            (r["review_id"],)).fetchone()["n"] == 2
    ex = client.get(f"/api/multi/runs/{mid}/excluded").json()
    assert ex["total"] == 2
    # yanlış dışlananı dahil et: etiketler ve sayılar güncellenir
    assert client.post(f"/api/multi/runs/{mid}/include", json={"record_ids": [ex["items"][0]["record_id"]]}).json()["included"] == 1
    p2 = client.get(f"/api/multi/runs/{mid}").json()["summary"]["prisma"]
    assert p2["screened"] == 3 and p2["excluded_automation"] == 1
    rep = client.get(f"/api/multi/runs/{mid}/report")
    assert rep.status_code == 200 and "PRISMA 2020" in rep.text and "Test review" in rep.text and "PRISMA-S" in rep.text
    csv = client.get(f"/api/multi/runs/{mid}/excluded.csv")
    assert csv.status_code == 200 and csv.text.count("\n") == 2  # başlık + 1 dışlanan


def test_native_criterion_is_trusted(client, db, fake):
    """Kaynakta uygulanan ölçüt (sahte kaynakta dil) Kasghar'da yeniden uygulanmaz."""
    fake.reset([article(1, language="de"), article(2)])
    r = wait_multi(client, start_multi(client, criteria={"language": "en"}))
    assert r["summary"]["prisma"]["excluded_automation"] == 0


def test_only_one_multi_at_a_time_and_resume(client, db, fake, monkeypatch):
    import api_multi
    monkeypatch.setattr(api_multi, "MULTI_RETRY_WAITS", ())
    # kullanım sınırı hatası: otomatik yeniden denenmez, kaynak yarım kalır
    fake.reset([article(i) for i in range(30)], fail_after=12, fail_message="Sahte kaynak: kullanım sınırı doldu", delay=0.05)
    mid = start_multi(client)
    second = client.post("/api/multi/run", json={"keywords": "x", "sources": [{"id": "fake"}]})
    assert second.status_code == 409
    r = wait_multi(client, mid)
    assert r["jobs"]["fake"]["state"] == "interrupted"
    fake.reset([article(i) for i in range(30)])  # kaynak düzeldi
    res = client.post(f"/api/multi/runs/{mid}/resume", json={})
    assert res.status_code == 200 and res.json()["resumed"] == ["fake"], res.text
    r = wait_multi(client, mid)
    assert r["state"] == "done" and r["jobs"]["fake"]["state"] == "done"
    assert r["summary"]["prisma"]["identified"] == 30


def test_auto_retry_on_temporary_error(client, db, fake, monkeypatch):
    import api_multi
    monkeypatch.setattr(api_multi, "MULTI_RETRY_WAITS", (0, 0, 0))
    fake.reset([article(i) for i in range(25)], fail_after=10)
    r = wait_multi(client, start_multi(client))
    assert r["state"] == "done" and r["summary"]["sources"][0]["retries"] == 1
    assert r["summary"]["prisma"]["identified"] == 25


def test_background_entry_nests_children(client, db, fake):
    fake.reset([article(i) for i in range(40)], delay=0.05)
    mid = start_multi(client)
    bg = wait_for(lambda: [b for b in client.get("/api/jobs/active").json()["background"]
                           if b["kind"] == "multi_search" and b.get("children")])
    assert bg[0]["children"][0]["source"] == "Sahte kaynak"
    assert not any(b.get("kind") == "search_db" for b in client.get("/api/jobs/active").json()["background"])
    wait_multi(client, mid)


def test_prospero_fields_accept_prospero_length(client, db, fake):
    """PROSPERO alanları kelime sınırına kadar uzun metin alır (dahil / hariç ayrı); rapor hepsini gösterir."""
    import api_multi
    words = lambda n: " ".join(["eligible"] * n)
    pros = {"title": words(30), "question": words(200), "population": words(200), "population_excluded": words(200),
            "intervention": words(200), "intervention_excluded": "Rule-based scores only", "comparison": words(200),
            "study_design": words(250), "study_design_excluded": words(150), "outcome": words(250), "outcome_additional": words(300)}
    for k, v in pros.items():
        assert len(v.split()) <= api_multi.PROSPERO_WORDS[k]
    assert client.get("/api/multi/sources").json()["prospero_words"]["study_design_excluded"] == 150
    fake.reset([article(1)])
    mid = start_multi(client, prospero=pros)
    r = wait_multi(client, mid)
    assert r["state"] == "done", r
    rep = client.get(f"/api/multi/runs/{mid}/report").text
    assert "Population — Excluded" in rep and "Rule-based scores only" in rep and "Additional outcomes" in rep


def test_resume_one_source_while_multi_running(client, db, fake, monkeypatch):
    """Arama sürerken yarım kalan kaynak görünür ve tek başına sürdürülür (ör. Semantic Scholar 429)."""
    import api_multi
    from fake_source import FakeSource
    from sources import SOURCES

    class Slow(FakeSource):
        id, name = "fake2", "Sahte kaynak 2"
        items, fail_after, delay = [], None, 0.0
    slow = Slow()
    SOURCES["fake2"] = slow
    monkeypatch.setattr(api_multi, "MULTI_RETRY_WAITS", ())
    try:
        fake.reset([article(i) for i in range(20)], fail_after=5, fail_message="Sahte kaynak: kullanım sınırı")
        slow.reset([article(100 + i) for i in range(60)], delay=0.08)
        r = client.post("/api/multi/run", json={"keywords": "sepsis", "sources": [{"id": "fake"}, {"id": "fake2"}],
                                                "criteria": {"field": "title_abstract", "exclude_retracted": False}})
        mid = r.json()["multi_id"]
        live = wait_for(lambda: (x := client.get(f"/api/multi/runs/{mid}").json())["live"].get("fake", {}).get("state") == "interrupted" and x)
        assert live["state"] == "running" and live["step"] == "fetch"
        fake.reset([article(i) for i in range(20)])                               # kaynak düzeldi
        res = client.post(f"/api/multi/runs/{mid}/resume", json={"sources": ["fake"]})
        assert res.status_code == 200 and res.json()["resumed"] == ["fake"], res.text
        done = wait_multi(client, mid)
        assert done["state"] == "done" and done["jobs"]["fake"]["state"] == "done"
        assert done["summary"]["prisma"]["identified"] == 20 + 60
    finally:
        SOURCES.pop("fake2", None)


def test_source_limit_is_reported_as_truncated(client, db, fake, monkeypatch):
    """Kaynak tüm sonuçları vermezse (ör. Scopus anahtarında cursor yok: ilk 5.000) iş "tamam" ama kesildi olarak bildirilir."""
    from fake_source import FakeSource
    monkeypatch.setattr(FakeSource, "max_results", 5)
    fake.reset([article(i) for i in range(12)])
    r = wait_multi(client, start_multi(client))
    j = r["jobs"]["fake"]
    assert j["state"] == "done" and j["truncated"] and (j["total"], j["target"]) == (12, 5)
