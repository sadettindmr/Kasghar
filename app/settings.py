"""
Kaynak ayarlarının (API anahtarı, e-posta vb.) kalıcı olarak saklanması.

Ayarlar DATA_DIR/settings.json dosyasında, yalnızca sahibinin okuyabileceği
izinlerle tutulur. "secret" türündeki değerler arayüze hiçbir zaman geri
gönderilmez; arayüz yalnızca kayıtlı olup olmadığını görür.
"""

from __future__ import annotations

import json
import os
import threading
from dataclasses import dataclass, field
from pathlib import Path

from sources import SOURCES, Field


@dataclass
class SettingsSection:
    """Kaynağa bağlı olmayan bir ayar grubu (ör. Genel). Kaynaklar da aynı
    arayüze (id, name, description, homepage, settings_fields) sahiptir."""

    id: str
    name: str
    description: str
    settings_fields: list[Field] = field(default_factory=list)
    homepage: str = ""
    kind: str = "general"


GENERAL = SettingsSection(
    "general", "Genel", "Tüm kaynaklar için ortak ayarlar.",
    [
        Field("contact_email", "İletişim e-postası", "email", placeholder="ad@ornek.edu",
              help="Bir kaynağın kendi e-posta ayarı boşsa bu adres kullanılır (Crossref "
                   "'polite pool', NCBI iletişim adresi). Yalnızca ilgili kaynağın API'sine "
                   "gönderilir."),
        Field("save_target", "İndirilen dosyalar nereye kaydedilsin", "select", default="browser",
              help="Klasör: bilgisayarınızda /exports olarak bağlanan kayıt klasörü. .bib indirmeleri ve Araçlar > "
                   "Dışa aktar'daki dosyalar bu seçime göre kaydedilir.",
              options=[("browser", "Tarayıcı ile indir"), ("folder", "Kayıt klasörüne kaydet"),
                       ("both", "Hem klasöre kaydet hem tarayıcıyla indir")]),
        Field("default_source", "Varsayılan arama kaynağı", "select", default="",
              help="Kütüphane sayfası açıldığında seçili gelen kaynak. Tarayıcı son seçtiğiniz "
                   "kaynağı hatırlıyorsa o kullanılır.",
              options=[("", "İlk kaynak")] + [(s.id, s.name) for s in SOURCES.values() if s.searchable]),
    ])

PERFORMANCE = SettingsSection(
    "performance", "Performans",
    "Ağır işlerde (mükerrer kayıt taraması, literatür taramasındaki eleme) kullanılacak paralellik ve bellek. "
    "Değişiklikler kaydedilince hemen uygulanır; uygulamayı yeniden başlatmak gerekmez. PostgreSQL'in sunucu "
    "düzeyindeki ayarları (paylaşılan bellek, toplam paralel işçi) aşağıda bilgi olarak gösterilir ve "
    "konteynerin PG_* ortam değişkenleriyle değişir.",
    [Field("dup_workers", "Mükerrer taramada paralel bağlantı", "number",
           help="Kayıtlar parçalara bölünüp bu kadar veritabanı bağlantısıyla aynı anda taranır. Boş: çekirdek "
                "sayısı − 2 (en az 2, en fazla 6). Çekirdek sayısından fazlası hızlandırmaz."),
     Field("work_mem", "Ağır sorgularda sorgu belleği", "select", default="",
           help="Sıralama ve birleştirme işlemlerinin diske taşmadan bellekte yapılabileceği alan (bağlantı "
                "başına). Paralel bağlantı sayısıyla çarpılarak kullanılabileceğini unutmayın.",
           options=[("", "Sunucu ayarı"), ("16MB", "16 MB"), ("32MB", "32 MB"), ("64MB", "64 MB"),
                    ("128MB", "128 MB"), ("256MB", "256 MB")]),
     Field("parallel", "Sorgu başına paralel işçi", "select", default="",
           help="Tek bir ağır sorgunun kaç çekirdeğe yayılabileceği. 0: paralel sorgu kapalı.",
           options=[("", "Sunucu ayarı"), ("0", "0 (kapalı)"), ("2", "2"), ("4", "4"), ("6", "6"), ("8", "8")])],
    kind="performance")

FULLTEXT_CAPACITY_GB = 10  # varsayılan depo kapasitesi

FULLTEXT = SettingsSection(
    "fulltext", "Tam metin deposu",
    "Docker volume'lerinin kendi boyut sınırı yoktur (Docker'ın diskini paylaşırlar). Tam metin "
    "deposu için ayrılan alan bu kapasiteyle belirlenir; dolduğunda yeni dosya eklenmez. Açık erişim "
    "tam metinleri önce ücretsiz kaynaklarda aranır: PMC, Europe PMC, kayıtlı OpenAlex bağlantıları (istek "
    "gerektirmez), Unpaywall, CORE ve Semantic Scholar; OpenAlex sorgusu (bütçe harcar) en sona kalır. "
    "Kullanılacak kaynakları aşağıdan seçebilirsiniz (PMC her zaman açık).",
    [Field("capacity_gb", "Depo kapasitesi (GB)", "number", placeholder=str(FULLTEXT_CAPACITY_GB),
           help=f"Tam metinler için ayrılan alan. Boş bırakılırsa {FULLTEXT_CAPACITY_GB} GB."),
     # Açık erişim tam metin sağlayıcıları (fulltext_fetch.py); sıra sabittir
     Field("use_europepmc", "Europe PMC", "select", default="on",
           help="PMCID'si olmayan kayıtların PMC karşılığını DOI ile bulur ve açık erişim tam metnini indirir.",
           options=[("on", "Açık"), ("off", "Kapalı")]),
     Field("use_openalex", "OpenAlex açık erişim PDF'leri", "select", default="on",
           help="OpenAlex'in bildirdiği yayıncı/depo PDF bağlantıları. OpenAlex kaydı olmayan eserlerde DOI "
                "ile sorgulanır (OpenAlex bütçesinden filtre isteği, 0,0001 $).",
           options=[("on", "Açık"), ("off", "Kapalı")]),
     Field("use_core", "CORE", "select", default="on",
           help="Kurumsal depolardaki tam metinler (PDF veya düz metin). Yalnızca Admin > Ayarlar > Kaynaklar > "
                "CORE'a API anahtarı girildiyse kullanılır.",
           options=[("on", "Açık"), ("off", "Kapalı")]),
     Field("unpaywall_email", "Unpaywall e-postası", "email", placeholder="ad@ornek.edu",
           help="Unpaywall her istekte bir e-posta adresi ister; girerseniz bu adres yalnızca Unpaywall'a "
                "gönderilir ve açık erişim PDF'leri Unpaywall ile de aranır. Boş bırakılırsa Unpaywall kullanılmaz."),
     Field("use_semanticscholar", "Semantic Scholar", "select", default="off",
           help="Son çare olarak Semantic Scholar'ın açık erişim PDF bağlantısı. Anahtarsız kullanımda sık "
                "sık 'çok fazla istek' hatası verir.",
           options=[("off", "Kapalı"), ("on", "Açık")]),
     Field("semanticscholar_key", "Semantic Scholar API anahtarı", "secret",
           help="İsteğe bağlı; hız sınırını yükseltir.")],
    kind="fulltext")


class SettingsStore:
    def __init__(self, path: Path):
        self.path = path
        self._lock = threading.Lock()

    def _load(self) -> dict:
        try:
            return json.loads(self.path.read_text(encoding="utf-8"))
        except (FileNotFoundError, ValueError):
            return {}

    def _save(self, data: dict) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False, indent=2)
        os.replace(tmp, self.path)

    def get(self, source_id: str) -> dict:
        with self._lock:
            return dict(self._load().get(source_id, {}))

    def put(self, key: str, value: dict) -> None:
        """Bir bölümü olduğu gibi yazar (alan listesi olmayan ayarlar: ör. yapay zekâ sağlayıcıları)."""
        with self._lock:
            data = self._load()
            data[key] = value
            self._save(data)

    def effective(self, source, values: dict | None = None) -> dict:
        """Kaynağın kullanacağı ayarlar: kendi e-posta alanı boşsa Genel'deki
        iletişim e-postası devreye girer."""
        settings = dict(self.get(source.id) if values is None else values)
        contact = self.get(GENERAL.id).get("contact_email")
        for f in source.settings_fields:
            if f.type == "email" and not settings.get(f.key) and contact:
                settings[f.key] = contact
        return settings

    def merged(self, source, values: dict) -> dict:
        """Kaydedilmiş ayarların üzerine gelen değerleri uygular (kaydetmeden).

        values içinde olmayan alanlar korunur; boş değer ("" / None) alanı siler.
        Arayüz, gizli alanları yalnızca kullanıcı değiştirdiğinde gönderir.
        """
        current = self.get(source.id)
        for f in source.settings_fields:
            if f.key not in values:
                continue
            value = f.clean(values[f.key])
            if value is None:
                current.pop(f.key, None)
            else:
                current[f.key] = value
        return current

    def update(self, source, values: dict) -> dict:
        new = self.merged(source, values)
        with self._lock:
            data = self._load()
            data[source.id] = new
            self._save(data)
        return new

    @staticmethod
    def public_view(source, settings: dict) -> dict:
        fields = []
        for f in source.settings_fields:
            value = settings.get(f.key)
            secret = f.type == "secret"
            fields.append({**f.to_dict(),
                           "value": None if secret else value,
                           "is_set": value not in (None, ""),
                           # gizli değerin yalnızca son 4 karakteri (hangisinin kayıtlı olduğunu tanımak için)
                           "hint": value[-4:] if secret and isinstance(value, str) and len(value) >= 12 else None})
        return {"id": source.id, "name": source.name, "kind": getattr(source, "kind", "source"),
                "description": source.description, "homepage": source.homepage,
                "fields": fields, "key_request": bool(getattr(source, "key_request_field", None))}
