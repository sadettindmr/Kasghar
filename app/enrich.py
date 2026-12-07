"""Eksik metadatayı tamamlama: veritabanındaki eserlerin diğer kaynaklardaki karşılıklarını bulur.

Özet, yazarlar, yıl, dergi veya DOI'si eksik olan eserler için, DOI / PMID ile henüz kaydı
olmayan kaynaklarda arama yapılır ve bulunan kayıtlar aynı esere bağlanır (eser kimlik
eşleştirmesiyle). Gösterim ve dışa aktarmada eksik alanlar bu kayıtlardan tamamlanır.

Kaynaklar maliyetine göre (Source.cost: önce ücretsiz, sonra sıkı sınırlı, en son bütçe / kota harcayan)
sırayla denenir ve her adımdan önce eserlerin hâlâ eksik alanı olup olmadığı veritabanından yeniden
hesaplanır: ücretsiz kaynaklar bir eseri tamamladıysa pahalı kaynağa o eser için hiç istek gitmez.
Toplu istekler (hız sınırları ve OpenAlex bütçesi için):
- PubMed:   DOI'lerden ESearch (a[doi] OR b[doi] …), PMID'lerden EFetch (200 / istek)
- Crossref: filter=doi:a,doi:b,… (50 DOI / istek)
- Europe PMC: DOI:"a" OR EXT_ID:pmid … (özetler için; PubMed'de olmayan ön baskı/PMC özetleri dahil)
- DOAJ:     doi:"a" OR doi:"b" … (açık erişim dergi makaleleri: özet, anahtar kelime, ORCID; 50 DOI / istek)
- DataCite: doi:("a" OR "b" …) (Crossref dışı DOI'ler: arXiv, Zenodo, depolar, veri setleri; 50 DOI / istek)
- OpenCitations Meta: doi:a__pmid:b… (50 kimlik / istek; özet vermez)
- CORE:     doi:"a" OR doi:"b" … (yalnızca API anahtarı girildiyse; özet ve tam metin bağlantısı)
- OpenAlex: filter=doi:a|b|… (50 DOI / istek, filtre isteği 0,0001 $; en son)
İş, işlenen eserleri kalıcı olarak kaydeder; kesilirse kaldığı yerden sürer.
"""

from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor
import time

from common import EtaMeter, Progress, SourceError, request_limits
from sources import SOURCES
from sources.crossref import SELECT_FIELDS as CR_FIELDS
from sources.openalex import SELECT_FIELDS as OA_FIELDS
from sources.pubmed import parse_efetch

BATCH = 50
# gruplar paralel işlenir (her grup kaynakları sırayla dener; kaynakların hız sınırı süreçler / iş parçacıkları
# arası ortak RateLimiter ile korunur). Tek sıra: grup başına ~8–10 istek × ~1 sn gecikme → saniyede ~4 eser.
WORKERS = 4
OA_TIMEOUT = 15   # sn: OpenAlex filtreli istek normalde < 1 sn
ENRICH_SOURCES = ["pubmed", "crossref", "europepmc", "doaj", "datacite", "opencitations", "core", "openalex"]
# maliyete göre sıralı (eşit maliyette yukarıdaki sıra)
SOURCES_ORDER = sorted(ENRICH_SOURCES, key=lambda s: SOURCES[s].cost)
LABELS = {s: SOURCES[s].name for s in SOURCES_ORDER}


def usable(settings: dict) -> list[str]:
    """Kullanılabilir kaynaklar (anahtar zorunluysa anahtarı girilmiş), maliyet sırasıyla."""
    return [s for s in SOURCES_ORDER if not SOURCES[s].requires_key or (settings.get(s) or {}).get("api_key")]


class Cancelled(Exception):
    pass


class EnrichJob(Progress):
    """works: [{work_id, title, doi, pmid, sources: [kaynak kimlikleri]}]
    settings: {kaynak: etkin ayarlar}; save(source_id, items) -> eklenen yeni kayıt sayısı."""

    def __init__(self, job_id, works, settings, save, save_state=None, state=None, on_error=None, incomplete=None,
                 on_batch=None, skip=()):
        """incomplete(work_ids) -> hâlâ eksik alanı olan eserler (her kaynaktan önce sorulur; None: hepsi).
        on_batch(work_ids): grup işlendi (bulunsun bulunmasın; ön işlem bekleme süresi buradan başlar).
        skip: sorulmayacak kaynaklar (ör. hafif tamamlamada özet vermeyenler)."""
        state = state or {}
        self.skip = set(skip)
        self.id, self.settings, self.save, self.save_state, self.on_error = job_id, settings, save, save_state, on_error
        self.incomplete, self.on_batch = incomplete, on_batch
        # geçen süre sürdürmeler boyunca birikir (yeniden başlatmada sıfırlanmaz, kapalı kalınan süre sayılmaz)
        self.elapsed_before: float = float(state.get("elapsed") or 0)
        # Kalıcı durum küçük tutulur: eserler work_id sırasıyla işlendiği için yalnızca son işlenen
        # kimlik (cursor) ve sayı saklanır; eski sürümlerin "processed" listesi de okunur
        old = state.get("processed") or []
        self.cursor: int = state.get("cursor") or (max(old) if old else 0)
        self.done_before: int = state.get("done") if state.get("done") is not None else len(old)
        self.processed: set[int] = set()  # bu çalıştırmada işlenenler
        self.works = sorted((w for w in works if w["work_id"] > self.cursor), key=lambda w: w["work_id"])
        self.total = self.done_before + len(self.works)
        self.counts = {**{s: 0 for s in SOURCES_ORDER}, "none": 0, "error": 0, **(state.get("counts") or {})}
        self.errors: list[str] = list(state.get("errors") or [])[-5:]
        self.state, self.current = "running", None
        self.resumed = bool(self.done_before)
        self.started, self.finished = time.monotonic(), None
        self._eta = EtaMeter(self.done_before, self.total)
        self._cancel = threading.Event()
        self._lock = threading.Lock()   # sayaçlar paralel gruplardan güncellenir
        self.timing: dict[str, list] = {}   # kaynak -> [toplam sn, istek grubu sayısı] (yavaş kaynağı bulmak için)

    # Progress arayüzü (http_get_json bekleme ve durum bildirimleri)
    def status(self, text):
        self.current = text or self.current

    def sleep(self, seconds):
        if self._cancel.wait(max(seconds, 0)):
            raise Cancelled()

    def cancel(self):
        self._cancel.set()

    def persist(self):
        if self.save_state:
            try:
                self.save_state(self)
            except Exception as e:
                print(f"Metadata işi durumu kaydedilemedi: {e}", flush=True)

    def _error(self, message, level="warn"):
        self.errors = (self.errors + [message])[-5:]
        if self.on_error:
            try:
                self.on_error(message, level)
            except Exception:
                pass

    def _run_batch(self, batch):
        if self._cancel.is_set():
            raise Cancelled()
        self.current = batch[0].get("title")
        with request_limits(45, 3):   # takılan bir kaynak işi dakikalarca bekletmesin (varsayılan 120 sn × 6 deneme)
            return self._batch(batch)

    def run(self):
        batches = [self.works[i:i + BATCH] for i in range(0, len(self.works), BATCH)]
        ex = ThreadPoolExecutor(max_workers=WORKERS, thread_name_prefix="enrich")
        try:
            # map sonuçları sırayla verir: işlenen eserler ve kalıcı konum (cursor) sırayla ilerler, yeniden
            # başlatmada atlanan grup olmaz
            for batch, found in zip(batches, ex.map(self._run_batch, batches)):
                with self._lock:
                    for w in batch:
                        if w["work_id"] not in found:
                            self.counts["none"] += 1
                        self.processed.add(w["work_id"])
                if self.on_batch:
                    try:
                        self.on_batch([w["work_id"] for w in batch], found)
                    except Exception as e:
                        print(f"Metadata işi: denenen eserler yazılamadı: {e}", flush=True)
                self.persist()
            self.state = "done"
        except Cancelled:
            self.state = "cancelled"
        except Exception as e:
            self.state = "error"
            self._error(f"{type(e).__name__}: {e}", "error")
        finally:
            if self.state != "done":
                self._cancel.set()   # kuyruktaki / süren gruplar hemen dönsün
            ex.shutdown(wait=True, cancel_futures=True)
        self.current = None
        self.finished = time.monotonic()
        self.persist()

    def _batch(self, batch) -> set[int]:
        """Bir grup eser için kaynakları sırayla dener; kayıt eklenen eserlerin kimlikleri."""
        found: set[int] = set()
        by_doi = {w["doi"].lower(): w for w in batch if w.get("doi")}
        by_pmid = {str(w["pmid"]): w for w in batch if w.get("pmid")}

        def mark(source, items, key):
            if not items:
                return
            added = self.save(source, items)
            with self._lock:
                self.counts[source] += added
            for it in items:
                w = key(it)
                if w:
                    found.add(w["work_id"])

        for source in SOURCES_ORDER:
            if self._cancel.is_set():
                raise Cancelled()
            if source in self.skip or (SOURCES[source].requires_key and not self.settings.get(source, {}).get("api_key")):
                continue  # ör. CORE anahtarı girilmemiş
            # önceki (daha ucuz) kaynaklar tamamladıysa bu kaynağa sorulmaz
            still = self.incomplete([w["work_id"] for w in batch]) if self.incomplete else None
            need = [w for w in batch if source not in w["sources"] and (still is None or w["work_id"] in still)]
            if not need:
                continue
            t0 = time.monotonic()
            try:
                if source == "openalex":
                    dois = [w["doi"] for w in need if w.get("doi")]
                    if dois:
                        items = self._openalex(dois)
                        mark(source, items, lambda it: by_doi.get(str(it.get("doi") or "").lower().split("doi.org/")[-1]))
                        for it in items:  # OpenAlex'in verdiği PMID'ler PubMed adımında kullanılır
                            pm = str(((it.get("ids") or {}).get("pmid") or "")).rsplit("/", 1)[-1]
                            w = by_doi.get(str(it.get("doi") or "").lower().split("doi.org/")[-1])
                            if pm and w and not w.get("pmid"):
                                w["pmid"] = pm
                                by_pmid[pm] = w
                elif source == "pubmed":
                    pmids = [str(w["pmid"]) for w in need if w.get("pmid")]
                    pmids += self._pubmed_ids_for_dois([w["doi"] for w in need if w.get("doi") and not w.get("pmid")])
                    if pmids:
                        items = self._pubmed(list(dict.fromkeys(pmids)))
                        mark(source, items, lambda it: by_pmid.get(str(it.get("pmid"))) or by_doi.get(str(it.get("doi") or "").lower()))
                elif source == "crossref":
                    dois = [w["doi"] for w in need if w.get("doi")]
                    if dois:
                        items = self._crossref(dois)
                        mark(source, items, lambda it: by_doi.get(str(it.get("DOI") or "").lower()))
                elif source == "opencitations":
                    ids = [f"doi:{w['doi']}" for w in need if w.get("doi")]
                    ids += [f"pmid:{w['pmid']}" for w in need if w.get("pmid") and not w.get("doi")]
                    if ids:
                        from sources.opencitations import split_ids
                        items = SOURCES["opencitations"].lookup(ids, self.settings.get("opencitations", {}), self)
                        mark(source, items, lambda it: by_doi.get((split_ids(it.get("id")).get("doi") or "").lower())
                             or by_pmid.get(split_ids(it.get("id")).get("pmid") or ""))
                elif source == "core":
                    dois = [w["doi"] for w in need if w.get("doi")]
                    if dois:
                        first = {}  # aynı DOI birden çok depoda olabilir: ilki yeter
                        for it in SOURCES["core"].by_doi(dois, self.settings.get("core", {}), self):
                            first.setdefault(str(it.get("doi") or "").lower(), it)
                        items = [it for d, it in first.items() if d in by_doi]
                        mark(source, items, lambda it: by_doi.get(str(it.get("doi") or "").lower()))
                elif source in ("doaj", "datacite"):
                    dois = [w["doi"] for w in need if w.get("doi")]
                    if dois:
                        src = SOURCES[source]
                        items = src.by_doi(dois, self.settings.get(source, {}), self)
                        key = lambda it, src=src: by_doi.get(str(src.summarize(it).get("doi") or "").lower())
                        mark(source, [it for it in items if key(it)], key)
                elif source == "europepmc":
                    terms = [f'DOI:"{w["doi"]}"' for w in need if w.get("doi")]
                    terms += [f"(EXT_ID:{w['pmid']} AND SRC:MED)" for w in need if w.get("pmid") and not w.get("doi")]
                    if terms:
                        items = self._europepmc(terms)
                        mark(source, items, lambda it: by_doi.get(str(it.get("doi") or "").lower())
                             or by_pmid.get(str(it.get("pmid") or "")))
            except Cancelled:
                raise
            except SourceError as e:
                with self._lock:
                    self.counts["error"] += 1
                self._error(f"{LABELS[source]}: {e}", "error")
            finally:
                with self._lock:
                    t = self.timing.setdefault(source, [0.0, 0])
                    t[0] += time.monotonic() - t0
                    t[1] += 1
        return found

    # --- kaynak istekleri ---
    def _openalex(self, dois):
        """OpenAlex DOI filtresi. Bazı DOI'lerde OpenAlex yanıt vermiyor (gerçek veride 5 DOI'lik istek 75–150 sn):
        kısa zaman aşımı, tek deneme; zaman aşımında grup ikiye bölünür, tek kalan sorunlu DOI atlanır."""
        src = SOURCES["openalex"]
        request = src._requester(None, self.settings.get("openalex", {}), self)

        def ask(part):
            if self._cancel.is_set():
                raise Cancelled()
            try:
                with request_limits(OA_TIMEOUT, 1):
                    data, _ = request({"filter": "doi:" + "|".join(part), "per_page": len(part),
                                       "select": ",".join(OA_FIELDS)})
                return data.get("results") or []
            except SourceError as e:
                if not getattr(e, "timed_out", False):
                    raise
                if len(part) == 1:
                    with self._lock:
                        self.counts["skipped"] = self.counts.get("skipped", 0) + 1
                    return []
                mid = len(part) // 2
                return ask(part[:mid]) + ask(part[mid:])
        return ask(list(dict.fromkeys(dois)))

    def _pubmed_ids_for_dois(self, dois):
        if not dois:
            return []
        _, esearch = SOURCES["pubmed"]._requester(self.settings.get("pubmed", {}), self)
        result, _ = esearch({"term": " OR ".join(f'"{d}"[doi]' for d in dois), "retmax": len(dois)})
        return result.get("idlist") or []

    def _pubmed(self, pmids):
        request, _ = SOURCES["pubmed"]._requester(self.settings.get("pubmed", {}), self)
        items = []
        for i in range(0, len(pmids), 200):
            got, _ = request("efetch.fcgi", {"id": ",".join(pmids[i:i + 200]), "retmode": "xml"}, parse=parse_efetch)
            items += got
        return items

    def _crossref(self, dois):
        _, request = SOURCES["crossref"]._requester(None, self.settings.get("crossref", {}), self)
        msg = request({"filter": ",".join(f"doi:{d}" for d in dois), "rows": len(dois),
                       "select": ",".join(CR_FIELDS)})
        return msg.get("items") or []

    def _europepmc(self, terms):
        request = SOURCES["europepmc"]._requester(None, self)
        data = request({"query": " OR ".join(terms), "resultType": "core", "pageSize": min(1000, len(terms) * 2)})
        return (data.get("resultList") or {}).get("result") or []

    def snapshot(self) -> dict:
        end = self.finished or time.monotonic()
        run_elapsed = end - self.started
        elapsed = self.elapsed_before + run_elapsed
        done = self.done_before + len(self.processed)
        self._eta.observe(done, self.total, end)
        eta = self._eta.eta(done, self.total, end) if self.state == "running" else None
        added = sum(self.counts[s] for s in SOURCES_ORDER)
        return {"id": self.id, "state": self.state, "done": done, "total": self.total, "added": added,
                "counts": self.counts, "labels": LABELS, "errors": self.errors[-5:], "elapsed": elapsed,
                "eta": eta, "current": self.current, "resumed": self.resumed,
                "timing": {k: {"seconds": round(v[0], 1), "calls": v[1]} for k, v in self.timing.items()}}
