"""Araştırma sihirbazı: konudan makale taslağına adımlı iş akışı (v2).

Araştırma (research_projects) Çalışmalar'dan ayrı bir projedir. Adımlar STEPS'te sıralıdır; her adımın
kararları research_steps.data'da, tamamlanma / değişiklik geçmişi research_events'te saklanır (PRISMA ve
yöntem bölümü için). Kurallar:
  - Bir adım, kendinden önceki (araştırma türüne uygulanan ve hazır) adımların hepsi tamamlanmadan açılmaz.
  - Tamamlanmış bir adımın kararı değişirse ondan sonraki tamamlanmış adımlar "stale" (güncellenmeli) olur ve
    yeniden onaylanana kadar sonrasına geçilmez.
  - Hazır olmayan adımlar (ready=False) listede "yakında" görünür ve akışı engellemez.
Araştırma türleri: derleme (sistematik derleme / meta-analiz) ve özgün çalışma (prospektif / retrospektif);
tür, hangi adımların uygulanacağını belirler (kinds).
"""

from __future__ import annotations

import json
import re

import pubtypes
import query as query_lang

KINDS = {
    "review": ("Derleme", {"systematic": "Sistematik derleme", "meta": "Meta-analiz"}),
    "original": ("Özgün çalışma", {"prospective": "Prospektif", "retrospective": "Retrospektif"}),
}
BOTH = ("review", "original")
REVIEW = ("review",)
ORIGINAL = ("original",)

# (anahtar, harf, başlık, aşama, uygulandığı türler, hazır mı)
STEPS = [
    ("type", "a", "Araştırma türü", 1, BOTH, True),
    ("topic", "b", "Konu ve başlık", 1, BOTH, True),
    ("question", "c", "Araştırma sorusu ve kapsam (PICOTS)", 1, BOTH, True),
    # 3.1.5: arama stratejisi protokolün parçası: soru ve kapsamın hemen ardından (kaynak seçiminden önce)
    ("keywords", "d", "Anahtar kelimeler ve arama sorgusu", 1, BOTH, True),
    ("sources", "e", "Yayın kaynağı seçimi", 2, BOTH, True),
    ("search", "f", "Aramalar", 2, BOTH, True),
    ("merge", "g", "Aramaların birleştirilmesi", 2, BOTH, True),
    # 4.1.2 (v4 tasarımı Faz 3): ucuz adımlar önce. h. ön eleme (B2: tek filtre kuralı, kontrol noktası), i. hafif
    # tamamlama (B3: özetsiz eserlere özet ve kimlik, ardından kimlikle tekilleştirme), j. anahtar kelime taraması (B4,
    # 4.1.4: kavram grupları, dört sınıf, yapay zekâ destekli kısmi bant, kaçak denetimi, kontrol noktası A); pahalı
    # adımlar (k–m) küçülmüş havuzda
    ("filter", "h", "Ön eleme (yıl, dil, yayın türü, geri çekilmiş)", 3, REVIEW, True),
    ("enrich_light", "i", "Hafif tamamlama (özet ve kimlik)", 3, BOTH, True),
    ("topic_screen", "j", "Anahtar kelime taraması (YZ destekli)", 3, REVIEW, True),
    ("dedup", "k", "Tam zenginleştirme ve mükerrer kayıtlar", 3, BOTH, True),
    ("relations", "l", "İlişkili kayıtlar", 3, BOTH, True),
    # dil tespiti ayrı adım; yalnızca kaynakta dili olmayan eserler (fastText, sonra yapay zekâ; aşama lang)
    ("language", "m", "Dil tespiti", 3, BOTH, True),
    # 3.1.12 araştırma sorusuna anlamsal benzerlik (gömme modeli); eşiğin altındakiler kullanıcı onayıyla dışlanır
    ("topic_ai", "n", "Konu benzerliği (yapay zekâ)", 3, BOTH, True),
    ("edit", "o", "Son düzeltmeler ve havuzun son hâli", 3, BOTH, True),
    ("ta_screen", "p", "Başlık ve özet taraması", 4, REVIEW, True),
    # tam metinlere erişim (açık erişim, eşleştirme sihirbazı) başlık-özetten sonra, bu adımda (2.4.14'te
    # ayrı bir n adımıydı; 14–18 bin eserin tam metnini taramadan önce indirmek saatler ve onlarca GB sürüyordu)
    ("fulltext", "r", "Tam metinlerin bulunması", 4, BOTH, True),
    ("ft_screen", "s", "Tam metin taraması", 4, REVIEW, True),
    ("prisma", "t", "Analizler ve PRISMA akış şeması", 4, REVIEW, True),
    ("charms", "u", "Veri çıkarımı (CHARMS)", 5, REVIEW, True),
    # 4.4.5 dahil edilen çalışmaların yanlılık riski ve uygulanabilirliği (PROBAST+AI / PROBAST); Türk alfabesinde u'dan sonra ü
    ("rob", "ü", "Yanlılık riski (PROBAST)", 5, REVIEW, True),
    ("refpool", "v", "Referans havuzu", 5, BOTH, True),
    # 4.4.3 makale yazımından önce: havuzun eksik tam metinleri, base makaleler (derleme), kaynak puanları
    ("ref_fulltext", "w", "Eksik tam metinler", 5, BOTH, True),
    ("base_articles", "x", "Base makaleler", 5, BOTH, True),
    ("ref_scores", "y", "Kaynak puanları", 5, BOTH, True),
    ("writing", "z", "Makale yazımı (derleme)", 6, REVIEW, True),
    ("writing_original", "z", "Makale yazımı (araştırma makalesi)", 6, ORIGINAL, True),
]
STEP_KEYS = [s[0] for s in STEPS]
PHASES = {1: "Protokol", 2: "Kaynaklar ve aramalar", 3: "Ön eleme ve hazırlık", 4: "Tarama ve PRISMA",
          5: "Veri çıkarımı ve referanslar", 6: "Yazım (yapay zekâ altyapısıyla)"}
# araştırmalarda yalnızca İngilizce yayınlar kullanılır
LANGUAGES = ["en"]
SUPPORTED_LANGS = ("en",)


def protocol_languages(v) -> list[str]:
    """Protokolün dilleri: yalnızca İngilizce. Eski protokollerdeki diğer diller (Türkçe dahil) yok sayılır."""
    return ["en"]
FIELDS = ("title_abstract", "title", "all")
QUERY_MAX = 1000         # arama sorgusu sınırı (d. adımı, literatür taraması, tek arama)
TEXT_MAX = 4000
PICOTS = ("population", "intervention", "comparison", "outcome", "time", "setting")
# Araştırmaya bağlanabilen eser kümeleri: literatür taraması (multi_searches), tek arama ya da dosyadan içe aktarma
# (searches), Kütüphane etiketi (record_edits 'tags'; kimlik etiketin kendisi)
SOURCE_KINDS = ("multi", "search", "collection", "tag")   # tag: arayüzde yok
# d. adımında seçilen kaynak türleri ve bağlanabilen küme türleri
SOURCE_TYPES = {"new": "Yeni literatür taraması", "existing": "Mevcut aramalar",
                "collection": "Araştırma kümeleri"}
KIND_TYPES = {"multi": ("new", "existing"), "search": ("existing",),
              "collection": ("collection",), "tag": ("existing",)}
MAX_SOURCES = 50
ROLES = ("union", "intersect", "exclude")   # birleşim (dahil) | kesişim (yalnızca bunda da olanlar) | fark (çıkar)


class StepError(ValueError):
    """Kullanıcıya gösterilecek doğrulama (422) / akış (409) hatası."""

    def __init__(self, message: str, status: int = 422):
        super().__init__(message)
        self.status = status


def _text(v, limit=TEXT_MAX) -> str:
    return re.sub(r"[ \t]+", " ", str(v or "")).strip()[:limit]


def _lines(v, limit=50) -> list[str]:
    items = v if isinstance(v, list) else str(v or "").splitlines()
    out = []
    for x in items:
        x = _text(x, 500)
        if x and x not in out:
            out.append(x)
    return out[:limit]


def _year(v):
    try:
        y = int(v)
    except (TypeError, ValueError):
        return None
    return y if 1000 <= y <= 2100 else None


def quote_term(term: str) -> str:
    """Birden çok kelimeli terim tırnağa alınır; joker (*) ve zaten tırnaklı terim olduğu gibi kalır."""
    term = term.strip()
    if not term or term.startswith('"') or not re.search(r"\s", term):
        return term
    return f'"{term}"'


def build_query(groups: list[dict]) -> str:
    """Kavram grupları → Boole sorgusu: grup içindeki eş anlamlılar OR, gruplar AND."""
    parts = []
    for g in groups:
        terms = [quote_term(t) for t in g.get("terms") or [] if t.strip()]
        if not terms:
            continue
        parts.append(terms[0] if len(terms) == 1 else "(" + " OR ".join(terms) + ")")
    return " AND ".join(parts)


def fit_groups(groups: list[dict], limit: int = QUERY_MAX) -> tuple[list[dict], list[str]]:
    """Sorgu sınırı aşılırsa en çok terimli grubun son terimi çıkarılır (her grubun ilk terimi kalır).
    Dönüş: (sığan gruplar, çıkarılan terimler)."""
    groups = [{**g, "terms": [t for t in g.get("terms") or [] if t.strip()]} for g in groups]
    dropped = []
    while len(build_query(groups)) > limit:
        g = max(groups, key=lambda x: len(x["terms"]), default=None)
        if not g or len(g["terms"]) < 2:
            break
        dropped.append(g["terms"].pop())
    return groups, dropped


# --- adım verisinin temizlenmesi ve doğrulanması -------------------------------------------------------------

# Araştırma metinleri İngilizce girilir (arayüz Türkçe olsa da): konu, başlık, soru, PICOTS ve ölçütler; arka planda
# işlenir (arama, yapay zekâ). Tamamlarken yerleşik dil modeliyle denetlenir; açıkça başka dilde olan alan varsa adım
# tamamlanmaz (taslak kaydedilebilir). Kısa metinler (dil belirlenemez) ve tıbbi terim yoğun metinler geçer.
ENGLISH_MIN, ENGLISH_RATIO = 0.60, 3.0


def require_english(fields: dict[str, str]) -> None:
    import lang
    bad = []
    for label, text in fields.items():
        text = " ".join(text) if isinstance(text, list) else (text or "")
        top = lang.predict(text)
        if top and top[0][0] != "en" and lang.confident(top, ENGLISH_MIN, ENGLISH_RATIO):
            bad.append(label)
    if bad:
        raise StepError("Araştırma metinleri İngilizce yazılmalı (menüler Türkçe olsa da). İngilizce görünmeyen "
                        "alanlar: " + ", ".join(bad))


def _clean_type(d: dict, complete: bool, ctx=None) -> dict:
    kind, design = d.get("kind"), d.get("design")
    if kind not in KINDS:
        kind = None
    if not kind or design not in KINDS[kind][1]:
        design = None
    if complete and not (kind and design):
        raise StepError("Araştırma türünü ve tasarımını seçin.")
    return {"kind": kind, "design": design}


def _clean_topic(d: dict, complete: bool, ctx=None) -> dict:
    out = {"topic": _text(d.get("topic"), 300), "title": _text(d.get("title"), 300), "aim": _text(d.get("aim"))}
    if complete and not out["topic"]:
        raise StepError("Araştırma konusunu yazın.")
    if complete and not out["title"]:
        raise StepError("Çalışma başlığını yazın.")
    if complete:
        require_english({"Araştırma konusu": out["topic"], "Çalışma başlığı": out["title"], "Amaç": out["aim"]})
    return out


PICOTS_LABELS = {"population": "Popülasyon", "intervention": "Müdahale / maruziyet", "comparison": "Karşılaştırma",
                 "outcome": "Sonuç", "time": "Zaman", "setting": "Ortam"}


def _keys(values, allowed) -> list[str]:
    return [k for k in allowed if k in (values or [])]


def _clean_question(d: dict, complete: bool, ctx=None) -> dict:
    """Araştırma sorusu, PICOTS ve dahil etme / hariç tutma ölçütleri (yapılandırılmış). Yayın türü (biçim)
    ve çalışma türü (tasarım) ayrı eksenlerdir; her biri için dahil edilecekler (boş: hepsi) ve hariç tutulacaklar."""
    out = {"question": _text(d.get("question"), 1000)}
    for k in PICOTS:
        out[k] = _text(d.get(k), 1000)
    out["inclusion"] = _lines(d.get("inclusion"))
    out["exclusion"] = _lines(d.get("exclusion"))
    out["year_from"], out["year_to"] = _year(d.get("year_from")), _year(d.get("year_to"))
    if out["year_from"] and out["year_to"] and out["year_from"] > out["year_to"]:
        out["year_from"], out["year_to"] = out["year_to"], out["year_from"]
    out["languages"] = protocol_languages(d.get("languages"))
    out["formats_include"] = _keys(d.get("formats_include"), pubtypes.FORMATS)
    out["formats_exclude"] = _keys(d.get("formats_exclude"), pubtypes.FORMATS)
    out["designs_include"] = _keys(d.get("designs_include"), pubtypes.DESIGNS)
    out["designs_exclude"] = _keys(d.get("designs_exclude"), pubtypes.DESIGNS)
    out["exclude_preprints"] = bool(d.get("exclude_preprints"))      # yalnızca ön baskısı olan eserler
    out["exclude_retracted"] = d.get("exclude_retracted", True) is not False
    both = (set(out["formats_include"]) & set(out["formats_exclude"])) | (set(out["designs_include"]) & set(out["designs_exclude"]))
    if both:
        raise StepError("Aynı tür hem dahil edilecek hem hariç tutulacak listede olamaz.")
    if complete:
        if not out["question"]:
            raise StepError("Araştırma sorusunu yazın.")
        if not out["population"] or not out["outcome"]:
            raise StepError("PICOTS'ta en az popülasyonu (P) ve sonucu (O) doldurun.")
        require_english({"Araştırma sorusu": out["question"], **{PICOTS_LABELS[k]: out[k] for k in PICOTS},
                         "Dahil etme ölçütleri": out["inclusion"], "Hariç tutma ölçütleri": out["exclusion"]})
    return out


def _clean_keywords(d: dict, complete: bool, ctx=None) -> dict:
    groups = []
    for g in (d.get("groups") or [])[:12]:
        if not isinstance(g, dict):
            continue
        terms = _lines(g.get("terms"), 40)
        concept = _text(g.get("concept"), 120)
        if terms or concept:
            groups.append({"concept": concept, "terms": terms})
    field = d.get("field") if d.get("field") in FIELDS else "title_abstract"
    manual = bool(d.get("manual"))   # sorgu elle düzenlendi; değilse kavram gruplarından kurulur
    query = _text(d.get("query"), QUERY_MAX + 1) if manual else build_query(groups)
    if len(query) > QUERY_MAX:
        raise StepError(f"Arama sorgusu en fazla {QUERY_MAX} karakter olabilir.")
    if complete and not query:
        raise StepError("En az bir kavram grubuna terim ekleyin ya da arama sorgusunu yazın.")
    if query and query.count('"') % 2:
        raise StepError("Arama sorgusunda kapanmamış tırnak var.")
    if query and query.count("(") != query.count(")"):
        raise StepError("Arama sorgusunda parantezler eşleşmiyor.")
    return {"groups": groups, "field": field, "manual": manual, "query": query}


def source_key(kind: str, ref) -> str:
    return f"{kind}:{ref}"


def parse_sources(items) -> list[tuple[str, int | str]]:
    """[{kind, id}] → sırayı koruyan, yinelenmeyen (tür, kimlik) listesi; bilinmeyen türler atlanır. Etiketin kimliği
    metindir, diğerlerininki sayı."""
    out = []
    for x in items or []:
        if not isinstance(x, dict) or x.get("kind") not in SOURCE_KINDS:
            continue
        if x["kind"] == "tag":
            ref = str(x.get("id") or "").strip()[:80]
            if not ref:
                continue
        else:
            try:
                ref = int(x.get("id"))
            except (TypeError, ValueError):
                continue
        if (x["kind"], ref) not in out:
            out.append((x["kind"], ref))
    return out[:MAX_SOURCES]


def _clean_sources(d: dict, complete: bool, ctx=None) -> dict:
    types = [k for k in SOURCE_TYPES if k in (d.get("types") or [])]
    if complete and not types:
        raise StepError("En az bir yayın kaynağı türü seçin.")
    return {"types": types}


def _clean_search(d: dict, complete: bool, ctx=None) -> dict:
    """ctx["sources"]: {anahtar: bilgi} (api_research okur; silinmiş kaynaklar yoktur). Kaynak başına anlık sayılar
    (kayıt, eser) veriye yazılır: bağlı bir aramaya kayıt eklenirse adım yeniden onaylanınca birleştirme güncellenmeli olur."""
    known = (ctx or {}).get("sources") or {}
    types = (ctx or {}).get("types")   # d. adımında seçilenler (None: denetlenmez)
    sources = []
    for kind, ref in parse_sources(d.get("sources")):
        info = known.get(source_key(kind, ref))
        if info is None:
            continue
        if complete and types is not None and not set(KIND_TYPES.get(kind, ())) & set(types):
            raise StepError(f"“{info.get('label') or kind}” türündeki kaynak, Yayın kaynağı seçimi adımında seçilmedi. "
                            "Kaldırın ya da kaynak seçimini güncelleyin.")
        sources.append({"kind": kind, "id": ref, "label": info.get("label") or "",
                        "records": int(info.get("records") or 0), "works": int(info.get("works") or 0)})
    if complete:
        if not sources:
            raise StepError("Araştırmaya en az bir arama, literatür taraması ya da çalışma bağlayın.")
        running = [s["label"] for s in sources if known[source_key(s["kind"], s["id"])].get("running")]
        if running:
            raise StepError("Süren arama var; bitince tamamlayın: " + ", ".join(running[:3]))
        if not any(s["records"] for s in sources):
            raise StepError("Bağlı aramalarda hiç kayıt yok.")
    return {"sources": sources, "note": _text(d.get("note"), 1000)}


def merge_counts(sets: dict[str, dict], roles: dict[str, str]) -> dict:
    """Eser kümelerinin birleştirilmesi. sets: anahtar → {"rows": [(kayıt, eser, kaynak)], "label"}; roles: anahtar →
    union | intersect | exclude. Sonuç = (birleşimdekilerin birleşimi) ∩ (her kesişim kümesi) − (fark kümelerinin
    birleşimi). PRISMA için: veritabanına göre tanımlanan kayıtlar, tekil kayıt, tekil eser, çıkarılan mükerrer kayıt."""
    def works(key):
        return {w for _, w, _ in sets[key]["rows"] if w is not None}
    union_keys = [k for k in sets if roles.get(k, "union") == "union"]
    inter_keys = [k for k in sets if roles.get(k) == "intersect"]
    excl_keys = [k for k in sets if roles.get(k) == "exclude"]
    per, per_db = [], {}
    union: set[int] = set()
    records: dict[int, tuple[int, str]] = {}
    for k in union_keys:
        for rid, w, src in sets[k]["rows"]:
            if w is not None:
                union.add(w)
                records[rid] = (w, src)
    for rid, (w, src) in records.items():
        per_db[src] = per_db.get(src, 0) + 1
    after_inter = set(union)
    for k in inter_keys:
        after_inter &= works(k)
    removed_excl: set[int] = set()
    for k in excl_keys:
        removed_excl |= after_inter & works(k)
    final = after_inter - removed_excl
    for k in sets:
        ws = works(k)
        others = set().union(*(works(o) for o in union_keys if o != k)) if roles.get(k, "union") == "union" else set()
        per.append({"key": k, "label": sets[k].get("label") or k, "role": roles.get(k, "union"),
                    "records": len(sets[k]["rows"]), "works": len(ws),
                    "unique": len(ws - others) if roles.get(k, "union") == "union" else None,
                    "in_final": len(ws & final)})
    return {"sources": per, "by_database": dict(sorted(per_db.items(), key=lambda x: -x[1])),
            "identified": sum(per_db.values()), "union_works": len(union),
            "duplicates_removed": len(records) - len(union),
            "removed_by_intersect": len(union) - len(after_inter), "removed_by_exclude": len(removed_excl),
            "final_works": len(final), "_final": final}


MASK_MAX = 62   # bit maskesiyle birleştirilebilecek en çok küme (bigint)


def merge_from_masks(keys: list[str], labels: dict[str, str], roles: dict[str, str], works: dict[int, int],
                     recs: dict[tuple[str, int], int], all_recs: dict[int, int]) -> dict:
    """merge_counts ile aynı sonuç, kayıtlar yerine özetlerden: küme i'nin biti 1 << i; works: eser maskesi →
    eser sayısı (eserin bulunduğu kümeler), recs: (veritabanı, kayıt maskesi) → kayıt sayısı (eseri olan kayıtlar),
    all_recs: kayıt maskesi → kayıt sayısı (eseri olmayanlar dahil; kümenin kayıt sayısı). Roller değişince yeniden sorgu
    gerekmez (özetler önbellekte, hesap anında)."""
    bit = {k: 1 << i for i, k in enumerate(keys)}
    role = {k: roles.get(k, "union") for k in keys}
    U = sum(bit[k] for k in keys if role[k] == "union")
    I = sum(bit[k] for k in keys if role[k] == "intersect")
    E = sum(bit[k] for k in keys if role[k] == "exclude")
    inter = lambda m: m & U and m & I == I
    final = lambda m: inter(m) and not m & E
    union = sum(n for m, n in works.items() if m & U)
    after_inter = sum(n for m, n in works.items() if inter(m))
    removed_excl = sum(n for m, n in works.items() if inter(m) and m & E)
    per_db: dict[str, int] = {}
    for (src, m), n in recs.items():
        if m & U:
            per_db[src] = per_db.get(src, 0) + n
    per = []
    for k in keys:
        b = bit[k]
        others = U & ~b
        per.append({"key": k, "label": labels.get(k) or k, "role": role[k],
                    "records": sum(n for m, n in all_recs.items() if m & b),
                    "works": sum(n for m, n in works.items() if m & b),
                    "unique": sum(n for m, n in works.items() if m & b and not m & others) if role[k] == "union" else None,
                    "in_final": sum(n for m, n in works.items() if m & b and final(m))})
    identified = sum(per_db.values())
    return {"sources": per, "by_database": dict(sorted(per_db.items(), key=lambda x: -x[1])),
            "identified": identified, "union_works": union, "duplicates_removed": identified - union,
            "removed_by_intersect": union - after_inter, "removed_by_exclude": removed_excl,
            "final_works": after_inter - removed_excl, "_masks": {"U": U, "I": I, "E": E}}


def _clean_merge(d: dict, complete: bool, ctx=None) -> dict:
    """ctx: {"keys": e adımındaki kaynak anahtarları, "counts": merge_counts sonucu (api hesaplar)}."""
    keys = (ctx or {}).get("keys") or []
    raw = d.get("roles") if isinstance(d.get("roles"), dict) else {}
    roles = {k: (raw.get(k) if raw.get(k) in ROLES else "union") for k in keys}
    if complete and (ctx or {}).get("running"):
        raise StepError("Süren arama var; bitince birleştirin: " + ", ".join(ctx["running"][:3]))
    if complete and "union" not in roles.values():
        raise StepError("En az bir kaynak birleşime (dahil) katılmalı.")
    counts = {k: v for k, v in ((ctx or {}).get("counts") or {}).items() if not k.startswith("_")}
    if complete and not counts.get("final_works"):
        raise StepError("Birleştirme sonucunda hiç eser kalmadı.")
    return {"roles": roles, "counts": counts}


# --- h. ön eleme, i. hafif tamamlama, k–m. ön işlem adımları, o. son düzeltmeler -------------------------------

# Ön işlem alt adımları, bu sırayla (hepsi yalnızca araştırmanın havuzundaki eserlerle; Retraction Watch dökümü
# günde bir indirilir, eşleştirme tüm veritabanında ucuzdur)
PREP_SUBS = [
    ("retraction", "Retraction Watch (geri çekilen yayınlar)", True),
    ("abstracts", "Özet tamamlama (özeti olmayan eserler, toplu sorgu)", True),
    ("ids", "Kimlik tamamlama (PMC ID Converter)", True),
    ("dedup_ids", "Kimlikle tekilleştirme", True),
    ("lang", "Dil tespiti", True),
    ("enrich_full", "Tam zenginleştirme (eksik metadata) ve yeniden ön eleme", True),
    ("duplicates", "Mükerrer kayıt taraması", True),
    ("preprints", "Ön baskı ↔ yayımlanmış sürüm eşleşmesi", True),
    ("relations", "Yayın ilişkileri taraması (düzeltme, geri çekme, endişe bildirimleri)", True),
    # 4.4.13 k.: havuz küçüldükten sonra (DOI başına bir istek, dakikada en çok 180)
    ("citations", "Atıf sayıları (OpenCitations Index)", True),
]
PREP_KEYS = [x[0] for x in PREP_SUBS]
# hangi araştırma adımının alt adımları. h. ön elemede Retraction Watch filtreden önce (geri çekilme işareti güncel
# olsun); i. hafif tamamlama özetsiz eserlere özet ve kimlik arar, ardından aynı kimliği taşıyan eserler birleşir.
# 4.3.1 k. (B5 + B6): kalan küçük havuzda tam zenginleştirme (ardından kimlikle tekilleştirme ve h. ölçütleri yeniden),
# mükerrer taraması ve ön baskı ↔ yayımlanmış sürüm (l.'den taşındı); l. (B7) yalnızca bildirim ilişkileri
STEP_SUBS = {"filter": ["retraction"], "enrich_light": ["abstracts", "ids", "dedup_ids"], "language": ["lang"],
             "dedup": ["enrich_full", "duplicates", "preprints", "citations"], "relations": ["relations"]}
SUB_STEP = {sub: step for step, subs in STEP_SUBS.items() for sub in subs}
# İlişkiler nedeniyle havuzdan otomatik çıkarılanlar (aşama rel; 4.3.1'den yayımlanmış sürümü olan ön baskı k.'da,
# geri çekilmiş l.'de bulunur, ikisini de api_research._auto_relations yazar)
# 4.3.1: ilişki türlerinin adımları: ön baskı ↔ yayımlanmış sürüm k.'da (B6), bildirimler l.'de (B7)
REL_GROUPS = {"preprint": ("preprint", "version"), "notice": ("correction", "retraction", "concern")}
REL_REASONS = {"retracted": "Geri çekilmiş yayın", "preprint_published": "Yayımlanmış sürümü olan ön baskı",
               "retracted_related": "Geri çekilmiş yayınla ilişkili (geri çekilmeden önce yayımlanmış)"}

# 4.4.11 geri çekilen yayınla ilişkili yayınlar (l.): geri çekilmiş esere onaylı bir ilişkiyle bağlı (ön baskı, sürüm,
# düzeltme…) eser, geri çekilmeden önce yayımlandıysa onunla birlikte çıkarılır; sonra yayımlandıysa kalır. Tarihler
# kesinliklerine göre aralıktır (yalnızca yıl: bütün yıl); aralıklar örtüşürse karar verilmez (eser kalır, listelenir).
_DATE_RE = re.compile(r"^(\d{4})(?:-(\d{1,2})(?:-(\d{1,2}))?)?")


def date_range(published, year=None):
    """Yayın tarihinin (en erken, en geç) aralığı: "2019-03-05" → tek gün, "2019-03" → ay, "2019" ya da yalnızca yıl →
    bütün yıl; geçersizse yıla düşer, o da yoksa None."""
    import calendar
    from datetime import date
    m = _DATE_RE.match(str(published or "").strip())
    if m:
        y, mo, d = int(m.group(1)), m.group(2), m.group(3)
        try:
            if mo and d:
                x = date(y, int(mo), int(d))
                return x, x
            if mo:
                return date(y, int(mo), 1), date(y, int(mo), calendar.monthrange(y, int(mo))[1])
            return date(y, 1, 1), date(y, 12, 31)
        except ValueError:
            pass
    if year:
        try:
            return date(int(year), 1, 1), date(int(year), 12, 31)
        except (TypeError, ValueError):
            return None
    return None


def retraction_related_verdict(related, retraction) -> str:
    """İlişkili eserin yayın aralığı ile geri çekme aralığına göre: before (geri çekilmeden önce yayımlanmış, birlikte
    çıkarılır), after (sonra yayımlanmış, kalır), unknown (tarih yok ya da aralıklar örtüşüyor; kalır)."""
    if not related or not retraction:
        return "unknown"
    if related[1] < retraction[0]:
        return "before"
    if related[0] > retraction[1]:
        return "after"
    return "unknown"


def _prep_state(d: dict, complete: bool, ctx: dict, step: str) -> dict:
    """Alt adımlı adımların ortak durumu: ctx = {metrics, runs (alt adım → son başlatma), statuses (son işin durumu),
    results (son sonucun verisi), running}. Tamamlamak için adımın her alt adımı bu araştırmada başarıyla çalıştırılmış
    ya da atlanmış (skipped) olmalı."""
    subs = STEP_SUBS[step]
    skipped = [k for k in subs if k in (d.get("skipped") or [])]
    statuses = {k: v for k, v in (ctx.get("statuses") or {}).items() if k in subs}
    if complete:
        if ctx.get("running"):
            raise StepError("Süren ön işlem işi var; bitince tamamlayın: " + ", ".join(ctx["running"][:3]))
        missing = [title for k, title, _ in PREP_SUBS if k in subs and k not in skipped and statuses.get(k) != "done"]
        if missing:
            raise StepError("Şu adımlar çalıştırılmadı ya da yarım kaldı; çalıştırın ya da “Atla” ile geçin: "
                            + ", ".join(missing))
    return {"metrics": ctx.get("metrics") or {}, "runs": {k: v for k, v in (ctx.get("runs") or {}).items() if k in subs},
            "statuses": statuses, "results": {k: v for k, v in (ctx.get("results") or {}).items() if k in subs},
            "skipped": skipped}


def _clean_prep(d: dict, complete: bool, ctx=None) -> dict:
    """i / k / l / m: alt adımlı adımlar (ctx["step"] adımın anahtarı)."""
    ctx = ctx or {}
    return _prep_state(d, complete, ctx, ctx.get("step") or "enrich_light")


def _clean_edit(d: dict, complete: bool, ctx=None) -> dict:
    """o. son düzeltmeler; 4.3.2 (B10) tamamlanınca havuzun son hâli sürüm olarak dondurulur (ctx.pool_version, api)."""
    out = {"metrics": (ctx or {}).get("metrics") or {}, "note": _text(d.get("note"), 1000)}
    if (ctx or {}).get("pool_version"):
        out["pool_version"] = ctx["pool_version"]
    return out


# --- 4.1.2 eser düzeyinde yıl ve dil (v4 tasarımı §10, C2 / C3) ------------------------------------------------------

YEAR_SPREAD = 1   # kayıtların yılları bundan çok farklıysa eser işaretlenir (kontrol noktasında gösterilir)


def work_year(published: list, all_years: list) -> tuple[int | None, bool]:
    """Eserin yılı (C2): yayımlanmış hâlin (ön baskı olmayan kayıtların) yılı varsa o, yoksa kayıtlardaki en geç yıl.
    Dönüş: (yıl, kayıtların yılları arasında YEAR_SPREAD'den büyük fark var mı)."""
    ys = [y for y in all_years or [] if y]
    pub = [y for y in published or [] if y]
    year = max(pub) if pub else (max(ys) if ys else None)
    return year, bool(ys) and max(ys) - min(ys) > YEAR_SPREAD


def work_language(source: list, title: str | None = None, abstract: list | None = None) -> tuple[str | None, str | None]:
    """Eserin dili (C3), sırayla: 1) kaynaktan dil verisi geldiyse o (birden çoksa İngilizce varsa İngilizce),
    2) gelmediyse başlığın dili, 3) başlık ve özet farklı dildeyse özetin dili, 4) özette iki dil varsa İngilizce
    dışındaki dil. Dönüş: (dil, dayanak: source | title | abstract | None). h. ön eleme yalnızca 1. kuralı (kaynağın
    bildirdiği ya da elle düzeltilmiş dil) kullanır; 2–4 dil tespiti adımının (fastText) sonucuyla uygulanır."""
    src = sorted({x for x in source or [] if x})
    if src:
        return ("en" if "en" in src else src[0]), "source"
    ab = [x for x in dict.fromkeys(abstract or []) if x]
    if len(ab) >= 2:
        return next(x for x in ab if x != "en"), "abstract"
    if ab and title and ab[0] != title:
        return ab[0], "abstract"
    if title:
        return title, "title"
    if ab:
        return ab[0], "abstract"
    return None, None


# --- 4.1.2 h. ön eleme: tek filtre kuralı (v4 tasarımı B2, C1) -------------------------------------------------------
# Kural tektir ve metadata değiştikçe aynı biçimde uygulanır (Faz 5'te tam zenginleştirmeden sonra kendiliğinden).
# Kesin bilgi yoksa ölçüt uygulanmaz (eser kalır); çalışma türü ve özet şartı burada yok (çalışma tipi konu
# uygunluğunda dil modeline sorulur, özetler i. adımında tamamlanır).
SCREEN_REASONS = {
    "retracted": "Geri çekilmiş yayın", "notice": "Düzeltme / geri çekme / endişe bildirimi",
    "year": "Yıl aralığı dışında", "language": "Kaynağın bildirdiği dil İngilizce değil",
    "format": "Yayın türü (güvenilir)", "preprint": "Ön baskı (yayımlanmış sürümü yok)",
}
SCREEN_ORDER = ["retracted", "notice", "year", "language", "preprint", "format"]
# Dahil kalan ama bilgisi kesin olmayan eserler (kontrol noktasında gösterilir; o. adımında elle karar)
REVIEW_REASONS = {"review_year": "Yılı bilinmiyor", "review_format": "Yayın türü güvenilir değil",
                  "review_year_spread": "Kayıtların yılları birbirinden 1 yıldan çok farklı"}


def active_criteria(crit: dict, proto: dict) -> frozenset:
    """Etkin ön eleme ölçütleri (neden anahtarları). Çok eserde bir kez hesaplanıp screen_work / review_flag'e verilir."""
    on = {"retracted": bool(crit.get("retracted") and proto.get("exclude_retracted", True) is not False),
          "year": bool(crit.get("years") and (proto.get("year_from") or proto.get("year_to"))),
          "language": bool(crit.get("src_language")),
          "format": bool(crit.get("formats") and (proto.get("formats_include") or proto.get("formats_exclude"))),
          "preprint": bool(crit.get("preprints") and proto.get("exclude_preprints"))}
    on["notice"] = on["retracted"]
    return frozenset(k for k, v in on.items() if v)


def criterion_active(reason: str, crit: dict, proto: dict) -> bool:
    return reason in active_criteria(crit, proto)


def _axis_out(keys: set, include: list, exclude: list) -> bool:
    """Eser bu eksende dışlanır mı: kesin / güvenilir değerleri (keys) dahil listesiyle hiç kesişmiyor ya da hepsi
    hariç listesinde."""
    if not keys:
        return False
    if include and not keys & set(include):
        return True
    return bool(exclude) and keys <= set(exclude)


def review_flag(info: dict, crit: dict, proto: dict, active: frozenset | None = None) -> str | None:
    """Dahil kalan eserde, etkin bir ölçüt için kesin bilgi yoksa ya da yılları çelişiyorsa işaret (ilki)."""
    on = active_criteria(crit, proto) if active is None else active
    if "year" in on and not info.get("year"):
        return "review_year"
    if "format" in on and not [x for x in info.get("formats") or [] if x]:
        return "review_format"
    if "year" in on and info.get("year_spread"):
        return "review_year_spread"
    return None


def waterfall(total: int, reasons: dict, crit: dict, proto: dict) -> list[dict]:
    """Etkin ölçütler sırasıyla: çıkarılan ve kalan eser sayısı (PRISMA için basamak basamak)."""
    out, left = [], total
    for r in SCREEN_ORDER:
        if not criterion_active(r, crit, proto):
            continue
        n = int(reasons.get(r) or 0)
        left -= n
        out.append({"reason": r, "removed": n, "remaining": left})
    return out


def check_query(q: str, label: str) -> str:
    q = _text(q, QUERY_MAX + 1)
    if len(q) > QUERY_MAX:
        raise StepError(f"{label} en fazla {QUERY_MAX} karakter olabilir.")
    if q.count('"') % 2:
        raise StepError(f"{label}: kapanmamış tırnak var.")
    if q.count("(") != q.count(")"):
        raise StepError(f"{label}: parantezler eşleşmiyor.")
    if q:
        try:
            query_lang.parse(q)
        except query_lang.QueryError as e:
            raise StepError(f"{label} hatalı: {e}")
    return q


# h. adımında değiştirilebilen protokol ölçütleri: değer verilmeyen anahtar protokoldeki (c) değeri kullanır
PROTO_FILTERS = ("year_from", "year_to", "formats_include", "formats_exclude", "exclude_preprints", "exclude_retracted")


def protocol(q: dict | None) -> dict:
    """c. adımının temizlenmiş verisi."""
    try:
        return _clean_question(q or {}, False)
    except StepError:
        return dict(q or {})


def filter_overrides(d) -> dict:
    """Ön elemede protokolün yerine geçen ölçüt değerleri (yalnızca verilen anahtarlar)."""
    d = d if isinstance(d, dict) else {}
    out: dict = {}
    for k in ("year_from", "year_to"):
        if k in d:
            out[k] = _year(d.get(k))
    for k in ("formats_include", "formats_exclude"):
        if k in d:
            out[k] = _keys(d.get(k), pubtypes.FORMATS)
    for k in ("exclude_preprints", "exclude_retracted"):
        if k in d:
            out[k] = bool(d.get(k))
    return out


def effective_protocol(q: dict | None, overrides: dict | None) -> dict:
    """Ön elemede uygulanan ölçütler: protokol + h. adımındaki değişiklikler."""
    out = {**protocol(q), **(overrides or {})}
    if out.get("year_from") and out.get("year_to") and out["year_from"] > out["year_to"]:
        out["year_from"], out["year_to"] = out["year_to"], out["year_from"]
    if set(out.get("formats_include") or []) & set(out.get("formats_exclude") or []):
        raise StepError("Aynı tür hem dahil edilecek hem hariç tutulacak listede olamaz.")
    return out


def overridden(q: dict | None, overrides: dict | None) -> list[str]:
    """Protokoldeki değerinden farklı olan ölçütler."""
    base = protocol(q)
    norm = lambda v: sorted(v) if isinstance(v, list) else (v if v is not None else None)
    return [k for k, v in (overrides or {}).items() if norm(v) != norm(base.get(k, True if k == "exclude_retracted" else None))]


def screen_criteria(d: dict) -> dict:
    """Ön elemenin hangi ölçütleri uygulayacağı (hepsi açık başlar) ve protokolün yerine geçen değerler."""
    on = lambda k: d.get(k, True) is not False
    return {"retracted": on("retracted"), "years": on("years"), "src_language": on("src_language"),
            "formats": on("formats"), "preprints": on("preprints"), "overrides": filter_overrides(d.get("overrides"))}


def screen_work(info: dict, crit: dict, proto: dict, active: frozenset | None = None) -> str | None:
    """Eser düzeyinde ön eleme nedeni (yoksa None). info: eserin kayıtlarından birleştirilmiş bilgi: year (work_year),
    langs_certain (kaynağın bildirdiği ya da elle düzeltilmiş diller), formats (yalnızca güvenilir kayıtların yayın
    türleri), retracted (bir kaydı geri çekilmiş ya da onaylı geri çekme ilişkisi var), notice (bütün kayıtları
    bildirim), preprint (bütün kayıtları ön baskı). Kesin bilgi yoksa ölçüt uygulanmaz. active: active_criteria (çok
    eserde bir kez)."""
    on = active_criteria(crit, proto) if active is None else active
    if "retracted" in on and info.get("retracted"):
        return "retracted"
    if "notice" in on and info.get("notice"):
        return "notice"
    y, lo, hi = info.get("year"), proto.get("year_from"), proto.get("year_to")
    if "year" in on and y and ((lo and y < lo) or (hi and y > hi)):
        return "year"
    lang, _ = work_language(info.get("langs_certain") or [])
    if "language" in on and lang and lang not in SUPPORTED_LANGS:
        return "language"
    # 4.1.12: ön baskı yayın türünden önce (yalnızca ön baskısı olan eser "yayın türü" değil "ön baskı" nedeniyle sayılır)
    if "preprint" in on and info.get("preprint"):
        return "preprint"
    fmts = {pubtypes.format_key(x) for x in info.get("formats") or [] if x} - {None}
    if "format" in on and _axis_out(fmts, proto.get("formats_include"), proto.get("formats_exclude")):
        return "format"
    return None


def _clean_filter(d: dict, complete: bool, ctx=None) -> dict:
    """h. ön eleme (kontrol noktası): ctx = alt adımların durumu (_prep_state; Retraction Watch) + counts (api: reasons,
    excluded, included, review, gold_lost…). Tamamlamak dışlamayı onaylamaktır: dışlanacak eser sayısı (confirm) istekte
    aynen gelmeli; altın setten elenecek eser varsa onaylanmaz (keep_gold ile havuzda tutulur ya da ölçüt değişir)."""
    ctx = ctx or {}
    crit = screen_criteria(d.get("criteria") if isinstance(d.get("criteria"), dict) else d)
    prep = _prep_state(d, complete, ctx, "filter")
    counts = ctx.get("counts") or {}
    if complete:
        if counts.get("gold_lost"):
            raise StepError(f"Altın setteki {len(counts['gold_lost'])} eser elenecek. Ölçütleri gözden geçirin ya da "
                            "bu eserleri havuzda tutarak onaylayın.")
        if counts.get("excluded") and d.get("confirm") != counts["excluded"]:
            raise StepError(f"Ön elemede dışlanacak {counts['excluded']} eserin havuzdan çıkarılmasını onaylayın.")
    return {"criteria": crit, "counts": counts, **{k: prep[k] for k in ("runs", "statuses", "results", "skipped")}}


# --- 4.1.2 kontrol noktaları (v4 tasarımı §5) ------------------------------------------------------------------------
# Kontrol noktasında onaylanan dışlamalar çalışma tablosundan (research_pool) fiziksel olarak çıkarılır
# (research_removed'a taşınır; günlük research_decisions'da kalır). Geri getirme: kullanıcının "dahil" kararı; eser
# havuza "in" olarak döner (tetikleyici). Noktalar: h. ön eleme (B2), j. kontrol noktası A (4.1.4), n. kontrol noktası B
# (4.3.2: konu benzerliği tamamlanınca o ana kadar dışlanan bütün eserler çıkarılır).
CHECKPOINTS = ("filter", "topic_screen", "topic_ai")


# --- j. anahtar kelime taraması (4.1.4, v4 tasarımı B4 / §3) --------------------------------------------------------
# d. adımın kavram grupları (gruplar AND, grup içi terimler OR) her eserin başlığında ve özet tarafında (özet, anahtar
# kelime / MeSH / konu terimleri) ayrı aranır (textsearch: eser başına arama dizini). Eserler dört sınıfa ayrılır:
#   Tam      bütün zorunlu gruplar eşleşti → kalır.
#   Kısmi    en az bir zorunlu grup eşleşti, en az biri eşleşmedi ve eserin özeti yok (ya da "özeti olan kısmi
#            eşleşmeleri de yapay zekâya sor" seçili) → kalır; yapay zekâ önerisi (kullanıcı uygularsa) dışlayabilir.
#   Yok      özeti var ve zorunlu gruplardan en az biri ne başlıkta ne özette geçiyor → eleme adayı.
#   Bilgisiz özeti yok ve başlıkta hiçbir grup yok → eleme adayı (isterseniz havuzda kalır). 4.1.5: isterseniz
#            başlığın araştırma konusuna gömme benzerliğiyle sıralanır; en benzer dilim (sparse_top %) yapay zekâ
#            bandına girer (havuzda kalır), kalanı eleme adayıdır.
# Eleme adaylarından kademeli örneklemle kaçak denetimi yapılır; ilgili eser bulunursa kontrol noktası onaylanmaz.
KW_GROUPS_MAX, KW_TERMS_MAX = 12, 40
KW_CLASSES = {"full": "Tam: bütün zorunlu kavram grupları eşleşti",
              "partial": "Kısmi: bazı gruplar eşleşti, özet yok (yapay zekâ / elle)",
              "none": "Yok: zorunlu bir grup başlıkta ve özette geçmiyor",
              "sparse": "Bilgisiz: özet yok, başlıkta hiçbir grup yok"}
KW_FIELDS = ["title", "keywords", "abstract"]          # hariç tutma sorgusunun ve derleme işaretlerinin alanları
TOPIC_REASONS = {"topic_nomatch": "Anahtar kelime ölçütünü karşılamıyor",
                 "topic_sparse": "Anahtar kelime ölçütünü karşılamıyor (yalnızca başlığı var)",
                 "topic_exclude": "Konu dışı terim içeriyor", "topic_review": "Derleme (anahtar kelime taramasında dışlandı)",
                 "topic_ai": "Konu uygun değil",
                 "review_topic": "Yalnızca başlığı var (havuzda kaldı)",
                 "review_partial": "Kısmi eşleşme (havuzda kaldı)",
                 "review_sparse": "Bilgisiz, konuya en benzer dilimde (havuzda kaldı)"}
TOPIC_ORDER = ["topic_nomatch", "topic_sparse", "topic_exclude", "topic_review", "topic_ai"]
# derlemeleri tanıma işaretleri (eşleşen eserlerde; textsearch.review_works). Bir işaret yeter.
REVIEW_SIGNALS = {
    "type": "Kaynağın bildirdiği tür derleme (PubMed / Europe PMC yayın türü, OpenAlex, Scopus, Semantic Scholar)",
    "title": "Başlıkta derleme ifadesi (review, systematic review, meta-analysis, scoping, umbrella, overview, bibliometric…; “chart / medical record review” sayılmaz)",
    "journal": "Derleme dergisi (Cochrane Database of Systematic Reviews, … Reviews, Annual Review of …, Expert Review of …)",
    "abstract": "Özette derleme yöntemi (PRISMA, “we searched …”, “databases were searched”, “this review”, “pooled …”)",
}
REVIEW_DEFAULT = ["type", "title"]
# kaçak denetimi örneklem payı (havuzdaki eser sayısına göre): n = min(50, max(10, ⌈eser × pay⌉))
LEAK_TIERS = ((200, 0.20), (1000, 0.05), (5000, 0.01), (10000, 0.005))
LEAK_DEFAULT, LEAK_MIN, LEAK_MAX = 0.001, 10, 50
SPARSE_TOP_DEFAULT = 20   # Bilgisiz sınıfın sıralamasında yapay zekâ bandına giren en benzer dilim (%)


def keyword_groups(items) -> list[dict]:
    """Kavram grupları: [{concept, terms, required}] (boş terimli grup atlanır; tırnaklar kaldırılır)."""
    out = []
    for g in (items or [])[:KW_GROUPS_MAX]:
        if not isinstance(g, dict):
            continue
        terms = []
        for x in _lines(g.get("terms"), KW_TERMS_MAX * 2):
            x = x.strip().strip('"“”').strip()[:120]
            if x and x.lower() not in {t.lower() for t in terms}:
                terms.append(x)
        if terms:
            out.append({"concept": _text(g.get("concept"), 120), "terms": terms[:KW_TERMS_MAX],
                        "required": g.get("required", True) is not False})
    return out


def keyword_criteria(d: dict, default_groups=None) -> dict:
    """j. adımın ölçütleri. groups verilmemişse d. adımın kavram grupları (default_groups) kullanılır."""
    groups = keyword_groups(d.get("groups") if isinstance(d.get("groups"), list) else default_groups)
    signals = d.get("review_signals") if isinstance(d.get("review_signals"), list) else REVIEW_DEFAULT
    signals = [k for k in REVIEW_SIGNALS if k in signals]
    if d.get("exclude_reviews") and not signals:
        raise StepError("Derlemeleri tanımak için en az bir işaret seçin.")
    if groups and not any(g["required"] for g in groups):
        raise StepError("En az bir kavram grubu zorunlu olmalı.")
    try:
        top = int(SPARSE_TOP_DEFAULT if d.get("sparse_top") in (None, "") else d["sparse_top"])
    except (TypeError, ValueError):
        raise StepError("En benzer dilim 1 ile 100 arasında bir yüzde olmalı.")
    if not 1 <= top <= 100:
        raise StepError("En benzer dilim 1 ile 100 arasında bir yüzde olmalı.")
    keep = bool(d.get("keep_sparse"))
    return {"groups": groups, "partial_ai": bool(d.get("partial_ai")), "keep_sparse": keep,
            "sparse_rank": bool(d.get("sparse_rank")) and not keep, "sparse_top": top,
            "exclude_query": check_query(d.get("exclude_query"), "Hariç tutma sorgusu"),
            "exclude_reviews": bool(d.get("exclude_reviews")), "review_signals": signals}


def keyword_class(matched: int, required: int, title_hit: bool, rich: bool, crit: dict) -> tuple[str, str | None, bool]:
    """Eserin sınıfı, nedeni ve dışlanıp dışlanmadığı. matched: eşleşen zorunlu grup sayısı (başlık ya da özet
    tarafı), title_hit: başlıkta en az bir grup (zorunlu olmayanlar dahil) eşleşti, rich: özeti / anahtar kelimesi var."""
    if required and matched >= required:
        return "full", None, False
    if not rich and not title_hit and not matched:
        return ("sparse", "review_topic", False) if crit.get("keep_sparse") else ("sparse", "topic_sparse", True)
    if matched and (not rich or crit.get("partial_ai")):
        return "partial", "review_partial", False
    return "none", "topic_nomatch", True


def sparse_cut(scores: list[float], top: int) -> float | None:
    """Bilgisiz sınıfın sıralamasında en benzer dilimin (top %) en küçük puanı: puanı bundan küçük olmayan eser yapay
    zekâ bandına girer (eşit puanlılar birlikte). Puan yoksa None."""
    if not scores:
        return None
    import math
    k = max(1, math.ceil(len(scores) * top / 100))
    return sorted(scores, reverse=True)[k - 1]


def topic_waterfall(total: int, reasons: dict, crit: dict) -> list[dict]:
    out, left = [], total
    for r in TOPIC_ORDER:
        if r == "topic_exclude" and not crit.get("exclude_query"):
            continue
        if r == "topic_sparse" and crit.get("keep_sparse"):
            continue
        if r == "topic_review" and not crit.get("exclude_reviews"):
            continue
        n = int(reasons.get(r) or 0)
        if r == "topic_ai" and not n:
            continue
        left -= n
        out.append({"reason": r, "removed": n, "remaining": left})
    return out


def leak_size(pool: int, candidates: int) -> int:
    """Kaçak denetiminin örneklem büyüklüğü (eleme adayı 10'dan azsa hepsi)."""
    import math
    pay = next((p for limit, p in LEAK_TIERS if pool <= limit), LEAK_DEFAULT)
    n = min(LEAK_MAX, max(LEAK_MIN, math.ceil(pool * pay)))
    return min(n, candidates)


def leak_result(leak: dict | None, sig: str) -> dict:
    """Kaçak denetiminin durumu: örneklem güncel mi (ölçütler değişmediyse), etiketlenen / ilgili sayısı, tahmini
    kaçak üst sınırı (ilgili yoksa ≈ 3 / n)."""
    leak = leak if isinstance(leak, dict) else {}
    sample = [int(x) for x in leak.get("sample") or []]
    labels = {str(k): v for k, v in (leak.get("labels") or {}).items() if v in ("relevant", "irrelevant")}
    done = sum(1 for x in sample if str(x) in labels)
    found = sum(1 for x in sample if labels.get(str(x)) == "relevant")
    n = len(sample)
    return {"sample": sample, "labels": {k: v for k, v in labels.items() if int(k) in sample}, "n": n, "labeled": done,
            "found": found, "fresh": bool(n) and leak.get("sig") == sig, "complete": bool(n) and done == n,
            "upper": round(3 / n, 3) if n and done == n and not found else None, "sig": leak.get("sig")}


def _clean_topic_screen(d: dict, complete: bool, ctx=None) -> dict:
    """j. anahtar kelime taraması (kontrol noktası A). ctx (api): groups (d. adımın grupları), counts, index, running,
    sig (ölçütlerin imzası: kaçak denetimi örneklemi buna bağlı), gold_lost. Tamamlamak dışlamayı onaylamaktır:
    dışlanacak eser sayısı (confirm) istekte aynen gelmeli; kaçak denetimi tamamlanmış ve ilgili eser bulunmamış olmalı;
    altın setten elenecek eser varsa onaylanmaz (keep_gold ile havuzda tutulur)."""
    ctx = ctx or {}
    crit = keyword_criteria(d.get("criteria") if isinstance(d.get("criteria"), dict) else d, ctx.get("groups"))
    counts = ctx.get("counts") or {}
    index = ctx.get("index") or {}
    leak = leak_result(d.get("leak"), ctx.get("sig") or "")
    if complete:
        if not crit["groups"]:
            raise StepError("En az bir kavram grubuna terim ekleyin (d. Anahtar kelimeler adımındaki gruplar kullanılır).")
        if index.get("running"):
            raise StepError("Arama dizini hazırlanıyor; bitince tamamlayın.")
        if index.get("missing"):
            raise StepError(f"Arama dizini güncel değil ({index['missing']} eser). Önce “Dizini güncelle” ile hazırlayın.")
        if ctx.get("running"):
            raise StepError("Süren ön işlem işi var; bitince taramayı tamamlayın: " + ", ".join(ctx["running"][:3]))
        if not counts.get("included"):
            raise StepError("Havuzda kalan eser yok; kavram gruplarını gözden geçirin.")
        if crit["sparse_rank"] and (counts.get("rank") or {}).get("missing"):
            raise StepError(f"Bilgisiz eserlerin benzerlik sıralaması eksik ({counts['rank']['missing']} eser): "
                            "“Bilgisiz eserleri sırala” ile tamamlayın ya da sıralamayı kapatın.")
        if counts.get("gold_lost"):
            raise StepError(f"Altın setteki {len(counts['gold_lost'])} eser elenecek. Terimleri gözden geçirin ya da "
                            "bu eserleri havuzda tutarak onaylayın.")
        if counts.get("candidates"):
            if not leak["fresh"]:
                raise StepError("Kaçak denetimi yapılmadı ya da ölçütler değişti: eleme adaylarından örneklem çekip "
                                "her eseri ilgili / ilgisiz olarak işaretleyin.")
            if not leak["complete"]:
                raise StepError(f"Kaçak denetiminde {leak['n'] - leak['labeled']} eser işaretlenmedi.")
            if leak["found"]:
                raise StepError(f"Kaçak denetiminde {leak['found']} ilgili eser bulundu: terimleri genişletin "
                                "(kaçan eserlerin terimlerini ekleyin) ve yeni örneklem çekin.")
        if counts.get("excluded") and d.get("confirm") != counts.get("excluded"):
            raise StepError(f"Anahtar kelime taramasında dışlanacak {counts['excluded']} eserin havuzdan çıkarılmasını "
                            "onaylayın.")
    return {"criteria": crit, "counts": counts, "leak": leak, "confirm": d.get("confirm"),
            "keep_gold": bool(d.get("keep_gold"))}


# --- n. konu benzerliği (yapay zekâ) ---------------------------------------------------------------------------
# Konu taramasından geçen her eserin başlığı ve özeti (en dolu kaydından) gömme modeliyle vektöre çevrilir
# (topic_sim.py), araştırma sorusundan kurulan konu metnine kosinüs benzerliği hesaplanır. 4.2.2: iki aşamalı eleme:
# 1. aşama özeti olan eserler (başlık + özet), 2. aşama yalnızca başlığı olanlar; her aşamanın kendi eşiği vardır
# (yalnızca başlıkla gömülen metnin puanları sistematik olarak farklı dağılır). Eşiğin altında kalanlar kullanıcı
# onayıyla dışlanır (PRISMA: otomatik araçla dışlanan). Puanı olmayan ya da değerlendirilemeyen eser (metni yok, gömme
# başarısız, puanı hesaplanmamış) dışlanmaz, havuzda kalır.
SIM_REASONS = {"sim_low": "Konu benzerliği eşiğin altında (başlık ve özet)",
               "sim_low_title": "Konu benzerliği eşiğin altında (yalnızca başlık)",
               # 4.2.2 öncesi kararlarda kalan neden (yalnızca başlığı olan, elle karara bırakılan)
               "review_sim": "Konu benzerliği eşiğin altında, yalnızca başlığı var (elle karar)",
               # 4.3.2 eşik bandında yapay zekâ önerisi (onayla uygulanır): PICOS öğesi ya da çalışma tipi açıkça uymuyor
               "sim_ai_topic": "Konu uygun değil (yapay zekâ: PICOS ölçütü karşılanmıyor)",
               "sim_ai_design": "Çalışma tipi uygun değil (yapay zekâ)"}
SIM_AI_BAND = 0.05        # eşik bandı: eşiğin iki yanında bu kadar puan farkındaki eserler yapay zekâya sorulur
SIM_TARGET_RECALL = 0.95  # doğrulama örnekleminde hedef duyarlılık (eşik önerisi)
SIM_DEFAULT_MODEL = "bge-m3"
SIM_TEXT_MAX = 3000


def sim_query_text(rows: dict) -> str:
    """b. ve c. adımlarından konu metni (İngilizce protokol): araştırma sorusu, konu, amaç ve PICOTS."""
    topic = (rows.get("topic") or {}).get("data") or {}
    q = protocol((rows.get("question") or {}).get("data"))
    parts = [q.get("question"), topic.get("topic"), topic.get("aim")]
    labels = {"population": "Population", "intervention": "Intervention / exposure", "comparison": "Comparison",
              "outcome": "Outcome", "time": "Time", "setting": "Setting"}
    parts += [f"{labels[k]}: {q[k]}" for k in PICOTS if isinstance(q.get(k), str) and q.get(k).strip()]
    return _text(". ".join(p.strip().rstrip(".") for p in parts if isinstance(p, str) and p.strip()), SIM_TEXT_MAX)


def _threshold(v, label: str) -> float | None:
    try:
        v = None if v in (None, "") else round(float(v), 3)
    except (TypeError, ValueError):
        raise StepError(f"{label} bir sayı olmalı (0–1).")
    if v is not None and not 0 <= v <= 1:
        raise StepError(f"{label} 0 ile 1 arasında olmalı.")
    return v


def sim_criteria(d: dict) -> dict:
    """Konu metni (boşsa protokolden), gömme modeli ve iki aşamanın eşikleri (kosinüs benzerliği, 0–1; seçilmemişse
    None): threshold 1. aşama (başlık + özet), threshold_title 2. aşama (yalnızca başlık; seçilmezse bu eserler
    havuzda kalır). 4.2.2 öncesi kayıt: keep_sparse kapalıysa yalnızca başlığı olanlara da aynı eşik uygulanıyordu."""
    th = _threshold(d.get("threshold"), "1. aşamanın eşiği")
    if "threshold_title" in d:
        tt = _threshold(d.get("threshold_title"), "2. aşamanın eşiği")
    else:
        tt = th if d.get("keep_sparse") is False else None
    model = _text(d.get("model"), 200) or SIM_DEFAULT_MODEL
    # 4.2.3 puanlama: fused (birleşik: konu metni + PICOS öğeleri + kavram gruplarının kelime puanı, aşama içi sıra
    # ortalaması) ya da cosine (yalnızca konu metninin kosinüs benzerliği). Yöntemi olmayan eski kayıtta eşik kosinüstür.
    method = d.get("method") if d.get("method") in SIM_METHODS else ("cosine" if th is not None or tt is not None else "fused")
    # 4.3.2 eşik bandının genişliği (yapay zekâya sorulan eserler) ve doğrulama örnekleminde hedef duyarlılık
    band = _threshold(d.get("ai_band"), "Eşik bandı")
    target = _threshold(d.get("target_recall"), "Hedef duyarlılık")
    return {"query": _text(d.get("query"), SIM_TEXT_MAX), "model": model, "method": method, "threshold": th,
            "threshold_title": tt, "keep_gold": d.get("keep_gold") is not False,
            "ai_band": SIM_AI_BAND if band is None else min(0.3, max(0.005, band)),
            "target_recall": SIM_TARGET_RECALL if target is None else min(0.995, max(0.8, target))}


SIM_METHODS = ("fused", "cosine", "classifier")   # 4.3.2 classifier: doğrulama örnekleminde eğitilen sınıflandırıcı
SIM_ELEMENTS = ("population", "intervention", "comparison", "outcome")
SIM_ELEMENT_EN = {"population": "Population", "intervention": "Intervention / exposure", "comparison": "Comparison",
                  "outcome": "Outcome"}


def sim_signals(rows: dict, crit: dict) -> list[dict]:
    """Birleşik puanın sinyalleri (sıra önemli: research_similarity.parts aynı sırada): konu metni (boşsa protokolden),
    c. adımındaki PICOS öğeleri (dolu olanlar) ve j. adımının zorunlu kavram grupları (terimleri). [{kind, key, label,
    text | terms}]."""
    out = [{"kind": "query", "key": "query", "label": "Konu metni", "text": crit.get("query") or sim_query_text(rows)}]
    q = protocol((rows.get("question") or {}).get("data"))
    for k in SIM_ELEMENTS:
        v = q.get(k)
        if isinstance(v, str) and v.strip():
            out.append({"kind": "element", "key": k, "label": PICOTS_LABELS[k],
                        "text": f"{SIM_ELEMENT_EN[k]}: {_text(v, 1000)}"})
    d = ((rows.get("topic_screen") or {}).get("data") or {}).get("criteria") or {}
    groups = keyword_groups(d.get("groups") if isinstance(d.get("groups"), list)
                            else ((rows.get("keywords") or {}).get("data") or {}).get("groups"))
    for i, g in enumerate(x for x in groups if x.get("required")):
        out.append({"kind": "lexical", "key": f"kw{i}", "label": g.get("concept") or f"#{i + 1}", "terms": g["terms"]})
    return out


def sim_work(score: float | None, sparse: bool, crit: dict) -> tuple[str | None, bool]:
    """Eserin (neden, dışlandı mı). Puanı olmayan eser ya da aşamasının eşiği seçilmemişse dışlanmaz."""
    th = crit.get("threshold_title") if sparse else crit.get("threshold")
    if score is None or th is None or score >= th:
        return None, False
    return ("sim_low_title" if sparse else "sim_low"), True


def _clean_topic_ai(d: dict, complete: bool, ctx=None) -> dict:
    """ctx: counts (api: total, scored, missing, excluded, review…), running, current (güncel puanların modeli ve konu
    metni uyuyor mu). Tamamlamak dışlamayı onaylamaktır: dışlanacak eser sayısı (confirm) istekte aynen gelmeli."""
    ctx = ctx or {}
    counts = ctx.get("counts") or {}
    if d.get("skipped"):
        return {"skipped": True, "counts": {}, "note": _text(d.get("note"), 1000),
                **({"calib": ctx["calib"]} if ctx.get("calib") else {})}
    crit = sim_criteria(d.get("criteria") if isinstance(d.get("criteria"), dict) else d)
    if complete:
        if ctx.get("running"):
            raise StepError("Konu benzerliği hesaplanıyor; bitince tamamlayın.")
        if crit["method"] == "classifier" and not ctx.get("classifier"):
            raise StepError("Sınıflandırıcı eğitilmemiş ya da puanlar değiştiği için geçersiz: doğrulama örnekleminden "
                            "yeniden eğitin ya da başka bir puanlama seçin.")
        if not counts.get("total"):
            raise StepError("Bu aşamada değerlendirilecek eser yok.")
        if not counts.get("scored"):
            raise StepError("Benzerlikler güncel değil: önce “Benzerliği hesapla” ile hesaplayın (konu metni ya da model "
                            "değiştiyse yeniden).")
        if crit["threshold"] is None and crit["threshold_title"] is None:
            raise StepError("En az bir aşamanın eşiğini seçin (ya da adımı atlayın).")
        if counts.get("excluded") and d.get("confirm") != counts["excluded"]:
            raise StepError(f"Eşiğin altında kalan {counts['excluded']} eserin dışlanmasını onaylayın.")
    out = {"criteria": crit, "counts": counts, "note": _text(d.get("note"), 1000)}
    if ctx.get("calib"):   # 4.3.2 doğrulama örneklemi yalnızca kendi uçlarıyla yazılır (istekteki alınmaz)
        out["calib"] = ctx["calib"]
    return out


# PRISMA 2020 aşamaları ve sihirbaz adımlarının hangi aşamaya yazıldığı (kullanıcının kuralları). Arayüzde
# akış şemasının yanındaki ⓘ simgesinde listelenir (research.js > prismaInfo).
PRISMA_STAGES = [
    # kullanıcının kuralları — üst veriyle kesin ya da otomatik çıkarılanlar taramadan önce (kalem kalem)
    ("identification", "Tanımlama", "Belirlenen arama stratejisiyle veri tabanlarından ve ek kaynaklardan bütün olası "
     "yayınlar toplanır. Taramadan önce kalem kalem çıkarılanlar: mükerrer kayıtlar, geri çekilmiş yayınlar, dil, ön "
     "baskılar, tarih, çalışma türü ve yayın türü (üst veriyle, otomatik araçla). Şemada her ölçüt tek satırdır: "
     "sonraki aşamalarda aynı ölçütle yapılan dışlamalar (anahtar kelime taramasındaki ve başlık-özet / tam metindeki "
     "yayın türü ve derlemeler, tam metindeki dil ve aynı çalışmanın başka yayını) da o satırda sayılır.",
     ["f. Aramalar", "g. Aramaların birleştirilmesi (ilk kesin mükerrerler, kesişim / fark kümeleri)",
      "h. Ön eleme: geri çekilmiş yayınlar ve bildirimler, tarih (eserin yılı), kaynağın bildirdiği dil, yayın türü (güvenilir üst veriyle), yalnızca ön baskı",
      "i. Hafif tamamlama: kimlikle birleşen eserler", "j. Anahtar kelime taraması (kavram grupları, kaçak denetimi, derlemeler; kontrol noktası A)",
      "k. Tam zenginleştirmeden sonra ön eleme ölçütleri, mükerrer kayıtlar, yayımlanmış sürümü olan ön baskılar",
      "l. Geri çekilmiş yayınlar (düzeltme, geri çekme, endişe bildirimleri)",
      "m. Dil (kaynakta dili olmayanlar; fastText ve yapay zekâ önerisiyle)"]),
    ("screening", "Tarama", "Taramadan önceki çıkarmalardan sonra kalan çalışmaların başlık ve özeti incelenir; "
     "konu ayrıntısı (ikincil arama) ve araştırma sorusuyla ilgisi olmayanlar elenir.",
     ["n. Konu benzerliği (yapay zekâ destekli: araştırma sorusuna benzerliği eşiğin altında kalanlar ve eşik bandında yapay zekânın PICOS öğesi ya da çalışma tipi uymuyor dediği eserler, onayınızla; kontrol noktası B)",
      "p. Başlık ve özet taraması"]),
    ("eligibility", "Uygunluk", "Taramayı geçen makalelerin tam metinleri temin edilir ve okunur; yöntem, örneklem, "
     "müdahale, kontrol grubu ve sonuçlar önceden belirlenmiş dahil etme / dışlama ölçütlerine göre denetlenir.",
     ["r. Tam metinlerin bulunması (erişilemeyen raporlar)", "s. Tam metin taraması (nedenleriyle dışlananlar)"]),
    ("included", "Dahil etme", "Uygunluk değerlendirmesini geçen ve derlemeye (nicel ise meta-analize) kesin olarak "
     "dahil edilen çalışmaların listesi.", ["s. Tam metin taramasında dahil edilenler"]),
]

# Tam metin dosyalarının eserlerle eşleştirilme yöntemleri (r. Tam metinlerin bulunması; ftmatch.py)
MATCH_METHODS = {"doi": "DOI", "pmid": "PMID", "pmcid": "PMCID", "title": "Başlık (ilk sayfada)",
                 "title_fuzzy": "Başlık (benzer)", "filename": "Dosya adı", "manual": "Elle"}


# --- o–s: elle tarama, tam metinler, PRISMA ----------------------------------------------------------------------

# Eser kararlarının aşamaları (research_decisions.stage), sırayla: bir aşamada "exclude" kararı olan eser sonraki
# aşamalara girmez. auto: h. ön eleme, topic: j. konu özelinde tarama, ta: p. başlık-özet, retrieval: r. tam
# metin bulunamadı, ft: s. tam metin
# rel: l. İlişkili kayıtlar (geri çekilmiş) ve 4.3.1'den k. (yayımlanmış sürümü olan ön baskı); tek yazan
# api_research._auto_relations, iki adım da çağırır. auto: h. ve 4.3.1'den k. tam zenginleştirmeden sonra yeniden eleme.
# Aşama önceliği adım sırasından bağımsızdır: rel dışlaması (geri çekilmiş, h'de de yazılabilir) her zaman önce sayılır
# 4.1.2: topic (j) lang (m)'dan önce: konu taramasında dışlanan eser dil adımına girmez
STAGES = ["rel", "auto", "topic", "lang", "sim", "ta", "retrieval", "ft"]   # lang = m. Dil tespiti, sim = n. Konu benzerliği
STAGE_OF_STEP = {"relations": "rel", "filter": "auto", "topic_screen": "topic", "topic_ai": "sim", "ta_screen": "ta",
                 "fulltext": "retrieval", "ft_screen": "ft"}
# Otomatik kararları sunucuda hesaplanan aşamalar (kullanıcı kararı by_user ile korunur)
AUTO_STAGES = {"auto": "filter", "topic": "topic_screen", "sim": "topic_ai"}
DECISIONS = ("include", "exclude", "maybe")   # maybe: belirsiz (başlık-özette; tam metin aşamasına geçer)
# Hazır dışlama nedenleri (protokoldeki hariç tutma ölçütleri de seçenek olarak eklenir)
TA_REASONS = {"off_topic": "Konu dışı", "population": "Popülasyon uygun değil", "intervention": "Müdahale / maruziyet uygun değil",
              "outcome": "Sonuç uygun değil", "design": "Çalışma tasarımı uygun değil", "publication": "Yayın türü uygun değil",
              "other": "Diğer",
              # 4.3.3 aktif öğrenme: durma kuralı sağlanınca kalanlar taranmadan dışlanır (onayla; api_active)
              "stopped": "Taranmadı: aktif öğrenmede durma kuralı"}
FT_REASONS = {"population": "Popülasyon uygun değil", "intervention": "Müdahale / maruziyet uygun değil",
              "comparison": "Karşılaştırma uygun değil", "outcome": "Sonuç uygun değil / raporlanmamış",
              "design": "Çalışma tasarımı uygun değil", "review_article": "Konuyla ilgili derleme (ayrı sınıflandırıldı)",
              "data": "Yetersiz veri", "language": "Dil", "duplicate": "Aynı çalışmanın başka yayını", "other": "Diğer"}
RETRIEVAL_REASONS = {"not_retrieved": "Tam metne erişilemedi"}

# --- 4.1.0 PRISMA 2020 kutuları ve filtre satırları (v4 tasarımı §4) -----------------------------------------------
# Her dışlama (aşama, neden) bir kutuya ve kutuda filtre başına tekil bir satıra yazılır. Kutular: removed (taramadan
# önce çıkarılan), screening (Tarama: dışlanan), retrieval (erişilemeyen raporlar), eligibility (uygunluk: dışlanan).
PRISMA_BOXES = {"removed": "Taramadan önce çıkarılan", "screening": "Tarama: dışlanan",
                "retrieval": "Erişilemeyen raporlar", "eligibility": "Uygunluk: nedenleriyle dışlanan"}
PRISMA_LINES = {
    "duplicate": "Mükerrer kayıt", "date": "Tarih aralığı dışında", "language": "Dil uygun değil",
    "pubtype": "Yayın türü uygun değil", "preprint": "Yalnızca ön baskı", "retracted": "Geri çekilmiş / düzeltme / itiraz",
    "keyword": "Anahtar kelime ölçütünü karşılamıyor", "topic_ai": "Konu uygun değil",
    "design_ai": "Çalışma tipi uygun değil",
    "not_retrieved": "Tam metne erişilemedi", "other": "Diğer",
}
# (aşama, neden) → (kutu, satır); "*" aşamanın diğer nedenleri. ta / ft satırları neden başına (TA_REASONS / FT_REASONS).
PRISMA_MAP = {
    ("rel", "retracted"): ("removed", "retracted"), ("rel", "retracted_related"): ("removed", "retracted"),
    ("rel", "preprint_published"): ("removed", "duplicate"),
    ("auto", "year"): ("removed", "date"), ("auto", "language"): ("removed", "language"),
    ("auto", "format"): ("removed", "pubtype"), ("auto", "preprint"): ("removed", "preprint"),
    ("auto", "retracted"): ("removed", "retracted"), ("auto", "notice"): ("removed", "retracted"),
    ("lang", "*"): ("removed", "language"),
    ("topic", "topic_review"): ("removed", "pubtype"), ("topic", "topic_ai"): ("removed", "keyword"),
    ("topic", "*"): ("removed", "keyword"),
    ("sim", "sim_ai_design"): ("screening", "design_ai"), ("sim", "*"): ("screening", "topic_ai"),
    ("retrieval", "*"): ("retrieval", "not_retrieved"),
}


PRISMA_RULE = "4.3.2"   # PRISMA sayım kuralının sürümü: değişince önbellekteki sayılar (_stats_sig) yeniden hesaplanır
# 4.1.13 PRISMA ölçüte göre (kullanıcı): sonraki aşamalarda ön eleme ölçütleriyle aynı türden yapılan dışlamalar o
# ölçütün "taramadan önce çıkarılan" satırında sayılır (her ölçüt şemada tek satır); akış toplamları buna göre.
# (aşama, neden) → _prisma removed anahtarı.
CRITERION_MOVE = {("topic", "topic_review"): "format", ("ta", "publication"): "format",
                  ("ft", "review_article"): "format", ("ft", "language"): "language", ("ft", "duplicate"): "duplicates"}
_MOVE_LINE = {"format": "pubtype", "language": "language", "duplicates": "duplicate"}


def prisma_line(stage: str, reason: str | None) -> tuple[str, str, str]:
    """(kutu, satır anahtarı, satır adı). ta / ft: neden başına satır (anahtar "ta:<neden>" / "ft:<neden>")."""
    moved = CRITERION_MOVE.get((stage, reason))
    if moved:
        return "removed", _MOVE_LINE[moved], PRISMA_LINES[_MOVE_LINE[moved]]
    if stage in ("ta", "ft"):
        names = TA_REASONS if stage == "ta" else FT_REASONS
        key = reason if reason in names else "other"
        return ("screening" if stage == "ta" else "eligibility", f"{stage}:{key}", names.get(key, PRISMA_LINES["other"]))
    box, line = PRISMA_MAP.get((stage, reason)) or PRISMA_MAP.get((stage, "*")) or ("removed", "other")
    return box, line, PRISMA_LINES[line]


def prisma_snapshot(rows: list[dict], pool_in: int) -> dict:
    """Havuzun anlık PRISMA istatistiği. rows: [{stage, reason, n}] (research_pool'da state = 'out' sayıları,
    dışlayan son kararın aşaması ve nedeni). Dönüş: {boxes: {kutu: {total, lines: [{key, label, n}]}}, in_pool}."""
    boxes: dict[str, dict] = {}
    for r in rows:
        box, key, label = prisma_line(r["stage"], r.get("reason"))
        b = boxes.setdefault(box, {"label": PRISMA_BOXES[box], "total": 0, "lines": {}})
        line = b["lines"].setdefault(key, {"key": key, "label": label, "n": 0})
        line["n"] += int(r["n"])
        b["total"] += int(r["n"])
    order = list(PRISMA_BOXES)
    return {"in_pool": int(pool_in), "excluded": sum(b["total"] for b in boxes.values()),
            "boxes": {k: {**boxes[k], "lines": sorted(boxes[k]["lines"].values(), key=lambda x: -x["n"])}
                      for k in sorted(boxes, key=order.index)}}


def _clean_stage(d: dict, complete: bool, ctx=None) -> dict:
    """o / r: ctx = aşamanın özeti (candidates, decided, include, exclude, maybe, reasons, undecided, running)."""
    ctx = ctx or {}
    counts = {k: v for k, v in ctx.items() if k != "running"}
    if complete and counts.get("undecided"):
        raise StepError(f"Karar verilmemiş {counts['undecided']} eser var. Hepsine karar verin ya da kalanları toplu "
                        "karara bağlayın.")
    if complete and not counts.get("candidates"):
        raise StepError("Bu aşamada taranacak eser yok.")
    return {"counts": counts, "note": _text(d.get("note"), 1000)}


def _clean_fulltext(d: dict, complete: bool, ctx=None) -> dict:
    """p: ctx = {candidates, with_fulltext, not_retrieved, missing, inbox: {matched…}, running}. Tamamlamak için her
    eserin tam metni olmalı ya da "erişilemedi" işaretlenmiş olmalı; eşleşmesi önerilmiş dosyalar bağlanmış olmalı."""
    ctx = ctx or {}
    counts = {k: v for k, v in ctx.items() if k != "running"}
    if complete:
        if ctx.get("running"):
            raise StepError("Tam metin indirme ya da eşleştirme işi sürüyor; bitince tamamlayın.")
        if (counts.get("inbox") or {}).get("matched"):
            raise StepError(f"Eşleşmesi bulunmuş ama bağlanmamış {counts['inbox']['matched']} dosya var: "
                            "“Eşleşenleri bağla” ile bağlayın ya da listeden çıkarın.")
        if counts.get("missing"):
            raise StepError(f"Tam metni olmayan {counts['missing']} eser var. Tam metni ekleyin ya da “Erişilemedi” "
                            "olarak işaretleyin.")
    return {"counts": counts, "note": _text(d.get("note"), 1000)}


def _clean_prisma(d: dict, complete: bool, ctx=None) -> dict:
    return {"prisma": (ctx or {}).get("prisma") or {}, "note": _text(d.get("note"), 2000)}


def _clean_charms(d: dict, complete: bool, ctx=None) -> dict:
    """u. Veri çıkarımı (CHARMS, 4.4.1): form (alanlar), şablon; ctx = {works, fields, cells, filled, empty_works,
    running}. Tamamlamak için dahil edilen eser olmalı ve çıkarım görevi sürmemeli; boş hücreler engellemez
    (bildirilmeyen bilgi boş kalır)."""
    import charms
    ctx = ctx or {}
    try:
        fields = charms.clean_fields(d.get("fields")) if d.get("fields") is not None else charms.template(d.get("template"))
    except charms.FieldError as e:
        raise StepError(str(e))
    if complete:
        if not fields:
            raise StepError("Veri çıkarım formunda alan yok.")
        if not ctx.get("works"):
            raise StepError("s. Tam metin taramasında dahil edilen eser yok.")
        if ctx.get("running"):
            raise StepError("Yapay zekâ veri çıkarımı sürüyor; bitince ya da durdurunca tamamlayın.")
    tpl = d.get("template") if d.get("template") in charms.TEMPLATES else charms.DEFAULT_TEMPLATE
    return {"template": tpl, "fields": fields, "counts": {k: v for k, v in ctx.items() if k != "running"},
            "note": _text(d.get("note"), 1000)}


def _clean_rob(d: dict, complete: bool, ctx=None) -> dict:
    """ü. Yanlılık riski (PROBAST, 4.4.5): araç (PROBAST+AI / PROBAST); ctx = api_probast.step_ctx (sayılar).
    Değerlendirmeler adımın verisinde değil research_rob'da. Tamamlamak için dahil edilen her eserin değerlendirmesi
    tamamlanmış olmalı (tür ve bütün alan / uygulanabilirlik yargıları)."""
    import probast
    ctx = ctx or {}
    tool = d.get("tool") if d.get("tool") in probast.TOOLS else probast.DEFAULT_TOOL
    if complete:
        if not ctx.get("works"):
            raise StepError("s. Tam metin taramasında dahil edilen eser yok.")
        if ctx.get("incomplete"):
            raise StepError(f"{ctx['incomplete']} eserin değerlendirmesi eksik: çalışma türünü seçin, bütün alanları ve "
                            "uygulanabilirliği değerlendirin.")
    return {"tool": tool, "counts": {k: v for k, v in ctx.items() if k != "tool"}, "note": _text(d.get("note"), 1000)}


def _clean_refpool(d: dict, complete: bool, ctx=None) -> dict:
    """v. Referans havuzu (4.4.2): ctx = {included, refs, total, roles}. Tamamlamak için havuzda en az bir kaynak
    olmalı. Kaynaklar adımın verisinde değil research_refs'te; burada yalnızca sayılar ve not saklanır."""
    ctx = ctx or {}
    if complete and not ctx.get("total"):
        raise StepError("Referans havuzunda kaynak yok: dahil edilen çalışma ya da eklenmiş kaynak olmalı.")
    return {"counts": ctx, "note": _text(d.get("note"), 1000)}


def _clean_ref_fulltext(d: dict, complete: bool, ctx=None) -> dict:
    """w. Eksik tam metinler (4.4.3): ctx = api_reffiles.step_ctx (sayılar; "Erişilemedi" listesi sunucudan, istemciden
    değil). Tamamlamak için havuzun tam metni olmayan her eseri ya bulunmuş ya da "Erişilemedi" işaretlenmiş olmalı."""
    ctx = ctx or {}
    if complete and ctx.get("running"):
        raise StepError("Eşleştirme işi sürüyor; bitince tamamlayın.")
    if complete and ctx.get("missing"):
        raise StepError(f"Tam metni olmayan {ctx['missing']} kaynak var: PDF'ini ekleyin ya da “Erişilemedi” işaretleyin.")
    return {"counts": {k: v for k, v in ctx.items() if k not in ("unavailable_ids",)},
            "unavailable": ctx.get("unavailable_ids") or [], "note": _text(d.get("note"), 1000)}


def _clean_base(d: dict, complete: bool, ctx=None) -> dict:
    """x. Base makaleler (4.4.3, derleme): ctx = {base, with_fulltext}. Base makale eklemek isteğe bağlıdır."""
    return {"counts": ctx or {}, "note": _text(d.get("note"), 1000)}


def _clean_ref_scores(d: dict, complete: bool, ctx=None) -> dict:
    """y. Kaynak puanları (4.4.3): ctx = {total, scored, running}. Tamamlamak için havuzun her kaynağı puanlanmış olmalı."""
    ctx = ctx or {}
    if complete and ctx.get("running"):
        raise StepError("Puan hesabı sürüyor; bitince tamamlayın.")
    if complete and (not ctx.get("total") or ctx.get("scored", 0) < ctx["total"]):
        raise StepError("Kaynakların puanı hesaplanmadı (ya da havuza sonradan kaynak eklendi): “Puanları hesapla”.")
    return {"counts": ctx, "note": _text(d.get("note"), 1000)}


def _clean_writing(d: dict, complete: bool, ctx=None) -> dict:
    """z. Makale yazımı (4.4.3): ayarlar (kaynak sayısı, biçim, kaynak listesi) sunucuda yazımı başlatırken saklanır
    (ctx["settings"]); tamamlamak için bütün bölümler onaylanmış olmalı."""
    ctx = ctx or {}
    if complete and ctx.get("running"):
        raise StepError("Yazım sürüyor; bitince tamamlayın.")
    if complete and ctx.get("approved", 0) < ctx.get("sections", 1):
        raise StepError(f"Onaylanmamış bölüm var ({ctx.get('approved', 0)} / {ctx.get('sections')} onaylı).")
    s = ctx.get("settings") or {}
    return {"refs": s.get("refs"), "style": s.get("style"), "ref_ids": s.get("ref_ids") or [], "study": s.get("study") or {},
            "checklist": s.get("checklist") or {},
            "counts": {k: v for k, v in ctx.items() if k != "settings"}, "note": _text(d.get("note"), 1000)}


CLEANERS = {"ref_fulltext": _clean_ref_fulltext, "base_articles": _clean_base, "ref_scores": _clean_ref_scores,
            "writing": _clean_writing, "writing_original": _clean_writing, "refpool": _clean_refpool, "charms": _clean_charms, "rob": _clean_rob, "topic_ai": _clean_topic_ai, "topic_screen": _clean_topic_screen, "sources": _clean_sources, "dedup": _clean_prep, "relations": _clean_prep, "language": _clean_prep, "ta_screen": _clean_stage, "ft_screen": _clean_stage,
            "fulltext": _clean_fulltext, "prisma": _clean_prisma, "enrich_light": _clean_prep, "edit": _clean_edit, "filter": _clean_filter,
            "type": _clean_type, "topic": _clean_topic, "question": _clean_question, "keywords": _clean_keywords,
            "search": _clean_search, "merge": _clean_merge}


def clean(step: str, data: dict, complete: bool, ctx=None) -> dict:
    fn = CLEANERS.get(step)
    if not fn:
        raise StepError("Bu adım henüz hazır değil.")
    return fn(data if isinstance(data, dict) else {}, complete, ctx)


def query_tokens(q: str) -> set[str]:
    return {w for w in re.findall(r"[\w*]+", (q or "").lower()) if w not in ("and", "or", "not")}


def query_similarity(a: str, b: str) -> float:
    """İki sorgunun kelime kümesi benzerliği (Jaccard, 0–1); Boole işleçleri ve noktalama sayılmaz."""
    ta, tb = query_tokens(a), query_tokens(b)
    return len(ta & tb) / len(ta | tb) if ta and tb else 0.0


def missing_years(want: tuple, have: list[tuple]) -> list[list]:
    """Araştırmanın yıl aralığından (want; uçlar None = sınırsız) bağlı aramaların (have) kapsamadığı yıllar.
    Uçları sınırsız bir istekte yalnızca bilinen uçlar karşılaştırılır; tam kapsanıyorsa []."""
    lo, hi = want
    spans = sorted(((a if a is not None else -10 ** 6), (b if b is not None else 10 ** 6)) for a, b in have)
    cur = lo if lo is not None else -10 ** 6
    end = hi if hi is not None else 10 ** 6
    gaps = []
    for a, b in spans:
        if b < cur:
            continue
        if a > cur:
            gaps.append([cur, min(a - 1, end)])
        cur = max(cur, b + 1)
        if cur > end:
            break
    if cur <= end:
        gaps.append([cur, end])
    return [[None if g[0] <= -10 ** 6 else g[0], None if g[1] >= 10 ** 6 else g[1]] for g in gaps if g[0] <= g[1]]


# --- akış --------------------------------------------------------------------------------------------------

def source_types(rows: dict) -> list[str] | None:
    """d. adımında seçilen kaynak türleri (adım tamamlanmadıysa None: sonraki adımlar henüz bilinmiyor)."""
    row = rows.get("sources") or {}
    if row.get("state") not in ("done", "stale"):
        return None
    return list((row.get("data") or {}).get("types") or [])


def applies(step: tuple, kind: str | None) -> bool:
    return kind is None or kind in step[4]


def view(project: dict, rows: dict[str, dict]) -> list[dict]:
    """Adımların görünümü: durum (pending | draft | done | stale), açılabilir mi, uygulanıyor mu."""
    kind = project.get("kind")
    types = source_types(rows)
    out, blocked = [], False
    for key, letter, title, phase, kinds, ready in STEPS:
        row = rows.get(key) or {}
        applicable = applies((key, letter, title, phase, kinds, ready), kind)
        # d. Anahtar kelimeler (3.1.5'ten beri protokolde, kaynak seçiminden önce): kaynak türü henüz seçilmediyse ya da
        # yalnızca mevcut aramalar / kümeler seçildiyse isteğe bağlıdır (sonraki adımları beklemez); yeni literatür
        # taraması seçilince zorunludur. Kaynak türü seçilmeden önce sıradaki adım olarak önerilir (suggested).
        optional = key == "keywords" and (types is None or "new" not in types)
        state = row.get("state") or "pending"
        item = {"key": key, "letter": letter, "title": title, "phase": phase, "ready": ready,
                "applicable": applicable, "optional": optional, "state": state, "data": row.get("data") or {},
                "updated_at": row.get("updated_at"), "completed_at": row.get("completed_at"),
                "accessible": ready and applicable and not blocked,
                "suggested": key == "keywords" and types is None}
        out.append(item)
        if ready and applicable and not optional and state != "done":
            blocked = True
    return out


def current_step(steps: list[dict]) -> str | None:
    """Sıradaki iş: açılabilir ve tamamlanmamış ilk adım (hepsi bittiyse None)."""
    for s in steps:
        if s["accessible"] and s["state"] != "done" and (not s.get("optional") or s.get("suggested")):
            return s["key"]
    return None


def save(project: dict, rows: dict[str, dict], step: str, data: dict, complete: bool, ctx=None) -> dict:
    """Adım kaydının sonucu: {data, state, stale: [sonraki adımlar], changed, kind, design}.
    Veritabanına yazmaz (api_research yazar)."""
    if step not in STEP_KEYS:
        raise StepError("Bilinmeyen adım.", 404)
    steps = {s["key"]: s for s in view(project, rows)}
    s = steps[step]
    if not s["ready"]:
        raise StepError("Bu adım henüz hazır değil.", 409)
    if not s["applicable"]:
        raise StepError("Bu adım seçilen araştırma türünde uygulanmıyor.", 409)
    if not s["accessible"]:
        raise StepError("Önceki adımlar tamamlanmadan bu adıma geçilemez.", 409)
    new = clean(step, data, complete, ctx)
    old = (rows.get(step) or {}).get("data") or {}
    prev = (rows.get(step) or {}).get("state") or "pending"
    changed = json.dumps(new, sort_keys=True) != json.dumps(old, sort_keys=True)
    if complete:
        state = "done"
    elif prev == "done" and not changed:
        state = "done"
    else:
        state = "draft"
    # tamamlanmış kararı değişen (ya da tamamlanmışken taslağa dönen) adımdan sonraki tamamlanmış adımlar
    stale = []
    if prev in ("done", "stale") and (changed or state != "done") and not s.get("optional"):
        idx = STEP_KEYS.index(step)
        stale = [k for k in STEP_KEYS[idx + 1:] if (rows.get(k) or {}).get("state") == "done"]
    out = {"data": new, "state": state, "stale": stale, "changed": changed}
    if step == "type":
        out["kind"], out["design"] = new["kind"], new["design"]
    return out


def summary(project: dict, rows: dict[str, dict]) -> dict:
    steps = view(project, rows)
    active = [s for s in steps if s["ready"] and s["applicable"] and not s.get("optional")]
    cur = current_step(steps)
    return {"done": sum(s["state"] == "done" for s in active), "total": len(active),
            "current": cur, "current_title": next((s["title"] for s in steps if s["key"] == cur), None),
            "stale": sum(s["state"] == "stale" for s in active)}


# --- 4.0.1 araştırmayı bir adımdan yeniden başlatma -------------------------------------------------------------------
# Kararın aşaması → kararı yazan adım (STAGES sırasıyla). lang m. Dil tespiti'nde yazılır (STAGE_OF_STEP'te yok: adımın
# sonucu kayıtlara da yazıldığı için tamamlanınca karar aşaması olarak sayılmaz).
STEP_OF_STAGE = {"rel": "relations", "auto": "filter", "lang": "language", "topic": "topic_screen",
                 "sim": "topic_ai", "ta": "ta_screen", "retrieval": "fulltext", "ft": "ft_screen"}
RESTART_MIN = "sources"   # protokol (a–d) korunur; yeniden başlatma en erken e. Yayın kaynağı seçiminden


def restart_plan(step: str) -> dict:
    """step'ten (dahil) sonraki adımların sıfırlanacak verisi: adım satırları, karar aşamaları ve adımlara ait tablolar.
    Kütüphanenin verisi (kayıtlar, eserler, mükerrer / ilişki / dil sonuçları, gömme vektörleri, tam metinler) ve
    araştırmanın geçmişi (research_events) korunur."""
    if step not in STEP_KEYS or STEP_KEYS.index(step) < STEP_KEYS.index(RESTART_MIN):
        raise StepError("Araştırma en erken e. Yayın kaynağı seçimi adımından yeniden başlatılabilir.")
    steps = STEP_KEYS[STEP_KEYS.index(step):]
    return {"steps": steps,
            "stages": [st for st in STAGES if STEP_OF_STAGE[st] in steps],
            "records": "merge" in steps,                                  # g: araştırmanın eserleri (research_records)
            "similarity": "topic_ai" in steps,                            # n: puanlar (vektörler kütüphanenindir)
            "kw_scores": "topic_screen" in steps,                         # j: Bilgisiz eserlerin benzerlik puanları
            "ai_stages": [st for st, k in (("topic", "topic_screen"), ("leak", "topic_screen"), ("simai", "topic_ai"),
                                           ("ta", "ta_screen"), ("ft", "ft_screen")) if k in steps],
            "files": "fulltext" in steps,                                 # r: eşleştirilecek dosyalar
            "checkpoints": [k for k in CHECKPOINTS if k in steps]}        # 4.1.2 çalışma tablosundan çıkarılanlar


# --- 4.3.4 artımlı işleme (v4 tasarımı §5, Faz 7) -------------------------------------------------------------------
# research_pool.step_done: eserin geçtiği son hazırlık adımı (h–o). Adım tamamlanınca bir önceki adımı geçmiş eserler
# ilerler; sonradan eklenen aramaların eserleri (step_done boş ya da geride) yalnızca geride kaldıkları adımların onaylı
# ölçütlerinden geçer (önizleme + tek onay, api_catchup). Otomatik kararı olan adımlar CATCHUP_AUTO; diğerlerinin
# (i, k, l, o) yeni eserler için yapılacak işi ilgili adımda kalır.
CHAIN = STEP_KEYS[STEP_KEYS.index("filter"):STEP_KEYS.index("edit") + 1]
CATCHUP_AUTO = {"filter": "auto", "topic_screen": "topic", "language": "lang", "topic_ai": "sim"}


def chain_pos(step: str | None) -> int:
    """Zincirdeki sıra (-1: hiçbir adımı geçmemiş)."""
    return CHAIN.index(step) if step in CHAIN else -1


def chain_steps(steps: list[dict]) -> list[str]:
    """Araştırma türünde uygulanan zincir adımları (sırayla)."""
    return [s["key"] for s in steps if s["key"] in CHAIN and s["ready"] and s["applicable"]]


def chain_last(steps: list[dict]) -> str | None:
    """Kesintisiz tamamlanmış son zincir adımı (g. Birleştirme tamamlanmamışsa ya da h. tamamlanmamışsa None)."""
    by = {s["key"]: s for s in steps}
    if by["merge"]["state"] != "done":
        return None
    last = None
    for k in chain_steps(steps):
        if by[k]["state"] != "done":
            break
        last = k
    return last


def chain_prev(steps: list[dict], step: str) -> str | None:
    """Zincirde step'ten önce uygulanan adım (yoksa None)."""
    ks = chain_steps(steps)
    i = ks.index(step) if step in ks else 0
    return ks[i - 1] if i > 0 else None


def catalog() -> dict:
    """Arayüzün form seçenekleri."""
    return {
        "kinds": [{"value": k, "label": v[0], "designs": [{"value": d, "label": dl} for d, dl in v[1].items()]}
                  for k, v in KINDS.items()],
        "phases": PHASES,
        "languages": LANGUAGES,
        "types": [{"value": k, "label": v[0], "group": v[1]} for k, v in pubtypes.TYPES.items()],
        "type_groups": dict(pubtypes.GROUPS),
        "query_max": QUERY_MAX,
        "roles": list(ROLES),
        "prep_subs": [{"key": k, "title": t, "scoped": sc} for k, t, sc in PREP_SUBS],
        "screen_reasons": {**SCREEN_REASONS, **REVIEW_REASONS, **REL_REASONS, **TOPIC_REASONS, **SIM_REASONS},
        "sim_default_model": SIM_DEFAULT_MODEL,
        "kw_classes": KW_CLASSES, "review_signals": REVIEW_SIGNALS, "review_default": REVIEW_DEFAULT,
        "proto_filters": list(PROTO_FILTERS), "match_methods": MATCH_METHODS,
        "prisma_stages": [{"key": k, "title": t, "desc": d, "steps": st} for k, t, d, st in PRISMA_STAGES],
        "formats": pubtypes.format_vocabulary(), "designs": pubtypes.design_vocabulary(),
        "format_groups": dict(pubtypes.FORMAT_GROUPS), "design_groups": dict(pubtypes.DESIGN_GROUPS),
        "step_subs": STEP_SUBS, "checkpoints": list(CHECKPOINTS),
        "restart_from": STEP_KEYS[STEP_KEYS.index(RESTART_MIN):],
        "source_types": SOURCE_TYPES,
        "ta_reasons": TA_REASONS, "ft_reasons": FT_REASONS, "retrieval_reasons": RETRIEVAL_REASONS,
    }
