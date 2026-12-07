"""DOAJ kaynağı (Directory of Open Access Journals; API: https://doaj.org/api/search/articles/{sorgu}).

Hakemli açık erişim dergilerindeki makaleler (tümü açık erişim). Anahtar gerekmez. Kasım 2026'da canlı denendi:
sepsis için 39.186 makale; sayfa boyutu en fazla 50; bir sorguda yalnızca ilk 1.000 sonuca erişilir
("You cannot access results beyond 1000 records via this API").

- Sorgu: Elasticsearch sorgu dizgesi (AND / OR / NOT, "ifade", alan: bibjson.title, bibjson.abstract,
  bibjson.keywords); joker (alan:*) kabul edilmez. Yıl: bibjson.year:[2016 TO 2018].
- 1.000 sınırı: sonuç daha fazlaysa sorgu, DOAJ'a eklenme tarihine göre (created_date:[a TO b}, üst sınır açık)
  ikiye bölünerek her parça 1.000'in altına inene kadar dilimlenir (dilimler çakışmaz, birlikte tüm sonucu
  kapsar; 2021'de ayı olmayan 1.276 kayıt gibi yıl / ayla bölünemeyen kümeler de böyle alınır). Dilim içi
  sıra created_date:asc (sayfalama tutarlı). Devam durumu dilim başına alınan sayı (Progress.track_state).
- Hız: belgelenmiş sınır yok; Kasghar saniyede en fazla 2 istek gönderir.
- Veri tamamlama: DOI ile (doi:"…"; 50 DOI / istek) özet, anahtar kelime, dergi, ORCID ve açık erişim bağlantısı.
"""

from __future__ import annotations

import copy
import datetime
import urllib.parse
from concurrent.futures import ThreadPoolExecutor

from bibtex import MONTHS, apply_overrides, bib_escape, clean_text, make_key, render_entry
from common import FRIENDLY, Progress, RateLimiter, http_get_json
from sources.base import SearchQuery, Source
from sources.openalex import split_name
from version import __version__

API_URL = "https://doaj.org/api/search/articles/"
PAGE_SIZE = 50
WINDOW = 1000                    # bir sorguda erişilebilen en fazla sonuç
FIRST = datetime.datetime(2000, 1, 1, tzinfo=datetime.timezone.utc)
MIN_SPAN = datetime.timedelta(hours=1)  # daha küçük aralık bölünmez (aynı anda eklenmiş 1.000+ kayıt: ilk 1.000)


def _fatal(code: int, body: str) -> str | None:
    if code == 400 and "beyond 1000" not in body:
        return FRIENDLY["query"].format(name="DOAJ")
    return None


def _iso(d: datetime.datetime) -> str:
    return d.strftime("%Y-%m-%dT%H:%M:%SZ")


class DOAJSource(Source):
    cost = 0
    id = "doaj"
    name = "DOAJ"
    abbr = "DJ"
    tagline = "Açık erişim dergileri · hakemli"
    description = ("Directory of Open Access Journals: hakemli açık erişim dergilerinin dizini ve makaleleri. Tüm kayıtlar "
                   "açık erişimdir; özet, anahtar kelimeler, yazarların ORCID'leri ve tam metin bağlantısı gelir.")
    homepage = "https://doaj.org/api/docs"
    max_results = None
    page_size = PAGE_SIZE
    supports_incremental = False
    credentials_optional = True
    type_terms = {"(tüm kayıtlar)": "Dergi makalesi"}
    type_note = "DOAJ yalnızca dergi makalelerini dizinler."
    facts = [
        "Kayıt sınırı yok: DOAJ bir sorguda yalnızca ilk 1.000 sonucu verir; sonuç daha fazlaysa Kasghar aramayı "
        "DOAJ'a eklenme tarihine göre 1.000'lik dilimlere bölüp tamamını indirir. Anahtar gerekmez.",
        "Başlık ve özette (ya da yalnızca başlıkta, tüm alanlarda) arar; AND / OR / NOT ve \"ifade\" kullanılabilir.",
        "Tüm kayıtlar açık erişimdir. Gelen veriler: başlık, özet, yazarlar (ORCID ve kurum), dergi, ISSN, yayıncı, yıl, "
        "cilt / sayı / sayfa, DOI, anahtar kelimeler, konu, dil, tam metin bağlantısı.",
        "Sayfa başına 50 kayıt; Kasghar saniyede en fazla 2 istek gönderir.",
    ]

    def build_query(self, query: SearchQuery) -> str:
        kw = query.keywords.strip()
        field = query.options.get("field") or "title_abstract"
        q = {"title": f"bibjson.title:({kw})", "title_abstract": f"(bibjson.title:({kw}) OR bibjson.abstract:({kw}))"}.get(field, f"({kw})")
        if query.from_year or query.to_year:
            q += f" AND bibjson.year:[{query.from_year or 1000} TO {query.to_year or 3000}]"
        return q

    def _requester(self, progress: Progress):
        headers = {"User-Agent": f"Kasghar/{__version__} (Python urllib)", "Accept": "application/json"}
        limiter = RateLimiter(self.id, default_interval=0.5, use_headers=False, hold=False)

        def request(q: str, page: int = 1, size: int = PAGE_SIZE):
            url = API_URL + urllib.parse.quote(q, safe="") + "?" + urllib.parse.urlencode(
                {"page": page, "pageSize": size, "sort": "created_date:asc"})
            return http_get_json(url, headers, limiter, progress, self.name, fatal=_fatal)
        return request

    def count(self, query, settings):
        return int(self._requester(Progress())(self.build_query(query), 1, 1).get("total") or 0)

    def _slices(self, request, base: str, total: int, progress) -> list[dict]:
        """created_date aralıklarıyla 1.000'in altına inen çakışmasız dilimler (sayımlar 3 bağlantıyla paralel)."""
        if total <= WINDOW:
            return [{"q": base, "n": total, "got": 0}]
        end = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(days=1)
        rng = lambda a, b: f"({base}) AND created_date:[{_iso(a)} TO {_iso(b)}}}"
        count = lambda x: int(request(rng(x[0], x[1]), 1, 1).get("total") or 0)
        pending, done = [(FIRST, end, total)], []
        with ThreadPoolExecutor(max_workers=3) as pool:
            while pending:
                split = [x for x in pending if x[2] > WINDOW and x[1] - x[0] > MIN_SPAN]
                done += [x for x in pending if not (x[2] > WINDOW and x[1] - x[0] > MIN_SPAN)]
                progress.status(f"DOAJ: arama 1.000'lik dilimlere bölünüyor ({len(done)} dilim)…")
                mids = [(a, a + (b - a) / 2) for a, b, _ in split]
                counts = list(pool.map(count, mids))
                pending = []
                for (a, b, n), (_, m), c in zip(split, mids, counts):
                    pending += [(a, m, c), (m, b, n - c)]
        out = []
        for a, b, n in sorted(x for x in done if x[2] > 0):  # komşu küçük dilimler birleştirilir
            if out and out[-1][2] + n <= WINDOW:
                out[-1] = (out[-1][0], b, out[-1][2] + n)
            else:
                out.append((a, b, n))
        progress.status(None)
        return [{"q": rng(a, b), "n": n, "got": 0} for a, b, n in out]

    def fetch(self, query, settings, progress, start=0):
        request = self._requester(progress)
        base = self.build_query(query)
        total = int(request(base, 1, 1).get("total") or 0)
        target = self.target_of(total, self.cap(query.max_results))
        saved = progress.resume_state() or {}
        slices = saved.get("slices") or self._slices(request, base, total if target == total else min(target, WINDOW), progress)
        state = {"slices": slices}
        progress.track_state(lambda: copy.deepcopy(state))
        seen = sum(x["got"] for x in slices)
        progress.start(total, target)
        progress.advance(seen)
        for sl in slices:
            while sl["got"] < min(sl["n"], WINDOW) and seen < target:
                page, drop = sl["got"] // PAGE_SIZE + 1, sl["got"] % PAGE_SIZE
                if page * PAGE_SIZE > WINDOW + PAGE_SIZE - 1:
                    break
                data = request(sl["q"], page)
                items = (data.get("results") or [])[drop:]
                if not items:
                    sl["got"] = sl["n"]  # dilim beklenenden küçük (sonradan değişmiş): sonraki dilime geç
                    break
                progress.sleep(0)  # iptal noktası
                for item in items:
                    if sl["got"] >= WINDOW or seen >= target:
                        break
                    sl["got"] += 1
                    seen += 1
                    yield item
                progress.advance(seen)
        progress.finish()

    def by_doi(self, dois: list[str], settings: dict, progress: Progress) -> list[dict]:
        """Veri tamamlama: DOI'lere karşılık gelen DOAJ makaleleri (50 DOI / istek)."""
        request, out = self._requester(progress), []
        for i in range(0, len(dois), PAGE_SIZE):
            part = dois[i:i + PAGE_SIZE]
            q = " OR ".join(f'doi:"{d}"' for d in part)
            out += request(q, 1, PAGE_SIZE).get("results") or []
        return out

    def multi_options(self, crit, settings):
        return {"field": crit.get("field") or "title_abstract"}, set(), {"humans", "min_citations", "types"}

    def query_preview(self, query):
        return self.build_query(query)

    def check(self, settings):
        n = self._requester(Progress())("bibjson.title:sepsis AND bibjson.year:2016", 1, 1).get("total")
        return f"Bağlantı başarılı. Örnek sorguda (sepsis, başlık, 2016) {int(n or 0):,} kayıt.".replace(",", ".")

    def rate_quota(self, settings):
        return [{"label": "Hız sınırı", "value": "belgelenmiş sınır yok",
                 "note": "Kasghar saniyede en fazla 2 istek gönderir; bir sorguda ilk 1.000 sonuç (dilimlenerek aşılır)."}]

    # --- kayıt dönüşümleri ---
    def summarize(self, item):
        b = item.get("bibjson") or {}
        j = b.get("journal") or {}
        creators, authors, orcids = [], [], []
        for a in b.get("author") or []:
            name = clean_text(a.get("name") or "")
            if not name:
                continue
            authors.append(name)
            given, family = split_name(name)
            creators.append({"family": family, "given": given, "name": None})
            if a.get("orcid_id"):
                orcids.append({"name": name, "orcid": str(a["orcid_id"]).rsplit("/", 1)[-1]})
        ids = {x.get("type"): x.get("id") for x in b.get("identifier") or [] if x.get("type")}
        doi = (ids.get("doi") or "").lower().replace("https://doi.org/", "") or None
        year = int(b["year"]) if str(b.get("year") or "").isdigit() else None
        month = int(b["month"]) if str(b.get("month") or "").isdigit() and 1 <= int(b["month"]) <= 12 else None
        pages = "-".join(x for x in (b.get("start_page"), b.get("end_page")) if x) or None
        link = next((x.get("url") for x in b.get("link") or [] if x.get("type") == "fulltext"), None)
        langs = [l.lower() for l in j.get("language") or [] if l]
        return {
            "title": clean_text(b.get("title") or "") or None, "authors": authors, "creators": creators,
            "year": year, "published": f"{year}-{month:02d}" if year and month else (str(year) if year else None),
            "container": clean_text(j.get("title") or "") or None, "entry_type": "article", "type_label": "Dergi makalesi",
            "csl_type": "article-journal", "language": langs[0] if len(langs) == 1 else None, "doi": doi,
            "url": f"https://doi.org/{doi}" if doi else link, "publisher": clean_text(j.get("publisher") or "") or None,
            "volume": j.get("volume") or None, "issue": j.get("number") or None, "pages": pages,
            "issn": [x for x in (ids.get("pissn"), ids.get("eissn")) if x] or list(j.get("issns") or []), "isbn": [],
            "subjects": list(dict.fromkeys([clean_text(k) for k in b.get("keywords") or [] if k]
                                           + [s.get("term") for s in b.get("subject") or [] if s.get("term")])),
            "abstract": clean_text(b.get("abstract") or "") or None, "cited_by": None, "pmid": None, "pmcid": None,
            "oa_url": link, "is_oa": True, "orcids": orcids, "doaj": item.get("id"),
        }

    def item_id(self, item):
        return item.get("id")

    def to_bibtex(self, item, used_keys, overrides=None):
        m = self.summarize(item)
        fields: list[tuple[str, str]] = []

        def add(name, value, escape=True):
            if value not in (None, "", []):
                fields.append((name, bib_escape(str(value)) if escape else str(value)))
        names = [bib_escape(f"{c['family']}, {c['given']}" if c.get("given") else c["family"]) for c in m["creators"]]
        fields.append(("author", " and ".join(names)))
        add("title", m["title"])
        add("journal", m["container"])
        add("year", m["year"])
        if m["published"] and len(m["published"]) == 7:
            fields.append(("month", MONTHS[int(m["published"][5:]) - 1]))
        add("volume", m["volume"])
        add("number", m["issue"])
        if m["pages"]:
            add("pages", m["pages"].replace("-", "--", 1))
        add("publisher", m["publisher"])
        add("issn", ", ".join(m["issn"]))
        add("doi", m["doi"], escape=False)
        add("url", m["url"], escape=False)
        add("keywords", ", ".join(m["subjects"]))
        add("abstract", m["abstract"])
        first = m["creators"][0] if m["creators"] else {}
        key = make_key(first.get("family"), m["year"], m["title"], used_keys)
        return render_entry("article", key, apply_overrides(fields, overrides))
