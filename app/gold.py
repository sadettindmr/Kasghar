"""4.1.1 altın set (v4 tasarımı §7.4, Faz 2): kullanıcının bildiği, araştırmaya dahil edilmesi gereken eserlerin
kimlikleri (DOI / PMID). Liste araştırmada saklanır (research_projects.gold); eserle eşleme her raporda
record_identifiers'tan yapılır (eser birleşir / ayrılırsa rapor kendiliğinden güncel kalır). Rapor her eser için:
kütüphanede yok, araştırmanın aramalarında yok, havuzda, ya da dışlandı (aşama, neden, PRISMA satırı). Her adım
tamamlanınca rapor adımın anlık istatistiğine (prisma_snapshot.gold) yazılır: "altın setten kaybedilen: 0 / 20".
Altın seti değiştirmek adımları güncellenmeli yapmaz (protokol adımlarından ayrı saklanır)."""

from __future__ import annotations

import re

import research

MAX_ITEMS = 200
_DOI = re.compile(r"10\.\d{4,9}/[^\s\"<>]+", re.I)
_PMID = re.compile(r"^(?:pmid\s*:?\s*)?(\d{1,9})$", re.I)
STATES = {"in": "Havuzda", "out": "Dışlandı", "not_in_research": "Araştırmanın aramalarında yok",
          "missing": "Kütüphanede yok"}


def parse(text: str) -> tuple[list[dict], list[str]]:
    """Satır başına bir kimlik (DOI, doi.org adresi ya da PMID) → ([{kind, value}], tanınmayan satırlar).
    Tekrarlar atılır; en çok MAX_ITEMS."""
    items, bad, seen = [], [], set()
    for line in re.split(r"[\n;,]+", text or ""):
        line = line.strip()
        if not line:
            continue
        m = _DOI.search(line)
        if m:
            item = {"kind": "doi", "value": m.group(0).rstrip(".,;)]}>").lower()}
        else:
            m = _PMID.match(line.replace(" ", "") if line.lower().startswith("pmid") else line)
            if not m:
                bad.append(line[:120])
                continue
            item = {"kind": "pmid", "value": str(int(m.group(1)))}
        if (item["kind"], item["value"]) not in seen:
            seen.add((item["kind"], item["value"]))
            items.append(item)
    if len(items) > MAX_ITEMS:
        raise research.StepError(f"Altın sette en çok {MAX_ITEMS} eser olabilir.")
    return items, bad


def clean(items) -> list[dict]:
    """Saklanan liste (kind, value); bozuk öğeler atılır."""
    out = []
    for x in items or []:
        if isinstance(x, dict) and x.get("kind") in ("doi", "pmid") and x.get("value"):
            out.append({"kind": x["kind"], "value": str(x["value"])[:300]})
    return out[:MAX_ITEMS]


REPORT_SQL = """
WITH g AS (SELECT ord, x->>'kind' AS kind, x->>'value' AS value
           FROM jsonb_array_elements(%(gold)s::jsonb) WITH ORDINALITY AS t(x, ord)),
m AS (SELECT DISTINCT ON (g.ord) g.ord, r.work_id, r.title, r.year
      FROM g JOIN record_identifiers i ON i.kind = g.kind AND i.value = g.value JOIN records r ON r.id = i.record_id
      ORDER BY g.ord, (EXISTS (SELECT 1 FROM research_pool p WHERE p.project_id = %(pid)s AND p.work_id = r.work_id)
                       OR EXISTS (SELECT 1 FROM research_removed x WHERE x.project_id = %(pid)s AND x.work_id = r.work_id)) DESC,
               r.id)
SELECT g.ord, g.kind, g.value, m.work_id, m.title, m.year,
       COALESCE(p.state, CASE WHEN x.work_id IS NOT NULL THEN 'out' END) AS state,
       COALESCE(p.stage, x.stage) AS stage, COALESCE(p.reason, x.reason) AS reason
FROM g LEFT JOIN m ON m.ord = g.ord
LEFT JOIN research_pool p ON p.project_id = %(pid)s AND p.work_id = m.work_id
-- 4.1.2 kontrol noktasında çalışma tablosundan çıkarılanlar da dışlanmış sayılır
LEFT JOIN research_removed x ON x.project_id = %(pid)s AND x.work_id = m.work_id
ORDER BY g.ord"""


def report(conn, pid: int, items: list[dict] | None = None) -> dict:
    """Altın setin araştırmadaki durumu: {total, in_pool, lost, not_found, items: [{kind, value, work_id, title,
    year, state, stage, reason, line}]}. lost: araştırmaya girmiş ama dışlanmış eser; not_found: kütüphanede ya da
    araştırmanın aramalarında olmayan."""
    import json
    if items is None:
        row = conn.execute("SELECT gold FROM research_projects WHERE id = %s", (pid,)).fetchone()
        items = clean(row["gold"]) if row else []
    out = {"total": len(items), "in_pool": 0, "lost": 0, "not_found": 0, "items": []}
    if not items:
        return out
    for r in conn.execute(REPORT_SQL, {"gold": json.dumps(items), "pid": pid}):
        state = r["state"] or ("not_in_research" if r["work_id"] else "missing")
        x = {"kind": r["kind"], "value": r["value"], "work_id": r["work_id"], "title": r["title"], "year": r["year"],
             "state": state, "stage": r["stage"] if state == "out" else None, "reason": r["reason"] if state == "out" else None}
        if state == "out":
            box, key, label = research.prisma_line(r["stage"], r["reason"])
            x["line"] = {"box": box, "key": key, "label": label}
            out["lost"] += 1
        elif state == "in":
            out["in_pool"] += 1
        else:
            out["not_found"] += 1
        out["items"].append(x)
    return out


def summary(rep: dict) -> dict:
    """Anlık istatistiğe yazılan kısa hâl (eser listesi yerine kaybedilenlerin kimliği ve satırı)."""
    return {k: rep[k] for k in ("total", "in_pool", "lost", "not_found")} | {
        "lost_items": [{"kind": x["kind"], "value": x["value"], "stage": x["stage"], "reason": x["reason"],
                        "line": x["line"]["label"]} for x in rep["items"] if x["state"] == "out"]}
