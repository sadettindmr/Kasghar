"""2.6.2: birleştirme özetleri veritabanında (bit maskesi) — eski Python hesabıyla aynı sonuç; önbellek."""

from __future__ import annotations

import random

import research


def _masks(sets: dict, keys: list[str]):
    """Kayıtlardan özetler (veritabanı sorgusunun Python karşılığı)."""
    bit = {k: 1 << i for i, k in enumerate(keys)}
    wm, rm, src, am = {}, {}, {}, {}
    for k in keys:
        for rid, w, s in sets[k]["rows"]:
            am[rid] = am.get(rid, 0) | bit[k]
            if w is not None:
                wm[w] = wm.get(w, 0) | bit[k]
                rm[rid] = rm.get(rid, 0) | bit[k]
                src[rid] = s
    works, recs, alls = {}, {}, {}
    for m in wm.values():
        works[m] = works.get(m, 0) + 1
    for rid, m in rm.items():
        recs[(src[rid], m)] = recs.get((src[rid], m), 0) + 1
    for m in am.values():
        alls[m] = alls.get(m, 0) + 1
    return works, recs, alls


def test_merge_from_masks_equals_merge_counts():
    rnd = random.Random(7)
    for trial in range(40):
        keys = [f"s{i}" for i in range(rnd.randint(1, 5))]
        sets = {}
        rid = 0
        for k in keys:
            rows = []
            for _ in range(rnd.randint(0, 60)):
                rid += 1
                w = rnd.choice([None] + list(range(1, 40)))
                rows.append((rid, w, rnd.choice(["pubmed", "openalex", "crossref"])))
            sets[k] = {"rows": rows, "label": k}
        roles = {k: rnd.choice(["union", "union", "intersect", "exclude"]) for k in keys}
        old = research.merge_counts(sets, roles)
        new = research.merge_from_masks(keys, {k: k for k in keys}, roles, *_masks(sets, keys))
        for f in ("by_database", "identified", "union_works", "duplicates_removed", "removed_by_intersect",
                  "removed_by_exclude", "final_works", "sources"):
            assert old[f] == new[f], (trial, f, old[f], new[f])


def test_facets_computed_once_for_concurrent_requests(db, monkeypatch):
    import threading
    import time as _t
    calls = []

    def slow(sig):
        calls.append(sig)
        _t.sleep(0.3)
        return {"types": []}
    db._facets_cache = None
    monkeypatch.setattr(db, "_facets_compute", lambda sig: (slow(sig), setattr(db, "_facets_cache", (sig, {"types": []})))[0])
    ts = [threading.Thread(target=db.facets) for _ in range(5)]
    for x in ts:
        x.start()
    for x in ts:
        x.join()
    assert len(calls) == 1
    db._facets_cache = None


def test_saved_cache_survives_memory_loss(db):
    import api_research
    n = []
    f = lambda: n.append(1) or 42
    assert api_research._saved("t:x", [1, 2], f) == 42
    assert api_research._saved("t:x", [1, 2], f) == 42 and len(n) == 1       # app_state'ten (bellek önbelleği yok)
    assert api_research._saved("t:x", [1, 3], f) == 42 and len(n) == 2       # imza değişti: yeniden hesap


def test_merge_preview_uses_cached_masks(client, db, fake):
    from test_v246 import _to_screening
    import api_research
    pid = _to_screening(client, db, fake, n=3)
    r1 = client.post(f"/api/research/{pid}/merge/preview", json={"roles": {}}).json()
    assert r1["final_works"] >= 3 and pid in api_research._merge_cache
    api_research._merge_cache.clear()                                        # yeniden başlatma benzetimi
    r2 = client.post(f"/api/research/{pid}/merge/preview", json={"roles": {}}).json()
    assert r2 == r1 and db.get_state(f"merge_masks:{pid}")
