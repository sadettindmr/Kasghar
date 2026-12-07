"""Açık erişim tam metinlerini otomatik indirme: birden fazla sağlayıcı, kesintiye dayanıklı.

Her eser için sağlayıcılar maliyet sırasıyla (önce istek gerektirmeyen ve ücretsiz olanlar, bütçe
harcayan en son) denenir; ilk başarılı olan tam metni ekler:

1. pmc_bioc      PMCID varsa NCBI BioC API (PMC açık erişim alt kümesi; NCBI'nin otomatik
                 erişim için izin verdiği servislerden biri) -> bölümlü .txt, lisansıyla.
2. europepmc     Europe PMC: PMCID yoksa DOI ile PMC karşılığı ve açık erişim durumu bulunur;
                 açık erişimse BioC (1) ve Europe PMC fullTextXML denenir -> .txt.
3. openalex      Veritabanındaki OpenAlex kayıtlarının açık erişim PDF bağlantıları (istek gerektirmez).
4. unpaywall     Unpaywall (DOI; her istekte e-posta zorunlu -> yalnızca ayarlarda e-posta
                 girildiyse) best_oa_location / oa_locations PDF bağlantıları -> .pdf.
5. core          CORE (yalnızca API anahtarı varsa): downloadUrl PDF'i, yoksa CORE'un düz metni -> .txt.
6. semanticscholar  Semantic Scholar openAccessPdf (isteğe bağlı): sıradaki 500 eserin DOI'si tek
                 POST /paper/batch isteğinde (eskiden eser başına bir istek) -> .pdf.
7. openalex      OpenAlex kaydı olmayan eserde DOI ile sorgu (filtre isteği, 0,0001 $; bütçe) -> .pdf.

Durum (işlenen eserler, sayaçlar) her birkaç eserde bir kalıcı olarak kaydedilir
(save_state); uygulama yeniden başlarsa iş kaldığı yerden devam eder.
"""

from __future__ import annotations

import json
import re
import threading
from contextlib import nullcontext as _nolock
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

from bibtex import clean_text
from common import EtaMeter, RateLimiter
from version import __version__

UA = f"Kasghar/{__version__} (Python urllib; acik erisim tam metin)"
MAX_PDF = 100 * 1024 ** 2
BIOC_URL = "https://www.ncbi.nlm.nih.gov/research/bionlp/RESTful/pmcoa.cgi/BioC_json/{}/unicode"
EPMC_SEARCH = "https://www.ebi.ac.uk/europepmc/webservices/rest/search"
EPMC_XML = "https://www.ebi.ac.uk/europepmc/webservices/rest/{}/fullTextXML"
OPENALEX = "https://api.openalex.org/works"
UNPAYWALL = "https://api.unpaywall.org/v2/{}"
# toplu sorgu — tek istekte en fazla 500 kimlik (belgeler); sıradaki eserlerin DOI'leri birlikte sorulur
S2_BATCH = "https://api.semanticscholar.org/graph/v1/paper/batch?fields=openAccessPdf"
S2_BATCH_MAX = 500
SECTION_TITLES = {"title", "title_1", "title_2", "title_3", "abstract_title_1", "front"}

PROVIDERS = ["pmc_bioc", "europepmc", "openalex", "unpaywall", "core", "semanticscholar"]
PROVIDER_LABELS = {"pmc_bioc": "PMC", "europepmc": "Europe PMC", "openalex": "OpenAlex",
                   "unpaywall": "Unpaywall", "core": "CORE", "semanticscholar": "Semantic Scholar"}
SAVE_EVERY = 5  # kaç eserde bir durum kaydedilsin


class Busy(Exception):
    """Kaynak geçici olarak yanıt vermedi (yoğunluk, bot koruması); sonra tekrar denenebilir."""


def _get(url: str, limiter: RateLimiter, accept: str, headers: dict | None = None,
         max_bytes: int = MAX_PDF) -> tuple[bytes, str]:
    # Kaynakların verdiği PDF bağlantılarında boşluk / ASCII dışı karakter olabilir (InvalidURL)
    url = urllib.parse.quote(url.strip(), safe=":/?#[]@!$&'()*+,;=%~")
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": accept, **(headers or {})})
    with limiter.slot():
        with urllib.request.urlopen(req, timeout=60) as resp:
            data = resp.read(max_bytes + 1)
            if len(data) > max_bytes:
                raise ValueError("dosya çok büyük")
            return data, resp.headers.get("Content-Type", "")


def _json(url, limiter, headers=None):
    """JSON GET; geçici hatalarda (429/5xx, HTML yanıt) artan beklemelerle tekrar dener."""
    for wait in (0, 5, 15, 30):
        if wait:
            limiter.cooldown(wait)
        try:
            data, _ = _get(url, limiter, "application/json", headers, 20 * 1024 ** 2)
        except urllib.error.HTTPError as e:
            if e.code in (429, 500, 502, 503, 504):
                continue
            return None
        except (urllib.error.URLError, OSError):
            continue
        if data.lstrip()[:1] == b"<":
            continue  # geçici HTML sayfası
        try:
            return json.loads(data)
        except ValueError:
            return None
    raise Busy(url)


# --------------------------------------------------------------------------- #
# Metin sağlayıcıları
# --------------------------------------------------------------------------- #
def bioc_text(pmcid: str, limiter: RateLimiter) -> tuple[str, str | None] | None:
    """PMC açık erişim makalesinin bölümlü metni ve lisansı; alt kümede değilse None.
    NCBI yoğunlukta JSON yerine yönlendirmeli HTML döndürür: tekrar denenir, olmazsa Busy."""
    for wait in (0, 5, 15, 30):
        if wait:
            limiter.cooldown(wait)
        try:
            data, _ = _get(BIOC_URL.format(pmcid), limiter, "application/json", max_bytes=50 * 1024 ** 2)
        except urllib.error.HTTPError as e:
            if e.code in (429, 500, 502, 503, 504):
                continue
            return None
        except (urllib.error.URLError, OSError):
            continue
        head = data.lstrip()[:20]
        if head.startswith(b"[Error]"):
            return None  # açık erişim alt kümesinde değil
        if head.startswith(b"<"):
            continue
        try:
            doc = json.loads(data)
        except ValueError:
            continue
        break
    else:
        raise Busy(pmcid)
    doc = doc[0] if isinstance(doc, list) and doc else doc
    try:
        passages = doc["documents"][0]["passages"]
    except (KeyError, IndexError, TypeError):
        return None
    lines, license_ = [], None
    for p in passages:
        info = p.get("infons") or {}
        license_ = license_ or info.get("license")
        text = (p.get("text") or "").strip()
        if text:
            lines.append(("\n" + text.upper()) if info.get("type") in SECTION_TITLES - {"front"} else text)
    body = "\n".join(lines).strip()
    return (body, (license_ or "").strip() or None) if len(body) > 200 else None


def epmc_lookup(doi: str, limiter: RateLimiter) -> dict | None:
    """DOI ile Europe PMC kaydı: {pmcid, open_access}."""
    q = urllib.parse.urlencode({"query": f'DOI:"{doi}"', "resultType": "lite", "format": "json"})
    data = _json(f"{EPMC_SEARCH}?{q}", limiter)
    for r in ((data or {}).get("resultList") or {}).get("result") or []:
        if (r.get("doi") or "").lower() == doi.lower() or len(data["resultList"]["result"]) == 1:
            return {"pmcid": r.get("pmcid"), "open_access": r.get("isOpenAccess") == "Y"}
    return None


def epmc_text(pmcid: str, limiter: RateLimiter) -> tuple[str, str | None] | None:
    """Europe PMC fullTextXML (yalnızca açık erişim): gövde metni ve lisans."""
    for wait in (0, 5, 15):
        if wait:
            limiter.cooldown(wait)
        try:
            data, _ = _get(EPMC_XML.format(pmcid), limiter, "application/xml", max_bytes=50 * 1024 ** 2)
            break
        except urllib.error.HTTPError as e:
            if e.code in (429, 502, 503, 504):
                continue
            return None  # 404/500: açık erişim değil
        except (urllib.error.URLError, OSError):
            continue
    else:
        raise Busy(pmcid)
    try:
        root = ET.fromstring(data)
    except ET.ParseError:
        return None
    parts = []
    title = root.find(".//article-title")
    if title is not None:
        parts.append(clean_text("".join(title.itertext())))
    for ab in root.iter("abstract"):
        parts.append("\nABSTRACT\n" + clean_text(" ".join(ab.itertext())))
    body = root.find(".//body")
    if body is not None:
        for sec in body.iter("sec"):
            t = sec.find("title")
            if t is not None:
                parts.append("\n" + clean_text("".join(t.itertext())).upper())
            for p in sec.findall("p"):
                parts.append(clean_text("".join(p.itertext())))
    lic = root.find(".//license")
    text = "\n".join(x for x in parts if x).strip()
    return (text, clean_text(" ".join(lic.itertext())) if lic is not None else None) if len(text) > 500 else None


# --------------------------------------------------------------------------- #
# PDF bağlantısı sağlayıcıları
# --------------------------------------------------------------------------- #
def openalex_pdf_urls(members: list[dict]) -> list[str]:
    urls = []
    for m in members:
        raw = m.get("raw") or {}
        loc = raw.get("primary_location") or {}
        if loc.get("is_oa") and loc.get("pdf_url"):
            urls.append(loc["pdf_url"])
        for l in raw.get("locations") or []:
            if l.get("is_oa") and l.get("pdf_url"):
                urls.append(l["pdf_url"])
        oa = (raw.get("open_access") or {}).get("oa_url")
        if oa and oa.lower().split("?")[0].endswith(".pdf"):
            urls.append(oa)
    return list(dict.fromkeys(urls))


def openalex_lookup_pdfs(doi: str, limiter: RateLimiter, api_key: str | None) -> list[str]:
    q = urllib.parse.urlencode({"filter": f"doi:{doi}", "select": "primary_location,locations,open_access",
                                "per_page": 1})
    headers = {"Authorization": f"Bearer {api_key}"} if api_key else None
    data = _json(f"{OPENALEX}?{q}", limiter, headers)
    return openalex_pdf_urls([{"raw": r} for r in (data or {}).get("results") or []])


def unpaywall_pdfs(doi: str, email: str, limiter: RateLimiter) -> list[str]:
    data = _json(UNPAYWALL.format(urllib.parse.quote(doi)) + "?" + urllib.parse.urlencode({"email": email}), limiter)
    if not data or not data.get("is_oa"):
        return []
    locs = [data.get("best_oa_location") or {}] + (data.get("oa_locations") or [])
    return list(dict.fromkeys(l["url_for_pdf"] for l in locs if l and l.get("url_for_pdf")))


CORE = "https://api.core.ac.uk/v3/search/works"


def core_lookup(doi: str, limiter: RateLimiter, api_key: str, text_out: list) -> list[str]:
    """CORE'da DOI: indirme bağlantıları (PDF); düz metin varsa text_out'a eklenir (PDF alınamazsa kullanılır)."""
    data = _json(CORE + "?" + urllib.parse.urlencode({"q": f'doi:"{doi}"', "limit": 5}), limiter,
                 {"Authorization": f"Bearer {api_key}"})
    urls = []
    for r in (data or {}).get("results") or []:
        if str(r.get("doi") or "").lower() != doi.lower():
            continue
        if r.get("downloadUrl"):
            urls.append(r["downloadUrl"])
        if r.get("fullText") and not text_out and len(r["fullText"]) > 2000:
            text_out.append(r["fullText"])
    return list(dict.fromkeys(urls))


def s2_batch(dois: list[str], limiter: RateLimiter, api_key: str | None) -> tuple[dict[str, str | None], bool]:
    """POST /paper/batch: {doi (küçük harf): açık erişim PDF bağlantısı ya da None}. Anahtar 429 alırsa (etkin değil /
    kısıtlı) bir kez anahtarsız denenir; ikinci değer anahtarın 429 aldığıdır. Geçici hatalarda Busy."""
    body = json.dumps({"ids": [f"DOI:{d}" for d in dois]}).encode()
    key_throttled = False
    for wait in (0, 5, 15, 30, 60):
        if wait:
            limiter.cooldown(wait)
        headers = {"User-Agent": UA, "Content-Type": "application/json", "Accept": "application/json"}
        if api_key and not key_throttled:
            headers["x-api-key"] = api_key
        req = urllib.request.Request(S2_BATCH, data=body, headers=headers, method="POST")
        try:
            with limiter.slot():
                with urllib.request.urlopen(req, timeout=120) as resp:
                    data = json.loads(resp.read(50 * 1024 ** 2))
        except urllib.error.HTTPError as e:
            if e.code == 429 and api_key and not key_throttled:
                key_throttled = True   # beklemeden anahtarsız
                continue
            if e.code in (429, 500, 502, 503, 504):
                continue
            return {d.lower(): None for d in dois}, key_throttled
        except (urllib.error.URLError, OSError, ValueError):
            continue
        out = {}
        for d, item in zip(dois, data if isinstance(data, list) else []):
            out[d.lower()] = ((item or {}).get("openAccessPdf") or {}).get("url") or None
        for d in dois:
            out.setdefault(d.lower(), None)
        return out, key_throttled
    raise Busy("semanticscholar batch")


# --------------------------------------------------------------------------- #
# İş
# --------------------------------------------------------------------------- #
class FetchJob:
    """Arka planda çalışan, kalıcı durumlu indirme işi.

    works: [{work_id, record_id, pmcid, doi, members (OpenAlex ham kayıtları)}]
    config: {"providers": [...], "unpaywall_email", "openalex_key", "s2_key"}
    state: önceki çalıştırmadan devralınan durum (cursor, done, counts)
    save_state(job): durumu kalıcı olarak yazan geri çağırma.
    """

    def __init__(self, job_id: str, works: list[dict], config: dict, attach_pdf, attach_text,
                 save_state=None, state: dict | None = None, on_error=None):
        state = state or {}
        self.id = job_id
        self.config = config
        # Kalıcı durum küçük tutulur: eserler work_id sırasıyla işlendiği için yalnızca son işlenen
        # kimlik (cursor) ve sayı saklanır; eski sürümlerin "processed" listesi de okunur
        old = state.get("processed") or []
        self.cursor: int = state.get("cursor") or (max(old) if old else 0)
        self.done_before: int = state.get("done") if state.get("done") is not None else len(old)
        self.processed: set[int] = set()  # bu çalıştırmada işlenenler
        self.works = sorted((w for w in works if w["work_id"] > self.cursor), key=lambda w: w["work_id"])
        self._s2: dict[str, str | None] = {}   # toplu sorgunun sonuçları (DOI → PDF bağlantısı)
        self._s2_fails = 0                     # art arda anahtar 429'u; 3'te bu işte anahtarsız
        self._pos = 0
        self.attach_pdf, self.attach_text, self.save_state = attach_pdf, attach_text, save_state
        self.on_error = on_error  # on_error(eser, mesaj, seviye): indirme hataları günlüğü
        self.counts = {**{p: 0 for p in PROVIDERS}, "none": 0, "error": 0, "busy": 0,
                       **(state.get("counts") or {})}
        self.total = self.done_before + len(self.works)
        self.state, self.current = "running", None
        self.errors: list[str] = list(state.get("errors") or [])[-5:]
        self.resumed = bool(self.done_before)
        self.started, self.finished = time.monotonic(), None
        self._eta = EtaMeter(self.done_before, self.total)
        self._cancel = threading.Event()
        self._lock = threading.Lock()

    def cancel(self):
        self._cancel.set()

    def persist(self):
        if self.save_state:
            try:
                self.save_state(self)
            except Exception as e:  # durum kaydı başarısız olsa da iş sürsün
                print(f"Tam metin işi durumu kaydedilemedi: {e}", flush=True)

    def run(self):
        lim = {"ncbi": RateLimiter("pmc-bioc", default_interval=1.0, use_headers=False),
               "epmc": RateLimiter("europepmc", default_interval=0.2, use_headers=False),
               "openalex": RateLimiter("openalex-ft", default_interval=0.12, use_headers=False),
               "unpaywall": RateLimiter("unpaywall", default_interval=0.12, use_headers=False),
               "s2": RateLimiter("semanticscholar", default_interval=1.0, use_headers=False, hold=False),
               "core": RateLimiter("core", default_interval=1.0, use_headers=False),
               "web": RateLimiter("oa-pdf", default_interval=1.0, use_headers=False)}
        try:
            for i, w in enumerate(self.works):
                self._pos = i
                if self._cancel.is_set():
                    self.state = "cancelled"
                    break
                self.current = w.get("title")
                try:
                    self._one(w, lim)
                except Exception as e:  # tek bir eserdeki beklenmeyen hata işi durdurmasın
                    self.counts["error"] += 1
                    self.errors = (self.errors + [f"{type(e).__name__}: {e}"])[-5:]
                    self._report(w, f"{type(e).__name__}: {e}", "error")
                with self._lock:
                    self.processed.add(w["work_id"])
                if (i + 1) % SAVE_EVERY == 0:
                    self.persist()
            else:
                self.state = "done"
        except Exception as e:
            self.state = "error"
            self.errors.append(f"{type(e).__name__}: {e}")
        self.current = None
        self.finished = time.monotonic()
        self.persist()

    def _report(self, w, message, level="warn"):
        if self.on_error:
            try:
                self.on_error(w, message, level)
            except Exception:
                pass

    def _try_pdfs(self, w, urls, lim, provider) -> bool | None:
        """PDF bağlantılarını dener: True eklendi, None depo doldu, False olmadı."""
        for url in urls:
            try:
                data, _ = _get(url, lim["web"], "application/pdf,*/*;q=0.5")
            except (urllib.error.URLError, ValueError, OSError):
                continue
            if not data.startswith(b"%PDF"):
                continue
            name = re.sub(r"[^\w.\-]", "_", url.rsplit("/", 1)[-1].split("?")[0]) or "makale"
            r = self.attach_pdf(w["record_id"], name if name.lower().endswith(".pdf") else name + ".pdf",
                                data, f"{provider}-pdf")
            if r.get("status") in ("added", "exists"):
                self.counts[provider] += 1
                return True
            if r.get("status") == "error":
                self.errors = (self.errors + [r.get("message", "")])[-5:]
                self._report(w, f"{PROVIDER_LABELS.get(provider, provider)}: {r.get('message', '')} ({url})", "error")
                if "kapasite" in r.get("message", ""):
                    self._cancel.set()  # depo doldu: devam etmenin anlamı yok
                    return None
        return False

    def _text(self, w, text_license, origin, provider) -> bool:
        text, license_ = text_license
        r = self.attach_text(w["record_id"], f"{w['pmcid']}.txt", text, origin, license_)
        if r.get("status") in ("added", "exists"):
            self.counts[provider] += 1
            return True
        if r.get("status") == "error":
            self.errors = (self.errors + [r.get("message", "")])[-5:]
            self._report(w, f"{PROVIDER_LABELS.get(provider, provider)}: {r.get('message', '')}", "error")
            if "kapasite" in r.get("message", ""):
                self._cancel.set()
        return False

    def _one(self, w, lim):
        cfg, enabled = self.config, set(self.config.get("providers") or PROVIDERS)
        busy = False
        doi = w.get("doi")
        # 1-2: PMC metni (PMCID yoksa Europe PMC ile DOI'den bulunur)
        if not w.get("pmcid") and doi and "europepmc" in enabled:
            try:
                hit = epmc_lookup(doi, lim["epmc"])
            except Busy:
                hit, busy = None, True
            # Açık erişim olmasa da PMCID denenir: BioC yazar el yazmalarını (metin madenciliğine
            # açık) da verir; açık değilse BioC/Europe PMC sonuç döndürmez
            if hit and hit.get("pmcid"):
                w["pmcid"] = hit["pmcid"]
        if w.get("pmcid"):
            if "pmc_bioc" in enabled:
                try:
                    got = bioc_text(w["pmcid"], lim["ncbi"])
                    if got and self._text(w, got, "pmc-bioc", "pmc_bioc"):
                        return
                except Busy:
                    busy = True
            if "europepmc" in enabled:
                try:
                    got = epmc_text(w["pmcid"], lim["epmc"])
                    if got and self._text(w, got, "europepmc", "europepmc"):
                        return
                except Busy:
                    busy = True
        # 3-7: açık erişim PDF'leri; ücretsizler önce, OpenAlex sorgusu (bütçe) en son
        core_text: list = []
        steps = []
        if "openalex" in enabled:
            steps.append(("openalex", lambda: openalex_pdf_urls(w["members"])))  # istek yok
        if "unpaywall" in enabled and cfg.get("unpaywall_email") and doi:
            steps.append(("unpaywall", lambda: unpaywall_pdfs(doi, cfg["unpaywall_email"], lim["unpaywall"])))
        if "core" in enabled and cfg.get("core_key") and doi:
            steps.append(("core", lambda: core_lookup(doi, lim["core"], cfg["core_key"], core_text)))
        if "semanticscholar" in enabled and doi:
            steps.append(("semanticscholar", lambda: self._s2_urls(doi, lim["s2"])))
        if "openalex" in enabled and doi and not any(m.get("raw") for m in w["members"]):
            steps.append(("openalex", lambda: openalex_lookup_pdfs(doi, lim["openalex"], cfg.get("openalex_key"))))
        tried: set[str] = set()
        for provider, find in steps:
            try:
                urls = [u for u in find() if u not in tried]
            except Busy:
                busy = True
                continue
            tried.update(urls)
            result = self._try_pdfs(w, urls, lim, provider)
            if result or result is None:
                return
            if provider == "core" and core_text:  # PDF alınamadı: CORE'un düz metni
                r = self.attach_text(w["record_id"], f"core-{w['work_id']}.txt", core_text[0], "core", None)
                if r.get("status") in ("added", "exists"):
                    self.counts["core"] += 1
                    return
        if busy:
            self._report(w, "Kaynak geçici olarak yanıt vermedi (yoğunluk); daha sonra tekrar denenebilir.", "warn")
        self.counts["busy" if busy else "none"] += 1

    def _s2_urls(self, doi: str, limiter: RateLimiter) -> list[str]:
        """Semantic Scholar açık erişim PDF'i: sıradaki (henüz sorulmamış) en çok 500 eserin DOI'si tek istekte."""
        if doi.lower() not in self._s2:
            batch, seen = [doi], {doi.lower()}
            for w in self.works[self._pos + 1:]:
                d = (w.get("doi") or "").strip()
                if d and d.lower() not in self._s2 and d.lower() not in seen:
                    batch.append(d)
                    seen.add(d.lower())
                    if len(batch) >= S2_BATCH_MAX:
                        break
            key = self.config.get("s2_key") if self._s2_fails < 3 else None
            got, throttled = s2_batch(batch, limiter, key)
            if key:
                self._s2_fails = self._s2_fails + 1 if throttled else 0
            self._s2.update(got)
        url = self._s2.get(doi.lower())
        return [url] if url else []

    def snapshot(self) -> dict:
        end = self.finished or time.monotonic()
        elapsed = end - self.started
        done = self.done_before + len(self.processed)
        self._eta.observe(done, self.total, end)
        eta = self._eta.eta(done, self.total, end) if self.state == "running" else None
        added = sum(self.counts[p] for p in PROVIDERS)
        return {"id": self.id, "state": self.state, "done": done, "total": self.total,
                "added": added, "counts": self.counts, "labels": PROVIDER_LABELS,
                "errors": self.errors[-5:], "elapsed": elapsed, "eta": eta,
                "current": self.current, "resumed": self.resumed}


def persisted_progress(job) -> dict:
    """İşin kalıcı durumu: son işlenen eser kimliği (cursor) ve işlenen sayısı (eski 'processed' listesi yerine)."""
    with job._lock if hasattr(job, "_lock") else _nolock():
        cursor = max(job.processed) if job.processed else job.cursor
        done = job.done_before + len(job.processed)
    out = {"cursor": cursor, "done": done, "counts": job.counts, "errors": job.errors[-5:]}
    if hasattr(job, "elapsed_before"):   # geçen süre sürdürmeler boyunca birikir
        out["elapsed"] = round(job.elapsed_before + ((job.finished or time.monotonic()) - job.started), 1)
    return out
