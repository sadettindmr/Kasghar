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
"""

from __future__ import annotations

import time

import catalog
import pubtypes
from common import Progress, SourceError
from psycopg.types.json import Jsonb
from sources import SOURCES
from sources.openalex import SELECT_FIELDS, _short

BATCH = 50
NODE_FIELDS = ",".join(SELECT_FIELDS + ["referenced_works_count"])
DIRECTIONS = ("backward", "forward")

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


def _resolve_root(db, record_id: int, request) -> dict | None:
    """Kaydın OpenAlex karşılığı: eserin OpenAlex kaydı, yoksa DOI / PMID ile arama."""
    with db.connect() as conn:
        rec = conn.execute("SELECT work_id FROM records WHERE id = %s", (record_id,)).fetchone()
        if not rec:
            return None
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
            return data["results"][0]
    return None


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


def _in_db(conn, nodes: list[str], dois: list[str]) -> int:
    return conn.execute(
        """SELECT count(*) AS n FROM unnest(%s::text[], %s::text[]) AS x(node, doi)
           WHERE EXISTS (SELECT 1 FROM records WHERE source = 'openalex' AND source_id = x.node)
              OR (x.doi IS NOT NULL AND EXISTS (SELECT 1 FROM record_identifiers
                                                WHERE kind = 'doi' AND value = x.doi))""",
        (nodes, dois)).fetchone()["n"]


def expand(db, network_id: int, node: str, direction: str, settings: dict, report, cancelled) -> dict:
    """Bir düğümün kaynakçasını (backward) ya da atıf alanlarını (forward) ağa ekler."""
    progress = _Progress(report, cancelled)
    request = _requester(settings, progress)
    with db.connect() as conn:
        seed = conn.execute("SELECT depth FROM citation_nodes WHERE network_id = %s AND node = %s",
                            (network_id, node)).fetchone()
    if not seed:
        raise ValueError("Düğüm ağda yok.")
    found, new, in_db, status, error = [], set(), 0, "done", None
    try:
        if direction == "backward":
            progress.set("Kaynakça alınıyor", 0, 0)
            refs = _references(request, node)
            found = _fetch_works(request, refs, progress, "Kaynakçadaki makaleler alınıyor") if refs else []
        else:
            found = _citers(request, node, progress)
    except Cancelled:
        status = "cancelled"
    except SourceError as e:
        status, error = "error", str(e)
    with db.connect() as conn:
        if found:
            new = _store(conn, network_id, found, seed["depth"] + 1)
            ids = [_short(i.get("id"), "openalex.org/") for i in found]
            pairs = [(node, x) if direction == "backward" else (x, node) for x in ids if x and x != node]
            with conn.cursor() as cur:
                cur.executemany("INSERT INTO citation_edges VALUES (%s, %s, %s) ON CONFLICT DO NOTHING",
                                [(network_id, a, b) for a, b in pairs])
            in_db = _in_db(conn, ids, [(_short(i.get("doi"), "doi.org/") or "").lower() or None for i in found])
        if status == "done":
            conn.execute(f"UPDATE citation_nodes SET expanded_{direction} = now() WHERE network_id = %s AND node = %s",
                         (network_id, node))
        conn.execute("""INSERT INTO citation_steps (network_id, node, direction, depth, found, new_nodes, in_db, status, error)
                        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)""",
                     (network_id, node, direction, seed["depth"], len(found), len(new), in_db, status, error))
        conn.execute("UPDATE citation_networks SET updated_at = now() WHERE id = %s", (network_id,))
        conn.commit()
    if status == "error":
        raise SourceError(error)
    word = "kaynakçasından" if direction == "backward" else "atıf alanlarından"
    return {"network_id": network_id, "node": node, "direction": direction, "found": len(found),
            "new": len(new), "in_db": in_db, "cancelled": status == "cancelled",
            "summary": f"{len(found)} makale bulundu ({word}), {len(new)} yeni, {in_db} zaten veritabanında."}


def create(db, record_id: int, direction: str, settings: dict, report, cancelled) -> dict:
    """Kayıttan ağ kurar: merkez düğüm + seçilen yön(ler)de ilk adım."""
    progress = _Progress(report, cancelled)
    request = _requester(settings, progress)
    progress.set("Makale OpenAlex'te aranıyor")
    root = _resolve_root(db, record_id, request)
    if not root:
        raise SourceError("Bu makale OpenAlex'te bulunamadı (DOI / PMID ile eşleşmedi); atıf ağı kurulamıyor.")
    row = _node_row(root)
    with db.connect() as conn:
        nid = conn.execute(
            """INSERT INTO citation_networks (title, root_node, root_record_id, direction)
               VALUES (%s, %s, %s, %s) RETURNING id""",
            (row["title"] or row["node"], row["node"], record_id, direction)).fetchone()["id"]
        _store(conn, nid, [root], 0)
        conn.commit()
    results = []
    for d in (DIRECTIONS if direction == "both" else (direction,)):
        if cancelled():
            break
        results.append(expand(db, nid, row["node"], d, settings, report, cancelled))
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
                      c.depth, c.expanded_backward, c.expanded_forward, c.decision,
                      COALESCE((SELECT min(id) FROM records WHERE source = 'openalex' AND source_id = c.node),
                               (SELECT min(ri.record_id) FROM record_identifiers ri
                                 WHERE c.doi IS NOT NULL AND ri.kind = 'doi' AND ri.value = c.doi)) AS record_id
               FROM citation_nodes c WHERE c.network_id = %s ORDER BY c.depth, c.cited_by DESC NULLS LAST""",
            (network_id,)).fetchall()
        edges = conn.execute("SELECT citing, cited FROM citation_edges WHERE network_id = %s",
                             (network_id,)).fetchall()
        steps = conn.execute("SELECT * FROM citation_steps WHERE network_id = %s ORDER BY at",
                             (network_id,)).fetchall()
    return {"network": net, "nodes": nodes, "edges": [[e["citing"], e["cited"]] for e in edges], "steps": steps}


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
    """Seçilen düğümleri veritabanına ekler (OpenAlex kaydı olarak); eklenenler ağın aramasında
    ("Atıf ağı #…") toplanır ve aynı DOI'li mevcut kayıtların eserine bağlanır."""
    with db.connect() as conn:
        net = conn.execute("SELECT id, title, search_id FROM citation_networks WHERE id = %s",
                           (network_id,)).fetchone()
        rows = conn.execute("SELECT node, raw FROM citation_nodes WHERE network_id = %s AND node = ANY(%s) AND raw IS NOT NULL",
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
            meta, bibtex, identifiers, keys = catalog.derive("openalex", r["raw"], used)
            new += db.save_record(conn, sid, "openalex", r["node"], r["raw"], meta, bibtex, identifiers, keys)
            saved += 1
            if i % 50 == 0:
                conn.commit()
            report("Kayıtlar veritabanına ekleniyor", i, len(rows))
        total = conn.execute("SELECT count(*) AS n FROM search_records WHERE search_id = %s", (sid,)).fetchone()["n"]
        db.finish_search(conn, sid, "done", total, total, new, complete=True)
    db.reconcile_works()
    return {"search_id": sid, "saved": saved, "new": new, "cancelled": saved < len(rows),
            "summary": f"{saved} makale veritabanına eklendi ({new} yeni)."}
