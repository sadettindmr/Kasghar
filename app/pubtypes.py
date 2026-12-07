"""Kasghar'ın ortak yayın türü sözlüğü.

Her kaynak yayın türünü kendi adlarıyla bildirir (Crossref "journal-article", PubMed
"Review", OpenAlex "conference-abstract" …). Kaynaklar bu terimleri önce kendi Türkçe
etiketine çevirir (summarize → type_label); catalog.derive bu etiketi buradaki sözlükle
Kasghar türüne eşler. Böylece tür filtresi, renkler ve dışa aktarma tüm kaynaklarda aynı
türleri kullanır. Eşleme tablosu Ayarlar > Yayın türleri sekmesinde kaynaklara göre gösterilir
(GET /api/types).

Yeni bir kaynak eklendiğinde: kaynak sınıfının type_terms özniteliğinde kendi terimlerini ve
Türkçe etiketlerini verir; etiket aşağıdaki LABEL_TO_TYPE'ta yoksa buraya eklenir.

İki eksen: yayın türü (biçim: dergi makalesi, editöryal, bildiri, ön baskı…; kayıtlarda type_label) ile
çalışma türü (tasarım: derleme / özgün ve alt türleri; kayıtlarda design_label) ayrıdır. Kaynakların tek etiketi
önce eski ortak sözlükte (TYPES; ör. "Derleme", "Randomize kontrollü çalışma") çözülür, sonra SPLIT ile iki eksene
ayrılır. Tasarım yalnızca türü güvenilir sınıflayan kaynaklarda (Source.type_reliable: PubMed, Europe PMC; MEDLINE
yayın türleri ve MeSH başlıkları) güvenilir sayılır (design_reliable); biçim bu kaynaklarda ya da "dergi makalesi /
diğer" dışında bir biçimse güvenilirdir (format_reliable: Crossref'in "journal-article"ı editöryal, mektup ve
derlemeyi de kapsar).
"""

from __future__ import annotations

# Gruplar (sıra arayüzdeki sıradır)
GROUPS = [
    ("article", "Makaleler"),
    ("review", "Derlemeler"),
    ("study", "Çalışma türleri"),
    ("guidance", "Kılavuz ve standartlar"),
    ("opinion", "Görüş ve yazışma"),
    ("notice", "Bildirimler"),
    ("preprint", "Ön baskılar"),
    ("conference", "Bildiriler"),
    ("book", "Kitaplar"),
    ("thesis", "Tez ve raporlar"),
    ("data", "Veri ve ek materyal"),
    ("other", "Diğer"),
]
GROUP_LABELS = dict(GROUPS)

# Kasghar türleri: kimlik -> (Türkçe ad, grup). Ad, kayıtlarda type_label olarak saklanır.
TYPES = {
    "journal_article": ("Dergi makalesi", "article"),
    "review": ("Derleme", "review"),
    "systematic_review": ("Sistematik derleme", "review"),
    "meta_analysis": ("Meta-analiz", "review"),
    "rct": ("Randomize kontrollü çalışma", "study"),
    "clinical_trial": ("Klinik çalışma", "study"),
    "observational": ("Gözlemsel çalışma", "study"),
    "case_report": ("Olgu sunumu", "study"),
    "trial_registration": ("Klinik çalışma kaydı", "study"),   # ClinicalTrials.gov kaydı (makale değil)
    "guideline": ("Kılavuz", "guidance"),
    "standard": ("Standart", "guidance"),
    "editorial": ("Editöryal", "opinion"),
    "letter": ("Mektup", "opinion"),
    "comment": ("Yorum", "opinion"),
    "erratum": ("Düzeltme (erratum)", "notice"),
    "retraction_notice": ("Geri çekme bildirimi", "notice"),
    "preprint": ("Ön baskı (preprint)", "preprint"),
    "conference_paper": ("Bildiri", "conference"),
    "conference_abstract": ("Bildiri özeti", "conference"),
    "proceedings": ("Bildiri kitabı", "conference"),
    "book": ("Kitap", "book"),
    "book_chapter": ("Kitap bölümü", "book"),
    "reference_entry": ("Başvuru maddesi", "book"),
    "thesis": ("Tez", "thesis"),
    "report": ("Rapor", "thesis"),
    "dataset": ("Veri seti", "data"),
    "supplementary": ("Ek materyal", "data"),
    "peer_review": ("Hakem değerlendirmesi", "other"),
    "other": ("Diğer", "other"),
}
_BY_LABEL = {label.lower(): key for key, (label, _) in TYPES.items()}

# Kaynakların Türkçe etiketleri ve ham terimleri -> Kasghar türü (TYPES'taki adlar zaten eşleşir)
LABEL_TO_TYPE = {
    "derleme kitap": "book", "başvuru kitabı": "book", "rapor bölümü": "report",
    "bileşen": "supplementary", "dergi sayısı": "other", "dergi": "other", "ek metin": "other",
    "kütüphane rehberi": "other", "hibe": "other", "web sayfası": "other", "yayımlanmamış": "other",
    "sunum": "other", "araştırma çıktısı": "other",   # CORE belge türleri (makale / tez dışı depo çıktıları)
    "geri çekilmiş yayın": "journal_article",   # durum, tür değil: geri çekilme işareti ayrıca tutulur
    "conference-abstract": "conference_abstract", "conference-paper": "conference_paper",
    "data-paper": "dataset", "posted-content": "preprint", "peer-review": "peer_review",
}


# Elle değiştirilen eşlemeler: (kaynak, etiket küçük harf) -> Kasghar türü (type_overrides tablosu;
# main.load_type_overrides açılışta ve her değişiklikte günceller)
OVERRIDES: dict[tuple[str, str], str] = {}


# --- iki eksen ---------------------------------------------------------------------------------------

# Yayın türü (biçim): kimlik -> (Türkçe ad, grup)
FORMAT_GROUPS = [("article", "Makaleler"), ("opinion", "Görüş ve yazışma"), ("notice", "Bildirimler"),
                 ("preprint", "Ön baskılar"), ("conference", "Bildiriler"), ("book", "Kitaplar"),
                 ("thesis", "Tez ve raporlar"), ("guidance", "Kılavuz ve standartlar"),
                 ("registration", "Çalışma kayıtları"), ("data", "Veri ve ek materyal"), ("other", "Diğer")]
FORMATS = {k: TYPES[k] for k in (
    "journal_article", "editorial", "letter", "comment", "erratum", "retraction_notice", "preprint",
    "conference_paper", "conference_abstract", "proceedings", "book", "book_chapter", "reference_entry",
    "thesis", "report", "guideline", "standard", "dataset", "supplementary", "peer_review", "other")}
FORMATS["trial_registration"] = ("Klinik çalışma kaydı", "registration")

# Çalışma türü (tasarım): kimlik -> (Türkçe ad, grup: review derleme | original özgün)
DESIGN_GROUPS = [("review", "Derleme"), ("original", "Özgün çalışma")]
DESIGNS = {
    "narrative_review": ("Anlatı derlemesi", "review"),
    "systematic_review": ("Sistematik derleme", "review"),
    "meta_analysis": ("Meta-analiz", "review"),
    "scoping_review": ("Kapsam derlemesi", "review"),
    "rct": ("Randomize kontrollü çalışma", "original"),
    "clinical_trial": ("Klinik çalışma (randomize olmayan / belirtilmemiş)", "original"),
    "cohort": ("Kohort çalışması", "original"),
    "case_control": ("Vaka-kontrol çalışması", "original"),
    "cross_sectional": ("Kesitsel çalışma", "original"),
    "observational": ("Gözlemsel çalışma (diğer)", "original"),
    "case_report": ("Olgu sunumu / olgu serisi", "original"),
    "diagnostic": ("Tanısal doğruluk çalışması", "original"),
    "prognostic": ("Prognostik / tahmin modeli çalışması", "original"),
    "experimental": ("Deneysel / laboratuvar çalışması", "original"),
    "qualitative": ("Nitel çalışma", "original"),
}
_DESIGN_BY_LABEL = {label.lower(): key for key, (label, _) in DESIGNS.items()}

# Eski tek sözlükteki tür -> (yayın türü, çalışma türü)
SPLIT = {"review": ("journal_article", "narrative_review"), "systematic_review": ("journal_article", "systematic_review"),
         "meta_analysis": ("journal_article", "meta_analysis"), "rct": ("journal_article", "rct"),
         "clinical_trial": ("journal_article", "clinical_trial"), "observational": ("journal_article", "observational"),
         "case_report": ("journal_article", "case_report")}

# MEDLINE yayın türleri (PublicationType) -> çalışma türü (öncelik sırasıyla). Yayın türü yoksa yalnızca çalışma
# tasarımını anlatan MeSH başlıklarına bakılır (Cohort Studies…); "Prognosis", "Risk Assessment" gibi konu başlıkları
# tasarım değildir (bir derleme de bu başlıkları taşır), kullanılmaz.
PUBTYPE_TERMS = [
    ("meta-analysis", "meta_analysis"), ("network meta-analysis", "meta_analysis"),
    ("systematic review", "systematic_review"), ("scoping review", "scoping_review"),
    ("randomized controlled trial", "rct"), ("randomized controlled trial, veterinary", "rct"),
    ("clinical trial", "clinical_trial"), ("clinical trial, phase i", "clinical_trial"),
    ("clinical trial, phase ii", "clinical_trial"), ("clinical trial, phase iii", "clinical_trial"),
    ("clinical trial, phase iv", "clinical_trial"), ("controlled clinical trial", "clinical_trial"),
    ("pragmatic clinical trial", "clinical_trial"), ("equivalence trial", "clinical_trial"),
    ("case reports", "case_report"),
    ("observational study", "observational"), ("observational study, veterinary", "observational"),
    ("review", "narrative_review"), ("review-article", "narrative_review"),
]
MESH_TERMS = [
    ("case-control studies", "case_control"), ("cross-sectional studies", "cross_sectional"),
    ("cohort studies", "cohort"), ("prospective studies", "cohort"), ("retrospective studies", "cohort"),
    ("longitudinal studies", "cohort"),
]


def _first(terms, table) -> str | None:
    order = [k for _, k in table]
    look = dict(table)
    found = {look[t.strip().lower()] for t in terms or [] if isinstance(t, str) and t.strip().lower() in look}
    return min(found, key=order.index) if found else None


def split_key(legacy: str | None) -> tuple[str | None, str | None]:
    """Eski ortak türden (TYPES) yayın türü ve çalışma türü anahtarları."""
    if not legacy:
        return None, None
    if legacy in SPLIT:
        return SPLIT[legacy]
    return (legacy if legacy in FORMATS else "other"), None


def design_from_terms(pub_types, mesh=None) -> str | None:
    """MEDLINE yayın türlerinden, yoksa tasarım MeSH başlıklarından çalışma türü (öncelik: meta-analiz > sistematik
    derleme > kapsam derlemesi > RCT > klinik çalışma > olgu sunumu > gözlemsel > anlatı derlemesi). Yoksa None."""
    return _first(pub_types, PUBTYPE_TERMS) or _first(mesh, MESH_TERMS)


def classify(label: str | None, source: str | None, terms=None, reliable: bool = False) -> dict:
    """Kaynağın etiketinden (ve varsa ham yayın türleri / MeSH başlıklarından: terms = (yayın türleri, mesh)) iki eksen:
    {type_label (yayın türü adı), design_label (çalışma türü adı ya da None), format_reliable, design_reliable}."""
    fmt, design = split_key(type_key(label, source))
    if reliable and terms:   # MEDLINE: tüm yayın türleri ve MeSH başlıkları (ilk eşleşen etiketten daha ayrıntılı)
        design = design_from_terms(*terms) or design
    return {"type_label": FORMATS[fmt][0] if fmt else None,
            "design_label": DESIGNS[design][0] if design else None,
            "format_reliable": bool(fmt) and (reliable or fmt not in ("journal_article", "other")),
            "design_reliable": bool(design) and reliable}


def format_key(label: str | None) -> str | None:
    """Yayın türü adından (ya da eski etiketten) yayın türü anahtarı."""
    return split_key(type_key(label))[0] if label else None


def design_key(label: str | None) -> str | None:
    """Çalışma türü adından anahtar (eski etiketlerden de: "Derleme" -> narrative_review)."""
    if not label:
        return None
    low = label.strip().lower()
    return _DESIGN_BY_LABEL.get(low) or split_key(type_key(label))[1]


def format_vocabulary() -> list[dict]:
    groups = dict(FORMAT_GROUPS)
    return [{"key": k, "label": label, "group": g, "group_label": groups[g]} for k, (label, g) in FORMATS.items()]


def design_vocabulary() -> list[dict]:
    groups = dict(DESIGN_GROUPS)
    return [{"key": k, "label": label, "group": g, "group_label": groups[g]} for k, (label, g) in DESIGNS.items()]


def default_key(label: str | None) -> str | None:
    """Sözlükteki varsayılan eşleme (elle değişiklikler hariç)."""
    if not label:
        return None
    low = label.strip().lower()
    return _BY_LABEL.get(low) or LABEL_TO_TYPE.get(low) or "other"


def type_key(label: str | None, source: str | None = None) -> str | None:
    """Kaynağın tür etiketinden (veya ham teriminden) Kasghar türü; boşsa None. source verilirse
    o kaynak için elle yapılan eşleme önceliklidir."""
    if not label:
        return None
    if source and (k := OVERRIDES.get((source, label.strip().lower()))) in TYPES:
        return k
    return default_key(label)


def normalize(label: str | None, source: str | None = None) -> str | None:
    """Kaynağın etiketini Kasghar türünün adına çevirir (kayıtlarda saklanan type_label)."""
    key = type_key(label, source)
    return TYPES[key][0] if key else None


def group_of(label: str | None) -> str:
    """Yayın türünün grubu (iki eksenli sözlükte; eski etiketler de çözülür)."""
    key = format_key(label)
    return FORMATS[key][1] if key in FORMATS else "other"


def vocabulary() -> list[dict]:
    """Ayarlar sekmesi ve düzeltme formu için tür listesi (gruplu)."""
    return [{"key": k, "label": label, "group": g, "group_label": GROUP_LABELS[g]}
            for k, (label, g) in TYPES.items()]


def source_mappings(sources) -> list[dict]:
    """Her kaynağın kendi terimleri -> Kasghar türü (Ayarlar > Yayın türleri)."""
    out = []
    for src in sources:
        rows = []
        for term, label in (getattr(src, "type_terms", None) or {}).items():
            key, default = type_key(label, src.id), default_key(label)
            fmt, design = split_key(key)
            rows.append({"term": term, "source_label": label, "type": key, "default": default,
                         "overridden": key != default, "label": TYPES[key][0], "group": TYPES[key][1],
                         "format": FORMATS[fmt][0] if fmt else None, "design": DESIGNS[design][0] if design else None})
        if rows:
            out.append({"source": src.id, "name": src.name, "note": getattr(src, "type_note", None),
                        "reliable": bool(getattr(src, "type_reliable", False)), "rows": rows})
    return out
