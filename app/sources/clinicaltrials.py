"""ClinicalTrials.gov kaynağı (ABD Ulusal Tıp Kütüphanesi; API v2: https://clinicaltrials.gov/api/v2/studies).

Klinik çalışma kayıtları (girişimsel ve gözlemsel; kayıt, durum, faz, katılımcı sayısı, sonuçlar). Kayıtlar makale
değildir: türü "Klinik çalışma kaydı", yayın yeri ClinicalTrials.gov, kimliği NCT numarasıdır. Kasım 2026'da canlı
denendi: anahtar gerekmez; sepsis için 7.283 kayıt; sayfa başına 1.000 kayıt 0,9 sn.

- Sorgu: query.term (Essie: AND / OR / NOT, "ifade"); yalnızca başlık için query.titles. Yıl: kaydın ilk
  yayımlandığı tarih AREA[StudyFirstPostDate]RANGE[2016-01-01,2016-12-31] (yıl alanı da bu tarihtir).
- Sayfalama pageToken ile (sınır yok); toplam countTotal=true. Devam ederken ilk kayıtlar yalnızca NCT
  numarası istenerek (fields=NCTId) atlanır.
- Hız: belgelenmiş sınır yaklaşık dakikada 50 istek; Kasghar 1,3 sn arayla gönderir.
"""

from __future__ import annotations

import urllib.parse

from bibtex import MONTHS, apply_overrides, bib_escape, clean_text, make_key, render_entry
from common import FRIENDLY, Progress, RateLimiter, http_get_json
from sources.base import Field, SearchQuery, Source
from version import __version__

API_URL = "https://clinicaltrials.gov/api/v2/studies"
PAGE_SIZE = 1000
STATUS = {"RECRUITING": "Hasta alıyor", "NOT_YET_RECRUITING": "Henüz hasta almıyor", "ACTIVE_NOT_RECRUITING": "Sürüyor (hasta alımı bitti)",
          "COMPLETED": "Tamamlandı", "TERMINATED": "Erken sonlandırıldı", "WITHDRAWN": "Geri çekildi", "SUSPENDED": "Askıya alındı",
          "ENROLLING_BY_INVITATION": "Davetle hasta alıyor", "UNKNOWN": "Bilinmiyor"}


def _fatal(code: int, body: str) -> str | None:
    if code == 400:
        return FRIENDLY["query"].format(name="ClinicalTrials.gov")
    return None


class ClinicalTrialsSource(Source):
    cost = 0
    id = "clinicaltrials"
    name = "ClinicalTrials.gov"
    abbr = "CT"
    tagline = "Klinik çalışma kayıtları · NLM"
    description = ("ABD Ulusal Tıp Kütüphanesi'nin klinik çalışma kayıt sistemi: dünya genelinde kaydedilen girişimsel ve "
                   "gözlemsel çalışmalar; durum, faz, katılımcı sayısı, hastalıklar ve girişimler. Kayıtlar makale değil, "
                   "çalışma kaydıdır (sistematik derlemelerde yayımlanmamış / sürmekte olan çalışmaları bulmak için).")
    homepage = "https://clinicaltrials.gov/data-api/api"
    max_results = None
    page_size = PAGE_SIZE
    supports_incremental = False
    credentials_optional = True
    type_terms = {"INTERVENTIONAL": "Klinik çalışma kaydı", "OBSERVATIONAL": "Klinik çalışma kaydı",
                  "EXPANDED_ACCESS": "Klinik çalışma kaydı"}
    type_note = "Tüm kayıtlar \"Klinik çalışma kaydı\" türündedir; çalışma tipi (girişimsel / gözlemsel) ve faz ayrıca saklanır."
    facts = [
        "Kayıt sınırı yok: tüm sonuçlar sayfa başına 1.000 kayıtla alınır. Anahtar gerekmez.",
        "AND / OR / NOT ve \"ifade\" kullanılabilir; aranan alan \"Yalnızca başlık\" ise çalışma başlıklarında, "
        "diğerlerinde tüm kayıt alanlarında (hastalık, girişim, özet, sponsor…) arar.",
        "Yıl aralığı, kaydın ClinicalTrials.gov'da ilk yayımlandığı tarihe göredir.",
        "Gelen veriler: NCT numarası, resmî ve kısa başlık, özet, hastalıklar, anahtar kelimeler, sponsor, durum, faz, "
        "çalışma tipi, katılımcı sayısı, başlangıç ve bitiş tarihleri, kayda bağlı yayınların PMID'leri.",
        "Hız sınırı yaklaşık dakikada 50 istektir; Kasghar istekleri 1,3 sn arayla gönderir.",
    ]
    search_options = [
        Field("field", "Aranan alan", "select", default="all",
              options=[("all", "Tüm alanlar"), ("title", "Yalnızca başlık")]),
        Field("status", "Durum", "select", default="", options=[("", "Tümü")] + [(k, v) for k, v in STATUS.items()]),
    ]

    def _params(self, query: SearchQuery) -> dict:
        o = query.options
        term = query.keywords.strip()
        params = {"titles" if o.get("field") == "title" else "term": term}
        if query.from_year or query.to_year:
            rng = f"AREA[StudyFirstPostDate]RANGE[{query.from_year or 1900}-01-01,{query.to_year or 2100}-12-31]"
            params["term"] = f"({params['term']}) AND {rng}" if "term" in params else rng
        out = {f"query.{k}": v for k, v in params.items()}
        if o.get("status"):
            out["filter.overallStatus"] = o["status"]
        return out

    def _requester(self, query: SearchQuery | None, progress: Progress):
        params = self._params(query) if query else {}
        headers = {"User-Agent": f"Kasghar/{__version__} (Python urllib)", "Accept": "application/json"}
        limiter = RateLimiter(self.id, default_interval=1.3, use_headers=False)

        def request(extra):
            url = f"{API_URL}?{urllib.parse.urlencode({**params, **extra})}"
            return http_get_json(url, headers, limiter, progress, self.name, fatal=_fatal)
        return request

    def count(self, query, settings):
        return int(self._requester(query, Progress())({"pageSize": 1, "countTotal": "true", "fields": "NCTId"}).get("totalCount") or 0)

    def fetch(self, query, settings, progress, start=0):
        request = self._requester(query, progress)
        total = int(request({"pageSize": 1, "countTotal": "true", "fields": "NCTId"}).get("totalCount") or 0)
        target = self.target_of(total, self.cap(query.max_results))
        progress.start(total, target)
        seen, token = 0, None
        while seen < start:  # kaldığı yere: yalnızca NCT numaraları
            progress.status(f"ClinicalTrials.gov: kaldığı yere ilerleniyor ({seen:,} / {start:,})".replace(",", "."))
            extra = {"pageSize": min(PAGE_SIZE, start - seen), "fields": "NCTId"}
            if token:
                extra["pageToken"] = token
            data = request(extra)
            n = len(data.get("studies") or [])
            token = data.get("nextPageToken")
            seen += n
            progress.advance(seen)
            if not n or not token:
                break
            progress.sleep(0)
        progress.status(None)
        while seen < target:
            extra = {"pageSize": min(PAGE_SIZE, target - seen)}
            if token:
                extra["pageToken"] = token
            elif seen:
                break
            data = request(extra)
            items = (data.get("studies") or [])[: target - seen]
            if not items:
                break
            progress.sleep(0)
            for item in items:
                seen += 1
                yield item
            progress.advance(seen)
            token = data.get("nextPageToken")
            if not token:
                break
        progress.finish()

    def multi_options(self, crit, settings):
        opts = {"field": "title" if crit.get("field") == "title" else "all"}
        return opts, set(), {"open_access", "humans", "language", "require_abstract", "min_citations", "types"}

    def query_preview(self, query):
        return " · ".join(f"{k}={v}" for k, v in self._params(query).items())

    def check(self, settings):
        n = self._requester(None, Progress())({"query.term": "sepsis", "pageSize": 1, "countTotal": "true", "fields": "NCTId"}).get("totalCount")
        return f"Bağlantı başarılı. Örnek sorguda (sepsis) {int(n or 0):,} kayıt bulundu.".replace(",", ".")

    def rate_quota(self, settings):
        return [{"label": "Hız sınırı", "value": "yaklaşık dakikada 50 istek",
                 "note": "Kasghar 1,3 sn arayla gönderir; anahtar gerekmez."}]

    # --- kayıt dönüşümleri ---
    @staticmethod
    def _date(struct) -> str | None:
        return (struct or {}).get("date") or None

    def summarize(self, item):
        ps = item.get("protocolSection") or {}
        ident, status = ps.get("identificationModule") or {}, ps.get("statusModule") or {}
        desc, cond = ps.get("descriptionModule") or {}, ps.get("conditionsModule") or {}
        design, spons = ps.get("designModule") or {}, ps.get("sponsorCollaboratorsModule") or {}
        refs = (ps.get("referencesModule") or {}).get("references") or []
        nct = ident.get("nctId")
        first = self._date(status.get("studyFirstPostDateStruct")) or self._date(status.get("startDateStruct"))
        year = int(first[:4]) if first and first[:4].isdigit() else None
        sponsor = clean_text(((spons.get("leadSponsor") or {}).get("name")) or "") or None
        officials = [clean_text(o.get("name") or "") for o in (ps.get("contactsLocationsModule") or {}).get("overallOfficials") or []]
        officials = [o for o in officials if o]
        creators = [{"family": None, "given": None, "name": n} for n in (officials or ([sponsor] if sponsor else []))]
        abstract = "\n".join(x for x in (clean_text(desc.get("briefSummary") or ""), clean_text(desc.get("detailedDescription") or "")) if x)
        phases = [p.replace("PHASE", "Faz ").replace("EARLY_Faz 1", "Erken faz 1").replace("NA", "Uygulanamaz") for p in design.get("phases") or []]
        return {
            "title": clean_text(ident.get("officialTitle") or ident.get("briefTitle") or "") or None,
            "authors": [c["name"] for c in creators], "creators": creators, "year": year, "published": first,
            "container": "ClinicalTrials.gov", "entry_type": "misc", "type_label": "Klinik çalışma kaydı",
            "source_type": design.get("studyType"), "csl_type": "report", "language": "en", "doi": None,
            "url": f"https://clinicaltrials.gov/study/{nct}" if nct else None, "publisher": sponsor,
            "volume": None, "issue": None, "pages": None, "issn": [], "isbn": [],
            "subjects": list(dict.fromkeys((cond.get("conditions") or []) + (cond.get("keywords") or []))),
            "abstract": abstract or None, "cited_by": None, "pmid": None, "pmcid": None,
            "nct": nct, "brief_title": clean_text(ident.get("briefTitle") or "") or None,
            "trial_status": STATUS.get(status.get("overallStatus"), status.get("overallStatus")),
            "trial_phase": ", ".join(phases) or None, "study_type": design.get("studyType"),
            "enrollment": (design.get("enrollmentInfo") or {}).get("count"),
            "start_date": self._date(status.get("startDateStruct")),
            "completion_date": self._date(status.get("completionDateStruct")),
            "has_results": bool(item.get("hasResults")),
            "references_pmid": [r["pmid"] for r in refs if r.get("pmid")],
        }

    def identifiers(self, meta):
        return {"nct": meta["nct"]} if meta.get("nct") else {}

    def item_id(self, item):
        return ((item.get("protocolSection") or {}).get("identificationModule") or {}).get("nctId")

    def to_bibtex(self, item, used_keys, overrides=None):
        m = self.summarize(item)
        fields: list[tuple[str, str]] = []

        def add(name, value, escape=True):
            if value not in (None, "", []):
                fields.append((name, bib_escape(str(value)) if escape else str(value)))
        if m["authors"]:
            fields.append(("author", " and ".join("{" + bib_escape(a) + "}" for a in m["authors"])))
        add("title", m["title"])
        add("howpublished", "ClinicalTrials.gov")
        add("year", m["year"])
        date = (m["published"] or "").split("-")
        if len(date) > 1 and date[1].isdigit() and 1 <= int(date[1]) <= 12:
            fields.append(("month", MONTHS[int(date[1]) - 1]))
        add("number", m["nct"])
        add("organization", m["publisher"])
        add("note", " · ".join(x for x in (m["nct"] and f"ClinicalTrials.gov ID {m['nct']}", m["trial_status"], m["trial_phase"]) if x))
        add("url", m["url"], escape=False)
        add("keywords", ", ".join(m["subjects"]))
        add("abstract", m["abstract"])
        key = make_key(m["nct"] or "trial", m["year"], m["title"], used_keys)
        return render_entry("misc", key, apply_overrides(fields, overrides))
