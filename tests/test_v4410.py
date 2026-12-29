"""4.4.10: araştırmanın m. Dil tespiti adımında geçerli dil kararı Dil tespiti sayfasıyla aynı uzlaşı görünümüyle
(lang-decide.js): kaynakta dili olmayan eserler (kayıt grubu "nosrc"), öneri dilini kaydetme, havuz güncellemesi. Dil
önerileri artık sınıfa göre uygulanmaz (yapay zekâ paneli yalnızca tarama)."""

from __future__ import annotations

import test_v449
from test_v449 import _setup

_clean_votes = test_v449._clean_votes   # otomatik fikstür: dil oylarını temizler
from test_v4111 import _pool


def _nosrc(client, pid, **kw):
    r = client.post("/api/languages/compare", json={"kind": "nosrc", "research_id": pid, **kw})
    assert r.status_code == 200, r.text
    return r.json()


def test_research_step_lists_works_without_source_language(client, db, fake):
    pid, ids = _setup(client, db, fake)
    # 1 (kaynakta İngilizce) ve 2 (kaynakta Almanca, h'de elenir) listede yok; 3 ve 4 kaynakta dili olmayan eserler
    d = _nosrc(client, pid)
    assert sorted(x["rid"] for x in d["items"]) == [ids[2], ids[3]]
    s = client.post("/api/languages/consensus", json={"kind": "nosrc", "research_id": pid}).json()
    assert s["levels"]["strong"] == 1 and s["levels"]["majority"] == 1
    # m. adımının varsayılanı: karar bekleyenler; güçlü uzlaşının İngilizce dışı önerisi toplu kaydedilir
    body = {"kind": "nosrc", "research_id": pid, "all": True, "source": "consensus",
            "cons": {"level": ["strong"], "lang": "!en", "decided": False}, "desc": "m. Dil tespiti · Güçlü uzlaşı"}
    pv = client.post("/api/languages/decide", json={**body, "dry_run": True}).json()
    assert (pv["works"], pv["by_lang"], pv["excluded"]) == (1, {"es": 1}, 1)
    r = client.post("/api/languages/decide", json=body).json()
    assert r["excluded"] == 1 and _pool(db, pid, ids[2])[0] == "out"
    # kaydedilen eser karar bekleyenlerden çıkar ama listede kalır (kararı verilmiş); adımın önizlemesi güncel
    assert [x["rid"] for x in _nosrc(client, pid, cons={"decided": False})["items"]] == [ids[3]]
    assert [x["rid"] for x in _nosrc(client, pid, cons={"decided": True})["items"]] == [ids[2]]
    lp = client.get(f"/api/research/{pid}/language/preview").json()
    assert lp["decided_excluded"] == 1 and lp["by_lang"] == {"es": 1}
    # karar geçmişinde araştırmanın işlemi
    h = client.get("/api/languages/decide/batches", params={"research_id": pid}).json()
    assert h["items"][0]["desc"] == body["desc"] and h["items"][0]["excluded"] == 1


def test_lang_suggestions_not_applied_by_class(client):
    r = client.post("/api/ai/judge/lang/apply", json={"decision": "keep_ft"})
    assert r.status_code == 422 and "Dil tespiti panelinde" in r.json()["detail"]
    assert client.post("/api/ai/judge/lang/apply", json={"keys": ["1"]}).status_code == 422


def test_static_ui_research_step(client):
    rjs = client.get("/research.js").text
    assert 'langDecide({ researchId: pid, kind: "nosrc", decided: false' in rjs and "compact: true" in rjs and "resultsHint" in rjs
    assert "#history" in rjs and "Geçerli dil kararı" in rjs
    for page in ("/research", "/language"):
        assert '<script src="/lang-decide.js"></script>' in client.get(page).text, page
    dj = client.get("/lang-decide.js").text
    assert "function langDecide" in dj and "aiCheckNote()" in dj and "dry_run: true" in dj and "R.table" in dj
    assert "opts.compact" in dj and "isConnected" not in dj   # sayfaya eklenmeden önce de yüklenir (research.js)
    assert ".lang-scroll { overflow-x: auto" in client.get("/style.css").text
    lj = client.get("/language.js").text
    assert 'location.hash === "#history"' in lj and "function rowActions" not in lj
    aj = client.get("/ai-judge.js").text
    assert "function langCats" not in aj and "/api/ai/judge/lang/apply" not in aj
    i18n = client.get("/i18n.js").text
    for s in ("Geçerli dil kararı", "Kaynakta dili olmayanlar", "Bu modelin {} sonucu var.", "Dil tespiti sayfası, Karar geçmişi ↗"):
        assert f'"{s}"' in i18n, s
