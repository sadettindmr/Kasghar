"""Atıf ağları (citations.py)."""

from __future__ import annotations

import csv
import io
import time
from typing import Literal

from fastapi import APIRouter, HTTPException
from fastapi.responses import Response
from pydantic import BaseModel, Field

import citations
from core import _db_call, _start_scan, _start_task, log_event, scan_jobs, settings_store, task
from db import db
from sources import SOURCES

router = APIRouter()


class NetworkRequest(BaseModel):
    record_id: int
    direction: Literal["backward", "forward", "both"] = "backward"


class ExpandRequest(BaseModel):
    node: str = Field(pattern=r"^(W\d+|doi:10\.\S+)$", max_length=300)
    direction: Literal["backward", "forward"] = "backward"


class NodesRequest(BaseModel):
    nodes: list[str] = Field(min_length=1, max_length=20_000)
    decision: Literal["include", "exclude", "maybe"] | None = None


def _oa_settings() -> dict:
    return settings_store.effective(SOURCES["openalex"])


def _oc_settings() -> dict:
    """OpenCitations ayarı (isteğe bağlı erişim belirteci); atıf ağında Index her zaman sorulur (ücretsiz)."""
    return settings_store.effective(SOURCES["opencitations"])


@router.post("/api/citations/networks")
def create_network(req: NetworkRequest):
    _db_call(lambda: db.status())
    if not _db_call(db.record_exists, req.record_id):
        raise HTTPException(404, "Kayıt bulunamadı.")
    holder = {}

    def run(progress, cancelled):
        r = citations.create(db, req.record_id, req.direction, _oa_settings(), progress, cancelled,
                             _oc_settings())
        holder["id"] = r["network_id"]
        log_event("events", "citation_network", f"Atıf ağı oluşturuldu (#{r['network_id']}): {r['found']} makale",
                  {"record_id": req.record_id, **r})
        return r
    job = _start_scan("citations", run, log=False, single=False)
    # Ağ kimliği ilk adımda oluşur: arayüz sayfaya geçebilsin diye kısa süre beklenir
    for _ in range(100):
        if holder.get("id") or scan_jobs[job["id"]].state != "running":
            break
        time.sleep(0.1)
    scan_jobs[job["id"]].network_id = holder.get("id")
    snap = scan_jobs[job["id"]].snapshot()
    if snap["state"] == "error":
        raise HTTPException(502, snap["error"])
    return {**snap, "network_id": holder.get("id")}


@router.get("/api/citations/networks")
def citation_networks():
    return _db_call(citations.list_networks, db)


@router.get("/api/citations/networks/{network_id}")
def citation_network(network_id: int):
    net = _db_call(citations.get_network, db, network_id)
    if not net:
        raise HTTPException(404, "Atıf ağı bulunamadı.")
    net["tasks"] = [j.snapshot() for j in scan_jobs.values()
                    if j.kind in ("citations", "citation_import") and j.state == "running"
                    and getattr(j, "network_id", None) == network_id]
    return net


@router.post("/api/citations/networks/{network_id}/expand")
def expand_network(network_id: int, req: ExpandRequest):
    if not _db_call(citations.get_network, db, network_id):
        raise HTTPException(404, "Atıf ağı bulunamadı.")

    return _start_task("citations", {"network_id": network_id, "node": req.node, "direction": req.direction},
                       detail=f"#{network_id} · {req.node} · {'kaynakça' if req.direction == 'backward' else 'atıf alanlar'}",
                       single=False)


@task("citations")
def _task_citation_expand(params, progress, cancelled, state):
    return citations.expand(db, params["network_id"], params["node"], params["direction"], _oa_settings(),
                            progress, cancelled, _oc_settings())


@router.post("/api/citations/networks/{network_id}/decision")
def network_decision(network_id: int, req: NodesRequest):
    return {"changed": _db_call(citations.set_decision, db, network_id, req.nodes, req.decision)}


@router.post("/api/citations/networks/{network_id}/import")
def import_network_nodes(network_id: int, req: NodesRequest):
    return _start_task("citation_import", {"network_id": network_id, "nodes": req.nodes},
                       detail=f"#{network_id} · {len(req.nodes)} makale", single=False)


@task("citation_import")
def _task_citation_import(params, progress, cancelled, state):
    r = citations.import_nodes(db, params["network_id"], params["nodes"], progress, cancelled)
    log_event("events", "citation_import", f"Atıf ağından (#{params['network_id']}) {r['saved']} makale eklendi ({r['new']} yeni)",
              {"network_id": params["network_id"], **r})
    return r


@router.delete("/api/citations/networks/{network_id}")
def delete_network(network_id: int):
    if not _db_call(citations.delete_network, db, network_id):
        raise HTTPException(404, "Atıf ağı bulunamadı.")
    log_event("deleted", "citation_network_deleted", f"Atıf ağı silindi (#{network_id})", {"network_id": network_id})
    return {"ok": True}


def _blank(v):
    return "" if v is None else v


@router.get("/api/citations/networks/{network_id}/report")
def network_report(network_id: int):
    """Atıf taraması prosedür kaydı (CSV): adımlar ve düğümler; PRISMA 2020 / PRISMA-S raporlaması için."""
    net = _db_call(citations.get_network, db, network_id)
    if not net:
        raise HTTPException(404, "Atıf ağı bulunamadı.")
    buf = io.StringIO()
    buf.write("\ufeff")
    w = csv.writer(buf)
    n = net["network"]
    w.writerow(["Atıf ağı", f"#{n['id']}", n["title"]])
    w.writerow(["Kaynak", "OpenAlex + OpenCitations Index", "Oluşturulma", n["created_at"].isoformat()])
    w.writerow([])
    w.writerow(["Adım", "Tarih", "Makale (OpenAlex / DOI)", "Yön", "Derinlik", "Bulunan", "Yeni", "Veritabanında",
                "OpenCitations'ta", "Yalnızca OpenCitations'ta", "Durum", "OpenCitations hatası"])
    for i, st in enumerate(net["steps"], 1):
        w.writerow([i, st["at"].isoformat(), st["node"], "geriye (kaynakça)" if st["direction"] == "backward" else "ileriye (atıf alanlar)",
                    st["depth"], st["found"], st["new_nodes"], st["in_db"], _blank(st.get("oc_found")),
                    _blank(st.get("oc_only")), st["status"], st.get("oc_error") or ""])
    w.writerow([])
    # bağlarının hepsi yalnızca OpenCitations'ta bulunan düğümler (merkez hariç)
    seen: dict[str, bool] = {}
    for a, b, via in net["edges"]:
        for x in (a, b):
            seen[x] = seen.get(x, True) and via == "oc"
    oc_only = {x for x, only in seen.items() if only}
    w.writerow(["OpenAlex / DOI", "Derinlik", "Başlık", "Yıl", "DOI", "Atıf sayısı", "Kaynakça sayısı", "Veritabanında",
                "Karar", "Kaynak"])
    for x in net["nodes"]:
        w.writerow([x["node"], x["depth"], x["title"], x["year"], x["doi"], _blank(x["cited_by"]), _blank(x["ref_count"]),
                    "evet" if x["record_id"] else "", x["decision"] or "",
                    "OpenCitations" if x.get("source") == "opencitations" else
                    "OpenAlex (bağı OpenCitations'tan)" if x["node"] in oc_only and x["depth"] else "OpenAlex"])
    return Response(buf.getvalue().encode(), media_type="text/csv",
                    headers={"Content-Disposition": f'attachment; filename="kasghar_atif_agi_{network_id}.csv"'})
