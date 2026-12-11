"""Hakkında penceresinin içeriği (GET /api/about).

Yapılacaklar (yalnızca geliştirme): NOTES_FILE ile verilen JSON dosyasından okunur (docs/yapilacaklar.json; compose
bağlar, imaja girmez). Dosya yoksa üst çubuktaki Yapılacaklar düğmesi görünmez.
"""

import json
import os
from pathlib import Path

from version import __version__

ABOUT = {
    "name": "Kasghar",
    "version": __version__,
    "summary": ("Literatür kaynaklarında (Crossref, PubMed, OpenAlex, Europe PMC, Scopus, Semantic Scholar, CORE, "
                "ClinicalTrials.gov, DOAJ) aynı sorguyla arama yapan; sonuçları kendi bilgisayarınızdaki veritabanında "
                "toplayıp süzen, sistematik derleme adımlarını yürüten ve Zotero, Mendeley, EndNote'a aktaran, Docker "
                "üzerinde yerel olarak çalışan bir uygulama."),
    "details": [
        "Veriler yalnızca bu bilgisayarda, Docker volume'lerinde tutulur; giriş (login) yoktur "
        "ve uygulama yalnızca bu bilgisayardan erişilebilir.",
        "Kaynakların kullanım sınırlarına (istek hızı, tek aramada indirilebilecek kayıt sayısı) "
        "otomatik olarak uyulur.",
    ],
    "license_name": "MIT License",
    "license_url": "https://opensource.org/license/mit",
    "copyright": "Copyright © 2026 Sadettin Demir",
    "license": ("Kasghar, MIT Lisansı ile lisanslanmış açık kaynak bir yazılımdır: ticari kullanım dahil herkes kullanabilir, "
                "kopyalayabilir, değiştirebilir ve dağıtabilir. Yazılım hiçbir garanti verilmeden, olduğu gibi sunulur."),
    "license_notice": ("Kopyalarını ya da önemli bölümlerini dağıtırken telif hakkı satırını ve LICENSE dosyasındaki lisans "
                       "metnini birlikte verin."),
    "credits": ("Kasghar, Sadettin Demir tarafından Claude (Anthropic) yapay zekâ asistanının yardımıyla geliştirilmiştir. "
                "Uygulamanın kullandığı açık kaynak bileşenler kendi lisanslarına tabidir."),
    "citation_terms": ("Kasghar'ı ya da onunla elde edilen sonuçları akademik bir çalışmada (makale, tez, bildiri, rapor) "
                       "kullandıysanız lütfen bu pencerenin üstündeki biçimde atıf verin."),
    "citation": ("Demir, S. (2026). Kasghar: literatür arama ve kayıt yönetimi uygulaması (Sürüm "
                 + __version__ + ") [Bilgisayar yazılımı]. https://github.com/sadettindmr/Kasghar"),
    "components": [
        ("FastAPI", "MIT"),
        ("Starlette", "BSD-3-Clause"),
        ("Uvicorn", "BSD-3-Clause"),
        ("Pydantic", "MIT"),
        ("psycopg 3", "LGPL-3.0"),
        ("pypdf", "BSD-3-Clause"),
        ("cryptography", "Apache-2.0 / BSD-3-Clause"),
        ("python-multipart", "Apache-2.0"),
        ("PostgreSQL", "PostgreSQL License"),
        ("langdetect", "Apache-2.0"),
        ("fastText (fasttext-predict)", "MIT"),
        ("fastText lid.176 dil modeli", "CC BY-SA 3.0"),
        ("MillID (millid, MillID-tiny v1.5 dil modeli)", "Apache-2.0"),
        ("Lingua (lingua-language-detector)", "Apache-2.0"),
        ("ONNX Runtime", "MIT"),
        ("NumPy", "BSD-3-Clause"),
        ("Python", "PSF License"),
        ("Debian (imajın tabanı)", "paket lisansları /usr/share/doc altında"),
        ("tini", "MIT"),
    ],
    "data_terms": [
        "Crossref üst verileri herkese açıktır ve büyük ölçüde kısıtlamasız (CC0) kullanılabilir; "
        "özetlerin telif hakları yayıncılarına aittir.",
        "PubMed verileri ABD Ulusal Tıp Kütüphanesi (NLM) tarafından sağlanır; NLM kullanım "
        "koşulları geçerlidir ve özetler yayıncıların telif hakkına tabi olabilir. PMC tam "
        "metinleri her makalenin kendi lisansına göre kullanılabilir.",
        "OpenAlex verileri CC0 ile açıktır; kullanım günlük bütçeyle sınırlıdır (anahtarsız 0,10 $, "
        "ücretsiz anahtarla 1 $). Özetler ve açık erişim tam metinleri kendi lisanslarına tabidir.",
        "Europe PMC verileri EMBL-EBI tarafından sağlanır; kullanım koşulları geçerlidir. Özetler "
        "yayıncıların telif hakkına, açık erişim tam metinleri her makalenin kendi lisansına tabidir.",
        "Scopus verileri Elsevier'in Scopus abonelik ve API koşullarına tabidir; yalnızca kurumun aboneliği "
        "kapsamında, kişisel araştırma amacıyla kullanılabilir ve yeniden dağıtılamaz.",
        "Semantic Scholar verileri Allen Institute for AI'ın API lisans koşullarına tabidir; özetler ve tam "
        "metinler yayıncıların telif hakkına ve kendi lisanslarına tabidir.",
    ],
}


def _notes() -> dict:
    """Geliştirme notları: {"groups": [...], "items": [...]} (NOTES_FILE yoksa boş)."""
    try:
        d = json.loads(Path(os.environ["NOTES_FILE"]).read_text(encoding="utf-8"))
        return {"next_version_groups": d.get("groups") or [], "next_version": d.get("items") or []}
    except (KeyError, OSError, ValueError):
        return {"next_version_groups": [], "next_version": []}


def about() -> dict:
    return {**ABOUT, **_notes()}
