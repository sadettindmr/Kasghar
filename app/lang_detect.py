"""Dil tespiti ve doğrulaması (yerleşik model; ağ isteği yok).

Kalıcı görev "lang_detect" (api_fulltext; Kütüphane > İşlemler > Araçlar ve Ön işlem adımı): kapsamdaki eserlerin
kayıtları eser sırasıyla ~1.000 kayıtlık gruplarla işlenir (numaralar bir kez bulunur, lang_targets; bir eserin kayıtları
aynı grupta); kontrol noktası state.wcursor (son işlenen eser). 3.1.10 eser başına: kaynakta dili olmayan kayıtlar için
eser başına tek tespit yapılır (eserin en dolu kaydının başlığı ve özetiyle, lang_work_texts) ve sonuç eserin bu
kayıtlarının hepsine yazılır; kaynağın dili olan kayıt kendi diliyle ayrıca karşılaştırılır. Sonuç lang.validate ile, sonuç record_annotations'a (kind 'lang') yazılır. "filled" (kaynakta dil yok)
ve "corrected" (güvenilmeyen kaynağın dili açıkça farklı) sonuçlar kaydın dili olur; kayıt kaynaktan yeniden gelse,
ham veriden yeniden üretilse ya da eksik metadata tamamlamada güncellense de bu dil korunur (db.UPSERT_RECORD,
update_derived). Dil tespiti yapılmış kayıt bir daha işlenmez (performans; elle seçilen dil de böylece korunur): her
çalıştırmada yalnızca yeni gelen / henüz bakılmamış kayıtlar değerlendirilir. Doğrulama kuralı değişince (lang.RULE)
eski kuralla değerlendirilmiş otomatik sonuçlar bir kez yeniden değerlendirilir; önceki uygulanmış sonuç artık
uygulanmıyorsa kaydın kendi dili (kaynak / tahmin) geri yazılır.
"""

from __future__ import annotations

import lang
from sources import SOURCES

BATCH = 1000
LABELS = {"agree": "uyuşuyor", "filled": "dili tamamlandı", "corrected": "dili düzeltildi",
          "disagree": "uyuşmuyor (kaynak dili korundu)", "unknown": "belirlenemedi"}


def _batches(targets: list[dict]):
    """~BATCH kayıtlık gruplar; bir eserin kayıtları bölünmez."""
    cur: list[dict] = []
    for t in targets:
        if len(cur) >= BATCH and t["work_id"] != cur[-1]["work_id"]:
            yield cur
            cur = []
        cur.append(t)
    if cur:
        yield cur


def run(db, ids, f, progress, cancelled, state: dict) -> dict:
    model = lang.model_name()
    stage = f"Dil tespiti ({'fastText' if model.startswith('fasttext') else 'langdetect'})"
    state.setdefault("wcursor", 0)   # 3.1.10 eser numarası (eski sürümün kayıt numarası "cursor" kullanılmaz)
    # işlenecek kayıtlar bir kez (kaldığı yerden: wcursor'dan sonraki eserler) bulunur, gruplar numarayla okunur
    targets = db.lang_targets(ids, f, state["wcursor"])
    if "total" not in state:
        state["total"] = len(targets)
        state["model"] = model
    total = state["total"]
    counts = state.setdefault("counts", {})
    state.setdefault("done", 0)
    state.setdefault("works", 0)
    changed = state.setdefault("changed", 0)
    progress(stage, state["done"], total)
    for group in _batches(targets):
        if cancelled():
            return {"cancelled": True, **_result(state)}
        rows = db.lang_rows([t["id"] for t in group])
        if rows:
            texts = db.lang_work_texts(sorted({r["work_id"] for r in rows}))
            by_work: dict[int, dict] = {}   # eser → kaynakta dili olmayan kayıtlar için tek tespit
            out = []
            for r in rows:
                src = SOURCES.get(r["source"])
                meta = {"title": r["title"], "abstract": r["abstract"], "language": r["declared"]}
                if lang.normalize(r["declared"]):
                    res = lang.validate(meta, reliable=bool(src and src.language_reliable))
                else:
                    if r["work_id"] not in by_work:
                        w = texts.get(r["work_id"]) or meta
                        by_work[r["work_id"]] = lang.validate({"title": w["title"], "abstract": w["abstract"]})
                    res = by_work[r["work_id"]]
                restore = None
                if r.get("previous") in ("filled", "corrected") and res["status"] not in lang.APPLIED:
                    restore = lang.record_language(meta)
                out.append((r["id"], res, restore))
                counts[res["status"]] = counts.get(res["status"], 0) + 1
            changed += db.save_lang_results(out)
            state["changed"] = changed
            state["done"] += len(rows)
            state["works"] += len({r["work_id"] for r in rows})
        state["wcursor"] = group[-1]["work_id"]
        progress(stage, min(state["done"], max(total, state["done"])), max(total, state["done"]))
    return _result(state)


def _result(state: dict) -> dict:
    counts = state.get("counts") or {}
    parts = [f"{n:,} {LABELS[k]}".replace(",", ".") for k, n in counts.items() if n and k in LABELS]
    return {"records": state.get("done", 0), "works": state.get("works", 0), "changed": state.get("changed", 0),
            "model": state.get("model"),
            **{k: counts.get(k, 0) for k in LABELS},
            "summary": f"{state.get('done', 0):,} kayıt ({state.get('works', 0):,} eser)".replace(",", ".") + (": " + ", ".join(parts) if parts else "")
                       + f"; {state.get('changed', 0):,} kaydın dili değişti.".replace(",", ".")}
