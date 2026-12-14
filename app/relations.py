"""Yayınlar arası ilişkilerin taranması (İlişkiler sayfası > İlişkileri tara).

1. Metadata: kaynakların bildirdiği ilişkiler (catalog.mark_relations → meta.relations; Crossref
   update-to / updated-by / relation, PubMed CommentsCorrections, Europe PMC commentCorrectionList)
   karşı taraf DOI/PMID ile veritabanında aranır ve doğrulanmış (confirmed) ilişki olarak yazılır;
   karşı taraf veritabanında yoksa dış kimlikle (external) saklanır.
2. Bildirim önerileri: başlığı "Retraction:", "Correction to:", "Erratum", "Expression of concern"
   gibi başlayan kayıtlar (meta.notice) için, ön ek atılmış başlığa en çok benzeyen özgün makale.
3. Ön baskı önerileri: ön baskıların (meta.is_preprint), ilk yazarı veya başlığının başı aynı ve
   başlığı çok benzeyen, aynı yıl ya da sonraki 3 yıl içinde yayımlanmış sürümleri.
Öneriler onaylanınca doğrulanır, reddedilince bir daha önerilmez.
"""

from __future__ import annotations

import datetime
import json
import re

from catalog import normalize_text

NOTICE_PREFIX = re.compile(
    r"^(retraction (note|notice|statement)|notice of retraction|retraction|retracted article|"
    r"correction (notice )?(to|for)|correction|corrigendum (to|for)?|erratum (to|for|in)?|errata|"
    r"(editorial )?expression of concern( for| about| regarding)?)\s+", re.I)
NOTICE_MIN = 0.6     # bildirim ↔ özgün makale başlık benzerliği
PREPRINT_MIN = 0.7   # ön baskı ↔ yayımlanmış sürüm başlık benzerliği
NOTICE_INDEX_MIN = 10  # bu kadar bildirim aranacaksa başlıklar geçici trigram dizinine alınır (3.1.6)


def _last_scan(db) -> dict:
    try:
        return json.loads(db.get_state("relations_scan") or "{}")
    except ValueError:
        return {}


# Araştırmanın eserleri (scope taramasında): %(pid)s araştırma kimliği
from db import research_pool_sql

# 3.1.4: araştırma kapsamlı tarama yalnızca araştırmanın havuzunda (dışlanmamış eserler); havuz taramanın başında
# bir kez geçici tabloya alınır (her bildirim sorgusunda yeniden hesaplanmasın)
RESEARCH_WORKS = "SELECT work_id FROM rel_pool"


PARTS = ("sources", "notices", "preprints")


def scan(db, progress, cancelled, full: bool = False, research_id: int | None = None,
         parts: tuple = PARTS) -> dict:
    """full=False (varsayılan): artımlı. Son taramadan (state relations_scan: max_id, at) sonra eklenen ya da güncellenen
    kayıtlar: 1) bunların bildirdiği ilişkiler + karşı tarafı sonradan veritabanına gelmiş dış ilişkilerin kayıtları,
    2) yeni bildirimler tüm veritabanında, eski (eşleşmemiş) bildirimler yalnızca yeni kayıtlar arasında,
    3) en az bir tarafı yeni olan ön baskı çiftleri. İlk tarama ya da full=True: tüm kayıtlar (1 milyon kayıtta ~13 dk).
    meta JSONB yerine aynı bilgiyi taşıyan sütunlar (notice, is_preprint) kullanılır.
    research_id: yalnızca araştırmanın eserleri: kaynakların bildirdiği ilişkiler araştırmanın kayıtlarından,
    bildirimler ve ön baskı çiftleri iki tarafı da araştırmada olanlar arasında; artımlı durum güncellenmez.
    parts (4.3.1): yalnızca araştırmada; sources (kaynakların bildirdiği), notices (bildirimler), preprints (ön baskı ↔
    yayımlanmış sürüm; araştırmanın k. adımı). Kütüphane taraması her zaman üçünü birden yapar."""
    if research_id is None:
        parts = PARTS
    stats = {"confirmed_new": 0, "external": 0, "suggested_new": 0, "notices": 0, "preprints": 0}
    if research_id is not None:
        full = True
    prev = {} if full else _last_scan(db)
    since_id = int(prev["max_id"]) if prev.get("max_id") is not None else None
    since_at = prev.get("started_at")
    stats["incremental"] = since_id is not None
    with db.connect() as conn:
        started = conn.execute("SELECT now() AS t, (SELECT max(id) FROM records) AS m").fetchone()
        # değişen kayıtlar: yeni (id > since_id) ya da son taramadan sonra güncellenmiş
        changed = ("true" if since_id is None
                   else "(r.id > %(since_id)s OR r.updated_at > %(since_at)s::timestamptz)")
        q = {"since_id": since_id or 0, "since_at": since_at or "1970-01-01", "pid": research_id}
        if research_id is not None:
            progress("Araştırmanın havuzu hesaplanıyor", 0, 0)
            conn.execute("DROP TABLE IF EXISTS rel_pool")
            conn.execute(f"CREATE TEMP TABLE rel_pool AS {research_pool_sql('%(pid)s')}", q)
            conn.execute("CREATE INDEX ON rel_pool (work_id)")
            conn.execute("ANALYZE rel_pool")
            changed = f"r.work_id IN ({RESEARCH_WORKS})"
            stats["research_id"] = research_id
            stats["works"] = conn.execute("SELECT count(*) AS n FROM rel_pool").fetchone()["n"]
        # 1) metadata ilişkileri
        # değişen kayıtlar önce ucuz sütunlarla bulunur, meta JSONB yalnızca onlarda açılır (koşul tek WHERE'de
        # iken planlayıcı 1 milyon kaydın meta'sını açıyordu: değişen kayıt yokken bile 41 sn)
        progress("1/3 Kaynakların bildirdiği ilişkiler: kayıtlar bulunuyor", 0, 0)
        if "sources" not in parts:
            rows = []
        elif research_id is not None:   # 3.1.6: ilişki bilgisi olan kayıtlar kısmi dizinden (records_relations_idx)
            rows = conn.execute(
                f"""SELECT r.id, r.source, r.meta->'relations' AS rels FROM records r
                    WHERE r.meta ? 'relations' AND {changed}""", q).fetchall()
        else:
            rows = conn.execute(
                f"""WITH ch AS MATERIALIZED (SELECT r.id FROM records r WHERE {changed})
                    SELECT r.id, r.source, r.meta->'relations' AS rels FROM ch JOIN records r ON r.id = ch.id
                    WHERE r.meta ? 'relations'""", q).fetchall()
        stats["with_relations"] = len(rows)
        stage1 = "1/3 Kaynakların bildirdiği ilişkiler ({} kayıt)".format(_n(len(rows)))
        if since_id is not None:
            # karşı tarafı sonradan gelen dış ilişkiler: kaydını yeniden işle
            again = conn.execute(
                """SELECT DISTINCT r.id, r.source, r.meta->'relations' AS rels FROM relations rel
                   JOIN records r ON r.id = COALESCE(rel.earlier_id, rel.later_id)
                   WHERE rel.external IS NOT NULL AND EXISTS (
                       SELECT 1 FROM record_identifiers ri JOIN records y ON y.id = ri.record_id
                       WHERE y.id > %s AND ((ri.kind = 'doi' AND ri.value = lower(rel.external->>'doi'))
                                            OR (ri.kind = 'pmid' AND ri.value = rel.external->>'pmid')))""",
                (since_id,)).fetchall()
            seen = {r["id"] for r in rows}
            rows += [r for r in again if r["id"] not in seen]
        for i, r in enumerate(rows):
            if i % 200 == 0:
                progress(stage1, i, len(rows))
                if cancelled():
                    return {**stats, "cancelled": True}
            for rel in r["rels"] or []:
                target = None
                for kind in ("doi", "pmid"):
                    if rel.get(kind):
                        hit = conn.execute(
                            "SELECT min(record_id) AS id FROM record_identifiers WHERE kind = %s AND value = %s",
                            (kind, str(rel[kind]).lower())).fetchone()
                        if hit and hit["id"] and hit["id"] != r["id"]:
                            target = hit["id"]
                            break
                ext = None if target else {k: rel[k] for k in ("doi", "pmid") if rel.get(k)}
                earlier, later = (target, r["id"]) if rel["dir"] == "to" else (r["id"], target)
                res = db.upsert_relation(conn, rel["kind"], earlier, later, ext, "confirmed", r["source"],
                                         evidence={"via": rel.get("doi") or rel.get("pmid")})
                if res != "kept":
                    stats["external" if ext else "confirmed_new"] += 1
        if cancelled():
            return {**stats, "cancelled": True}

        any_new = since_id is None or conn.execute(
            "SELECT EXISTS (SELECT 1 FROM records WHERE id > %s) AS x", (since_id,)).fetchone()["x"]
        # 2) bildirimler (geri çekme / düzeltme / endişe) için özgün makale önerisi
        notices = [] if "notices" not in parts else conn.execute(
            f"""SELECT r.id, r.work_id, r.year, r.title, r.notice AS kind, {changed} AS fresh FROM records r
               WHERE r.notice IS NOT NULL {"AND " + changed if research_id is not None else ""} AND NOT EXISTS (
                   SELECT 1 FROM relations rel JOIN records x ON x.id = rel.later_id
                   WHERE x.work_id = r.work_id AND rel.kind = r.notice AND rel.status = 'confirmed')
            """, q).fetchall()
        conn.execute("SET LOCAL pg_trgm.similarity_threshold = %s" % NOTICE_MIN)
        # aranacak bildirimler: eski bildirim + yeni kayıt yoksa aday yok; kısa başlık aranmaz
        todo = []
        for n in notices:
            if not n["fresh"] and not any_new:
                continue
            core = normalize_text(NOTICE_PREFIX.sub("", (n["title"] or "").strip(" :.-").replace(":", " ", 1)))
            if len(core) >= 20:
                todo.append((n, core))
        stats["notices_searched"] = len(todo)
        # 3.1.6: aday başlıklar trigram dizinli geçici tabloya alınır (norm_title'ın kalıcı trigram dizini yok; her
        # bildirim tüm başlıkları dizinsiz tarıyordu: araştırmada bildirim başına 4–24 sn). Birkaç bildirimde dizin
        # kurmak (~1 dk) taramadan pahalı: o zaman records'ta aranır
        titles = "records"
        if len(todo) >= NOTICE_INDEX_MIN:
            progress("2/3 Bildirimler: başlık dizini hazırlanıyor ({} bildirim)".format(_n(len(todo))), 0, 0)
            in_scope = f"AND work_id IN ({RESEARCH_WORKS})" if research_id is not None else ""
            conn.execute("DROP TABLE IF EXISTS rel_titles")
            conn.execute(f"""CREATE TEMP TABLE rel_titles AS SELECT id, work_id, norm_title, year, notice FROM records
                             WHERE notice IS NULL AND norm_title <> '' {in_scope}""")
            conn.execute("CREATE INDEX ON rel_titles USING gin (norm_title gin_trgm_ops)")
            conn.execute("ANALYZE rel_titles")
            titles = "rel_titles"
        stage2 = "2/3 Bildirimler için özgün makale aranıyor ({} bildirim)".format(_n(len(todo)))
        for i, (n, core) in enumerate(todo):
            if i % 5 == 0:
                progress(stage2, i, len(todo))
                if cancelled():
                    return {**stats, "cancelled": True}
            # eski bildirim: yalnızca son taramadan sonra gelen kayıtlar arasında (öncekilerle zaten denendi)
            only_new = "" if n["fresh"] else "AND id > %s"
            in_scope = f"AND work_id IN ({RESEARCH_WORKS})" if research_id is not None and titles == "records" else ""
            hit = conn.execute(
                f"""SELECT id, similarity(norm_title, %s) AS sim FROM {titles}
                   WHERE norm_title %% %s AND work_id <> %s AND notice IS NULL
                     AND (year IS NULL OR %s::int IS NULL OR year <= %s::int) {only_new} {in_scope}
                   ORDER BY sim DESC, id LIMIT 1""",
                (core, core, n["work_id"], n["year"], n["year"]) + (() if n["fresh"] else (since_id,))).fetchone()
            if hit:
                stats["notices"] += 1
                if db.upsert_relation(conn, n["kind"], hit["id"], n["id"], None, "suggested", "title",
                                      score=round(hit["sim"], 3), evidence={"similarity": round(hit["sim"], 3)}) == "new":
                    stats["suggested_new"] += 1

        # 3) ön baskı ↔ yayımlanmış sürüm (artımlı: en az bir tarafı yeni)
        scope = f"AND work_id IN ({RESEARCH_WORKS})" if research_id is not None else ""
        if "preprints" not in parts:
            scope += " AND false"
        n_pre = conn.execute(f"SELECT count(*) AS n FROM records WHERE is_preprint {scope}").fetchone()["n"]
        stats["preprints_scanned"] = n_pre
        progress("3/3 Ön baskıların yayımlanmış sürümleri aranıyor ({} ön baskı)".format(_n(n_pre)), 0, 0)
        pre_all = f"SELECT * FROM records WHERE is_preprint {scope}"
        pub_all = f"SELECT * FROM records WHERE NOT is_preprint AND notice IS NULL {scope}"
        # aday çiftler: aynı ilk yazar ya da aynı başlık başı (iki ayrı dizinli birleştirme; OR koşulu dizin
        # kullandırmıyordu). Artımlı taramada yalnızca yeni ön baskılar × tüm yayınlar ve tüm ön baskılar × yeni yayınlar
        # (eskiden tüm ön baskılar × tüm yayınlar birleştirilip sonra "en az biri yeni" süzülüyordu: yeni kayıt
        # yokken bile 11 sn)
        join = lambda a, b: f"""SELECT p.id AS pid, q.id AS qid FROM ({a}) p JOIN ({b}) q
                                  ON q.first_author = p.first_author AND p.first_author <> ''
                                UNION SELECT p.id, q.id FROM ({a}) p JOIN ({b}) q
                                  ON left(q.norm_title, 40) = left(p.norm_title, 40) AND length(p.norm_title) >= 40"""
        if since_id is None:
            cand = join(pre_all, pub_all)
        else:
            cand = (join(pre_all + " AND id > %(since_id)s", pub_all) + " UNION "
                    + join(pre_all, pub_all + " AND id > %(since_id)s"))
        has_new = since_id is None or conn.execute(
            "SELECT EXISTS (SELECT 1 FROM records WHERE id > %s) AS x", (since_id,)).fetchone()["x"]
        pairs = [] if not has_new else conn.execute(
            f"""WITH c AS ({cand})
               SELECT DISTINCT ON (p.work_id, q.work_id) p.id AS earlier, q.id AS later,
                      p.work_id AS ew, q.work_id AS lw, similarity(p.norm_title, q.norm_title) AS sim,
                      (p.first_author <> '' AND p.first_author = q.first_author) AS same_author
               FROM c JOIN records p ON p.id = c.pid JOIN records q ON q.id = c.qid
               WHERE p.work_id <> q.work_id AND similarity(p.norm_title, q.norm_title) >= %(min)s
                 AND (p.year IS NULL OR q.year IS NULL OR q.year BETWEEN p.year AND p.year + 3)
               ORDER BY p.work_id, q.work_id, sim DESC""", {**q, "min": PREPRINT_MIN}).fetchall()
        pairs = one_direction(conn, pairs)
        for p in pairs:
            stats["preprints"] += 1
            if db.upsert_relation(conn, "preprint", p["earlier"], p["later"], None, "suggested", "title",
                                  score=round(p["sim"], 3),
                                  evidence={"similarity": round(p["sim"], 3), "same_author": p["same_author"]}) == "new":
                stats["suggested_new"] += 1
        stats["mutual_removed"] = collapse_mutual(conn)
        if research_id is None:   # kapsamlı tarama artımlı durumu değiştirmez
            db.set_state_conn(conn, "relations_scan", json.dumps(
                {"at": datetime.datetime.now().isoformat(timespec="seconds"), **stats,
                 "max_id": started["m"] or 0, "started_at": started["t"].isoformat()}))
        conn.execute("DROP TABLE IF EXISTS rel_titles")
    progress("Tamamlandı", 1, 1)
    return stats


# --- 4.1.9: ön baskı önerileri iki eser arasında tek yönde ----------------------------------------------------------
# Bir eserin hem ön baskı hem yayımlanmış kaydı olabilir (bioRxiv + dergi): o zaman A'nın ön baskısı → B'nin yayını ve
# B'nin ön baskısı → A'nın yayını birlikte öneriliyordu (gerçek veride 158 çift; ağaçta kök kalmıyor, ikisini onaylamak
# çelişkili). Yön: önce yalnızca ön baskı kayıtlarından oluşan eser ön baskı tarafıdır (karşısında ön baskı kaydı yoksa),
# sonra yayın tarihi önce olan, sonra benzerlik. Ters yönde öneri ya da doğrulanmış ilişki (ön baskı / sürüm) varsa
# yeni öneri yazılmaz; reddedilmiş ters yön engel değildir (kullanıcı o yönü yanlış buldu).
DIRECTED = ("preprint", "version")


def _work_info(conn, works: set[int]) -> dict[int, dict]:
    if not works:
        return {}
    return {r["work_id"]: r for r in conn.execute(
        """SELECT work_id, bool_and(is_preprint) AS pure, bool_or(is_preprint) AS any_pre,
                  min(COALESCE(meta->>'published', year::text)) AS d
           FROM records WHERE work_id = ANY(%s) GROUP BY work_id""", (sorted(works),))}


def _direction_key(info: dict, ew: int, lw: int, sim: float, rid: int):
    """Büyük olan yön seçilir: ön baskı tarafı yalnızca ön baskı + karşı tarafta ön baskı yok > erken tarih > benzerlik."""
    a, b = info.get(ew) or {}, info.get(lw) or {}
    clean = bool(a.get("pure")) and not b.get("any_pre")
    da, db_ = a.get("d") or "9999", b.get("d") or "9999"
    return (clean, da <= db_, sim or 0, -rid)


def one_direction(conn, pairs: list) -> list:
    """Aday ön baskı çiftlerinden her eser çifti için tek yön; ters yönü zaten bağlı (öneri / doğrulanmış) olanlar atlanır."""
    if not pairs:
        return pairs
    works = {x for p in pairs for x in (p["ew"], p["lw"])}
    info = _work_info(conn, works)
    best: dict = {}
    for p in pairs:
        k = frozenset((p["ew"], p["lw"]))
        key = _direction_key(info, p["ew"], p["lw"], p["sim"], p["earlier"])
        if k not in best or key > best[k][0]:
            best[k] = (key, p)
    linked = {(r["ew"], r["lw"]) for r in conn.execute(
        """SELECT e.work_id AS ew, l.work_id AS lw FROM relations rel
           JOIN records e ON e.id = rel.earlier_id JOIN records l ON l.id = rel.later_id
           WHERE rel.kind = ANY(%s) AND rel.status <> 'dismissed' AND (e.work_id = ANY(%s) OR l.work_id = ANY(%s))""",
        (list(DIRECTED), sorted(works), sorted(works)))}
    return [p for _, p in best.values() if (p["lw"], p["ew"]) not in linked]


def collapse_mutual(conn) -> int:
    """Var olan çift yönlü önerileri teke indirir: ters yönü doğrulanmış öneri silinir; iki yön de öneriyse
    one_direction ile aynı kuralla kaybeden silinir. Yalnızca başlık benzerliği önerileri (origin title, durum
    suggested) silinir; kaynak ilişkileri, onaylanan ve reddedilenler korunur. Dönüş: silinen öneri sayısı."""
    rows = conn.execute(
        """WITH w AS (SELECT rel.id, rel.status, rel.origin, rel.score, e.work_id AS ew, l.work_id AS lw
                      FROM relations rel JOIN records e ON e.id = rel.earlier_id JOIN records l ON l.id = rel.later_id
                      WHERE rel.kind = ANY(%s) AND rel.status <> 'dismissed' AND e.work_id <> l.work_id)
           SELECT a.id, a.status, a.origin, a.score, a.ew, a.lw, b.id AS bid, b.status AS bstatus, b.origin AS borigin,
                  b.score AS bscore
           FROM w a JOIN w b ON a.ew = b.lw AND a.lw = b.ew
           WHERE a.status = 'suggested' AND a.origin = 'title'""", (list(DIRECTED),)).fetchall()
    if not rows:
        return 0
    info = _work_info(conn, {x for r in rows for x in (r["ew"], r["lw"])})
    drop = set()
    for r in rows:
        if r["bstatus"] == "confirmed":
            drop.add(r["id"])
        elif r["bstatus"] == "suggested":
            mine = _direction_key(info, r["ew"], r["lw"], r["score"], r["id"])
            other = _direction_key(info, r["lw"], r["ew"], r["bscore"], r["bid"])
            if r["borigin"] != "title" or other > mine:   # kaynak önerisi ya da öbür yön üstün: bu silinir
                drop.add(r["id"])
    # en üstün yön hiçbir karşılaştırmayı kaybetmez: her eser çiftinde en az bir öneri kalır
    if drop:
        conn.execute("DELETE FROM relations WHERE id = ANY(%s) AND status = 'suggested'", (sorted(drop),))
    return len(drop)


def _n(x: int) -> str:
    """Aşama metinlerinde binlik ayırıcı (arayüzle aynı: 1.234.567)."""
    return f"{x:,}".replace(",", ".")
