"""
PostgreSQL deposu: aramalar, kayıtlar, eserler ve mükerrer kayıt yönetimi.

Tablolar:
  searches            yapılan her veritabanı kaydı işlemi (sorgu, parmak izi,
                      durum, sayılar, tamamlanıp tamamlanmadığı)
  records             kaynağa göre benzersiz kayıtlar (UNIQUE source + source_id;
                      Crossref: DOI, PubMed: PMID); ham veri, özet ve BibTeX
  search_records      hangi kaydın hangi aramalarda geldiği
  works               eser: aynı yayının farklı kaynaklardaki kayıtlarını bir araya
                      toplar (records.work_id). Tek kayıtlı eserler de vardır.
  record_identifiers  kayıtların eşleştirme kimlikleri (doi, pmid, pmcid…)
  not_duplicates      "aynı eser değil" olarak işaretlenen kayıt çiftleri
                      (otomatik bağlama ve öneriler bunlara uyar)
  fulltexts           tam metin dosyaları (fulltext.py)
  app_state           tek seferlik bakım işlerinin durumu

Kurallar:
- Aynı kaynaktan gelen aynı kayıt (source_id) yeni satır açmaz, güncellenir.
- Aynı kimliği (DOI, PMID, PMCID) taşıyan kayıtlar, kaynak fark etmeksizin
  aynı esere otomatik bağlanır; kayıtlar silinmez, bağ çözülebilir.
- Benzer başlıklı kayıtlar yalnızca öneri olarak sunulur (suggestions).
- Liste, filtre sayıları ve dışa aktarma eser başına tek satırdır.

DATABASE_URL ortam değişkeni tanımlı değilse veritabanı özellikleri kapalıdır.
"""

from __future__ import annotations

import datetime
import hashlib
import json
import os
import re
import threading
import time
import uuid
from contextlib import contextmanager
from dataclasses import dataclass

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool, PoolTimeout

import dup_lsh
import dup_prob
import query as query_lang
from lang import record_language

SCHEMA = """
CREATE TABLE IF NOT EXISTS searches (
    id            BIGSERIAL PRIMARY KEY,
    source        TEXT NOT NULL,
    keywords      TEXT NOT NULL,
    from_year     INT,
    to_year       INT,
    max_results   INT,
    options       JSONB NOT NULL DEFAULT '{}',
    status        TEXT NOT NULL DEFAULT 'running',  -- running | done | cancelled | error
    error         TEXT,
    total_results INT,
    saved_count   INT NOT NULL DEFAULT 0,
    new_count     INT NOT NULL DEFAULT 0,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    finished_at   TIMESTAMPTZ
);

CREATE TABLE IF NOT EXISTS records (
    id           BIGSERIAL PRIMARY KEY,
    source       TEXT NOT NULL,
    source_id    TEXT NOT NULL,          -- kaynaktaki kimlik (Crossref: DOI, PubMed: PMID)
    doi          TEXT,
    entry_type   TEXT,                   -- BibTeX türü
    title        TEXT,
    authors      TEXT,                   -- liste görünümü için "Ad Soyad; ..."
    year         INT,
    container    TEXT,                   -- dergi / kitap / bildiri adı
    citation_key TEXT,
    bibtex       TEXT NOT NULL,
    meta         JSONB NOT NULL,         -- kaynaktan bağımsız özet üst veri
    raw          JSONB NOT NULL,         -- kaynaktan gelen ham kayıt
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (source, source_id)
);

CREATE TABLE IF NOT EXISTS search_records (
    search_id BIGINT NOT NULL REFERENCES searches(id) ON DELETE CASCADE,
    record_id BIGINT NOT NULL REFERENCES records(id) ON DELETE CASCADE,
    PRIMARY KEY (search_id, record_id)
);
CREATE INDEX IF NOT EXISTS search_records_record_idx ON search_records (record_id);

-- Sonradan eklenen sütunlar (mevcut veritabanları için)
ALTER TABLE records ADD COLUMN IF NOT EXISTS language TEXT;  -- '' = belirlenemedi

-- Tam metin dosyaları (fulltext.py): dosyanın kendisi FULLTEXT_DIR altında durur
CREATE TABLE IF NOT EXISTS fulltexts (
    id          BIGSERIAL PRIMARY KEY,
    record_id   BIGINT NOT NULL REFERENCES records(id) ON DELETE CASCADE,
    path        TEXT NOT NULL UNIQUE,     -- FULLTEXT_DIR'e göre göreli yol
    kind        TEXT NOT NULL,            -- pdf | xml | html | txt …
    origin      TEXT,                     -- nereden geldi: pmc, upload, url …
    license     TEXT,
    size_bytes  BIGINT,
    sha256      TEXT,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS fulltexts_record_idx ON fulltexts (record_id);
ALTER TABLE fulltexts ADD COLUMN IF NOT EXISTS original_name TEXT;  -- yüklenen dosyanın adı
ALTER TABLE fulltexts ADD COLUMN IF NOT EXISTS pages INT;
ALTER TABLE fulltexts ADD COLUMN IF NOT EXISTS text TEXT;           -- tam metinde arama için

-- Eserler ve mükerrer kayıt yönetimi
CREATE EXTENSION IF NOT EXISTS pg_trgm;
CREATE TABLE IF NOT EXISTS works (
    id         BIGSERIAL PRIMARY KEY,
    manual     BOOLEAN NOT NULL DEFAULT false,   -- elle bağlanmış kayıt içeriyor
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
ALTER TABLE records ADD COLUMN IF NOT EXISTS work_id BIGINT REFERENCES works(id);
-- 4.4.31 INCLUDE (work_id): liste sayfası temsilci denetimi için tabloya gitmez (en yeni kayıtların çoğu eski eserlere
-- eklenmiş, temsilci değil; 50. sayfa için 316 bin satır rastgele okunuyordu: 29 sn → 1,6 sn)
CREATE INDEX IF NOT EXISTS records_created_w_idx ON records (created_at DESC, id DESC) INCLUDE (work_id);
DROP INDEX IF EXISTS records_created_idx;
-- 4.4.31 Kütüphane'de yıla / atıfa göre sıralama (iki yön; boşlar sonda): ORDER BY ... LIMIT dizinden erken durur.
-- Artan: (sütun, id) ileri; azalan (NULLS LAST): (sütun NULLS FIRST, id) geriye. Yıl dizini yıl süzgecine de yarar.
CREATE INDEX IF NOT EXISTS records_year_w_idx ON records (year, id) INCLUDE (work_id);
CREATE INDEX IF NOT EXISTS records_year_desc_w_idx ON records (year NULLS FIRST, id) INCLUDE (work_id);
DROP INDEX IF EXISTS records_year_idx;
DROP INDEX IF EXISTS records_year_id_idx;
DROP INDEX IF EXISTS records_year_desc_idx;
ALTER TABLE records ADD COLUMN IF NOT EXISTS norm_title TEXT;    -- karşılaştırma için başlık
ALTER TABLE records ADD COLUMN IF NOT EXISTS first_author TEXT;  -- karşılaştırma için ilk yazar
-- 4.4.26: eser başına kayıt kimlikleri (work_id, id) tablo okunmadan dizinden (index-only scan; p. adımının adayları,
-- havuz tetikleyicileri). Tek sütunlu records_work_idx'in yerini alır.
CREATE INDEX IF NOT EXISTS records_work_id_idx ON records (work_id, id);
DROP INDEX IF EXISTS records_work_idx;
-- Benzer başlık adayları bu üç anahtarla gruplanır (bkz. Database._suggestion_pairs)
DROP INDEX IF EXISTS records_norm_title_trgm;
CREATE INDEX IF NOT EXISTS records_author_year_idx ON records (first_author, year);  -- mükerrer tarama adayları
CREATE INDEX IF NOT EXISTS records_author_noyear_idx ON records (first_author) WHERE year IS NULL;  -- 3.1.6
CREATE INDEX IF NOT EXISTS records_relations_idx ON records (work_id) WHERE meta ? 'relations';  -- 3.1.6 ilişki taraması
CREATE INDEX IF NOT EXISTS records_norm_title_md5_idx ON records (md5(norm_title));  -- uzun başlıklar için özet
CREATE INDEX IF NOT EXISTS records_title_prefix_idx ON records (left(norm_title, 40));

CREATE TABLE IF NOT EXISTS record_identifiers (
    record_id BIGINT NOT NULL REFERENCES records(id) ON DELETE CASCADE,
    kind      TEXT NOT NULL,    -- doi | pmid | pmcid | …
    value     TEXT NOT NULL,    -- normalleştirilmiş değer
    PRIMARY KEY (record_id, kind)
);
CREATE INDEX IF NOT EXISTS record_identifiers_value_idx ON record_identifiers (kind, value);

CREATE TABLE IF NOT EXISTS not_duplicates (
    record_a   BIGINT NOT NULL REFERENCES records(id) ON DELETE CASCADE,
    record_b   BIGINT NOT NULL REFERENCES records(id) ON DELETE CASCADE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (record_a, record_b),
    CHECK (record_a < record_b)
);

-- Tekrarlanan arama tespiti
ALTER TABLE searches ADD COLUMN IF NOT EXISTS fingerprint TEXT;   -- kaynak + sorgu + filtreler
ALTER TABLE searches ADD COLUMN IF NOT EXISTS complete BOOLEAN NOT NULL DEFAULT false;
ALTER TABLE searches ADD COLUMN IF NOT EXISTS since DATE;         -- artımlı aramada başlangıç
CREATE INDEX IF NOT EXISTS searches_fingerprint_idx ON searches (fingerprint);

-- Kesintiye dayanıklı işler (veritabanına kayıt, tam metin indirme): uygulama yeniden
-- başlarsa "running" durumundaki işler kaldıkları yerden devam eder
CREATE TABLE IF NOT EXISTS jobs (
    id         TEXT PRIMARY KEY,
    kind       TEXT NOT NULL,              -- search_db | fulltext
    params     JSONB NOT NULL,
    state      TEXT NOT NULL,              -- running | done | cancelled | error | interrupted
    progress   JSONB NOT NULL DEFAULT '{}',
    error      TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS jobs_state_idx ON jobs (state, kind);

-- Günlük: silinen kayıtlar, önemli işlemler/hatalar, indirme hataları (Günlük sayfası)
CREATE TABLE IF NOT EXISTS activity_log (
    id       BIGSERIAL PRIMARY KEY,
    at       TIMESTAMPTZ NOT NULL DEFAULT now(),
    category TEXT NOT NULL,          -- deleted | events | download_errors
    level    TEXT NOT NULL DEFAULT 'info',  -- info | warn | error
    action   TEXT NOT NULL,          -- kısa işlem kodu (ör. records_deleted, job_finished)
    message  TEXT NOT NULL,
    details  JSONB NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS activity_log_cat_idx ON activity_log (category, at DESC);

-- Yayınlar arası ilişkiler (ön baskı ↔ yayımlanmış sürüm, düzeltme, geri çekme, endişe bildirimi,
-- yeni sürüm). Kayıt düzeyinde tutulur (eserler birleşip ayrılsa da bozulmaz); gösterim eser düzeyindedir.
-- earlier_id: ön baskı / özgün makale; later_id: yayımlanmış sürüm / bildirim. Karşı taraf veritabanında
-- yoksa o taraf NULL'dur ve external {doi, pmid} tutulur.
CREATE TABLE IF NOT EXISTS relations (
    id          BIGSERIAL PRIMARY KEY,
    kind        TEXT NOT NULL,          -- preprint | correction | retraction | concern | version
    earlier_id  BIGINT REFERENCES records(id) ON DELETE CASCADE,
    later_id    BIGINT REFERENCES records(id) ON DELETE CASCADE,
    external    JSONB,
    status      TEXT NOT NULL DEFAULT 'confirmed',  -- confirmed | suggested | dismissed
    origin      TEXT NOT NULL,          -- kaynağın kimliği (metadata), title (başlık eşleşmesi), manual
    score       REAL,
    evidence    JSONB NOT NULL DEFAULT '{}',
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    CHECK (earlier_id IS NOT NULL OR later_id IS NOT NULL)
);
CREATE UNIQUE INDEX IF NOT EXISTS relations_uniq ON relations
    (kind, COALESCE(earlier_id, 0), COALESCE(later_id, 0),
     COALESCE(external->>'doi', ''), COALESCE(external->>'pmid', ''));
CREATE INDEX IF NOT EXISTS relations_earlier_idx ON relations (earlier_id);
CREATE INDEX IF NOT EXISTS relations_later_idx ON relations (later_id);

-- Mükerrer kayıt taraması (Mükerrer kayıtlar > Mükerrer kayıtları tara) sonuçları: benzer başlıklı kayıt çiftleri.
-- Öneriler bu tablodan okunur; tarama yalnızca düğmeyle çalışır (ağır benzerlik hesabı).
-- Mükerrer kayıt taramasının ara sonuçları (kaldığı yerden sürdürmek için parça parça yazılır; tarama bitince
-- dup_pairs'e aktarılıp silinir). Kayıtlara yabancı anahtarla bağlı değil: tarama sırasında silinen kayıt
-- aktarımda atlanır.
CREATE TABLE IF NOT EXISTS dup_scan_rows (
    scan_key    TEXT NOT NULL,
    record_a    BIGINT NOT NULL,
    record_b    BIGINT NOT NULL,
    similarity  REAL NOT NULL,
    len         INTEGER NOT NULL,
    same_year   BOOLEAN,
    same_author BOOLEAN,
    PRIMARY KEY (scan_key, record_a, record_b)
);

CREATE TABLE IF NOT EXISTS dup_pairs (
    record_a    BIGINT NOT NULL REFERENCES records(id) ON DELETE CASCADE,
    record_b    BIGINT NOT NULL REFERENCES records(id) ON DELETE CASCADE,
    similarity  REAL NOT NULL,
    same_year   BOOLEAN NOT NULL,
    same_author BOOLEAN NOT NULL,
    score       REAL NOT NULL,
    PRIMARY KEY (record_a, record_b)
);

-- Elle / toplu düzeltmeler: kaynaktan gelen veriyi değiştirmeden üstüne uygulanır; kaynak
-- güncellemesi (yeniden arama, eksik metadata) düzeltmeyi ezmez. source_value: düzeltme anındaki
-- kaynak değeri ("kaynakta değişti" uyarısı için).
CREATE TABLE IF NOT EXISTS record_edits (
    record_id    BIGINT NOT NULL REFERENCES records(id) ON DELETE CASCADE,
    field        TEXT NOT NULL,
    value        JSONB,
    source_value JSONB,
    edited_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (record_id, field)
);

-- Sistematik derleme altyapısı (PRISMA 2020, PICOT, PROSPERO; review.py).
-- Arayüzü sonraki sürümde: derleme projeleri, kayıtların tarama kararları ve değerlendirmeler.
CREATE TABLE IF NOT EXISTS reviews (
    id          BIGSERIAL PRIMARY KEY,
    title       TEXT NOT NULL,
    kind        TEXT NOT NULL DEFAULT 'systematic',   -- systematic | scoping | narrative | prediction
    question    JSONB NOT NULL DEFAULT '{}',          -- PICOT: population, intervention, comparison, outcome, time
    protocol    JSONB NOT NULL DEFAULT '{}',          -- PROSPERO: registration (CRD…), url, date, status
    settings    JSONB NOT NULL DEFAULT '{}',
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS review_searches (      -- PRISMA "Identification": hangi aramalar
    review_id   BIGINT NOT NULL REFERENCES reviews(id) ON DELETE CASCADE,
    search_id   BIGINT NOT NULL REFERENCES searches(id) ON DELETE CASCADE,
    PRIMARY KEY (review_id, search_id)
);
CREATE TABLE IF NOT EXISTS review_records (       -- tarama aşaması ve kararlar (kayıt düzeyinde)
    review_id   BIGINT NOT NULL REFERENCES reviews(id) ON DELETE CASCADE,
    record_id   BIGINT NOT NULL REFERENCES records(id) ON DELETE CASCADE,
    stage       TEXT NOT NULL DEFAULT 'identified',  -- identified | title_abstract | full_text | included
    decision    TEXT,                                -- include | exclude | maybe
    reason      TEXT,                                -- dışlama gerekçesi (PRISMA)
    notes       TEXT,
    reviewer    TEXT,
    decided_at  TIMESTAMPTZ,
    PRIMARY KEY (review_id, record_id)
);
-- 4.4.5: eski assessments tablosu (kayıt düzeyinde, kullanılmadı) kaldırıldı; PROBAST: research_rob
DROP TABLE IF EXISTS assessments;

-- Atıf ağları (citations.py): kaynakça (geriye) ve atıf alanlar (ileriye) yönünde makale ağı
CREATE TABLE IF NOT EXISTS citation_networks (
    id             BIGSERIAL PRIMARY KEY,
    title          TEXT NOT NULL,
    root_node      TEXT,                 -- merkezdeki makalenin OpenAlex kimliği (W…)
    root_record_id BIGINT REFERENCES records(id) ON DELETE SET NULL,
    direction      TEXT NOT NULL,        -- ilk adımın yönü: backward | forward | both
    provider       TEXT NOT NULL DEFAULT 'openalex',
    search_id      BIGINT REFERENCES searches(id) ON DELETE SET NULL,  -- veritabanına eklenenler
    notes          TEXT,
    created_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at     TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS citation_nodes (
    network_id  BIGINT NOT NULL REFERENCES citation_networks(id) ON DELETE CASCADE,
    node        TEXT NOT NULL,           -- OpenAlex kimliği (W…) ya da yalnızca OpenCitations'ta olan için doi:…
    doi         TEXT,
    title       TEXT,
    year        INT,
    authors     TEXT,
    container   TEXT,
    type_label  TEXT,
    cited_by    INT,                     -- makaleye atıf yapan sayısı (OpenAlex)
    ref_count   INT,                     -- kaynakçasındaki makale sayısı (alt bağ sayısı)
    depth       INT NOT NULL,            -- merkeze en kısa uzaklık (0: merkez)
    expanded_backward TIMESTAMPTZ,       -- kaynakçası ağa eklendi
    expanded_forward  TIMESTAMPTZ,       -- atıf alanları ağa eklendi
    decision    TEXT,                    -- tarama kararı: include | exclude | maybe
    raw         JSONB,                   -- OpenAlex kaydı (veritabanına eklemek için; source = 'opencitations' ise OpenCitations Meta)
    added_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (network_id, node)
);
CREATE TABLE IF NOT EXISTS citation_edges (   -- citing makalesi cited makalesine atıf yapar
    network_id BIGINT NOT NULL REFERENCES citation_networks(id) ON DELETE CASCADE,
    citing     TEXT NOT NULL,
    cited      TEXT NOT NULL,
    PRIMARY KEY (network_id, citing, cited)
);
CREATE INDEX IF NOT EXISTS citation_edges_cited_idx ON citation_edges (network_id, cited);
CREATE TABLE IF NOT EXISTS citation_steps (   -- atıf taraması prosedür kaydı
    id         BIGSERIAL PRIMARY KEY,
    network_id BIGINT NOT NULL REFERENCES citation_networks(id) ON DELETE CASCADE,
    node       TEXT NOT NULL,
    direction  TEXT NOT NULL,            -- backward | forward
    depth      INT NOT NULL,             -- genişletilen düğümün derinliği
    found      INT,                      -- bulunan makale
    new_nodes  INT,                      -- ağa yeni eklenen
    in_db      INT,                      -- zaten veritabanında olan
    status     TEXT NOT NULL DEFAULT 'done',  -- done | cancelled | error
    error      TEXT,
    at         TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Liste ve süzgeçler için meta'dan türetilen sütunlar (JSON'u açmadan hızlı sayım ve süzme; 1.4.2)
ALTER TABLE records ADD COLUMN IF NOT EXISTS type_label TEXT;
ALTER TABLE records ADD COLUMN IF NOT EXISTS retracted BOOLEAN NOT NULL DEFAULT false;
ALTER TABLE records ADD COLUMN IF NOT EXISTS notice TEXT;
ALTER TABLE records ADD COLUMN IF NOT EXISTS is_preprint BOOLEAN NOT NULL DEFAULT false;
-- meta'dan türetilen özet var mı / atıf sayısı (JSONB'yi açmadan sayma ve süzme; NULL = henüz doldurulmadı,
-- açılış bakımı backfill_metric_columns ile parça parça doldurur, sorgular NULL'da meta'ya bakar)
ALTER TABLE records ADD COLUMN IF NOT EXISTS has_abstract BOOLEAN;
-- iki eksenli tür: type_label = yayın türü (biçim), design_label = çalışma türü (tasarım); güvenilirlik
ALTER TABLE records ADD COLUMN IF NOT EXISTS design_label TEXT;
ALTER TABLE records ADD COLUMN IF NOT EXISTS format_reliable BOOLEAN NOT NULL DEFAULT false;
ALTER TABLE records ADD COLUMN IF NOT EXISTS design_reliable BOOLEAN NOT NULL DEFAULT false;
CREATE INDEX IF NOT EXISTS records_design_label_idx ON records (design_label);
ALTER TABLE records ADD COLUMN IF NOT EXISTS cited_by INT;
-- 4.4.31 atfa göre sıralama (iki yön; yıl dizinleriyle aynı düzen)
CREATE INDEX IF NOT EXISTS records_cited_w_idx ON records (cited_by, id) INCLUDE (work_id);
CREATE INDEX IF NOT EXISTS records_cited_desc_w_idx ON records (cited_by NULLS FIRST, id) INCLUDE (work_id);
DROP INDEX IF EXISTS records_cited_id_idx;
DROP INDEX IF EXISTS records_cited_desc_idx;
CREATE INDEX IF NOT EXISTS records_type_label_idx ON records (type_label);
-- Veritabanı aramasının varsayılan alanları (ILIKE '%…%') için trigram dizinleri
CREATE INDEX IF NOT EXISTS records_title_trgm ON records USING gin (title gin_trgm_ops);
CREATE INDEX IF NOT EXISTS records_authors_trgm ON records USING gin (authors gin_trgm_ops);
CREATE INDEX IF NOT EXISTS records_container_trgm ON records USING gin (container gin_trgm_ops);
CREATE INDEX IF NOT EXISTS records_doi_trgm ON records USING gin (doi gin_trgm_ops);
CREATE INDEX IF NOT EXISTS records_pmid_trgm ON records USING gin ((meta->>'pmid') gin_trgm_ops);
CREATE INDEX IF NOT EXISTS relations_status_kind_idx ON relations (status, kind);
-- 4.1.9: işaret kümeleri (RELATION_SETS: geri çekilmiş, bildirim, ön baskı) için kısmi dizinler; yoksa her sayımda
-- tüm kayıtlar taranıyordu (2,6 milyon kayıtta İlişkiler özetinde ~4 sn, her onaydan sonra yeniden)
CREATE INDEX IF NOT EXISTS records_retracted_idx ON records (work_id) WHERE retracted;
-- 4.4.13 OpenCitations Index atıf sayıları (DOI başına; enrich_ids "occount"). Kaydın atıf sayısı (records.cited_by)
-- kaynağın bildirdiği sayı ile bunun en büyüğüdür (UPSERT_RECORD / UPDATE_DERIVED da buna bakar).
CREATE TABLE IF NOT EXISTS oc_citations (
    doi        TEXT PRIMARY KEY,
    count      INT,
    fetched_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
-- 4.4.12 türü güvenilir bilinmeyen eserler (api_ai_judge.PUBTYPE_WORKS): güvenilir türlü kaydı olan eserler
CREATE INDEX IF NOT EXISTS records_fmt_reliable_idx ON records (work_id) WHERE format_reliable;
CREATE INDEX IF NOT EXISTS records_notice_idx ON records (work_id) WHERE notice IS NOT NULL;
CREATE INDEX IF NOT EXISTS records_preprint_idx ON records (work_id) WHERE is_preprint;

-- Çöp kutusu (trash.py): silinen satırlar 30 gün saklanır ve geri yüklenebilir
CREATE TABLE IF NOT EXISTS trash (
    id         BIGSERIAL PRIMARY KEY,
    kind       TEXT NOT NULL,                -- works | search | network
    label      TEXT NOT NULL,
    summary    JSONB NOT NULL DEFAULT '{}',
    files      JSONB NOT NULL DEFAULT '[]',  -- çöp klasörüne taşınan tam metin dosyaları (göreli yollar)
    deleted_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    expires_at TIMESTAMPTZ NOT NULL
);
CREATE TABLE IF NOT EXISTS trash_rows (
    trash_id BIGINT NOT NULL REFERENCES trash(id) ON DELETE CASCADE,
    tbl      TEXT NOT NULL,
    data     JSONB NOT NULL
);
CREATE INDEX IF NOT EXISTS trash_rows_idx ON trash_rows (trash_id, tbl);

-- Yayın türü eşlemesinde elle yapılan değişiklikler (Admin > Ayarlar > Yayın türleri)
CREATE TABLE IF NOT EXISTS type_overrides (
    source       TEXT NOT NULL,
    source_label TEXT NOT NULL,     -- kaynağın Türkçe etiketi (meta.source_type)
    type_key     TEXT NOT NULL,     -- pubtypes.TYPES anahtarı
    updated_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (source, source_label)
);

-- Literatür taraması (çok kaynaklı eş zamanlı arama): her kaynak ayrı bir aramadır (searches),
-- bu satır onları bir arada tutar; summary PRISMA sayılarını içerir
CREATE TABLE IF NOT EXISTS multi_searches (
    id          BIGSERIAL PRIMARY KEY,
    keywords    TEXT NOT NULL,
    params      JSONB NOT NULL,              -- kaynaklar (ve kaynak sorguları), yıllar, ölçütler
    tag         TEXT,                        -- kayıtlara eklenen çalışma etiketi
    state       TEXT NOT NULL DEFAULT 'running',  -- running | done | cancelled | error
    task_id     TEXT,
    search_ids  JSONB NOT NULL DEFAULT '{}', -- kaynak -> searches.id
    summary     JSONB NOT NULL DEFAULT '{}',
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    finished_at TIMESTAMPTZ
);
ALTER TABLE multi_searches ADD COLUMN IF NOT EXISTS job_ids JSONB NOT NULL DEFAULT '{}';  -- kaynak -> jobs.id (sürdürme)
ALTER TABLE multi_searches ADD COLUMN IF NOT EXISTS review_id BIGINT REFERENCES reviews(id) ON DELETE SET NULL;
-- Ölçütlere göre otomatik eleme (eser düzeyinde, eserin bu aramadaki temsilci kaydıyla): dışlananlar silinmez.
-- included = kullanıcı "Dahil et" dedi (yeniden elemede korunur)
CREATE TABLE IF NOT EXISTS multi_exclusions (
    multi_id   BIGINT NOT NULL REFERENCES multi_searches(id) ON DELETE CASCADE,
    record_id  BIGINT NOT NULL REFERENCES records(id) ON DELETE CASCADE,
    reason     TEXT NOT NULL,                  -- criteria anahtarı (language, types, …)
    included   BOOLEAN NOT NULL DEFAULT false,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (multi_id, record_id)
);
CREATE INDEX IF NOT EXISTS multi_exclusions_record ON multi_exclusions (record_id);

-- Retraction Watch dökümü (retraction_watch.py): geri çekme / düzeltme / endişe bildirimleri; eşleşen
-- kayıtlar relations tablosuna origin 'retraction-watch' ile yazılır
CREATE TABLE IF NOT EXISTS retraction_watch (
    rw_id         BIGINT PRIMARY KEY,
    nature        TEXT NOT NULL,           -- Retraction | Correction | Expression of concern
    original_doi  TEXT,
    original_pmid TEXT,
    notice_doi    TEXT,
    notice_pmid   TEXT,
    notice_date   DATE,
    original_date DATE,
    title         TEXT,
    journal       TEXT,
    publisher     TEXT,
    reasons       TEXT,
    urls          TEXT
);
CREATE INDEX IF NOT EXISTS retraction_watch_doi ON retraction_watch (original_doi);
CREATE INDEX IF NOT EXISTS retraction_watch_pmid ON retraction_watch (original_pmid);

-- Çalışmalar (v3'te kaldırıldı): tablolar yalnızca boşsa silinir
DO $$ BEGIN
    IF to_regclass('public.studies') IS NOT NULL THEN
        IF NOT EXISTS (SELECT 1 FROM studies) THEN
            DROP TABLE IF EXISTS study_records;
            DROP TABLE studies;
        END IF;
    END IF;
END $$;

-- Kimlik ve kurum bilgileri (veri tamamlama): kayıt eklemeyen kaynaklardan gelen bilgiler. kind: orcid (yazar ORCID iD;
-- label = yazar adı), ror (kurum; label = kurum adı, data.affiliation = eşleşen adres), doi | pmid | pmcid (PMC ID
-- Converter'ın eklediği eksik kimlikler; record_identifiers'a da yazılır ve kayıt yeniden üretilince geri eklenir),
-- lang (dil tespiti, lang.validate: value = tahmin, label = durum agree|filled|corrected|disagree|unknown, data =
-- olasılık, kaynak dili, model; kayıtta tek satır. filled / corrected kaydın dili olur ve yeniden üretimde korunur).
CREATE TABLE IF NOT EXISTS record_annotations (
    record_id  BIGINT NOT NULL REFERENCES records(id) ON DELETE CASCADE,
    kind       TEXT NOT NULL,
    value      TEXT NOT NULL,
    label      TEXT,
    data       JSONB NOT NULL DEFAULT '{}',
    origin     TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (record_id, kind, value)
);
CREATE INDEX IF NOT EXISTS record_annotations_kind_idx ON record_annotations (kind, value);

CREATE TABLE IF NOT EXISTS app_state (
    key        TEXT PRIMARY KEY,
    value      TEXT,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- önbellek imzalarındaki max(edited_at) (filtre sayımları, liste toplamı) tablo taraması yapmasın
CREATE INDEX IF NOT EXISTS record_edits_edited_idx ON record_edits (edited_at);
-- (first_author) dizini (first_author, year) dizininin ön ekiydi (aynı sorgulara hizmet eder; yalnızca yazma yükü)
DROP INDEX IF EXISTS records_first_author_idx;
-- dil raporu önbelleğinin imzası (son yazılan sonuç)
CREATE INDEX IF NOT EXISTS record_annotations_created_idx ON record_annotations (created_at);

-- ön işlem adımlarının eser başına son denenme zamanı (enrich, idconv, orcid, ror). Bekleme süresi dolmadan
-- (PREP_RECHECK_HOURS) aynı eser yeniden sorulmaz; eser birleşince silinen eserin satırları kendiliğinden gider.
CREATE TABLE IF NOT EXISTS prep_checks (
    work_id    BIGINT NOT NULL REFERENCES works(id) ON DELETE CASCADE,
    step       TEXT NOT NULL,
    checked_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (work_id, step)
);

-- araştırma sihirbazı (research.py). Çalışmalar'dan ayrı proje; adım kararları ve geçmişi.
CREATE TABLE IF NOT EXISTS research_projects (
    id          BIGSERIAL PRIMARY KEY,
    name        TEXT NOT NULL,
    kind        TEXT,                     -- review | original (a adımında seçilir)
    design      TEXT,                     -- systematic | meta | prospective | retrospective
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS research_steps (
    project_id   BIGINT NOT NULL REFERENCES research_projects(id) ON DELETE CASCADE,
    step         TEXT NOT NULL,
    state        TEXT NOT NULL DEFAULT 'draft',   -- draft | done | stale
    data         JSONB NOT NULL DEFAULT '{}',
    updated_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    completed_at TIMESTAMPTZ,
    PRIMARY KEY (project_id, step)
);
CREATE TABLE IF NOT EXISTS research_events (
    id          BIGSERIAL PRIMARY KEY,
    project_id  BIGINT NOT NULL REFERENCES research_projects(id) ON DELETE CASCADE,
    step        TEXT,
    action      TEXT NOT NULL,            -- created | completed | changed | stale | renamed
    data        JSONB,
    at          TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS research_events_project_idx ON research_events (project_id, id);
-- Araştırmanın eserleri (f. birleştirme tamamlanınca yazılır): eser başına temsilci kayıt; sayım work_id ile
CREATE TABLE IF NOT EXISTS research_records (
    project_id  BIGINT NOT NULL REFERENCES research_projects(id) ON DELETE CASCADE,
    record_id   BIGINT NOT NULL REFERENCES records(id) ON DELETE CASCADE,
    added_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (project_id, record_id)
);
CREATE INDEX IF NOT EXISTS research_records_record_idx ON research_records (record_id);
-- Araştırmada eser başına eleme kararları (PRISMA): stage auto (i. otomatik eleme) | ta (başlık-özet) | ft (tam metin);
-- record_id = eserin araştırmadaki temsilci kaydı; by_user = kullanıcının kararı (yeniden otomatik elemede korunur)
CREATE TABLE IF NOT EXISTS research_decisions (
    project_id  BIGINT NOT NULL REFERENCES research_projects(id) ON DELETE CASCADE,
    record_id   BIGINT NOT NULL REFERENCES records(id) ON DELETE CASCADE,
    stage       TEXT NOT NULL,
    decision    TEXT NOT NULL,            -- include | exclude
    reason      TEXT,
    by_user     BOOLEAN NOT NULL DEFAULT false,
    note        TEXT,
    decided_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (project_id, record_id, stage)
);
CREATE INDEX IF NOT EXISTS research_decisions_record_idx ON research_decisions (record_id);
-- Araştırma kümeleri: Kütüphane'de araştırmada kullanılmak üzere işaretlenen, adlandırılmış eser grupları
-- (birden çok; genel etiketlerden ve Çalışmalar'dan ayrı). Eser başına temsilci kayıt; araştırmanın kaynağı olur.
CREATE TABLE IF NOT EXISTS research_collections (
    id          BIGSERIAL PRIMARY KEY,
    name        TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS research_collection_records (
    collection_id BIGINT NOT NULL REFERENCES research_collections(id) ON DELETE CASCADE,
    record_id     BIGINT NOT NULL REFERENCES records(id) ON DELETE CASCADE,
    added_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (collection_id, record_id)
);
CREATE INDEX IF NOT EXISTS research_collection_records_record_idx ON research_collection_records (record_id);

-- Aranabilir metin (textsearch.py). 3.1.10: eser başına tek satır (work_search; eserin tüm kayıtlarının ağırlıklı
-- tsvector'ları birleşik: A başlık, B anahtar kelime / MeSH, C özet, D dergi). Önceki kayıt başına dizin
-- (record_search, 2.4.13) kaldırıldı. Türetilmiş veri: eserin kayıt kümesi ya da kayıtları değişince yeniden üretilir,
-- yedeğe girmez. tsv satır dışında tutulur (toast_tuple_target): durum sorguları dar yığını okur.
DROP TABLE IF EXISTS record_search;
CREATE OR REPLACE AGGREGATE tsv_agg(tsvector) (SFUNC = tsvector_concat, STYPE = tsvector, INITCOND = '');
CREATE TABLE IF NOT EXISTS work_search (
    work_id   BIGINT PRIMARY KEY REFERENCES works(id) ON DELETE CASCADE,
    tsv       TSVECTOR NOT NULL,
    rich      BOOLEAN NOT NULL DEFAULT false,   -- bir kaydında özet ya da anahtar kelime var
    n_rec     INTEGER NOT NULL,                 -- dizinlendiğindeki kayıt sayısı ve kimlik toplamı (birleştirme /
    id_sum    BIGINT NOT NULL,                  -- ayırma eseri eskitir)
    stamp     TIMESTAMPTZ,                      -- kayıtların son updated_at'i / başlık-özet düzeltmesi
    version   TEXT NOT NULL
) WITH (toast_tuple_target = 128);
CREATE INDEX IF NOT EXISTS work_search_tsv_idx ON work_search USING gin (tsv);
-- araştırmanın n. Tam metinlere erişim adımında eşleştirilecek dosyalar (yüklenen ya da kayıt klasöründen
-- taranan). record_id önerilen / bağlanan kayıt (yabancı anahtar yok: kayıt silinirse bağlanırken denetlenir);
-- status pending (bekliyor) | linked (tam metin olarak bağlandı) | error (okunamadı)
CREATE TABLE IF NOT EXISTS research_files (
    id          BIGSERIAL PRIMARY KEY,
    project_id  BIGINT NOT NULL REFERENCES research_projects(id) ON DELETE CASCADE,
    name        TEXT NOT NULL,
    origin      TEXT NOT NULL,                    -- upload | folder
    path        TEXT NOT NULL,                    -- upload: tam metin deposunda inbox/; folder: kayıt klasöründe
    size_bytes  BIGINT NOT NULL DEFAULT 0,
    sha256      TEXT NOT NULL,
    pages       INT,
    doi         TEXT,
    pdf_title   TEXT,
    record_id   BIGINT,
    method      TEXT,
    score       REAL,
    alternatives JSONB NOT NULL DEFAULT '[]'::jsonb,
    status      TEXT NOT NULL DEFAULT 'pending',
    message     TEXT,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    linked_at   TIMESTAMPTZ,
    UNIQUE (project_id, sha256)
);
-- yapay zekâ tarama önerileri (ai_tasks.py). Karar değildir: kullanıcı uygulayınca research_decisions'a yazılır.
-- record_id = önerinin üretildiği andaki temsilci kayıt (eserle eşlenir); stage ta | ft
CREATE TABLE IF NOT EXISTS research_ai_suggestions (
    project_id  BIGINT NOT NULL REFERENCES research_projects(id) ON DELETE CASCADE,
    record_id   BIGINT NOT NULL REFERENCES records(id) ON DELETE CASCADE,
    stage       TEXT NOT NULL,
    decision    TEXT NOT NULL,            -- include | maybe | exclude
    reason      TEXT,
    confidence  REAL,
    rationale   TEXT,
    provider    TEXT,
    model       TEXT,
    prompt_version TEXT,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (project_id, record_id, stage)
);
CREATE INDEX IF NOT EXISTS research_ai_suggestions_record_idx ON research_ai_suggestions (record_id);
-- kütüphane ön işleminde yapay zekâ karar önerileri (ai_judge.py): kind lang (key = kayıt), relation (key =
-- ilişki), dup (key = "<kayıt a>-<kayıt b>"). Karar değildir; kullanıcı uygulayınca ilgili işlem yapılır.
CREATE TABLE IF NOT EXISTS ai_judgments (
    kind        TEXT NOT NULL,
    key         TEXT NOT NULL,
    record_id   BIGINT NOT NULL REFERENCES records(id) ON DELETE CASCADE,
    decision    TEXT NOT NULL,
    value       TEXT,
    confidence  REAL,
    rationale   TEXT,
    provider    TEXT,
    model       TEXT,
    prompt_version TEXT,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (kind, key)
);
CREATE INDEX IF NOT EXISTS ai_judgments_record_idx ON ai_judgments (record_id);
-- sınıf (dilde fastText / kaynakla karşılaştırma, diğerlerinde karar) ve karar dayanağı (yalnızca başlık /
-- başlık ve özet)
ALTER TABLE ai_judgments ADD COLUMN IF NOT EXISTS data JSONB NOT NULL DEFAULT '{}'::jsonb;
-- başlık-özet tarama önerisinde yapay zekânın çalışma türü (pubtypes.DESIGNS anahtarı)
ALTER TABLE research_ai_suggestions ADD COLUMN IF NOT EXISTS design TEXT;

-- 4.1.0 araştırma havuzu (v4 tasarımı §5): araştırmanın her eseri için bir satır, durumu (in: havuzda | out: bir
-- aşamada dışlandı), dışlayan son kararın aşaması ve nedeni. research_pool_sql buradan okur. Kararların günlüğü
-- research_decisions'dır; satırlar tetikleyicilerle (aşağıda pool_refresh) her yazmada güncellenir: kararlar,
-- araştırmanın kayıtları, kaydın eseri (birleştirme / ayırma) ve kaydın silinmesi. Günlükten baştan kurulabildiği için
-- türetilmiş veridir (yedeğe girmez; geri yüklemede tetikleyicilerle yeniden oluşur). step_done (Faz 3/7) korunur.
CREATE TABLE IF NOT EXISTS research_pool (
    project_id BIGINT NOT NULL REFERENCES research_projects(id) ON DELETE CASCADE,
    work_id    BIGINT NOT NULL,
    PRIMARY KEY (project_id, work_id)
);
CREATE INDEX IF NOT EXISTS research_pool_work_idx ON research_pool (work_id);
ALTER TABLE research_pool ADD COLUMN IF NOT EXISTS state TEXT NOT NULL DEFAULT 'in';
ALTER TABLE research_pool ADD COLUMN IF NOT EXISTS stage TEXT;
ALTER TABLE research_pool ADD COLUMN IF NOT EXISTS reason TEXT;
ALTER TABLE research_pool ADD COLUMN IF NOT EXISTS step_done TEXT;
ALTER TABLE research_pool ADD COLUMN IF NOT EXISTS updated_at TIMESTAMPTZ NOT NULL DEFAULT now();
CREATE INDEX IF NOT EXISTS research_pool_state_idx ON research_pool (project_id, state);
-- 3.1.12 n. Konu benzerliği (topic_sim.py): eser × gömme modeli başına birim vektör (float32; metin özeti değişince
-- yeniden hesaplanır) ve araştırmanın puanları (konu metninin özeti qhash; model ya da metin değişince güncel değil).
-- İkisi de türetilmiş veridir (yedeğe girmez).
-- aşama başına sayım / süzme (ör. n. adımının önbellek imzası, elle kararlar): birincil anahtarın önekiyle araştırmanın
-- bütün kararları taranıyordu (2,2 milyon kararda ~0,6 sn)
CREATE INDEX IF NOT EXISTS research_decisions_stage_idx ON research_decisions (project_id, stage);
CREATE TABLE IF NOT EXISTS work_embeddings (
    work_id    BIGINT NOT NULL REFERENCES works(id) ON DELETE CASCADE,
    model      TEXT NOT NULL,
    text_hash  TEXT NOT NULL,
    sparse     BOOLEAN NOT NULL DEFAULT false,   -- yalnızca başlık (özet yok)
    vec        BYTEA NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (work_id, model)
);
CREATE TABLE IF NOT EXISTS research_similarity (
    project_id BIGINT NOT NULL REFERENCES research_projects(id) ON DELETE CASCADE,
    work_id    BIGINT NOT NULL,
    score      REAL NOT NULL,
    sparse     BOOLEAN NOT NULL DEFAULT false,
    model      TEXT NOT NULL,
    qhash      TEXT NOT NULL,
    PRIMARY KEY (project_id, work_id)
);
-- 4.1.5 j. Bilgisiz eserlerin (özeti yok, başlıkta grup yok) araştırma konusuna gömme benzerliği (türetilmiş)
CREATE TABLE IF NOT EXISTS research_kw_scores (
    project_id BIGINT NOT NULL REFERENCES research_projects(id) ON DELETE CASCADE,
    work_id    BIGINT NOT NULL,
    score      REAL NOT NULL,
    model      TEXT NOT NULL,
    qhash      TEXT NOT NULL,
    PRIMARY KEY (project_id, work_id)
);
-- 3.1.10'un eşitleme düzeni (sayaç, eşitleme tablosu) 4.1.0'da kalktı
DROP TRIGGER IF EXISTS research_records_pool_gen ON research_records;
DROP TRIGGER IF EXISTS research_decisions_pool_gen ON research_decisions;
DROP TRIGGER IF EXISTS records_work_pool_gen ON records;
DROP FUNCTION IF EXISTS pool_gen_bump();
DROP SEQUENCE IF EXISTS pool_gen;
DROP TABLE IF EXISTS research_pool_sync;
-- 4.1.2 kontrol noktasında çalışma tablosundan çıkarılan eserler (v4 tasarımı §5): onaylanan dışlamalar research_pool'dan
-- buraya taşınır (adım, dışlayan aşama ve neden; PRISMA anlık istatistiği ve altın set buradan da sayar). Geri getirme
-- kullanıcının "dahil" kararıdır: eser havuzda "in" olunca satırı pool_refresh siler. Günlükte olmayan kullanıcı işlemi
-- olduğu için yedeğe girer.
CREATE TABLE IF NOT EXISTS research_removed (
    project_id BIGINT NOT NULL REFERENCES research_projects(id) ON DELETE CASCADE,
    work_id    BIGINT NOT NULL,
    step       TEXT NOT NULL,
    stage      TEXT,
    reason     TEXT,
    removed_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (project_id, work_id)
);
CREATE INDEX IF NOT EXISTS research_removed_step_idx ON research_removed (project_id, step);
CREATE INDEX IF NOT EXISTS research_removed_work_idx ON research_removed (work_id);
-- pool_refresh(araştırma, eserler): verilen eserlerin havuz satırını günlükten (research_decisions; eser × aşama başına
-- son karar) yeniden hesaplar; eserler NULL ise araştırmanın bütün eserleri. Araştırmada kaydı kalmayan eserin satırı
-- silinir. 4.1.2: kontrol noktasında çıkarılmış (research_removed) ve hâlâ dışlanmış eser çalışma tablosuna dönmez;
-- "in" olursa (kullanıcı dahil etti) döner ve çıkarılma satırı silinir.
CREATE OR REPLACE FUNCTION pool_refresh(p_pid BIGINT, p_works BIGINT[]) RETURNS void LANGUAGE plpgsql AS $$
DECLARE ws TEXT;
BEGIN
  IF p_works IS NULL THEN
    SELECT array_agg(DISTINCT w) INTO p_works FROM (
      SELECT x.work_id AS w FROM research_records rr JOIN records x ON x.id = rr.record_id
       WHERE rr.project_id = p_pid AND x.work_id IS NOT NULL
      UNION SELECT work_id FROM research_pool WHERE project_id = p_pid
      UNION SELECT work_id FROM research_removed WHERE project_id = p_pid) s;
    IF p_works IS NULL THEN RETURN; END IF;
  END IF;
  -- Eser kümesi: az eserde dizi (dizinle), çok eserde istatistikli geçici tablo (karma birleştirme). Sorgular EXECUTE
  -- ile her çağrıda planlanır: önbelleğe alınmış genel plan küçük diziye göre kurulup büyük kümede çok yavaşlıyordu.
  IF cardinality(p_works) > 2000 THEN
    CREATE TEMP TABLE IF NOT EXISTS _pool_w (work_id BIGINT PRIMARY KEY) ON COMMIT DROP;
    DELETE FROM _pool_w;
    INSERT INTO _pool_w SELECT DISTINCT w FROM unnest(p_works) w WHERE w IS NOT NULL;
    ANALYZE _pool_w;
    ws := 'SELECT work_id FROM _pool_w';
  ELSE
    ws := 'SELECT unnest($2)';
  END IF;
  EXECUTE format($q$
    DELETE FROM research_pool p
     WHERE p.project_id = $1 AND p.work_id IN (%s)
       AND NOT EXISTS (SELECT 1 FROM records x JOIN research_records rr ON rr.record_id = x.id AND rr.project_id = $1
                       WHERE x.work_id = p.work_id)$q$, ws) USING p_pid, p_works;
  EXECUTE format($q$
    DELETE FROM research_removed m
     WHERE m.project_id = $1 AND m.work_id IN (%s)
       AND NOT EXISTS (SELECT 1 FROM records x JOIN research_records rr ON rr.record_id = x.id AND rr.project_id = $1
                       WHERE x.work_id = m.work_id)$q$, ws) USING p_pid, p_works;
  EXECUTE format($q$
    INSERT INTO research_pool AS p (project_id, work_id, state, stage, reason, updated_at)
    SELECT $1, c.work_id, CASE WHEN e.work_id IS NULL THEN 'in' ELSE 'out' END, e.stage, e.reason, now()
      FROM (SELECT DISTINCT x.work_id FROM records x
              JOIN research_records rr ON rr.record_id = x.id AND rr.project_id = $1
             WHERE x.work_id IN (%1$s)) c
      LEFT JOIN (SELECT DISTINCT ON (l.work_id) l.work_id, l.stage, l.reason FROM (
                   SELECT DISTINCT ON (dx.work_id, d.stage) dx.work_id, d.stage, d.decision, d.reason, d.decided_at
                     FROM records dx JOIN research_decisions d ON d.project_id = $1 AND d.record_id = dx.id
                    WHERE dx.work_id IN (%1$s)
                    ORDER BY dx.work_id, d.stage, d.decided_at DESC) l
                  WHERE l.decision = 'exclude' ORDER BY l.work_id, l.decided_at DESC) e ON e.work_id = c.work_id
    ON CONFLICT (project_id, work_id) DO UPDATE
       SET state = EXCLUDED.state, stage = EXCLUDED.stage, reason = EXCLUDED.reason, updated_at = now()
     WHERE (p.state, p.stage, p.reason) IS DISTINCT FROM (EXCLUDED.state, EXCLUDED.stage, EXCLUDED.reason)$q$, ws)
    USING p_pid, p_works;
  EXECUTE format($q$
    DELETE FROM research_removed m
     WHERE m.project_id = $1 AND m.work_id IN (%s)
       AND EXISTS (SELECT 1 FROM research_pool p WHERE p.project_id = $1 AND p.work_id = m.work_id AND p.state = 'in')$q$, ws)
    USING p_pid, p_works;
  EXECUTE format($q$
    DELETE FROM research_pool p
     WHERE p.project_id = $1 AND p.work_id IN (%s) AND p.state = 'out'
       AND EXISTS (SELECT 1 FROM research_removed m WHERE m.project_id = $1 AND m.work_id = p.work_id)$q$, ws)
    USING p_pid, p_works;
END $$;
-- deyim düzeyinde: değişen (araştırma, kayıt) satırlarının eserleri (geçiş tablosu "changed")
CREATE OR REPLACE FUNCTION pool_touch_records() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE r RECORD;
BEGIN
  FOR r IN SELECT t.project_id, array_agg(DISTINCT x.work_id) AS works
             FROM changed t JOIN records x ON x.id = t.record_id WHERE x.work_id IS NOT NULL GROUP BY t.project_id LOOP
    PERFORM pool_refresh(r.project_id, r.works);
  END LOOP;
  RETURN NULL;
END $$;
DROP TRIGGER IF EXISTS research_records_pool_ins ON research_records;
CREATE TRIGGER research_records_pool_ins AFTER INSERT ON research_records
    REFERENCING NEW TABLE AS changed FOR EACH STATEMENT EXECUTE FUNCTION pool_touch_records();
DROP TRIGGER IF EXISTS research_records_pool_del ON research_records;
CREATE TRIGGER research_records_pool_del AFTER DELETE ON research_records
    REFERENCING OLD TABLE AS changed FOR EACH STATEMENT EXECUTE FUNCTION pool_touch_records();
DROP TRIGGER IF EXISTS research_decisions_pool_ins ON research_decisions;
CREATE TRIGGER research_decisions_pool_ins AFTER INSERT ON research_decisions
    REFERENCING NEW TABLE AS changed FOR EACH STATEMENT EXECUTE FUNCTION pool_touch_records();
DROP TRIGGER IF EXISTS research_decisions_pool_upd ON research_decisions;
CREATE TRIGGER research_decisions_pool_upd AFTER UPDATE ON research_decisions
    REFERENCING NEW TABLE AS changed FOR EACH STATEMENT EXECUTE FUNCTION pool_touch_records();
DROP TRIGGER IF EXISTS research_decisions_pool_del ON research_decisions;
CREATE TRIGGER research_decisions_pool_del AFTER DELETE ON research_decisions
    REFERENCING OLD TABLE AS changed FOR EACH STATEMENT EXECUTE FUNCTION pool_touch_records();
-- satır düzeyinde: kaydın eseri değişti (birleştirme / ayırma) ya da kayıt silindi (silinen kaydın araştırma satırı
-- zincirleme silinmiştir; eskisi research_pool'dan, yenisi research_records'tan bulunur)
CREATE OR REPLACE FUNCTION pool_touch_work() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE r RECORD;
BEGIN
  IF TG_OP = 'DELETE' THEN
    IF OLD.work_id IS NULL THEN RETURN NULL; END IF;
    FOR r IN SELECT project_id FROM research_pool WHERE work_id = OLD.work_id
             UNION SELECT project_id FROM research_removed WHERE work_id = OLD.work_id LOOP
      PERFORM pool_refresh(r.project_id, ARRAY[OLD.work_id]);
    END LOOP;
  ELSE
    FOR r IN SELECT project_id FROM research_pool WHERE work_id = OLD.work_id
             UNION SELECT project_id FROM research_removed WHERE work_id = OLD.work_id
             UNION SELECT project_id FROM research_records WHERE record_id = NEW.id LOOP
      PERFORM pool_refresh(r.project_id, ARRAY[OLD.work_id, NEW.work_id]);
    END LOOP;
  END IF;
  RETURN NULL;
END $$;
DROP TRIGGER IF EXISTS records_pool_work ON records;
CREATE TRIGGER records_pool_work AFTER UPDATE OF work_id ON records
    FOR EACH ROW WHEN (OLD.work_id IS DISTINCT FROM NEW.work_id) EXECUTE FUNCTION pool_touch_work();
DROP TRIGGER IF EXISTS records_pool_del ON records;
CREATE TRIGGER records_pool_del AFTER DELETE ON records FOR EACH ROW EXECUTE FUNCTION pool_touch_work();
-- 4.1.1 altın set (v4 tasarımı §7.4): araştırmada bulunması gereken eserlerin kimlikleri [{kind: doi | pmid, value}];
-- eserle eşleme her raporda record_identifiers'tan yapılır
ALTER TABLE research_projects ADD COLUMN IF NOT EXISTS gold JSONB NOT NULL DEFAULT '[]'::jsonb;
-- 4.1.1 ortak yapay zekâ katmanının önbelleği (ai_layer.cache_key: görev + istem sürümü + model + yönerge + öğe
-- metni). Türetilmiş: yedeğe girmez, silinirse öğeler yeniden sorulur.
CREATE TABLE IF NOT EXISTS ai_cache (
    key            TEXT PRIMARY KEY,
    task           TEXT NOT NULL,
    model          TEXT,
    prompt_version TEXT,
    result         JSONB NOT NULL,
    created_at     TIMESTAMPTZ NOT NULL DEFAULT now()
);
-- 4.1.1 tarama önerisinin katman bilgisi: alıntı ve doğrulaması, güven bandı, kademe, ikinci hakem
ALTER TABLE research_ai_suggestions ADD COLUMN IF NOT EXISTS data JSONB NOT NULL DEFAULT '{}'::jsonb;
-- 4.1.2 yeni adım sırası (v4 tasarımı Faz 3): h. Veri tamamlama (preprocess) ve i. Otomatik eleme (auto_screen) adımları
-- kalktı (yerlerine h. Ön eleme ve i. Hafif tamamlama). Bu adımların satırları silinir; tamamlanmış sonraki adımlar
-- güncellenmeli olur (kararlar korunur, ön eleme tamamlanınca otomatik kararları yeniden yazılır).
UPDATE research_steps s SET state = 'stale', updated_at = now()
 WHERE s.state = 'done' AND s.step IN ('topic_screen', 'dedup', 'relations', 'language', 'topic_ai', 'edit', 'ta_screen',
                                       'fulltext', 'ft_screen', 'prisma')
   AND EXISTS (SELECT 1 FROM research_steps o WHERE o.project_id = s.project_id AND o.step IN ('preprocess', 'auto_screen'));
DELETE FROM research_steps WHERE step IN ('preprocess', 'auto_screen');
-- 4.1.4 kayıt kümesi imzası (_records_sig) kayıt silmelerini bu damgadan okur: count(*) FROM records, istatistikler
-- sıfırlanınca (çökme sonrası autovacuum çalışmıyor, görünürlük haritası eski) 18 GB'lık tabloyu baştan okuyordu
-- (~100 sn; araştırma her açılışta birkaç kez istiyordu). Eklemeyi max(id) gösterir.
CREATE OR REPLACE FUNCTION records_stamp_deleted() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  INSERT INTO app_state (key, value, updated_at) VALUES ('records_deleted', clock_timestamp()::text, now())
  ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, updated_at = now();
  RETURN NULL;
END $$;
DROP TRIGGER IF EXISTS records_deleted_stamp ON records;
CREATE TRIGGER records_deleted_stamp AFTER DELETE ON records FOR EACH STATEMENT EXECUTE FUNCTION records_stamp_deleted();
-- 4.4.29 / 4.4.30 yazma izi (önbellek imzaları, Database.writes_sig): izlenen tablolara (WRITE_TRACKED) yazan her işlem
-- tablo başına bir satır bırakır (işlemde yerel ayarla bir kez). Satır işlem kaydedilince görünür: imza (sayı, en küçük,
-- en büyük numara) kaydedilmemiş veride değişmez, kaydedilince kesin değişir. Farklı işlemler farklı satır yazdığı için
-- birbirini beklemez (app_state'teki tek satırın kilidi gibi değil). pg_stat yazma sayaçlarının yerine: sayaçlar başka
-- bağlantıların istatistikleri gecikmeli aktarılınca değişiyor, önbellekler boşa düşüyordu. Tablo bakımında budanır;
-- geri yüklemede boşaltılmaz (numaralar sıfırlanınca imza eski bir değere dönebilirdi).
DROP TRIGGER IF EXISTS records_write_note ON records;
DROP FUNCTION IF EXISTS records_note_write();
DROP TABLE IF EXISTS records_writes;
CREATE TABLE IF NOT EXISTS table_writes (
    id     BIGSERIAL PRIMARY KEY,
    tbl    TEXT NOT NULL,
    txid   BIGINT NOT NULL,
    at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (txid, tbl)
);
CREATE INDEX IF NOT EXISTS table_writes_tbl_idx ON table_writes (tbl, id);
CREATE OR REPLACE FUNCTION note_table_write() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  PERFORM set_config('kasghar.w_' || TG_TABLE_NAME, '1', true);
  INSERT INTO table_writes (tbl, txid) VALUES (TG_TABLE_NAME, txid_current()) ON CONFLICT (txid, tbl) DO NOTHING;
  IF TG_LEVEL = 'STATEMENT' THEN RETURN NULL; ELSIF TG_OP = 'DELETE' THEN RETURN OLD; END IF;
  RETURN NEW;
END $$;
@@WRITE_TRIGGERS@@
-- TRUNCATE (geri yükleme) damgalanmaz: yedekten app_state de gelir, aynı veride imza aynı kalmalı
-- 3.x'te yalnızca havuzdaki eserlerin satırı vardı: durum sütunu eklenince araştırmalar günlükten bir kez kurulur
-- (şema değişince çalışır; satırları güncel olan araştırmada değişiklik yazılmaz)
SELECT pool_refresh(id, NULL) FROM research_projects;
-- 4.1.11 dil tespitinde araç başına eser sonucu (lang_detectors.py; yapay zekâ modelleri detector = 'ai:<model>').
-- record_id: eserin temsilci kaydı. value: eserin tek sonucu (istatistiksel araçta özetin dili, yoksa başlığın; yapay
-- zekâda başlık ya da özetten İngilizce olmayan dil, yoksa İngilizce); 'und' belirlenemedi. confidence: olasılık
-- (istatistiksel) ya da modelin beyanı (yapay zekâ). data: yapay zekâda sınıf, eylem, dayanak, gerekçe, kademe.
CREATE TABLE IF NOT EXISTS lang_votes (
    record_id   BIGINT NOT NULL REFERENCES records(id) ON DELETE CASCADE,
    detector    TEXT NOT NULL,
    value       TEXT NOT NULL,
    confidence  REAL,
    title       TEXT,
    title_p     REAL,
    abstract    TEXT,
    abstract_p  REAL,
    version     TEXT,
    data        JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (record_id, detector)
);
CREATE INDEX IF NOT EXISTS lang_votes_detector_idx ON lang_votes (detector, version);
-- eski tek modelli yapay zekâ dil önerileri (ai_judgments kind 'lang') model başına sonuçlara taşınır (bir kez)
INSERT INTO lang_votes (record_id, detector, value, confidence, title, abstract, version, data, created_at)
SELECT record_id, 'ai:' || COALESCE(NULLIF(model, ''), 'model'), COALESCE(NULLIF(value, ''), 'und'), confidence,
       data->>'ai_title', data->>'ai_abs', prompt_version,
       data || jsonb_build_object('decision', decision, 'rationale', COALESCE(rationale, ''), 'provider', provider),
       created_at
  FROM ai_judgments WHERE kind = 'lang'
ON CONFLICT (record_id, detector) DO NOTHING;
DELETE FROM ai_judgments WHERE kind = 'lang';
-- 4.2.3 n. Konu benzerliği birleşik puanı (aşama içinde sıraya çevrilmiş sinyallerin ortalaması, 0–1) ve sinyallerin
-- aşama içi yüzdelikleri (konu metni, PICOS öğeleri, kavram gruplarının kelime puanı; sırası ölçütlerden kurulur)
ALTER TABLE research_similarity ADD COLUMN IF NOT EXISTS fused REAL;
ALTER TABLE research_similarity ADD COLUMN IF NOT EXISTS parts REAL[];
-- 4.3.2 (B10) havuzun son hâli: o. adımı tamamlanınca havuzdaki eserler tarihli sürüm olarak dondurulur (değiştiyse
-- yeni sürüm). prisma: o anki PRISMA kutuları. Kullanıcının adım onayıyla oluşur, günlükten yeniden kurulamaz: yedeğe girer.
CREATE TABLE IF NOT EXISTS research_pool_versions (
    project_id BIGINT NOT NULL REFERENCES research_projects(id) ON DELETE CASCADE,
    version    INT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    works      INT NOT NULL,
    work_ids   BIGINT[] NOT NULL,
    prisma     JSONB,
    PRIMARY KEY (project_id, version)
);
-- 4.4.17 g. birleştirmenin sürümleri (geri alma geçmişi): her tamamlanışta kümeler (roles anahtarları = f. kaynakları),
-- roller, sayılar ve araştırmanın eserleri (temsilci kayıtlar). action: merge | initial (4.4.17'den önceki son
-- birleştirme) | restore (restored_from sürümüne dönüldü). Kullanıcının adım onayıyla oluşur: yedeğe girer.
CREATE TABLE IF NOT EXISTS research_merge_versions (
    project_id    BIGINT NOT NULL REFERENCES research_projects(id) ON DELETE CASCADE,
    version       INT NOT NULL,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    action        TEXT NOT NULL DEFAULT 'merge',
    restored_from INT,
    roles         JSONB NOT NULL,
    counts        JSONB,
    works         INT NOT NULL,
    record_ids    BIGINT[] NOT NULL,
    sig           TEXT,                     -- eser kümesinin sırasız imzası (api_merge_history.SIG)
    PRIMARY KEY (project_id, version)
);
-- 4.4.1 u. Veri çıkarımı (CHARMS): geçerli değerler (kullanıcı girer ya da bir modelin yanıtını onaylar; batch / prev:
-- son toplu onayın geri alınması için önceki değer) ve modellerin yanıtları (model başına; karar değildir). Kayıt =
-- eserin temsilci kaydı (eser başına okunur). İkisi de yedeğe girer (yanıtlar uzun süren yerel model işinin ürünü).
CREATE TABLE IF NOT EXISTS charms_values (
    project_id BIGINT NOT NULL REFERENCES research_projects(id) ON DELETE CASCADE,
    record_id  BIGINT NOT NULL REFERENCES records(id) ON DELETE CASCADE,
    field      TEXT NOT NULL,
    value      TEXT NOT NULL,
    source     TEXT NOT NULL DEFAULT 'user',      -- user | ai
    model      TEXT,
    batch      TEXT,
    prev       JSONB,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (project_id, record_id, field)
);
CREATE INDEX IF NOT EXISTS charms_values_record_idx ON charms_values (record_id);
CREATE TABLE IF NOT EXISTS charms_ai (
    project_id BIGINT NOT NULL REFERENCES research_projects(id) ON DELETE CASCADE,
    record_id  BIGINT NOT NULL REFERENCES records(id) ON DELETE CASCADE,
    field      TEXT NOT NULL,
    model      TEXT NOT NULL,
    provider   TEXT,
    prompt_version TEXT,
    value      TEXT,
    quote      TEXT,
    quote_ok   BOOLEAN,
    flags      TEXT[] NOT NULL DEFAULT '{}',
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (project_id, record_id, field, model)
);
CREATE INDEX IF NOT EXISTS charms_ai_record_idx ON charms_ai (record_id);
-- 4.4.2 v. Referans havuzu: s. adımında dahil edilen çalışmalara (canlı okunur, burada tutulmaz) ek olarak kullanıcının
-- seçtiği kaynaklar (eser başına bir satır, temsilci kayıt). role: background / methods / discussion / other;
-- origin: reviews / research / library (nereden eklendiği). Kullanıcı verisidir: yedeğe girer.
CREATE TABLE IF NOT EXISTS research_refs (
    project_id BIGINT NOT NULL REFERENCES research_projects(id) ON DELETE CASCADE,
    record_id  BIGINT NOT NULL REFERENCES records(id) ON DELETE CASCADE,
    role       TEXT NOT NULL DEFAULT 'background',
    note       TEXT,
    origin     TEXT,
    added_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (project_id, record_id)
);
CREATE INDEX IF NOT EXISTS research_refs_record_idx ON research_refs (record_id);
-- 4.4.3 y. Kaynak puanları: referans havuzundaki eserin (temsilci kaydı) konuya yakınlık ve önem puanı (0–100) ve
-- kullanıcının sabitlemesi (always: yazımda her zaman kaynak, never: hiç). Puanlar hesaplanır, sabitleme kullanıcı verisi
CREATE TABLE IF NOT EXISTS research_ref_scores (
    project_id BIGINT NOT NULL REFERENCES research_projects(id) ON DELETE CASCADE,
    record_id  BIGINT NOT NULL REFERENCES records(id) ON DELETE CASCADE,
    relevance  REAL,
    importance REAL,
    score      REAL,
    method     TEXT,
    pinned     TEXT,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (project_id, record_id)
);
CREATE INDEX IF NOT EXISTS research_ref_scores_record_idx ON research_ref_scores (record_id);
-- 4.4.3 z. Makale yazımı: bölüm metinleri (yapay zekâ taslağı ya da kullanıcının düzenlediği), durum, sorunlar
CREATE TABLE IF NOT EXISTS research_writing (
    project_id BIGINT NOT NULL REFERENCES research_projects(id) ON DELETE CASCADE,
    section    TEXT NOT NULL,
    text       TEXT NOT NULL DEFAULT '',
    status     TEXT NOT NULL DEFAULT 'draft',
    model      TEXT,
    issues     JSONB NOT NULL DEFAULT '[]'::jsonb,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (project_id, section)
);
-- 4.4.19 atıf denetimi: bölümün atıflı cümle × kaynak çiftlerine yapay zekânın yargısı ve kullanıcının işareti
-- (denetlenen metnin imzasıyla; api_cite_check)
ALTER TABLE research_writing ADD COLUMN IF NOT EXISTS cite_check JSONB;
-- 4.4.4 araştırma makalesi: çalışmanın dosyaları (istatistik çıktısı, tablo CSV'si, yöntem / bulgu taslağı); tablo
-- olanlar makaleye atandığı bölümün sonunda girer, hepsi o bölümün yazımında modele verilir
CREATE TABLE IF NOT EXISTS research_study_files (
    id         BIGSERIAL PRIMARY KEY,
    project_id BIGINT NOT NULL REFERENCES research_projects(id) ON DELETE CASCADE,
    name       TEXT NOT NULL,
    kind       TEXT NOT NULL DEFAULT 'text',
    title      TEXT,
    section    TEXT,
    content    TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS research_study_files_project_idx ON research_study_files (project_id);
-- 4.4.5 ü. Yanlılık riski (PROBAST): dahil edilen eser başına değerlendirme (araç başına bir satır; kayıt = eserin
-- temsilci kaydı, eser başına okunur). data: tür, model, sinyal sorularının yanıtları, notlar, alan yargıları, genel
-- yargının gerekçeli değişikliği (probast.clean). Kullanıcı verisidir: yedeğe girer.
CREATE TABLE IF NOT EXISTS research_rob (
    project_id BIGINT NOT NULL REFERENCES research_projects(id) ON DELETE CASCADE,
    record_id  BIGINT NOT NULL REFERENCES records(id) ON DELETE CASCADE,
    tool       TEXT NOT NULL,                     -- probast_ai | probast
    data       JSONB NOT NULL DEFAULT '{}',
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (project_id, record_id, tool)
);
CREATE INDEX IF NOT EXISTS research_rob_record_idx ON research_rob (record_id);
-- 4.4.21 ü. Yanlılık riski: sinyal sorularına yapay zekâ önerisi (eser başına, araç başına son öneri; değerlendirmeye
-- kullanıcı uygulayınca yazılır). data: {study_type, eval_kinds, answers: {"<bölüm>.<soru>": {answer, quote, quote_ok,
-- reason, raw}}} (probast_ai.finalize)
CREATE TABLE IF NOT EXISTS research_rob_ai (
    project_id     BIGINT NOT NULL REFERENCES research_projects(id) ON DELETE CASCADE,
    record_id      BIGINT NOT NULL REFERENCES records(id) ON DELETE CASCADE,
    tool           TEXT NOT NULL,
    model          TEXT,
    prompt_version TEXT,
    data           JSONB NOT NULL DEFAULT '{}',
    created_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (project_id, record_id, tool)
);
CREATE INDEX IF NOT EXISTS research_rob_ai_record_idx ON research_rob_ai (record_id);
ALTER TABLE research_merge_versions ADD COLUMN IF NOT EXISTS sig TEXT;
-- Atıf ağında OpenCitations Index (4.4.23): düğümün kaydı hangi kaynaktan (openalex | opencitations), bağ hangi
-- kaynakta bulundu (eski bağlarda boş: OpenAlex), adımda OpenCitations'ta bulunan / yalnızca orada olan
ALTER TABLE citation_nodes ADD COLUMN IF NOT EXISTS source TEXT;
ALTER TABLE citation_edges ADD COLUMN IF NOT EXISTS oa BOOLEAN;
ALTER TABLE citation_edges ADD COLUMN IF NOT EXISTS oc BOOLEAN;
ALTER TABLE citation_steps ADD COLUMN IF NOT EXISTS oc_found INT;
ALTER TABLE citation_steps ADD COLUMN IF NOT EXISTS oc_only INT;
ALTER TABLE citation_steps ADD COLUMN IF NOT EXISTS oc_error TEXT;
-- 4.4.25 p. / s. taramasında ikinci (bağımsız) değerlendirici: eser başına kararı, birincinin kararından ayrı
-- (havuzu etkilemez). r1_decision: uyuşmazlık çözülürken birincinin o anki kararı (uyum çözüm öncesi kararlarla
-- hesaplanır); resolved: çözüldü (resolution: r1 | r2)
CREATE TABLE IF NOT EXISTS research_reviewer2 (
    project_id  BIGINT NOT NULL REFERENCES research_projects(id) ON DELETE CASCADE,
    record_id   BIGINT NOT NULL REFERENCES records(id) ON DELETE CASCADE,
    stage       TEXT NOT NULL,
    reviewer    TEXT NOT NULL,
    decision    TEXT NOT NULL,
    reason      TEXT,
    note        TEXT,
    decided_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    r1_decision TEXT,
    resolution  TEXT,
    resolved_at TIMESTAMPTZ,
    PRIMARY KEY (project_id, record_id, stage)
);
CREATE INDEX IF NOT EXISTS research_reviewer2_record_idx ON research_reviewer2 (record_id);

-- 4.5.1 Kütüphane'de yapay zekâ çıktıları (api_library_ai): tek eserin tam metinden özeti, işaretli eserlerden veri
-- çıkarımı ve rapor. Kayda yazılmaz (karar değildir); eser ve kayıt kimlikleri o anki hâliyle (eser birleşirse özet
-- kayıt kimlikleriyle bulunur). Yedeğe girer (üretmesi uzun sürer).
CREATE TABLE IF NOT EXISTS library_ai (
    id             BIGSERIAL PRIMARY KEY,
    kind           TEXT NOT NULL,                 -- summary | extract | report
    title          TEXT NOT NULL DEFAULT '',
    work_ids       BIGINT[] NOT NULL DEFAULT '{}',
    record_ids     BIGINT[] NOT NULL DEFAULT '{}',
    params         JSONB NOT NULL DEFAULT '{}',
    result         JSONB NOT NULL DEFAULT '{}',
    model          TEXT,
    provider       TEXT,
    prompt_version TEXT,
    created_at     TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS library_ai_kind_idx ON library_ai (kind, created_at DESC);
CREATE INDEX IF NOT EXISTS library_ai_records_idx ON library_ai USING gin (record_ids);

-- 4.5.2 başlık ve özet çevirisi (api_library_ai, görev translate): özgün metnin yerine geçmez, ayrı saklanır. Kayıt
-- başına (eserin özeti en uzun kaydından çevrilir; aynı eserin öteki kayıtlarında da gösterilir). src_hash: çevrilen
-- başlık + özetin özeti (özgün metin değişirse çeviri "eski" görünür). Yedeğe girer (üretmesi uzun sürer).
CREATE TABLE IF NOT EXISTS record_translations (
    record_id      BIGINT NOT NULL REFERENCES records(id) ON DELETE CASCADE,
    lang           TEXT NOT NULL,
    title          TEXT,
    abstract       TEXT,
    src_hash       TEXT NOT NULL,
    flags          TEXT[] NOT NULL DEFAULT '{}',
    model          TEXT,
    provider       TEXT,
    prompt_version TEXT,
    created_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (record_id, lang)
);
-- 4.5.2 anlamsal arama dizini (semantic.py): eser × gömme modeli başına birim vektör (float32). Türetilmiş veridir.
CREATE TABLE IF NOT EXISTS work_semantic (
    work_id    BIGINT NOT NULL REFERENCES works(id) ON DELETE CASCADE,
    model      TEXT NOT NULL,
    text_hash  TEXT NOT NULL,
    sparse     BOOLEAN NOT NULL DEFAULT false,   -- yalnızca başlık (özet ve tam metin yok)
    vec        BYTEA NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (work_id, model)
);
CREATE INDEX IF NOT EXISTS work_semantic_model_idx ON work_semantic (model);
-- 4.5.4 mükerrer taramanın artımlı kapsamı: karşılaştırmada kullanılan alanı (normalleştirilmiş başlık, ilk yazar, yıl,
-- ön baskı) sonradan değişen kayıtlar (metadata tamamlama, düzeltme, yeniden türetme). Artımlı tarama (scope=new) yeni
-- eklenenlerle birlikte bunları da tarar, sonra işaretleri siler. Türetilmiş: yedeğe girmez (geri yüklemeden sonra tam
-- tarama gerekir).
CREATE TABLE IF NOT EXISTS dup_dirty (
    record_id  BIGINT PRIMARY KEY REFERENCES records(id) ON DELETE CASCADE,
    changed_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE OR REPLACE FUNCTION dup_dirty_mark() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  INSERT INTO dup_dirty (record_id) VALUES (NEW.id) ON CONFLICT (record_id) DO UPDATE SET changed_at = now();
  RETURN NULL;
END $$;
DROP TRIGGER IF EXISTS records_dup_dirty ON records;
CREATE TRIGGER records_dup_dirty AFTER UPDATE OF norm_title, first_author, year, is_preprint ON records FOR EACH ROW
    WHEN (OLD.norm_title IS DISTINCT FROM NEW.norm_title OR OLD.first_author IS DISTINCT FROM NEW.first_author
          OR OLD.year IS DISTINCT FROM NEW.year OR OLD.is_preprint IS DISTINCT FROM NEW.is_preprint)
    EXECUTE FUNCTION dup_dirty_mark();
"""

# 4.4.30 yazma izi tutulan tablolar (önbellek imzaları: Database.writes_sig)
WRITE_TRACKED = ("records", "works", "record_edits", "record_annotations", "relations", "fulltexts", "type_overrides",
                 "search_records", "research_records", "research_decisions", "research_collection_records",
                 "record_identifiers", "searches")
# 4.4.31 satır düzeyinde (BEFORE; ilk değişen satırda iz bırakılır, işlemin sonraki satırları WHEN ile atlanır): ifade
# düzeyindeki tetikleyici hiçbir satırı değiştirmeyen deyimde de (ör. açılıştaki eser bakımının boş DELETE'i) iz
# bırakıyor, önbellekleri boşa düşürüyordu. Toplu güncellemede ölçülebilir yük yok. TRUNCATE ifade düzeyinde.
SCHEMA = SCHEMA.replace("@@WRITE_TRIGGERS@@", "\n".join(
    f"""DROP TRIGGER IF EXISTS {t}_write_note ON {t};
CREATE TRIGGER {t}_write_note BEFORE INSERT OR UPDATE OR DELETE ON {t} FOR EACH ROW
    WHEN (current_setting('kasghar.w_{t}', true) IS DISTINCT FROM '1') EXECUTE FUNCTION note_table_write();
DROP TRIGGER IF EXISTS {t}_truncate_note ON {t};
CREATE TRIGGER {t}_truncate_note AFTER TRUNCATE ON {t} FOR EACH STATEMENT EXECUTE FUNCTION note_table_write();"""
    for t in WRITE_TRACKED))

TYPE_EXPR = "COALESCE(r.type_label, '')"

# Liste sıralaması: arayüzdeki anahtar -> SQL ifadesi
NOT_NULL_SORTS = {"created", "source"}   # sütunları NOT NULL (Database._order)
SORTS = {
    "created": "r.created_at",
    "year": "r.year",
    "title": "lower(r.title)",
    "authors": "lower(r.authors)",
    "container": "lower(r.container)",
    "type": TYPE_EXPR,
    "language": "NULLIF(r.language, '')",
    "doi": "lower(r.doi)",
    "publisher": "lower(r.meta->>'publisher')",
    # 4.4.31 sütun her yazmada meta'dan doldurulur (UPSERT_RECORD, UPDATE_DERIVED); meta'ya bakan ifade dizini kullanamıyordu
    "cited": "r.cited_by",
    "source": "r.source",
}

# Benzer başlık önerileri
SIMILARITY_MIN = 0.8      # pg_trgm benzerliği (0–1)
SIMILARITY_STRONG = 0.9   # yıl/yazar uyuşmasa da öner
SHORT_TITLE = 25          # bundan kısa başlıklarda yıl ve ilk yazar da aynı olmalı


# Dil doğrulaması süzgeci (Kütüphane > Filtreler > İçerik): record_annotations kind 'lang' durumları
# Kütüphane > Filtreler > İçerik > Dil tespiti: agree = kaynağın bildirdiği dil tespitle doğrulandı (kaynakta dil olan
# kayıtlar), disagree = uyuşmuyor (kaynak dili korundu), filled = kaynakta dil yoktu (tespit edilen yazıldı),
# corrected = dil değiştirildi (otomatik ya da elle), unknown = tespit edilemedi, unchecked = henüz bakılmadı.
# manual / changed eski bağlantılar için (arayüzde yok)
LANG_CHECKS = {"agree": ("agree",), "disagree": ("disagree",), "corrected": ("corrected", "manual"),
               "filled": ("filled",), "unknown": ("unknown",), "unchecked": (),
               "manual": ("manual",), "changed": ("filled", "corrected", "manual")}


@dataclass
class RecordFilter:
    q: str | None = None
    search_id: int | None = None
    research_id: int | None = None   # araştırmanın eserleri (Araştırmalar, f. adımında birleştirilen)
    research_included: bool = False  # research_id ile: elemede dışlanmamış eserler (research_decisions)
    collection_id: int | None = None # araştırma kümesinin eserleri (research_collections)
    year_from: int | None = None
    year_to: int | None = None
    types: tuple[str, ...] = ()
    designs: tuple[str, ...] = ()    # çalışma türü adları (design_label; "" = belirtilmemiş)
    languages: tuple[str, ...] = ()
    sources: tuple[str, ...] = ()
    fulltext_only: bool = False   # yalnızca tam metni olan eserler (Tam metinler sekmesi)
    relations: tuple[str, ...] = ()  # RELATION_FILTERS anahtarları (ör. retracted)
    tags: tuple[str, ...] = ()       # kullanıcı etiketleri (record_edits 'tags'); seçilenlerden herhangi biri
    exclude: tuple[str, ...] = ()    # hariç tutulan RELATION_FILTERS kümeleri (ör. preprint, retracted)
    has_abstract: bool = False       # eserin bir kaydında özet var
    min_cited: int | None = None     # eserin bir kaydında atıf sayısı en az bu kadar
    lang_check: str | None = None    # dil doğrulaması durumu (LANG_CHECKS): eserin bir kaydında
    missing: str | None = None       # 4.4.14 eksik bilgi (MISSING_FILTERS anahtarı; veri kalitesi raporundan)

    @classmethod
    def from_params(cls, p: dict) -> "RecordFilter":
        """İstek gövdesindeki / iş parametrelerindeki filtre alanlarından (dışa aktarma, kaynakça, tam metin,
        metadata tamamlama)."""
        tup = lambda k: tuple(p.get(k) or ())
        return cls(q=(p.get("q") or "").strip() or None, search_id=p.get("search_id"),
                   research_id=p.get("research_id"), research_included=bool(p.get("research_included")),
                   collection_id=p.get("collection_id"),
                   year_from=p.get("year_from"), year_to=p.get("year_to"), types=tup("types"), designs=tup("designs"),
                   languages=tup("languages"), sources=tup("sources"), fulltext_only=bool(p.get("fulltext")),
                   relations=tup("relations"), tags=tup("tags"), exclude=tup("exclude"),
                   has_abstract=bool(p.get("has_abstract")), min_cited=p.get("min_cited") or None,
                   lang_check=p.get("lang_check") if p.get("lang_check") in LANG_CHECKS else None,
                   missing=p.get("missing") if p.get("missing") in MISSING_FILTERS else None)


# Eser düzeyinde ilişki kümeleri: her anahtar için ilgili eserlerin work_id kümesi. Liste süzgeci,
# satır işaretleri ve sayımlar bunları kullanır ("{w} IN (küme)" bir kez hesaplanıp karma tabloya alınır).
# İki tarafı aynı esere bağlanmış (mükerrer olarak birleştirilmiş) ilişki artık iki yayın arasında bir ilişki
# değildir: ilişki listelerinde, sayılarda ve süzgeçlerde yok sayılır (veri silinmez; eser ayrılırsa geri gelir).
# Karşı tarafı veritabanında olmayan (external) ilişkiler etkilenmez.
REL_DIFFERENT_WORKS = """NOT EXISTS (SELECT 1 FROM records _e JOIN records _l ON _l.id = {r}.later_id
                                     WHERE _e.id = {r}.earlier_id AND _e.work_id = _l.work_id)"""
_REL_SET = """SELECT x.work_id FROM relations rel JOIN records x ON x.id = rel.{side}
              WHERE rel.status = 'confirmed' AND rel.kind {kinds}"""
_REL_SET_APART = _REL_SET + " AND " + REL_DIFFERENT_WORKS.format(r="rel")
RELATION_SETS = {
    # geri çekilmiş: kaynak işareti veya doğrulanmış geri çekme bildirimi. Bildirim ve makale aynı esere bağlansa da
    # eser geri çekilmiştir (yerinde geri çekme: bildirim makalenin DOI'sini taşır): bu küme birleşmeden etkilenmez
    "retracted": "SELECT work_id FROM records WHERE retracted UNION "
                 + _REL_SET.format(side="earlier_id", kinds="= 'retraction'"),
    "corrected": _REL_SET_APART.format(side="earlier_id", kinds="IN ('correction', 'concern')"),
    "has_published": _REL_SET_APART.format(side="earlier_id", kinds="IN ('preprint', 'version')"),
    "has_preprint": _REL_SET_APART.format(side="later_id", kinds="IN ('preprint', 'version')"),
    "notice": "SELECT work_id FROM records WHERE notice IS NOT NULL",
    "preprint": "SELECT work_id FROM records WHERE is_preprint",
    # desteklenmeyen dil (Türkçe / İngilizce dışı) olarak işaretlenen eserler (kullanıcı onayıyla; geri alınabilir).
    # Kütüphane'de varsayılan olarak gizlenir (exclude), istenince yalnızca bunlar gösterilir
    "lang_excluded": "SELECT x.work_id FROM record_annotations a JOIN records x ON x.id = a.record_id "
                     "WHERE a.kind = 'lang_excluded'",
}
RELATION_FILTERS = {k: "{w} IN (" + v + ")" for k, v in RELATION_SETS.items()}
# Eksik metadata: eserin hiçbir kaydında özet, yazar, yıl veya dergi yok ya da DOI yok (ri_doi birleşimiyle)
INCOMPLETE_WORK = """(NOT bool_or(COALESCE(r.meta->>'abstract', '') <> '')
                      OR NOT bool_or(COALESCE(r.authors, '') <> '')
                      OR NOT bool_or(r.year IS NOT NULL)
                      OR NOT bool_or(COALESCE(r.container, '') <> '')
                      OR min(ri_doi.value) IS NULL)"""
# 4.1.2 hafif tamamlama (i.): hiçbir kaydında özet olmayan eser
NO_ABSTRACT_WORK = "NOT bool_or(COALESCE(r.has_abstract, COALESCE(r.meta->>'abstract', '') <> ''))"
# Ön işlem adımlarının yeniden deneme bekleme süresi (saat): bu süre dolmadan aynı eser yeniden sorulmaz. Eksik
# metadata 24 saat (kaynaklar sık güncellenir); kimlik / ORCID / ROR 7 gün (PMC ID'si, ORCID ve kurum bilgisi yavaş değişir).
# enrich_none: hiçbir kaynakta bulunamayan eser 30 gün yeniden sorulmaz (gerçek veride denenen eserlerin
# %99'u bulunamıyordu ve her gün yeniden soruluyordu)
PREP_RECHECK_HOURS = {"enrich": 24, "enrich_none": 24 * 30, "idconv": 24 * 7, "orcid": 24 * 7, "ror": 24 * 7,
                      "occount": 24 * 30}   # 4.4.13 OpenCitations atıf sayısı: 30 gün


def prep_recent(step: str, work: str = "r.work_id") -> str:
    """Eser bu adımda bekleme süresi içinde denendi mi (SQL koşulu)."""
    return (f"EXISTS (SELECT 1 FROM prep_checks pc WHERE pc.work_id = {work} AND pc.step = '{step}' "
            f"AND pc.checked_at > now() - interval '{int(PREP_RECHECK_HOURS[step])} hours')")


# Elle düzeltilebilen alanlar (record_edits.field) ve özetteki karşılıkları
EDITABLE_FIELDS = ("title", "authors", "year", "container", "volume", "issue", "pages", "publisher",
                   "doi", "language", "type_label", "abstract", "subjects", "url", "tags")
# Kullanıcı etiketleri eserin elle düzeltmeleri arasında 'tags' alanı olarak (JSON dizi) tutulur
TAGS_OF_WORK = """SELECT e.value FROM record_edits e JOIN records x ON x.id = e.record_id
                  WHERE x.work_id = {w} AND e.field = 'tags'"""


_KEY_RE = re.compile(r"^@\w+\{([^,]+),")

SUMMARY_COLS = """r.id, r.source, r.title, r.authors, r.year, r.container, r.doi, r.work_id,
                  r.meta->>'pmid' AS pmid, r.meta->>'pmcid' AS pmcid,
                  COALESCE(r.meta->>'type_label', '') AS type_label, r.created_at"""


def _cited(v) -> int | None:
    try:
        n = int(v)
    except (TypeError, ValueError):
        return None
    return n if 0 <= n < 10 ** 9 else None


def flag_values(meta: dict) -> tuple:
    """records tablosunun süzgeç sütunları (type_label, retracted, notice, is_preprint, has_abstract, cited_by)."""
    return (meta.get("type_label"), bool(meta.get("retracted")), meta.get("notice"), bool(meta.get("is_preprint")),
            bool(str(meta.get("abstract") or "").strip()), _cited(meta.get("cited_by")),
            meta.get("design_label"), bool(meta.get("format_reliable")), bool(meta.get("design_reliable")))


# Sütun doldurulmadıysa (NULL) meta'ya bakan ifadeler (y = kayıt takma adı)
HAS_ABSTRACT = "COALESCE({r}.has_abstract, COALESCE({r}.meta->>'abstract', '') <> '')"
CITED_BY = r"COALESCE({r}.cited_by, CASE WHEN {r}.meta->>'cited_by' ~ '^\d{{1,9}}$' THEN ({r}.meta->>'cited_by')::int END)"
# Elle düzeltilmiş (boş olmayan) alan: eksik bilgi sayımları düzeltmeleri de hesaba katar
EDITED = """{r}.id IN (SELECT record_id FROM record_edits WHERE field = '{f}' AND value IS NOT NULL
                      AND value NOT IN ('null'::jsonb, '""'::jsonb))"""


def gap_conds(r: str) -> dict[str, str]:
    """Eksik bilgi: anahtar → kaydın bu bilgiyi taşıma koşulu (takma ad r). Eser, hiçbir kaydı koşulu sağlamıyorsa
    eksiktir (düzeltmeler dahil). 4.4.14: yazar, dergi, yayın türü eklendi (veri kalitesi raporu, Kütüphane süzgeci)."""
    return {
        "no_abstract": f"{HAS_ABSTRACT.format(r=r)} OR " + EDITED.format(r=r, f="abstract"),
        "no_authors": f"COALESCE({r}.authors, '') <> '' OR " + EDITED.format(r=r, f="authors"),
        "no_year": f"{r}.year IS NOT NULL OR " + EDITED.format(r=r, f="year"),
        "no_container": f"COALESCE({r}.container, '') <> '' OR " + EDITED.format(r=r, f="container"),
        "no_doi": f"COALESCE({r}.doi, '') <> '' OR " + EDITED.format(r=r, f="doi"),
        "no_language": f"COALESCE({r}.language, '') <> '' OR " + EDITED.format(r=r, f="language"),
        # yayın türü belirsiz: güvenilir tür bildiren kaydı ve tür düzeltmesi yok (Yayın türleri > Türü belirsiz eserler)
        "no_type": f"{r}.format_reliable OR " + EDITED.format(r=r, f="type_label"),
    }


GAPS = gap_conds("y")
# Kütüphane süzgeci (?missing=): eserin hiçbir kaydında yok. Takma ad mq: liste sorgusunun temsilci seçimi r. → y.
# değiştirir, iç sorgu y kullansaydı dış eserle karışırdı
MISSING_FILTERS = {k: "NOT EXISTS (SELECT 1 FROM records mq WHERE mq.work_id = {w} AND (" + c.replace("{", "{{").replace("}", "}}") + "))"
                   for k, c in gap_conds("mq").items()}
# kaynağın bildirdiği atıf sayısı (meta; OpenCitations sayısıyla en büyüğü alınırken)
META_CITED = r"CASE WHEN r.meta->>'cited_by' ~ '^\d{1,9}$' THEN (r.meta->>'cited_by')::int END"


UPSERT_RECORD = """INSERT INTO records (source, source_id, doi, entry_type, title, authors,
                                    year, container, citation_key, bibtex, meta, raw,
                                    language, norm_title, first_author, type_label, retracted, notice, is_preprint,
                                    has_abstract, cited_by, design_label, format_reliable, design_reliable)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
                       GREATEST(%s::int, (SELECT c.count FROM oc_citations c WHERE c.doi = lower(%s::text))), %s, %s, %s)
               ON CONFLICT (source, source_id) DO UPDATE SET
                   doi = EXCLUDED.doi, entry_type = EXCLUDED.entry_type,
                   title = EXCLUDED.title, authors = EXCLUDED.authors,
                   year = EXCLUDED.year, container = EXCLUDED.container,
                   bibtex = EXCLUDED.bibtex, meta = EXCLUDED.meta, raw = EXCLUDED.raw,
                   language = COALESCE((SELECT a.value FROM record_annotations a WHERE a.record_id = records.id
                                        AND a.kind = 'lang' AND a.label IN ('filled', 'corrected', 'manual') LIMIT 1),
                                       EXCLUDED.language),  -- dil tespiti (lang.validate) sıfırlanmaz
                   norm_title = EXCLUDED.norm_title,
                   first_author = EXCLUDED.first_author, type_label = EXCLUDED.type_label,
                   retracted = EXCLUDED.retracted, notice = EXCLUDED.notice, is_preprint = EXCLUDED.is_preprint,
                   has_abstract = EXCLUDED.has_abstract, cited_by = EXCLUDED.cited_by,
                   design_label = EXCLUDED.design_label, format_reliable = EXCLUDED.format_reliable,
                   design_reliable = EXCLUDED.design_reliable,
                   updated_at = now()
               RETURNING id, (xmax = 0) AS inserted"""


def _record_params(source: str, source_id: str, item: dict, meta: dict, bibtex: str, keys: dict) -> tuple:
    key = _KEY_RE.match(bibtex)
    return (source, source_id, meta.get("doi"), meta.get("entry_type"), meta.get("title"),
            "; ".join(meta.get("authors") or []), meta.get("year"), meta.get("container"),
            key.group(1) if key else None, bibtex, Jsonb(meta), Jsonb(item),
            keys.get("language") if keys.get("language") is not None else record_language(meta),
            keys.get("norm_title"), keys.get("first_author"), *_with_doi(flag_values(meta), meta))


def _with_doi(flags: tuple, meta: dict) -> tuple:
    """flag_values + atıf sayısının ardından DOI (OpenCitations sayısıyla en büyüğü için; UPSERT_RECORD / UPDATE_DERIVED)."""
    return (*flags[:6], meta.get("doi"), *flags[6:])


def _source_id(source_id: str | None, item: dict) -> str:
    """Kimliksiz kayıtlar içerikten türetilen özetle ayırt edilir."""
    return source_id or "sha1:" + hashlib.sha1(json.dumps(item, sort_keys=True).encode()).hexdigest()


# 3.1.4: bu uygulama sürecinin veritabanı bağlantı adı. Uygulama yeniden başlayınca önceki sürecin uzun sorguları
# (ör. mükerrer taraması parçaları) PostgreSQL'de sahipsiz olarak dakikalarca sürüyordu; yenileriyle birlikte belleği
# doldurup sunucuyu çökertti. Açılışta önceki süreçlerin bağlantıları kapatılır (terminate_orphans).
INSTANCE = f"kasghar:{uuid.uuid4().hex[:12]}"


def research_pool_sql(p: str) -> str:
    """Araştırmanın havuzu: herhangi bir aşamada (aşama başına son kararla) dışlanmamış eserler (work_id). 4.1.0:
    research_pool'dan okunur (durum sütunu tetikleyicilerle güncel). p: araştırma kimliğinin SQL'deki yeri
    (ör. "%s", "%(pid)s"; bir kez kullanılır). Mükerrer, ilişki, kimlik, metadata işleri ve Veri durumu sayıları
    yalnızca havuzla çalışır."""
    return f"SELECT rp.work_id FROM research_pool rp WHERE rp.project_id = {p} AND rp.state = 'in'"


_LANG_INDEX_LOCK = threading.Lock()   # kaynak dili dizinleri süreç içinde tek kez, sırayla kurulur (ensure_lang_indexes)

AUTO_REVIEWER = "Kasghar (otomatik)"  # review_records: literatür taramasının otomatik kararları (uygulamanın eski adı;
# kayıtlı kararlar bu adla yazıldığı için değiştirilmez)


class DatabaseUnavailable(Exception):
    pass


UPDATE_DERIVED = """UPDATE records SET title = %s, authors = %s, container = %s, doi = %s,
          citation_key = %s, bibtex = %s, meta = %s,
          language = COALESCE((SELECT a.value FROM record_annotations a WHERE a.record_id = records.id
                                 AND a.kind = 'lang' AND a.label IN ('filled', 'corrected', 'manual') LIMIT 1),
                              %s, language), norm_title = %s, first_author = %s,
          type_label = %s, retracted = %s, notice = %s, is_preprint = %s,
          has_abstract = %s, cited_by = GREATEST(%s::int, (SELECT c.count FROM oc_citations c WHERE c.doi = lower(%s::text))),
          design_label = %s, format_reliable = %s, design_reliable = %s
   WHERE id = %s"""


class Database:
    def __init__(self, url: str | None):
        self.url = url
        self._schema_ready = False
        self._pool: ConnectionPool | None = None
        self._lock = threading.Lock()
        self._suggest_mem: tuple | None = None
        # aynı ağır hesabı eşzamanlı istekler bir kez yapsın (açılışta önbellek boşken sayfalar ve yoklamalar aynı
        # sorguyu 4–5 kez birden çalıştırıyordu); kilidi alan hesaplar, diğerleri bekleyip önbellekten okur
        self._suggest_lock = threading.Lock()
        self._facets_lock = threading.Lock()
        self._merged_cache: tuple | None = None
        self._merged_thread: threading.Thread | None = None
        self._merged_lock = threading.Lock()
        self._grand_cache: tuple | None = None
        self._total_cache: dict[tuple, tuple] = {}
        self._fts_cache: tuple | None = None   # (okunma zamanı, query_lang.FTS | None)
        self._lang_report_cache: tuple | None = None

    @property
    def configured(self) -> bool:
        return bool(self.url)

    # 4.4.6 mükerrer önerilerinin önbelleği (imza, çiftler) bellekte ve app_state'te (SUGGEST_KEY): ilk hesap gerçek
    # veride 30–70 sn (kayıt tablosu belleğe sığmıyor); yeniden başlatınca imza değişmediyse kalıcı kopyadan okunur.
    # Önbelleği silen her yer (bağlama, çözme, ret, tarama, geri yükleme…) kalıcı kopyayı da siler.
    SUGGEST_KEY = "dup_suggest_cache"

    @property
    def _suggest_cache(self) -> tuple | None:
        return self._suggest_mem

    @_suggest_cache.setter
    def _suggest_cache(self, value) -> None:
        self._suggest_mem = value
        if value is None and self.url:
            try:
                with self.connect() as conn:
                    conn.execute("DELETE FROM app_state WHERE key = %s", (self.SUGGEST_KEY,))
            except Exception:   # veritabanı yoksa kalıcı kopya da yok
                pass

    @staticmethod
    def _sig_text(sig: tuple) -> str:
        return json.dumps(sig, default=str)

    def _suggest_load(self, conn, sig: tuple) -> list[dict] | None:
        row = conn.execute("SELECT value FROM app_state WHERE key = %s", (self.SUGGEST_KEY,)).fetchone()
        if not row:
            return None
        try:
            d = json.loads(row["value"])
        except ValueError:
            return None
        if d.get("sig") != self._sig_text(sig):
            return None
        self._suggest_mem = (sig, d["pairs"])
        self._suggest_hidden = d.get("hidden") or {}
        return d["pairs"]

    def _get_pool(self) -> ConnectionPool:
        """Bağlantı havuzu (her istekte yeni bağlantı açmak yerine); ilk kullanımda şema kurulur."""
        if self._pool is None:
            with self._lock:
                if self._pool is None:
                    try:
                        with psycopg.connect(self.url, connect_timeout=5) as conn:
                            if not self._schema_ready:
                                self._ensure_schema(conn)
                                self._schema_ready = True
                    except psycopg.OperationalError as e:
                        raise DatabaseUnavailable(f"Veritabanına bağlanılamadı: {e}") from None
                    self._pool = ConnectionPool(self.url, min_size=2, max_size=20, open=True,
                                                kwargs={"row_factory": dict_row, "connect_timeout": 5,
                                                        "application_name": INSTANCE},
                                                check=ConnectionPool.check_connection, name="kasghar")
        return self._pool

    def terminate_orphans(self) -> int:
        """Bu veritabanında önceki Kasghar süreçlerinden kalan bağlantıları (sahipsiz uzun sorgular dahil) kapatır.
        Yalnızca açılışta, sürdürülecek işler başlamadan çağrılır; başka veritabanlarına (test) dokunmaz."""
        with self.connect() as conn:
            return len(conn.execute(
                """SELECT pg_terminate_backend(pid) FROM pg_stat_activity
                   WHERE datname = current_database() AND application_name LIKE 'kasghar:%%'
                     AND application_name <> %s AND pid <> pg_backend_pid()""", (INSTANCE,)).fetchall())

    def src_lang_works_sql(self) -> str:
        """Kaynağın bildirdiği dili olan eserler kümesi (WORK_NO_SRC_LANG'ın küme karşılığı; parametresiz): dil tespiti
        yapılmamış kayıtta meta dili (records_srclang_idx) ya da tespit sonucunda declared. Çok eseri birden denetlerken
        eser başına NOT EXISTS'ten çok daha hızlı (araştırmada ~6 dk → ~35 sn)."""
        return (f"SELECT x.work_id FROM records x WHERE {self.META_LANG_OK.format(m='x.meta')} AND NOT EXISTS "
                "(SELECT 1 FROM record_annotations ya WHERE ya.record_id = x.id AND ya.kind = 'lang') "
                "UNION SELECT x.work_id FROM record_annotations ya JOIN records x ON x.id = ya.record_id "
                "WHERE ya.kind = 'lang' AND NULLIF(ya.data->>'declared', '') IS NOT NULL")

    def lang_index_sql(self) -> list[tuple[str, str]]:
        """Kaynak dili kısmi dizinleri (3.1.8): WORK_NO_SRC_LANG ve l. adımın sayıları meta'yı açmadan bunlara bakar."""
        return [("records_srclang_idx", "ON records (work_id, id) WHERE " + self.META_LANG_OK.format(m="meta")),
                ("records_srclang_en_idx", "ON records (work_id) WHERE " + self.META_LANG_EN.format(m="meta"))]

    def ensure_lang_indexes(self) -> list[str]:
        """Kaynak dili dizinlerini arka planda, tabloyu kilitlemeden kurar (CREATE INDEX CONCURRENTLY; her kaydın meta'sı
        bir kez okunur, büyük veritabanında dakikalar sürer). Şemaya konmaz: açılışı ve kayıt yazmayı bekletirdi. Yarıda
        kalan (geçersiz) dizin silinip yeniden kurulur. Dizin yokken sorgular yine doğru çalışır, yalnızca yavaştır."""
        built = []
        with _LANG_INDEX_LOCK, psycopg.connect(self.url, autocommit=True, application_name=INSTANCE) as conn:
            for name, body in self.lang_index_sql():
                row = conn.execute("""SELECT i.indisvalid FROM pg_class c JOIN pg_index i ON i.indexrelid = c.oid
                                      WHERE c.relname = %s""", (name,)).fetchone()
                if row and row[0]:
                    continue
                if row:
                    conn.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {name}")
                print(f"Dizin kuruluyor: {name}", flush=True)
                conn.execute(f"CREATE INDEX CONCURRENTLY IF NOT EXISTS {name} {body}")
                built.append(name)
                print(f"Dizin kuruldu: {name}", flush=True)
        return built

    @staticmethod
    def insert_decisions(conn, rows: list[tuple], on_conflict: str | None = None) -> int:
        """Kararları tek deyimde yazar (satırlar: project_id, record_id, stage, decision, reason, by_user, note).
        4.1.0: havuz tetikleyicisi deyim başına bir kez çalışır; satır satır executemany her satırda havuzu yeniden
        hesaplatırdı. on_conflict: None (çakışma hata), "nothing", "update" (kullanıcı kararıyla günceller), "auto"
        (otomatik karar: kullanıcı kararı korunur, değişmeyen satıra dokunulmaz)."""
        if not rows:
            return 0
        cols = list(zip(*rows))
        tail = {None: "", "nothing": " ON CONFLICT (project_id, record_id, stage) DO NOTHING",
                "update": """ ON CONFLICT (project_id, record_id, stage) DO UPDATE SET decision = EXCLUDED.decision,
                             reason = EXCLUDED.reason, by_user = EXCLUDED.by_user, note = EXCLUDED.note, decided_at = now()""",
                "auto": """ ON CONFLICT (project_id, record_id, stage) DO UPDATE SET decision = EXCLUDED.decision,
                           reason = EXCLUDED.reason, decided_at = now()
                           WHERE NOT research_decisions.by_user AND (research_decisions.decision, research_decisions.reason)
                                 IS DISTINCT FROM (EXCLUDED.decision, EXCLUDED.reason)"""}[on_conflict]
        return conn.execute(
            """INSERT INTO research_decisions (project_id, record_id, stage, decision, reason, by_user, note)
               SELECT * FROM unnest(%s::bigint[], %s::bigint[], %s::text[], %s::text[], %s::text[], %s::boolean[], %s::text[])"""
            + tail, [list(c) for c in cols]).rowcount

    def pool_count(self, research_id: int) -> int:
        """Havuzdaki (dışlanmamış) eser sayısı."""
        with self.connect() as conn:
            return conn.execute("SELECT count(*) AS n FROM research_pool WHERE project_id = %s AND state = 'in'",
                                (int(research_id),)).fetchone()["n"]

    @staticmethod
    def _ensure_schema(conn) -> None:
        """Şemayı kurar; şema metni değişmediyse (app_state schema_hash) hiç dokunmaz. ALTER TABLE ... IF NOT EXISTS
        sütun varken de tabloya özel kilit (AccessExclusiveLock) ister: her yeni süreç (ör. kapsayıcıda çalıştırılan
        bir betik) süren bir bakım işiyle kilitlenip onu deadlock ile durdurabiliyordu."""
        digest = hashlib.sha1(SCHEMA.encode()).hexdigest()
        try:
            row = conn.execute("SELECT value FROM app_state WHERE key = 'schema_hash'").fetchone()
        except psycopg.Error:
            conn.rollback()
            row = None
        if row and row[0] == digest:
            conn.rollback()
            return
        conn.execute(SCHEMA)
        conn.execute("""INSERT INTO app_state (key, value) VALUES ('schema_hash', %s)
                        ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, updated_at = now()""", (digest,))
        conn.commit()

    @contextmanager
    def connect(self):
        """Havuzdan bağlantı: blok sonunda işlem tamamlanır (hata varsa geri alınır) ve bağlantı havuza döner."""
        if not self.url:
            raise DatabaseUnavailable("Veritabanı yapılandırılmamış (DATABASE_URL tanımlı değil).")
        pool = self._get_pool()
        try:
            cm = pool.connection(timeout=10)
            conn = cm.__enter__()
        except (PoolTimeout, psycopg.OperationalError) as e:
            raise DatabaseUnavailable(f"Veritabanına bağlanılamadı: {e}") from None
        try:
            yield conn
        except BaseException as e:
            if not cm.__exit__(type(e), e, e.__traceback__):
                raise
        else:
            cm.__exit__(None, None, None)

    def status(self) -> dict:
        if not self.configured:
            return {"available": False, "message": "Veritabanı yapılandırılmamış."}
        try:
            with self.connect() as conn:   # önbellekli (her çağrıda tekil eser sayımı ~2 sn sürüyordu)
                works, records = self._grand_counts(conn)
            return {"available": True, "records": records, "works": works}
        except DatabaseUnavailable as e:
            return {"available": False, "message": str(e)}

    # --- uygulama durumu (tek seferlik bakımlar) ---
    def get_state(self, key: str) -> str | None:
        with self.connect() as conn:
            row = conn.execute("SELECT value FROM app_state WHERE key = %s", (key,)).fetchone()
        return row["value"] if row else None

    def set_state(self, key: str, value: str) -> None:
        with self.connect() as conn:
            conn.execute("""INSERT INTO app_state (key, value) VALUES (%s, %s)
                            ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, updated_at = now()""",
                         (key, value))

    # ======================================================================= #
    # Aramalar
    # ======================================================================= #
    @staticmethod
    def create_search(conn, source: str, keywords: str, from_year, to_year, max_results,
                      options: dict, fingerprint: str | None = None, since=None) -> int:
        row = conn.execute(
            """INSERT INTO searches (source, keywords, from_year, to_year, max_results, options,
                                     fingerprint, since)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s) RETURNING id""",
            (source, keywords, from_year, to_year, max_results, Jsonb(options),
             fingerprint, since)).fetchone()
        conn.commit()
        return row["id"]

    def import_records(self, filename: str, fmt: str, rows: list) -> dict:
        """İçe aktarılan kayıtları yazar. rows: (source_id, item, meta, bibtex, identifiers, keys)."""
        new = 0
        with self.connect() as conn:
            sid = self.create_search(conn, "import", filename, None, None, None, {"format": fmt})
            for i in range(0, len(rows), 500):
                new += self.save_records(conn, sid, "import", rows[i:i + 500])[0]
            self.finish_search(conn, sid, "done", len(rows), len(rows), new, complete=True)
        self.reconcile_works()
        return {"search_id": sid, "total": len(rows), "new": new}

    @staticmethod
    def search_record_count(conn, search_id: int) -> int:
        """Aramaya bağlı tekil kayıt sayısı (search_records)."""
        return conn.execute("SELECT count(*) AS n FROM search_records WHERE search_id = %s",
                            (search_id,)).fetchone()["n"]

    @staticmethod
    def finish_search(conn, search_id: int, status: str, total, saved: int, new: int,
                      error: str | None = None, complete: bool = False) -> None:
        conn.execute(
            """UPDATE searches SET status = %s, total_results = %s, saved_count = %s,
                      new_count = %s, error = %s, complete = %s, finished_at = now()
               WHERE id = %s""",
            (status, total, saved, new, error, complete, search_id))
        conn.commit()

    def list_searches(self) -> list[dict]:
        with self.connect() as conn:
            return conn.execute(
                """WITH ms AS (  -- aramanın ait olduğu literatür taraması (multi_searches.search_ids: kaynak -> arama)
                       SELECT DISTINCT ON ((e.value)::bigint) (e.value)::bigint AS sid, m.id AS multi_id,
                              m.keywords AS multi_keywords, m.state AS multi_state, m.created_at AS multi_created_at
                       FROM multi_searches m, jsonb_each_text(m.search_ids) e
                       WHERE e.value ~ '^[0-9]+$' ORDER BY (e.value)::bigint, m.id)
                   SELECT s.id, s.source, s.keywords, s.from_year, s.to_year, s.status,
                          s.total_results, s.saved_count, s.new_count, s.created_at,
                          s.complete, s.since, s.options,
                          ms.multi_id, ms.multi_keywords, ms.multi_state, ms.multi_created_at,
                          s.options->>'enrich_job' AS enrich_job,
                          (SELECT count(*) FROM search_records sr WHERE sr.search_id = s.id) AS record_count
                   FROM searches s LEFT JOIN ms ON ms.sid = s.id
                   ORDER BY s.created_at DESC, s.id DESC""").fetchall()

    def search_options(self, search_id: int) -> dict:
        with self.connect() as conn:
            r = conn.execute("SELECT options FROM searches WHERE id = %s", (search_id,)).fetchone()
        return dict(r["options"] or {}) if r else {}

    def backfill_search_fingerprints(self, fingerprint_fn) -> int:
        """Parmak izi olmayan eski aramalar: fingerprint_fn(source, keywords, options)
        -> str | None. Eski tamamlanmış aramaların 'complete' bilgisi de hesaplanır."""
        with self.connect() as conn:
            rows = conn.execute("""SELECT id, source, keywords, options, status, total_results,
                                          saved_count, max_results
                                   FROM searches WHERE fingerprint IS NULL""").fetchall()
            for r in rows:
                fp = fingerprint_fn(r["source"], r["keywords"], r["options"] or {})
                complete = (r["status"] == "done" and r["total_results"] is not None
                            and (r["max_results"] is None or r["max_results"] >= r["total_results"]))
                conn.execute("UPDATE searches SET fingerprint = %s, complete = %s WHERE id = %s",
                             (fp, complete, r["id"]))
            conn.commit()
        return len(rows)

    # ======================================================================= #
    # Kayıt yazma ve eser bağlama
    # ======================================================================= #
    @staticmethod
    def save_record(conn, search_id: int, source: str, source_id: str | None, item: dict,
                    meta: dict, bibtex: str, identifiers: dict, keys: dict) -> bool:
        """Kaydı ekler veya günceller, aramaya ve esere bağlar. Yeni eklendiyse True."""
        source_id = _source_id(source_id, item)
        row = conn.execute(UPSERT_RECORD, _record_params(source, source_id, item, meta, bibtex, keys)).fetchone()
        conn.execute("INSERT INTO search_records VALUES (%s, %s) ON CONFLICT DO NOTHING",
                     (search_id, row["id"]))
        Database.link_record(conn, row["id"], identifiers)
        return row["inserted"]

    @staticmethod
    def save_records(conn, search_id: int, source: str, rows: list) -> tuple[int, int]:
        """Kayıtları toplu yazar (büyük indirmeler ve içe aktarma): ekleme/güncelleme, arama bağları ve
        kimlikler tek istek dizisiyle (psycopg executemany / pipeline) gönderilir; eser bağlama kayıt başına
        yapılır. rows: (source_id, item, meta, bibtex, identifiers, keys). (veritabanına yeni eklenen, aramaya yeni
        bağlanan) kayıt sayılarını döndürür (yeniden gelen kayıt ikinci kez bağlanmaz ve sayılmaz)."""
        if not rows:
            return 0, 0
        rows = [(_source_id(sid, item), item, meta, bibtex, ids, keys) for sid, item, meta, bibtex, ids, keys in rows]
        out = []
        with conn.cursor() as cur:
            cur.executemany(UPSERT_RECORD, [_record_params(source, sid, item, meta, bibtex, keys)
                                            for sid, item, meta, bibtex, _, keys in rows], returning=True)
            while True:
                out.append(cur.fetchone())
                if not cur.nextset():
                    break
            ids = [r["id"] for r in out]
            cur.executemany("INSERT INTO search_records VALUES (%s, %s) ON CONFLICT DO NOTHING",
                            [(search_id, i) for i in ids])
            linked = max(0, cur.rowcount)
            cur.execute("DELETE FROM record_identifiers WHERE record_id = ANY(%s)", (ids,))
            cur.executemany("INSERT INTO record_identifiers VALUES (%s, %s, %s) ON CONFLICT DO NOTHING",
                            [(rid, k, v) for rid, (*_, idents, _k) in zip(ids, rows) for k, v in idents.items()])
        for rid, (*_, idents, _k) in zip(ids, rows):
            Database.link_record(conn, rid, idents, write_identifiers=False)
        return sum(1 for r in out if r["inserted"]), linked

    @staticmethod
    def update_derived(conn, record_id: int, meta: dict, bibtex: str, identifiers: dict,
                       keys: dict) -> None:
        """Ham veriden yeniden üretilen alanları yazar (bakım işleri)."""
        conn.execute(UPDATE_DERIVED, Database._derived_params(record_id, meta, bibtex, keys))
        Database.link_record(conn, record_id, identifiers)

    @staticmethod
    def _derived_params(record_id: int, meta: dict, bibtex: str, keys: dict) -> tuple:
        key = _KEY_RE.match(bibtex)
        return (meta.get("title"), "; ".join(meta.get("authors") or []), meta.get("container"),
                meta.get("doi"), key.group(1) if key else None, bibtex, Jsonb(meta), keys.get("language"),
                keys.get("norm_title"), keys.get("first_author"), *_with_doi(flag_values(meta), meta), record_id)

    @staticmethod
    def _blocked(conn, work_a: int, work_b: int) -> bool:
        """İki eserin kayıtları arasında 'aynı eser değil' işareti var mı?"""
        return conn.execute(
            """SELECT EXISTS (
                 SELECT 1 FROM not_duplicates nd
                 JOIN records a ON a.id = nd.record_a JOIN records b ON b.id = nd.record_b
                 WHERE (a.work_id = %s AND b.work_id = %s) OR (a.work_id = %s AND b.work_id = %s)
               ) AS x""", (work_a, work_b, work_b, work_a)).fetchone()["x"]

    @staticmethod
    def _merge_works(conn, target: int, other: int, manual: bool = False) -> bool:
        if target == other:
            return True
        if not manual and Database._blocked(conn, target, other):
            return False
        conn.execute("UPDATE records SET work_id = %s WHERE work_id = %s", (target, other))
        # COALESCE: öteki eser eşzamanlı bir birleştirmede silinmiş olabilir (alt sorgu NULL döner)
        conn.execute("""UPDATE works SET manual = manual OR %s
                                          OR COALESCE((SELECT manual FROM works WHERE id = %s), false)
                        WHERE id = %s""", (manual, other, target))
        conn.execute("DELETE FROM works WHERE id = %s", (other,))
        return True

    @staticmethod
    def _new_work(conn) -> int:
        return conn.execute("INSERT INTO works DEFAULT VALUES RETURNING id").fetchone()["id"]

    @staticmethod
    def link_record(conn, record_id: int, identifiers: dict, write_identifiers: bool = True) -> None:
        """Kaydın kimliklerini yazar ve aynı kimliği taşıyan kayıtların eserine bağlar.
        'Aynı eser değil' olarak işaretlenmiş kayıtlarla birleştirmez."""
        if write_identifiers:
            conn.execute("DELETE FROM record_identifiers WHERE record_id = %s", (record_id,))
            for kind, value in identifiers.items():
                conn.execute("INSERT INTO record_identifiers VALUES (%s, %s, %s)",
                             (record_id, kind, value))
            # PMC ID Converter'ın eklediği eksik kimlikler (kaynakta yok): yeniden üretimde kaybolmasın, eşleştirmeye girsin
            extra = {r["kind"]: r["value"] for r in conn.execute(
                """SELECT kind, value FROM record_annotations WHERE record_id = %s AND kind IN ('doi', 'pmid', 'pmcid')""",
                (record_id,)) if r["kind"] not in identifiers}
            for kind, value in extra.items():
                conn.execute("INSERT INTO record_identifiers VALUES (%s, %s, %s) ON CONFLICT DO NOTHING", (record_id, kind, value))
            identifiers = {**identifiers, **extra}
        current = conn.execute("SELECT work_id FROM records WHERE id = %s",
                               (record_id,)).fetchone()["work_id"]
        works = set()
        if identifiers:
            cond = " OR ".join("(ri.kind = %s AND ri.value = %s)" for _ in identifiers)
            params = [x for kv in identifiers.items() for x in kv]
            rows = conn.execute(
                f"""SELECT DISTINCT r.work_id FROM record_identifiers ri
                    JOIN records r ON r.id = ri.record_id
                    WHERE ({cond}) AND r.id <> %s AND r.work_id IS NOT NULL
                      AND NOT EXISTS (SELECT 1 FROM not_duplicates nd
                                      WHERE nd.record_a = least(r.id, %s)
                                        AND nd.record_b = greatest(r.id, %s))""",
                params + [record_id, record_id, record_id]).fetchall()
            works = {r["work_id"] for r in rows}
        if current is None and not works:
            conn.execute("UPDATE records SET work_id = %s WHERE id = %s",
                         (Database._new_work(conn), record_id))
            return
        candidates = sorted(works | ({current} if current else set()))
        target = candidates[0]
        if current is None:
            if Database._blocked_record(conn, record_id, target):
                conn.execute("UPDATE records SET work_id = %s WHERE id = %s",
                             (Database._new_work(conn), record_id))
                return
            conn.execute("UPDATE records SET work_id = %s WHERE id = %s", (target, record_id))
        for other in candidates[1:]:
            Database._merge_works(conn, target, other)

    @staticmethod
    def _blocked_record(conn, record_id: int, work_id: int) -> bool:
        return conn.execute(
            """SELECT EXISTS (SELECT 1 FROM not_duplicates nd JOIN records o
                                ON o.id IN (nd.record_a, nd.record_b) AND o.id <> %s
                              WHERE %s IN (nd.record_a, nd.record_b) AND o.work_id = %s) AS x""",
            (record_id, record_id, work_id)).fetchone()["x"]

    def reconcile_works(self) -> int:
        """Eşzamanlı kayıtlar veya eski veriler yüzünden aynı kimliği taşıyıp farklı
        eserlerde kalan kayıtları birleştirir; eseri olmayanlara eser açar."""
        merged = 0
        with self.connect() as conn:
            for r in conn.execute("SELECT id FROM records WHERE work_id IS NULL").fetchall():
                conn.execute("UPDATE records SET work_id = %s WHERE id = %s",
                             (self._new_work(conn), r["id"]))
            rows = conn.execute(
                """SELECT ri.kind, ri.value, array_agg(DISTINCT r.work_id ORDER BY r.work_id) AS works
                   FROM record_identifiers ri JOIN records r ON r.id = ri.record_id
                   GROUP BY 1, 2 HAVING count(DISTINCT r.work_id) > 1""").fetchall()
            for row in rows:
                live = [w for w in row["works"]
                        if conn.execute("SELECT 1 FROM works WHERE id = %s", (w,)).fetchone()]
                for other in live[1:]:
                    if self._merge_works(conn, live[0], other):
                        merged += 1
            conn.execute("DELETE FROM works w WHERE NOT EXISTS (SELECT 1 FROM records r WHERE r.work_id = w.id)")
            conn.commit()
        self._suggest_cache = None
        return merged

    # --- elle bağlama / çözme ---
    def link(self, record_a: int, record_b: int) -> None:
        """İki kaydın eserlerini elle birleştirir; aralarındaki 'aynı eser değil'
        işaretleri kaldırılır."""
        with self.connect() as conn:
            wa, wb = self._work_of(conn, record_a), self._work_of(conn, record_b)
            conn.execute(
                """DELETE FROM not_duplicates nd USING records a, records b
                   WHERE a.id = nd.record_a AND b.id = nd.record_b
                     AND ((a.work_id = %s AND b.work_id = %s) OR (a.work_id = %s AND b.work_id = %s))""",
                (wa, wb, wb, wa))
            target, other = sorted((wa, wb))
            self._merge_works(conn, target, other, manual=True)
            conn.execute("UPDATE works SET manual = true WHERE id = %s", (target,))
            conn.commit()
        self._suggest_cache = None

    def unlink(self, record_id: int) -> None:
        """Kaydı eserinden ayırır; eserin diğer kayıtlarıyla 'aynı eser değil' olarak
        işaretlenir ki otomatik bağlama tekrar birleştirmesin."""
        with self.connect() as conn:
            work = self._work_of(conn, record_id)
            others = [r["id"] for r in conn.execute(
                "SELECT id FROM records WHERE work_id = %s AND id <> %s", (work, record_id)).fetchall()]
            if not others:
                return
            conn.execute("UPDATE records SET work_id = %s WHERE id = %s", (self._new_work(conn), record_id))
            for o in others:
                self._mark_not_duplicate(conn, record_id, o)
            if len(others) == 1:
                conn.execute("UPDATE works SET manual = false WHERE id = %s", (work,))
            conn.commit()
        self._suggest_cache = None

    def dismiss(self, record_a: int, record_b: int) -> None:
        """Öneriyi reddeder: iki eserin tüm kayıt çiftleri 'aynı eser değil' olur."""
        with self.connect() as conn:
            wa, wb = self._work_of(conn, record_a), self._work_of(conn, record_b)
            ra = [r["id"] for r in conn.execute("SELECT id FROM records WHERE work_id = %s", (wa,))]
            rb = [r["id"] for r in conn.execute("SELECT id FROM records WHERE work_id = %s", (wb,))]
            for a in ra:
                for b in rb:
                    self._mark_not_duplicate(conn, a, b)
            conn.commit()
        self._suggest_cache = None

    def undismiss(self, record_a: int, record_b: int) -> None:
        """'Aynı eser değil' işaretini kaldırır; kimlikleri aynıysa yeniden bağlanırlar."""
        a, b = sorted((record_a, record_b))
        with self.connect() as conn:
            conn.execute("DELETE FROM not_duplicates WHERE record_a = %s AND record_b = %s", (a, b))
            for rid in (a, b):
                self.link_record(conn, rid, self.identifiers_of(conn, rid))
            conn.commit()
        self._suggest_cache = None

    @staticmethod
    def identifiers_of(conn, record_id: int) -> dict:
        return {r["kind"]: r["value"] for r in conn.execute(
            "SELECT kind, value FROM record_identifiers WHERE record_id = %s", (record_id,))}

    @staticmethod
    def _mark_not_duplicate(conn, a: int, b: int) -> None:
        a, b = sorted((a, b))
        conn.execute("INSERT INTO not_duplicates (record_a, record_b) VALUES (%s, %s) "
                     "ON CONFLICT DO NOTHING", (a, b))

    @staticmethod
    def _work_of(conn, record_id: int) -> int:
        row = conn.execute("SELECT work_id FROM records WHERE id = %s", (record_id,)).fetchone()
        if not row:
            raise KeyError(record_id)
        return row["work_id"]

    # ======================================================================= #
    # Mükerrer kayıtlar sayfası
    # ======================================================================= #
    @staticmethod
    def _members(conn, work_ids: list[int]) -> dict[int, list[dict]]:
        out: dict[int, list[dict]] = {w: [] for w in work_ids}
        if not work_ids:
            return out
        for r in conn.execute(
                f"""SELECT {SUMMARY_COLS},
                           (SELECT json_object_agg(kind, value) FROM record_identifiers ri
                             WHERE ri.record_id = r.id) AS identifiers
                    FROM records r WHERE r.work_id = ANY(%s) ORDER BY r.id""", (work_ids,)):
            out[r["work_id"]].append(r)
        return out

    @staticmethod
    def _shared_ids(members: list[dict]) -> list[str]:
        seen: dict[tuple, int] = {}
        for m in members:
            for kind, value in (m.get("identifiers") or {}).items():
                seen[(kind, value)] = seen.get((kind, value), 0) + 1
        return sorted({kind for (kind, _), n in seen.items() if n > 1})

    # Mükerrer kayıt taraması: her kayıt (x) için aday kayıtlar (y) dizinlerle bulunur ve benzerlik aynı
    # sorguda hesaplanır. Adaylar: aynı ilk yazar ve yıl farkı ≤ 1 (yıl öneri kuralında zaten gerekli;
    # yalnızca aynı yazarla aday üretmek Wang/Li gibi soyadlarında yüz milyonlarca çift demekti),
    # yılı olmayanlarda aynı ilk yazar, aynı normalleştirilmiş başlık, aynı ilk 40 karakter. Ön baskı ile
    # yayımlanmış sürüm mükerrer sayılmaz (İlişkiler sayfasında önerilir). Eski yöntemle (yazarda yıl
    # koşulu yok) 4.000 kayıtlık örnekte birebir aynı çiftler, ~8 kat hızlı.
    # 3.1.6: yılı olmayanlar iki ayrı dalda (x'in yılı yok / y'nin yılı yok; ikincisi kısmi dizinle: eskiden yılı olan
    # her kayıt için aynı soyadlı tüm kayıtlar tek tek eleniyordu), ön baskı koşulu aday üretiminde. Dar tarama
    # tablosunda (dup_scope) ek olarak trigram sayısıyla kesin eleme: similarity = ortak / (|A| + |B| − ortak) ≤
    # min(|A|, |B|) / max(|A|, |B|), yani trigram sayıları oranı eşiğin altındaysa benzerlik de altındadır (hiçbir
    # çift kaçmaz; pahalı similarity() çağrısı yapılmaz).
    # 4.5.4 lsh: dar tablonun bant karmaları (dup_lsh.py) varsa büyük yazar bloklarında (ab > %(ab_max)s) yazar dalı
    # yerine ortak bant (GIN dizini, &&); küçük bloklarda yazar dalı aynen
    @staticmethod
    def _dup_sql(t: str, nt: bool, lsh: bool = False) -> str:
        ntc = lambda a, b: f" AND {b}.nt >= {a}.nt * %(min)s AND {a}.nt >= {b}.nt * %(min)s" if nt else ""
        extra = (", nt" if nt else "") + (", ab, bands" if lsh else "")
        small = " AND x.ab <= %(ab_max)s" if lsh else ""
        band = (f"""
          UNION SELECT x.id, y.id FROM x JOIN {t} y ON x.ab > %(ab_max)s AND y.bands && x.bands
             AND y.first_author = x.first_author AND y.year BETWEEN x.year - 1 AND x.year + 1
             AND y.work_id <> x.work_id AND y.is_preprint = x.is_preprint{ntc('x', 'y')}""" if lsh else "")
        return f"""
        WITH x AS (SELECT id, work_id, norm_title, first_author, year, is_preprint{extra} FROM {t}
                   WHERE id = ANY(%(ids)s) AND norm_title <> ''),
        c AS (
          SELECT x.id AS a, y.id AS b FROM x JOIN {t} y ON x.first_author <> '' AND y.first_author = x.first_author
             AND y.year BETWEEN x.year - 1 AND x.year + 1 AND y.work_id <> x.work_id
             AND y.is_preprint = x.is_preprint{ntc('x', 'y')}{small}
          UNION SELECT x.id, y.id FROM x JOIN {t} y ON x.first_author <> '' AND x.year IS NULL
             AND y.first_author = x.first_author AND y.work_id <> x.work_id
          UNION SELECT x.id, y.id FROM x JOIN {t} y ON x.first_author <> '' AND y.year IS NULL
             AND y.first_author = x.first_author AND y.work_id <> x.work_id
          UNION SELECT x.id, y.id FROM x JOIN {t} y ON md5(y.norm_title) = md5(x.norm_title) AND y.work_id <> x.work_id
          UNION SELECT x.id, y.id FROM x JOIN {t} y ON length(x.norm_title) >= 40
             AND left(y.norm_title, 40) = left(x.norm_title, 40) AND y.work_id <> x.work_id{band})
        SELECT DISTINCT least(c.a, c.b) AS a, greatest(c.a, c.b) AS b,
               similarity(ra.norm_title, rb.norm_title) AS sim, length(ra.norm_title) AS len,
               (ra.year = rb.year) AS same_year, (ra.first_author <> '' AND ra.first_author = rb.first_author) AS same_author
        FROM c JOIN {t} ra ON ra.id = c.a JOIN {t} rb ON rb.id = c.b
        WHERE ra.is_preprint = rb.is_preprint{ntc('ra', 'rb')}
          AND (ra.year IS NULL OR rb.year IS NULL OR abs(ra.year - rb.year) <= 1)
          AND similarity(ra.norm_title, rb.norm_title) >= %(min)s"""

    DUP_SQL = _dup_sql.__func__("records", False)          # artımlı tarama: yeni kayıtlar tüm kütüphaneyle
    DUP_SCOPE_SQL = _dup_sql.__func__("dup_scope", True)   # tam / araştırma taraması: dar tarama tablosunda
    DUP_SCOPE_LSH_SQL = _dup_sql.__func__("dup_scope", True, True)   # 4.5.4 büyük yazar bloğu varsa
    DUP_CHUNK = 2000    # parça başına kayıt
    # paralel bağlantı: Admin > Ayarlar > Performans, yoksa DUP_WORKERS ortam değişkeni, yoksa çekirdek − 2 (2…6)
    DUP_WORKERS = int(os.environ.get("DUP_WORKERS") or max(2, min(6, (os.cpu_count() or 4) - 2)))
    # Admin > Ayarlar > Performans (settings.PERFORMANCE): {"dup_workers", "work_mem", "parallel"}
    tuning: dict = {}

    def dup_workers(self) -> int:
        n = self.tuning.get("dup_workers")
        return max(1, min(int(n), 4 * (os.cpu_count() or 4))) if n else self.DUP_WORKERS

    def apply_tuning(self, conn) -> None:
        """Ağır sorgular için oturum ayarları; SET LOCAL: yalnızca bu işlem süresince (havuzdaki bağlantıda kalmaz)."""
        mem, par = self.tuning.get("work_mem"), self.tuning.get("parallel")
        if mem and re.fullmatch(r"\d{1,4}MB", str(mem)):
            conn.execute(f"SET LOCAL work_mem = '{mem}'")
        if par not in (None, "") and str(par).isdigit():
            conn.execute(f"SET LOCAL max_parallel_workers_per_gather = {int(par)}")

    @staticmethod
    def _now_iso() -> str:
        return datetime.datetime.now(datetime.timezone.utc).isoformat()

    def _scan_since(self, conn):
        """Son mükerrer taramanın başladığı an (4.5.4 'since'; eski durumda taramanın bittiği an); tarama yoksa None."""
        row = conn.execute("SELECT value, updated_at FROM app_state WHERE key = 'duplicates_scan'").fetchone()
        if not row:
            return None
        try:
            since = json.loads(row["value"]).get("since")
        except (TypeError, ValueError):
            since = None
        return datetime.datetime.fromisoformat(since) if since else row["updated_at"]

    INCREMENTAL_SCOPE_MIN = 5000   # 4.5.4 bundan çok kayıt artımlı taranacaksa dar tablo (+ LSH) üzerinden

    def _scan_ids_scoped(self, progress, cancelled, state: dict, ids: list[int]) -> dict:
        """Verilen kayıtları bütün kütüphaneyle dar tablo üzerinden karşılaştırır; bu kayıtların önerileri yenilenir."""
        r = self._scan_dup_scope(progress, cancelled, state, "new", "true", {}, only=ids)
        if r.get("cancelled"):
            return r
        key = r["key"]
        with self.connect() as conn:
            candidates = conn.execute("SELECT count(*) AS n FROM dup_scan_rows WHERE scan_key = %s", (key,)).fetchone()["n"]
            progress("Sonuçlar kaydediliyor", candidates, candidates)
            conn.execute("DELETE FROM dup_pairs WHERE record_a = ANY(%s) OR record_b = ANY(%s)", (ids, ids))
            pairs = conn.execute(self.DUP_ACCEPT_SQL, {"key": key, "short": SHORT_TITLE, "strong": SIMILARITY_STRONG}).rowcount
            conn.execute("DELETE FROM dup_scan_rows WHERE scan_key = %s", (key,))
        self._drop_dup_scope()
        self._suggest_cache = None
        return {"candidates": candidates, "pairs": pairs, "scoped": len(ids)}

    def scan_duplicates_new(self, progress, cancelled, state: dict | None = None) -> dict:
        """Artımlı mükerrer tarama: son taramadan sonra eklenen kayıtlar ve 4.5.4'ten karşılaştırılan alanı (başlık,
        ilk yazar, yıl, ön baskı) sonradan değişen kayıtlar (dup_dirty) tüm veritabanıyla karşılaştırılır; bu kayıtların
        eski önerileri yenilenir, diğerleri korunur. Hiç tam tarama yoksa tam tarama gerekir."""
        state = {} if state is None else state
        started = state.setdefault("started", self._now_iso())
        with self.connect() as conn:
            since = self._scan_since(conn)
            if since is None:
                return {"pairs": 0, "scoped": 0, "summary": "Henüz tam tarama yapılmadı: önce tam tarama gerekir."}
            new = {r["id"] for r in conn.execute(
                "SELECT id FROM records WHERE created_at > %s AND norm_title <> ''", (since,))}
            marks = conn.execute("SELECT d.record_id AS id, r.norm_title <> '' AS ok FROM dup_dirty d "
                                 "JOIN records r ON r.id = d.record_id WHERE d.changed_at <= %s", (started,)).fetchall()
            changed = {r["id"] for r in marks if r["ok"]} - new
        ids = sorted(new | changed)
        if not ids:
            res = {"pairs": 0, "scoped": 0}
        else:
            res = (self._scan_ids_scoped(progress, cancelled, state, ids) if len(ids) > self.INCREMENTAL_SCOPE_MIN
                   else self.scan_duplicates(progress, cancelled, ids))
            if res.get("cancelled"):
                return res
        with self.connect() as conn:
            # yalnızca taranan işaretler: okunduktan sonra kaydedilen ya da yenilenen işaret sonraki taramaya kalır
            conn.execute("DELETE FROM dup_dirty WHERE changed_at <= %s AND record_id = ANY(%s)",
                         (started, [r["id"] for r in marks]))
            self.set_state_conn(conn, "duplicates_scan", json.dumps(
                {"at": self._now_iso(), "since": started, "incremental": True, "records": self._grand_counts(conn)[1],
                 "new_records": len(new), "changed_records": len(changed),
                 "pairs": conn.execute("SELECT count(*) AS n FROM dup_pairs").fetchone()["n"]}))
        self._suggest_cache = None
        return {**res, "new_records": len(new), "changed_records": len(changed),
                "summary": f"Son taramadan sonra eklenen {len(new)} ve bilgisi değişen {len(changed)} kayıt tarandı."}

    # 3.1.6 Dar tarama tablosu: taranacak kayıtların yalnızca karşılaştırmada kullanılan sütunları (geniş records
    # satırları ve JSONB meta okunmaz; tablo belleğe sığar) ve aday dizinleri. UNLOGGED (WAL yazılmaz; çökmede boşalır,
    # o zaman yeniden kurulur), yedeğe girmez (backup.DERIVED), tarama bitince / iptalde silinir. Tek tablo: taramalar
    # GRAPH_LOCK ile aynı anda çalışmaz; hangi taramaya ait olduğu app_state 'dup_scope' anahtarında.
    def _dup_scope_ready(self, conn, key: str) -> bool:
        if not conn.execute("SELECT to_regclass('dup_scope') AS t").fetchone()["t"]:
            return False
        row = conn.execute("SELECT value FROM app_state WHERE key = 'dup_scope'").fetchone()
        return bool(row and row["value"] == key and conn.execute("SELECT EXISTS (SELECT 1 FROM dup_scope) AS e").fetchone()["e"])

    def _build_dup_scope(self, conn, key: str, where: str, params: dict, progress=None) -> None:
        self.apply_tuning(conn)
        conn.execute("DROP TABLE IF EXISTS dup_scope")
        # ab: kaydın (ilk yazar, yıl) bloğunun büyüklüğü (4.5.4; büyük bloklarda yazar dalı yerine LSH)
        conn.execute(f"""CREATE UNLOGGED TABLE dup_scope AS
                         SELECT y.id, y.work_id, y.norm_title, y.first_author, y.year, y.is_preprint,
                                cardinality(show_trgm(y.norm_title)) AS nt,
                                count(*) OVER (PARTITION BY y.first_author, y.year) AS ab, NULL::int8[] AS bands
                         FROM records y WHERE y.norm_title <> '' AND y.work_id IS NOT NULL AND {where}""", params)
        conn.execute("ALTER TABLE dup_scope ADD PRIMARY KEY (id)")
        conn.execute("CREATE INDEX ON dup_scope (first_author, year)")
        conn.execute("CREATE INDEX ON dup_scope (first_author) WHERE year IS NULL")
        conn.execute("CREATE INDEX ON dup_scope (md5(norm_title))")
        conn.execute("CREATE INDEX ON dup_scope (left(norm_title, 40))")
        big = conn.execute("SELECT EXISTS (SELECT 1 FROM dup_scope WHERE first_author <> '' AND year IS NOT NULL AND ab > %s) AS b",
                           (dup_lsh.BLOCK_MAX,)).fetchone()["b"]
        if big:
            self._lsh_bands(conn, progress)
        conn.execute("ANALYZE dup_scope")
        self.set_state_conn(conn, "dup_scope", key)

    def _lsh_bands(self, conn, progress=None) -> None:
        """4.5.4 dar tablodaki kayıtların LSH bant karmaları (dup_lsh): trigram karmaları PostgreSQL'den (hashtext),
        MinHash numpy'da; bant karmaları geçici tablo üzerinden yazılır. BUCKET_MAX'tan kalabalık bantlar (aynı başlıklı
        yüzlerce kayıt: md5 dalı zaten eşler) silinir. GIN dizini && aramasında kullanılır."""
        # yalnızca büyük bloğu olan yazarların kayıtları (komşu yılın küçük bloğu da aday olabilir)
        pool = """first_author IN (SELECT first_author FROM dup_scope WHERE first_author <> '' AND year IS NOT NULL
                                   AND ab > %s)"""
        total = conn.execute(f"SELECT count(*) AS n FROM dup_scope WHERE {pool}", (dup_lsh.BLOCK_MAX,)).fetchone()["n"]
        conn.execute("CREATE TEMP TABLE IF NOT EXISTS lsh_tmp (id BIGINT, bands BIGINT[]) ON COMMIT DROP")
        done = 0
        with conn.cursor(name="lsh_read") as rd:
            rd.itersize = 20_000
            rd.execute(f"""SELECT id, ARRAY(SELECT hashtext(g) FROM unnest(show_trgm(norm_title)) g) AS h
                           FROM dup_scope WHERE {pool}""", (dup_lsh.BLOCK_MAX,))
            while True:
                rows = rd.fetchmany(20_000)
                if not rows:
                    break
                keep = [r for r in rows if r["h"]]
                bnd = dup_lsh.bands(dup_lsh.signatures([r["h"] for r in keep]))
                with conn.cursor() as wc, wc.copy("COPY lsh_tmp (id, bands) FROM STDIN") as cp:
                    cp.set_types(["int8", "int8[]"])
                    for r, b in zip(keep, bnd.tolist()):
                        cp.write_row((r["id"], b))
                done += len(rows)
                if progress:
                    progress("Tarama tablosu hazırlanıyor: başlık imzaları", done, total)
        conn.execute("UPDATE dup_scope d SET bands = t.bands FROM lsh_tmp t WHERE d.id = t.id")
        conn.execute("DROP TABLE lsh_tmp")
        conn.execute("""CREATE TEMP TABLE lsh_big ON COMMIT DROP AS
                        SELECT h FROM dup_scope, unnest(bands) h GROUP BY h HAVING count(*) > %s""", (dup_lsh.BUCKET_MAX,))
        conn.execute("""UPDATE dup_scope SET bands = ARRAY(SELECT h FROM unnest(bands) h WHERE h NOT IN (SELECT h FROM lsh_big))
                        WHERE bands && (SELECT coalesce(array_agg(h), '{}') FROM lsh_big)""")
        conn.execute("DROP TABLE lsh_big")
        conn.execute("CREATE INDEX dup_scope_bands_idx ON dup_scope USING gin (bands)")

    def _drop_dup_scope(self) -> None:
        with self.connect() as conn:
            conn.execute("DROP TABLE IF EXISTS dup_scope")
            conn.execute("DELETE FROM app_state WHERE key = 'dup_scope'")

    def _scan_dup_scope(self, progress, cancelled, state: dict, prefix: str, where: str, params: dict,
                        only: list[int] | None = None) -> dict:
        """Kapsamdaki kayıtları dar tablo üzerinden parça parça, paralel ve kaldığı yerden sürdürülebilir tarar. Parça
        sonuçları dup_scan_rows'a (scan_key = state.key) yazılır, state.next_id sıradaki kayıt numarasıdır (görev durumu
        olarak kalıcı; bir parça iki kez taranırsa çakışma yok sayılır). Dönüş: {key, scoped} ya da {cancelled}."""
        from bisect import bisect_left
        from concurrent.futures import ThreadPoolExecutor
        with self.connect() as conn:
            if "key" not in state:  # yeni tarama: aynı türden yarım taramaların (ve eski biçimli anahtarların) artıkları
                state.update(key=f"{prefix}:{uuid.uuid4().hex}", next_id=0)
                conn.execute("DELETE FROM dup_scan_rows WHERE scan_key LIKE %s OR position(':' in scan_key) = 0",
                             (prefix + ":%",))
            key = state["key"]
        with self.connect() as conn:
            if not self._dup_scope_ready(conn, key):
                progress("Tarama tablosu hazırlanıyor", 0, 0)
                self._build_dup_scope(conn, key, where, params, progress)
        with self.connect() as conn:
            ids = [r["id"] for r in conn.execute("SELECT id FROM dup_scope ORDER BY id")]
            lsh = bool(conn.execute("SELECT to_regclass('dup_scope_bands_idx') AS i").fetchone()["i"])
        sql = self.DUP_SCOPE_LSH_SQL if lsh else self.DUP_SCOPE_SQL
        if only is not None:   # artımlı: kapsam bütün kütüphane, taranan (x) yalnızca bu kayıtlar
            keep = set(only)
            ids = [i for i in ids if i in keep]
        done = bisect_left(ids, state["next_id"])
        rest = ids[done:]
        chunks = [rest[i:i + self.DUP_CHUNK] for i in range(0, len(rest), self.DUP_CHUNK)]

        def run(chunk):
            if cancelled():
                return None
            with self.connect() as c:
                self.apply_tuning(c)
                return c.execute(sql, {"ids": chunk, "min": SIMILARITY_MIN, "ab_max": dup_lsh.BLOCK_MAX}).fetchall()

        stage = "Benzer başlıklı kayıtlar aranıyor" + (" (kaldığı yerden)" if done else "")
        progress(stage, done, len(ids))
        with ThreadPoolExecutor(max_workers=self.dup_workers()) as pool:
            for chunk, part in zip(chunks, pool.map(run, chunks)):
                if part is None or cancelled():
                    break
                with self.connect() as c, c.cursor() as cur:  # parça sonucu kalıcı, sonra kontrol noktası
                    cur.executemany(
                        """INSERT INTO dup_scan_rows (scan_key, record_a, record_b, similarity, len, same_year, same_author)
                           VALUES (%s, %s, %s, %s, %s, %s, %s) ON CONFLICT DO NOTHING""",
                        [(key, r["a"], r["b"], r["sim"], r["len"], r["same_year"], r["same_author"]) for r in part])
                state["next_id"] = chunk[-1] + 1
                done += len(chunk)
                progress(stage, done, len(ids))
        if cancelled():
            with self.connect() as conn:
                conn.execute("DELETE FROM dup_scan_rows WHERE scan_key = %s", (key,))
            self._drop_dup_scope()
            return {"cancelled": True}
        return {"key": key, "scoped": len(ids)}

    # bellekteki taramayla aynı kural: kısa başlıkta çok yüksek benzerlik + aynı yıl + aynı yazar, uzun başlıkta güçlü
    # benzerlik ya da aynı yıl / yazar; tarama sırasında silinen kayıtlar atlanır
    DUP_ACCEPT_SQL = """
        INSERT INTO dup_pairs (record_a, record_b, similarity, same_year, same_author, score)
        SELECT s.record_a, s.record_b, s.similarity, coalesce(s.same_year, false), coalesce(s.same_author, false),
               s.similarity + 0.05 * coalesce(s.same_year, false)::int + 0.05 * coalesce(s.same_author, false)::int
        FROM dup_scan_rows s
        WHERE s.scan_key = %(key)s
          AND EXISTS (SELECT 1 FROM records WHERE id = s.record_a)
          AND EXISTS (SELECT 1 FROM records WHERE id = s.record_b)
          AND CASE WHEN s.len < %(short)s
                   THEN s.similarity >= 0.95 AND coalesce(s.same_year, false) AND coalesce(s.same_author, false)
                   ELSE s.similarity >= %(strong)s OR coalesce(s.same_year, false) OR coalesce(s.same_author, false) END
        ON CONFLICT DO NOTHING"""

    def scan_duplicates_resumable(self, progress, cancelled, state: dict) -> dict:
        """Tüm veritabanı taraması, kaldığı yerden sürdürülebilir (görev: duplicates). Kapsam taramanın
        başladığı andaki kayıtlardır (state.max_id; sonradan eklenenler sonraki taramaya kalır). Bitince öneriler tek
        işlemde dup_pairs'e aktarılır; iptal edilirse önceki öneriler korunur."""
        if "max_id" not in state:
            with self.connect() as conn:
                state["max_id"] = conn.execute("SELECT coalesce(max(id), 0) AS m FROM records").fetchone()["m"]
                state["started"] = self._now_iso()
        r = self._scan_dup_scope(progress, cancelled, state, "full", "y.id <= %(max_id)s", {"max_id": state["max_id"]})
        if r.get("cancelled"):
            return r
        key = r["key"]
        with self.connect() as conn:
            candidates = conn.execute("SELECT count(*) AS n FROM dup_scan_rows WHERE scan_key = %s", (key,)).fetchone()["n"]
            progress("Sonuçlar kaydediliyor", candidates, candidates)
            conn.execute("DELETE FROM dup_pairs")
            pairs = conn.execute(self.DUP_ACCEPT_SQL, {"key": key, "short": SHORT_TITLE, "strong": SIMILARITY_STRONG}).rowcount
            conn.execute("DELETE FROM dup_scan_rows WHERE scan_key = %s", (key,))
            # tarama tablosu başlangıçtaki değerlerle kuruldu: ondan sonraki değişiklikler sonraki artımlı taramaya kalır
            started = state.get("started") or self._now_iso()
            conn.execute("DELETE FROM dup_dirty WHERE changed_at <= %s", (started,))
            self.set_state_conn(conn, "duplicates_scan", json.dumps(
                {"at": self._now_iso(), "since": started, "records": self._grand_counts(conn)[1],
                 "candidates": candidates, "pairs": pairs}))
        self._drop_dup_scope()
        self._suggest_cache = None
        return {"candidates": candidates, "pairs": pairs}

    def scan_duplicates_research(self, research_id: int, progress, cancelled, state: dict) -> dict:
        """3.1.6 Araştırma içi tarama: yalnızca araştırmanın havuzundaki (dışlanmamış) eserlerin kayıtları arasında
        (iki taraf da havuzda); dar tarama tablosuyla ve kaldığı yerden sürdürülebilir. Yalnızca iki tarafı da havuzda
        olan öneriler yenilenir, diğerleri korunur. Havuz tablo kurulurken bir kez hesaplanır; tarama yeniden başlarsa
        (ör. uygulama çöktü, tablo boşaldı) o anki havuzla yeniden kurulur."""
        progress("Araştırmanın havuzu hesaplanıyor", 0, 0)
        r = self._scan_dup_scope(progress, cancelled, state, f"r{int(research_id)}",
                                 f"y.work_id IN ({research_pool_sql('%(pid)s')})", {"pid": research_id})
        if r.get("cancelled"):
            return r
        key = r["key"]
        with self.connect() as conn:
            candidates = conn.execute("SELECT count(*) AS n FROM dup_scan_rows WHERE scan_key = %s", (key,)).fetchone()["n"]
            progress("Sonuçlar kaydediliyor", candidates, candidates)
            conn.execute("""DELETE FROM dup_pairs p WHERE EXISTS (SELECT 1 FROM dup_scope s WHERE s.id = p.record_a)
                                                     AND EXISTS (SELECT 1 FROM dup_scope s WHERE s.id = p.record_b)""")
            pairs = conn.execute(self.DUP_ACCEPT_SQL, {"key": key, "short": SHORT_TITLE, "strong": SIMILARITY_STRONG}).rowcount
            conn.execute("DELETE FROM dup_scan_rows WHERE scan_key = %s", (key,))
        self._drop_dup_scope()
        self._suggest_cache = None
        return {"candidates": candidates, "pairs": pairs, "scoped": r["scoped"]}

    def scan_duplicates(self, progress, cancelled, record_ids: list[int] | None = None,
                        research_id: int | None = None) -> dict:
        """Benzer başlıklı kayıt çiftlerini hesaplayıp dup_pairs tablosuna yazar.
        progress(aşama, işlenen, toplam); cancelled() True ise iş bırakılır (tablo değişmez).
        record_ids verilirse yalnızca bu kayıtlardan birini içeren çiftler taranır ve güncellenir
        (literatür taraması: yeni gelen kayıtlar); diğer öneriler korunur. Kayıtlar parçalara
        bölünüp paralel bağlantılarla taranır. research_id: araştırmanın havuzu (scan_duplicates_research)."""
        from concurrent.futures import ThreadPoolExecutor
        if research_id is not None:
            return self.scan_duplicates_research(research_id, progress, cancelled, {})
        scope = set(record_ids) if record_ids is not None else None
        started = self._now_iso()
        with self.connect() as conn:
            ids = sorted(scope) if scope is not None else [
                r["id"] for r in conn.execute("SELECT id FROM records WHERE norm_title <> '' ORDER BY id")]
        chunks = [ids[i:i + self.DUP_CHUNK] for i in range(0, len(ids), self.DUP_CHUNK)]
        found: dict[tuple[int, int], dict] = {}

        def run(chunk):
            if cancelled():
                return []
            with self.connect() as c:
                self.apply_tuning(c)
                return c.execute(self.DUP_SQL, {"ids": chunk, "min": SIMILARITY_MIN}).fetchall()

        progress("Benzer başlıklı kayıtlar aranıyor", 0, len(ids))
        done = 0
        with ThreadPoolExecutor(max_workers=self.dup_workers()) as pool:
            for chunk, part in zip(chunks, pool.map(run, chunks)):
                for r in part:
                    found[(r["a"], r["b"])] = r
                done += len(chunk)
                progress("Benzer başlıklı kayıtlar aranıyor", done, len(ids))
        if cancelled():
            return {"cancelled": True}
        rows, pairs = list(found.values()), found
        with self.connect() as conn:
            keep = []
            for r in rows:
                same_year, same_author = bool(r["same_year"]), bool(r["same_author"])
                if r["len"] < SHORT_TITLE:
                    ok = r["sim"] >= 0.95 and same_year and same_author
                else:
                    ok = r["sim"] >= SIMILARITY_STRONG or same_year or same_author
                if ok:
                    keep.append((r["a"], r["b"], r["sim"], same_year, same_author,
                                 r["sim"] + 0.05 * same_year + 0.05 * same_author))
            progress("Sonuçlar kaydediliyor", len(pairs), len(pairs))
            if scope is not None:
                ids = sorted(scope)
                conn.execute("DELETE FROM dup_pairs WHERE record_a = ANY(%s) OR record_b = ANY(%s)", (ids, ids))
            else:
                conn.execute("DELETE FROM dup_pairs")
            with conn.cursor() as cur:
                cur.executemany("""INSERT INTO dup_pairs (record_a, record_b, similarity, same_year, same_author, score)
                                   VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT DO NOTHING""", keep)
            if scope is not None:
                self._suggest_cache = None
                return {"candidates": len(pairs), "pairs": len(keep), "scoped": len(scope)}
            self.set_state_conn(conn, "duplicates_scan", json.dumps(
                {"at": self._now_iso(), "since": started, "records": self._grand_counts(conn)[1],
                 "candidates": len(pairs), "pairs": len(keep)}))
            conn.execute("DELETE FROM dup_dirty WHERE changed_at <= %s", (started,))
        self._suggest_cache = None
        return {"candidates": len(pairs), "pairs": len(keep)}

    @staticmethod
    def set_state_conn(conn, key: str, value: str) -> None:
        conn.execute("""INSERT INTO app_state (key, value, updated_at) VALUES (%s, %s, now())
                        ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, updated_at = now()""", (key, value))

    # Öneri kuralları (gerçek veride 35.243 eser çifti önerisinin %75'i kimliği çelişen ayrı yayınlardı, ör.
    # Reactions Weekly'nin aynı başlıklı farklı olgu bildirimleri, bir derginin İngilizce / İspanyolca baskıları):
    # 1) iki eserin de DOI'si var ve ortak DOI yoksa ya da ikisinin de PMID'si var ve ortak değilse önerilmez (DOI / PMID
    #    yayını tekil tanımlar; ön baskı ↔ yayımlanmış sürüm İlişkiler'de izlenir);
    # 2) başlık en az GENERIC_TITLE_WORKS farklı eserde geçiyorsa (yer tutucu başlıklar: "pdf hosted at the … repository",
    #    "Editorial", ilaç adları…) yalnızca yıl ve ilk yazar da aynıysa önerilir;
    # 3) kalanlar "kesin" (CERTAIN_TITLE_LEN+ karakterlik aynı normalleştirilmiş başlık, aynı yıl, aynı ilk yazar; dergi ve
    #    sayfa çelişmiyor) ya da incelenecek olarak işaretlenir; kesinler topluca bağlanabilir.
    GENERIC_TITLE_WORKS = 5
    CERTAIN_TITLE_LEN = 40

    def _suggestion_pairs(self, conn) -> list[dict]:
        """Son taramanın (dup_pairs) sonuçlarından, şu an farklı eserlerdeki, reddedilmemiş ve yukarıdaki kurallardan
        geçen çiftler (eser çifti başına en iyisi; "certain" işaretli). Tarama yapılmadıysa boş. Gizlenen çiftlerin
        sayıları self._suggest_hidden'da."""
        # Önbellek imzası: tarama sonuçları (dup_pairs), ret (not_duplicates) ve ilişkiler. Elle bağlama / çözme / tarama /
        # reconcile_works önbelleği ayrıca siler. Arka plan işlerinin kayıt eklemesi ve kimlikle otomatik eser birleştirmesi
        # imzayı bozmaz (eskiden son kayıt numarası, eser ve kimlik sayısı imzadaydı: metadata tamamlama sürerken her
        # istekte öneriler, 1 milyon kayıtta ~20 sn, yeniden hesaplanıyordu); iş bitince reconcile_works önbelleği siler.
        # Bu arada birleşmiş bir çift öneride görünse de bağlamak zararsızdır (aynı eser).
        sig = self._suggest_sig(conn)
        if self._suggest_cache and self._suggest_cache[0] == sig:
            return self._suggest_cache[1]
        with self._suggest_lock:
            if self._suggest_cache and self._suggest_cache[0] == sig:
                return self._suggest_cache[1]
            hit = self._suggest_load(conn, sig)
            if hit is not None:
                return hit
            out = self._suggestion_pairs_compute(conn, sig)
            self.set_state_conn(conn, self.SUGGEST_KEY, json.dumps(
                {"sig": self._sig_text(sig), "pairs": out, "hidden": self._suggest_hidden}))
            return out

    @staticmethod
    def _suggest_sig(conn) -> tuple:
        r = conn.execute(
            """SELECT (SELECT count(*) FROM dup_pairs) AS p, (SELECT count(*) FROM not_duplicates) AS d,
                      (SELECT count(*) FROM relations) AS rn, (SELECT max(updated_at) FROM relations) AS ru""").fetchone()
        return tuple(r.values())

    def _suggestion_pairs_compute(self, conn, sig: tuple) -> list[dict]:
        # 4.4.6: gerçek veride (2,6 milyon kayıt, 190 bin çift) ilk hesap ~135 sn sürüyordu. Pahalı alanlar (sayfa:
        # meta JSONB'sinin bütünüyle açılması; yaygın başlık sayımı) yalnızca engellenmeyen, eser çifti başına en iyi ve
        # kimliği çelişmeyen çiftler için alınır; yaygın başlık sorgusu md5(norm_title) dizinini kullanır
        rows = conn.execute(
            """SELECT p.record_a AS a, p.record_b AS b, a.work_id AS wa, b.work_id AS wb, p.similarity AS sim,
                      p.same_year, p.same_author, p.score,
                      a.norm_title AS ta, b.norm_title AS tb, a.year AS ya, b.year AS yb,
                      a.first_author AS fa, b.first_author AS fb, a.container AS ca, b.container AS cb,
                      a.type_label AS xa, b.type_label AS xb, a.has_abstract AS aba, b.has_abstract AS abb
               FROM dup_pairs p JOIN records a ON a.id = p.record_a JOIN records b ON b.id = p.record_b
               WHERE a.work_id <> b.work_id""").fetchall()
        blocked = {(r["x"], r["y"]) for r in conn.execute(
            """SELECT DISTINCT least(a.work_id, b.work_id) AS x, greatest(a.work_id, b.work_id) AS y
               FROM not_duplicates nd JOIN records a ON a.id = nd.record_a
               JOIN records b ON b.id = nd.record_b
               UNION
               -- ilişkili yayınlar (ön baskı ↔ yayımlanmış, sürüm, düzeltme / geri çekme / endişe bildirimi ↔ makale)
               -- ayrı eserlerdir: aralarında reddedilmemiş bir ilişki varsa mükerrer önerilmez
               SELECT DISTINCT least(e.work_id, l.work_id), greatest(e.work_id, l.work_id)
               FROM relations rel JOIN records e ON e.id = rel.earlier_id JOIN records l ON l.id = rel.later_id
               WHERE rel.status <> 'dismissed' AND e.work_id <> l.work_id""")}
        best: dict[tuple, dict] = {}
        # eşit puanda küçük kayıt numaraları (4.4.6): satır sırası paralel sorguda değişir; önce seçilen kayıt çifti
        # (ve olasılık bandı) yenilemeden yenilemeye oynuyordu
        rank = lambda r: (r["score"], -min(r["a"], r["b"]), -max(r["a"], r["b"]))
        for r in rows:
            wa, wb = min(r["wa"], r["wb"]), max(r["wa"], r["wb"])
            if (wa, wb) in blocked:
                continue
            if (wa, wb) not in best or rank(r) > rank(best[(wa, wb)]):
                a, b = (r["a"], r["b"]) if r["wa"] == wa else (r["b"], r["a"])
                best[(wa, wb)] = {**r, "work_a": wa, "work_b": wb, "record_a": a, "record_b": b}
        works = sorted({w for k in best for w in k})
        ids: dict[int, dict[str, set]] = {}
        for r in conn.execute(
                """SELECT r.work_id, ri.kind, ri.value FROM record_identifiers ri JOIN records r ON r.id = ri.record_id
                   WHERE ri.kind IN ('doi', 'pmid') AND r.work_id = ANY(%s)""", (works,)):
            ids.setdefault(r["work_id"], {}).setdefault(r["kind"], set()).add(r["value"].lower())
        def conflict(wa, wb):
            x, y = ids.get(wa, {}), ids.get(wb, {})
            return any(x.get(k) and y.get(k) and not (x[k] & y[k]) for k in ("doi", "pmid"))
        hidden = {"identifier_conflict": 0, "generic_title": 0}
        kept = {}
        for k, p in best.items():
            if conflict(*k):
                hidden["identifier_conflict"] += 1
            else:
                kept[k] = p
        titles = sorted({t for p in kept.values() for t in (p["ta"], p["tb"]) if t})
        generic = {r["norm_title"] for r in conn.execute(
            """SELECT norm_title FROM records WHERE md5(norm_title) IN (SELECT md5(t) FROM unnest(%s::text[]) t)
               AND norm_title = ANY(%s) GROUP BY norm_title HAVING count(DISTINCT work_id) >= %s""",
            (titles, titles, self.GENERIC_TITLE_WORKS))}
        pages = {r["id"]: r["pages"] for r in conn.execute(
            "SELECT id, meta->>'pages' AS pages FROM records WHERE id = ANY(%s)",
            (sorted({x for p in kept.values() for x in (p["a"], p["b"])}),))}
        same = lambda u, v: not u or not v or u.strip().lower() == v.strip().lower()
        result = []
        for (wa, wb), p in kept.items():
            p["pa"], p["pb"] = pages.get(p["a"]), pages.get(p["b"])
            if (p["ta"] in generic or p["tb"] in generic) and not (p["same_year"] and p["same_author"]):
                hidden["generic_title"] += 1
                continue
            certain = bool(p["ta"] and p["ta"] == p["tb"] and len(p["ta"]) >= self.CERTAIN_TITLE_LEN
                           and p["ta"] not in generic and p["ya"] and p["ya"] == p["yb"] and p["fa"] and p["fa"] == p["fb"]
                           and same(p["ca"], p["cb"]) and same(p["pa"], p["pb"]))
            # 4.3.1 (B6): "aynı çalışma" olasılığı ve bandı (dup_prob; DOI'ler eser düzeyinde)
            prob = round(dup_prob.probability({
                "sim": p["sim"], "ta": p["ta"], "tb": p["tb"], "ya": p["ya"], "yb": p["yb"], "fa": p["fa"], "fb": p["fb"],
                "ca": p["ca"], "cb": p["cb"], "pa": p["pa"], "pb": p["pb"], "xa": p["xa"], "xb": p["xb"],
                "da": ids.get(wa, {}).get("doi"), "db": ids.get(wb, {}).get("doi"), "aba": p["aba"], "abb": p["abb"],
                "generic": p["ta"] in generic or p["tb"] in generic}), 3)
            result.append({"work_a": wa, "work_b": wb, "record_a": p["record_a"], "record_b": p["record_b"],
                           "similarity": round(p["sim"], 3), "same_year": p["same_year"],
                           "same_author": p["same_author"], "score": p["score"], "certain": certain,
                           "prob": 1.0 if certain else prob, "band": "high" if certain else dup_prob.band(prob)})
        result.sort(key=lambda x: -x["score"])
        self._suggest_cache = (sig, result)
        self._suggest_hidden = hidden
        return result

    MERGED_KEY = "cache:merged_count"
    MERGED_SQL = "SELECT count(*) AS n FROM (SELECT work_id FROM records GROUP BY 1 HAVING count(*) > 1) x"
    MERGED_SLOW_S = 2.0   # son hesap bundan uzun sürdüyse eski sayı hemen döner, yenisi arka planda

    def _merged_count(self, conn) -> int:
        """Birden çok kaydı olan eser sayısı: kayıt / eser imzasıyla önbellekli (bellekte ve app_state'te). 4.4.15: gerçek
        veride (2,6 milyon kayıt) soğuk hesap 25–76 sn sürüyordu ve Mükerrer kayıtlar özeti yeniden başlatmadan sonra
        3,5 dk bekliyordu. Kalıcı kopya imzası tutuyorsa ondan okunur. Tutmuyorsa (kayıt eklendi / eser birleşti): son hesap
        yavaşsa (MERGED_SLOW_S) eski sayı hemen döner, yenisi arka planda hesaplanır (merged_pending; arayüz bekleyip
        yeniden sorar); hızlıysa (küçük veritabanı) beklenir, sayı her zaman kesin."""
        sig = self._records_sig(conn)
        if self._merged_cache and self._merged_cache[0] == sig:
            return self._merged_cache[1]
        row = conn.execute("SELECT value FROM app_state WHERE key = %s", (self.MERGED_KEY,)).fetchone()
        try:
            saved = json.loads(row["value"]) if row else None
        except ValueError:
            saved = None
        if saved and saved.get("sig") == self._sig_text(sig):
            self._merged_cache = (sig, saved["n"])
            return saved["n"]
        if saved and isinstance(saved.get("n"), int) and (saved.get("secs") or 0) >= self.MERGED_SLOW_S:
            self._merged_refresh(sig)
            return saved["n"]
        return self._merged_compute(conn, sig)

    def _merged_compute(self, conn, sig: tuple) -> int:
        t0 = time.monotonic()
        n = conn.execute(self.MERGED_SQL).fetchone()["n"]
        self._merged_cache = (sig, n)
        self.set_state_conn(conn, self.MERGED_KEY, json.dumps({"sig": self._sig_text(sig), "n": n,
                                                               "secs": round(time.monotonic() - t0, 2)}))
        return n

    @property
    def merged_pending(self) -> bool:
        return self._merged_thread is not None and self._merged_thread.is_alive()

    def _merged_refresh(self, sig: tuple) -> None:
        """Birleşmiş eser sayısını arka planda yeniden hesaplar (aynı anda tek hesap)."""
        with self._merged_lock:
            if self.merged_pending:
                return

            def run():
                try:
                    with self.connect() as conn:
                        self._merged_compute(conn, sig)
                except Exception as e:   # sayı bir sonraki istekte yeniden denenir
                    print(f"Birleşmiş eser sayısı hesaplanamadı: {e}", flush=True)
            self._merged_thread = threading.Thread(target=run, daemon=True, name="merged-count")
            self._merged_thread.start()

    def duplicate_counts(self) -> dict:
        with self.connect() as conn:
            merged = self._merged_count(conn)
            dismissed = conn.execute("SELECT count(*) AS n FROM not_duplicates").fetchone()["n"]
            pairs = self._suggestion_pairs(conn)
            suggested = len(self._clusters(pairs))
            certain = len(self._clusters([p for p in pairs if p["certain"]]))
            hidden = dict(getattr(self, "_suggest_hidden", None) or {})
            scan = conn.execute("SELECT value FROM app_state WHERE key = 'duplicates_scan'").fetchone()
            at = self._scan_since(conn)
            since = conn.execute("SELECT count(*) AS n FROM records WHERE created_at > %s",
                                 (at,)).fetchone()["n"] if at else None
            changed = conn.execute("SELECT count(*) AS n FROM dup_dirty").fetchone()["n"] if at else None
        return {"suggested": suggested, "certain": certain, "hidden": hidden, "merged": merged,
                "merged_pending": self.merged_pending, "dismissed": dismissed,
                "last_scan": json.loads(scan["value"]) if scan else None, "new_since_scan": since,
                "changed_since_scan": changed}

    @staticmethod
    def _clusters(pairs: list[dict]) -> list[dict]:
        """Öneri çiftlerini birbirine bağlı eser gruplarına toplar (A≈B, B≈C -> {A, B, C});
        böylece aynı eser birden fazla kartta görünmez."""
        parent: dict[int, int] = {}

        def find(x):
            parent.setdefault(x, x)
            while parent[x] != x:
                parent[x] = parent[parent[x]]
                x = parent[x]
            return x
        for p in pairs:
            parent[find(p["work_a"])] = find(p["work_b"])
        groups: dict[int, dict] = {}
        for p in pairs:
            g = groups.setdefault(find(p["work_a"]), {"works": set(), "pairs": []})
            g["works"].update((p["work_a"], p["work_b"]))
            g["pairs"].append(p)
        out = []
        for g in groups.values():
            best = max(g["pairs"], key=lambda x: x["score"])
            prob = min(x.get("prob", 0.0) for x in g["pairs"])   # grubun en zayıf bağı
            out.append({"works": sorted(g["works"]), "pairs": g["pairs"], "score": best["score"],
                        "prob": prob, "band": dup_prob.band(prob) if prob < 1 else "high",
                        "certain": all(x.get("certain") for x in g["pairs"]),
                        "similarity": min(x["similarity"] for x in g["pairs"]),
                        "same_year": all(x["same_year"] for x in g["pairs"]),
                        "same_author": all(x["same_author"] for x in g["pairs"])})
        return sorted(out, key=lambda x: -x["score"])

    def suggestions(self, limit: int, offset: int, certain_only: bool = False,
                    research_id: int | None = None, band: str | None = None) -> dict:
        """Öneri grupları. Her grupta eserler (kayıtlarıyla), grubu oluşturan çiftler ve
        uyarılar: eserlerin DOI'leri veya dergileri farklıysa aynı başlıklı ayrı yayınlar
        (ör. aynı yazının farklı dergilerde yayımlanması) olabilir. research_id: yalnızca iki eseri de o araştırmada
        olan öneriler."""
        with self.connect() as conn:
            pairs = self._suggestion_pairs(conn)
            if research_id is not None:
                works = self.research_works(conn, research_id, self._pair_works(pairs))
                pairs = [p for p in pairs if p["work_a"] in works and p["work_b"] in works]
            # kesin eşleşenler: yalnızca kesin çiftlerden kurulan gruplar (karışık bir grubun kesin kısmı da bağlanabilsin)
            clusters = self._clusters([p for p in pairs if p["certain"]] if certain_only else pairs)
            bands = {b: 0 for b, _ in dup_prob.BANDS}
            for c in clusters:
                bands[c["band"]] += 1
            if band:   # 4.3.1: olasılık bandı (grubun en zayıf bağına göre)
                clusters = [c for c in clusters if c["band"] == band]
            page = clusters[offset: offset + limit]
            members = self._members(conn, sorted({w for c in page for w in c["works"]}))
        items = []
        for c in page:
            works = [{"work_id": w, "members": members.get(w, [])} for w in c["works"]]
            dois = {m["doi"].lower() for w in works for m in w["members"] if m.get("doi")}
            doi_by_work = [{m["doi"].lower() for m in w["members"] if m.get("doi")} for w in works]
            journals = {(m.get("container") or "").strip().lower() for w in works for m in w["members"]
                        if m.get("container")}
            warnings = []
            if sum(1 for d in doi_by_work if d) > 1 and len(dois) > 1 and not set.intersection(*[d for d in doi_by_work if d]):
                warnings.append("different_doi")
            if len(journals) > 1:
                warnings.append("different_journal")
            items.append({**{k: c[k] for k in ("score", "similarity", "same_year", "same_author", "certain", "prob",
                                               "band")},
                          "works": works, "warnings": warnings,
                          "pairs": [{"record_a": p["record_a"], "record_b": p["record_b"]} for p in c["pairs"]]})
        return {"total": len(clusters), "items": items, "bands": bands}

    def link_all_suggestions(self, skip_warned: bool, progress=None, cancelled=None, certain_only: bool = False,
                             research_id: int | None = None, band: str | None = None) -> dict:
        """Tüm öneri gruplarını bağlar (arka plan görevi; ilerleme ve iptal). skip_warned: DOI'leri
        veya dergileri farklı (ayrı yayın olabilecek) grupları atlar. İptalde o ana kadar
        bağlananlar korunur. research_id: yalnızca o araştırmadaki eserler arasındaki öneriler."""
        progress = progress or (lambda *a: None)
        progress("Öneri grupları hazırlanıyor", 0, 0)
        groups = self.suggestions(100_000, 0, certain_only, research_id=research_id, band=band)["items"]
        linked = skipped = 0
        for i, g in enumerate(groups, 1):
            if cancelled and cancelled():
                return {"linked": linked, "skipped": skipped, "total": len(groups), "cancelled": True,
                        "summary": f"{linked} grup bağlandı."}
            if skip_warned and g["warnings"] and not certain_only:
                skipped += 1
            else:
                reps = [w["members"][0]["id"] for w in g["works"] if w["members"]]
                for other in reps[1:]:
                    self.link(reps[0], other)
                linked += 1
            progress("Gruplar bağlanıyor", i, len(groups))
        return {"linked": linked, "skipped": skipped, "total": len(groups),
                "summary": f"{linked} grup bağlandı" + (f", {skipped} uyarılı grup atlandı." if skipped else ".")}

    def merged_works(self, limit: int, offset: int) -> dict:
        with self.connect() as conn:
            total = self._merged_count(conn)
            rows = conn.execute(
                """SELECT r.work_id, w.manual, max(r.updated_at) AS last FROM records r
                   JOIN works w ON w.id = r.work_id
                   GROUP BY r.work_id, w.manual HAVING count(*) > 1
                   ORDER BY last DESC, r.work_id DESC LIMIT %s OFFSET %s""", (limit, offset)).fetchall()
            members = self._members(conn, [r["work_id"] for r in rows])
        items = []
        for r in rows:
            m = members[r["work_id"]]
            items.append({"work_id": r["work_id"], "manual": r["manual"], "members": m,
                          "shared": self._shared_ids(m)})
        return {"total": total, "items": items}

    def dismissed_pairs(self, limit: int, offset: int) -> dict:
        with self.connect() as conn:
            total = conn.execute("SELECT count(*) AS n FROM not_duplicates").fetchone()["n"]
            rows = conn.execute("""SELECT record_a, record_b, created_at FROM not_duplicates
                                   ORDER BY created_at DESC LIMIT %s OFFSET %s""",
                                (limit, offset)).fetchall()
            ids = sorted({x for r in rows for x in (r["record_a"], r["record_b"])})
            recs = {r["id"]: r for r in conn.execute(
                f"""SELECT {SUMMARY_COLS},
                           (SELECT json_object_agg(kind, value) FROM record_identifiers ri
                             WHERE ri.record_id = r.id) AS identifiers
                    FROM records r WHERE r.id = ANY(%s)""", (ids,))}
        return {"total": total, "items": [
            {"record_a": r["record_a"], "record_b": r["record_b"], "created_at": r["created_at"],
             "a": recs.get(r["record_a"]), "b": recs.get(r["record_b"])} for r in rows]}

    # ======================================================================= #
    # Liste, filtreler, ayrıntı, dışa aktarma (eser başına tek satır)
    # ======================================================================= #
    # 4.5.4 Kütüphane arama dizini (work_search bütün eserler için; api_search_index): app_state LIBRARY_INDEX =
    # {"version", "at", ...}; sürüm güncelse özet / anahtar kelime terimleri dizinden aranır (query.FTS)
    LIBRARY_INDEX = "library_search_index"
    FTS_TTL = 10   # sn: durum her sorguda okunmasın
    fts_version: str | None = None   # api_search_index verir (textsearch.VERSION + DERIVE_VERSION; db core'u bilmez)

    def library_fts(self):
        now = time.monotonic()
        if self._fts_cache and now - self._fts_cache[0] < self.FTS_TTL:
            return self._fts_cache[1]
        val = None
        try:
            raw = self.get_state(self.LIBRARY_INDEX)
            st = json.loads(raw) if raw else None
            if st and self.fts_version and st.get("version") == self.fts_version and st.get("at"):
                val = query_lang.FTS(since=datetime.datetime.fromisoformat(st["at"]))
        except Exception:   # durum okunamazsa düz metin araması (eski davranış)
            val = None
        self._fts_cache = (now, val)
        return val

    def _where(self, f: RecordFilter) -> tuple[str, list]:
        where, params = [], []
        if f.search_id:
            where.append("r.id IN (SELECT record_id FROM search_records WHERE search_id = %s)")
            params.append(f.search_id)
        if f.collection_id:  # araştırma kümesinin eserleri (eser düzeyinde)
            where.append("r.work_id IN (SELECT x.work_id FROM research_collection_records cr JOIN records x "
                         "ON x.id = cr.record_id WHERE cr.collection_id = %s)")
            params.append(f.collection_id)
        if f.research_id and f.research_included:
            # araştırma havuzu (research_pool, durum sütunu tetikleyicilerle güncel): herhangi bir aşamada (aşamanın
            # son kararıyla) dışlanan eserler hariç araştırmanın eserleri
            where.append(f"r.work_id IN ({research_pool_sql('%s')})")
            params.append(f.research_id)
        elif f.research_id:  # araştırmanın eserleri (eser düzeyinde)
            where.append("r.work_id IN (SELECT x.work_id FROM research_records rr JOIN records x ON x.id = rr.record_id "
                         "WHERE rr.project_id = %s)")
            params.append(f.research_id)
        if f.fulltext_only:
            where.append("r.work_id IN (SELECT fr.work_id FROM fulltexts ft "
                         "JOIN records fr ON fr.id = ft.record_id)")
        if f.q:  # sorgu dili: AND/OR/NOT, "ifade", alan:, * (query.py); QueryError yukarı iletilir
            cond, qparams = query_lang.where(f.q, include_fulltext=f.fulltext_only, fts=self.library_fts())
            if cond:
                where.append(cond)
                params += qparams
        if f.year_from:
            where.append("r.year >= %s")
            params.append(f.year_from)
        if f.year_to:
            where.append("r.year <= %s")
            params.append(f.year_to)
        if f.types:
            where.append(f"{TYPE_EXPR} = ANY(%s)")
            params.append(list(f.types))
        if f.designs:   # çalışma türü (eser düzeyinde değil, kaydın kendi türü; "" = belirtilmemiş)
            where.append("COALESCE(r.design_label, '') = ANY(%s)")
            params.append(list(f.designs))
        if f.languages:
            where.append("COALESCE(r.language, '') = ANY(%s)")
            params.append(list(f.languages))
        if f.sources:
            where.append("r.source = ANY(%s)")
            params.append(list(f.sources))
        if f.tags:
            where.append("EXISTS (SELECT 1 FROM (" + TAGS_OF_WORK.format(w="r.work_id")
                         + ") t, jsonb_array_elements_text(t.value) tag WHERE tag = ANY(%s))")
            params.append(list(f.tags))
        rel = [RELATION_FILTERS[k].format(w="r.work_id") for k in f.relations if k in RELATION_FILTERS]
        if rel:  # seçilenlerden herhangi biri
            where.append("(" + " OR ".join(rel) + ")")
        for k in f.exclude:  # hariç tut: kümedeki eserler listelenmez
            if k in RELATION_FILTERS:
                where.append("NOT " + RELATION_FILTERS[k].format(w="r.work_id"))
        if f.has_abstract:  # eserin bu kaydında özet var (eser, kayıtlarından biri uyunca listelenir)
            where.append(HAS_ABSTRACT.format(r="r"))
        if f.min_cited:
            where.append(CITED_BY.format(r="r") + " >= %s")
            params.append(f.min_cited)
        if f.lang_check == "unchecked":  # dil doğrulaması yapılmamış kayıtlar
            where.append("NOT EXISTS (SELECT 1 FROM record_annotations a WHERE a.record_id = r.id AND a.kind = 'lang')")
        elif f.lang_check in LANG_CHECKS:
            where.append("EXISTS (SELECT 1 FROM record_annotations a WHERE a.record_id = r.id AND a.kind = 'lang' "
                         "AND a.label = ANY(%s))")
            params.append(list(LANG_CHECKS[f.lang_check]))
        if f.missing in MISSING_FILTERS:
            where.append(MISSING_FILTERS[f.missing].format(w="r.work_id"))
        return (f"WHERE {' AND '.join(where)}" if where else ""), params

    @staticmethod
    def _order(sort: str, desc: bool) -> str:
        """Boşlar sonda. 4.4.31: boş olamayan sütunda NULLS LAST yazılmaz (sonuç aynı): azalan sırada dizinin sırasıyla
        (created_at DESC, id DESC) eşleşmediği için Eklenme sıralaması bütün tabloyu tarıyordu (ilk sayfa 2,5–16 sn)."""
        expr = SORTS.get(sort, SORTS["created"])
        d = "DESC" if desc else "ASC"
        nulls = "" if sort in NOT_NULL_SORTS or sort not in SORTS else " NULLS LAST"
        return f"ORDER BY {expr} {d}{nulls}, r.id {d}"

    def _representatives(self, f: RecordFilter) -> tuple[str, list]:
        """Filtreye uyan kayıtlardan her eser için bir temsilci (en küçük kimlikli). Anti-join: kaydın eserinde filtreye
        uyan daha küçük kimlikli kayıt yoksa temsilcidir (filtre koşulu ikinci takma adla, y, yeniden kurulur).
        Eskiden DISTINCT ON (work_id) ile tüm kayıtlar sıralanıyordu: 1 milyon kayıtta liste sayfası ~5,8 sn, bununla
        ~0,5 sn (sıralama dizinliyse LIMIT erken durur)."""
        clause, params = self._where(f)
        cond = clause[len("WHERE "):] if clause else ""
        ycond = re.sub(r"\br\.", "y.", cond)   # tr., rel., x. gibi diğer takma adlar etkilenmez
        anti = ("NOT EXISTS (SELECT 1 FROM records y WHERE y.work_id = r.work_id AND y.id < r.id"
                + (f" AND ({ycond})" if cond else "") + ")")
        return (f"SELECT r.* FROM records r WHERE {f'({cond}) AND ' if cond else ''}{anti}",
                params + params if cond else [])

    @staticmethod
    def writes_sig(conn, tables) -> tuple:
        """4.4.30 tabloların kaydedilmiş yazma izi (table_writes): tablo başına (sayı, en küçük, en büyük numara). Kesin;
        yazma yokken hep aynı, kaydedilmiş her yazmada değişir (birkaç ms; dizinden)."""
        rows = {r["tbl"]: (r["n"], r["lo"], r["hi"]) for r in conn.execute(
            """SELECT tbl, count(*) AS n, min(id) AS lo, max(id) AS hi FROM table_writes WHERE tbl = ANY(%s)
               GROUP BY tbl""", (list(tables),))}
        return tuple((t, *rows.get(t, (0, 0, 0))) for t in sorted(tables))

    @staticmethod
    def _records_sig(conn) -> tuple:
        """Kayıt / eser kümesi imzası: son kayıt numarası, eser sayısı ve son kayıt silme damgası (kesin; 4.1.4'ten beri
        kayıt sayısı yerine silme tetikleyicisinin damgası: count(*) büyük tabloda ~100 sn sürebiliyordu). Kayıtların içeriğindeki
        güncellemeler (ör. arka planda metadata tamamlama) imzayı bozmaz: buna bağlı sayımlar (eser / kayıt sayısı,
        birleşmiş eserler, çalışmanın kaynakları) yalnızca kayıt eklenince / silinince ya da eserler birleşince değişir.
        (pg_stat yazma sayaçları her güncellemede değiştiği için önbellekleri sürekli bozuyordu.)"""
        exact = conn.execute("""SELECT (SELECT max(id) FROM records) AS m, (SELECT count(*) FROM works) AS w,
                                       (SELECT value FROM app_state WHERE key = 'records_deleted') AS d""").fetchone()
        return (exact["m"], exact["w"], exact["d"])

    def _grand_counts(self, conn) -> tuple[int, int]:
        """Tüm eser ve kayıt sayısı (her liste isteğinde ~2 sn sürüyordu): kayıt / eser yazma sayaçlarıyla önbellekli."""
        sig = self._records_sig(conn)
        if self._grand_cache and self._grand_cache[0] == sig:
            return self._grand_cache[1]
        g = conn.execute("SELECT count(DISTINCT work_id) AS n, count(*) AS recs FROM records").fetchone()
        self._grand_cache = (sig, (g["n"], g["recs"]))
        return self._grand_cache[1]

    # filtrelerin baktığı ve kesin bileşeni olmayan tablolar (diğerleri aşağıda kesin değerle izlenir). records da
    # burada: süzgeçler kayıt içeriğine (yıl, tür, dil, özet…) bakar ve metadata tamamlama bunları günceller
    # filtrelerin baktığı tablolar (araştırma havuzu research_pool kararlar, araştırma kayıtları ve kayıtların eseri
    # değişince tetikleyicilerle değişir; hepsi izleniyor). 4.4.31: imza yalnızca yazma izi; eskiden ek olarak büyük
    # tabloları sayan kesin değerler (2 milyon kararda count(*)) her liste isteğinde ~1 sn sürüyordu
    TOTAL_TABLES = ("records", "works", "record_edits", "record_annotations", "relations", "fulltexts", "type_overrides",
                    "search_records", "research_records", "research_decisions", "research_collection_records")
    TOTAL_CACHE_SIZE = 32

    def _filtered_total(self, conn, clause: str, params: list) -> int:
        """Filtreye uyan eser sayısı. Sayfa değiştirirken aynı filtre yeniden sayılmasın diye (büyük çalışmada / dil
        süzgecinde 1,5–3 sn) filtre başına önbellekli; imza filtrelerin baktığı tabloların yazma izi (writes_sig)."""
        sig = self.writes_sig(conn, self.TOTAL_TABLES)
        key = (clause, repr(params))
        hit = self._total_cache.get(key)
        if hit and hit[0] == sig:
            return hit[1]
        n = conn.execute(f"SELECT count(DISTINCT r.work_id) AS n FROM records r {clause}", params).fetchone()["n"]
        if len(self._total_cache) >= self.TOTAL_CACHE_SIZE:
            self._total_cache.pop(next(iter(self._total_cache)))
        self._total_cache[key] = (sig, n)
        return n

    # 4.5.4 metin sorgusunda sayfa: eşleşen kayıtlar önce ayrılır (dizinle), eser başına temsilci (en küçük kimlik) ve
    # sıralama onların üzerinde. Sıralama dizini boyunca yürüyüp her satırda koşulu denetleyen plan, eşleşmeler
    # sıralamanın başında seyrekse (yeni eklenenlerde "sepsis" az) yüz binlerce satır okuyordu (2,6 milyon kayıtta
    # 15–100 sn; bununla 2–10 sn). Eşleşme çok genişse (ör. tek harf) eski plan erken durduğu için daha hızlı.
    MATCH_FIRST_MAX = 600_000

    def _page_match_first(self, conn, clause: str, params: list, sort: str, desc: bool, limit: int, offset: int) -> list:
        expr = SORTS.get(sort, SORTS["created"])
        d = "DESC" if desc else "ASC"
        nulls = "" if sort in NOT_NULL_SORTS or sort not in SORTS else " NULLS LAST"
        return [r["id"] for r in conn.execute(
            f"""WITH m AS MATERIALIZED (SELECT r.id, r.work_id, {expr} AS k FROM records r {clause}),
                     rep AS (SELECT DISTINCT ON (work_id) id, k FROM m ORDER BY work_id, id)
                SELECT id FROM rep ORDER BY k {d}{nulls}, id {d} LIMIT %s OFFSET %s""", params + [limit, offset])]

    def list_records(self, f: RecordFilter, sort: str, desc: bool,
                     limit: int, offset: int) -> dict:
        clause, params = self._where(f)
        reps, rparams = self._representatives(f)
        with self.connect() as conn:
            grand, grand_records = self._grand_counts(conn)
            total = self._filtered_total(conn, clause, params) if clause else grand
            if f.q and total <= self.MATCH_FIRST_MAX:
                page_ids = self._page_match_first(conn, clause, params, sort, desc, limit, offset)
            else:
                page_ids = [r["id"] for r in conn.execute(
                    f"SELECT r.id FROM ({reps}) r {self._order(sort, desc)} LIMIT %s OFFSET %s",
                    rparams + [limit, offset])]
            items = conn.execute(
                f"""SELECT r.id, r.source, r.title, r.authors, r.year, r.container,
                           r.entry_type, r.doi, r.language, r.created_at, r.work_id,
                           {TYPE_EXPR} AS type_label, r.design_label, r.design_reliable,
                           r.meta->>'publisher' AS publisher,
                           {CITED_BY.format(r="r")} AS cited_by,
                           w.n AS work_size, w.sources AS work_sources,
                           EXISTS (SELECT 1 FROM fulltexts ft JOIN records fr ON fr.id = ft.record_id
                                    WHERE fr.work_id = r.work_id) AS has_fulltext
                    FROM records r
                    JOIN LATERAL (SELECT count(*) AS n, array_agg(DISTINCT source ORDER BY source) AS sources
                                  FROM records x WHERE x.work_id = r.work_id) w ON true
                    WHERE r.id = ANY(%s)""", (page_ids,)).fetchall()
            order = {rid: i for i, rid in enumerate(page_ids)}
            items.sort(key=lambda i: order[i["id"]])
            work_ids = [i["work_id"] for i in items]
            flags = self.relation_flags(conn, work_ids)
            edits = self.work_edits(conn, work_ids)
            family = self.work_family(conn, work_ids)
        for i in items:
            i["rel"] = flags.get(i["work_id"], {})
            fam = family.get(i["work_id"]) or {}
            i["children"], i["parents"] = fam.get("children", []), fam.get("parents", [])
            e = edits.get(i["work_id"])
            if e:  # elle düzeltmeler listede de görünür (sıralama/filtre kaynak değerlerine göredir)
                for k in ("title", "year", "container", "publisher", "doi", "language", "type_label"):
                    if k in e:
                        i[k] = e[k]["value"]
                if "authors" in e:
                    i["authors"] = "; ".join(e["authors"]["value"] or [])
                i["tags"] = (e.get("tags") or {}).get("value") or []
                i["edited"] = sorted(k for k in e if k != "tags")
        # liste eser başınadır (aynı yayının kaynaklardaki kayıtları tek satır); grand_records tek tek kayıtlar
        return {"total": total, "grand_total": grand, "grand_records": grand_records, "items": items}

    # ======================================================================= #
    # Yayın ilişkileri
    # ======================================================================= #
    # Listede iç içe gösterim: ilişkinin "ana" tarafı yayımlanmış / yeni sürüm ya da özgün makale, "alt" tarafı ön baskı,
    # eski sürüm ya da bildirim (düzeltme, geri çekme, endişe). relations: preprint/version'da earlier = alt,
    # bildirimlerde later = alt.
    FAMILY_CHILD_LIMIT = 12

    @staticmethod
    def work_family(conn, work_ids: list[int]) -> dict[int, dict]:
        """Sayfadaki eserlerin doğrulanmış ilişki ailesi: {work_id: {children: [alt eser özeti], parents: [ana eser]}}.
        İki tarafı aynı esere bağlanmış ilişkiler yok sayılır."""
        if not work_ids:
            return {}
        # 4.4.31: sayfadaki eserlerin kayıtlarından başlar (dizinle); eskiden bütün doğrulanmış ilişkiler kayıtlarla
        # birleştirilip sonra süzülüyordu (sayfa başına 0,3–2 sn)
        rows = conn.execute(
            """WITH ids AS (SELECT id FROM records WHERE work_id = ANY(%(w)s)),
               rr AS (SELECT r.* FROM relations r WHERE r.id IN (
                        SELECT id FROM relations WHERE earlier_id IN (SELECT id FROM ids)
                        UNION SELECT id FROM relations WHERE later_id IN (SELECT id FROM ids))),
               rel AS (
                 SELECT r.kind,
                        CASE WHEN r.kind IN ('preprint', 'version') THEN l.work_id ELSE e.work_id END AS parent,
                        CASE WHEN r.kind IN ('preprint', 'version') THEN e.work_id ELSE l.work_id END AS child
                 FROM rr r JOIN records e ON e.id = r.earlier_id JOIN records l ON l.id = r.later_id
                 WHERE r.status = 'confirmed' AND e.work_id <> l.work_id)
               SELECT DISTINCT ON (rel.parent, rel.child) rel.kind, rel.parent, rel.child
               FROM rel WHERE rel.parent = ANY(%(w)s) OR rel.child = ANY(%(w)s)
               ORDER BY rel.parent, rel.child, rel.kind""", {"w": work_ids}).fetchall()
        kids = sorted({r["child"] for r in rows if r["parent"] in work_ids})
        info = {r["work_id"]: r for r in conn.execute(
            """SELECT DISTINCT ON (work_id) work_id, id, title, year, source, container,
                      meta->>'type_label' AS type_label
               FROM records WHERE work_id = ANY(%s) ORDER BY work_id, id""", (kids,))} if kids else {}
        out: dict[int, dict] = {}
        for r in rows:
            if r["parent"] in work_ids and r["child"] in info:
                c = out.setdefault(r["parent"], {}).setdefault("children", [])
                if len(c) < Database.FAMILY_CHILD_LIMIT:
                    k = info[r["child"]]
                    c.append({"kind": r["kind"], "work_id": r["child"], "id": k["id"], "title": k["title"],
                              "year": k["year"], "source": k["source"], "container": k["container"],
                              "type_label": k["type_label"]})
            if r["child"] in work_ids:
                out.setdefault(r["child"], {}).setdefault("parents", []).append(r["parent"])
        # karşı tarafı veritabanında olmayan alt yayınlar (yalnızca DOI / PMID biliniyor; ör. PubMed'deki eski sürüm)
        for r in conn.execute(
                """SELECT r.kind, r.external, x.work_id AS parent FROM relations r
                   JOIN records x ON x.id = CASE WHEN r.kind IN ('preprint', 'version') THEN r.later_id ELSE r.earlier_id END
                   WHERE r.status = 'confirmed' AND r.external IS NOT NULL AND x.work_id = ANY(%s)
                     AND (CASE WHEN r.kind IN ('preprint', 'version') THEN r.earlier_id ELSE r.later_id END) IS NULL""",
                (work_ids,)):
            c = out.setdefault(r["parent"], {}).setdefault("children", [])
            if len(c) < Database.FAMILY_CHILD_LIMIT:
                c.append({"kind": r["kind"], "work_id": None, "id": None, "external": r["external"], "title": None,
                          "year": None, "source": None, "container": None, "type_label": None})
        for v in out.values():
            v.get("children", []).sort(key=lambda c: (c["id"] is None, c["year"] or 0, c["id"] or 0))
        return out

    @staticmethod
    def relation_flags(conn, work_ids: list[int]) -> dict[int, dict]:
        """Eser başına ilişki işaretleri: retracted, corrected, has_published, has_preprint, notice, preprint.
        Anlamı RELATION_SETS ile aynıdır, ama kümeleri tüm veritabanında kurmak yerine (her sayfada birkaç tam tablo
        taraması; 1 milyon kayıtta ~2 sn) yalnızca verilen eserlerin kayıtlarına ve onların ilişkilerine bakılır."""
        if not work_ids:
            return {}
        out: dict[int, dict] = {}
        recs = conn.execute("""SELECT id, work_id, retracted, notice IS NOT NULL AS notice, is_preprint FROM records
                               WHERE work_id = ANY(%s)""", (list(work_ids),)).fetchall()
        for r in recs:
            f = out.setdefault(r["work_id"], {})
            if r["retracted"]:
                f["retracted"] = True
            if r["notice"]:
                f["notice"] = True
            if r["is_preprint"]:
                f["preprint"] = True
        ids = [r["id"] for r in recs]
        if ids:
            rels = conn.execute(
                """SELECT rel.kind, e.work_id AS ew, l.work_id AS lw FROM relations rel
                   LEFT JOIN records e ON e.id = rel.earlier_id LEFT JOIN records l ON l.id = rel.later_id
                   WHERE rel.status = 'confirmed' AND (rel.earlier_id = ANY(%s) OR rel.later_id = ANY(%s))""",
                (ids, ids)).fetchall()
            wanted = set(work_ids)
            for x in rels:
                apart = x["ew"] is None or x["lw"] is None or x["ew"] != x["lw"]   # REL_DIFFERENT_WORKS
                if x["kind"] == "retraction" and x["ew"] in wanted:
                    out.setdefault(x["ew"], {})["retracted"] = True
                if not apart:
                    continue
                if x["kind"] in ("correction", "concern") and x["ew"] in wanted:
                    out.setdefault(x["ew"], {})["corrected"] = True
                if x["kind"] in ("preprint", "version"):
                    if x["ew"] in wanted:
                        out.setdefault(x["ew"], {})["has_published"] = True
                    if x["lw"] in wanted:
                        out.setdefault(x["lw"], {})["has_preprint"] = True
        return {w: f for w, f in out.items() if f}

    @staticmethod
    def upsert_relation(conn, kind: str, earlier: int | None, later: int | None, external: dict | None,
                        status: str, origin: str, score: float | None = None, evidence: dict | None = None) -> str:
        """İlişkiyi ekler. Mevcut ilişkide: reddedilen (dismissed) değişmez, doğrulanmış öneriye
        düşürülmez; öneri metadata ile doğrulanırsa confirmed olur. Dönüş: new | updated | kept."""
        ext = Jsonb(external) if external else None
        row = conn.execute(
            """SELECT id, status FROM relations WHERE kind = %s AND COALESCE(earlier_id, 0) = COALESCE(%s, 0)
                 AND COALESCE(later_id, 0) = COALESCE(%s, 0)
                 AND COALESCE(external->>'doi', '') = COALESCE(%s, '')
                 AND COALESCE(external->>'pmid', '') = COALESCE(%s, '')""",
            (kind, earlier, later, (external or {}).get("doi"), (external or {}).get("pmid"))).fetchone()
        if row is None:
            conn.execute(
                """INSERT INTO relations (kind, earlier_id, later_id, external, status, origin, score, evidence)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s)""",
                (kind, earlier, later, ext, status, origin, score, Jsonb(evidence or {})))
            return "new"
        if row["status"] == "suggested" and status == "confirmed":
            conn.execute("UPDATE relations SET status = 'confirmed', origin = %s, updated_at = now() WHERE id = %s",
                         (origin, row["id"]))
            return "updated"
        return "kept"

    @staticmethod
    def work_relations(conn, work_id: int) -> list[dict]:
        """Ayrıntı bölmesi için eserin ilişkileri (reddedilenler hariç), karşı eserin özetiyle."""
        rows = conn.execute(
            """SELECT rel.id, rel.kind, rel.status, rel.origin, rel.external,
                      CASE WHEN ea.work_id = %s THEN 'earlier' ELSE 'later' END AS side,
                      o.id AS other_id, o.title AS other_title, o.year AS other_year, o.doi AS other_doi
               FROM relations rel LEFT JOIN records ea ON ea.id = rel.earlier_id
               LEFT JOIN records la ON la.id = rel.later_id
               LEFT JOIN records o ON o.id = CASE WHEN ea.work_id = %s THEN rel.later_id ELSE rel.earlier_id END
               WHERE (ea.work_id = %s OR la.work_id = %s) AND rel.status <> 'dismissed'
                 AND NOT (ea.work_id = %s AND la.work_id = %s)
               ORDER BY rel.status, rel.kind""", (work_id,) * 6).fetchall()
        return rows

    def set_relation_status(self, relation_id: int, status: str) -> dict | None:
        with self.connect() as conn:
            return conn.execute(
                """UPDATE relations SET status = %s, updated_at = now() WHERE id = %s
                   RETURNING id, kind, earlier_id, later_id, status""", (status, relation_id)).fetchone()

    def add_manual_relation(self, kind: str, earlier: int, later: int) -> str:
        with self.connect() as conn:
            return self.upsert_relation(conn, kind, earlier, later, None, "confirmed", "manual")

    REL_SUMMARY_KEY = "cache:relation_summary"

    def relation_summary(self) -> dict:
        """İlişki sayıları ve geri çekilmiş eser sayısı. 4.4.15: kesin imzayla (ilişki sayısı ve son güncelleme, kaynağın
        geri çekilmiş işaretli kayıtları, kayıt / eser imzası) app_state'te önbellekli: soğuk hesap gerçek veride ~7 sn."""
        with self.connect() as conn:
            x = conn.execute("""SELECT (SELECT count(*) FROM relations) AS n, (SELECT max(updated_at) FROM relations) AS u,
                                       (SELECT count(*) FROM records WHERE retracted) AS r""").fetchone()
            sig = self._sig_text((x["n"], x["u"], x["r"], *self._records_sig(conn)))
            row = conn.execute("SELECT value FROM app_state WHERE key = %s", (self.REL_SUMMARY_KEY,)).fetchone()
            try:
                saved = json.loads(row["value"]) if row else None
            except ValueError:
                saved = None
            if saved and saved.get("sig") == sig:
                counts = saved["counts"]
            else:
                rows = conn.execute("SELECT status, count(*) AS n FROM relations rel WHERE "
                                    + REL_DIFFERENT_WORKS.format(r="rel") + " GROUP BY 1").fetchall()
                out = {r["status"]: r["n"] for r in rows}
                counts = {"confirmed": out.get("confirmed", 0), "suggested": out.get("suggested", 0),
                          "dismissed": out.get("dismissed", 0), "retracted": conn.execute(
                              f"SELECT count(DISTINCT work_id) AS n FROM ({RELATION_SETS['retracted']}) s").fetchone()["n"]}
                self.set_state_conn(conn, self.REL_SUMMARY_KEY, json.dumps({"sig": sig, "counts": counts}))
        return {**counts, "last_scan": json.loads(self.get_state("relations_scan") or "null")}

    @staticmethod
    def _relation_group_list(conn, status: str, q: str | None) -> list[dict]:
        """İlişkileri bağlı gruplara ayırır (birleşim-bul); arama süzgeci ve sıra uygulanmış gruplar
        ({"nodes", "edges"}). relation_groups (sayfa) ve relation_edge_ids (tümünü onayla) ortak kullanır."""
        rels = conn.execute(
            """SELECT rel.id, rel.kind, rel.status, rel.origin, rel.score, rel.evidence, rel.external,
                      rel.earlier_id, rel.later_id, ea.work_id AS earlier_work, la.work_id AS later_work
               FROM relations rel LEFT JOIN records ea ON ea.id = rel.earlier_id
               LEFT JOIN records la ON la.id = rel.later_id
               WHERE rel.status = %s ORDER BY rel.id""", (status,)).fetchall()
        parent: dict = {}

        def find(x):
            parent.setdefault(x, x)
            while parent[x] != x:
                parent[x] = parent[parent[x]]
                x = parent[x]
            return x
        def node(r, side):
            w = r[f"{side}_work"]
            return ("w", w) if w else ("x", r["id"], side)
        edges = []
        for r in rels:
            a, b = node(r, "earlier"), node(r, "later")
            if a == b:
                continue
            parent[find(a)] = find(b)
            edges.append((r, a, b))
        groups: dict = {}
        for r, a, b in edges:
            g = groups.setdefault(find(a), {"nodes": set(), "edges": []})
            g["nodes"].update((a, b))
            g["edges"].append((r, a, b))
        work_ids = sorted({n[1] for g in groups.values() for n in g["nodes"] if n[0] == "w"})
        light = {r["work_id"]: r for r in conn.execute(
            """SELECT DISTINCT ON (r.work_id) r.work_id, r.title, r.doi, r.year FROM records r
               WHERE r.work_id = ANY(%s) ORDER BY r.work_id, r.id""", (work_ids,))}
        ql = q.lower() if q else None
        ordered = []
        for g in groups.values():
            ws = [light[n[1]] for n in g["nodes"] if n[0] == "w" and n[1] in light]
            if ql and not any(ql in (x["title"] or "").lower() or ql in (x["doi"] or "") for x in ws):
                continue
            years = [x["year"] for x in ws if x["year"]]
            ordered.append((min(years) if years else 0, min((n[1] for n in g["nodes"] if n[0] == "w"), default=0), g))
        ordered.sort(key=lambda t: (t[0], t[1]), reverse=True)
        return [t[2] for t in ordered]

    def relation_edge_ids(self, status: str, q: str | None = None) -> list[int]:
        """Listede görünen (aramaya uyan, iki tarafı ayrı eserde olan) ilişkilerin kimlikleri: "Tümünü onayla"."""
        with self.connect() as conn:
            return [r["id"] for g in self._relation_group_list(conn, status, q) for r, _a, _b in g["edges"]]

    def relation_groups(self, status: str, limit: int, offset: int, q: str | None = None) -> dict:
        """İlişkili eserleri bağlı gruplar hâlinde döndürür (A→B, B→C tek grup). Her grupta düğümler
        (eserler, tarihe göre) ve kenarlar (ilişkiler). status: confirmed | suggested | dismissed.
        Gruplar ve arama tüm ilişkiler üzerinden yalnızca sütunlarla (başlık, DOI, yıl) kurulur; yayın tarihi ve
        işaretler (meta JSONB, relation_flags) yalnızca istenen sayfanın grupları için okunur (eskiden tüm eserler
        için okunuyordu: 22 bin doğrulanmış ilişkide ~8 sn). Gruplar en eski düğümün yılına göre (yeniden eskiye)."""
        with self.connect() as conn:
            ordered = self._relation_group_list(conn, status, q)
            page = ordered[offset: offset + limit]
            page_works = sorted({n[1] for g in page for n in g["nodes"] if n[0] == "w"})
            info = {r["work_id"]: r for r in conn.execute(
                """SELECT DISTINCT ON (r.work_id) r.work_id, r.id, r.title, r.authors, r.year, r.container,
                          r.doi, r.source, r.meta->>'published' AS published, r.type_label, r.notice, r.is_preprint
                   FROM records r WHERE r.work_id = ANY(%s) ORDER BY r.work_id, r.id""", (page_works,))}
            flags = self.relation_flags(conn, page_works)
        out = []
        for g in page:
            nodes = []
            for n in g["nodes"]:
                if n[0] == "w":
                    i = info.get(n[1])
                    if not i:
                        continue
                    nodes.append({"key": f"w{n[1]}", "work_id": n[1], "record_id": i["id"], "title": i["title"],
                                  "authors": i["authors"], "year": i["year"], "container": i["container"],
                                  "doi": i["doi"], "published": i["published"] or (str(i["year"]) if i["year"] else None),
                                  "type_label": i["type_label"], "notice": i["notice"],
                                  "is_preprint": bool(i["is_preprint"]), "rel": flags.get(n[1], {})})
                else:
                    r = next(e[0] for e in g["edges"] if n in (e[1], e[2]))
                    ext = r["external"] or {}
                    nodes.append({"key": f"x{n[1]}{n[2]}", "external": True, "doi": ext.get("doi"),
                                  "pmid": ext.get("pmid"), "title": None, "published": None})
            key = lambda n: (n["published"] or "9999", n["key"])
            nodes.sort(key=key)
            edges = []
            for r, a, b in g["edges"]:
                ka = f"w{a[1]}" if a[0] == "w" else f"x{a[1]}{a[2]}"
                kb = f"w{b[1]}" if b[0] == "w" else f"x{b[1]}{b[2]}"
                edges.append({"id": r["id"], "kind": r["kind"], "status": r["status"], "origin": r["origin"],
                              "score": r["score"], "evidence": r["evidence"], "from": ka, "to": kb})
            out.append({"nodes": nodes, "edges": edges, "date": nodes[0]["published"] if nodes else None})
        return {"total": len(ordered), "items": out}

    # ======================================================================= #
    # Elle düzeltmeler
    # ======================================================================= #
    @staticmethod
    def work_edits(conn, work_ids: list[int]) -> dict[int, dict]:
        """Eser başına düzeltmeler: {work_id: {alan: {value, source_value, edited_at, record_id}}}
        (aynı alan eserin birden çok kaydında düzeltildiyse en yenisi)."""
        if not work_ids:
            return {}
        out: dict[int, dict] = {}
        for r in conn.execute(
                """SELECT r.work_id, e.record_id, e.field, e.value, e.source_value, e.edited_at
                   FROM record_edits e JOIN records r ON r.id = e.record_id
                   WHERE r.work_id = ANY(%s) ORDER BY e.edited_at""", (work_ids,)):
            out.setdefault(r["work_id"], {})[r["field"]] = {
                "value": r["value"], "source_value": r["source_value"],
                "edited_at": r["edited_at"].isoformat(), "record_id": r["record_id"]}
        return out

    def apply_edits(self, record_ids: list[int], changes: dict, source_values: dict[int, dict]) -> int:
        """changes: {alan: değer | None}; None düzeltmeyi kaldırır (kaynaktaki değere döner).
        Her eser için temsilci kayda yazılır. source_values: {record_id: {alan: kaynak değeri}}."""
        n = 0
        with self.connect() as conn:
            for rid in record_ids:
                for field, value in changes.items():
                    if field not in EDITABLE_FIELDS:
                        continue
                    wid = conn.execute("SELECT work_id FROM records WHERE id = %s", (rid,)).fetchone()
                    if not wid:
                        continue
                    # aynı eserin diğer kayıtlarındaki eski düzeltmeler bu kayda taşınır
                    conn.execute("""DELETE FROM record_edits e USING records r WHERE r.id = e.record_id
                                    AND r.work_id = %s AND e.field = %s""", (wid["work_id"], field))
                    if value is not None:
                        conn.execute(
                            """INSERT INTO record_edits (record_id, field, value, source_value)
                               VALUES (%s, %s, %s, %s)""",
                            (rid, field, Jsonb(value), Jsonb((source_values.get(rid) or {}).get(field))))
                    n += 1
        return n

    # ======================================================================= #
    # Aramalar: silme
    # ======================================================================= #
    # Yalnızca bu aramayla gelen kayıtlar: başka hiçbir aramaya bağlı olmayan kaynak kayıtları
    _ONLY_THIS_SEARCH = """SELECT r.id, r.work_id FROM records r
        WHERE r.id IN (SELECT record_id FROM search_records WHERE search_id = %s)
          AND NOT EXISTS (SELECT 1 FROM search_records sr WHERE sr.record_id = r.id AND sr.search_id <> %s)"""

    def _search_only_records(self, conn, search_id: int) -> tuple[list[int], list[int], list[int]]:
        """(silinecek kayıtlar, tamamen silinecek eserler, kaydı kalan eserler). Bir eserin tüm
        kayıtları bu aramayla geldiyse eser silinir; başka aramalardan kaydı da varsa yalnızca bu
        aramanın kaydı silinir, eser kalır."""
        rows = conn.execute(self._ONLY_THIS_SEARCH, (search_id, search_id)).fetchall()
        ids = [r["id"] for r in rows]
        works = sorted({r["work_id"] for r in rows})
        if not works:
            return ids, [], []
        remaining = {r["work_id"] for r in conn.execute(
            "SELECT DISTINCT work_id FROM records WHERE work_id = ANY(%s) AND NOT (id = ANY(%s))", (works, ids))}
        return ids, [w for w in works if w not in remaining], sorted(remaining)

    def search_delete_preview(self, search_id: int) -> dict:
        with self.connect() as conn:
            s = conn.execute("SELECT id, source, keywords, from_year, to_year, saved_count, created_at "
                             "FROM searches WHERE id = %s", (search_id,)).fetchone()
            if not s:
                return {}
            ids, gone, kept = self._search_only_records(conn, search_id)
            shared = conn.execute("SELECT count(*) AS n FROM search_records WHERE search_id = %s",
                                  (search_id,)).fetchone()["n"] - len(ids)
        return {**s, "only_records": len(ids), "only_works": len(gone), "partial_works": len(kept),
                "shared_records": shared}

    def delete_search(self, search_id: int, delete_records: bool) -> dict:
        """Aramayı geçmişten siler (çöp kutusuna alınır). delete_records: yalnızca bu aramayla gelen
        kaynak kayıtları da silinir (başka bir aramayla da gelen kayıtlar korunur). Eserinin bütün
        kayıtları bu aramadan gelen eserler tamamen silinir; diğer eserlerde yalnızca bu aramanın kaydı
        silinir ve o kayda bağlı tam metinler, düzeltmeler ve ilişkiler eserin kalan kaydına taşınır.
        Hepsi tek işlemde yapılır."""
        import trash
        removed = {"works": 0, "records": 0, "paths": [], "partial_records": 0}
        with self.connect() as conn:
            s = conn.execute("SELECT id, source, keywords FROM searches WHERE id = %s", (search_id,)).fetchone()
            if not s:
                return {"search": None, **removed}
            tid = trash.open_entry(conn, "search", f"Arama: {s['source']} “{s['keywords']}”")
            trash.capture(conn, tid, "searches", "t.id = %s", (search_id,))
            trash.capture(conn, tid, "search_records", "t.search_id = %s", (search_id,))
            if delete_records:
                ids, gone, kept = self._search_only_records(conn, search_id)
                partial = [r["id"] for r in conn.execute(
                    "SELECT id FROM records WHERE id = ANY(%s) AND work_id = ANY(%s)", (ids, kept))]
                trash.capture_records(conn, tid, partial)
                for rid in partial:
                    survivor = conn.execute(
                        """SELECT id FROM records WHERE work_id = (SELECT work_id FROM records WHERE id = %s)
                           AND NOT (id = ANY(%s)) ORDER BY id LIMIT 1""", (rid, ids)).fetchone()["id"]
                    conn.execute("UPDATE fulltexts SET record_id = %s WHERE record_id = %s", (survivor, rid))
                    conn.execute("""UPDATE record_edits e SET record_id = %s WHERE record_id = %s
                                    AND NOT EXISTS (SELECT 1 FROM record_edits x
                                                    WHERE x.record_id = %s AND x.field = e.field)""",
                                 (survivor, rid, survivor))
                    for side in ("earlier_id", "later_id"):
                        conn.execute(f"""UPDATE relations rel SET {side} = %s WHERE {side} = %s
                                         AND COALESCE(rel.earlier_id, 0) <> %s AND COALESCE(rel.later_id, 0) <> %s
                                         AND NOT EXISTS (SELECT 1 FROM relations o WHERE o.id <> rel.id
                                             AND o.kind = rel.kind
                                             AND COALESCE(o.earlier_id, 0) = CASE WHEN '{side}' = 'earlier_id' THEN %s ELSE COALESCE(rel.earlier_id, 0) END
                                             AND COALESCE(o.later_id, 0) = CASE WHEN '{side}' = 'later_id' THEN %s ELSE COALESCE(rel.later_id, 0) END
                                             AND COALESCE(o.external->>'doi', '') = COALESCE(rel.external->>'doi', '')
                                             AND COALESCE(o.external->>'pmid', '') = COALESCE(rel.external->>'pmid', ''))""",
                                     (survivor, rid, survivor, survivor, survivor, survivor))
                for r in conn.execute(
                        "SELECT id, source, source_id, title, year, doi, work_id FROM records WHERE id = ANY(%s)",
                        (partial,)):
                    self.log("deleted", "record_deleted", r["title"] or "(başlıksız)",
                             {"source": f"{r['source']}:{r['source_id']}", "year": r["year"], "doi": r["doi"],
                              "work_id": r["work_id"], "search_id": search_id, "kept_work": True}, conn=conn)
                n_partial = conn.execute("DELETE FROM records WHERE id = ANY(%s)", (partial,)).rowcount
                removed = self._delete_works_conn(conn, gone, tid)
                removed["partial_records"] = n_partial
                removed["records"] += n_partial
            conn.execute("DELETE FROM searches WHERE id = %s", (search_id,))
            trash.finish_entry(conn, tid, {"works": removed["works"], "records": removed["records"],
                                           "searches": 1}, removed["paths"])
        self._suggest_cache = None
        return {"search": s, "trash_id": tid, **removed}

    def record_ids(self, f: RecordFilter, limit: int) -> list[int]:
        reps, params = self._representatives(f)
        with self.connect() as conn:
            rows = conn.execute(f"SELECT r.id FROM ({reps}) r ORDER BY r.id LIMIT %s",
                                params + [limit]).fetchall()
        return [r["id"] for r in rows]

    # ======================================================================= #
    # Kimlik ve kurum tamamlama (enrich_ids.py): PMC ID Converter, ORCID, ROR
    # ======================================================================= #
    def _id_scope(self, ids, f, steps) -> tuple[str, list]:
        if ids is not None:
            works, params = "SELECT work_id FROM records WHERE id = ANY(%s)", [ids]
        else:
            clause, params = self._where(f)
            works = f"SELECT r.work_id FROM records r {clause}"
        steps = [s for s in (steps or PREP_RECHECK_HOURS) if s in PREP_RECHECK_HOURS and s != "enrich"]
        fresh = " AND ".join(prep_recent(s) for s in steps)
        return f"r.work_id IN ({works})" + (f" AND NOT ({fresh})" if fresh else ""), params

    def id_candidate_works(self, ids: list[int] | None, f: RecordFilter, steps=None, after: int = 0) -> list[int]:
        """Kapsamdaki (bekleme süresi dışındaki) eserlerin kimlikleri, sıralı: bir kez çekilir, sonra id_rows ile
        gruplar dizinden okunur (eskiden her 500'lük grupta kapsam sorgusu yeniden çalışıyordu: 587 bin eserde
        grup başına 5–9 sn)."""
        scope, params = self._id_scope(ids, f, steps)
        with self.connect() as conn:
            self.apply_tuning(conn)
            return [r["work_id"] for r in conn.execute(
                f"SELECT DISTINCT r.work_id FROM records r WHERE {scope} AND r.work_id > %s ORDER BY 1", params + [after])]

    def id_rows(self, work_ids: list[int]) -> list[dict]:
        """Eserlerin temsilci kaydı, DOI / PMID / PMCID ve ORCID / ROR bilgisi var mı (dizinle; id_candidate_works sırasıyla)."""
        if not work_ids:
            return []
        with self.connect() as conn:
            return conn.execute(
                """SELECT r.work_id, min(r.id) AS rep,
                          min(ri.value) FILTER (WHERE ri.kind = 'doi') AS doi,
                          min(ri.value) FILTER (WHERE ri.kind = 'pmid') AS pmid,
                          min(ri.value) FILTER (WHERE ri.kind = 'pmcid') AS pmcid,
                          EXISTS (SELECT 1 FROM record_annotations a JOIN records x ON x.id = a.record_id
                                  WHERE x.work_id = r.work_id AND a.kind = 'orcid') AS has_orcid,
                          EXISTS (SELECT 1 FROM record_annotations a JOIN records x ON x.id = a.record_id
                                  WHERE x.work_id = r.work_id AND a.kind = 'ror') AS has_ror
                   FROM records r LEFT JOIN record_identifiers ri ON ri.record_id = r.id
                   WHERE r.work_id = ANY(%s) GROUP BY r.work_id ORDER BY r.work_id""", (list(work_ids),)).fetchall()

    def set_oc_counts(self, rows: list[tuple[str, int | None]]) -> int:
        """4.4.13 OpenCitations Index sayıları (doi, sayı): tabloya yazılır, o DOI'yi taşıyan kayıtların atıf sayısı
        kaynağın bildirdiği sayı ile bunun en büyüğü olur. Dönüş: atıf sayısı değişen kayıt."""
        rows = [(str(d).lower(), c) for d, c in rows if d]
        if not rows:
            return 0
        with self.connect() as conn:
            with conn.cursor() as cur:
                cur.executemany("""INSERT INTO oc_citations (doi, count) VALUES (%s, %s) ON CONFLICT (doi)
                                   DO UPDATE SET count = EXCLUDED.count, fetched_at = now()""", rows)
            return conn.execute(
                f"""UPDATE records r SET cited_by = GREATEST({META_CITED}, c.count)
                    FROM record_identifiers ri JOIN oc_citations c ON c.doi = ri.value
                    WHERE ri.record_id = r.id AND ri.kind = 'doi' AND c.doi = ANY(%s)
                      AND r.cited_by IS DISTINCT FROM GREATEST({META_CITED}, c.count)""",
                ([d for d, _ in rows],)).rowcount

    def work_oc_citations(self, conn, work_id: int) -> list[dict]:
        """Eserin DOI'lerinin OpenCitations Index sayıları (kayıt ayrıntısı)."""
        return conn.execute("""SELECT DISTINCT c.doi, c.count, c.fetched_at FROM oc_citations c
                               JOIN record_identifiers ri ON ri.kind = 'doi' AND ri.value = c.doi
                               JOIN records x ON x.id = ri.record_id WHERE x.work_id = %s ORDER BY c.doi""",
                            (work_id,)).fetchall()

    def mark_checked(self, step: str, work_ids) -> None:
        """Eserlerin bu adımda denendiğini yazar (bulunsun bulunmasın; bekleme süresi buradan başlar)."""
        ids = sorted(set(work_ids))
        if not ids:
            return
        with self.connect() as conn:
            conn.execute("""INSERT INTO prep_checks (work_id, step)
                            SELECT w, %s FROM unnest(%s::bigint[]) AS w WHERE EXISTS (SELECT 1 FROM works WHERE id = w)
                            ON CONFLICT (work_id, step) DO UPDATE SET checked_at = now()""", (step, ids))

    def work_raw(self, work_ids: list[int]) -> dict[int, list[dict]]:
        """Eserlerin kayıtlarının kaynağı ve ham verisi (kurum adresleri için)."""
        out: dict[int, list[dict]] = {}
        if not work_ids:
            return out
        with self.connect() as conn:
            for r in conn.execute("SELECT work_id, id, source, raw FROM records WHERE work_id = ANY(%s)", (work_ids,)):
                out.setdefault(r["work_id"], []).append(r)
        return out

    def add_annotations(self, rows: list[tuple]) -> int:
        """rows: (record_id, kind, value, label, data, origin); yeni eklenen sayısı."""
        if not rows:
            return 0
        with self.connect() as conn, conn.cursor() as cur:
            n = 0
            for r in rows:
                cur.execute("""INSERT INTO record_annotations (record_id, kind, value, label, data, origin)
                               VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT DO NOTHING""",
                            (r[0], r[1], r[2], r[3], Jsonb(r[4] or {}), r[5]))
                n += cur.rowcount
            return n

    def add_identifiers(self, record_id: int, found: dict[str, str], origin: str) -> tuple[int, int]:
        """Kayda eksik kimlikleri ekler (record_identifiers'ta o türden kimlik yoksa) ve aynı kimliği taşıyan eserlerle
        birleştirir (otomatik eşleştirme: mükerrer tespiti). Dönüş: (eklenen kimlik, aynı kimliği taşıyan diğer eser)."""
        with self.connect() as conn:
            have = {r["kind"] for r in conn.execute("SELECT kind FROM record_identifiers WHERE record_id = %s", (record_id,))}
            new = {k: v for k, v in found.items() if v and k not in have}
            others = 0
            if new:
                cond = " OR ".join("(ri.kind = %s AND ri.value = %s)" for _ in new)
                others = conn.execute(
                    f"""SELECT count(DISTINCT r.work_id) AS n FROM record_identifiers ri JOIN records r ON r.id = ri.record_id
                        WHERE ({cond}) AND r.work_id <> (SELECT work_id FROM records WHERE id = %s)""",
                    [x for kv in new.items() for x in kv] + [record_id]).fetchone()["n"]
            for k, v in new.items():
                conn.execute("""INSERT INTO record_annotations (record_id, kind, value, origin) VALUES (%s, %s, %s, %s)
                                ON CONFLICT DO NOTHING""", (record_id, k, v, origin))
                conn.execute("INSERT INTO record_identifiers VALUES (%s, %s, %s) ON CONFLICT DO NOTHING", (record_id, k, v))
            if new:
                Database.link_record(conn, record_id, new, write_identifiers=False)
            return len(new), others

    # --- dil tespiti ve doğrulaması (lang.validate; görev "lang_detect") ---
    # kaydın kaynağın bildirdiği dili (SQL; {x} = records, {a} = kaydın 'lang' sonucu): dil tespiti yapılmışsa
    # sonucun data.declared'ı (normalleştirilmiş; meta'yı okumak büyük JSONB'yi açtığı için ~14 kat yavaş), yapılmamışsa
    # meta.language (boş ve belirsiz kodlar dil sayılmaz; lang.normalize'ın SQL karşılığı).
    # meta dili geçerli (SRC_LANG'ın meta kolu; {m} = meta ifadesi) / İngilizce (lang.normalize: strip, en / eng). Kısmi
    # dizinlerin koşuluyla birebir aynı metin olmalı ki planlayıcı dizini kullansın.
    META_LANG_OK = ("lower(split_part(replace(COALESCE({m}->>'language', ''), '_', '-'), '-', 1)) "
                    "NOT IN ('', 'und', 'mul', 'zxx', 'mis')")
    META_LANG_EN = "lower(split_part(replace(btrim(COALESCE({m}->>'language', '')), '_', '-'), '-', 1)) IN ('en', 'eng')"
    SRC_LANG = ("CASE WHEN {a}.record_id IS NOT NULL THEN NULLIF({a}.data->>'declared', '') "
                "WHEN lower(split_part(replace(COALESCE({x}.meta->>'language', ''), '_', '-'), '-', 1)) "
                "NOT IN ('', 'und', 'mul', 'zxx', 'mis') THEN {x}.meta->>'language' END")
    # eserin hiçbir kaydında kaynağın bildirdiği dil yok ({w} = eser no ifadesi). Yalnızca bu eserler fastText ve yapay
    # zekâ dil önerisine girer.
    # 3.1.8: SRC_LANG'ın iki kolu ayrı yazılır ki meta yerine kısmi dizinler kullanılsın (LANG_INDEXES): dil tespiti
    # yapılmamış kayıtta meta dili geçerli (records_srclang_idx) ya da tespit sonucunda declared dolu. Eskiden her kaydın
    # meta'sı açılıyordu: araştırmanın l. adımında fastText'e girecek eserleri bulmak 25 dakikayı aşıyordu.
    WORK_NO_SRC_LANG = ("(NOT EXISTS (SELECT 1 FROM records ys WHERE ys.work_id = {w} AND " + META_LANG_OK.format(m="ys.meta")
                        + " AND NOT EXISTS (SELECT 1 FROM record_annotations ya WHERE ya.record_id = ys.id AND ya.kind = 'lang'))"
                        " AND NOT EXISTS (SELECT 1 FROM records ys JOIN record_annotations ya ON ya.record_id = ys.id "
                        "AND ya.kind = 'lang' WHERE ys.work_id = {w} AND NULLIF(ya.data->>'declared', '') IS NOT NULL))")

    def _lang_scope(self, ids: list[int] | None, f: RecordFilter) -> tuple[str, list]:
        if ids is not None:
            return "r.work_id IN (SELECT work_id FROM records WHERE id = ANY(%s))", [ids]
        clause, params = self._where(f)
        return (f"r.work_id IN (SELECT r.work_id FROM records r {clause})" if clause else "true"), params

    # dil tespiti yapılmış kayıt bir daha işlenmez (performans; elle seçilen dil de korunur). Kural değişince
    # (lang.RULE) eski kuralla değerlendirilmiş otomatik sonuçlar bir kez yeniden değerlendirilir; kaynağın dili ile
    # tespit edilen dil aynıysa (agree) kural değişse de yeniden taranmaz.
    @property
    def LANG_UNCHECKED(self) -> str:
        import lang as _lang
        return ("NOT EXISTS (SELECT 1 FROM record_annotations a WHERE a.record_id = r.id AND a.kind = 'lang' "
                f"AND (a.label IN ('manual', 'agree') OR COALESCE((a.data->>'rule')::int, 1) >= {int(_lang.RULE)}))")

    def lang_targets(self, ids: list[int] | None, f: RecordFilter, after: int = 0) -> list[dict]:
        """Kapsamdaki eserlerin dil tespiti yapılmamış kayıtları ({id, work_id}; eser, kayıt sırasıyla; work_id'si
        after'dan büyük olanlar). 3.1.9: numaralar bir kez bulunur, gruplar lang_rows ile numarayla okunur. 3.1.10: eser
        sırasıyla (bir eserin kayıtları aynı grupta: kaynakta dili olmayan kayıtlar eser başına tek tespitle)."""
        scope, params = self._lang_scope(ids, f)
        with self.connect() as conn:
            self.apply_tuning(conn)
            return conn.execute(
                f"""SELECT r.id, r.work_id FROM records r WHERE {scope} AND {self.LANG_UNCHECKED} AND r.work_id > %s
                    ORDER BY r.work_id, r.id""", params + [after]).fetchall()

    def lang_work_texts(self, work_ids: list[int]) -> dict[int, dict]:
        """3.1.10 eser başına dil tespiti metni: eserin en dolu kaydının (özeti olan, en uzun özetli) başlığı ve özeti
        (başlık ve özet aynı kayıttan; ör. PubMed kaydında özet, Crossref kaydında yalnızca başlık)."""
        with self.connect() as conn:
            return {r["work_id"]: r for r in conn.execute(
                """SELECT DISTINCT ON (r.work_id) r.work_id, r.meta->>'title' AS title, r.meta->>'abstract' AS abstract
                   FROM records r WHERE r.work_id = ANY(%s)
                   ORDER BY r.work_id, r.has_abstract DESC, length(r.meta->>'abstract') DESC NULLS LAST, r.id""",
                (work_ids,))}

    def lang_rows(self, record_ids: list[int]) -> list[dict]:
        """Dil tespiti için kayıtların başlığı, özeti, kaynak dili ve önceki sonucu (numara sırasıyla)."""
        with self.connect() as conn:
            return conn.execute(
                """SELECT r.id, r.work_id, r.source, r.language, r.meta->>'title' AS title, r.meta->>'abstract' AS abstract,
                          r.meta->>'language' AS declared,
                          (SELECT a.label FROM record_annotations a WHERE a.record_id = r.id AND a.kind = 'lang'
                           LIMIT 1) AS previous
                   FROM records r WHERE r.id = ANY(%s) ORDER BY r.id""", (record_ids,)).fetchall()

    def save_lang_results(self, rows: list[tuple[int, dict, str | None]]) -> int:
        """rows: (record_id, lang.validate sonucu, eski sonuç uygulanmışsa yerine konacak dil ya da None).
        Kayıt başına tek 'lang' satırı; uygulanan sonuç (filled / corrected) kaydın dili olur, önceki uygulanmış
        sonuç artık uygulanmıyorsa kaydın kendi dili (kaynak / tahmin) geri yazılır. Değişen kayıt sayısı."""
        import lang as _lang
        if not rows:
            return 0
        changed = 0
        with self.connect() as conn, conn.cursor() as cur:
            ids = [r[0] for r in rows]
            cur.execute("DELETE FROM record_annotations WHERE record_id = ANY(%s) AND kind = 'lang'", (ids,))
            cur.executemany(
                """INSERT INTO record_annotations (record_id, kind, value, label, data, origin)
                   VALUES (%s, 'lang', %s, %s, %s, %s) ON CONFLICT DO NOTHING""",
                [(rid, res["value"], res["status"],
                  Jsonb({"confidence": res["confidence"], "declared": res["declared"], "top": res["top"],
                         "model": res["model"], "rule": res.get("rule", 1),
                         **{k: res[k] for k in ("mixed", "title") if res.get(k)}}), res["model"]) for rid, res, _ in rows])
            for rid, res, restore in rows:
                if res["status"] in _lang.APPLIED:
                    cur.execute("UPDATE records SET language = %s WHERE id = %s AND language IS DISTINCT FROM %s",
                                (res["value"], rid, res["value"]))
                elif restore is not None:
                    cur.execute("UPDATE records SET language = %s WHERE id = %s AND language IS DISTINCT FROM %s",
                                (restore, rid, restore))
                else:
                    continue
                changed += cur.rowcount
        return changed

    def lang_summary(self) -> dict:
        """Dil doğrulaması durum sayıları (kayıt düzeyinde) ve doğrulanmamış kayıt sayısı."""
        with self.connect() as conn:
            rows = conn.execute("""SELECT label, count(*) AS n FROM record_annotations WHERE kind = 'lang'
                                   GROUP BY label""").fetchall()
            total = conn.execute("SELECT count(*) AS n FROM records").fetchone()["n"]
        counts = {r["label"]: r["n"] for r in rows}
        return {"counts": counts, "checked": sum(counts.values()), "records": total}

    # Rapor (Ön işlem > Dil tespiti): eser ve kayıt sayıları. "Farklı" = kaynakta dil var ve tespit edilen dil başka
    # (disagree: kaynak dili korundu, corrected: otomatik düzeltildi, manual: kullanıcı karar verdi)
    # elle seçilende karşılaştırma otomatik tespitle (data.auto_value) yapılır
    LANG_DIFFERS = ("(a.data->>'declared') IS NOT NULL AND COALESCE(a.data->>'auto_value', a.value) <> 'und' "
                    "AND COALESCE(a.data->>'auto_value', a.value) <> (a.data->>'declared')")

    def lang_report(self) -> dict:
        """Rapor (1 milyon dil sonucunda ~2,5 sn): dil sonuçlarının toplamları önbellekli. İmza dil sonuçları (son yazılan,
        elle seçimler, yazma izi) ve eser sayısı (birleşme eser bazlı sayıları değiştirir); yeni gelen kayıtların
        henüz dil sonucu yoktur, yalnızca toplam ve bekleyen sayısını değiştirir (her istekte ayrıca)."""
        with self.connect() as conn:
            stat = self.writes_sig(conn, ["record_annotations"])
            # kesin: dil sonuçları her yazılışta yeniden eklenir (created_at); elle seçim de (dizinli, birkaç ms)
            exact = conn.execute("""SELECT (SELECT max(created_at) FROM record_annotations) AS m,
                                           (SELECT count(*) FROM record_annotations WHERE kind = 'lang'
                                              AND label = 'manual') AS n,
                                           (SELECT count(*) FROM works) AS w""").fetchone()
            sig = (stat, exact["m"], exact["n"], exact["w"])
            if not (self._lang_report_cache and self._lang_report_cache[0] == sig):
                self._lang_report_cache = (sig, self._lang_report(conn))
            out = dict(self._lang_report_cache[1])
            total = conn.execute("SELECT count(*) AS n FROM records").fetchone()["n"]
        out.update(records=total, unchecked=total - out["checked"])
        return out

    def _lang_report(self, conn) -> dict:
        import lang as _lang
        self.apply_tuning(conn)
        row = conn.execute(
            f"""SELECT count(*) AS checked,
                       count(DISTINCT r.work_id) FILTER (WHERE {self.LANG_DIFFERS}) AS differs_works,
                       count(*) FILTER (WHERE {self.LANG_DIFFERS}) AS differs,
                       count(*) FILTER (WHERE {self.LANG_DIFFERS} AND a.label = 'disagree') AS differs_open,
                       count(DISTINCT r.work_id) FILTER (WHERE a.label = 'unknown') AS unknown_works,
                       count(*) FILTER (WHERE a.label = 'unknown') AS unknown,
                       count(DISTINCT r.work_id) FILTER (WHERE a.label = 'corrected') AS corrected_works,
                       count(*) FILTER (WHERE a.label = 'corrected') AS corrected,
                       count(DISTINCT r.work_id) FILTER (WHERE a.label = 'manual') AS manual_works,
                       count(*) FILTER (WHERE a.label = 'manual') AS manual,
                       count(DISTINCT r.work_id) FILTER (WHERE a.label = 'filled') AS filled_works,
                       count(*) FILTER (WHERE a.label = 'filled') AS filled,
                       count(*) FILTER (WHERE a.label = 'agree') AS agree,
                       count(DISTINCT r.work_id) FILTER (WHERE a.data ? 'mixed') AS mixed_works,
                       count(*) FILTER (WHERE a.data ? 'mixed') AS mixed,
                       count(*) FILTER (WHERE a.label NOT IN ('manual', 'agree')
                                        AND COALESCE((a.data->>'rule')::int, 1) < {int(_lang.RULE)}) AS outdated
                FROM record_annotations a JOIN records r ON r.id = a.record_id WHERE a.kind = 'lang'""").fetchone()
        return dict(row)

    LANG_LISTS = {"differs": LANG_DIFFERS, "open": LANG_DIFFERS + " AND a.label = 'disagree'",
                  "unknown": "a.label = 'unknown'", "corrected": "a.label = 'corrected'", "manual": "a.label = 'manual'",
                  "filled": "a.label = 'filled'", "mixed": "a.data ? 'mixed'",
                  # kaynağın bildirdiği dil İngilizce değil (dışlama adayı); dışlanan (desteklenmeyen dil)
                  "unsupported": "(a.data->>'declared') IS NOT NULL AND a.data->>'declared' <> 'en' AND NOT EXISTS (SELECT 1 FROM "
                                 "record_annotations x WHERE x.record_id = r.id AND x.kind = 'lang_excluded')",
                  "excluded": "EXISTS (SELECT 1 FROM record_annotations x WHERE x.record_id = r.id AND x.kind = 'lang_excluded')"}

    def set_language(self, record_ids: list[int], choice: str, code: str | None = None, note: dict | None = None,
                     conn=None) -> int:
        """Elle karar (Ön işlem > Dil tespiti): choice = source (kaynağın dili) | detected (tespit edilen) | code
        (verilen kod) | reset (otomatik sonuca dön). Sonuç 'manual' olarak saklanır ve kaydın dili olur; kaynaktan
        güncelleme, yeniden üretim ve dil tespiti onu değiştirmez. note: elle kararın verisine eklenir (4.1.11: by = kararın
        alındığı araç, batch = toplu işlem). conn verilirse aynı işlemde. Değişen kayıt sayısı."""
        if conn is None:
            with self.connect() as c:
                return self.set_language(record_ids, choice, code, note, c)
        import lang as _lang
        changed = 0
        rows = conn.execute("""SELECT a.record_id, a.value, a.label, a.data, r.meta FROM record_annotations a
                               JOIN records r ON r.id = a.record_id
                               WHERE a.kind = 'lang' AND a.record_id = ANY(%s)""", (record_ids,)).fetchall()
        for r in rows:
            data = dict(r["data"] or {})
            auto_status = data.get("auto_status") or r["label"]
            auto_value = data.get("auto_value") or r["value"]
            if choice == "reset":
                label, value = auto_status, auto_value
                for k in ("auto_status", "auto_value", "by", "batch"):
                    data.pop(k, None)
            else:
                value = {"source": data.get("declared"), "detected": auto_value}.get(choice, code)
                value = _lang.normalize(value)
                if not value:
                    continue
                label = "manual"
                for k in ("by", "batch"):   # önceki toplu kararın izi kalmasın
                    data.pop(k, None)
                data.update(auto_status=auto_status, auto_value=auto_value, **(note or {}))
            conn.execute("DELETE FROM record_annotations WHERE record_id = %s AND kind = 'lang'", (r["record_id"],))
            conn.execute("""INSERT INTO record_annotations (record_id, kind, value, label, data, origin)
                            VALUES (%s, 'lang', %s, %s, %s, %s)""",
                         (r["record_id"], value, label, Jsonb(data), "manual" if label == "manual" else data.get("model") or "auto"))
            lang_now = value if label in _lang.APPLIED else _lang.record_language(r["meta"])
            changed += conn.execute("UPDATE records SET language = %s WHERE id = %s AND language IS DISTINCT FROM %s",
                                    (lang_now, r["record_id"], lang_now)).rowcount
        return changed

    def work_annotations(self, conn, work_id: int) -> list[dict]:
        return conn.execute(
            """SELECT a.record_id, a.kind, a.value, a.label, a.data, a.origin FROM record_annotations a
               JOIN records x ON x.id = a.record_id
               WHERE x.work_id = %s ORDER BY a.kind, a.label NULLS LAST, a.value""", (work_id,)).fetchall()

    @staticmethod
    def _pair_works(pairs: list[dict]) -> set[int]:
        return {w for p in pairs for w in (p["work_a"], p["work_b"])}

    @staticmethod
    def research_works(conn, research_id: int, among: set[int]) -> set[int]:
        """Verilen eserlerden araştırmanın havuzunda (dışlanmamış) olanlar (büyük araştırmanın tüm eserleri uygulamaya
        taşınmaz). 3.1.4: mükerrer önerileri ve toplu bağlama yalnızca havuzla."""
        if not among:
            return set()
        return {r["work_id"] for r in conn.execute(
            "SELECT work_id FROM research_pool WHERE project_id = %s AND state = 'in' AND work_id = ANY(%s)",
            (research_id, sorted(among)))}

    def dup_suspect_works(self, conn, research_id: int | None = None) -> set[int]:
        """4.4.14 veri kalitesi: karar bekleyen mükerrer önerilerindeki eserler (araştırmada: iki eseri de havuzda olanlar)."""
        pairs = self._suggestion_pairs(conn)
        if research_id is not None:
            works = self.research_works(conn, research_id, self._pair_works(pairs))
            pairs = [p for p in pairs if p["work_a"] in works and p["work_b"] in works]
        return self._pair_works(pairs)

    def research_duplicates(self, research_id: int) -> dict:
        """Araştırmadaki olası mükerrerler: iki eseri de araştırmada olan öneriler (grup sayısı; kesinler ayrıca)."""
        with self.connect() as conn:
            pairs = self._suggestion_pairs(conn)
            works = self.research_works(conn, research_id, self._pair_works(pairs))
            pairs = [p for p in pairs if p["work_a"] in works and p["work_b"] in works]
        return {"groups": len(self._clusters(pairs)), "certain": len(self._clusters([p for p in pairs if p["certain"]]))}

    # --- araştırma kümeleri ---
    def collections(self) -> list[dict]:
        with self.connect() as conn:
            return [dict(r) for r in conn.execute(
                """SELECT c.*, (SELECT count(*) FROM research_collection_records cr WHERE cr.collection_id = c.id) AS works
                   FROM research_collections c ORDER BY c.updated_at DESC, c.id DESC""")]

    def collection(self, cid: int) -> dict | None:
        with self.connect() as conn:
            r = conn.execute("""SELECT c.*, (SELECT count(*) FROM research_collection_records cr
                                            WHERE cr.collection_id = c.id) AS works
                                FROM research_collections c WHERE c.id = %s""", (cid,)).fetchone()
        return dict(r) if r else None

    def create_collection(self, name: str, description: str = "") -> dict:
        with self.connect() as conn:
            cid = conn.execute("INSERT INTO research_collections (name, description) VALUES (%s, %s) RETURNING id",
                               (name, description)).fetchone()["id"]
        return self.collection(cid)

    def update_collection(self, cid: int, name: str, description: str) -> bool:
        with self.connect() as conn:
            return conn.execute("UPDATE research_collections SET name = %s, description = %s, updated_at = now() "
                                "WHERE id = %s", (name, description, cid)).rowcount == 1

    def delete_collection(self, cid: int) -> bool:
        with self.connect() as conn:
            return conn.execute("DELETE FROM research_collections WHERE id = %s", (cid,)).rowcount == 1

    def add_to_collection(self, cid: int, ids: list[int] | None, f: RecordFilter) -> int:
        """Seçilen kayıtların ya da filtreye uyanların eserlerini kümeye ekler (eser başına bir kayıt; kümede olan eser
        yeniden eklenmez)."""
        if ids is not None:
            src, params = "SELECT r.work_id FROM records r WHERE r.id = ANY(%s)", [ids]
        else:
            clause, params = self._where(f)
            src = f"SELECT r.work_id FROM records r {clause}"
        with self.connect() as conn:
            self.apply_tuning(conn)
            n = conn.execute(
                f"""INSERT INTO research_collection_records (collection_id, record_id)
                    SELECT %s, min(r.id) FROM records r
                    WHERE r.work_id IN ({src})
                      AND r.work_id NOT IN (SELECT x.work_id FROM research_collection_records cr JOIN records x
                                            ON x.id = cr.record_id WHERE cr.collection_id = %s)
                    GROUP BY r.work_id ON CONFLICT DO NOTHING""", [cid] + params + [cid]).rowcount
            conn.execute("UPDATE research_collections SET updated_at = now() WHERE id = %s", (cid,))
        return n

    def remove_from_collection(self, cid: int, ids: list[int] | None, f: RecordFilter) -> int:
        """Eserleri kümeden çıkarır (eserin kümedeki kaydı; kayıtlar Kütüphane'de kalır)."""
        if ids is not None:
            src, params = "SELECT r.work_id FROM records r WHERE r.id = ANY(%s)", [ids]
        else:
            clause, params = self._where(f)
            src = f"SELECT r.work_id FROM records r {clause}"
        with self.connect() as conn:
            n = conn.execute(
                f"""DELETE FROM research_collection_records cr USING records x
                    WHERE cr.collection_id = %s AND x.id = cr.record_id AND x.work_id IN ({src})""",
                [cid] + params).rowcount
            conn.execute("UPDATE research_collections SET updated_at = now() WHERE id = %s", (cid,))
        return n

    # Filtre sayımları tüm veritabanı üzerindedir (filtreden bağımsız) ve 1 milyona yakın kayıtta 8–11 sn sürüyordu:
    # sonuç, ilgili tabloların yazma iziyle (writes_sig; 4.4.30'a kadar pg_stat sayaçları) imzalanıp bellekte tutulur; veri
    # değişmedikçe yanıt anında döner. İlk hesaplama sorguları paralel bağlantılarla çalıştırır.
    FACET_TABLES = ("records", "works", "record_edits", "record_annotations", "relations", "fulltexts", "type_overrides",
                    "record_identifiers", "searches", "search_records")

    def _facets_sig(self, conn) -> tuple:
        # 4.4.31 yazma izi tüm kaydedilmiş yazmaları kapsar (dil dışlamaları record_annotations'ta); ek kesin sayımlar
        # gereksizleşti
        return self.writes_sig(conn, self.FACET_TABLES)

    def record_sources(self) -> list[str]:
        """Kayıtları olan kaynaklar (Kütüphane'nin kaynak filtresi). UNIQUE (source, source_id) dizininde gevşek
        tarama: her kaynağa dizinden atlanır, kayıtlar sayılmaz (972 bin kayıtta ~14 ms)."""
        with self.connect() as conn:
            return [r["source"] for r in conn.execute(
                """WITH RECURSIVE s AS (
                     (SELECT source FROM records ORDER BY source LIMIT 1)
                     UNION ALL
                     SELECT (SELECT source FROM records WHERE source > s.source ORDER BY source LIMIT 1)
                     FROM s WHERE s.source IS NOT NULL)
                   SELECT source FROM s WHERE source IS NOT NULL""")]

    def facets(self) -> dict:
        """Filtre seçenekleri ve eser sayıları: yayın türleri, diller, kaynaklar, yıllar, ilişkiler, etiketler."""
        with self.connect() as conn:
            sig = self._facets_sig(conn)
        cached = getattr(self, "_facets_cache", None)
        if cached and cached[0] == sig:
            return cached[1]
        with self._facets_lock:
            cached = getattr(self, "_facets_cache", None)
            if cached and cached[0] == sig:
                return cached[1]
            return self._facets_compute(sig)

    def _facets_compute(self, sig) -> dict:
        from concurrent.futures import ThreadPoolExecutor
        queries = {
            "types": (f"""SELECT {TYPE_EXPR} AS value, count(DISTINCT r.work_id) AS count FROM records r
                          GROUP BY 1 ORDER BY 2 DESC, 1""", "all"),
            "designs": ("""SELECT COALESCE(design_label, '') AS value, count(DISTINCT work_id) AS count FROM records
                           GROUP BY 1 ORDER BY 2 DESC, 1""", "all"),
            "languages": ("""SELECT COALESCE(language, '') AS value, count(DISTINCT work_id) AS count
                             FROM records GROUP BY 1 ORDER BY 2 DESC, 1""", "all"),
            "years": ("SELECT min(year) AS min, max(year) AS max FROM records", "one"),
            "languages_pending": ("SELECT count(*) AS n FROM records WHERE language IS NULL", "n"),
            "sources": ("""SELECT source AS value, count(DISTINCT work_id) AS count FROM records
                           GROUP BY 1 ORDER BY 2 DESC""", "all"),
            "fulltext_works": ("""SELECT count(DISTINCT r.work_id) AS n FROM fulltexts ft
                                  JOIN records r ON r.id = ft.record_id""", "n"),
            "relations": ("SELECT " + ", ".join(f"(SELECT count(DISTINCT work_id) FROM ({q}) s) AS {k}"
                                               for k, q in RELATION_SETS.items()), "one"),
            "tags": ("""SELECT tag AS value, count(DISTINCT x.work_id) AS count
                        FROM record_edits e JOIN records x ON x.id = e.record_id,
                             jsonb_array_elements_text(e.value) tag
                        WHERE e.field = 'tags' AND jsonb_typeof(e.value) = 'array'
                        GROUP BY 1 ORDER BY 2 DESC, 1""", "all"),
        }

        def run(item):
            key, (sql, kind) = item
            with self.connect() as c:
                cur = c.execute(sql)
                return key, cur.fetchall() if kind == "all" else (cur.fetchone()["n"] if kind == "n" else cur.fetchone())
        with ThreadPoolExecutor(max_workers=4) as pool:
            out = dict(pool.map(run, queries.items()))
        self._facets_cache = (sig, out)
        return out

    def get_record(self, record_id: int) -> dict | None:
        with self.connect() as conn:
            rec = conn.execute(
                """SELECT id, source, source_id, doi, entry_type, title, authors, year, work_id,
                          container, citation_key, language, meta, raw, created_at, updated_at
                   FROM records WHERE id = %s""", (record_id,)).fetchone()
            if not rec:
                return None
            rec["searches"] = conn.execute(
                """SELECT DISTINCT s.id, s.source, s.keywords, s.from_year, s.to_year, s.created_at
                   FROM searches s JOIN search_records sr ON sr.search_id = s.id
                   JOIN records r ON r.id = sr.record_id
                   WHERE r.work_id = %s ORDER BY s.created_at DESC""",
                (rec["work_id"],)).fetchall()
            members = self._members(conn, [rec["work_id"]])[rec["work_id"]]
            metas = {r["id"]: r["meta"] for r in conn.execute(
                "SELECT id, meta FROM records WHERE work_id = %s", (rec["work_id"],))}
            manual = conn.execute("SELECT manual FROM works WHERE id = %s",
                                  (rec["work_id"],)).fetchone()
            rec["fulltexts"] = self.work_fulltexts(conn, rec["work_id"])
            rec["edits_raw"] = self.work_edits(conn, [rec["work_id"]]).get(rec["work_id"], {})
            rec["relations"] = self.work_relations(conn, rec["work_id"])
            rec["annotations"] = self.work_annotations(conn, rec["work_id"])  # ORCID, ROR, eklenen kimlikler
            rec["rel"] = self.relation_flags(conn, [rec["work_id"]]).get(rec["work_id"], {})
            rec["oc_citations"] = self.work_oc_citations(conn, rec["work_id"])
        rec["work"] = {"id": rec["work_id"], "members": members,
                       "shared": self._shared_ids(members), "manual": bool(manual and manual["manual"])}
        rec["member_metas"] = [metas[m["id"]] for m in members if m["id"] != record_id]
        return rec

    EXPORT_CHUNK = 5000   # dışa aktarmada bir seferde okunan eser

    def export_reps(self, ids: list[int] | None, f: RecordFilter, sort: str, desc: bool) -> list[tuple[int, int]]:
        """Dışa aktarılacak eserlerin temsilcileri (kayıt, eser), sıralı. ids verildiyse o kayıtların eserleri."""
        if ids is not None:
            reps, params = ("""SELECT DISTINCT ON (r.work_id) r.* FROM records r
                               WHERE r.id = ANY(%s) ORDER BY r.work_id, r.id""", [ids])
        else:
            reps, params = self._representatives(f)
        with self.connect() as conn:
            self.apply_tuning(conn)
            return [(r["id"], r["work_id"]) for r in conn.execute(
                f"SELECT r.id, r.work_id FROM ({reps}) r {self._order(sort, desc)}", params)]

    def export_chunk(self, reps: list[tuple[int, int]], raw: bool = False) -> list[list[dict]]:
        """Temsilcilerin eserleri (temsilci başta, kayıt listesi). raw: temsilcinin ham verisi (yalnızca BibTeX); özet
        kayıtta saklanan meta'dan (catalog.export_meta)."""
        work_ids = [w for _, w in reps]
        with self.connect() as conn:
            rows = conn.execute(
                """SELECT r.id, r.work_id, r.source, r.citation_key, r.language, r.meta, r.created_at
                   FROM records r WHERE r.work_id = ANY(%s) ORDER BY r.id""", (work_ids,)).fetchall()
            raws = {r["id"]: r["raw"] for r in conn.execute(
                "SELECT id, raw FROM records WHERE id = ANY(%s)", ([i for i, _ in reps],))} if raw else {}
            edits = self.work_edits(conn, work_ids)
        by_work: dict[int, list[dict]] = {}
        for r in rows:
            by_work.setdefault(r["work_id"], []).append(r)
        out = []
        for rid, w in reps:
            members = by_work.get(w, [])
            members.sort(key=lambda m: m["id"] != rid)  # temsilci başta
            if not members:
                continue
            if raw:
                members[0]["raw"] = raws.get(members[0]["id"])
            if w in edits:
                members[0]["edits"] = {k: v["value"] for k, v in edits[w].items()}
            out.append(members)
        return out

    EXPORT_PREFETCH = 2   # okunmakta olan sonraki parça (veritabanı okuması biçimlendirmeyle eşzamanlı)

    def export_chunks(self, reps: list[tuple[int, int]], raw: bool = False):
        """Parçalar sırayla; sonraki EXPORT_PREFETCH parça arka planda okunur (bütün kütüphanede okuma diskte dağınık
        kayıtlar yüzünden parça başına saniyeler sürüyor; biçimlendirme bu sırada bekliyordu)."""
        from concurrent.futures import ThreadPoolExecutor
        parts = [reps[i:i + self.EXPORT_CHUNK] for i in range(0, len(reps), self.EXPORT_CHUNK)]
        if len(parts) <= 1:
            for p in parts:
                yield self.export_chunk(p, raw)
            return
        with ThreadPoolExecutor(self.EXPORT_PREFETCH) as ex:
            futs = [ex.submit(self.export_chunk, p, raw) for p in parts[:self.EXPORT_PREFETCH]]
            nxt = len(futs)
            while futs:
                chunk = futs.pop(0).result()
                if nxt < len(parts):
                    futs.append(ex.submit(self.export_chunk, parts[nxt], raw))
                    nxt += 1
                yield chunk

    def export_works(self, ids: list[int] | None, f: RecordFilter, sort: str,
                     desc: bool, raw: bool = True) -> list[list[dict]]:
        """Dışa aktarılacak eserler (sıralı; kaynakça ve küçük kümeler için hepsi bellekte); her eser, temsilcisi başta
        olmak üzere kayıt listesidir. ids verildiyse o kayıtların eserleri, yoksa filtreye uyanlar."""
        out: list[list[dict]] = []
        for chunk in self.export_chunks(self.export_reps(ids, f, sort, desc), raw):
            out.extend(chunk)
        return out

    # ======================================================================= #
    # Tam metin deposu
    # ======================================================================= #
    def fulltext_stats(self) -> dict:
        with self.connect() as conn:
            row = conn.execute(
                """SELECT (SELECT count(*) FROM records) AS records,
                          (SELECT count(DISTINCT record_id) FROM fulltexts) AS with_fulltext,
                          (SELECT count(*) FROM fulltexts) AS files,
                          (SELECT COALESCE(sum(size_bytes), 0) FROM fulltexts) AS bytes,
                          -- PMCID: kimlik tablosundan (dizinli; meta JSONB'yi açmak 1 milyon kayıtta ~35 sn sürüyordu;
                          -- PMC ID Converter'ın eklediği kimlikler de sayılır)
                          (SELECT count(DISTINCT record_id) FROM record_identifiers WHERE kind = 'pmcid') AS with_pmcid,
                          (SELECT count(*) FROM records WHERE doi IS NOT NULL) AS with_doi""").fetchone()
        return dict(row)

    FT_COLS = ("ft.id, ft.record_id, ft.path, ft.kind, ft.origin, ft.license, ft.original_name, "
               "ft.pages, ft.size_bytes, ft.created_at")

    def add_fulltext(self, record_id: int, info: dict, kind: str, origin: str,
                     original_name: str, pages: int | None, text: str | None,
                     license: str | None = None) -> dict:
        with self.connect() as conn:
            row = conn.execute(
                f"""INSERT INTO fulltexts (record_id, path, kind, origin, size_bytes, sha256,
                                           original_name, pages, text, license)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    RETURNING {self.FT_COLS.replace('ft.', '')}""",
                (record_id, info["path"], kind, origin, info["size_bytes"], info["sha256"],
                 original_name, pages, text, license)).fetchone()
        return row

    def fetch_candidates(self, ids: list[int] | None, f: RecordFilter, limit: int | None = None) -> list[dict]:
        """Tam metni olmayan eserlerden açık erişim aranabilecek olanlar: PMCID, DOI veya
        OpenAlex kaydı olanlar. Her eser için temsilci kayıt, başlık, PMCID, DOI ve OpenAlex
        ham kayıtları."""
        if ids is not None:
            works, params = "SELECT work_id FROM records WHERE id = ANY(%s)", [ids]
        else:
            clause, params = self._where(f)
            works = f"SELECT r.work_id FROM records r {clause}"
        with self.connect() as conn:
            rows = conn.execute(
                f"""SELECT w.work_id,
                           (SELECT min(id) FROM records WHERE work_id = w.work_id) AS record_id,
                           (SELECT ri.value FROM record_identifiers ri JOIN records x ON x.id = ri.record_id
                             WHERE x.work_id = w.work_id AND ri.kind = 'pmcid' LIMIT 1) AS pmcid,
                           (SELECT ri.value FROM record_identifiers ri JOIN records x ON x.id = ri.record_id
                             WHERE x.work_id = w.work_id AND ri.kind = 'doi' LIMIT 1) AS doi,
                           (SELECT title FROM records WHERE work_id = w.work_id ORDER BY id LIMIT 1) AS title,
                           EXISTS (SELECT 1 FROM records x WHERE x.work_id = w.work_id
                                    AND x.source = 'openalex') AS has_openalex
                    FROM (SELECT DISTINCT work_id FROM ({works}) q) w
                    WHERE NOT EXISTS (SELECT 1 FROM fulltexts ft JOIN records x ON x.id = ft.record_id
                                       WHERE x.work_id = w.work_id)
                    ORDER BY w.work_id""", params).fetchall()
            rows = [r for r in rows if r["pmcid"] or r["doi"] or r["has_openalex"]][:limit]
            oa = {}
            work_ids = [r["work_id"] for r in rows if r["has_openalex"]]
            if work_ids:
                for x in conn.execute("""SELECT work_id, source, raw FROM records
                                         WHERE work_id = ANY(%s) AND source = 'openalex'""", (work_ids,)):
                    oa.setdefault(x["work_id"], []).append(x)
        return [{**r, "members": oa.get(r["work_id"], [])} for r in rows]

    # --- günlük ---

    def log(self, category: str, action: str, message: str, details: dict | None = None,
            level: str = "info", conn=None) -> None:
        sql = "INSERT INTO activity_log (category, level, action, message, details) VALUES (%s, %s, %s, %s, %s)"
        params = (category, level, action, message[:2000], Jsonb(details or {}))
        if conn is not None:
            conn.execute(sql, params)
            return
        with self.connect() as c:
            c.execute(sql, params)

    def list_logs(self, category: str, q: str | None, level: str | None, limit: int, offset: int) -> dict:
        where, params = ["category = %s"], [category]
        if q:
            where.append("(message ILIKE %s OR details::text ILIKE %s)")
            params += [f"%{q}%"] * 2
        if level:
            where.append("level = %s")
            params.append(level)
        clause = " AND ".join(where)
        with self.connect() as conn:
            total = conn.execute(f"SELECT count(*) AS n FROM activity_log WHERE {clause}", params).fetchone()["n"]
            items = conn.execute(f"""SELECT id, at, level, action, message, details FROM activity_log
                                     WHERE {clause} ORDER BY at DESC, id DESC LIMIT %s OFFSET %s""",
                                 params + [limit, offset]).fetchall()
            counts = {r["category"]: r["n"] for r in conn.execute(
                "SELECT category, count(*) AS n FROM activity_log GROUP BY 1")}
        return {"total": total, "items": items, "counts": counts}

    def clear_logs(self, category: str) -> int:
        with self.connect() as conn:
            return conn.execute("DELETE FROM activity_log WHERE category = %s", (category,)).rowcount

    # --- kalıcı işler ---
    def save_job(self, job_id: str, kind: str, params: dict, state: str, progress: dict,
                 error: str | None = None) -> None:
        with self.connect() as conn:
            conn.execute(
                """INSERT INTO jobs (id, kind, params, state, progress, error)
                   VALUES (%s, %s, %s, %s, %s, %s)
                   ON CONFLICT (id) DO UPDATE SET state = EXCLUDED.state, progress = EXCLUDED.progress,
                       error = EXCLUDED.error, params = EXCLUDED.params, updated_at = now()""",
                (job_id, kind, Jsonb(params), state, Jsonb(progress), error))

    def get_job(self, job_id: str) -> dict | None:
        with self.connect() as conn:
            return conn.execute("SELECT * FROM jobs WHERE id = %s", (job_id,)).fetchone()

    def search_source_ids(self, search_id: int, source: str, ids: list[str]) -> set[str]:
        """Verilen kaynak kimliklerinden bu aramaya kaydedilmiş olanlar."""
        with self.connect() as conn:
            return {r["source_id"] for r in conn.execute(
                """SELECT r.source_id FROM search_records sr JOIN records r ON r.id = sr.record_id
                   WHERE sr.search_id = %s AND r.source = %s AND r.source_id = ANY(%s)""", (search_id, source, ids))}

    def jobs_in_state(self, states: tuple[str, ...], kind: str | None = None) -> list[dict]:
        with self.connect() as conn:
            sql = "SELECT * FROM jobs WHERE state = ANY(%s)" + (" AND kind = %s" if kind else "")
            return conn.execute(sql + " ORDER BY updated_at DESC",
                                (list(states), kind) if kind else (list(states),)).fetchall()

    def enrich_candidates(self, ids: list[int] | None, f: RecordFilter, limit: int,
                          sources: tuple[str, ...] = ("openalex", "pubmed", "crossref", "europepmc"),
                          light: bool = False) -> list[dict]:
        """Metadatası eksik eserler: hiçbir kaydında özet, yazar, yıl, dergi veya DOI'den biri
        yok ve DOI ya da PMID ile aranabiliyor (light: 4.1.2 hafif tamamlama, yalnızca özeti olmayanlar). Her eser için başlık, DOI, PMID ve kayıtlı kaynaklar. Son 24 saatte
        (PREP_RECHECK_HOURS) denenmiş eserler alınmaz: bulunamayanlar her çalıştırmada yeniden sorulmasın."""
        if ids is not None:
            works, params = "SELECT work_id FROM records WHERE id = ANY(%s)", [ids]
        else:
            clause, params = self._where(f)
            works = f"SELECT r.work_id FROM records r {clause}"
        with self.connect() as conn:
            return conn.execute(
                f"""SELECT r.work_id, min(r.title) AS title,
                           min(ri_doi.value) AS doi, min(ri_pm.value) AS pmid,
                           array_agg(DISTINCT r.source) AS sources
                    FROM records r
                    LEFT JOIN record_identifiers ri_doi ON ri_doi.record_id = r.id AND ri_doi.kind = 'doi'
                    LEFT JOIN record_identifiers ri_pm ON ri_pm.record_id = r.id AND ri_pm.kind = 'pmid'
                    WHERE r.work_id IN ({works})
                    GROUP BY r.work_id
                    HAVING (min(ri_doi.value) IS NOT NULL OR min(ri_pm.value) IS NOT NULL)
                       AND NOT {prep_recent("enrich")} AND NOT {prep_recent("enrich_none")}
                       AND {NO_ABSTRACT_WORK if light else INCOMPLETE_WORK}
                       AND NOT (array_agg(DISTINCT r.source) @> %s::text[])
                    ORDER BY r.work_id LIMIT %s""", params + [list(sources), limit]).fetchall()

    def enrich_incomplete(self, work_ids: list[int], light: bool = False) -> set[int]:
        """Eserlerden hâlâ özeti, yazarı, yılı, dergisi veya DOI'si eksik olanlar (veri tamamlamada her
        kaynaktan önce sorulur: ucuz kaynak tamamladıysa pahalısına gidilmez). light: yalnızca özeti olmayanlar."""
        if not work_ids:
            return set()
        with self.connect() as conn:
            return {r["work_id"] for r in conn.execute(
                f"""SELECT r.work_id FROM records r
                    LEFT JOIN record_identifiers ri_doi ON ri_doi.record_id = r.id AND ri_doi.kind = 'doi'
                    WHERE r.work_id = ANY(%s) GROUP BY r.work_id
                    HAVING {NO_ABSTRACT_WORK if light else INCOMPLETE_WORK}""", (work_ids,))}

    def fulltext_manifest(self) -> list[dict]:
        with self.connect() as conn:
            return conn.execute(
                """SELECT ft.path, ft.kind, ft.origin, ft.license, ft.original_name, ft.created_at,
                          r.id AS record_id, r.citation_key, r.doi, r.meta->>'pmid' AS pmid,
                          r.meta->>'pmcid' AS pmcid, r.title
                   FROM fulltexts ft JOIN records r ON r.id = ft.record_id ORDER BY ft.id""").fetchall()

    def delete_fulltext_paths(self, paths: list[str]) -> int:
        """Diskte bulunmayan dosyaların bağlantılarını kaldırır."""
        if not paths:
            return 0
        with self.connect() as conn:
            return conn.execute("DELETE FROM fulltexts WHERE path = ANY(%s)", (paths,)).rowcount

    def fulltext_by_sha(self, record_id: int, sha256: str) -> dict | None:
        """Aynı eserde aynı içerikli dosya zaten var mı?"""
        with self.connect() as conn:
            return conn.execute(
                f"""SELECT {self.FT_COLS} FROM fulltexts ft JOIN records r ON r.id = ft.record_id
                    WHERE ft.sha256 = %s AND r.work_id = (SELECT work_id FROM records WHERE id = %s)""",
                (sha256, record_id)).fetchone()

    def work_fulltexts(self, conn, work_id: int) -> list[dict]:
        return conn.execute(
            f"""SELECT {self.FT_COLS} FROM fulltexts ft JOIN records r ON r.id = ft.record_id
                WHERE r.work_id = %s ORDER BY ft.created_at""", (work_id,)).fetchall()

    def get_fulltext(self, fulltext_id: int) -> dict | None:
        with self.connect() as conn:
            return conn.execute(
                f"""SELECT {self.FT_COLS}, r.citation_key FROM fulltexts ft
                    JOIN records r ON r.id = ft.record_id WHERE ft.id = %s""", (fulltext_id,)).fetchone()

    def delete_fulltext(self, fulltext_id: int) -> dict | None:
        with self.connect() as conn:
            return conn.execute("DELETE FROM fulltexts WHERE id = %s RETURNING path",
                                (fulltext_id,)).fetchone()

    def record_by_identifier(self, kind: str, value: str) -> int | None:
        with self.connect() as conn:
            row = conn.execute("""SELECT record_id FROM record_identifiers WHERE kind = %s AND value = %s
                                  ORDER BY record_id LIMIT 1""", (kind, value)).fetchone()
        return row["record_id"] if row else None

    def delete_works(self, record_ids: list[int]) -> dict:
        """Verilen kayıtların eserlerini (eserin tüm kaynak kayıtlarıyla) siler ve çöp kutusuna alır.
        Tam metin dosyalarının yolları çöp klasörüne taşınmak üzere döndürülür."""
        import trash
        with self.connect() as conn:
            work_ids = [r["work_id"] for r in conn.execute(
                "SELECT DISTINCT work_id FROM records WHERE id = ANY(%s)", (record_ids,))]
            label = conn.execute("SELECT min(title) AS t FROM records WHERE work_id = ANY(%s)", (work_ids,)).fetchone()["t"]
            tid = trash.open_entry(conn, "works", f"{len(work_ids)} eser" + (f": {label}" if len(work_ids) == 1 and label else ""))
            result = self._delete_works_conn(conn, work_ids, tid)
            trash.finish_entry(conn, tid, {"works": result["works"], "records": result["records"]}, result["paths"])
        self._suggest_cache = None
        return {**result, "trash_id": tid}

    def _delete_works_conn(self, conn, work_ids: list[int], trash_id: int) -> dict:
        """Eserleri ve tüm kayıtlarını aynı işlem içinde siler; önce çöp kutusuna kopyalar. Bağlı tablolar
        ON DELETE CASCADE ile temizlenir."""
        import trash
        if not work_ids:
            return {"works": 0, "records": 0, "paths": []}
        paths = [r["path"] for r in conn.execute(
            """SELECT ft.path FROM fulltexts ft JOIN records r ON r.id = ft.record_id
               WHERE r.work_id = ANY(%s)""", (work_ids,))]
        rec_ids = [r["id"] for r in conn.execute("SELECT id FROM records WHERE work_id = ANY(%s)", (work_ids,))]
        trash.capture(conn, trash_id, "works", "t.id = ANY(%s)", (work_ids,))
        trash.capture_records(conn, trash_id, rec_ids)
        # Günlük: her silinen eser için başlık, kimlikler ve kaynak kayıtları
        for w in conn.execute(
                """SELECT work_id, min(title) AS title, min(year) AS year, min(doi) AS doi,
                          array_agg(source || ':' || source_id ORDER BY id) AS sources,
                          min(meta->>'pmid') AS pmid, min(authors) AS authors, min(container) AS container,
                          (SELECT count(*) FROM fulltexts ft JOIN records x ON x.id = ft.record_id
                            WHERE x.work_id = r.work_id) AS fulltexts
                   FROM records r WHERE work_id = ANY(%s) GROUP BY work_id""", (work_ids,)):
            self.log("deleted", "work_deleted", w["title"] or "(başlıksız)",
                     {**{k: w[k] for k in ("year", "doi", "pmid", "authors", "container", "sources", "fulltexts")},
                      "trash_id": trash_id}, conn=conn)
        n = conn.execute("DELETE FROM records WHERE work_id = ANY(%s)", (work_ids,)).rowcount
        conn.execute("DELETE FROM works WHERE id = ANY(%s)", (work_ids,))
        # Aramaların kayıt sayıları güncel kalsın
        conn.execute("""UPDATE searches s SET saved_count = (SELECT count(*) FROM search_records sr
                                                             WHERE sr.search_id = s.id)""")
        return {"works": len(work_ids), "records": n, "paths": paths}

    def work_title_doi(self, record_id: int) -> dict:
        """Kaydın eserinin başlığı ve DOI'si (dosya adı için)."""
        with self.connect() as conn:
            return conn.execute(
                """SELECT (SELECT title FROM records x WHERE x.work_id = r.work_id AND x.title IS NOT NULL
                            ORDER BY x.id LIMIT 1) AS title,
                          (SELECT doi FROM records x WHERE x.work_id = r.work_id AND x.doi IS NOT NULL
                            ORDER BY x.id LIMIT 1) AS doi
                   FROM records r WHERE r.id = %s""", (record_id,)).fetchone() or {}

    def fulltext_name_taken(self, name: str, exclude_id: int | None = None) -> bool:
        with self.connect() as conn:
            return bool(conn.execute(
                "SELECT 1 FROM fulltexts WHERE (path LIKE %s OR path = %s) AND id IS DISTINCT FROM %s LIMIT 1",
                ("%/" + name.replace("%", r"\%").replace("_", r"\_"), name, exclude_id)).fetchone())

    def record_exists(self, record_id: int) -> bool:
        with self.connect() as conn:
            return bool(conn.execute("SELECT 1 FROM records WHERE id = %s", (record_id,)).fetchone())

    def fulltexts_for_export(self, ids: list[int] | None, f: RecordFilter) -> list[dict]:
        """Seçili kayıtların veya filtreye uyan eserlerin tam metin dosyaları."""
        if ids is not None:
            works = "SELECT work_id FROM records WHERE id = ANY(%s)"
            params = [ids]
        else:
            clause, params = self._where(f)
            works = f"SELECT r.work_id FROM records r {clause}"
        with self.connect() as conn:
            return conn.execute(
                f"""SELECT ft.id, ft.path, ft.original_name, r.work_id,
                           (SELECT r2.citation_key FROM records r2 WHERE r2.work_id = r.work_id
                             ORDER BY r2.id LIMIT 1) AS citation_key
                    FROM fulltexts ft JOIN records r ON r.id = ft.record_id
                    WHERE r.work_id IN ({works}) ORDER BY r.work_id, ft.id""", params).fetchall()

    def match_texts(self, work_ids: list[int]) -> dict[int, dict]:
        """Eşleşme yerini göstermek için eser başına özet ve konular (eserin tüm kayıtlarından)."""
        if not work_ids:
            return {}
        with self.connect() as conn:
            rows = conn.execute(
                """SELECT work_id, string_agg(DISTINCT meta->>'abstract', ' ') AS abstract,
                          string_agg(DISTINCT (SELECT string_agg(x, '; ') FROM jsonb_array_elements_text(
                              CASE WHEN jsonb_typeof(meta->'subjects') = 'array' THEN meta->'subjects' ELSE '[]' END) x), '; ') AS subjects,
                          string_agg(DISTINCT authors, '; ') AS authors, string_agg(DISTINCT container, '; ') AS containers,
                          string_agg(DISTINCT title, ' ') AS titles
                   FROM records WHERE work_id = ANY(%s) GROUP BY work_id""", (work_ids,)).fetchall()
        return {r["work_id"]: r for r in rows}

    def snippets(self, work_ids: list[int], terms: list[str], width: int = 90,
                 max_passages: int = 3) -> dict[int, dict]:
        """Tam metinlerden eşleşen yerlerin çevresindeki parçalar (her farklı terimin ilk geçtiği
        yer, en fazla max_passages) ve terim başına geçiş sayısı. Metnin tamamı uygulamaya
        taşınmaz: konum, sayım ve parça kesme PostgreSQL'de yapılır (yalnızca sayfadaki eserler)."""
        terms = list(dict.fromkeys(t.lower() for t in terms if t and t.strip()))[:8]
        if not work_ids or not terms:
            return {}
        out: dict[int, dict] = {}
        with self.connect() as conn:
            rows = conn.execute(
                """WITH hits AS (
                       SELECT r.work_id, ft.id AS ft_id, t.term, ft.text,
                              strpos(lower(ft.text), t.term) AS pos,
                              (length(ft.text) - length(replace(lower(ft.text), t.term, ''))) / length(t.term) AS n
                       FROM fulltexts ft JOIN records r ON r.id = ft.record_id
                       CROSS JOIN unnest(%s::text[]) AS t(term)
                       WHERE r.work_id = ANY(%s) AND ft.text IS NOT NULL)
                   SELECT work_id, ft_id, term, pos, n, length(text) AS len,
                          substr(text, greatest(1, pos - %s), %s) AS part
                   FROM hits WHERE pos > 0 ORDER BY work_id, ft_id, pos""",
                (terms, work_ids, width, width * 2 + 40)).fetchall()
        for row in rows:
            o = out.setdefault(row["work_id"], {"passages": [], "counts": {}, "ft": row["ft_id"], "starts": []})
            o["counts"][row["term"]] = o["counts"].get(row["term"], 0) + row["n"]
            if row["ft_id"] != o["ft"] or len(o["passages"]) >= max_passages:
                continue
            if any(abs(row["pos"] - s) < width for s in o["starts"]):  # aynı bölgeden ikinci parça alınmaz
                continue
            o["starts"].append(row["pos"])
            start = max(1, row["pos"] - width)
            text = " ".join(row["part"].split())
            o["passages"].append(("…" if start > 1 else "") + text
                                 + ("…" if start + width * 2 + 40 <= row["len"] else ""))
        return {k: {"passages": v["passages"], "counts": v["counts"]} for k, v in out.items()}

    def fulltext_links(self) -> dict[str, int]:
        with self.connect() as conn:
            rows = conn.execute("SELECT path, record_id FROM fulltexts").fetchall()
        return {r["path"]: r["record_id"] for r in rows}

    # ======================================================================= #
    # Bakım
    # ======================================================================= #
    def rebuild_records(self, rebuild, where: str = "", batch: int = 1000, after: int = 0, progress=None) -> int:
        """Kayıtların türetilmiş alanlarını ham veriden yeniden üretir (kimlik sırasıyla, after'dan sonra).
        rebuild(source, raw, language) -> (meta, bibtex, identifiers, keys) veya None.
        Hız: güncellemeler grup halinde (executemany) yazılır; kimlikleri değişmeyen ve bir esere bağlı kayıt
        yeniden bağlanmaz (kayıt başına kimlik silme / yazma ve eser araması 1 milyon kayıtta saatler sürüyordu).
        progress(last_id, done) her gruptan sonra çağrılır (kaldığı yerden sürdürme ve ilerleme göstergesi)."""
        done, last = 0, after
        while True:
            with self.connect() as conn:
                rows = conn.execute(
                    f"""SELECT id, source, raw, language, work_id FROM records
                        WHERE id > %s {('AND ' + where) if where else ''}
                        ORDER BY id LIMIT %s""", (last, batch)).fetchall()
                if not rows:
                    break
                current: dict[int, dict] = {}
                for x in conn.execute("SELECT record_id, kind, value FROM record_identifiers WHERE record_id = ANY(%s)",
                                      ([r["id"] for r in rows],)):
                    current.setdefault(x["record_id"], {})[x["kind"]] = x["value"]
                updates, relink = [], []
                for row in rows:
                    result = rebuild(row["source"], row["raw"], row["language"])
                    if not result:
                        continue
                    meta, bibtex, identifiers, keys = result
                    updates.append(self._derived_params(row["id"], meta, bibtex, keys))
                    have = current.get(row["id"], {})
                    same = (row["work_id"] is not None and all(have.get(k) == v for k, v in identifiers.items())
                            and set(have) - set(identifiers) <= {"doi", "pmid", "pmcid"})   # fazlası: PMC ID Converter
                    if not same:
                        relink.append((row["id"], identifiers))
                if updates:
                    with conn.cursor() as cur:
                        cur.executemany(UPDATE_DERIVED, updates)
                for rid, ids in relink:
                    self.link_record(conn, rid, ids)
                conn.commit()
                done += len(updates)
                last = rows[-1]["id"]
            if progress:
                progress(last, done)
        self._suggest_cache = None
        return done

    # --- tablo bakımı (VACUUM ANALYZE) ---
    MAINTAIN_TABLES = ("records", "record_identifiers", "search_records", "works", "relations", "fulltexts",
                       "record_edits", "dup_pairs", "trash_rows", "citation_nodes", "citation_edges", "activity_log", "jobs")

    def table_stats(self) -> list[dict]:
        with self.connect() as conn:
            return conn.execute(
                """SELECT relname AS table, n_live_tup AS live, n_dead_tup AS dead,
                          pg_total_relation_size(relid) AS bytes,
                          greatest(last_vacuum, last_autovacuum) AS vacuumed,
                          greatest(last_analyze, last_autoanalyze) AS analyzed
                   FROM pg_stat_user_tables ORDER BY pg_total_relation_size(relid) DESC""").fetchall()

    def vacuum(self, tables=None, progress=None) -> dict:
        """Ölü satırları temizler ve sorgu planlayıcısının istatistiklerini günceller. VACUUM bir işlem
        içinde çalışamaz: havuz dışında, autocommit bağlantıyla yapılır. Okuma ve yazma sürer (kilitlemez)."""
        import time as _time
        names = [t for t in (tables or self.MAINTAIN_TABLES)]
        t0 = _time.monotonic()
        with psycopg.connect(self.url, autocommit=True, connect_timeout=5) as conn:
            # 4.4.29 yazma izinin eskileri: tablo başına son satır kalır (imza en küçük numarayla değişir, tekrar etmez)
            if set(names) & set(WRITE_TRACKED):
                conn.execute("""DELETE FROM table_writes w WHERE w.tbl = ANY(%s)
                                AND w.id < (SELECT max(x.id) FROM table_writes x WHERE x.tbl = w.tbl)""", (names,))
                names = [*names, "table_writes"] if "table_writes" not in names else names
            for i, t in enumerate(names):
                if progress:
                    progress(f"{t} tablosu", i, len(names))
                conn.execute(f'VACUUM (ANALYZE) "{t}"')
        return {"tables": len(names), "seconds": round(_time.monotonic() - t0, 1)}

    # --- literatür taraması ---
    def multi_create(self, keywords: str, params: dict, tag: str | None) -> int:
        with self.connect() as conn:
            return conn.execute("INSERT INTO multi_searches (keywords, params, tag) VALUES (%s, %s, %s) RETURNING id",
                                (keywords, Jsonb(params), tag)).fetchone()["id"]

    def multi_update(self, multi_id: int, **fields) -> None:
        cols, vals = [], []
        for k, v in fields.items():
            cols.append(f"{k} = %s" if k != "finished" else "finished_at = now()")
            if k != "finished":
                vals.append(Jsonb(v) if isinstance(v, (dict, list)) else v)
        with self.connect() as conn:
            conn.execute(f"UPDATE multi_searches SET {', '.join(cols)} WHERE id = %s", (*vals, multi_id))

    def multi_set_summary_key(self, multi_id: int, key: str, value) -> None:
        """Özete tek anahtar yazar (ör. yapay zekâ rapor metni); özetin geri kalanı değişmez."""
        with self.connect() as conn:
            conn.execute("UPDATE multi_searches SET summary = COALESCE(summary, '{}'::jsonb) || jsonb_build_object(%s::text, %s::jsonb) "
                         "WHERE id = %s", (key, Jsonb(value), multi_id))

    def multi_get(self, multi_id: int) -> dict | None:
        with self.connect() as conn:
            return conn.execute("SELECT * FROM multi_searches WHERE id = %s", (multi_id,)).fetchone()

    def multi_queued(self) -> list[int]:
        """Yeniden indirme için sırada bekleyen taramalar (eskiden yeniye)."""
        with self.connect() as conn:
            return [r["id"] for r in conn.execute("SELECT id FROM multi_searches WHERE state = 'queued' ORDER BY id")]

    def multi_list(self, limit: int = 30) -> list[dict]:
        with self.connect() as conn:
            return conn.execute("""SELECT id, keywords, tag, state, created_at, finished_at, params->'sources' AS sources,
                                          summary->'prisma' AS prisma, summary->'sources' AS src_summary
                                   FROM multi_searches ORDER BY id DESC LIMIT %s""",
                                (limit,)).fetchall()

    def multi_elapsed(self, multi_id: int) -> dict[str, float]:
        """Taramanın görevlerinin (ilk çalışma, sürdürme, yeniden indirme) etkin süreleri: {görev: sn}. Aralarda ya da
        uygulama kapalıyken geçen süre sayılmaz."""
        with self.connect() as conn:
            return {r["id"]: float(r["s"]) for r in conn.execute(
                """SELECT id, progress->'state'->>'_elapsed' AS s FROM jobs
                   WHERE kind = 'task:multi_search' AND params->'params'->>'multi_id' = %s
                     AND progress->'state'->>'_elapsed' IS NOT NULL""", (str(multi_id),))}

    def multi_stats(self, search_ids: dict) -> dict:
        """Kaynaklar arası çakışma: kaynak başına kayıt, eser ve yalnızca o kaynakta bulunan eser; toplam tekil eser."""
        ids = [int(v) for v in search_ids.values() if v]
        if not ids:
            return {"unique_works": 0, "records": 0, "per_search": {}}
        with self.connect() as conn:
            rows = conn.execute(
                """WITH sr AS (SELECT s.search_id, r.work_id FROM search_records s JOIN records r ON r.id = s.record_id
                               WHERE s.search_id = ANY(%s)),
                        w AS (SELECT work_id, count(DISTINCT search_id) AS n FROM sr GROUP BY work_id)
                   SELECT sr.search_id, count(*) AS records, count(DISTINCT sr.work_id) AS works,
                          count(DISTINCT sr.work_id) FILTER (WHERE w.n = 1) AS only_here
                   FROM sr JOIN w USING (work_id) GROUP BY sr.search_id""", (ids,)).fetchall()
            unique = conn.execute(
                """SELECT count(DISTINCT r.work_id) AS n FROM search_records s JOIN records r ON r.id = s.record_id
                   WHERE s.search_id = ANY(%s)""", (ids,)).fetchone()["n"]
        return {"unique_works": unique, "records": sum(r["records"] for r in rows),
                "per_search": {r["search_id"]: {k: r[k] for k in ("records", "works", "only_here")} for r in rows}}

    def multi_merge_stats(self, search_ids: list[int]) -> dict:
        """3.1.3 PRISMA: kaynak aramalarının birleştirilmesi (eser düzeyinde). records = aramalara bağlı kayıt (PRISMA
        belirlenen), unique_works = tekil eser; aradaki fark (çıkarılan mükerrer) iki kalemdir: within_source = aynı
        aramada aynı eserin birden çok kaydı, cross_source = eserin birden çok aramada bulunması (eser başına arama
        sayısı − 1). by_sources = {k: k aramada bulunan eser sayısı}; pairs = iki arama arasında ortak eser sayısı."""
        ids = [int(x) for x in dict.fromkeys(search_ids)]
        if not ids:
            return {"records": 0, "unique_works": 0, "within_source": 0, "cross_source": 0, "by_sources": {}, "pairs": []}
        with self.connect() as conn:
            self.apply_tuning(conn)
            cte = """WITH sr AS (SELECT s.search_id, x.work_id, count(*) AS n FROM search_records s
                                 JOIN records x ON x.id = s.record_id
                                 WHERE s.search_id = ANY(%(ids)s) AND x.work_id IS NOT NULL GROUP BY 1, 2)"""
            t = conn.execute(cte + """ SELECT COALESCE(sum(n), 0) AS records, count(*) AS links,
                                              count(DISTINCT work_id) AS works FROM sr""", {"ids": ids}).fetchone()
            dist = {int(r["k"]): r["n"] for r in conn.execute(cte + """ SELECT k, count(*) AS n FROM
                    (SELECT work_id, count(*) AS k FROM sr GROUP BY work_id) w GROUP BY k ORDER BY k""", {"ids": ids})}
            pairs = [dict(r) for r in conn.execute(cte + """ SELECT a.search_id AS a, b.search_id AS b, count(*) AS n
                     FROM sr a JOIN sr b ON b.work_id = a.work_id AND b.search_id > a.search_id GROUP BY 1, 2""", {"ids": ids})]
        records, links, works = int(t["records"]), int(t["links"]), int(t["works"])
        return {"records": records, "unique_works": works, "within_source": records - links, "cross_source": links - works,
                "by_sources": dist, "pairs": pairs}

    def records_of_searches(self, search_ids: list[int], since=None) -> list[int]:
        """Aramaların kayıtları; since verilirse yalnızca o andan sonra veritabanına eklenenler (yeni kayıtlar)."""
        with self.connect() as conn:
            return [r["record_id"] for r in conn.execute(
                """SELECT DISTINCT sr.record_id FROM search_records sr JOIN records r ON r.id = sr.record_id
                   WHERE sr.search_id = ANY(%s) AND (%s::timestamptz IS NULL OR r.created_at >= %s)""",
                (search_ids, since, since))]

    def multi_work_info(self, search_ids: list[int]) -> list[dict]:
        """Aramaların eserleri ve eleme için eserin tüm kayıtlarından birleştirilmiş bilgi: temsilci kayıt
        (eserin bu aramalardaki en küçük kimlikli kaydı), bu aramalardaki kaynaklar, diller, türler, özet
        var mı, en büyük atıf, geri çekilmiş mi, yalnızca ön baskı mı."""
        with self.connect() as conn:
            self.apply_tuning(conn)
            return conn.execute(
                r"""WITH rw AS (SELECT r.work_id, min(r.id) AS rep, array_agg(DISTINCT r.source) AS sources
                                FROM search_records sr JOIN records r ON r.id = sr.record_id
                                WHERE sr.search_id = ANY(%s) AND r.work_id IS NOT NULL GROUP BY r.work_id)
                    SELECT rw.work_id, rw.rep, rw.sources,
                           array_remove(array_agg(DISTINCT NULLIF(x.language, '')), NULL) AS languages,
                           array_remove(array_agg(DISTINCT x.type_label), NULL) AS type_labels,
                           bool_or(COALESCE(x.has_abstract, COALESCE(x.meta->>'abstract', '') <> '')) AS has_abstract,
                           max(COALESCE(x.cited_by, CASE WHEN x.meta->>'cited_by' ~ '^\d{1,9}$' THEN (x.meta->>'cited_by')::int END)) AS cited_by,
                           -- geri çekilmiş: kaynak işareti veya doğrulanmış geri çekme ilişkisi (Retraction Watch dahil)
                           bool_or(x.retracted OR EXISTS (SELECT 1 FROM relations rel WHERE rel.earlier_id = x.id
                                   AND rel.kind = 'retraction' AND rel.status = 'confirmed')) AS retracted,
                           bool_and(x.is_preprint) AS preprint
                    FROM rw JOIN records x ON x.work_id = rw.work_id
                    GROUP BY rw.work_id, rw.rep, rw.sources""", (search_ids,)).fetchall()

    def multi_set_exclusions(self, multi_id: int, rows: list[tuple[int, str]]) -> None:
        """Otomatik eleme sonucunu yazar (önceki otomatik kararlar silinir; kullanıcının dahil ettikleri korunur)."""
        with self.connect() as conn:
            conn.execute("DELETE FROM multi_exclusions WHERE multi_id = %s AND NOT included", (multi_id,))
            with conn.cursor() as cur:
                cur.executemany("""INSERT INTO multi_exclusions (multi_id, record_id, reason) VALUES (%s, %s, %s)
                                   ON CONFLICT (multi_id, record_id) DO NOTHING""",
                                [(multi_id, rid, why) for rid, why in rows])

    def multi_excluded(self, multi_id: int, limit: int | None = 100, offset: int = 0) -> tuple[int, list[dict]]:
        """Dışlanan eserler (temsilci kayıt bilgisiyle) ve toplam sayı."""
        with self.connect() as conn:
            total = conn.execute("SELECT count(*) AS n FROM multi_exclusions WHERE multi_id = %s AND NOT included",
                                 (multi_id,)).fetchone()["n"]
            rows = conn.execute(
                """SELECT e.record_id, e.reason, r.work_id, r.source, r.meta->>'title' AS title, r.meta->>'year' AS year,
                          r.meta->>'doi' AS doi, r.meta->>'pmid' AS pmid, r.language, r.type_label,
                          r.meta->>'container' AS container
                   FROM multi_exclusions e JOIN records r ON r.id = e.record_id
                   WHERE e.multi_id = %s AND NOT e.included ORDER BY e.reason, e.record_id LIMIT %s OFFSET %s""",
                (multi_id, limit, offset)).fetchall()
        return total, rows

    def multi_excluded_map(self, multi_id: int) -> dict[int, str]:
        """Dışlanan eserlerin temsilci kayıtları ve nedenleri (kullanıcının dahil ettikleri hariç)."""
        with self.connect() as conn:
            return {r["record_id"]: r["reason"] for r in conn.execute(
                "SELECT record_id, reason FROM multi_exclusions WHERE multi_id = %s AND NOT included", (multi_id,))}

    def multi_include(self, multi_id: int, record_ids: list[int]) -> list[int]:
        """Kullanıcı dışlanan eserleri dahil eder; eser kimliklerini döndürür."""
        with self.connect() as conn:
            return [r["work_id"] for r in conn.execute(
                """UPDATE multi_exclusions e SET included = true FROM records r
                   WHERE r.id = e.record_id AND e.multi_id = %s AND e.record_id = ANY(%s) AND NOT e.included
                   RETURNING r.work_id""", (multi_id, record_ids))]

    def tag_works(self, work_ids: list[int], tag: str, remove: bool = False) -> int:
        """Eserlere kullanıcı etiketi ekler (remove=True: kaldırır)."""
        if not work_ids:
            return 0
        with self.connect() as conn:
            if remove:
                return conn.execute("""UPDATE record_edits e SET value = e.value - %(tag)s, edited_at = now()
                                       FROM records x WHERE x.id = e.record_id AND e.field = 'tags'
                                         AND x.work_id = ANY(%(w)s) AND e.value ? %(tag)s""",
                                    {"w": work_ids, "tag": tag}).rowcount
            n = conn.execute("""UPDATE record_edits e SET value = e.value || jsonb_build_array(%(tag)s::text), edited_at = now()
                                FROM records x WHERE x.id = e.record_id AND e.field = 'tags'
                                  AND x.work_id = ANY(%(w)s) AND NOT (e.value ? %(tag)s)""",
                             {"w": work_ids, "tag": tag}).rowcount
            n += conn.execute("""INSERT INTO record_edits (record_id, field, value, source_value)
                                 SELECT min(r.id), 'tags', jsonb_build_array(%(tag)s::text), NULL FROM records r
                                 WHERE r.work_id = ANY(%(w)s)
                                   AND NOT EXISTS (SELECT 1 FROM record_edits e JOIN records y ON y.id = e.record_id
                                                   WHERE y.work_id = r.work_id AND e.field = 'tags')
                                 GROUP BY r.work_id""", {"w": work_ids, "tag": tag}).rowcount
        return n

    def multi_link_review(self, multi_id: int, review_id: int | None, title: str, kind: str, question: dict,
                          protocol: dict, search_ids: list[int], reps: list[int], excluded: dict[int, str]) -> int:
        """PRISMA / PROSPERO: literatür taramasını bir derleme kaydına (reviews) bağlar. Aramalar
        review_searches'e, eserlerin temsilci kayıtları review_records'a (belirleme aşaması; otomatik
        dışlananlar karar ve gerekçesiyle) yazılır. Elle verilmiş kararlar korunur."""
        with self.connect() as conn:
            if review_id and conn.execute("SELECT 1 FROM reviews WHERE id = %s", (review_id,)).fetchone():
                conn.execute("""UPDATE reviews SET title = %s, kind = %s, question = %s, protocol = %s, updated_at = now()
                                WHERE id = %s""", (title, kind, Jsonb(question), Jsonb(protocol), review_id))
            else:
                review_id = conn.execute("""INSERT INTO reviews (title, kind, question, protocol, settings)
                                            VALUES (%s, %s, %s, %s, %s) RETURNING id""",
                                         (title, kind, Jsonb(question), Jsonb(protocol),
                                          Jsonb({"multi_id": multi_id}))).fetchone()["id"]
                conn.execute("UPDATE multi_searches SET review_id = %s WHERE id = %s", (review_id, multi_id))
            conn.execute("""INSERT INTO review_searches (review_id, search_id) SELECT %s, unnest(%s::bigint[])
                            ON CONFLICT DO NOTHING""", (review_id, search_ids))
            conn.execute("DELETE FROM review_records WHERE review_id = %s AND reviewer = %s", (review_id, AUTO_REVIEWER))
            reasons = [excluded.get(r) for r in reps]
            conn.execute(
                """INSERT INTO review_records (review_id, record_id, stage, decision, reason, reviewer, decided_at)
                   SELECT %s, r, 'identified', CASE WHEN why IS NULL THEN NULL ELSE 'exclude' END, why, %s,
                          CASE WHEN why IS NULL THEN NULL ELSE now() END
                   FROM unnest(%s::bigint[], %s::text[]) AS t(r, why)
                   ON CONFLICT (review_id, record_id) DO NOTHING""", (review_id, AUTO_REVIEWER, reps, reasons))
        return review_id

    # --- Arama analizleri (search_analysis.py) ---
    ANALYSIS_COLS = """id, source, keywords, from_year, to_year, max_results, options, total_results, saved_count, new_count,
                       status, complete, created_at, finished_at"""

    def analysis_searches(self, sources: list[str] | None = None, ids: list[int] | None = None) -> list[dict]:
        """Arama analizinde eşleştirilecek aramalar: verilen kaynaklardaki (None: tümü) ya da kimlikleri verilen aramalar."""
        with self.connect() as conn:
            return conn.execute(
                f"""SELECT {self.ANALYSIS_COLS} FROM searches
                    WHERE (%(src)s::text[] IS NULL OR source = ANY(%(src)s)) AND (%(ids)s::bigint[] IS NULL OR id = ANY(%(ids)s))
                    ORDER BY id""", {"src": sources, "ids": ids}).fetchall()

    def analysis_targets(self, limit: int = 300) -> dict:
        """Arama analizi seçicisi: son aramalar ve literatür taramaları."""
        with self.connect() as conn:
            searches = conn.execute(
                f"""SELECT {self.ANALYSIS_COLS} FROM searches s
                    WHERE NOT EXISTS (SELECT 1 FROM multi_searches m, jsonb_each_text(m.search_ids) e
                                      WHERE e.value = s.id::text)
                    ORDER BY id DESC LIMIT %s""", (limit,)).fetchall()
            multi = conn.execute("""SELECT id, keywords, tag, state, created_at, params->'sources' AS sources, search_ids
                                    FROM multi_searches ORDER BY id DESC LIMIT %s""", (limit,)).fetchall()
        return {"searches": searches, "multi": multi}

    def multi_excluded_works(self, multi_id: int) -> dict[int, str]:
        """Literatür taramasında ölçütlerle dışlanan (dahil edilmemiş) eserler: work_id -> neden."""
        with self.connect() as conn:
            return {r["work_id"]: r["reason"] for r in conn.execute(
                """SELECT DISTINCT ON (r.work_id) r.work_id, e.reason FROM multi_exclusions e
                   JOIN records r ON r.id = e.record_id
                   WHERE e.multi_id = %s AND NOT e.included AND r.work_id IS NOT NULL
                   ORDER BY r.work_id, e.record_id""", (multi_id,))}

    def analysis_works(self, search_ids: list[int], regex: str | None) -> list[dict]:
        """Aramaların eserleri: bu aramalardaki kaynaklar ve kayıt sayısı; eserin tüm kayıtlarından özet var mı,
        filtre terimi başlık / özet / anahtar kelimelerde geçiyor mu, diller, yıl ve temsilci kayıt.
        2.7.1: özet has_abstract sütunundan (JSONB'ye yalnızca filtre terimi varsa bakılır; 1,1 milyon kayıtta
        192 sn → ~23 sn)."""
        if not search_ids:
            return []
        with self.connect() as conn:
            self.apply_tuning(conn)
            return conn.execute(
                """WITH sr AS (SELECT DISTINCT s.record_id, x.source, x.work_id FROM search_records s
                               JOIN records x ON x.id = s.record_id
                               WHERE s.search_id = ANY(%(ids)s) AND x.work_id IS NOT NULL),
                        w AS (SELECT work_id, array_agg(DISTINCT source) AS srcs, count(*) AS records, min(record_id) AS rep
                              FROM sr GROUP BY work_id)
                   SELECT w.work_id, w.srcs, w.records, w.rep,
                          bool_or(COALESCE(r.has_abstract, false)) AS has_abstract,
                          """ + ("true" if regex is None else """bool_or((COALESCE(r.title, '') || ' ' || COALESCE(r.meta->>'abstract', '')
                                        || ' ' || COALESCE(r.meta->>'subjects', '')) ~* %(re)s)""") + """ AS hit,
                          array_remove(array_agg(DISTINCT NULLIF(r.language, '')), NULL) AS languages,
                          min(r.year) AS year
                   FROM w JOIN records r ON r.work_id = w.work_id
                   GROUP BY w.work_id, w.srcs, w.records, w.rep""", {"ids": search_ids, "re": regex}).fetchall()

    def analysis_sig(self, search_ids: list[int], multi_ids: list[int]) -> tuple:
        """Arama analizi önbelleği imzası: kayıt / eser kümesi + seçilen aramaların durumu + taramaların dışlamaları."""
        with self.connect() as conn:
            s = conn.execute("""SELECT count(*) AS n, max(finished_at) AS f, sum(saved_count) AS c, max(id) AS m
                                FROM searches""").fetchone()
            x = conn.execute("""SELECT count(*) AS n, count(*) FILTER (WHERE included) AS i FROM multi_exclusions
                                WHERE multi_id = ANY(%s)""", (multi_ids or [0],)).fetchone()
            return self._records_sig(conn) + (s["n"], s["f"], s["c"], s["m"], x["n"], x["i"])

    def search_dedup_counts(self, search_ids: list[int]) -> dict[int, dict]:
        """2.7.0 PRISMA kaynak tablosu: aramalar verilen sırayla değerlendirilir; bir eser ilk bulunduğu aramaya
        sayılır (kept: mükerrer elemesinden sonra kalan; toplamı tekil eser sayısıdır), works: aramadaki tekil eser,
        only_here: yalnızca bu aramada bulunan eser. Aramanın kendisinden: sorgu, yıllar, tarih, sonuç, yazılan."""
        ids = [int(x) for x in dict.fromkeys(search_ids)]
        if not ids:
            return {}
        with self.connect() as conn:
            self.apply_tuning(conn)
            rows = conn.execute(
                """WITH o AS (SELECT search_id, pos FROM unnest(%(ids)s::bigint[]) WITH ORDINALITY AS t(search_id, pos)),
                        sr AS (SELECT DISTINCT s.search_id, x.work_id FROM search_records s
                               JOIN records x ON x.id = s.record_id
                               WHERE s.search_id = ANY(%(ids)s) AND x.work_id IS NOT NULL),
                        f AS (SELECT sr.work_id, min(o.pos) AS first, count(*) AS n FROM sr JOIN o USING (search_id)
                              GROUP BY sr.work_id),
                        c AS (SELECT o.search_id, count(sr.work_id) AS works,
                                     count(*) FILTER (WHERE f.first = o.pos) AS kept,
                                     count(*) FILTER (WHERE f.n = 1) AS only_here
                              FROM o LEFT JOIN sr USING (search_id) LEFT JOIN f USING (work_id) GROUP BY o.search_id)
                   SELECT q.id, q.source, q.keywords, q.from_year, q.to_year, q.created_at, q.finished_at, q.status,
                          q.total_results, q.saved_count, c.works, c.kept, c.only_here
                   FROM c JOIN searches q ON q.id = c.search_id""", {"ids": ids}).fetchall()
        return {r["id"]: dict(r) for r in rows}

    def works_by_seed(self, seeds: list[dict]) -> list[set[int]]:
        """Tohum çalışmaların eserleri (DOI / PMID kimliğiyle, yoksa normalleştirilmiş başlıkla)."""
        out = []
        with self.connect() as conn:
            for s in seeds:
                ids: set[int] = set()
                doi = (s.get("doi") or "").strip().lower().removeprefix("https://doi.org/")
                pmid = str(s.get("pmid") or "").strip()
                if doi:
                    ids |= {r["work_id"] for r in conn.execute(
                        """SELECT x.work_id FROM record_identifiers ri JOIN records x ON x.id = ri.record_id
                           WHERE ri.kind = 'doi' AND ri.value = %s""", (doi,))}
                if pmid.isdigit():
                    ids |= {r["work_id"] for r in conn.execute(
                        """SELECT x.work_id FROM record_identifiers ri JOIN records x ON x.id = ri.record_id
                           WHERE ri.kind = 'pmid' AND ri.value = %s""", (pmid,))}
                if not ids and s.get("norm_title"):
                    ids |= {r["work_id"] for r in conn.execute(
                        "SELECT work_id FROM records WHERE norm_title = %s", (s["norm_title"],))}
                out.append(ids - {None})
        return out

    def type_overrides(self) -> dict:
        with self.connect() as conn:
            return {(r["source"], r["source_label"].lower()): r["type_key"]
                    for r in conn.execute("SELECT source, source_label, type_key FROM type_overrides")}

    def set_type_override(self, source: str, source_label: str, type_key: str | None,
                          type_label: str, type_group: str, design_label: str | None = None) -> int:
        """Eşlemeyi kaydeder (type_key None: varsayılana dön) ve o kaynağın o etiketli kayıtlarının
        türünü tek güncellemeyle değiştirir (yeniden türetme gerekmez)."""
        with self.connect() as conn:
            if type_key:
                conn.execute("""INSERT INTO type_overrides (source, source_label, type_key) VALUES (%s, %s, %s)
                                ON CONFLICT (source, source_label) DO UPDATE SET type_key = EXCLUDED.type_key,
                                                                                  updated_at = now()""",
                             (source, source_label, type_key))
            else:
                conn.execute("DELETE FROM type_overrides WHERE source = %s AND lower(source_label) = lower(%s)",
                             (source, source_label))
            # elle eşleme kullanıcının kararıdır: iki eksen de güvenilir sayılır
            return conn.execute(
                """UPDATE records SET type_label = %s, design_label = %s, format_reliable = true,
                          design_reliable = %s IS NOT NULL,
                          meta = meta || jsonb_build_object('type_label', %s::text, 'type_group', %s::text,
                                                            'design_label', %s::text, 'format_reliable', true,
                                                            'design_reliable', %s IS NOT NULL)
                   WHERE source = %s AND lower(meta->>'source_type') = lower(%s)""",
                (type_label, design_label, design_label, type_label, type_group, design_label, design_label,
                 source, source_label)).rowcount

    def backfill_languages(self, batch: int = 500) -> int:
        """Dili henüz belirlenmemiş kayıtları işler (eski kayıtlar için bir kerelik)."""
        done = 0
        with self.connect() as conn:
            while True:
                rows = conn.execute(
                    "SELECT id, meta FROM records WHERE language IS NULL ORDER BY id LIMIT %s",
                    (batch,)).fetchall()
                if not rows:
                    return done
                with conn.cursor() as cur:
                    cur.executemany("UPDATE records SET language = %s WHERE id = %s",
                                    [(record_language(r["meta"]), r["id"]) for r in rows])
                conn.commit()
                done += len(rows)


db = Database(os.environ.get("DATABASE_URL"))
