"""Veritabanı gerektirmeyen birim testleri: ölçütler, kayıt türetme, sorgu dili, içe aktarma, hız sınırı."""

from __future__ import annotations

import time

import pytest


def test_criteria_plan_covers_active(fake):
    import criteria
    crit = {"language": "en", "types": ["review"], "exclude_retracted": True, "open_access": True, "humans": True}
    plan = criteria.plan(crit, {"language"}, {"open_access", "humans"})
    assert set(plan["native"]) == {"language"}
    assert set(plan["post"]) == {"types", "exclude_retracted"}
    assert set(plan["unsupported"]) == {"open_access", "humans"}


def test_reject_work_keeps_uncertain_and_trusts_source():
    import criteria
    crit = {"language": "en", "types": ["review"], "exclude_retracted": True, "require_abstract": True, "min_citations": 5}
    w = {"languages": ["en"], "type_labels": ["Derleme"], "has_abstract": True, "retracted": False, "cited_by": 10}
    assert criteria.reject_work(w, crit, []) is None
    assert criteria.reject_work({**w, "languages": ["de"]}, crit, []) == "language"
    assert criteria.reject_work({**w, "languages": []}, crit, []) is None              # dil bilinmiyor
    assert criteria.reject_work({**w, "type_labels": ["Dergi makalesi"]}, crit, []) == "types"
    assert criteria.reject_work({**w, "type_labels": ["Diğer"]}, crit, []) is None      # tanınmayan tür
    assert criteria.reject_work({**w, "type_labels": ["Dergi makalesi"]}, crit, ["types"]) is None  # kaynakta uygulandı
    assert criteria.reject_work({**w, "retracted": True}, crit, []) == "exclude_retracted"
    assert criteria.reject_work({**w, "has_abstract": False}, crit, []) == "require_abstract"
    assert criteria.reject_work({**w, "cited_by": 2}, crit, []) == "min_citations"
    assert criteria.reject_work({**w, "cited_by": None}, crit, []) is None              # atıf bilinmiyor


@pytest.mark.parametrize("raw, expected", [
    ("deep learning for SEPSIS prediction", "Deep Learning For SEPSIS Prediction"),
    # tamamı büyük harfli başlık önce küçültülür: kısaltmalar korunamaz (bilinen sınır)
    ("THE ROLE OF IL-6 IN SEPSIS", "The Role Of Il-6 In Sepsis"),
    ("the role of IL-6 in sepsis", "The Role Of IL-6 In Sepsis"),
    ("covid-19 and the α-variant", "Covid-19 And The α-Variant"),
])
def test_title_case(raw, expected):
    import catalog
    assert catalog.title_case(raw, "en") == expected


def test_derive_fake_item(fake):
    import catalog
    from fake_source import article
    meta, bib, ids, keys = catalog.derive("fake", article(1, title="a study of things"))
    assert meta["title"] == "A Study Of Things"
    assert ids == {"doi": "10.9999/fake.1"}
    assert keys["norm_title"] and keys["first_author"]
    assert "@article{" in bib and "A Study Of Things" in bib


def test_derive_drops_empty_list_items(fake):
    import catalog
    from fake_source import article
    meta, *_ = catalog.derive("fake", article(2, keywords=["sepsis", None, "  ", "shock"]))
    assert meta["subjects"] == ["sepsis", "shock"]


def test_query_language_sql():
    import query
    sql, params = query.where('sepsis AND (neonatal OR "preterm infant") NOT adult year:2016-2018')
    assert sql and "AND" in sql and "NOT" in sql
    assert any("preterm infant" in str(p) for p in params)
    assert query.where("")[0] is None
    with pytest.raises(query.QueryError):
        query.where("(sepsis")


def test_clean_text_nested_entities():
    from bibtex import clean_text
    assert clean_text("Effect of &lt;i&gt;E. coli&lt;/i&gt; &amp;amp; sepsis") == "Effect of E. coli & sepsis"


def test_import_bibtex_and_ris():
    import importers
    fmt, items = importers.parse("x.bib", b"@article{k, title={A Title}, author={Doe, Jane and Roe, R}, year={2020}, doi={10.1000/AB}}")
    assert fmt and items[0]["doi"] == "10.1000/ab" and items[0]["year"] == 2020
    ris = b"TY  - JOUR\nTI  - Ris Title\nAU  - Doe, Jane\nPY  - 2019\nDO  - 10.1/x\nER  - \n"
    fmt, items = importers.parse("x.ris", ris)
    assert items[0]["title"] == "Ris Title" and items[0]["year"] == 2019


def test_rate_limiter_long_wait_and_reset(tmp_path):
    from common import RateLimiter, SourceError
    lim = RateLimiter("t1", state_dir=str(tmp_path))
    with lim.slot():   # 429 / bütçe: kaynağın bildirdiği bekleme slot içinde kaydedilir, çıkışta dosyaya yazılır
        lim.cooldown(2 * 3600)
    assert RateLimiter.blocked_until("t1", state_dir=str(tmp_path)) > time.time() + 3600
    with pytest.raises(SourceError, match="kullanım sınırı"):
        with RateLimiter("t1", state_dir=str(tmp_path)).slot(label="Deneme"):
            pass
    RateLimiter.reset("t1", state_dir=str(tmp_path))
    assert RateLimiter.blocked_until("t1", state_dir=str(tmp_path)) is None


def test_http_get_json_accepts_gzip(tmp_path):
    """Kaynaklardan sıkıştırılmış yanıt istenir ve açılır (Europe PMC sayfası 7 MB → 1,4 MB)."""
    import gzip
    import http.server
    import json
    import threading
    from common import Progress, RateLimiter, http_get_json
    seen = {}

    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            seen["enc"] = self.headers.get("Accept-Encoding")
            body = gzip.compress(json.dumps({"ok": "çalışıyor"}).encode())
            self.send_response(200)
            self.send_header("Content-Encoding", "gzip")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass

    srv = http.server.HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        data = http_get_json(f"http://127.0.0.1:{srv.server_port}/x", {}, RateLimiter("gz", state_dir=str(tmp_path)),
                             Progress(), "Deneme")
    finally:
        srv.shutdown()
    assert data == {"ok": "çalışıyor"} and "gzip" in seen["enc"]


def test_europepmc_prefetch_keeps_order_and_resume(monkeypatch):
    """Önden getirme: sıra cursorMark zinciriyle aynı; devam (start) doğru; hata verince sayfa küçülür."""
    from common import Progress, SourceError
    from sources.base import SearchQuery
    from sources.europepmc import EuropePMCSource
    ids = list(range(2500))
    calls = {"fail": 1}

    def requester(self, query, progress):
        def request(params):
            if params.get("pageSize") == 1:
                return {"hitCount": len(ids)}
            c = int(params["cursorMark"]) if params["cursorMark"] != "*" else 0
            n = params["pageSize"]
            if params.get("resultType") == "core" and c == 1000 and n == 1000 and calls["fail"]:
                calls["fail"] -= 1
                raise SourceError("Europe PMC yanıt vermedi")
            page = ids[c:c + n]
            return {"resultList": {"result": [{"id": i} for i in page]}, "nextCursorMark": str(c + len(page))}
        return request

    monkeypatch.setattr(EuropePMCSource, "_requester", requester)
    src = EuropePMCSource()
    q = SearchQuery(keywords="sepsis", from_year=None, to_year=None, max_results=None, options={})
    assert [x["id"] for x in src.fetch(q, {}, Progress())] == ids        # hata sonrası küçük sayfayla devam
    assert [x["id"] for x in src.fetch(q, {}, Progress(), start=1700)] == ids[1700:]
