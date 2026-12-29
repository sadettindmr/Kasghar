"""Artımlı işleme (4.3.4, v4 tasarımı §5 ve Faz 7): sonradan eklenen aramaların eserleri araştırmayı baştan çalıştırmadan
yalnızca geride kaldıkları hazırlık adımlarından (h–o) geçer. research_pool.step_done eserin geçtiği son adımdır
(api_research.progress_advance). Önizleme, onaylı ölçütlerin (h. ön eleme, j. anahtar kelime taraması, m. dil, n. konu
benzerliği eşiği) yeni eserlere sonucunu adım adım gösterir; kullanıcı tek onayla uygular. Kontrol noktası olan adımlarda
dışlanan yeni eserler çalışma tablosundan çıkarılır. Yapay zekâ ve kullanıcı kararı isteyen kısımlar (eşik bantları,
dili belirsiz eserler) ve otomatik kararı olmayan adımların işleri (i, k, l, o) ilgili adımda kalır.
"""

from __future__ import annotations

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

import research
from api_research import (CHAIN_ARR, _checkpoint_remove, _detail, _event, _index_status, _kw_criteria, _kw_screen,
                          _lang_stage, _load, _research_busy, _screen, progress_ensure)
from core import CHECKPOINT_TABLES, _db_call, auto_maintain, log_event
from db import db

router = APIRouter()

# otomatik kararı olmayan adımlarda yeni eserler için yapılacak iş (önizlemede not)
MANUAL_NOTE = {
    "enrich_light": "Yeni eserlerin özet ve kimlikleri i. adımında alt adımlar yeniden çalıştırılarak tamamlanabilir.",
    "dedup": "Yeni eserlerin mükerrer kayıtları ve ön baskı eşleşmeleri k. adımında alt adımlar yeniden çalıştırılarak bulunur.",
    "relations": "Yeni eserlerin düzeltme / geri çekme bildirimleri l. adımında yeniden taranabilir.",
    "edit": "Havuzun son hâli değişir: p. adımı yeni sürümü gösterir; o. adımında havuzu yeniden dondurabilirsiniz.",
}


def _behind(conn, pid: int, last: str) -> list[int]:
    """Kesintisiz tamamlanmış son adımı (last) henüz geçmemiş, havuzdaki eserler."""
    return [r["work_id"] for r in conn.execute(
        f"""SELECT work_id FROM research_pool WHERE project_id = %(pid)s AND state = 'in'
            AND COALESCE(array_position({CHAIN_ARR}, step_done), 0) < %(s)s ORDER BY work_id""",
        {"pid": pid, "chain": research.CHAIN, "s": research.chain_pos(last) + 1})]


def _works_of(conn, rids: list[int]) -> dict[int, int]:
    if not rids:
        return {}
    return {r["id"]: r["work_id"] for r in conn.execute("SELECT id, work_id FROM records WHERE id = ANY(%s)", (rids,))}


def plan(conn, pid: int) -> dict:
    """Önizleme: geride kalan eserlere tamamlanmış adımların onaylı ölçütleri sırayla uygulanırsa her adımda kaç eser
    dışlanır, kaçı kalır. writes: uygulanacak kararlar (aşama, otomatik kararlar, altın set, kontrol noktası)."""
    p, rows = _load(conn, pid)
    steps = research.view(p, rows)
    progress_ensure(conn, pid, steps)
    last = research.chain_last(steps)
    if not last:
        return {"available": False, "new": 0, "steps": [], "writes": [], "works": [], "blocked": []}
    works = _behind(conn, pid, last)
    out = {"available": True, "last": last, "new": len(works), "steps": [], "writes": [], "works": works, "blocked": []}
    if not works:
        return out
    alive = set(works)
    titles = {s[0]: (s[1], s[2]) for s in research.STEPS}
    upto = research.chain_steps(steps)
    for k in upto[:upto.index(last) + 1]:
        data = (rows.get(k) or {}).get("data") or {}
        item = {"step": k, "letter": titles[k][0], "title": titles[k][1], "before": len(alive), "excluded": 0,
                "reasons": {}, "note": None, "auto": k in research.CATCHUP_AUTO, "pending": 0}
        auto, gk = [], []
        if k == "filter":
            crit = research.screen_criteria(data.get("criteria") if isinstance(data.get("criteria"), dict) else {})
            sc = _screen(conn, pid, rows, crit, keep_gold=True, only=sorted(alive))
            auto, gk = sc["auto"], sc["gold_keep"]
        elif k == "topic_screen":
            crit = _kw_criteria(rows, data.get("criteria"))
            idx = _index_status(conn, pid, fresh=True)
            if idx.get("missing"):
                out["blocked"].append({"step": k, "message": f"Arama dizini güncel değil ({idx['missing']} eser): j. "
                                       "adımında “Dizini güncelle” ile hazırlayın, sonra yeniden önizleyin."})
            elif crit["groups"]:
                cut = (((data.get("counts") or {}).get("rank")) or {}).get("cut")
                kw = _kw_screen(conn, pid, crit, keep_gold=True, only=alive, cut=cut)
                if (kw["counts"].get("rank") or {}).get("missing"):
                    out["blocked"].append({"step": k, "message": f"Bilgisiz yeni eserlerin benzerlik sıralaması eksik "
                                           f"({kw['counts']['rank']['missing']} eser): j. adımında “Bilgisiz eserleri "
                                           "sırala” ile tamamlayın, sonra yeniden önizleyin."})
                auto, gk = kw["auto"], kw["gold_keep"]
                item["pending"] = len(kw["band"])
                if kw["band"]:
                    item["note"] = "Kısmi eşleşen yeni eserler havuzda kalır; j. adımının yapay zekâ bandında incelenebilir."
        elif k == "language":
            lg = _lang_stage(conn, pid, rows, only=alive)
            auto = lg["auto"]
            item["pending"] = lg["counts"].get("uncertain", 0)
            if item["pending"]:
                item["note"] = ("Dili kaynakta olmayan yeni eserler havuzda kalır; m. adımında dil tespiti alt adımıyla "
                                "belirlenip karar verilebilir.")
        elif k == "topic_ai":
            if data.get("skipped"):
                item["note"] = "Adım atlandı: eşikle dışlama yok."
            else:
                import api_topic_sim
                crit = research.sim_criteria(data.get("criteria") or {})
                sc = api_topic_sim.sim_screen(conn, pid, rows, crit)
                wk = _works_of(conn, [a[0] for a in sc["auto"]] + list(sc["gold_keep"]))
                auto = [a for a in sc["auto"] if wk.get(a[0]) in alive]
                gk = [r for r in sc["gold_keep"] if wk.get(r) in alive]
                item["pending"] = sum(1 for w in alive if w in sc["pool"] and sc["pool"][w][1] is None)
                if item["pending"]:
                    item["note"] = ("Puanı olmayan yeni eserler havuzda kalır; n. adımında “Benzerliği hesapla” yalnızca "
                                    "eksikleri hesaplar, sonra yeniden önizleyin.")
        else:
            item["note"] = MANUAL_NOTE.get(k)
        if k in research.CATCHUP_AUTO:
            wk = _works_of(conn, [a[0] for a in auto] + list(gk))
            auto = [a for a in auto if wk.get(a[0]) in alive]
            gk = [r for r in gk if wk.get(r) in alive]
            gone = {wk[a[0]] for a in auto if a[2]}
            for a in auto:
                if a[2]:
                    item["reasons"][a[1]] = item["reasons"].get(a[1], 0) + 1
            item["excluded"] = len(gone)
            item["gold_kept"] = len(gk)
            out["writes"].append({"step": k, "stage": research.CATCHUP_AUTO[k], "auto": auto, "gold_keep": gk})
            alive -= gone
        item["after"] = len(alive)
        out["steps"].append(item)
    out["kept"] = len(alive)
    out["excluded"] = len(works) - len(alive)
    return out


def _public(pl: dict) -> dict:
    return {k: v for k, v in pl.items() if k not in ("writes", "works")}


@router.get("/api/research/{pid}/catchup")
def catchup_status(pid: int):
    """Geride kalan (sonradan eklenen) eser sayısı; hafif (önizleme hesabı yok)."""
    def run():
        with db.connect() as conn:
            p, rows = _load(conn, pid)
            steps = research.view(p, rows)
            progress_ensure(conn, pid, steps)
            last = research.chain_last(steps)
            if not last:
                return {"available": False, "new": 0}
            n = conn.execute(f"""SELECT count(*) AS n FROM research_pool WHERE project_id = %(pid)s AND state = 'in'
                                 AND COALESCE(array_position({CHAIN_ARR}, step_done), 0) < %(s)s""",
                             {"pid": pid, "chain": research.CHAIN, "s": research.chain_pos(last) + 1}).fetchone()["n"]
            return {"available": True, "new": n, "last": last}
    return _db_call(run)


@router.post("/api/research/{pid}/catchup/preview")
def catchup_preview(pid: int):
    def run():
        with db.connect() as conn:
            return _public(plan(conn, pid))
    return _db_call(run)


class CatchupIn(BaseModel):
    confirm: int   # önizlemedeki yeni eser sayısı


@router.post("/api/research/{pid}/catchup")
def catchup_apply(pid: int, body: CatchupIn):
    """Onaylı ölçütleri geride kalan eserlere uygular (tek onay): kararlar otomatik karar olarak yazılır (kullanıcı
    kararları korunur), altın setteki eserler havuzda tutulur, kontrol noktalarında dışlananlar çalışma tablosundan
    çıkarılır, kalan eserler son adımı geçmiş sayılır."""
    busy = _research_busy(pid)
    if busy:
        raise HTTPException(409, f"Araştırmanın süren bir işi var ({busy}); bitince uygulayın.")

    def run():
        with db.connect() as conn:
            conn.execute("SELECT 1 FROM research_projects WHERE id = %s FOR UPDATE", (pid,))
            p, _ = _load(conn, pid)
            pl = plan(conn, pid)
            if not pl["new"]:
                raise HTTPException(404, "Geride kalan eser yok.")
            if pl["blocked"]:
                raise HTTPException(409, pl["blocked"][0]["message"])
            if body.confirm != pl["new"]:
                raise HTTPException(409, f"Geride kalan eser sayısı değişti ({pl['new']}); yeniden önizleyip onaylayın.")
            removed = 0
            for w in pl["writes"]:
                db.insert_decisions(conn, [(pid, rid, w["stage"], "exclude" if ex else "include", why, False, None)
                                           for rid, why, ex in w["auto"]], "auto")
                if w["gold_keep"]:
                    db.insert_decisions(conn, [(pid, rid, w["stage"], "include", "user", True, "Gold set: kept (new works)")
                                               for rid in w["gold_keep"]], "update")
                if w["step"] in research.CHECKPOINTS:
                    removed += _checkpoint_remove(conn, pid, w["step"], pl["works"])
            conn.execute("UPDATE research_pool SET step_done = %s WHERE project_id = %s AND state = 'in' AND work_id = ANY(%s)",
                         (pl["last"], pid, pl["works"]))
            info = {"new": pl["new"], "excluded": pl["excluded"], "kept": pl["kept"], "removed": removed, "last": pl["last"],
                    "steps": [{"step": s["step"], "excluded": s["excluded"]} for s in pl["steps"]]}
            _event(conn, pid, None, "catchup", info)
            conn.execute("UPDATE research_projects SET updated_at = now() WHERE id = %s", (pid,))
            return p, info
    p, info = _db_call(run)
    auto_maintain("Araştırma kontrol noktası (yeni eserler)", info["removed"], CHECKPOINT_TABLES, "eser")
    log_event("events", "research_catchup",
              f"Araştırma: sonradan eklenen {info['new']} eser hazırlık adımlarından geçirildi ({p['name']}; "
              f"{info['excluded']} dışlandı, {info['kept']} havuzda kaldı)", {"id": pid, **info})
    return {**_db_call(_detail, pid), "catchup": info}
