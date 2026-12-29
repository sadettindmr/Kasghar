"""n. Konu benzerliği (yapay zekâ): eserlerin araştırma sorusuna anlamsal benzerliği (3.1.12).

Konu taramasından geçen her eserin metni (en dolu kaydının başlığı ve özeti; düzeltmeler dahil) gömme modeliyle
(Ollama'da bge-m3; OpenAI uyumlu ya da Gemini gömme modelleri de olur) vektöre çevrilir ve work_embeddings'te eser ve
model başına saklanır (metin değişmedikçe yeniden hesaplanmaz; başka araştırmalar da kullanır). Konu metni (araştırma
sorusu, konu, amaç, PICOTS) de vektöre çevrilir; benzerlik birim vektörlerin iç çarpımıdır (kosinüs, -1…1; pratikte
0,2–0,9). Puanlar research_similarity'de araştırma başına tutulur (model ve konu metninin özetiyle: biri değişirse
puanlar güncel sayılmaz). Türetilmiş veridir, yedeğe girmez. Karar vermez: eşiği kullanıcı seçer, dışlama onayla yazılır.
"""

from __future__ import annotations

import hashlib
import math
from array import array
from operator import mul
from typing import TYPE_CHECKING

from textsearch import ABSTRACT, TITLE

if TYPE_CHECKING:
    import numpy as np

TEXT_ABSTRACT_MAX = 3000   # gönderilen özetin ilk karakterleri (bge-m3 8.192 belirteç; süre metin uzunluğuyla artar)


def text_hash(text: str) -> str:
    return hashlib.sha1(text.encode("utf-8")).hexdigest()[:20]


def query_hash(model: str, text: str) -> str:
    return text_hash(f"{model}\n{text}")


def work_texts(conn, work_ids: list[int]) -> dict[int, tuple[str, bool]]:
    """Eser → (gömülecek metin, yalnızca başlık mı). Eserin özeti en uzun kaydının başlığı ve özeti (aynı kayıttan).
    Başlığı da özeti de olmayan eser dönmez: gömülmez, puansız kalır (değerlendirilemez, dışlanmaz)."""
    out: dict[int, tuple[str, bool]] = {}
    for r in conn.execute(
            f"""SELECT DISTINCT ON (r.work_id) r.work_id, {TITLE} AS title, left({ABSTRACT}, {TEXT_ABSTRACT_MAX}) AS abstract
                FROM records r WHERE r.work_id = ANY(%s)
                ORDER BY r.work_id, r.has_abstract DESC, length(r.meta->>'abstract') DESC NULLS LAST, r.id""",
            (work_ids,)):
        title = " ".join((r["title"] or "").split())
        abstract = " ".join((r["abstract"] or "").split())
        if title or abstract:
            out[r["work_id"]] = (f"{title}. {abstract}" if title and abstract else title or abstract, not abstract)
    return out


def pack(vec: list[float]) -> bytes:
    """Birim vektör (float32)."""
    norm = math.sqrt(sum(x * x for x in vec)) or 1.0
    return array("f", (x / norm for x in vec)).tobytes()


def unpack(b: bytes) -> array:
    a = array("f")
    a.frombytes(b)
    return a


def similarity(a, b) -> float:
    return float(sum(map(mul, a, b)))


def histogram(scores: list[float], width: float = 0.02) -> list[dict]:
    """Puan dağılımı: [{lo, hi, n}] (boş bantlar dahil, en küçükten en büyüğe)."""
    if not scores:
        return []
    lo = math.floor(min(scores) / width) * width
    n = int(math.floor((max(scores) - lo) / width)) + 1
    bins = [0] * n
    for s in scores:
        bins[min(n - 1, int((s - lo) / width))] += 1
    return [{"lo": round(lo + i * width, 4), "hi": round(lo + (i + 1) * width, 4), "n": c} for i, c in enumerate(bins)]


# --- 4.2.3 birleşik puan (ensemble) -----------------------------------------------------------------------------------
# Sinyaller: konu metninin kosinüs benzerliği, PICOS öğelerinin (popülasyon, müdahale, karşılaştırma, sonuç) ayrı ayrı
# kosinüs benzerlikleri ve j. adımının kavram gruplarının kelime puanı (ts_rank_cd). Ölçekleri farklı olduğu için her
# sinyal aşamanın (başlık + özet / yalnızca başlık) içinde sıraya çevrilir (yüzdelik, 0–1; eşitlerde ortalama sıra).
# Gömme = konu metni ile PICOS öğelerinin ortalamasının ortalaması; birleşik = gömme ile kelime puanının ortalaması.
# Sıra ortalaması (Borda) seçildi: RRF en üst sıraları ayırır, alt sıraları birbirine yaklaştırır; eleme eşiği altta.

def pct_rank(values) -> "np.ndarray":
    """Değerlerin yüzdelik sırası (en küçük 0, en büyük 1; eşitler ortalama sırayı alır; tek değer 1)."""
    import numpy as np
    v = np.asarray(values, dtype=float)
    n = len(v)
    if n <= 1:
        return np.ones(n)
    order = np.argsort(v, kind="mergesort")
    ranks = np.empty(n)
    ranks[order] = np.arange(n, dtype=float)
    _, inv, counts = np.unique(v, return_inverse=True, return_counts=True)
    sums = np.bincount(inv, weights=ranks)
    return (sums / counts)[inv] / (n - 1)


def fuse(signals, kinds: list[str]) -> tuple["np.ndarray", "np.ndarray"]:
    """signals: eser × sinyal matrisi (ham değerler), kinds: sinyal türleri ("query" konu metni, "element" PICOS öğesi,
    "lexical" kavram grubu). Dönüş: (birleşik puan, yüzdelik matrisi)."""
    import numpy as np
    s = np.asarray(signals, dtype=float)
    if s.ndim != 2 or not len(s):
        return np.zeros(len(s)), np.zeros((len(s), len(kinds)))
    p = np.column_stack([pct_rank(s[:, i]) for i in range(s.shape[1])])
    col = lambda k: [i for i, x in enumerate(kinds) if x == k]
    q, el, lx = col("query"), col("element"), col("lexical")
    dense = p[:, q].mean(axis=1) if q else np.zeros(len(s))
    if el:
        dense = (dense + p[:, el].mean(axis=1)) / 2 if q else p[:, el].mean(axis=1)
    out = (dense + p[:, lx].mean(axis=1)) / 2 if lx else dense
    return out, p


def cosines(vecs: list[bytes], queries) -> "np.ndarray":
    """Birim vektörlerin (pack) sorgu vektörlerine kosinüs benzerliği: eser × sorgu."""
    import numpy as np
    if not vecs:
        return np.zeros((0, len(queries)))
    m = np.vstack([np.frombuffer(b, dtype=np.float32) for b in vecs])
    q = np.vstack([np.asarray(x, dtype=np.float32) for x in queries])
    return m @ q.T
