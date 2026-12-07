"""Docker dışındaki bir klasöre doğrudan kaydetme.

docker-compose.yml bilgisayardaki bir klasörü (varsayılan: proje klasöründeki
exports/, EXPORT_DIR ile değiştirilebilir) konteynerde EXPORT_DIR_CONTAINER'a
(/exports) bağlar. Ayarlar > Genel > "İndirilen dosyalar nereye kaydedilsin"
seçeneğine göre .bib indirmeleri ve dışa aktarılan dosyalar tarayıcı yerine (veya
tarayıcıyla birlikte) bu klasöre yazılır.
"""

from __future__ import annotations

import os
import re
from pathlib import Path

SAVE_TARGETS = ("browser", "folder", "both")


class ExportDir:
    def __init__(self, root: str | None, host_path: str | None):
        self.root = Path(root) if root else None
        self.host_path = host_path or root

    def status(self, mode: str) -> dict:
        ok = bool(self.root and self.root.is_dir() and os.access(self.root, os.W_OK))
        return {"mode": mode if mode in SAVE_TARGETS else "browser", "available": ok,
                "host_path": self.host_path if self.root else None}

    def save(self, filename: str, data: bytes) -> str:
        """Dosyayı klasöre yazar (aynı adda dosya varsa -2, -3… eki); bilgisayardaki yolu döndürür."""
        if not (self.root and self.root.is_dir()):
            raise OSError("Kayıt klasörü bağlı değil (kurulum komutuna -v klasör:/exports ekleyin).")
        name = re.sub(r'[\\/:*?"<>|\x00-\x1f]+', "_", os.path.basename(filename)).strip(" .") or "kasghar"
        stem, ext = os.path.splitext(name)
        path, n = self.root / name, 2
        while path.exists():
            path, n = self.root / f"{stem}-{n}{ext}", n + 1
        tmp = path.with_name(path.name + ".part")
        tmp.write_bytes(data)
        os.replace(tmp, path)
        return f"{self.host_path.rstrip('/')}/{path.name}" if self.host_path else str(path)


    def save_file(self, filename: str, src) -> str:
        """Diskteki büyük bir dosyayı (yedek) belleğe almadan klasöre kopyalar."""
        import shutil
        if not (self.root and self.root.is_dir()):
            raise OSError("Kayıt klasörü bağlı değil (kurulum komutuna -v klasör:/exports ekleyin).")
        name = re.sub(r'[\\/:*?"<>|\x00-\x1f]+', "_", os.path.basename(filename)).strip(" .") or "kasghar"
        stem, ext = os.path.splitext(name)
        path, n = self.root / name, 2
        while path.exists():
            path, n = self.root / f"{stem}-{n}{ext}", n + 1
        shutil.copyfile(src, path)
        return f"{self.host_path.rstrip('/')}/{path.name}" if self.host_path else str(path)


export_dir = ExportDir(os.environ.get("EXPORT_DIR_CONTAINER"), os.environ.get("EXPORT_DIR_HOST"))
