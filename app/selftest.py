"""Otomatik testler (Ayarlar > Testler). Uygulama içinden, veriyi değiştirmeden çalışır.

Gruplar:
- Sistem: veritabanı, şema, eklentiler, ayar dosyası izinleri, tam metin deposu, kayıt klasörü
- Veri bütünlüğü: eser bağları, kimlik tutarlılığı, yinelenen kaynak kimlikleri, tam metin dosyaları
- Birim testleri: metin temizleme, başlık biçimi, dosya adları, sorgu dili, içe aktarma biçimleri,
  dışa aktarma gidiş-dönüş (yalnızca bellek), kaynakça
- Arayüz ve API: sayfaların ve temel uç noktaların yanıt vermesi (yerel istekler)
- Güvenlik (4.5.3): yabancı adla gelen istek ve başka siteden yazan istek reddediliyor mu, güvenlik başlıkları, parola
- Kaynak bağlantıları (isteğe bağlı): her kaynağın bağlantı testi (ağ isteği gönderir)
"""

from __future__ import annotations

import json
import os
import stat
import time
import traceback
import urllib.error
import urllib.request


def _run(results, group, name, fn):
    t0 = time.monotonic()
    try:
        out = fn()
        status, detail = (out if isinstance(out, tuple) else ("pass", out or ""))
    except AssertionError as e:
        status, detail = "fail", str(e) or "Beklenen sonuç alınamadı."
    except Exception as e:
        status, detail = "fail", f"{type(e).__name__}: {e}"
        traceback.print_exc()
    results.append({"group": group, "name": name, "status": status, "detail": str(detail),
                    "ms": round((time.monotonic() - t0) * 1000)})


def run(db, fulltext_store, settings_path, export_dir, network: bool = False, base_url="http://127.0.0.1:8000") -> dict:
    from bibtex import clean_text
    import catalog, export, importers, bibliography
    import query as query_lang
    from fulltext import title_filename
    from sources import SOURCES
    results: list[dict] = []

    # --- Sistem ---
    G = "Sistem"
    def t_db():
        s = db.status()
        assert s.get("available"), s.get("message") or "Veritabanına bağlanılamadı."
        with db.connect() as c:
            v = c.execute("SHOW server_version").fetchone()["server_version"]
        return f"PostgreSQL {v}"
    _run(results, G, "Veritabanı bağlantısı", t_db)

    def t_schema():
        need = {"records", "works", "searches", "search_records", "record_identifiers", "fulltexts", "jobs",
                "activity_log", "relations", "dup_pairs", "record_edits", "reviews",
                "citation_networks", "citation_nodes", "citation_edges", "citation_steps",
                "trash", "trash_rows", "type_overrides"}
        with db.connect() as c:
            have = {r["table_name"] for r in c.execute(
                "SELECT table_name FROM information_schema.tables WHERE table_schema = 'public'")}
            ext = {r["extname"] for r in c.execute("SELECT extname FROM pg_extension")}
        missing = need - have
        assert not missing, "Eksik tablolar: " + ", ".join(sorted(missing))
        assert "pg_trgm" in ext, "pg_trgm eklentisi yok (mükerrer kayıt önerileri çalışmaz)."
        return f"{len(have)} tablo, pg_trgm etkin"
    _run(results, G, "Veritabanı şeması", t_schema)

    def t_settings():
        if not settings_path.exists():
            return ("warn", "Ayar dosyası henüz oluşturulmamış.")
        mode = stat.S_IMODE(os.stat(settings_path).st_mode)
        assert mode & 0o077 == 0, f"Ayar dosyası başkalarınca okunabiliyor (izin {oct(mode)})."
        json.loads(settings_path.read_text())
        return f"İzinler {oct(mode)}, geçerli JSON"
    _run(results, G, "Ayar dosyası (gizlilik)", t_settings)

    def t_store():
        root = fulltext_store.root
        if not root:
            return ("warn", "Tam metin deposu yapılandırılmamış.")
        probe = root / ".kasghar-selftest"
        probe.write_text("ok")
        probe.unlink()
        return f"{root} yazılabilir"
    _run(results, G, "Tam metin deposu", t_store)

    def t_export():
        st = export_dir.status("folder")
        return ("pass", f"{st['host_path']}") if st["available"] else ("warn", "Kayıt klasörü bağlı değil (yalnızca tarayıcıya indirme).")
    _run(results, G, "Kayıt klasörü", t_export)

    # --- Veri bütünlüğü ---
    G = "Veri bütünlüğü"
    def q1(sql):
        with db.connect() as c:
            return c.execute(sql).fetchone()["n"]
    _run(results, G, "Her kaydın bir eseri var", lambda: (
        ("pass", "Sorun yok") if not (n := q1("SELECT count(*) AS n FROM records WHERE work_id IS NULL"))
        else ("fail", f"{n} kaydın eseri yok")))
    _run(results, G, "Boş eser yok", lambda: (
        ("pass", "Sorun yok") if not (n := q1("SELECT count(*) AS n FROM works w WHERE NOT EXISTS "
                                              "(SELECT 1 FROM records r WHERE r.work_id = w.id)"))
        else ("warn", f"{n} boş eser (zararsız; açılışta temizlenir)")))
    _run(results, G, "Aynı kimlikli kayıtlar aynı eserde", lambda: (
        ("pass", "Sorun yok") if not (n := q1(
            """SELECT count(*) AS n FROM record_identifiers a JOIN record_identifiers b
               ON a.kind = b.kind AND a.value = b.value AND a.record_id < b.record_id
               JOIN records ra ON ra.id = a.record_id JOIN records rb ON rb.id = b.record_id
               WHERE ra.work_id <> rb.work_id AND NOT EXISTS (SELECT 1 FROM not_duplicates n
                 WHERE (n.record_a, n.record_b) IN ((a.record_id, b.record_id), (b.record_id, a.record_id)))"""))
        else ("fail", f"{n} çift farklı eserde (açılıştaki eşitleme düzeltir)")))
    _run(results, G, "Kaynak kimlikleri tekil", lambda: (
        ("pass", "Sorun yok") if not (n := q1("SELECT count(*) AS n FROM (SELECT source, source_id FROM records "
                                              "GROUP BY 1, 2 HAVING count(*) > 1) x"))
        else ("fail", f"{n} yinelenen kaynak kimliği")))

    def t_files():
        if not fulltext_store.root:
            return ("skip", "Tam metin deposu yok")
        a = fulltext_store.audit(db.fulltext_links())
        if a["missing"]:
            return ("fail", f"{a['missing']} kayıp dosya (Ayarlar > Tam metin deposu > Temizlik)")
        if a["orphans"]:
            return ("warn", f"{a['orphans']} bağlantısız dosya")
        return ("pass", f"{a['linked']} dosya eşleşiyor")
    _run(results, G, "Tam metin dosyaları", t_files)

    # --- Birim testleri ---
    G = "Birim testleri"
    def t_clean():
        cases = {"&lt;i&gt;Sepsis&lt;/i&gt; in kids": "Sepsis in kids", "A&amp;amp;B": "A&B",
                 "<jats:p>Hello <b>world</b></jats:p>": "Hello world"}
        for src, want in cases.items():
            assert clean_text(src) == want, f"clean_text({src!r}) = {clean_text(src)!r}, beklenen {want!r}"
        return f"{len(cases)} durum"
    _run(results, G, "HTML / varlık temizleme", t_clean)

    def t_title():
        cases = {("the role of IL-6 in sepsis", "en"): "The Role Of IL-6 In Sepsis",
                 ("İSTANBUL'DA ÇOCUKLARDA SEPSİS", "tr"): "İstanbul'da Çocuklarda Sepsis",
                 ("SEPSIS IN CHILDREN: A REVIEW", "en"): "Sepsis In Children: A Review"}
        for (src, lang), want in cases.items():
            got = catalog.title_case(src, lang)
            assert got == want, f"title_case({src!r}) = {got!r}, beklenen {want!r}"
        return f"{len(cases)} durum"
    _run(results, G, "Başlık biçimi", t_title)

    def t_fname():
        a = title_filename("Şeker <i>hastalığı</i>: bir derleme?", ".pdf", "10.1/x", 1, lambda n: False)
        assert a == "Seker_hastaligi_bir_derleme.pdf", a
        b = title_filename("Şeker hastalığı: bir derleme", ".pdf", "10.1/x", 1, lambda n: n == a)
        assert b.endswith("_10.1-x.pdf"), b
        return f"{a} · {b}"
    _run(results, G, "Tam metin dosya adları", t_fname)

    def t_query():
        for q in ['sepsis AND "septic shock"', "title:sepsis NOT child*", "year:2016 doi:10.1"]:
            cond, params = query_lang.where(q)
            assert cond, q
        try:
            query_lang.where('sepsis AND (')
            raise AssertionError("Hatalı sorgu reddedilmedi")
        except query_lang.QueryError:
            pass
        return "3 sorgu + hatalı sorgu"
    _run(results, G, "Veritabanı sorgu dili", t_query)

    def t_types():
        import pubtypes
        assert pubtypes.normalize("conference-abstract") == "Bildiri özeti"
        assert pubtypes.normalize("Derleme kitap") == "Kitap"
        assert pubtypes.group_of("Bildiri özeti") == pubtypes.group_of(pubtypes.normalize("conference-abstract"))
        assert pubtypes.normalize("bilinmeyen tür") == "Diğer"
        unmapped = [(src.name, term) for src in SOURCES.values() for term, label in (src.type_terms or {}).items()
                    if pubtypes.type_key(label) == "other" and label != "Diğer" and pubtypes.LABEL_TO_TYPE.get(label.lower()) != "other"]
        assert not unmapped, "Sözlükte karşılığı olmayan terimler: " + ", ".join(f"{a}: {b}" for a, b in unmapped[:5])
        n = sum(len(src.type_terms or {}) for src in SOURCES.values())
        return f"{len(pubtypes.TYPES)} tür, {len(pubtypes.GROUPS)} grup, {n} kaynak terimi"
    _run(results, G, "Yayın türü sözlüğü", t_types)

    def t_tags():
        meta = {"title": "A", "subjects": ["Sepsis"], "tags": ["okunacak", "Sepsis"]}
        assert export._keywords(meta) == ["Sepsis", "okunacak"], export._keywords(meta)
        cond, params = query_lang.where("tag:okunacak")
        assert "record_edits" in cond and params, cond
        return "anahtar kelimeler + tag: sorgusu"
    _run(results, G, "Etiketler", t_tags)

    def t_criteria():
        import criteria
        crit = {"language": "en", "types": ["review"], "exclude_retracted": True, "open_access": True, "humans": True}
        out = []
        for src in SOURCES.values():
            if not src.searchable:
                continue
            opts, native, unsupported = src.multi_options(crit, {})
            src.clean_options(opts)  # kaynağın seçenek şemasına uymalı
            plan = criteria.plan(crit, native, unsupported)
            assert set(plan["native"]) | set(plan["post"]) | set(plan["unsupported"]) == criteria.active(crit), src.id
            out.append(f"{src.id}: {len(plan['native'])}/{len(plan['post'])}/{len(plan['unsupported'])}")
        meta = {"type_label": "Dergi makalesi", "retracted": False, "abstract": "x", "cited_by": 3}
        assert criteria.reject(meta, {"language": "en"}, crit, []) == "types"
        assert criteria.reject({**meta, "type_label": "Derleme"}, {"language": "de"}, crit, []) == "language"
        assert criteria.reject({**meta, "type_label": "Derleme"}, {"language": "en"}, crit, []) is None
        # eser düzeyinde eleme: belirsiz bilgi dışlamaz, kaynakta uygulanan ölçüt atlanır, birleşik bilgi esas
        w = {"languages": ["en"], "type_labels": ["Dergi makalesi", "Derleme"], "has_abstract": True, "retracted": False}
        assert criteria.reject_work(w, crit, []) is None  # kaynaklardan biri derleme diyor
        assert criteria.reject_work({**w, "type_labels": ["Dergi makalesi"]}, crit, []) == "types"
        assert criteria.reject_work({**w, "type_labels": ["Dergi makalesi"]}, crit, ["types"]) is None
        assert criteria.reject_work({**w, "type_labels": [], "languages": []}, crit, []) is None  # bilinmiyor: elemeye kalır
        assert criteria.reject_work({**w, "languages": ["de"]}, crit, []) == "language"
        assert criteria.reject_work({**w, "retracted": True}, crit, []) == "exclude_retracted"
        return "kaynak/sonradan/uygulanamaz: " + ", ".join(out)
    _run(results, G, "Literatür taraması ölçütleri", t_criteria)

    samples = {
        "x.bib": "@article{k, title={A Title}, author={Doe, Jane and Roe, R}, year={2020}, doi={10.1000/AB}}",
        "x.ris": "TY  - JOUR\nTI  - A Title\nAU  - Doe, Jane\nPY  - 2020\nDO  - 10.1000/ab\nER  - \n",
        "x.nbib": "PMID- 123\nTI  - A Title.\nFAU - Doe, Jane\nDP  - 2020 Jan\nLID - 10.1000/ab [doi]\n",
        "x.enw": "%0 Journal Article\n%T A Title\n%A Doe, Jane\n%D 2020\n%R 10.1000/ab\n",
        "x.txt": "FN Clarivate\nVR 1.0\nPT J\nAU Doe, J\nTI A Title\nPY 2020\nDI 10.1000/ab\nER\nEF\n",
        "x.csv": "Title,Authors,Year,DOI\nA Title,Doe J.,2020,10.1000/ab\n",
        "x.json": '[{"type":"article-journal","title":"A Title","author":[{"family":"Doe","given":"Jane"}],"DOI":"10.1000/ab"}]',
    }
    def t_import():
        done = []
        for name, text in samples.items():
            fmt, items = importers.parse(name, text.encode())
            assert len(items) == 1 and items[0].get("title", "").startswith("A Title"), f"{name}: {items}"
            assert items[0].get("doi") == "10.1000/ab", f"{name}: DOI okunamadı"
            done.append(fmt)
        return ", ".join(done)
    _run(results, G, "İçe aktarma biçimleri", t_import)

    def t_roundtrip():
        with db.connect() as c:
            ids = [r["id"] for r in c.execute("SELECT min(id) AS id FROM records GROUP BY work_id ORDER BY 1 DESC LIMIT 5")]
        if not ids:
            return ("skip", "Veritabanında kayıt yok")
        from db import RecordFilter
        works = db.export_works(ids, RecordFilter(), "created", True)
        out = []
        for fmt, parser in (("bibtex", "x.bib"), ("ris", "x.ris"), ("enw", "x.enw"), ("csljson", "x.json")):
            text = export.render(fmt, works)
            _, items = importers.parse(parser, text.encode())
            assert len(items) == len(works), f"{fmt}: {len(works)} eser yazıldı, {len(items)} okundu"
            out.append(fmt)
        export.render("endnote", works)
        bibliography.render(bibliography.build(export.summaries(works), "apa"), "rtf", "apa")
        return f"{len(works)} eser: " + ", ".join(out) + ", EndNote XML, kaynakça"
    _run(results, G, "Dışa aktarma gidiş-dönüş", t_roundtrip)

    # --- Arayüz ve API ---
    G = "Arayüz ve API"
    import security

    def get(path):
        # iç belirteç: erişim parolası ayarlıysa da uygulamanın kendi istekleri geçer (belirteç süreçten çıkmaz)
        req = urllib.request.Request(base_url + path, headers={security.INTERNAL_HEADER: security.INTERNAL_TOKEN})
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, r.read()
    for path in ["/", "/api/multi/sources", "/api/multi/runs", "/help", "/help/kilavuz.md", "/duplicates", "/relations", "/language", "/citations", "/analysis", "/logs", "/admin", "/api/about", "/api/sources",
                 "/api/analysis/types", "/api/trash", "/api/quotas", "/api/maintenance",
                 "/api/types", "/api/citations/networks", "/api/searches/refreshable",
                 "/api/records?page_size=5", "/api/records/facets", "/api/duplicates/summary",
                 "/api/relations/summary", "/api/logs/events?page_size=1", "/api/fulltext/status"]:
        def t(path=path):
            status, body = get(path)
            assert status == 200, f"HTTP {status}"
            return f"{len(body):,} bayt".replace(",", ".")
        _run(results, G, path, t)

    # --- Güvenlik ---
    G = "Güvenlik"

    def status_of(req):
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return r.status, dict(r.headers)
        except urllib.error.HTTPError as e:
            return e.code, dict(e.headers)

    def t_host():
        if security.allowed_hosts() is None:
            return "warn", "KASGHAR_ALLOWED_HOSTS=*: her adla gelen istek kabul ediliyor (erişim parolası ayarlayın)"
        code, _ = status_of(urllib.request.Request(base_url + "/api/about", headers={"Host": "kasghar-selftest.invalid"}))
        assert code == 403, f"yabancı adla gelen istek reddedilmedi (HTTP {code})"
        extra = sorted(security.allowed_hosts() - security.LOOPBACK)
        return "reddedildi (HTTP 403); izinli adlar: localhost, 127.0.0.1, ::1" + (", " + ", ".join(extra) if extra else "")

    def t_csrf():
        req = urllib.request.Request(base_url + "/api/auth/logout", data=b"{}", method="POST",
                                     headers={"Origin": "http://kasghar-selftest.invalid", "Content-Type": "application/json"})
        code, _ = status_of(req)
        assert code == 403, f"başka siteden gelen yazan istek reddedilmedi (HTTP {code})"
        return "başka siteden gelen yazan istek reddedildi (HTTP 403)"

    def t_headers():
        code, h = status_of(urllib.request.Request(base_url + "/help", headers={security.INTERNAL_HEADER: security.INTERNAL_TOKEN}))
        low = {k.lower(): v for k, v in h.items()}
        missing = [k for k in [*security.HEADERS, "Content-Security-Policy"] if k.lower() not in low]
        assert not missing, "eksik başlık: " + ", ".join(missing)
        return f"{len(security.HEADERS) + 1} başlık"

    def t_password():
        import api_security
        on = api_security.guard.enabled()
        extra = security.allowed_hosts() is None or bool(security.allowed_hosts() - security.LOOPBACK)
        if extra and not on:
            return "warn", "Uygulama başka adlarla da açılabiliyor ama erişim parolası ayarlı değil"
        return "erişim parolası ayarlı" if on else "erişim parolası ayarlı değil (yalnızca bu bilgisayardan erişim)"
    _run(results, G, "Yalnızca bu bilgisayardan erişim", t_host)
    _run(results, G, "Siteler arası istek sahteciliği koruması", t_csrf)
    _run(results, G, "Güvenlik başlıkları", t_headers)
    _run(results, G, "Erişim parolası", t_password)

    # --- Kaynak bağlantıları ---
    G = "Kaynak bağlantıları"
    for src in SOURCES.values():
        if not src.searchable:
            continue
        if not network:
            results.append({"group": G, "name": src.name, "status": "skip",
                            "detail": "Ağ testleri seçilmedi", "ms": 0})
            continue
        from core import settings_store
        eff = settings_store.effective(src)
        if src.requires_key and not eff.get("api_key"):
            results.append({"group": G, "name": src.name, "status": "skip",
                            "detail": "API anahtarı girilmemiş (bu kaynak anahtarsız çalışmaz)", "ms": 0})
            continue
        _run(results, G, src.name, lambda src=src, eff=eff: src.check(eff))

    summary = {s: sum(1 for r in results if r["status"] == s) for s in ("pass", "warn", "fail", "skip")}
    return {"summary": summary, "results": results}
