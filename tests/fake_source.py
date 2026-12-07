"""Testler için ağsız arama kaynağı.

Kayıtlar FakeSource.items listesinden gelir (içe aktarma biçimi: title, authors [{family, given}], year,
doi, pmid, type (CSL), language, abstract, container…). fail_after verilirse ilk çalıştırmada o kadar
kayıt verdikten sonra geçici hata (SourceError) fırlatır; sürdürmede (start > 0) hata vermez.
"""

from __future__ import annotations

from common import SourceError
from sources.imported import ImportedSource


class FakeSource(ImportedSource):
    id = "fake"
    name = "Sahte kaynak"
    abbr = "FK"
    searchable = True
    common_options = ("max_results", "filename")
    page_size = 10
    items: list[dict] = []
    fail_after: int | None = None
    fail_message = "Sahte kaynak: geçici hata (HTTP 429)"
    delay = 0.0                           # kayıt başına bekleme (süren iş testleri için)
    native: set[str] = {"language"}       # literatür taramasında kaynakta uygulandığı varsayılan ölçütler
    unsupported: set[str] = {"open_access", "humans"}

    def reset(self, items, fail_after=None, fail_message=None, delay=0.0):
        cls = type(self)
        cls.items, cls.fail_after, cls.delay = list(items), fail_after, delay
        cls.fail_message = fail_message or "Sahte kaynak: geçici hata (HTTP 429)"

    def count(self, query, settings):
        return len(self.items)

    def fetch(self, query, settings, progress, start=0):
        total = len(self.items)
        target = self.target_of(total, self.cap(query.max_results))
        progress.start(total, target)
        for i, item in enumerate(self.items[:target]):
            if i < start:
                continue
            if self.fail_after is not None and start == 0 and i >= self.fail_after:
                raise SourceError(self.fail_message)
            progress.sleep(self.delay)
            yield item
            progress.advance(i + 1)
        progress.finish()

    def multi_options(self, crit, settings):
        return {}, {k for k in self.native if crit.get(k)}, set(self.unsupported)

    def check(self, settings):
        return "Bağlantı başarılı (sahte)."


def article(n: int, **kw) -> dict:
    """Örnek dergi makalesi: n'ye göre farklı başlık ve DOI."""
    base = {"title": f"Distinct study number {n} about sepsis biomarkers in adults",
            "authors": [{"family": f"Author{n}", "given": "A"}], "year": 2020, "doi": f"10.9999/fake.{n}",
            "type": "article-journal", "language": "en", "container": "Journal of Tests",
            "abstract": f"Abstract of study {n}."}
    base.update(kw)
    return base
