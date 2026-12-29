"""Atıf ağları: bir makaleden başlayıp kaynakçasındaki (geriye) ve ona atıf yapan (ileriye)
makalelere doğru ağ kurma.

Yöntem, sistematik derlemelerdeki "atıf taraması" (citation searching / snowballing) ile
uyumludur: her genişletme adımı (hangi makaleden, hangi yönde, ne zaman, kaç makale
bulundu, kaçı yeni, kaçı zaten veritabanındaydı) citation_steps tablosuna yazılır. Bu,
PRISMA 2020 akış şemasındaki "atıf taramasıyla belirlenen kayıtlar" kutusu ve PRISMA-S
"citation searching" maddesi için gereken bilgidir. Ağdaki makaleler isteğe bağlı olarak
veritabanına eklenir; eklenenler ayrı bir aramada ("Atıf ağı #…") toplanır.

Veri OpenAlex'ten alınır (yalnızca filtreli istekler: 0,0001 $ / istek):
- geriye: düğümün referenced_works listesi, ardından filter=ids.openalex:W1|W2… (50'şer)
- ileriye: filter=cites:W… (cursor ile tüm sayfalar)

4.4.23: DOI'si olan düğümde OpenCitations Index de sorulur (ücretsiz, açık; OpenAlex bütçesini harcamaz):
/index/v2/references/doi:… (geriye) ve /index/v2/citations/doi:… (ileriye), tek istekte bütün bağlar. Satırların
"citing" / "cited" alanı "omid:… doi:… pmid:… openalex:W…" biçiminde (Aralık 2026'da canlı denendi). Karşı uçta
OpenAlex kimliği varsa o, yoksa DOI ile OpenAlex'te aranır (filter=doi:a|b…); OpenAlex'te de olmayanlar
"doi:…" düğümü olur, bilgileri OpenCitations Meta'dan (source = 'opencitations'). Bağın hangi kaynaktan geldiği
citation_edges.oa / .oc, adımın OpenCitations sayıları citation_steps.oc_found / oc_only'de; OpenCitations
hatası adımı durdurmaz (oc_error). "doi:…" düğümleri yalnızca OpenCitations'la genişletilir.
"""

from __future__ import annotations

import time
import urllib.parse

import catalog
import pubtypes
from common import Progress, RateLimiter, SourceError, http_get_json
from psycopg.types.json import Jsonb
from sources import SOURCES
from sources.openalex import SELECT_FIELDS, _short
from sources.opencitations import split_ids
from version import __version__

BATCH = 50
NODE_FIELDS = ",".join(SELECT_FIELDS + ["referenced_works_count"])
DIRECTIONS = ("backward", "forward")
OC_INDEX = "https://api.opencitations.net/index/v2/"

# Tablolar: db.SCHEMA (citation_networks, citation_nodes, citation_edges, citation_steps)


class Cancelled(Exception):
    pass


class _Progress(Progress):
    """OpenAlex istek yardımcısı için ilerleme: bekleme mesajları aşamaya yazılır, bekleme iptal noktasıdır."""

    def __init__(self, report, cancelled):
        self.report, self.cancelled, self.stage, self.done, self.total = report, cancelled, "", 0, 0

    def set(self, stage, done=None, total=None):
        self.stage = stage
        if done is not None:
            self.done = done
        if total is not None:
            self.total = total
        self.report(self.stage, self.done, self.total)

    def status(self, text):
        if text:
            self.report(text, self.done, self.total)

    def sleep(self, seconds):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            if self.cancelled():
                raise Cancelled()
            time.sleep(min(0.5, end - time.monotonic()))


def _requester(settings, progress):
    return SOURCES["openalex"]._requester(None, settings, progress)


def _node_row(item: dict) -> dict:
    m = SOURCES["openalex"].summarize(item)
    return {"node": _short(item.get("id"), "openalex.org/"), "doi": (m.get("doi") or "").lower() or None,
            "title": m.get("title"), "year": m.get("year"),
            "authors": "; ".join(m.get("authors") or [])[:1000] or None, "container": m.get("container"),
            "type_label": pubtypes.normalize(m.get("type_label")), "cited_by": m.get("cited_by"),
            "ref_count": item.get("referenced_works_count")}


def _fetch_works(request, ids: list[str], progress: _Progress, label: str) -> list[dict]:
    out = []
    for i in range(0, len(ids), BATCH):
        if progress.cancelled():
            raise Cancelled()
        batch = ids[i:i + BATCH]
        data, _ = request({"filter": "ids.openalex:" + "|".join(batch), "per_page": len(batch), "select": NODE_FIELDS})
        out += data.get("results") or []
        progress.set(label, min(i + BATCH, len(ids)), len(ids))
    return out


def _references(request, node: str) -> list[str]:
    data, _ = request({"filter": f"ids.openalex:{node}", "select": "id,referenced_works"})
    res = data.get("results") or []
    return [_short(u, "openalex.org/") for u in (res[0].get("referenced_works") or [])] if res else []


def _citers(request, node: str, progress: _Progress) -> list[dict]:
    out, cursor, total = [], "*", None
    while cursor:
        if progress.cancelled():
            raise Cancelled()
        data, _ = request({"filter": f"cites:{node}", "per_page": 100, "cursor": cursor, "select": NODE_FIELDS})
        total = (data.get("meta") or {}).get("count") or total
        out += data.get("results") or []
        cursor = (data.get("meta") or {}).get("next_cursor") if data.get("results") else None
        progress.set("Atıf alanlar alınıyor", len(out), total or len(out))
    return out


def _oc_links(oc_settings: dict, doi: str, direction: str, progress: _Progress) -> list[dict]:
    """OpenCitations Index'te DOI'nin kaynakçası (backward) ya da atıf alanları (forward): karşı ucun
    {"openalex": W… | None, "doi": … | None} listesi (tekil)."""
    headers = {"User-Agent": f"Kasghar/{__version__} (Python urllib)", "Accept": "application/json"}
    if oc_settings.get("access_token"):
        headers["authorization"] = oc_settings["access_token"]
    kind, side = ("references", "cited") if direction == "backward" else ("citations", "citing")
    progress.set("OpenCitations Index soruluyor", 0, 0)
    rows = _oc_get(OC_INDEX + f"{kind}/doi:" + urllib.parse.quote(doi, safe="/:()"), headers, progress) or []
    out, seen = [], set()
    for r in rows:
        ids = split_ids(r.get(side) or "")
        w, d = ids.get("openalex"), (ids.get("doi") or "").lower() or None
        key = w or d
        if key and key not in seen and d != doi.lower():
            seen.add(key)
            out.append({"openalex": w, "doi": d})
    return out


def _oc_get(url: str, headers: dict, progress: _Progress):
    return http_get_json(url, headers, RateLimiter("opencitations-index", default_interval=0.34, use_headers=False),
                         progress, "OpenCitations")


def _oc_meta(oc_settings: dict, dois: list[str], progress: _Progress) -> dict[str, dict]:
    """OpenCitations Meta'dan DOI başına kayıt (bulunamayanlar yok)."""
    if not dois:
        return {}
    progress.set("Bilgiler OpenCitations Meta'dan alınıyor", 0, len(dois))
    out = {}
    for item in SOURCES["opencitations"].lookup([f"doi:{d}" for d in dois], oc_settings, progress):
        d = (split_ids(item.get("id")).get("doi") or "").lower()
        if d:
            out.setdefault(d, item)
    return out


def _fetch_by_doi(request, dois: list[str], progress: _Progress) -> list[dict]:
    out = []
    for i in range(0, len(dois), BATCH):
        if progress.cancelled():
            raise Cancelled()
        batch = dois[i:i + BATCH]
        data, _ = request({"filter": "doi:" + "|".join(batch), "per_page": len(batch), "select": NODE_FIELDS})
        out += data.get("results") or []
        progress.set("OpenCitations'taki makaleler OpenAlex'te aranıyor", min(i + BATCH, len(dois)), len(dois))
    return out


def _oa_doi(item: dict) -> str | None:
    return (_short(item.get("doi"), "doi.org/") or "").lower() or None


def _resolve_root(db, record_id: int, request) -> tuple[dict | None, dict]:
    """Kaydın OpenAlex karşılığı (eserin OpenAlex kaydı, yoksa DOI / PMID ile arama) ve eserin kimlikleri."""
    with db.connect() as conn:
        rec = conn.execute("SELECT work_id FROM records WHERE id = %s", (record_id,)).fetchone()
        if not rec:
            return None, {}
        ids = {r["kind"]: r["value"] for r in conn.execute(
            """SELECT ri.kind, ri.value FROM record_identifiers ri JOIN records x ON x.id = ri.record_id
               WHERE x.work_id = %s""", (rec["work_id"],))}
        oa = conn.execute("SELECT source_id FROM records WHERE work_id = %s AND source = 'openalex' LIMIT 1",
                          (rec["work_id"],)).fetchone()
    for flt in ([f"ids.openalex:{oa['source_id']}"] if oa else []) + \
               ([f"doi:{ids['doi']}"] if ids.get("doi") else []) + \
               ([f"ids.pmid:{ids['pmid']}"] if ids.get("pmid") else []):
        data, _ = request({"filter": flt, "per_page": 1, "select": NODE_FIELDS})
        if data.get("results"):
            return data["results"][0], ids
    return None, ids


def _store(conn, network_id: int, items: list[dict], depth: int) -> set[str]:
    """Düğümleri ekler (varsa derinliği küçültür ve bilgilerini tazeler); yeni eklenenleri döndürür."""
    new = set()
    for item in items:
        row = _node_row(item)
        if not row["node"]:
            continue
        r = conn.execute(
            """INSERT INTO citation_nodes (network_id, node, doi, title, year, authors, container, type_label,
                                           cited_by, ref_count, depth, raw)
               VALUES (%(n)s, %(node)s, %(doi)s, %(title)s, %(year)s, %(authors)s, %(container)s, %(type_label)s,
                       %(cited_by)s, %(ref_count)s, %(depth)s, %(raw)s)
               ON CONFLICT (network_id, node) DO UPDATE SET
                   depth = LEAST(citation_nodes.depth, EXCLUDED.depth),
                   cited_by = EXCLUDED.cited_by, ref_count = EXCLUDED.ref_count, raw = EXCLUDED.raw
               RETURNING (xmax = 0) AS inserted""",
            {**row, "n": network_id, "depth": depth, "raw": Jsonb(item)}).fetchone()
        if r["inserted"]:
            new.add(row["node"])
    return new


def _oc_row(doi: str, item: dict | None) -> dict:
    m = SOURCES["opencitations"].summarize(item) if item else {}
    return {"node": f"doi:{doi}", "doi": doi, "title": m.get("title"), "year": m.get("year"),
            "authors": "; ".join(m.get("authors") or [])[:1000] or None, "container": m.get("container"),
            "type_label": pubtypes.normalize(m.get("type_label")) if item else None, "cited_by": None,
            "ref_count": None}


def _store_oc(conn, network_id: int, nodes: dict[str, dict | None], depth: int) -> set[str]:
    """Yalnızca OpenCitations'ta bulunan düğümler ("doi:…"; raw: OpenCitations Meta kaydı, bulunamadıysa boş)."""
    new = set()
    for doi, item in nodes.items():
        row = _oc_row(doi, item)
        r = conn.execute(
            """INSERT INTO citation_nodes (network_id, node, doi, title, year, authors, container, type_label,
                                           depth, raw, source)
               VALUES (%(n)s, %(node)s, %(doi)s, %(title)s, %(year)s, %(authors)s, %(container)s, %(type_label)s,
                       %(depth)s, %(raw)s, 'opencitations')
               ON CONFLICT (network_id, node) DO UPDATE SET
                   depth = LEAST(citation_nodes.depth, EXCLUDED.depth),
                   title = COALESCE(EXCLUDED.title, citation_nodes.title),
                   raw = COALESCE(EXCLUDED.raw, citation_nodes.raw)
               RETURNING (xmax = 0) AS inserted""",
            {**row, "n": network_id, "depth": depth, "raw": Jsonb(item) if item else None}).fetchone()
        if r["inserted"]:
            new.add(row["node"])
    return new


def _in_db(conn, nodes: list[str], dois: list[str]) -> int:
    return conn.execute(
        """SELECT count(*) AS n FROM unnest(%s::text[], %s::text[]) AS x(node, doi)
           WHERE EXISTS (SELECT 1 FROM records WHERE source = 'openalex' AND source_id = x.node)
              OR (x.doi IS NOT NULL AND EXISTS (SELECT 1 FROM record_identifiers
                                                WHERE kind = 'doi' AND value = x.doi))""",
        (nodes, dois)).fetchone()["n"]


def expand(db, network_id: int, node: str, direction: str, settings: dict, report, cancelled,
           oc_settings: dict | None = None) -> dict:
    """Bir düğümün kaynakçasını (backward) ya da atıf alanlarını (forward) ağa ekler: OpenAlex ve DOI'si varsa
    OpenCitations Index (oc_settings None ise OpenCitations sorulmaz)."""
    progress = _Progress(report, cancelled)
    request = _requester(settings, progress)
    with db.connect() as conn:
        seed = conn.execute("SELECT depth, doi FROM citation_nodes WHERE network_id = %s AND node = %s",
                            (network_id, node)).fetchone()
    if not seed:
        raise ValueError("Düğüm ağda yok.")
    doi = seed["doi"] or (node[4:] if node.startswith("doi:") else None)
    oa_items, extra, links, oc_nodes, known = [], [], [], {}, set()
    status, error, oc_error, oc_asked = "done", None, None, False
    try:
        if node.startswith("W"):
            if direction == "backward":
                progress.set("Kaynakça alınıyor", 0, 0)
                refs = _references(request, node)
                oa_items = _fetch_works(request, refs, progress, "Kaynakçadaki makaleler alınıyor") if refs else []
            else:
                oa_items = _citers(request, node, progress)
        if doi and oc_settings is not None:
            try:
                links = _oc_links(oc_settings, doi, direction, progress)
                oc_asked = True
            except SourceError as e:
                oc_error = str(e)
        if links:
            have_w = {_short(i.get("id"), "openalex.org/") for i in oa_items}
            have_doi = {_oa_doi(i) for i in oa_items} - {None}
            want_w = [x["openalex"] for x in links if x["openalex"] and x["openalex"] not in have_w]
            with db.connect() as conn:   # ağda zaten olanlar yeniden istenmez
                known = {r["node"] for r in conn.execute(
                    "SELECT node FROM citation_nodes WHERE network_id = %s AND node = ANY(%s)", (network_id, want_w))}
            want_w = [w for w in want_w if w not in known]
            extra = _fetch_works(request, want_w, progress, "OpenCitations'taki makaleler OpenAlex'ten alınıyor") if want_w else []
            got_w = have_w | known | {_short(i.get("id"), "openalex.org/") for i in extra}
            got_doi = have_doi | {_oa_doi(i) for i in extra}
            want_doi = sorted({x["doi"] for x in links if x["doi"] and x["doi"] not in got_doi
                               and not (x["openalex"] and x["openalex"] in got_w)})
            more = _fetch_by_doi(request, want_doi, progress) if want_doi else []
            extra += more
            got_doi |= {_oa_doi(i) for i in more}
            rest = [d for d in want_doi if d not in got_doi]
            try:
                meta = _oc_meta(oc_settings, rest, progress)
            except SourceError as e:
                meta, oc_error = {}, str(e)
            oc_nodes = {d: meta.get(d) for d in rest}
    except Cancelled:
        status = "cancelled"
    except SourceError as e:
        status, error = "error", str(e)
    items = oa_items + extra
    w_of = {_oa_doi(i): _short(i.get("id"), "openalex.org/") for i in items if _oa_doi(i)}
    oa_ids = {_short(i.get("id"), "openalex.org/") for i in oa_items} - {None, node}
    oc_ids = set()
    all_w = {_short(i.get("id"), "openalex.org/") for i in items} | known
    for x in links:
        nid = x["openalex"] if x["openalex"] in all_w else w_of.get(x["doi"]) or (
            f"doi:{x['doi']}" if x["doi"] in oc_nodes else None)
        if nid and nid != node:
            oc_ids.add(nid)
    found = oa_ids | oc_ids
    new, in_db = set(), 0
    with db.connect() as conn:
        if found:
            new = _store(conn, network_id, items, seed["depth"] + 1) | \
                _store_oc(conn, network_id, oc_nodes, seed["depth"] + 1)
            rows = [((node, x) if direction == "backward" else (x, node)) + (x in oa_ids, x in oc_ids) for x in found]
            with conn.cursor() as cur:
                cur.executemany("""INSERT INTO citation_edges (network_id, citing, cited, oa, oc) VALUES (%s, %s, %s, %s, %s)
                                   ON CONFLICT (network_id, citing, cited) DO UPDATE SET
                                       oa = citation_edges.oa OR EXCLUDED.oa, oc = citation_edges.oc OR EXCLUDED.oc""",
                                [(network_id, a, b, oa, oc) for a, b, oa, oc in rows])
            doi_of = {w: d for d, w in w_of.items()}
            nodes = sorted(found)
            in_db = _in_db(conn, nodes, [n[4:] if n.startswith("doi:") else doi_of.get(n) for n in nodes])
        if status == "done":
            conn.execute(f"UPDATE citation_nodes SET expanded_{direction} = now() WHERE network_id = %s AND node = %s",
                         (network_id, node))
        conn.execute("""INSERT INTO citation_steps (network_id, node, direction, depth, found, new_nodes, in_db, status, error,
                                                    oc_found, oc_only, oc_error)
                        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)""",
                     (network_id, node, direction, seed["depth"], len(found), len(new), in_db, status, error,
                      len(oc_ids) if oc_asked else None, len(oc_ids - oa_ids) if oc_asked else None, oc_error))
        conn.execute("UPDATE citation_networks SET updated_at = now() WHERE id = %s", (network_id,))
        conn.commit()
    if status == "error":
        raise SourceError(error)
    word = "kaynakçasından" if direction == "backward" else "atıf alanlarından"
    oc_note = (f" OpenCitations: {len(oc_ids)} makale, {len(oc_ids - oa_ids)} tanesi yalnızca orada." if oc_asked
               else f" OpenCitations'a ulaşılamadı: {oc_error}" if oc_error else "")
    return {"network_id": network_id, "node": node, "direction": direction, "found": len(found),
            "new": len(new), "in_db": in_db, "cancelled": status == "cancelled",
            "oc_found": len(oc_ids) if oc_asked else None, "oc_only": len(oc_ids - oa_ids) if oc_asked else None,
            "summary": f"{len(found)} makale bulundu ({word}), {len(new)} yeni, {in_db} zaten veritabanında." + oc_note}


def create(db, record_id: int, direction: str, settings: dict, report, cancelled,
           oc_settings: dict | None = None) -> dict:
    """Kayıttan ağ kurar: merkez düğüm + seçilen yön(ler)de ilk adım. OpenAlex'te bulunamayan DOI'li makale
    OpenCitations'la kurulur ("doi:…" düğümü)."""
    progress = _Progress(report, cancelled)
    request = _requester(settings, progress)
    progress.set("Makale OpenAlex'te aranıyor")
    root, ids = _resolve_root(db, record_id, request)
    doi = (ids.get("doi") or "").lower() or None
    oc_root = None
    if not root:
        if not doi or oc_settings is None:
            raise SourceError("Bu makale OpenAlex'te bulunamadı (DOI / PMID ile eşleşmedi); atıf ağı kurulamıyor.")
        oc_root = _oc_meta(oc_settings, [doi], progress).get(doi)
        if not oc_root:
            raise SourceError("Bu makale OpenAlex'te ve OpenCitations'ta bulunamadı; atıf ağı kurulamıyor.")
    row = _node_row(root) if root else _oc_row(doi, oc_root)
    with db.connect() as conn:
        nid = conn.execute(
            """INSERT INTO citation_networks (title, root_node, root_record_id, direction)
               VALUES (%s, %s, %s, %s) RETURNING id""",
            (row["title"] or row["node"], row["node"], record_id, direction)).fetchone()["id"]
        if root:
            _store(conn, nid, [root], 0)
        else:
            _store_oc(conn, nid, {doi: oc_root}, 0)
        conn.commit()
    results = []
    for d in (DIRECTIONS if direction == "both" else (direction,)):
        if cancelled():
            break
        results.append(expand(db, nid, row["node"], d, settings, report, cancelled, oc_settings))
    found = sum(r["found"] for r in results)
    return {"network_id": nid, "found": found, "cancelled": any(r["cancelled"] for r in results),
            "summary": f"Atıf ağı kuruldu: {found} makale."}


def list_networks(db) -> list[dict]:
    with db.connect() as conn:
        return conn.execute(
            """SELECT n.id, n.title, n.root_node, n.root_record_id, n.direction, n.search_id, n.created_at, n.updated_at,
                      (SELECT count(*) FROM citation_nodes c WHERE c.network_id = n.id) AS nodes,
                      (SELECT count(*) FROM citation_steps s WHERE s.network_id = n.id) AS steps
               FROM citation_networks n ORDER BY n.updated_at DESC""").fetchall()


def get_network(db, network_id: int) -> dict | None:
    """Ağ, düğümler (veritabanındaki karşılıklarıyla), bağlar ve prosedür kaydı."""
    with db.connect() as conn:
        net = conn.execute("SELECT * FROM citation_networks WHERE id = %s", (network_id,)).fetchone()
        if not net:
            return None
        nodes = conn.execute(
            """SELECT c.node, c.doi, c.title, c.year, c.authors, c.container, c.type_label, c.cited_by, c.ref_count,
                      c.depth, c.expanded_backward, c.expanded_forward, c.decision, c.source,
                      COALESCE((SELECT min(id) FROM records WHERE source = 'openalex' AND source_id = c.node),
                               (SELECT min(ri.record_id) FROM record_identifiers ri
                                 WHERE c.doi IS NOT NULL AND ri.kind = 'doi' AND ri.value = c.doi)) AS record_id
               FROM citation_nodes c WHERE c.network_id = %s ORDER BY c.depth, c.cited_by DESC NULLS LAST""",
            (network_id,)).fetchall()
        edges = conn.execute("SELECT citing, cited, oa, oc FROM citation_edges WHERE network_id = %s",
                             (network_id,)).fetchall()
        steps = conn.execute("SELECT * FROM citation_steps WHERE network_id = %s ORDER BY at",
                             (network_id,)).fetchall()
    return {"network": net, "nodes": nodes, "edges": [[e["citing"], e["cited"], "oc" if e["oc"] and not e["oa"] else None] for e in edges], "steps": steps}


def set_decision(db, network_id: int, nodes: list[str], decision: str | None) -> int:
    with db.connect() as conn:
        return conn.execute("UPDATE citation_nodes SET decision = %s WHERE network_id = %s AND node = ANY(%s)",
                            (decision, network_id, nodes)).rowcount


def delete_network(db, network_id: int) -> bool:
    """Ağı siler; satırları çöp kutusuna alınır (30 gün geri yüklenebilir)."""
    import trash
    with db.connect() as conn:
        net = conn.execute("SELECT title FROM citation_networks WHERE id = %s", (network_id,)).fetchone()
        if not net:
            return False
        tid = trash.open_entry(conn, "network", f"Atıf ağı #{network_id}: {net['title']}")
        trash.capture(conn, tid, "citation_networks", "t.id = %s", (network_id,))
        n = 0
        for table in ("citation_nodes", "citation_edges", "citation_steps"):
            n += trash.capture(conn, tid, table, "t.network_id = %s", (network_id,))
        trash.finish_entry(conn, tid, {"networks": 1, "rows": n}, [])
        conn.execute("DELETE FROM citation_networks WHERE id = %s", (network_id,))
        return True


def import_nodes(db, network_id: int, nodes: list[str], report, cancelled) -> dict:
    """Seçilen düğümleri veritabanına ekler (OpenAlex kaydı, yalnızca OpenCitations'ta bulunanlar OpenCitations
    kaydı olarak; bilgisi bulunamayanlar eklenmez); eklenenler ağın aramasında
    ("Atıf ağı #…") toplanır ve aynı DOI'li mevcut kayıtların eserine bağlanır."""
    with db.connect() as conn:
        net = conn.execute("SELECT id, title, search_id FROM citation_networks WHERE id = %s",
                           (network_id,)).fetchone()
        rows = conn.execute("SELECT node, raw, source FROM citation_nodes WHERE network_id = %s AND node = ANY(%s) AND raw IS NOT NULL",
                            (network_id, nodes)).fetchall()
        sid = net["search_id"]
        if not sid or not conn.execute("SELECT 1 FROM searches WHERE id = %s", (sid,)).fetchone():
            sid = db.create_search(conn, "openalex", f"Atıf ağı #{network_id}: {net['title'][:120]}", None, None, None,
                                   {"citation_network": network_id})
            conn.execute("UPDATE citation_networks SET search_id = %s WHERE id = %s", (sid, network_id))
            conn.commit()
        new = saved = 0
        used: set = set()
        for i, r in enumerate(rows, 1):
            if cancelled():
                break
            src = r["source"] or "openalex"   # "opencitations": yalnızca OpenCitations'ta bulunan (4.4.23)
            meta, bibtex, identifiers, keys = catalog.derive(src, r["raw"], used)
            sid_item = r["node"] if src == "openalex" else SOURCES[src].item_id(r["raw"])
            new += db.save_record(conn, sid, src, sid_item, r["raw"], meta, bibtex, identifiers, keys)
            saved += 1
            if i % 50 == 0:
                conn.commit()
            report("Kayıtlar veritabanına ekleniyor", i, len(rows))
        total = conn.execute("SELECT count(*) AS n FROM search_records WHERE search_id = %s", (sid,)).fetchone()["n"]
        db.finish_search(conn, sid, "done", total, total, new, complete=True)
    db.reconcile_works()
    return {"search_id": sid, "saved": saved, "new": new, "cancelled": saved < len(rows),
            "summary": f"{saved} makale veritabanına eklendi ({new} yeni)."}
