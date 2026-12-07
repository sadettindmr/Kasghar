"""
Arama kaynağı arayüzü.

Yeni bir kaynak eklemek için:
  1. Bu klasörde Source'tan türeyen bir sınıf yazın (örnek: crossref.py).
  2. sources/__init__.py içindeki SOURCES listesine ekleyin.

Kütüphane sayfası ve Ayarlar sayfası formlarını search_options ve settings_fields
şemalarından otomatik oluşturur; arayüzde ayrıca değişiklik gerekmez.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Iterator

from common import Progress, SourceError

EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


@dataclass
class Field:
    """Arayüzde gösterilecek bir form alanı (ayar veya arama seçeneği)."""

    key: str
    label: str
    type: str = "text"  # text | email | secret | select | number
    help: str = ""
    placeholder: str = ""
    options: list[tuple[str, str]] = field(default_factory=list)  # select: (değer, etiket)
    default: Any = None

    def to_dict(self) -> dict:
        return {
            "key": self.key, "label": self.label, "type": self.type,
            "help": self.help, "placeholder": self.placeholder,
            "options": [{"value": v, "label": l} for v, l in self.options],
            "default": self.default,
        }

    def clean(self, value):
        """Değeri doğrular ve normalleştirir; boş değer için None döner."""
        if isinstance(value, str):
            value = value.strip()
        if value in ("", None):
            return None
        if self.type == "email" and not EMAIL_RE.match(str(value)):
            raise ValueError(f"{self.label}: geçerli bir e-posta adresi girin")
        if self.type == "select" and value not in {v for v, _ in self.options}:
            raise ValueError(f"{self.label}: geçersiz seçim")
        if self.type == "number":
            try:
                value = int(value)
            except (TypeError, ValueError):
                raise ValueError(f"{self.label}: sayı olmalı") from None
            if value <= 0:
                raise ValueError(f"{self.label}: sıfırdan büyük olmalı")
        return value


@dataclass
class SearchQuery:
    keywords: str
    from_year: int | None
    to_year: int | None
    max_results: int | None
    options: dict[str, Any]
    since: str | None = None  # YYYY-MM-DD: yalnızca bu tarihten sonra eklenenler (artımlı)


class Source:
    """Bir arama kaynağı. Alt sınıflar sınıf özniteliklerini ve metotları doldurur."""

    id: str = ""              # URL ve dosya adlarında kullanılır (ör. "crossref")
    name: str = ""            # arayüzde görünen ad
    abbr: str = ""            # kaynak seçicideki rozet (ör. "CR")
    tagline: str = ""         # kaynak seçicide adın altındaki kısa tanım
    description: str = ""
    homepage: str = ""
    max_results: int | None = None  # kaynağın tek aramada izin verdiği en fazla kayıt (None: sınır yok)
    page_size: int = 100      # bir istekte gelen kayıt sayısı (kalan süre tahmini için)
    settings_fields: list[Field] = []  # Ayarlar sayfası: API anahtarı, e-posta vb.
    search_options: list[Field] = []   # Kütüphane sayfası > Filtreler ve seçenekler
    # Kütüphane sayfasında kaynağın altında madde madde gösterilen bilgiler:
    # indirme sınırı, aranan alanlar, hız sınırı, gelen veriler vb.
    facts: list[str] = []
    # Kurum (üniversite) ağından erişimin bu kaynakta bir fark yaratıp yaratmadığı; "… hakkında"
    # kutusunda son madde olarak gösterilir
    access_note: str = ("Üniversite ağı: arama ve üst veriler herkese açıktır, kurum ağından bağlanmak sonucu "
                        "değiştirmez. Abonelikli (ücretli) makalelerin tam metinleri yalnızca yayıncı sitesinde, "
                        "kurum ağı veya proxy üzerinden açılır; Kasghar şimdilik yalnızca açık erişim tam metinleri indirir.")
    # Kütüphane sayfasının "Gelişmiş" bölümünde kaynağa özgü seçeneklerin yanında gösterilen
    # ortak alanlar; kaynak desteklemiyorsa listeden çıkarılır.
    common_options: tuple[str, ...] = ("max_results", "filename")
    # Artımlı arama: SearchQuery.since verildiğinde yalnızca o tarihten sonra eklenen /
    # güncellenen kayıtları getirebiliyorsa True (tekrarlanan aramada "yalnızca yenileri getir").
    supports_incremental: bool = False
    # Aramanın parmak izine girmeyen seçenekler (sonuç kümesini değiştirmeyenler, ör. sıralama)
    fingerprint_ignore: tuple[str, ...] = ("sort",)
    # Kütüphane sayfasında seçilebilir mi (False: ör. dosyadan içe aktarılan kayıtlar)
    searchable: bool = True
    # API anahtarı olmadan çalışmaz mı (ör. Scopus); otomatik bağlantı testleri anahtar yoksa atlanır
    requires_key: bool = False
    # Kullanım maliyeti (veri tamamlamada ucuzdan pahalıya sıralama): 0 ücretsiz ve cömert sınırlı
    # (PubMed, Crossref, Europe PMC, OpenCitations), 1 ücretsiz ama sıkı hız sınırlı / anahtarlı (CORE,
    # Semantic Scholar), 2 bütçe veya kota harcar (OpenAlex günlük $, Scopus haftalık kota)
    # Kaynağın dil alanı yayıncı / indeksleyici bilgisi mi (PubMed, Europe PMC: makalenin yayın dili)? Öyleyse dil
    # doğrulaması (lang.validate) uyuşmazlığı yalnızca işaretler, düzeltmez; değilse (yoksa ya da kaynağın kendi
    # tahminiyse: OpenAlex, CORE) yeterince açık tahminle düzeltilebilir.
    language_reliable: bool = False
    # yayın türü ve çalışma tasarımı güvenilir mi (MEDLINE yayın türleri ve MeSH: PubMed, Europe PMC). Otomatik
    # elemede yayın türü / çalışma türü ölçütleri yalnızca güvenilir bilgisi olan eserlere uygulanır
    type_reliable: bool = False
    cost: int = 0
    # E-posta / anahtar alanları yalnızca isteğe bağlı (ör. OpenCitations erişim belirteci): boşken de kullanılır
    credentials_optional: bool = False
    # Kaynağın yayın türü terimleri -> kaynağın Türkçe etiketi (summarize'daki type_label).
    # Etiketler pubtypes sözlüğüyle Kasghar türüne eşlenir; Ayarlar > Yayın türleri sekmesi.
    type_terms: dict[str, str] = {}
    type_note: str | None = None  # eşleme tablosunun altındaki açıklama (ör. öncelik sırası)

    # --- kotalar (Admin > Ayarlar > Kaynaklar) ---
    def observe(self, **values) -> None:
        """Son yanıtlardan gözlenen kota bilgilerini saklar (ör. OpenAlex günlük bütçe kalanı)."""
        import time as _time
        if not hasattr(self, "_observed"):
            self._observed = {}
        self._observed.update({k: v for k, v in values.items() if v not in (None, "")}, at=_time.time())

    @property
    def observed(self) -> dict:
        return getattr(self, "_observed", {})

    def quota(self, settings: dict) -> list[dict]:
        """Kaynağın sınırları ve kotaları: [{label, value, note?}]. Alt sınıflar rate_quota ile hız
        ve bütçe satırları ekler."""
        rows = [{"label": "Tek aramada en fazla kayıt",
                 "value": f"{self.max_results:,}".replace(",", ".") if self.max_results else "Sınır yok"}]
        return rows + self.rate_quota(settings)

    def rate_quota(self, settings: dict) -> list[dict]:
        return []

    # --- Literatür taraması (çok kaynaklı) ---
    # Ortak yayın türü anahtarı (pubtypes) -> kaynağın tür seçeneğinin değeri (tek tür seçilince kaynakta uygulanır)
    multi_type_options: dict[str, str] = {}
    multi_type_option_key: str | None = None

    def multi_options(self, crit: dict, settings: dict) -> tuple[dict, set[str], set[str]]:
        """Ortak uygunluk ölçütlerini (criteria.py) kaynağın arama seçeneklerine çevirir.
        Döner: (seçenekler, kaynakta uygulanan ölçütler, bu kaynakta hiç uygulanamayanlar).
        Kalan ölçütler indirildikten sonra Kasghar tarafından süzülür."""
        return {}, set(), {"open_access", "humans"}

    def _multi_type(self, crit: dict, opts: dict, native: set) -> None:
        types = crit.get("types") or []
        if self.multi_type_option_key and len(types) == 1 and types[0] in self.multi_type_options:
            opts[self.multi_type_option_key] = self.multi_type_options[types[0]]
            native.add("types")

    def credentials_ready(self, settings: dict) -> tuple[bool, str | None]:
        """Literatür taramasında seçilebilir mi: e-posta veya API anahtarı alanı olan kaynaklarda en az
        biri girilmiş olmalı (Genel'deki iletişim e-postası sayılır); anahtar zorunlu kaynakta anahtar."""
        creds = [f for f in self.settings_fields if f.type in ("email", "secret")]
        if not creds or self.credentials_optional:
            return True, None
        if self.requires_key and not settings.get("api_key"):
            return False, "API anahtarı girilmemiş"
        if any(settings.get(f.key) for f in creds):
            return True, None
        return False, " / ".join(f.label for f in creds) + " girilmemiş"

    def query_preview(self, query: SearchQuery) -> str:
        """Kaynağa gönderilecek sorgunun okunur hâli (literatür taraması önizlemesi)."""
        return query.keywords

    # --- alt sınıfların uygulayacağı metotlar ---
    def count(self, query: SearchQuery, settings: dict) -> int:
        """Eşleşen kayıt sayısı (indirme yapmadan)."""
        raise NotImplementedError

    def count_details(self, query: SearchQuery, settings: dict) -> tuple[int, list[str]]:
        """Sonuç sayısı ve sayının yanında gösterilecek notlar (ör. tahmini maliyet).
        Varsayılan: count() ve not yok."""
        return self.count(query, settings), []

    def fetch(self, query: SearchQuery, settings: dict,
              progress: Progress, start: int = 0) -> Iterator[dict]:
        """Kayıtları üretir. progress.start(total, target) ve progress.advance(n)
        çağrılmalı (n: baştan itibaren alınan kayıt sayısı); uzun beklemelerde
        progress.sleep kullanılmalı (iptal için). start > 0 ise kesintiden sonra devam:
        ilk start kayıt atlanır (kaynak destekliyorsa sayfalamayla; birkaç kaydın tekrar
        gelmesi sorun değildir, kayıtlar güncellenir)."""
        raise NotImplementedError

    def to_bibtex(self, item: dict, used_keys: set, overrides: dict | None = None) -> str:
        """BibTeX girdisi. overrides (bibtex.apply_overrides) sonunda uygulanmalı:
        başlık biçimi ve aynı eserin diğer kayıtlarından gelen alanlar için."""
        raise NotImplementedError

    def summarize(self, item: dict) -> dict:
        """Kaydın kaynaktan bağımsız özeti (veritabanı listesi ve ayrıntı paneli).

        Anahtarlar (yoksa atlanabilir): title, authors (liste, "Ad Soyad"),
        creators (liste, {family, given, name}; dışa aktarma için), year,
        container, entry_type (BibTeX türü), type_label (Türkçe tür adı),
        csl_type (CSL türü), language (kaynağın bildirdiği dil kodu), doi, url,
        publisher, volume, issue, pages, issn (liste), isbn (liste), subjects
        (liste), abstract, published (YYYY[-MM[-DD]]), cited_by (atıf sayısı),
        pmid, pmcid (PubMed / PMC kimlikleri), openalex (OpenAlex kimliği), oa_url
        (açık erişim bağlantısı).
        """
        raise NotImplementedError

    # Eser eşleştirmede kullanılan kimlik türleri ve normalleştirme kuralları.
    # Yeni bir kimlik türü (ör. arXiv) eklemek için identifiers() genişletilir.
    def identifiers(self, meta: dict) -> dict[str, str]:
        """Özetten eşleştirme kimlikleri: {"doi": ..., "pmid": ..., "pmcid": ...}.
        Aynı kimliği taşıyan kayıtlar (kaynak fark etmeksizin) aynı esere bağlanır."""
        ids = {}
        doi = (meta.get("doi") or "").strip().lower()
        doi = re.sub(r"^(https?://(dx\.)?doi\.org/|doi:)", "", doi)
        if doi.startswith("10."):
            ids["doi"] = doi
        pmid = str(meta.get("pmid") or "").strip()
        if pmid.isdigit():
            ids["pmid"] = pmid
        pmcid = str(meta.get("pmcid") or "").strip().upper()
        if pmcid:
            ids["pmcid"] = pmcid if pmcid.startswith("PMC") else f"PMC{pmcid}"
        return ids

    def cap(self, requested: int | None) -> int | None:
        """İstenen kayıt sayısı ile kaynağın sınırından küçük olanı (ikisi de yoksa None: tümü)."""
        limits = [n for n in (requested, self.max_results) if n]
        return min(limits) if limits else None

    # Kaynağın uzun bekletmesi günlük bütçesinin dolması demektir (OpenAlex): iş bildirilen süreden bağımsız "yarım kaldı"
    # (limited) biter, kendiliğinden sürdürülmez ve literatür taraması onu beklemez; bütçe yenilenince Sürdür ile devam eder.
    daily_budget = False

    # Erişime bağlı sayfalama sınırı (ör. Scopus: kurum ağı / Insttoken olmadan en fazla 5.000 kayıt). Sınıra
    # takılan iş "yarım kaldı" (limited) biter; koşul sağlanınca Sürdür kaldığı yerden devam eder.
    offset_cap: int | None = None

    def cap_message(self, total: int) -> str:
        """offset_cap'e takılan işin kullanıcıya gösterilen açıklaması."""
        return f"{self.name}: yalnızca ilk {self.offset_cap} kayıt alınabildi ({total} sonuç)."

    @staticmethod
    def target_of(total: int, cap: int | None) -> int:
        return total if cap is None else min(total, cap)

    def relations(self, item: dict) -> list[dict]:
        """Ham kayıttaki yayın ilişkileri: [{kind, dir, doi?, pmid?}] (bkz. catalog.mark_relations).
        kind: preprint | correction | retraction | concern | version; dir "to": bu kayıt karşı
        tarafın sonraki hali / bildirimi, "from": karşı taraf bu kaydın sonraki hali / bildirimi."""
        return []

    def design_terms(self, item: dict):
        """Çalışma türünü belirlemek için ham terimler: (yayın türleri listesi, MeSH başlıkları listesi) ya da None.
        Yalnızca type_reliable kaynaklarda kullanılır (pubtypes.classify)."""
        return None

    def is_retracted(self, item: dict) -> bool:
        """Kaynak bu yayını geri çekilmiş olarak işaretliyor mu?"""
        return False

    def item_id(self, item: dict) -> str | None:
        """Yinelenen kayıtları ayıklamak için benzersiz kimlik (ör. DOI)."""
        return None

    def check(self, settings: dict) -> str:
        """Ayarlarla kaynağa erişimi dener. Başarılıysa açıklayıcı bir mesaj
        döndürür, değilse SourceError fırlatır."""
        raise SourceError("Bu kaynak için bağlantı testi tanımlı değil.")

    # E-postayla ücretsiz API anahtarı istenebiliyorsa: anahtarın yazılacağı ayar alanı
    key_request_field: str | None = None

    def request_api_key(self, email: str) -> dict:
        """Kaynaktan e-postayla API anahtarı ister. Dönen sözlük: {"message": str,
        "api_key": str | None (hemen verildiyse; ayarlara kaydedilir)}. Hata: SourceError."""
        raise SourceError("Bu kaynak e-postayla anahtar vermiyor.")

    def notices(self, settings: dict) -> list[str]:
        """Kütüphane sayfasında gösterilecek uyarılar (ör. eksik ayar)."""
        return []

    # --- ortak yardımcılar ---
    def clean_options(self, options: dict) -> dict:
        result = {}
        for f in self.search_options:
            value = f.clean(options.get(f.key))
            result[f.key] = f.default if value is None else value
        return result

    def describe(self, settings: dict) -> dict:
        return {
            "id": self.id, "name": self.name, "description": self.description,
            "abbr": self.abbr or self.name[:2].upper(), "tagline": self.tagline,
            "homepage": self.homepage, "max_results": self.max_results,
            "search_options": [f.to_dict() for f in self.search_options],
            "facts": self.facts + ([self.access_note] if self.access_note else []),
            "common_options": list(self.common_options),
            "supports_incremental": self.supports_incremental,
            "searchable": self.searchable,
            "notices": self.notices(settings),
        }
