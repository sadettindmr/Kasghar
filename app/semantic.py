"""Kütüphane'de anlamsal arama ve benzer eserler (4.5.2; uçlar api_library_ai.py'de).

Eserin dizin metni (library_ai.semantic_text: en dolu kaydının başlığı, konu terimleri, özeti ve varsa tam metnin
kaynakçasız başı) gömme modeliyle vektöre çevrilir, work_semantic'te eser ve model başına saklanır (metin değişmedikçe
yeniden hesaplanmaz). Arama metni de vektöre çevrilir; benzerlik birim vektörlerin iç çarpımıdır (kosinüs). Dizin
kullanıcının seçtiği eserlerle kurulur (Kütüphane'deki süzgeç ya da işaretliler; bütün veritabanı değil): arama
yalnızca dizindeki eserler arasında yapılır. Türetilmiş veridir, yedeğe girmez. Karar vermez, kayda yazmaz.
"""

from __future__ import annotations

import threading

import library_ai as L
import topic_sim
from textsearch import ABSTRACT, TITLE

_SUBJECTS = ("(SELECT string_agg(x, '; ') FROM jsonb_array_elements_text(CASE WHEN jsonb_typeof(r.meta->'subjects') "
             "= 'array' THEN r.meta->'subjects' ELSE '[]'::jsonb END) x)")


def text_hash(text: str) -> str:
    return topic_sim.text_hash(f"{L.SEMANTIC_VERSION}\n{text}")


def work_texts(conn, work_ids: list[int]) -> dict[int, tuple[str, bool]]:
    """Eser → (dizin metni, yalnızca başlık mı). Başlığı da özeti de olmayan eser dönmez (dizine girmez)."""
    if not work_ids:
        return {}
    ft = {r["work_id"]: r["text"] for r in conn.execute(
        """SELECT DISTINCT ON (y.work_id) y.work_id, left(f.text, 20000) AS text
           FROM fulltexts f JOIN records y ON y.id = f.record_id
           WHERE y.work_id = ANY(%s) AND f.text IS NOT NULL AND f.text <> ''
           ORDER BY y.work_id, length(f.text) DESC""", (work_ids,))}
    out: dict[int, tuple[str, bool]] = {}
    for r in conn.execute(
            f"""SELECT DISTINCT ON (r.work_id) r.work_id, {TITLE} AS title, left({ABSTRACT}, 4000) AS abstract,
                       {_SUBJECTS} AS subjects
                FROM records r WHERE r.work_id = ANY(%s)
                ORDER BY r.work_id, r.has_abstract DESC, length(r.meta->>'abstract') DESC NULLS LAST, r.id""",
            (work_ids,)):
        text = L.semantic_text(r["title"], r["subjects"], r["abstract"], ft.get(r["work_id"]))
        if text:
            out[r["work_id"]] = (text, not (r["abstract"] or "").strip() and r["work_id"] not in ft)
    return out


# Dizinin bellekteki matrisi (model başına; dizin değişince yeniden okunur)
_CACHE: dict[str, tuple] = {}
_LOCK = threading.Lock()


def _signature(conn, model: str) -> tuple:
    r = conn.execute("SELECT count(*) AS n, max(created_at) AS m FROM work_semantic WHERE model = %s",
                     (model,)).fetchone()
    return r["n"], r["m"]


def matrix(conn, model: str):
    """(eser kimlikleri, eser × boyut matrisi) ya da dizin boşsa (None, None)."""
    import numpy as np
    sig = _signature(conn, model)
    with _LOCK:
        hit = _CACHE.get(model)
        if hit and hit[0] == sig:
            return hit[1], hit[2]
    if not sig[0]:
        return None, None
    ids, vecs = [], []
    with conn.cursor() as cur:
        cur.execute("SELECT work_id, vec FROM work_semantic WHERE model = %s", (model,))
        for r in cur:
            ids.append(r["work_id"])
            vecs.append(r["vec"])
    dims = {len(v) for v in vecs}
    if len(dims) > 1:                    # aynı ad altında boyutu değişmiş model: en yaygın boyut kullanılır
        size = max(dims, key=lambda d: sum(len(v) == d for v in vecs))
        keep = [i for i, v in enumerate(vecs) if len(v) == size]
        ids, vecs = [ids[i] for i in keep], [vecs[i] for i in keep]
    mat = np.vstack([np.frombuffer(b, dtype=np.float32) for b in vecs])
    arr = np.asarray(ids, dtype=np.int64)
    with _LOCK:
        _CACHE.clear()                   # bellek: tek modelin matrisi tutulur
        _CACHE[model] = (sig, arr, mat)
    return arr, mat


def rank(ids, mat, qvec, limit: int, exclude: set[int] | None = None) -> list[tuple[int, float]]:
    """Sorgu vektörüne en benzer eserler: [(work_id, puan)] büyükten küçüğe."""
    import numpy as np
    if ids is None or not len(ids):
        return []
    q = np.asarray(qvec, dtype=np.float32)
    if q.shape[0] != mat.shape[1]:
        raise ValueError("Arama vektörünün boyutu dizinle uyuşmuyor: dizini aynı gömme modeliyle yeniden kurun.")
    scores = mat @ q
    k = min(len(ids), limit + len(exclude or ()))
    top = np.argpartition(-scores, k - 1)[:k] if k < len(ids) else np.arange(len(ids))
    top = top[np.argsort(-scores[top], kind="stable")]
    out = []
    for i in top:
        w = int(ids[i])
        if exclude and w in exclude:
            continue
        out.append((w, round(float(scores[i]), 4)))
        if len(out) >= limit:
            break
    return out


def reset_cache() -> None:
    with _LOCK:
        _CACHE.clear()
