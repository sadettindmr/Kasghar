"""ü. Yanlılık riski (PROBAST) (4.4.5): s. tam metin taramasında dahil edilen her eser için PROBAST+AI ya da PROBAST
değerlendirmesi (sinyal soruları, alan başına not ve yargı, uygulanabilirlik, genel yargı), özet tablo ve CSV; yazım
adımı için olgu metni ve tablo. Kurallar probast.py'de. Değerlendirmeyi kullanıcı yapar; kodun alan önerisi yalnızca
sinyal sorularının yanıtlarından çıkar, yazılmaz.

4.4.24: çalışma birden çok model raporluyorsa her model ayrı değerlendirilir (PROBAST model başınadır). Değerlendirme
birimi (eser, model sırası); ekran, sayılar, CSV, Table 3 ve şekil birim başına; adımın tamamlanması için her eserin
bütün modelleri tamamlanmış olmalı."""

from __future__ import annotations

import csv
import io

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import Response
from psycopg.types.json import Jsonb
from pydantic import BaseModel

import probast
import research
from api_charms import _works
from api_research import _event, _load
from api_research_ai import _step_data
from core import _db_call
from db import db

router = APIRouter()
STEP = "rob"
LEVEL_EN = {"low": "Low", "high": "High", "unclear": "Unclear"}


def _tool(rows: dict) -> str:
    return probast.tool_key(_step_data(rows, STEP).get("tool"))


def _assessments(conn, pid: int, tool: str, wids: list[int]) -> dict[int, dict]:
    """eser → {models, record_id, updated_at} (aracın model değerlendirmeleri; eserin herhangi bir kaydında olabilir)."""
    out: dict[int, dict] = {}
    for r in conn.execute("""SELECT y.work_id, a.record_id, a.data, a.updated_at FROM research_rob a
                               JOIN records y ON y.id = a.record_id
                              WHERE a.project_id = %s AND a.tool = %s AND y.work_id = ANY(%s)
                              ORDER BY a.updated_at""", (pid, tool, wids)):
        out[r["work_id"]] = {"models": probast.models(r["data"]), "record_id": r["record_id"],
                             "updated_at": r["updated_at"]}
    return out


def _write(conn, pid: int, rid: int, tool: str, models: list[dict]) -> None:
    if models:
        conn.execute("""INSERT INTO research_rob (project_id, record_id, tool, data) VALUES (%s, %s, %s, %s)
                        ON CONFLICT (project_id, record_id, tool) DO UPDATE SET data = EXCLUDED.data,
                          updated_at = now()""", (pid, rid, tool, Jsonb({"models": models})))
    else:
        conn.execute("DELETE FROM research_rob WHERE project_id = %s AND record_id = %s AND tool = %s",
                     (pid, rid, tool))


def _collect(conn, pid: int, rows: dict) -> tuple[str, list[dict]]:
    """Değerlendirme birimleri: dahil edilen her eserin her modeli (değerlendirmesi olmayan eser tek boş birim);
    birim: eserin alanları + m (model sırası), models (eserin model sayısı), assessment, summary."""
    tool = _tool(rows)
    works = _works(conn, pid)
    got = _assessments(conn, pid, tool, [w["work_id"] for w in works])
    units = []
    for w in works:
        a = got.get(w["work_id"])
        ms = (a["models"] if a else []) or [None]
        for m, x in enumerate(ms):
            units.append({**w, "m": m, "models": len(ms) if ms != [None] else 0, "assessment": x,
                          "updated_at": a["updated_at"] if a else None, "summary": probast.summarize(tool, x)})
    return tool, units


def _studies(units: list[dict]) -> tuple[int, int]:
    """(eser sayısı, bütün modelleri tamamlanmış eser sayısı)."""
    done: dict[int, bool] = {}
    for u in units:
        done[u["work_id"]] = done.get(u["work_id"], True) and u["summary"]["complete"]
    return len(done), sum(done.values())


@router.get("/api/research/{pid}/rob")
def rob_view(pid: int):
    """ü. adımının ekranı: seçili araç ve tanımı, dahil edilen eserler (değerlendirme + özet), sayılar."""
    def run():
        with db.connect() as conn:
            p, rows = _load(conn, pid)
            s = next(x for x in research.view(p, rows) if x["key"] == STEP)
            tool, works = _collect(conn, pid, rows)
        studies, studies_done = _studies(works)
        return {"tool": tool, "tools": [{"key": k, "label": v["label"]} for k, v in probast.TOOLS.items()],
                "definition": probast.definition(tool), "works": works,
                "counts": probast.counts(tool, [w["summary"] for w in works]),
                "complete": sum(1 for w in works if w["summary"]["complete"]), "studies": studies,
                "studies_complete": studies_done, "models_max": probast.MODELS_MAX, "accessible": s["accessible"]}
    return _db_call(run)


class AssessIn(BaseModel):
    data: dict


@router.put("/api/research/{pid}/rob/{work_id}")
def rob_save(pid: int, work_id: int, body: AssessIn, m: int = Query(0, ge=0)):
    """Bir eserin m. modelinin değerlendirmesinin tamamı (seçili araçla). m = model sayısı yeni model ekler; boş
    değerlendirme o modeli siler (sonraki modeller bir sıra öne kayar)."""
    def run():
        with db.connect() as conn:
            p, rows = _load(conn, pid)
            s = next(x for x in research.view(p, rows) if x["key"] == STEP)
            if not s["accessible"]:
                raise HTTPException(409, "Önceki adımlar tamamlanmadan değerlendirme yapılamaz.")
            tool = _tool(rows)
            w = next((x for x in _works(conn, pid) if x["work_id"] == work_id), None)
            if not w:
                raise HTTPException(404, "Eser s. adımında dahil edilenler arasında değil.")
            try:
                data = probast.clean(tool, body.data)
            except probast.RobError as e:
                raise HTTPException(422, str(e))
            cur = _assessments(conn, pid, tool, [work_id]).get(work_id)
            rid = cur["record_id"] if cur else w["rid"]
            models = list(cur["models"]) if cur else []
            if m > len(models):
                raise HTTPException(422, "Model sırası geçersiz.")
            old = models[m] if m < len(models) else None
            if probast.is_empty(data):
                if old is not None:
                    models.pop(m)
                _write(conn, pid, rid, tool, models)
                return {"assessment": None, "summary": probast.summarize(tool, None), "models": len(models)}
            if old is None and len(models) >= probast.MODELS_MAX:
                raise HTTPException(422, f"Bir çalışmada en çok {probast.MODELS_MAX} model değerlendirilebilir.")
            models[m:m + 1] = [data]
            _write(conn, pid, rid, tool, models)
            summ = probast.summarize(tool, data)
            if summ["complete"] and not (old and probast.summarize(tool, old)["complete"]):
                _event(conn, pid, STEP, "assessed", {"work_id": work_id, "tool": tool, "model": m})
            return {"assessment": data, "summary": summ, "models": len(models)}
    return _db_call(run)


def _label(w: dict) -> str:
    return f"{(w.get('first_author') or 'Anon.').split(',')[0]} {w.get('year') or ''}".strip()


@router.get("/api/research/{pid}/rob.csv")
def rob_csv(pid: int):
    """Eser ve bölüm başına bir satır: tür, model, alan yargıları, genel yargılar, sinyal sorularının yanıtları, notlar."""
    def run():
        with db.connect() as conn:
            _, rows = _load(conn, pid)
            return _collect(conn, pid, rows)
    tool, works = _db_call(run)
    t = probast.TOOLS[tool]
    qcols = [(p["key"], d["key"], q["id"]) for p in t["parts"] for d in p["domains"] for q in d["questions"]]
    out = io.StringIO()
    wr = csv.writer(out)
    doms = [d for d, _ in probast.DOMAINS]
    wr.writerow(["Work ID", "First author", "Year", "Title", "DOI", "Tool", "Model no.", "Study type", "Model", "Part",
                 *[f"{probast.DOMAIN_LABEL[d]}: judgement" for d in doms],
                 *[f"{probast.DOMAIN_LABEL[d]}: applicability" for d in doms[:3]],
                 "Overall", "Overall applicability", "Overall changed (reason)", "Complete",
                 *[f"{pk} {qid}" for pk, _, qid in qcols], *[f"{pk} {probast.DOMAIN_LABEL[d]}: note" for pk in
                                                             [p["key"] for p in t["parts"]] for d in doms]])
    types = dict(t["types"])
    for w in works:
        a, s = w["assessment"] or {}, w["summary"]
        for p in probast.parts(tool, a.get("type")) or [None]:
            ps = (s["parts"].get(p["key"]) if p else None) or {"domains": {}}
            reasons = "; ".join(f"{k}: {v['reason']}" for k, v in (a.get("override") or {}).items()
                                if p and k.startswith(p["key"] + "."))
            wr.writerow([w["work_id"], w["first_author"] or "", w["year"] or "", w["title"] or "", w["doi"] or "",
                         t["label"], w["m"] + 1 if w["models"] else "", types.get(a.get("type"), ""), a.get("model") or "",
                         p["label"] if p else "",
                         *[LEVEL_EN.get((ps["domains"].get(d) or {}).get("rob"), "") for d in doms],
                         *[LEVEL_EN.get((ps["domains"].get(d) or {}).get("app"), "") for d in doms[:3]],
                         LEVEL_EN.get(ps.get("rob"), ""), LEVEL_EN.get(ps.get("app"), ""), reasons,
                         "yes" if s["complete"] else "no",
                         *[(a.get("answers") or {}).get(f"{pk}.{qid}", "") if p and pk == p["key"] else ""
                           for pk, _, qid in qcols],
                         *[(a.get("notes") or {}).get(f"{pk}.{d}", "") if p and pk == p["key"] else ""
                           for pk in [x["key"] for x in t["parts"]] for d in doms]])
    return Response(out.getvalue(), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="probast_{pid}.csv"'})


def step_ctx(conn, pid: int, rows: dict) -> dict:
    """Adım kaydı için: araç, dahil edilen, değerlendirmesi tamamlanmış ve eksik eser sayısı, yargı sayıları."""
    tool, units = _collect(conn, pid, rows)
    studies, done = _studies(units)
    return {"tool": tool, "works": studies, "complete": done, "incomplete": studies - done,
            "models": sum(1 for u in units if u["assessment"] is not None),
            "judgements": probast.counts(tool, [u["summary"] for u in units])}


def writing_facts(conn, pid: int, rows: dict, refs: list[dict]) -> tuple[str, dict | None]:
    """Derleme yazımı için: değerlendirmenin olgu metni (araç, sayılar, çalışma başına yargılar; numaralar referans
    listesindeki) ve Table 3 (yalnızca tamamlanmış değerlendirmeler). Değerlendirme yoksa ("", None)."""
    tool, works = _collect(conn, pid, rows)
    t = probast.TOOLS[tool]
    num = {r["work_id"]: r["n"] for r in refs if r.get("role") == "included"}
    done = [w for w in works if w["summary"]["complete"]]
    if not done:
        return "", None
    types = dict(t["types"])
    n_studies = len({w["work_id"] for w in done})
    multi = len(done) > n_studies
    lines = [f"Tool: {t['label']}. Assessed by the reviewer for each included study"
             + (" and, where a study reported several models, for each model separately" if multi else "")
             + "; signalling questions answered yes / probably yes / probably no / no / no information (or not "
             "applicable); each domain rated low, high or unclear; overall low only if all domains are low, high if "
             "any domain is high, otherwise unclear.",
             f"Studies assessed: {n_studies} of {len({w['work_id'] for w in works})} included studies"
             + (f" ({len(done)} models)." if multi else ".")]
    for pk, c in probast.counts(tool, [w["summary"] for w in done]).items():
        part = next(p for p in t["parts"] if p["key"] == pk)
        bits = []
        for key, v in c.items():
            dk, kind = key.split(".")
            name = "Overall" if dk == "overall" else probast.DOMAIN_LABEL[dk]
            bits.append(f"{name} {'applicability' if kind == 'app' else part['judge'].lower()}: "
                        + ", ".join(f"{LEVEL_EN[lv].lower()} {n}" for lv, n in v.items() if n))
        lines.append(f"{part['label']} ({part['judge'].lower()}): " + "; ".join(bits))
    header = ["Study", "Part", *[probast.DOMAIN_LABEL[d] for d, _ in probast.DOMAINS], "Overall",
              *[f"Applicability: {probast.DOMAIN_LABEL[d]}" for d, _ in probast.DOMAINS[:3]], "Overall applicability"]
    trows = []
    for w in done:
        a, s = w["assessment"], w["summary"]
        ref = f"[{num[w['work_id']]}]" if w["work_id"] in num else ""
        study = f"{_label(w)} {ref}".strip()
        if w["models"] > 1:   # aynı çalışmanın modelleri tabloda ayrı satır
            study += " — " + (a.get("model") or f"model {w['m'] + 1}")
        per = []
        for p in probast.parts(tool, a.get("type")):
            ps = s["parts"][p["key"]]
            high = [probast.DOMAIN_LABEL[d] for d, x in ps["domains"].items() if x["rob"] == "high"]
            reason = (a.get("override") or {}).get(f"{p['key']}.rob")
            per.append(f"{p['label'].lower()} overall {LEVEL_EN[ps['rob']].lower()}"
                       + (f" (high in: {', '.join(high)})" if high else "")
                       + f", applicability {LEVEL_EN[ps['app']].lower()}"
                       + (f" (overall rating changed by the reviewer: {reason['reason']})" if reason else ""))
            dm = ps["domains"]
            trows.append([study, p["label"], *[LEVEL_EN[dm[d]["rob"]] for d, _ in probast.DOMAINS], LEVEL_EN[ps["rob"]],
                          *[LEVEL_EN[dm[d]["app"]] for d, _ in probast.DOMAINS[:3]], LEVEL_EN[ps["app"]]])
        lines.append(f"{study} ({types.get(a.get('type'), '')}"
                     + (f"; model: {a['model']}" if a.get("model") and w["models"] <= 1 else "") + "): " + "; ".join(per))
    table = {"title": f"Table 3. Risk of bias and applicability of the included studies ({t['label']})",
             "header": header, "rows": trows}
    return "\n".join(lines), table


def figure_parts(conn, pid: int, rows: dict) -> list[dict]:
    """4.4.22 yanlılık riski özeti şekli: bölüm başına (yanlılık riski / kalite ve uygulanabilirlik) alan ve genel
    yargı sayıları; yalnızca tamamlanmış değerlendirmeler."""
    tool, works = _collect(conn, pid, rows)
    c = probast.counts(tool, [w["summary"] for w in works if w["summary"]["complete"]])
    out = []
    for p in probast.TOOLS[tool]["parts"]:
        pc = c.get(p["key"]) or {}
        for kind, label in (("rob", p["judge"]), ("app", "Applicability")):
            doms = [(probast.DOMAIN_LABEL[d], pc[f"{d}.{kind}"]) for d, _ in probast.DOMAINS if f"{d}.{kind}" in pc]
            if doms and f"overall.{kind}" in pc:
                out.append({"label": f"{p['label']}: {label}", "rows": doms + [("Overall", pc[f"overall.{kind}"])]})
    return out
