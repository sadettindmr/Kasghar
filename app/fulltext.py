"""Tam metin deposu: veritabanındaki kayıtların tam metin dosyaları (PDF, XML…).

Dosyalar FULLTEXT_DIR klasöründe (Docker'da "fulltext-data" volume'ü, /fulltext)
şu düzende tutulur:

    records/<kayıt kimliğinin son iki hanesi>/<kayıt kimliği>/<dosya>

Her dosya veritabanındaki fulltexts tablosunda bir satırla kayda bağlanır
(göreli yol, tür, boyut, SHA-256, kaynak, lisans, çıkarılan metin). PDF'ler
yüklenirken metinleri (tam metinde arama için) ve DOI'leri (kayıtla otomatik
eşleştirme için) çıkarılır.
"""

from __future__ import annotations

import hashlib
import io
import os
import re
import shutil
import unicodedata
from pathlib import Path

MAX_TEXT_CHARS = 2_000_000   # veritabanına yazılan en uzun metin
MAX_FILE_BYTES = 100 * 1024 ** 2
_DOI = re.compile(r"\b10\.\d{4,9}/[^\s\"<>]+", re.I)


class FulltextError(Exception):
    pass


def extract_pdf(data: bytes) -> dict:
    """PDF'ten metin, sayfa sayısı ve (ilk sayfalardan veya üst verilerden) DOI."""
    from pypdf import PdfReader
    if not data.startswith(b"%PDF"):
        raise FulltextError("Dosya PDF değil.")
    try:
        reader = PdfReader(io.BytesIO(data))
        pages = []
        for page in reader.pages:
            try:
                pages.append(page.extract_text() or "")
            except Exception:  # bozuk sayfa: diğerlerini okumaya devam et
                pages.append("")
        meta = {k: str(v) for k, v in (reader.metadata or {}).items()}
    except Exception as e:  # bozuk, şifreli veya desteklenmeyen PDF: yalnızca bu dosya atlanır
        raise FulltextError(f"PDF okunamadı: {type(e).__name__}: {e}") from None
    text = re.sub(r"[ \t]+", " ", "\n".join(pages)).strip()
    head = " ".join(meta.values()) + " " + " ".join(pages[:2])
    m = _DOI.search(head)
    doi = m.group(0).rstrip(".,;)]}>").lower() if m else None
    return {"text": text[:MAX_TEXT_CHARS], "pages": len(pages), "doi": doi,
            "title": meta.get("/Title")}


MAX_NAME = 80  # dosya adının uzantısız en fazla uzunluğu
_TR = str.maketrans({"ı": "i", "İ": "I", "ş": "s", "Ş": "S", "ğ": "g", "Ğ": "G", "ç": "c", "Ç": "C",
                     "ö": "o", "Ö": "O", "ü": "u", "Ü": "U", "ß": "ss", "æ": "ae", "ø": "o", "ł": "l"})


def title_filename(title: str | None, ext: str, doi: str | None, record_id: int, taken) -> str:
    """Makale başlığından dosya adı: 'Use_Of_Melatonin_In_Neonatal_Sepsis.pdf' (en fazla MAX_NAME
    karakter, kelime sınırında kesilir). taken(ad) True ise (depoda aynı adda dosya var) sonuna
    _DOI (yoksa _kayıt numarası) eklenir."""
    text = re.sub(r"<[^>]+>", " ", title or "")  # kalmış HTML/JATS etiketleri
    text = unicodedata.normalize("NFKD", text.translate(_TR))
    text = text.encode("ascii", "ignore").decode()
    words = re.findall(r"[A-Za-z0-9]+", text)
    base = ""
    for w in words:
        if len(base) + len(w) + (1 if base else 0) > MAX_NAME:
            break
        base = f"{base}_{w}" if base else w
    base = base or (words[0][:MAX_NAME] if words else "makale")
    name = f"{base}{ext}"
    if taken(name):
        suffix = re.sub(r"[^\w.\-]+", "-", doi).strip("-") if doi else str(record_id)
        name = f"{base}_{suffix}{ext}"
        n = 2
        while taken(name):  # aynı DOI'li ikinci dosya (ör. aynı makalenin PDF'i ve metni)
            name = f"{base}_{suffix}-{n}{ext}"
            n += 1
    return name


def safe_name(name: str) -> str:
    name = unicodedata.normalize("NFKD", os.path.basename(name or "dosya.pdf"))
    name = re.sub(r"[^\w.\-]+", "_", name.encode("ascii", "ignore").decode()).strip("._")
    return (name or "dosya")[:120]

README = """Kasghar tam metin deposu

Bu klasördeki dosyalar Kasghar veritabanındaki kayıtlara bağlıdır.
Düzen: records/<kayıt kimliğinin son iki hanesi>/<kayıt kimliği>/<dosya>
Dosyaları elle taşımayın veya yeniden adlandırmayın; uygulamanın Ayarlar >
Tam metin deposu sekmesini kullanın.
"""


class FulltextStore:
    def __init__(self, root: str | os.PathLike | None):
        self.root = Path(root) if root else None

    @property
    def configured(self) -> bool:
        return self.root is not None

    def record_dir(self, record_id: int) -> Path:
        return self.root / "records" / f"{record_id % 100:02d}" / str(record_id)

    def ensure_layout(self) -> None:
        """Klasör düzenini ve açıklama dosyasını oluşturur (yoksa)."""
        if not self.root:
            return
        (self.root / "records").mkdir(parents=True, exist_ok=True)
        readme = self.root / "README.txt"
        if not readme.exists():
            readme.write_text(README, encoding="utf-8")

    def save(self, record_id: int, filename: str, data: bytes, capacity: int) -> dict:
        """Dosyayı kaydın klasörüne yazar; göreli yol, boyut ve SHA-256 döndürür.
        Depo kapasitesi aşılacaksa FulltextError."""
        if not self.root:
            raise FulltextError("Tam metin deposu yapılandırılmamış.")
        if len(data) > MAX_FILE_BYTES:
            raise FulltextError("Dosya çok büyük (en fazla 100 MB).")
        if self.used_bytes() + len(data) > capacity:
            raise FulltextError("Tam metin deposunun kapasitesi doldu. Ayarlar > Tam metin "
                                "deposu bölümünden kapasiteyi artırabilirsiniz.")
        folder = self.record_dir(record_id)
        folder.mkdir(parents=True, exist_ok=True)
        base = safe_name(filename)
        stem, ext = os.path.splitext(base)
        path, n = folder / base, 2
        while path.exists():
            path, n = folder / f"{stem}-{n}{ext}", n + 1
        path.write_bytes(data)
        return {"path": path.relative_to(self.root).as_posix(), "size_bytes": len(data),
                "sha256": hashlib.sha256(data).hexdigest()}

    def abspath(self, rel: str) -> Path:
        path = (self.root / rel).resolve()
        if self.root.resolve() not in path.parents:
            raise FulltextError("Geçersiz dosya yolu.")
        return path

    def delete(self, rel: str) -> None:
        path = self.abspath(rel)
        path.unlink(missing_ok=True)
        try:
            path.parent.rmdir()  # boşaldıysa kaydın klasörünü de kaldır
        except OSError:
            pass

    def used_bytes(self) -> int:
        """Depodaki tüm dosyaların toplam boyutu (açıklama dosyası dahil)."""
        return sum(p.stat().st_size for p in self.root.rglob("*") if p.is_file())

    def files(self) -> dict[str, int]:
        """records/ altındaki dosyalar: göreli yol -> boyut."""
        out = {}
        base = self.root / "records"
        if base.is_dir():
            for path in base.rglob("*"):
                if path.is_file():
                    out[path.relative_to(self.root).as_posix()] = path.stat().st_size
        return out

    def status(self, capacity: int) -> dict:
        """Depo durumu. capacity: depoya ayrılan alan (bayt); kullanılan ve boş alan
        buna göre hesaplanır. Docker diskinin boş alanı kapasitenin kalanından azsa
        uyarı verilir."""
        if not self.root:
            return {"configured": False, "available": False,
                    "message": "Tam metin deposu yapılandırılmamış (FULLTEXT_DIR tanımlı değil)."}
        exists = self.root.is_dir()
        writable = exists and os.access(self.root, os.W_OK)
        result = {"configured": True, "available": exists and writable, "path": str(self.root),
                  "exists": exists, "writable": writable}
        if exists:
            files = self.files()
            used = self.used_bytes()
            disk_free = shutil.disk_usage(self.root).free
            result.update(files=len(files), bytes=sum(files.values()), capacity=capacity,
                          used=used, free=max(0, capacity - used))
            if disk_free < result["free"]:
                result["disk_warning"] = disk_free  # kapasite, Docker diskindeki boş alandan büyük
        if not result["available"]:
            result["message"] = ("Depo klasörü bulunamadı." if not exists
                                 else "Depo klasörüne yazılamıyor (izinleri kontrol edin).")
        return result

    def orphans(self, linked: dict[str, int]) -> list[str]:
        return sorted(p for p in (self.files() if self.root and self.root.is_dir() else {}) if p not in linked)

    def missing(self, linked: dict[str, int]) -> list[str]:
        on_disk = self.files() if self.root and self.root.is_dir() else {}
        return sorted(p for p in linked if p not in on_disk)

    def audit(self, linked: dict[str, int]) -> dict:
        """Veritabanındaki bağlantılar (göreli yol -> kayıt kimliği) ile diskteki
        dosyaları karşılaştırır."""
        on_disk = self.files() if self.root and self.root.is_dir() else {}
        missing = sorted(p for p in linked if p not in on_disk)
        orphans = sorted(p for p in on_disk if p not in linked)
        return {"linked": len(linked), "on_disk": len(on_disk),
                "missing": len(missing), "orphans": len(orphans),
                "missing_examples": missing[:10], "orphan_examples": orphans[:10]}


fulltext_store = FulltextStore(os.environ.get("FULLTEXT_DIR"))
