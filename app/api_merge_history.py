"""g. birleştirmenin geri alma geçmişi (4.4.17). Birleştirme her tamamlanışında sürüm olarak saklanır
(research_merge_versions: roller, yani f. adımının kümeleri ve rolleri, sayılar ve araştırmanın eserleri). Eski bir
sürüme dönmek f. kümelerini, g. rollerini ve araştırmanın eserlerini o sürümdeki hâline getirir (kayıtlar Kütüphane'de
silinmişse atlanır). Araştırmadan eser çıkıyorsa g.'den sonraki tamamlanmış adımlar güncellenmeli olur; yalnızca eser
ekleniyorsa sonraki adımlar geçerli kalır ve yeni eserler "Yeni eserleri işle" ile geçer (4.3.4 artımlı işleme).
Kararlar silinmez: dönülen sürümde yeniden araştırmaya giren eserin önceki kararları yeniden geçerli olur.
"""

from __future__ import annotations

from fastapi import APIRouter, HTTPException
from psycopg.types.json import Jsonb
from pydantic import BaseModel

import research
from api_research import _apply_rw, _detail, _event, _load, _research_busy, prisma_snapshot
from core import _db_call, log_event
from db import db

router = APIRouter()

KEEP = 10   # saklanan en çok sürüm (en eskiler silinir; büyük araştırmada sürüm başına ~8 bayt × eser)

# eser kümesinin sırasız imzası (sayı, toplam, karma toplamı): diziyi Python'a taşımadan karşılaştırmak için
SIG = "count(*)::text || ':' || COALESCE(sum({c}), 0)::text || ':' || COALESCE(sum(hashint8({c})::bigint), 0)::text"


def _sources(roles: dict) -> list[dict]:
    """Rollerin anahtarlarından (research.source_key) f. adımının kaynak listesi."""
    out = []
    for key in roles:
        kind, _, ref = str(key).partition(":")
        if kind in research.SOURCE_KINDS and ref:
            out.append({"kind": kind, "id": ref if kind == "tag" else int(ref)})
    return out


def _cur_sig(conn, pid: int) -> str:
    return conn.execute(f"SELECT {SIG.format(c='record_id')} AS s FROM research_records WHERE project_id = %s",
                        (pid,)).fetchone()["s"]


def _last(conn, pid: int):
    return conn.execute("""SELECT version, roles, sig FROM research_merge_versions WHERE project_id = %s
                           ORDER BY version DESC LIMIT 1""", (pid,)).fetchone()


def _insert(conn, pid: int, roles: dict, counts, action: str, restored_from=None, at=None) -> int | None:
    """Araştırmanın güncel eserleri (research_records) yeni sürüm olarak; dizi veritabanında kurulur."""
    last = _last(conn, pid)
    v = (last["version"] + 1) if last else 1
    n = conn.execute(f"""INSERT INTO research_merge_versions (project_id, version, created_at, action, restored_from,
                                                              roles, counts, works, record_ids, sig)
                         SELECT %s, %s, COALESCE(%s, now()), %s, %s, %s, %s, count(*),
                                COALESCE(array_agg(record_id ORDER BY record_id), '{{}}'), {SIG.format(c='record_id')}
                         FROM research_records WHERE project_id = %s HAVING count(*) > 0""",
                     (pid, v, at, action, restored_from, Jsonb(roles), Jsonb(counts) if counts is not None else None,
                      pid)).rowcount
    if not n:
        return None
    conn.execute("""DELETE FROM research_merge_versions WHERE project_id = %s AND version <= %s""", (pid, v - KEEP))
    return v


def seed(conn, pid: int, rows: dict) -> None:
    """Sürüm geçmişi olmayan (4.4.17'den önce birleştirilmiş) araştırmada son birleştirme, yenisi yazılmadan önce ilk
    sürüm olarak saklanır."""
    g = rows.get("merge") or {}
    if g.get("state") not in ("done", "stale") or _last(conn, pid):
        return
    d = g.get("data") or {}
    _insert(conn, pid, d.get("roles") or {}, d.get("counts"), "initial", at=g.get("completed_at"))


def record(conn, pid: int, roles: dict, counts, action: str = "merge", restored_from=None) -> int | None:
    """Tamamlanan birleştirmenin sürümü (sonuç ve roller son sürümle aynıysa yeni sürüm açılmaz)."""
    last = _last(conn, pid)
    if last and action == "merge" and last["roles"] == roles and last["sig"] == _cur_sig(conn, pid):
        return None
    return _insert(conn, pid, roles, counts, action, restored_from)


@router.get("/api/research/{pid}/merge/versions")
def versions(pid: int):
    """Birleştirme sürümleri (yeniden eskiye); güncel = araştırmanın eserleri ve rolleri bu sürümle aynı."""
    def run():
        with db.connect() as conn:
            _, rows = _load(conn, pid)
            cur = _cur_sig(conn, pid)
            roles = ((rows.get("merge") or {}).get("data") or {}).get("roles") or {}
            out = []
            for r in conn.execute("""SELECT version, created_at, action, restored_from, roles, counts, works,
                                            sig = %s AS same
                                     FROM research_merge_versions WHERE project_id = %s ORDER BY version DESC""",
                                  (cur, pid)):
                out.append({"version": r["version"], "at": r["created_at"], "action": r["action"],
                            "restored_from": r["restored_from"], "roles": r["roles"], "works": r["works"],
                            "counts": r["counts"], "current": bool(r["same"]) and r["roles"] == roles})
            return {"items": out, "works": int(cur.split(":")[0])}
    return _db_call(run)


def _preview(conn, pid: int, v: int) -> dict:
    row = conn.execute("SELECT version, roles, counts FROM research_merge_versions WHERE project_id = %s AND version = %s",
                       (pid, v)).fetchone()
    if not row:
        raise HTTPException(404, "Birleştirme sürümü bulunamadı.")
    d = conn.execute("""WITH ver AS MATERIALIZED (SELECT DISTINCT unnest(record_ids) AS rid FROM research_merge_versions
                                                  WHERE project_id = %s AND version = %s),
                             cur AS (SELECT record_id AS rid FROM research_records WHERE project_id = %s)
                        SELECT (SELECT count(*) FROM ver JOIN records x ON x.id = ver.rid
                                WHERE NOT EXISTS (SELECT 1 FROM cur WHERE cur.rid = ver.rid)) AS added,
                               (SELECT count(*) FROM cur WHERE NOT EXISTS (SELECT 1 FROM ver WHERE ver.rid = cur.rid)) AS removed,
                               (SELECT count(*) FROM ver WHERE NOT EXISTS (SELECT 1 FROM records x WHERE x.id = ver.rid)) AS missing""",
                     (pid, v, pid)).fetchone()
    return {"row": row, "added": d["added"], "removed": d["removed"], "missing": d["missing"]}


def _stale_after(rows: dict) -> list[str]:
    after = research.STEP_KEYS[research.STEP_KEYS.index("merge") + 1:]
    return [k for k in after if (rows.get(k) or {}).get("state") == "done"]


@router.get("/api/research/{pid}/merge/versions/{v}")
def version_preview(pid: int, v: int):
    """Sürüme dönülürse: araştırmaya girecek / çıkacak eser, Kütüphane'de artık olmayan kayıt, güncellenmeli olacak adımlar."""
    def run():
        with db.connect() as conn:
            _, rows = _load(conn, pid)
            pv = _preview(conn, pid, v)
        return {"version": v, "added": pv["added"], "removed": pv["removed"], "missing": pv["missing"],
                "stale": _stale_after(rows) if pv["removed"] else [], "sources": _sources(pv["row"]["roles"])}
    return _db_call(run)


class RestoreIn(BaseModel):
    confirm: int   # önizlemedeki çıkacak eser sayısı (arada değiştiyse 409)


@router.post("/api/research/{pid}/merge/versions/{v}/restore")
def restore(pid: int, v: int, body: RestoreIn):
    busy = _research_busy(pid)
    if busy:
        raise HTTPException(409, f"Araştırmanın süren bir işi var ({busy}); bitince ya da durdurulunca geri alın.")

    def run():
        with db.connect() as conn:
            conn.execute("SELECT 1 FROM research_projects WHERE id = %s FOR UPDATE", (pid,))
            p, rows = _load(conn, pid)
            if (rows.get("merge") or {}).get("state") not in ("done", "stale"):
                raise HTTPException(409, "Birleştirme adımı tamamlanmamış.")
            pv = _preview(conn, pid, v)
            if pv["removed"] != body.confirm:
                raise HTTPException(409, "Araştırmanın eserleri değişti; önizlemeyi yenileyin.")
            row = pv["row"]
            db.apply_tuning(conn)
            conn.execute("CREATE TEMP TABLE IF NOT EXISTS _rw (rid BIGINT PRIMARY KEY) ON COMMIT DROP")
            conn.execute("DELETE FROM _rw")
            conn.execute("""INSERT INTO _rw (rid) SELECT DISTINCT u FROM research_merge_versions m, unnest(m.record_ids) u
                            WHERE m.project_id = %s AND m.version = %s
                            AND EXISTS (SELECT 1 FROM records x WHERE x.id = u)""", (pid, v))
            written = _apply_rw(conn, pid)
            roles = row["roles"] or {}
            f = dict((rows.get("search") or {}).get("data") or {})
            f["sources"] = _sources(roles)
            conn.execute("""UPDATE research_steps SET data = %s, updated_at = now() WHERE project_id = %s AND step = 'search'""",
                         (Jsonb(f), pid))
            g = {"roles": roles, "counts": row["counts"] or {}, "restored_from": v,
                 "prisma_snapshot": prisma_snapshot(conn, pid)}
            conn.execute("""UPDATE research_steps SET state = 'done', data = %s, updated_at = now(), completed_at = now()
                            WHERE project_id = %s AND step = 'merge'""", (Jsonb(g), pid))
            stale = _stale_after(rows) if written["removed"] else []
            if stale:
                conn.execute("UPDATE research_steps SET state = 'stale', updated_at = now() "
                             "WHERE project_id = %s AND step = ANY(%s)", (pid, stale))
            new_v = record(conn, pid, roles, row["counts"], "restore", v)
            res = {"version": v, "new_version": new_v, **written, "missing": pv["missing"], "stale": stale}
            _event(conn, pid, "merge", "merge_restore", res)
            if stale:
                _event(conn, pid, "merge", "stale", {"steps": stale})
            conn.execute("UPDATE research_projects SET updated_at = now() WHERE id = %s", (pid,))
            return p, res
    p, res = _db_call(run)
    log_event("events", "research_merge_restore",
              f"Araştırma birleştirmesi {v}. sürüme döndü: {p['name']} (+{res['added']} / −{res['removed']} eser)",
              {"id": pid, **res})
    return {**_db_call(_detail, pid), "restore": res, "stale": res["stale"]}
