"""Ortak altyapı: ayarlar, kalıcı görevler (@task), arama işleri (Job), arka plan görevleri (ScanJob),
veritabanı çağrısı, günlük ve dışa aktarma teslimi. Diğer api_* modülleri buradan içe aktarır."""

from __future__ import annotations

import hashlib
import json
import os
import random
import re
import tempfile
import threading
import time
import urllib.parse
import uuid
from datetime import date
from pathlib import Path
from typing import Any, Literal

from fastapi import HTTPException, Query
from fastapi.responses import Response
from pydantic import BaseModel, Field, field_validator, model_validator
import psycopg

import catalog
import criteria
import retraction_watch
import pubtypes
import query as query_lang
import research
from common import EtaMeter, Progress, SourceError
from db import DatabaseUnavailable, db, LANG_CHECKS, MISSING_FILTERS, RecordFilter
from enrich import EnrichJob
from exportdir import export_dir
from fulltext import extract_pdf, fulltext_store, FulltextError, title_filename
from fulltext_fetch import FetchJob
from settings import FULLTEXT, FULLTEXT_CAPACITY_GB, GENERAL, PERFORMANCE, SettingsStore
from sources import SearchQuery, Source, SOURCES


DB_COMMIT_EVERY = 200  # veritabanına kaydederken kaç kayıtta bir işlensin
JOB_TTL = 3600          # tamamlanan işlerin dosyaları bu süre sonra silinir (sn)
MAX_RUNNING_JOBS = 3    # aynı anda çalışan iş sayısı (istekler zaten sıraya girer)
MAX_SELECT_IDS = 100_000  # "tümünü seç" ile dönen en fazla kimlik
# Veritabanındaki türetilmiş alanların (başlık biçimi, eşleştirme anahtarları, kimlikler)
# kuralları değiştiğinde artırılır; açılışta tüm kayıtlar ham veriden yeniden üretilir.
DERIVE_VERSION = "5"  # 3: geri çekilme / bildirim / ilişki bilgileri; 4: ortak yayın türü sözlüğü (pubtypes); 5: iki eksenli tür (yayın türü + çalışma türü)
RESULT_DIR = Path(tempfile.mkdtemp(prefix="bib_jobs_"))
STATIC_DIR = Path(__file__).parent / "static"
DATA_DIR = Path(os.environ.get("DATA_DIR") or Path(__file__).parent.parent / "data")
settings_store = SettingsStore(DATA_DIR / "settings.json")
db.tuning = settings_store.get(PERFORMANCE.id)  # ağır sorgularda paralellik ve bellek (Admin > Ayarlar > Performans)
SETTINGS_SECTIONS = {GENERAL.id: GENERAL, PERFORMANCE.id: PERFORMANCE,  # Ayarlar: Genel, Performans, kaynaklar, depo
                     **{k: s for k, s in SOURCES.items() if s.settings_fields or s.searchable},
                     FULLTEXT.id: FULLTEXT}
# Uygulama kapanıyor: kapanışta durdurulan arama işleri "durduruldu" yerine "running" kaydedilir (bkz. Job.run)
SHUTTING_DOWN = threading.Event()
# Açılıştaki sürdürme (resume_interrupted_jobs) bitti: bundan sonra jobs tablosunda "running" görünüp bellekte
# karşılığı olmayan arama işi yetimdir (ör. veritabanı geç açıldı ya da sürdürme başarısız oldu)
STARTUP_DONE = threading.Event()
# Açılış bakımı (kayıtların yeniden üretimi) ilerlemesi: /api/jobs/active > background (logo, Hakkında, sayfa şeridi)
MAINTENANCE: dict = {}
MAINTENANCE_FINAL: list = ["done", None]
ORPHANED = "Uygulama yeniden başladığında bu iş sürdürülemedi; kaldığı yerden devam etmek için Sürdür'e basın."


def stored_job_state(row: dict) -> tuple[str | None, str | None]:
    """jobs tablosundaki satırın gerçek durumu: bellekte çalışmayan "running" iş yarım kalmış sayılır."""
    state, error = row.get("state"), row.get("error")
    if state == "running" and row.get("id") not in jobs and STARTUP_DONE.is_set():
        return "interrupted", ORPHANED
    return state, error


# Kalıcı görevler: veri yazan arka plan işleri. Her biri fn(params, progress, cancelled, state) ve
# idempotenttir (yeniden çalışması aynı sonucu verir); state kontrol noktasıdır (ör. işlenen aramalar).
TASKS: dict = {}
TASK_DIR = DATA_DIR / "tasks"  # içe aktarılan dosyalar görev bitene kadar burada saklanır


def task(kind: str):
    def deco(fn):
        TASKS[kind] = fn
        return fn
    return deco


def _task_files(params: dict) -> list[str]:
    return [f["path"] for f in params.get("files") or []] + ([params["path"]] if params.get("path") else [])


# Eser ve ilişki verisini değiştiren işler birbirine bağımlıdır (mükerrer tarama eserleri, ilişki taraması eserler
# arası bağları kullanır; toplu bağlama / onay ikisini de değiştirir): aynı anda çalışmazlar. Kullanıcının başlattığı
# iş, diğeri sürerken 409 ile reddedilir (graph_conflict); kendiliğinden başlayanlar (açılışta sürdürülen görevler,
# literatür taramasının mükerrer adımı) kilidi bekler (run_exclusive).
GRAPH_TASKS = {"duplicates": "Mükerrer kayıt taraması", "relations": "İlişki taraması",
               "link_all": "Tüm önerileri bağlama"}
GRAPH_LOCK = threading.Lock()
_graph_holder: dict = {"what": None}


# Ön işlem adımları (araştırma ya da Kütüphane'den): veri tamamlama, kimlik, Retraction Watch, mükerrer, ilişki. Birbirinin
# sonucunu kullanırlar (önce eksik veri, sonra eşleştirme): kullanıcı başlatırken hiçbiri diğeriyle aynı anda çalışmaz.
PREP_TASKS = {**GRAPH_TASKS, "enrich_ids": "Kimlik ve kurum bilgilerini tamamlama", "lang_detect": "Dil tespiti",
              "retraction_watch": "Retraction Watch güncelleme",
              "research_prep": "Araştırmanın ön işlemi"}


def graph_conflict(kind: str) -> str | None:
    """Başlatılmak istenen işle çakışan, süren ön işlem işi (açıklaması); yoksa None. Aynı tür sürüyorsa çakışma
    sayılmaz (_start_task onu döndürür). Eksik metadata tamamlama işi (enrich) de bu gruptadır."""
    for j in scan_jobs.values():
        if j.state == "running" and j.kind in PREP_TASKS and j.kind != kind:
            return PREP_TASKS[j.kind]
    if kind != "enrich" and any(j.state == "running" for j in enrich_jobs.values()):
        return "Eksik metadata tamamlama"
    if GRAPH_LOCK.locked() and _graph_holder["what"] and _graph_holder["what"] != GRAPH_TASKS.get(kind):
        return _graph_holder["what"]
    return None


def run_exclusive(what: str, progress, cancelled, fn):
    """fn'i eser / ilişki kilidiyle çalıştırır; kilit doluysa bekler (aşama metninde neyin beklendiği görünür)."""
    while not GRAPH_LOCK.acquire(timeout=1):
        progress(f"Bekliyor: {_graph_holder['what'] or 'başka bir tarama'} bitince başlayacak", 0, 0)
        if cancelled():
            return {"cancelled": True}
    _graph_holder["what"] = what
    try:
        return fn()
    finally:
        _graph_holder["what"] = None
        GRAPH_LOCK.release()


def prep_guard(kind: str, label: str) -> None:
    busy = graph_conflict(kind)
    if busy:
        raise HTTPException(409, f"{busy} sürüyor; {label.lower()} onunla aynı anda çalışamaz (sonuçları "
                                 "birbirine bağlı). Bitince yeniden başlatın.")


def start_graph_task(kind: str, params: dict, **kw) -> dict:
    prep_guard(kind, PREP_TASKS[kind])
    return _start_task(kind, params, **kw)


def _start_task(kind: str, params: dict, detail: str | None = None, single: bool = True, log: bool = False,
                job_id: str | None = None, state: dict | None = None) -> dict:
    fn, st = TASKS[kind], dict(state or {})
    snap = _start_scan(kind, lambda progress, cancelled: fn(params, progress, cancelled, st), log=log,
                       detail=detail, single=single, persist={"params": params, "detail": detail, "log": log},
                       job_id=job_id, task_state=st)
    if params.get("network_id"):
        scan_jobs[snap["id"]].network_id = params["network_id"]
    return snap


def _save_task_file(data: bytes, suffix: str) -> str:
    TASK_DIR.mkdir(parents=True, exist_ok=True)
    path = TASK_DIR / f"{uuid.uuid4().hex}{suffix}"
    path.write_bytes(data)
    os.chmod(path, 0o600)
    return str(path)


def get_source(source_id: str) -> Source:
    source = SOURCES.get(source_id)
    if not source:
        raise HTTPException(404, f"Bilinmeyen kaynak: {source_id}")
    return source


class SearchRequest(BaseModel):
    source: str = "crossref"
    keywords: str = Field(min_length=1, max_length=research.QUERY_MAX)
    from_year: int | None = Field(None, ge=1000, le=2100)
    to_year: int | None = Field(None, ge=1000, le=2100)
    max_results: int | None = Field(None, ge=1)
    filename: str | None = Field(None, max_length=120)
    options: dict[str, Any] = {}
    target: Literal["file", "db"] = "file"  # .bib dosyası veya veritabanı
    since: date | None = None  # artımlı arama: yalnızca bu tarihten sonra eklenen/güncellenenler
    # Literatür taraması: indirildikten sonra uygulanan uygunluk ölçütleri (criteria.py) ve bu kaynakta
    # uygulanamayan ölçütler (süzülmez)
    criteria: dict[str, Any] = {}
    criteria_skip: list[str] = []

    @field_validator("keywords", "filename", mode="before")
    @classmethod
    def _blank_to_none(cls, v):
        if isinstance(v, str):
            v = v.strip()
            return v or None
        return v

    @model_validator(mode="after")
    def _validate(self):
        if not self.keywords:
            raise ValueError("Anahtar kelime boş olamaz")
        if self.from_year and self.to_year and self.from_year > self.to_year:
            raise ValueError("Başlangıç yılı bitiş yılından büyük olamaz")
        source = SOURCES.get(self.source)
        if not source or not source.searchable:
            raise ValueError(f"Bilinmeyen kaynak: {self.source}")
        if self.max_results and source.max_results and self.max_results > source.max_results:
            raise ValueError(f"{source.name} en fazla {source.max_results} kayda izin veriyor")
        self.options = source.clean_options(self.options)
        if self.since and not source.supports_incremental:
            raise ValueError(f"{source.name} yalnızca yeni kayıtları getirmeyi desteklemiyor")
        return self

    @property
    def source_obj(self) -> Source:
        return SOURCES[self.source]

    def query(self) -> SearchQuery:
        return SearchQuery(self.keywords, self.from_year, self.to_year,
                           self.max_results, self.options,
                           self.since.isoformat() if self.since else None)

    def fingerprint(self) -> str | None:
        return catalog.search_fingerprint(self.source, self.keywords, self.options)

    def output_name(self) -> str:
        if self.filename:
            name = re.sub(r'[\\/:*?"<>|\x00-\x1f]+', "_", self.filename).strip(" .")
            name = name or "sonuc"
        else:
            name = "{}_{}_{}-{}".format(
                self.source,
                re.sub(r"\W+", "_", self.keywords).strip("_").lower()[:50] or "sonuc",
                self.from_year or "", self.to_year or "")
        return name if name.lower().endswith(".bib") else name + ".bib"


class Cancelled(Exception):
    pass


UNEXPECTED_ERROR = ("Beklenmeyen bir hata oluştu (Kasghar'daki bir hata olabilir). Ayrıntı Günlük > İndirme "
                    "hataları'nda; sorun sürerse bu kaydı bildirin.")


class Job(Progress):
    """Bir indirme işi; ilerleme olaylarını kendi durumuna yazar."""

    def __init__(self, req: SearchRequest, settings: dict, job_id: str | None = None,
                 resume: dict | None = None):
        """resume: kesintiden devam için kalıcı ilerleme (search_id, position, written,
        new_records); yalnızca veritabanı işlerinde."""
        self.id = job_id or uuid.uuid4().hex
        resume = resume or {}
        self.resume_search_id = resume.get("search_id")
        self.position = int(resume.get("position") or 0)  # kaynakta işlenen (kaydedilen) kayıt sırası
        self.consumed = self.position
        self.resumed = bool(resume)
        self.req = req
        self.source = req.source_obj
        self.settings = settings  # iş başladığı andaki ayarlar
        self.filename = req.output_name()
        self.saved_to: str | None = None  # kayıt klasörüne yazıldıysa bilgisayardaki yolu
        self.path = RESULT_DIR / f"{self.id}.bib"
        self.state = "running"  # running | done | error | cancelled
        self.total = self.target = self.pages = 0
        self.done = self.position  # kaynaktan alınan (devamda kaldığı yerden; kaynak ilk sayfada günceller)
        # veritabanı işinde aramaya bağlı tekil kayıt (devam ve yeniden indirmede bağlı kayıtlardan başlar; alınan
        # kayıtla karşılaştırılmaz: yeniden indirmede önceki indirmenin kayıtları da bağlı kalır)
        self.written = int(resume.get("written") or 0)
        self.duplicates = 0
        self.target_kind = req.target
        self.new_records = int(resume.get("new_records") or 0)  # veritabanında yeni eklenen
        self.excluded: dict[str, int] = dict(resume.get("excluded") or {})  # ölçütlerle dışlananlar (neden -> sayı)
        # kaynak erişim sınırına takıldı (ör. Scopus kurum ağı dışında 5.000): beklemekle düzelmez, otomatik
        # yeniden denenmez; kullanıcı koşulu sağlayınca (kurum ağı) Sürdür'e basar
        self.limited = False
        self.retry_at: float | None = None  # kaynağın bildirdiği yeniden deneme anı (bkz. SourceError.retry_at)
        # kaynağın kendi devam durumu (Progress.track_state) ve devamda sıra denetimi için rastgele örnekler
        self._resume_source_state = resume.get("source_state")
        self._committed_state = self._resume_source_state  # kalıcı yazılan kayıtlara karşılık gelen durum
        self._state_fn = None
        self._samples: dict[int, str] = {int(k): v for k, v in (resume.get("samples") or {}).items()}
        self.search_id: int | None = None
        self.status_text: str | None = None
        self.error: str | None = None
        self.started = self.last_update = time.monotonic()
        self.finished_at: float | None = None
        self._cancel = threading.Event()
        self._lock = threading.Lock()

    # --- Progress arayüzü ---
    def start(self, total, target):
        with self._lock:
            self.total, self.target = total, target

    def advance(self, count):
        with self._lock:
            self.done = count
            self.pages += 1
            self.last_update = time.monotonic()

    def status(self, text):
        with self._lock:
            self.status_text = text

    def sleep(self, seconds):
        if self._cancel.wait(max(seconds, 0)):
            raise Cancelled()

    def track_state(self, fn):
        self._state_fn = fn

    def resume_state(self):
        return self._resume_source_state

    def samples(self):
        return dict(self._samples)

    def restart(self):
        """Kaynak devam noktasına güvenemedi (sıra değişmiş): baştan verecek; sayaçlar sıfırlanır (kayıtlar
        silinmez, yeniden gelenler aynı kayda yazılır)."""
        with self._lock:
            self.consumed = self.position = self.done = 0
            self._samples = {}
            self._resume_source_state = self._committed_state = None

    def known(self, item_ids):
        if not self.resume_search_id or not item_ids:
            return None
        try:
            return db.search_source_ids(self.resume_search_id, self.source.id, list(item_ids))
        except DatabaseUnavailable:
            return None

    def source_state(self) -> dict | None:
        """Verilen (yield) kayıtlara karşılık gelen kaynak durumu; kaynak izlemiyorsa devamda alınan durum."""
        if self._state_fn:
            try:
                return self._state_fn()
            except Exception:
                return None
        return self._resume_source_state

    SAMPLE_SIZE = 30

    def _sample(self, item_id):
        """Rastgele örnekleme (reservoir): devamda kaynak bunlarla sıranın aynı kalıp kalmadığını denetler."""
        if len(self._samples) < self.SAMPLE_SIZE:
            self._samples[self.consumed] = item_id
        elif random.randrange(self.consumed) < self.SAMPLE_SIZE:
            del self._samples[random.choice(list(self._samples))]
            self._samples[self.consumed] = item_id

    # --- iş yönetimi ---
    def cancel(self):
        self._cancel.set()

    def _unique_items(self):
        """Kaynaktan gelen kayıtları, iş içindeki mükerrerleri atlayarak üretir."""
        seen_ids: set[str] = set()
        start = self.position if self.target_kind == "db" else 0
        items = iter(self.source.fetch(self.req.query(), self.settings, self, start=start))
        while True:
            # iptal her kayıttan sonra etkili olsun (sayfa sonunu bekleme). Denetim sonraki kayıt istenmeden önce:
            # kaynağın verdiği her kayıt işlenir (kaynak durumu, verilen kayda kadar olanı anlatır)
            if self._cancel.is_set():
                raise Cancelled()
            try:
                item = next(items)
            except StopIteration:
                break
            self.consumed += 1
            item_id = self.source.item_id(item)
            if item_id and self.target_kind == "db":
                self._sample(item_id)
            if item_id and item_id in seen_ids:
                self.duplicates += 1
                continue
            if item_id:
                seen_ids.add(item_id)
            yield item_id, item

    def run(self):
        try:
            if self.target_kind == "db":
                self._run_db()
            else:
                self._run_file()
            self._finish("done")
        except Cancelled:
            if SHUTTING_DOWN.is_set() and self.target_kind == "db":
                # uygulama kapanıyor (yeniden başlatma / güncelleme): iş "durduruldu" değil, yazılanlara kadarki
                # konumuyla "running" kaydedilir; açılışta resume_interrupted_jobs kaldığı yerden sürdürür
                self.persist("running")
                return
            self._finish("cancelled")
        except (SourceError, DatabaseUnavailable) as e:
            # Veritabanı işinde kaynak/bağlantı hatası: yazılanlar korunur, kaldığı yerden sürdürülebilir
            self.error_detail = getattr(e, "detail", None)
            self.limited = bool(getattr(e, "limited", False))
            self.retry_at = getattr(e, "retry_at", None)
            if self.retry_at and self.source.daily_budget:
                self.limited = True
            self._finish("interrupted" if self.target_kind == "db" else "error", str(e))
        except Exception as e:  # beklenmeyen hata: sade mesaj, teknik ayrıntı günlüğe
            self.error_detail = f"{type(e).__name__}: {e}"
            self._finish("error", UNEXPECTED_ERROR)

    def persist(self, state: str | None = None) -> None:
        """Veritabanı işinin ilerlemesini kalıcı olarak yazar (kesintiden devam için)."""
        if self.target_kind != "db" or not db.configured:
            return
        try:
            db.save_job(self.id, "search_db", self.req.model_dump(mode="json"), state or self.state,
                        {"search_id": self.search_id, "position": self.position, "written": self.written,
                         "new_records": self.new_records, "total": self.total, "target": self.target,
                         "excluded": self.excluded, "limited": self.limited, "retry_at": self.retry_at,
                         "source_state": self._committed_state, "samples": {str(k): v for k, v in self._samples.items()}},
                        self.error)
        except Exception as e:
            print(f"İş durumu kaydedilemedi: {e}", flush=True)

    def _run_file(self):
        r, source = self.req, self.source
        partial = self.path.with_suffix(".part")
        used_keys: set[str] = set()
        try:
            with open(partial, "w", encoding="utf-8") as fh:
                fh.write(f"% Kasghar · Kaynak: {source.name}\n"
                         f"% Sorgu: {r.keywords}\n"
                         f"% Yıl aralığı: {r.from_year or '-'} – {r.to_year or '-'}\n"
                         f"% Oluşturulma: {time.strftime('%Y-%m-%d %H:%M')}\n\n")
                for _, item in self._unique_items():
                    fh.write(source.to_bibtex(item, used_keys) + "\n")
                    self.written += 1
            os.replace(partial, self.path)
            if save_target() in ("folder", "both"):
                try:
                    self.saved_to = export_dir.save(self.filename, self.path.read_bytes())
                except OSError as e:
                    self.status(f"Kayıt klasörüne yazılamadı: {e}")
        finally:
            partial.unlink(missing_ok=True)

    def _run_db(self):
        """Kayıtları veritabanına yazar. Her DB_COMMIT_EVERY kayıtta bir işlenir;
        iptal veya hata durumunda o ana kadar kaydedilenler korunur."""
        r, source = self.req, self.source
        used_keys: set[str] = set()
        status, error = "error", None
        with db.connect() as conn:
            if self.resume_search_id:  # kesintiden devam: aynı aramaya yazmaya devam et
                self.search_id = self.resume_search_id
                conn.execute("UPDATE searches SET status = 'running' WHERE id = %s", (self.search_id,))
                self.written = db.search_record_count(conn, self.search_id)
                conn.commit()
            else:
                self.search_id = db.create_search(conn, source.id, r.keywords, r.from_year,
                                                  r.to_year, r.max_results, r.options,
                                                  r.fingerprint(), r.since)
            self.persist("running")
            buffer: list = []

            def flush():  # tamponu toplu yaz (db.save_records)
                if buffer:
                    new, linked = db.save_records(conn, self.search_id, source.id, buffer)
                    self.new_records += new
                    self.written += linked
                    buffer.clear()
            try:
                for item_id, item in self._unique_items():
                    meta, bibtex, identifiers, keys = catalog.derive(source.id, item, used_keys)
                    if r.criteria:  # literatür taraması: uygunluk ölçütleri
                        why = criteria.reject(meta, keys, r.criteria, r.criteria_skip)
                        if why:
                            self.excluded[why] = self.excluded.get(why, 0) + 1
                            continue
                    buffer.append((item_id, item, meta, bibtex, identifiers, keys))
                    if len(buffer) >= DB_COMMIT_EVERY:
                        flush()
                        conn.commit()
                        self.position = self.consumed  # kaydedilenlere kadar ilerle
                        self._committed_state = self.source_state()  # yazılanlara karşılık gelen kaynak durumu
                        self.persist("running")
                flush()
                conn.commit()
                self.position = self.consumed
                self._committed_state = self.source_state()  # yazılanlara karşılık gelen kaynak durumu
                status = "done"
            except Cancelled:
                status = "cancelled"
                raise
            except (SourceError, DatabaseUnavailable) as e:
                status, error = "interrupted", str(e)
                raise
            except Exception as e:
                error = str(e)
                raise
            finally:
                # Veritabanı hatası işlemi bozduysa geri al; aksi halde (iptal,
                # kaynak hatası) o ana kadar yazılanları koru
                if conn.info.transaction_status == psycopg.pq.TransactionStatus.INERROR:
                    conn.rollback()
                else:
                    try:  # iptal / kaynak hatası: alınmış ama yazılmamış kayıtlar da kaydedilsin
                        flush()
                        conn.commit()
                        self.position = self.consumed
                        self._committed_state = self.source_state()  # yazılanlara karşılık gelen kaynak durumu
                    except Exception as e:
                        print(f"Kalan kayıtlar yazılamadı: {e}", flush=True)
                        conn.rollback()
                # yazılan = aramaya bağlı tekil kayıt. Sürdürmede kaynak önceki kayıtları yeniden verebilir
                # (ör. sıra değişti); sayaç onları ikinci kez saymasın (PRISMA'da "belirlenen" sayısı buradan gelir)
                if conn.info.transaction_status != psycopg.pq.TransactionStatus.INERROR:
                    try:
                        self.written = db.search_record_count(conn, self.search_id)
                    except Exception as e:
                        print(f"Arama kayıt sayısı alınamadı: {e}", flush=True)
                        conn.rollback()
                # Tamamlanmış: tüm sonuçlar alındı (sınır veya iptal yüzünden eksik değil)
                complete = status == "done" and self.target == self.total
                db.finish_search(conn, self.search_id, status, self.total,
                                 self.written, self.new_records, error, complete)
        try:
            db.reconcile_works()  # eşzamanlı kayıtlarda aynı kimlikli eserleri birleştir
        except Exception as e:
            print(f"Eser birleştirme başarısız: {e}", flush=True)
        try:  # Retraction Watch dökümü yüklüyse bu aramanın kayıtlarını geri çekme / düzeltme bildirimleriyle eşleştir
            if self.search_id:
                retraction_watch.apply(db, db.records_of_searches([self.search_id]))
        except Exception as e:
            print(f"Retraction Watch eşleştirmesi başarısız: {e}", flush=True)

    def _finish(self, state, error=None):
        with self._lock:
            self.state, self.error = state, error
            self.status_text = None
            self.finished_at = time.monotonic()
        self.persist(state)
        if state == "interrupted" and self.retry_at and not self.limited:
            schedule_auto_resume(self.id, self.retry_at)
        where = "veritabanı" if self.target_kind == "db" else ".bib dosyası"
        label = f"{self.source.name}: “{self.req.keywords}” → {where}"
        details = {"job": self.id, "source": self.source.id, "keywords": self.req.keywords,
                   "technical_detail": getattr(self, "error_detail", None),
                   "from_year": self.req.from_year, "to_year": self.req.to_year, "written": self.written,
                   "new_records": self.new_records, "total": self.total, "search_id": self.search_id}
        if state == "done":
            log_event("events", "search_done", f"{label}: {self.written} kayıt"
                      + (f" ({self.new_records} yeni)" if self.target_kind == "db" else ""), details)
        elif state == "cancelled":
            log_event("events", "search_cancelled", f"{label}: iptal edildi ({self.written} kayıt)", details, "warn")
        else:
            log_event("download_errors", "search_" + state, f"{label}: {error}", details,
                      "warn" if state == "interrupted" else "error")
            log_event("events", "search_" + state, f"{label}: "
                      + ("yarım kaldı, sürdürülebilir" if state == "interrupted" else "hata ile bitti"), details,
                      "warn" if state == "interrupted" else "error")
        if state != "done":
            self.path.unlink(missing_ok=True)

    def snapshot(self) -> dict:
        with self._lock:
            now = self.finished_at or time.monotonic()
            elapsed = now - self.started
            eta = None
            if self.state == "running" and 0 < self.done < self.target and self.pages:
                # Süreyi kayıt sayısından çok istek sayısı belirler: sayfa başına tahmin
                per_page = (self.last_update - self.started) / self.pages
                pages_left = -(-(self.target - self.done) // self.source.page_size)
                eta = max(0.0, per_page * pages_left - (now - self.last_update))
            return {
                "id": self.id, "source": self.source.id, "state": self.state,
                "total": self.total, "target": self.target, "done": self.done,
                "written": self.written, "duplicates": self.duplicates,
                "status": self.status_text, "error": self.error,
                "elapsed": elapsed, "eta": eta, "filename": self.filename,
                "target_kind": self.target_kind, "new_records": self.new_records,
                "search_id": self.search_id, "saved_to": self.saved_to,
                "resumable": self.target_kind == "db" and self.state in ("interrupted", "cancelled"),
                "resumed": self.resumed, "position": self.position, "excluded": dict(self.excluded),
                "limited": self.limited, "retry_at": self.retry_at,
            }


jobs: dict[str, Job] = {}
jobs_lock = threading.Lock()


def purge_old_jobs():
    now = time.monotonic()
    with jobs_lock:
        for job_id, job in list(jobs.items()):
            if job.finished_at and now - job.finished_at > JOB_TTL:
                job.path.unlink(missing_ok=True)
                del jobs[job_id]


def get_job(job_id: str) -> Job:
    job = jobs.get(job_id)
    if not job:
        raise HTTPException(404, "İş bulunamadı (süresi dolmuş olabilir).")
    return job


def save_target() -> str:
    return settings_store.get(GENERAL.id).get("save_target") or "browser"


_auto_resume_timers: dict[str, threading.Timer] = {}


def schedule_auto_resume(job_id: str, at: float) -> None:
    """Kaynağın bildirdiği yeniden deneme anında yarım kalan işi kendiliğinden sürdürür (AUTO_RETRY_MAX'a kadar).
    O anda iş hâlâ yarım ve aynı ana planlıysa sürdürülür; bu arada elle sürdürüldüyse bir şey yapılmaz."""
    def fire():
        _auto_resume_timers.pop(job_id, None)
        old = jobs.get(job_id)
        if old and old.state == "running":
            return
        try:
            row = db.get_job(job_id)
        except DatabaseUnavailable:
            return
        if not row or row["state"] != "interrupted" or abs(((row["progress"] or {}).get("retry_at") or 0) - at) > 1:
            return
        parent = getattr(old, "parent_multi", None)
        job = _resume_search(job_id)
        if parent:
            job.parent_multi = parent
        print(f"Bekleme bitti, iş sürdürülüyor: {job_id}", flush=True)
    cancel_auto_resume(job_id)
    timer = threading.Timer(max(0.0, at - time.time()), fire)
    timer.daemon = True
    _auto_resume_timers[job_id] = timer
    timer.start()


def cancel_auto_resume(job_id: str) -> None:
    timer = _auto_resume_timers.pop(job_id, None)
    if timer:
        timer.cancel()


def resume_blocked(retry_at: float | None) -> str | None:
    """Kaynak henüz istek kabul etmiyorsa sürdürmeyi engelleyen açıklama."""
    left = (retry_at or 0) - time.time()
    if left <= 0:
        return None
    hours = left / 3600
    when = f"yaklaşık {hours:.1f} saat".replace(".", ",") if hours >= 1 else f"yaklaşık {left / 60:.0f} dakika"
    return f"Kaynak henüz yeniden istek kabul etmiyor; {when} sonra sürdürülebilir."


def _resume_search(job_id: str) -> "Job":
    """Yarım kalan veritabanı işini kaldığı yerden sürdürür (bellekte veya jobs tablosunda)."""
    cancel_auto_resume(job_id)
    old = jobs.get(job_id)
    if old:
        req, progress = old.req, {"search_id": old.search_id, "position": old.position, "written": old.written,
                                  "new_records": old.new_records, "excluded": old.excluded,
                                  "source_state": old._committed_state, "samples": old._samples}
    else:
        row = db.get_job(job_id)
        req, progress = SearchRequest(**row["params"]), row["progress"]
    return _start_search_job(req, job_id, progress)


def _start_search_job(req: "SearchRequest", job_id: str | None = None, resume: dict | None = None) -> "Job":
    with jobs_lock:
        job = Job(req, settings_store.effective(req.source_obj), job_id, resume)
        jobs[job.id] = job
    threading.Thread(target=job.run, daemon=True).start()
    return job


# --------------------------------------------------------------------------- #
# Veritabanı: kayıt listesi ve ayrıntı
# --------------------------------------------------------------------------- #
def _db_call(fn, *args):
    try:
        return fn(*args)
    except DatabaseUnavailable as e:
        raise HTTPException(503, str(e))
    except query_lang.QueryError as e:
        raise HTTPException(422, f"Arama sorgusu hatalı: {e}")


def record_filter(q: str | None = Query(None, max_length=200),
                  search_id: int | None = None,
                  research_id: int | None = None,
                  research_included: bool = False,
                  collection_id: int | None = None,
                  year_from: int | None = Query(None, ge=0, le=3000),
                  year_to: int | None = Query(None, ge=0, le=3000),
                  type: list[str] = Query([]),
                  design: list[str] = Query([]),
                  lang: list[str] = Query([]),
                  source: list[str] = Query([]),
                  rel: list[str] = Query([]),
                  tag: list[str] = Query([]),
                  exclude: list[str] = Query([]),
                  has_abstract: bool = False,
                  min_cited: int | None = Query(None, ge=1, le=10 ** 8),
                  lang_check: str | None = Query(None, max_length=20),
                  missing: str | None = Query(None, max_length=20),
                  fulltext: bool = False) -> RecordFilter:
    """Liste, kimlik ve dışa aktarma isteklerinde ortak filtre parametreleri.
    q: sorgu dili (query.py); fulltext: yalnızca tam metni olan eserler; exclude: hariç tutulan ilişki
    kümeleri (ör. preprint, retracted); has_abstract: özeti olanlar; min_cited: en az atıf."""
    return RecordFilter(q=(q or "").strip() or None, search_id=search_id,
                        research_id=research_id, research_included=research_included,
                        collection_id=collection_id, year_from=year_from, year_to=year_to,
                        types=tuple(type), designs=tuple(design), languages=tuple(lang), sources=tuple(source),
                        fulltext_only=fulltext, relations=tuple(rel), tags=tuple(tag), exclude=tuple(exclude),
                        has_abstract=has_abstract, min_cited=min_cited,
                        lang_check=lang_check if lang_check in LANG_CHECKS else None,
                        missing=missing if missing in MISSING_FILTERS else None)


def load_type_overrides():
    try:
        pubtypes.OVERRIDES = db.type_overrides()
    except DatabaseUnavailable:
        pass


# --------------------------------------------------------------------------- #
# Tablo bakımı (Admin > Ayarlar > Bakım): büyük silme / içe aktarmalardan sonra kendiliğinden
# --------------------------------------------------------------------------- #
AUTO_MAINTAIN_ROWS = 1000  # bu kadar kayıt silinir veya eklenirse bakım arka planda başlar
# 4.4.28 kontrol noktasında çıkarılan eserler: çalışma tablosu küçülür ama silinen satırlar dizinde kalır (13 bin eserlik
# havuz 327 MB'tı; havuzu okuyan her sorgu 1,3 milyon ölü satıra uğruyordu) ve istatistikler eskir
CHECKPOINT_TABLES = ["research_pool", "research_removed", "research_decisions"]


@task("maintenance")
def _task_maintenance(params, progress, cancelled, state):
    r = db.vacuum(params.get("tables"), progress)
    info = {"at": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "reason": params.get("reason") or "elle", **r}
    db.set_state("table_maintenance", json.dumps(info))
    log_event("events", "table_maintenance", f"Tablo bakımı tamamlandı ({params.get('reason') or 'elle'}; {r['seconds']} sn)", info)
    return {**r, "summary": f"Tablo bakımı tamamlandı ({r['tables']} tablo, {r['seconds']} sn)."}


def auto_maintain(reason: str, rows: int, tables: list[str] | None = None, unit: str = "kayıt") -> None:
    """Büyük veri değişikliğinden sonra tablo bakımını arka planda başlatır (zaten sürüyorsa yenisi açılmaz).
    tables: yalnızca bu tablolar (yoksa db.MAINTAIN_TABLES)."""
    if rows >= AUTO_MAINTAIN_ROWS:
        try:
            _start_task("maintenance", {"reason": f"{reason} ({rows} {unit})", **({"tables": tables} if tables else {})},
                        detail=reason)
        except Exception as e:
            print(f"Otomatik tablo bakımı başlatılamadı: {e}", flush=True)


def _deliver(data: bytes, name: str, mime: str, count: int) -> Response:
    """Dışa aktarılan dosyayı ayara göre tarayıcıya gönderir ve/veya kayıt klasörüne yazar.
    Yalnızca klasör seçiliyse JSON döner ({saved_to, count})."""
    target = save_target()
    headers = {"X-Record-Count": str(count)}
    if target in ("folder", "both"):
        try:
            saved = export_dir.save(name, data)
        except OSError as e:
            raise HTTPException(500, f"Kayıt klasörüne yazılamadı: {e}")
        if target == "folder":
            return Response(json.dumps({"saved_to": saved, "count": count, "filename": name}),
                            media_type="application/json", headers=headers)
        headers["X-Saved-To"] = urllib.parse.quote(saved)
    headers["Content-Disposition"] = f'attachment; filename="{name}"'
    return Response(data, media_type=mime, headers=headers)


def _deliver_file(path: Path, name: str, mime: str, count: int) -> Response:
    """3.2.1 _deliver'ın diskteki dosya hâli (büyük dışa aktarma belleğe alınmaz). Dosya gönderildikten sonra silinir."""
    from fastapi.responses import FileResponse
    from starlette.background import BackgroundTask
    target = save_target()
    headers = {"X-Record-Count": str(count)}
    drop = BackgroundTask(lambda: path.unlink(missing_ok=True))
    if target in ("folder", "both"):
        try:
            saved = export_dir.save_file(name, path)
        except OSError as e:
            path.unlink(missing_ok=True)
            raise HTTPException(500, f"Kayıt klasörüne yazılamadı: {e}")
        if target == "folder":
            path.unlink(missing_ok=True)
            return Response(json.dumps({"saved_to": saved, "count": count, "filename": name}),
                            media_type="application/json", headers=headers)
        headers["X-Saved-To"] = urllib.parse.quote(saved)
    return FileResponse(path, media_type=mime, filename=name, headers=headers, background=drop)


def _no_running_jobs():
    busy = [j for j in jobs.values() if j.state == "running"] + \
           [j for j in fetch_jobs.values() if j.state == "running"] + \
           [j for j in enrich_jobs.values() if j.state == "running"] + \
           [j for j in scan_jobs.values() if j.state == "running"]
    if busy:
        raise HTTPException(409, "Arka planda süren işlemler var; bitmesini bekleyin veya durdurun.")


def reconcile_after_import():
    try:
        db.reconcile_works()
    except Exception as e:
        print(f"Eser eşitleme başarısız: {e}", flush=True)


def _fulltext_capacity() -> int:
    return (settings_store.get(FULLTEXT.id).get("capacity_gb") or FULLTEXT_CAPACITY_GB) * 1024 ** 3


def _ft_name(record_id: int, ext: str) -> str:
    """Tam metin dosya adı: makale başlığı (aynı ad varsa _DOI eki)."""
    info = db.work_title_doi(record_id)
    return title_filename(info.get("title"), ext, info.get("doi"), record_id, db.fulltext_name_taken)


def _attach_pdf(record_id: int, filename: str, data: bytes, origin: str, info: dict | None = None) -> dict:
    """PDF'i kayda bağlar. Aynı eserde aynı dosya varsa yeniden eklemez. info: önceden okunmuş extract_pdf sonucu."""
    try:
        info = info or extract_pdf(data)
    except FulltextError as e:
        return {"status": "error", "message": str(e)}
    existing = db.fulltext_by_sha(record_id, hashlib.sha256(data).hexdigest())
    if existing:
        return {"status": "exists", "record_id": record_id, "fulltext": existing}
    try:
        filename = _ft_name(record_id, ".pdf")
        saved = fulltext_store.save(record_id, filename, data, _fulltext_capacity())
    except FulltextError as e:
        return {"status": "error", "message": str(e)}
    row = db.add_fulltext(record_id, saved, "pdf", origin, filename, info["pages"], info["text"])
    return {"status": "added", "record_id": record_id, "fulltext": row,
            "text_chars": len(info["text"]), "doi": info["doi"]}


def _attach_text(record_id: int, filename: str, text: str, origin: str, license_: str | None) -> dict:
    """Düz metin tam metni (ör. PMC BioC) kayda bağlar."""
    data = text.encode("utf-8")
    existing = db.fulltext_by_sha(record_id, hashlib.sha256(data).hexdigest())
    if existing:
        return {"status": "exists", "record_id": record_id}
    try:
        filename = _ft_name(record_id, ".txt")
        saved = fulltext_store.save(record_id, filename, data, _fulltext_capacity())
    except FulltextError as e:
        return {"status": "error", "message": str(e)}
    db.add_fulltext(record_id, saved, "txt", origin, filename, None, text, license_)
    return {"status": "added", "record_id": record_id}


MAX_FETCH_WORKS = None  # sınır yok: iş kalıcıdır, kesilirse kaldığı yerden sürer
fetch_jobs: dict[str, FetchJob] = {}
# --------------------------------------------------------------------------- #
# Eksik metadatayı tamamlama (enrich.py)
# --------------------------------------------------------------------------- #
MAX_ENRICH_WORKS = 100_000  # pratikte sınırsız: iş kalıcıdır, kesilirse kaldığı yerden sürer
enrich_jobs: dict[str, EnrichJob] = {}


# --------------------------------------------------------------------------- #
# Günlük
# --------------------------------------------------------------------------- #
def log_event(category: str, action: str, message: str, details: dict | None = None,
              level: str = "info") -> None:
    """Günlüğe yazar; günlük yazılamasa bile asıl işlem etkilenmez."""
    if not db.configured:
        return
    try:
        db.log(category, action, message, details, level)
    except Exception as e:
        print(f"Günlüğe yazılamadı: {e}", flush=True)


# --------------------------------------------------------------------------- #
# Taramalar: mükerrer kayıtlar ve yayın ilişkileri (yalnızca düğmeyle; ağır işler)
# --------------------------------------------------------------------------- #
class ScanJob:
    """Arka plan görevi (mükerrer kayıt / ilişki taraması, içe aktarma): ilerleme (aşama, işlenen,
    toplam), iptal, sonuç. Hakkında penceresindeki arka plan işleri listesinde görünür."""
    LABELS = {"duplicates": "Mükerrer kayıt taraması", "relations": "İlişki taraması",
              "import_metadata": "Metaveri içe aktarma", "import_pdfs": "PDF içe aktarma",
              "link_all": "Tüm önerileri bağlama", "citations": "Atıf ağı taraması",
              "citation_import": "Atıf ağından kayıt ekleme", "refresh_searches": "Kayıtlı aramaları güncelleme",
              "maintenance": "Tablo bakımı",
              "multi_search": "Literatür taraması", "retraction_watch": "Retraction Watch güncelleme",
              "enrich_ids": "Kimlik ve kurum bilgilerini tamamlama",
              "lang_detect": "Dil tespiti ve doğrulaması", "lang_votes": "Dil tespiti: hızlı modeller", "research_prep": "Araştırmanın ön işlemi",
              "search_index": "Arama dizini (anahtar kelime taraması)", "research_files": "Tam metin dosyalarını eşleştirme",
              "ai_screen": "Yapay zekâ tarama önerileri", "charms": "Veri çıkarımı (CHARMS)", "ref_files": "Kaynakların tam metinleri",
              "ref_match": "Tam metinlerin yapay zekâyla eşleştirilmesi", "ref_scores": "Kaynak puanları",
              "writing": "Makale yazımı", "cite_check": "Atıf denetimi", "rob_ai": "Yanlılık riski: yapay zekâ önerisi", "ai_judge": "Yapay zekâ karar önerileri",
              "topic_sim": "Konu benzerliği (yapay zekâ)", "kw_rank": "Bilgisiz eserlerin sıralaması (anahtar kelime taraması)", "backup": "Yedek alma", "restore": "Yedekten geri yükleme",
              "quality_report": "Veri kalitesi raporu", "library_index": "Kütüphane arama dizini", "library_ai": "Kütüphane: yapay zekâ (özet, veri çıkarımı, rapor, çeviri, anlamsal dizin)"}
    LINKS = {"duplicates": "/duplicates", "relations": "/relations", "import_metadata": "/library", "import_pdfs": "/library",
             "link_all": "/duplicates#merged", "citations": "/citations", "citation_import": "/citations",
             "refresh_searches": "/library", "maintenance": "/admin#maintenance/tables",
             "multi_search": "/", "retraction_watch": "/relations",
             "enrich_ids": "/library", "lang_detect": "/language", "lang_votes": "/language",
             "research_prep": "/research", "search_index": "/research",
             "research_files": "/research", "ai_screen": "/research", "charms": "/research", "ref_files": "/research", "ref_match": "/research", "ref_scores": "/research", "writing": "/research", "cite_check": "/research", "rob_ai": "/research", "topic_sim": "/research", "kw_rank": "/research", "backup": "/admin#data/backup", "restore": "/admin#data/backup",
             "ai_judge": "/research", "quality_report": "/library", "library_index": "/admin#maintenance/search-index", "library_ai": "/library"}

    def __init__(self, kind: str, fn, log: bool = True, detail: str | None = None,
                 persist: dict | None = None, job_id: str | None = None, task_state: dict | None = None):
        self.id, self.kind, self.fn, self.log, self.detail = job_id or uuid.uuid4().hex, kind, fn, log, detail
        self.state, self.stage, self.done, self.total = "running", "Başlıyor", 0, 0
        self.result, self.error = None, None
        self.started, self.finished = time.monotonic(), None
        self._eta = EtaMeter()  # kalan süre (aşama, toplam değişince yeniden ölçülür)
        self._cancel = threading.Event()
        # Kalıcı görev (veri yazan işler): jobs tablosuna "task:<tür>" olarak yazılır; uygulama yeniden
        # başlarsa resume_interrupted_jobs kaldığı yerden (task_state) sürdürür
        self.persist, self.task_state, self._saved = persist, task_state if task_state is not None else {}, 0.0
        # geçen süre sürdürmeler boyunca birikir (task_state._elapsed): yeniden başlatmada sıfırlanmaz, kapalı
        # kalınan süre sayılmaz (eskiden süre son sürdürmeden ölçülüyordu)
        self.elapsed_before = float(self.task_state.get("_elapsed") or 0)
        self._save()

    def elapsed(self) -> float:
        return getattr(self, "elapsed_before", 0.0) + ((self.finished or time.monotonic()) - self.started)

    def _save(self, force: bool = True):
        if not self.persist or (not force and time.monotonic() - self._saved < 3):
            return
        self._saved = time.monotonic()
        self.task_state["_elapsed"] = round(self.elapsed(), 1)
        try:
            db.save_job(self.id, "task:" + self.kind, self.persist, self.state,
                        {"stage": self.stage, "done": self.done, "total": self.total, "state": self.task_state,
                         "result": self.result if self.state != "running" else None}, self.error)
        except Exception as e:  # kalıcılık işi durdurmasın
            print(f"Görev durumu kaydedilemedi ({self.kind}): {e}", flush=True)

    def progress(self, stage, done, total):
        # Yeni aşama (ör. "Mükerrer kayıt taraması · …" → başka adım), yeni toplam veya geri sayım: kalan süre
        # bu andan itibaren ölçülür (toplam geçen süreyle hesaplamak önceki adımların süresini de katıyordu)
        self._eta.observe(done, total, restart=stage.split(" · ")[0] != (self.stage or "").split(" · ")[0])
        self.stage, self.done, self.total = stage, done, total
        self._save(force=False)

    def run(self):
        try:   # başlangıç günlüğü de içeride: buradaki hata işi "running" bırakmasın
            if self.log:
                log_event("scans", f"{self.kind}_scan_started", f"{self.LABELS[self.kind]} başladı")
            self.result = self.fn(self.progress, self._cancel.is_set)
            self.state = "cancelled" if (self.result or {}).get("cancelled") else "done"
        except HTTPException as e:
            self.state, self.error = "error", str(e.detail)
        except Exception as e:
            self.state, self.error = "error", f"{type(e).__name__}: {e}"
        self.finished = time.monotonic()
        self._save()
        if self.persist and self.state != "error":  # içe aktarma için saklanan dosyalar
            for f in _task_files(self.persist.get("params") or {}):
                Path(f).unlink(missing_ok=True)
        if not self.log:
            return
        took = f"{self.elapsed():.1f} sn"
        if self.state == "done":
            log_event("scans", f"{self.kind}_scan_done", f"{self.LABELS[self.kind]} tamamlandı ({took})",
                      {**(self.result or {}), "duration_s": round(self.elapsed(), 1)})
        else:
            log_event("scans", f"{self.kind}_scan_{self.state}",
                      f"{self.LABELS[self.kind]}: {'durduruldu' if self.state == 'cancelled' else 'hata'} ({took})",
                      {"error": self.error}, "warn" if self.state == "cancelled" else "error")

    def snapshot(self) -> dict:
        end = self.finished or time.monotonic()
        elapsed = self.elapsed()
        eta = self._eta.eta(self.done, self.total, end) if self.state == "running" else None
        return {"id": self.id, "kind": self.kind, "state": self.state, "stage": self.stage, "done": self.done,
                "total": self.total, "elapsed": elapsed, "eta": eta, "result": self.result, "error": self.error,
                "label": self.LABELS[self.kind], "link": self.LINKS[self.kind], "detail": self.detail}


scan_jobs: dict[str, ScanJob] = {}


def _start_scan(kind: str, fn, log: bool = True, detail: str | None = None, single: bool = True,
                persist: dict | None = None, job_id: str | None = None, task_state: dict | None = None) -> dict:
    running = next((j for j in scan_jobs.values() if j.kind == kind and j.state == "running"), None)
    if running and single:
        return running.snapshot()
    job = ScanJob(kind, fn, log, detail, persist, job_id, task_state)
    scan_jobs[job.id] = job
    threading.Thread(target=job.run, daemon=True).start()
    return job.snapshot()
