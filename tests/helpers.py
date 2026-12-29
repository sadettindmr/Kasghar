"""Testlerde ortak işlemler: sahte kaynakla arama, literatür taraması ve bekleme."""

from __future__ import annotations

import time


def wait_for(cond, timeout=60, step=0.2):
    # monotonic: bilgisayar uykudan uyanınca duvar saati sıçrar ve süren iş "bitmedi" sayılırdı (4.5.5)
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        value = cond()
        if value:
            return value
        time.sleep(step)
    raise AssertionError("Beklenen durum oluşmadı")


def run_search(client, keywords="sepsis", **extra) -> dict:
    """Sahte kaynakta veritabanı araması; iş bitene kadar bekler, son durumu döndürür."""
    r = client.post("/api/jobs", json={"source": "fake", "keywords": keywords, "target": "db", **extra})
    assert r.status_code == 200, r.text
    jid = r.json()["id"]
    return wait_for(lambda: (s := client.get(f"/api/jobs/{jid}").json())["state"] != "running" and s)


def start_multi(client, keywords="sepsis", criteria=None, tag=None, **extra) -> int:
    body = {"keywords": keywords, "criteria": {"field": "title_abstract", "exclude_retracted": False, **(criteria or {})},
            "sources": [{"id": "fake"}], "tag": tag, **extra}
    r = client.post("/api/multi/run", json=body)
    assert r.status_code == 200, r.text
    return r.json()["multi_id"]


def wait_multi(client, mid, timeout=90) -> dict:
    return wait_for(lambda: (r := client.get(f"/api/multi/runs/{mid}").json())["state"] != "running" and r, timeout)


def build_topic_index(client, pid) -> dict:
    """j. Anahtar kelime taraması: araştırmanın arama dizinini hazırlar, iş bitene kadar bekler; dizin durumunu döndürür."""
    r = client.post(f"/api/research/{pid}/topic/index")
    assert r.status_code == 200, r.text
    wait_for(lambda: client.get(f"/api/research/{pid}/topic").json()["task"] is None)
    return client.get(f"/api/research/{pid}/topic", params={"fresh": True}).json()["index"]


def put_filter(client, pid, criteria=None, complete=True, **extra):
    """4.1.2 h. Ön eleme: dışlanacak eser sayısı önizlemeden okunup onaylanır (kontrol noktası). Yanıtı döndürür."""
    crit = criteria or {}
    pv = client.post(f"/api/research/{pid}/screen/preview", json={"criteria": crit, "keep_gold": bool(extra.get("keep_gold"))})
    assert pv.status_code == 200, pv.text
    data = {"criteria": crit, "skipped": ["retraction"], "confirm": pv.json()["excluded"], **extra}
    return client.put(f"/api/research/{pid}/steps/filter", json={"data": data, "complete": complete})


def pass_filter(client, pid, criteria=None, **extra) -> dict:
    """h. Ön eleme (onaylı) ve i. Hafif tamamlama (alt adımlar atlanır); sıradaki adım j. Anahtar kelime taraması."""
    r = put_filter(client, pid, criteria, **extra)
    assert r.status_code == 200, r.text
    r = client.put(f"/api/research/{pid}/steps/enrich_light",
                   json={"data": {"skipped": ["abstracts", "ids", "dedup_ids"]}, "complete": True})
    assert r.status_code == 200, r.text
    return r.json()


def kw_criteria(query: str, **criteria) -> dict:
    """4.1.4 j. anahtar kelime taraması: "a OR b AND c" → kavram grupları (AND ile ayrılan gruplar, OR ile terimler)."""
    groups = [{"concept": f"c{i}", "terms": [t.strip().strip("()").strip('"') for t in part.split(" OR ")]}
              for i, part in enumerate(query.split(" AND "), 1)]
    return {"groups": groups, **criteria}


def put_topic(client, pid, criteria: dict, keep_gold=False):
    """j. adımını kontrol noktasıyla tamamlar: eleme adayı varsa kaçak denetimi örneklemi çekilip hepsi ilgisiz
    işaretlenir, dışlanacak sayı onaylanır."""
    pv = client.post(f"/api/research/{pid}/topic/preview", json={"criteria": criteria, "keep_gold": keep_gold}).json()
    counts = pv.get("counts") or {}
    if counts.get("candidates"):
        lk = client.post(f"/api/research/{pid}/topic/leak", json={"criteria": criteria, "keep_gold": keep_gold})
        assert lk.status_code == 200, lk.text
        for rid in lk.json()["sample"]:
            client.post(f"/api/research/{pid}/topic/leak/label", json={"record_id": rid, "label": "irrelevant"})
    return client.put(f"/api/research/{pid}/steps/topic_screen",
                      json={"data": {"criteria": criteria, "confirm": counts.get("excluded"), "keep_gold": keep_gold},
                            "complete": True})


def complete_topic(client, pid, query="sepsis", skip_sim=True, skip_rest=True, **criteria) -> dict:
    # 4.1.2: j. Anahtar kelime taraması ön eleme ve hafif tamamlamanın hemen ardından; k–m (mükerrer, ilişkili, dil) ondan
    # sonra atlanarak tamamlanır (skip_rest=False: konu taramasından sonra durur)
    d = client.get(f"/api/research/{pid}").json()
    if d.get("current") in ("filter", "enrich_light"):
        if d["current"] == "filter":
            pass_filter(client, pid)
        else:
            client.put(f"/api/research/{pid}/steps/enrich_light",
                       json={"data": {"skipped": ["abstracts", "ids", "dedup_ids"]}, "complete": True})
    build_topic_index(client, pid)
    r = put_topic(client, pid, kw_criteria(query, **criteria))
    assert r.status_code == 200, r.text
    d = r.json()
    if not skip_rest:   # k–m çalıştırılacak (sıradaki adım k. Mükerrer kayıtlar)
        return d
    skips = {"dedup": ["enrich_full", "duplicates", "preprints", "citations"], "relations": ["relations"], "language": ["lang"]}
    while d.get("current") in skips:
        r = client.put(f"/api/research/{pid}/steps/{d['current']}",
                       json={"data": {"skipped": skips[d["current"]]}, "complete": True})
        assert r.status_code == 200, r.text
        d = r.json()
    if skip_sim and d.get("current") == "topic_ai":   # 3.1.12 n. Konu benzerliği atlanır
        return skip_topic_ai(client, pid)
    return d


def skip_topic_ai(client, pid) -> dict:
    r = client.put(f"/api/research/{pid}/steps/topic_ai", json={"data": {"skipped": True}, "complete": True})
    assert r.status_code == 200, r.text
    return r.json()


def make_pdf(lines: list[str], title: str | None = None) -> bytes:
    """Metin içeren tek sayfalık PDF (Helvetica; pypdf ile okunabilir). title: üst verideki /Title."""
    esc = lambda s: s.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
    content = "BT /F1 10 Tf 40 760 Td 14 TL " + " ".join(f"({esc(x)}) Tj T*" for x in lines) + " ET"
    objs = ["<< /Type /Catalog /Pages 2 0 R >>", "<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
            "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>",
            f"<< /Length {len(content)} >>\nstream\n{content}\nendstream",
            "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    if title:
        objs.append(f"<< /Title ({esc(title)}) >>")
    out, offs = b"%PDF-1.4\n", []
    for i, o in enumerate(objs, 1):
        offs.append(len(out))
        out += f"{i} 0 obj\n{o}\nendobj\n".encode("latin-1")
    xref = len(out)
    out += f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode()
    out += b"".join(f"{o:010d} 00000 n \n".encode() for o in offs)
    info = f" /Info {len(objs)} 0 R" if title else ""
    out += f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R{info} >>\nstartxref\n{xref}\n%%EOF\n".encode()
    return out
