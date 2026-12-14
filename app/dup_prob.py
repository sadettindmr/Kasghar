"""Mükerrer öneri çiftleri için olasılık puanı (v4 tasarımı §7.2, B6; 4.3.1). Saf modül.

Aday çift (aynı ilk yazar ya da benzer başlık, trigram benzerliği ≥ 0,8) birkaç özellikle lojistik modele girer; çıktı
"aynı çalışma" olasılığıdır. Katsayılar kütüphanedeki kullanıcı kararlarından öğrenildi: elle birleştirilmiş eserlerdeki
çiftler (aynı çalışma) ve "mükerrer değil" denen çiftler (4.3.1'de ~19.500 / ~2.700 çift, L2). Öğrenme
verisi kullanıcının kararları olduğu için olasılık bir ön sıralama ve bant ölçüsüdür; karar yine kullanıcınındır.

Bantlar (BANDS): yüksek (topluca bağlanabilir), orta (yapay zekâya ve kullanıcıya), düşük (büyük olasılıkla ayrı
yayınlar; topluca "mükerrer değil" denebilir).
"""
import math
import re
import unicodedata

# özellik sırası COEF ile aynı
FEATURES = ("bias", "sim", "same_title", "short_title", "year_same", "year_diff", "author_same", "author_diff",
            "journal_same", "journal_diff", "pages_same", "pages_diff", "doi_shared", "doi_one", "type_diff",
            "generic", "abstract_both")
# Uygulama dışında, kütüphanedeki kararlarla öğrenildi (4.3.1; ayrık %20 test: AUC 0,91, yalnızca başlık benzerliği
# 0,68; ≥ 0,95 bandında çiftlerin %98–99'u, 0,3 altında ~%17'si aynı çalışma). Değişirse MODEL_VERSION artar.
MODEL_VERSION = "1"
COEF = {"bias": -3.612, "sim": 4.381, "same_title": 0.566, "short_title": -1.534, "year_same": 1.098,
        "year_diff": -1.098, "author_same": 0.697, "author_diff": -1.039, "journal_same": 0.986, "journal_diff": -1.135,
        "pages_same": 0.623, "pages_diff": -2.198, "doi_shared": 0.0, "doi_one": -0.338, "type_diff": -0.082,
        "generic": -1.776, "abstract_both": 1.251}
SIM_MIN = 0.8   # aday eşiği; sim özelliği (sim − SIM_MIN) / (1 − SIM_MIN) olarak girer

HIGH = 0.95   # bu ve üstü: yüksek bant
LOW = 0.3     # bunun altı: düşük bant
BANDS = (("high", "Yüksek"), ("mid", "Orta"), ("low", "Düşük"))
SHORT_TITLE = 40   # bundan kısa başlık daha az ayırt edici


def _norm(s) -> str:
    s = unicodedata.normalize("NFKD", str(s or "")).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", "", s)


def _pages(s) -> str:
    """Sayfa aralığının ilk sayfası (e-sayfa numarası da olur)."""
    m = re.match(r"\s*([A-Za-z]*\d+)", str(s or ""))
    return m.group(1).lower() if m else ""


def features(p: dict) -> list[float]:
    """p: sim, ta / tb (normalleştirilmiş başlık), ya / yb, fa / fb (ilk yazar), ca / cb (dergi), pa / pb (sayfa),
    da / db (DOI kümeleri), xa / xb (biçim etiketi), generic (başlık yaygın), aba / abb (özet var mı)."""
    ta, tb = p.get("ta") or "", p.get("tb") or ""
    ya, yb = p.get("ya"), p.get("yb")
    fa, fb = p.get("fa") or "", p.get("fb") or ""
    ca, cb = _norm(p.get("ca")), _norm(p.get("cb"))
    pa, pb = _pages(p.get("pa")), _pages(p.get("pb"))
    da, db = set(p.get("da") or ()), set(p.get("db") or ())
    xa, xb = p.get("xa") or "", p.get("xb") or ""
    known = lambda u, v: bool(u) and bool(v)
    return [
        1.0,
        (float(p.get("sim") or 0) - SIM_MIN) / (1 - SIM_MIN),
        float(bool(ta) and ta == tb),
        float(min(len(ta), len(tb)) < SHORT_TITLE),
        float(ya is not None and ya == yb),
        float(ya is not None and yb is not None and ya != yb),
        float(known(fa, fb) and fa == fb),
        float(known(fa, fb) and fa != fb),
        float(known(ca, cb) and (ca == cb or ca.startswith(cb) or cb.startswith(ca))),
        float(known(ca, cb) and not (ca == cb or ca.startswith(cb) or cb.startswith(ca))),
        float(known(pa, pb) and pa == pb),
        float(known(pa, pb) and pa != pb),
        float(bool(da & db)),
        float(bool(da) != bool(db)),
        float(known(xa, xb) and xa != xb),
        float(bool(p.get("generic"))),
        float(bool(p.get("aba")) and bool(p.get("abb"))),
    ]


def probability(p: dict) -> float:
    x = features(p)
    z = sum(COEF.get(k, 0.0) * v for k, v in zip(FEATURES, x))
    return 1.0 / (1.0 + math.exp(-max(-30.0, min(30.0, z))))


def band(prob: float) -> str:
    return "high" if prob >= HIGH else "mid" if prob >= LOW else "low"
