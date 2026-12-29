"""n. Konu benzerliği: doğrulama örneklemi ve sınıflandırıcı (4.3.2, v4 tasarımı §7.4 ve B9 / K1). Saf hesap (numpy).

Doğrulama örneklemi: puanı olan adaylardan katmanlı rastgele örneklem (katman = aşama × puan dilimi; her katmandan eşit
sayıda eser). Kullanıcı her eseri ilgili / ilgisiz işaretler. Eser katmanının ağırlığıyla (katmandaki eser / örneklemdeki
eser) sayılır; böylece seyrek ilgili eserler az örneklemle de tahmin edilir. Bir eşikte tahmini duyarlılık (ilgili eserlerin
havuzda kalan payı) = Σ ağırlık · ilgili · (puan ≥ eşik) / Σ ağırlık · ilgili; güven aralığı katman içi bootstrap'la.
Eşik önerisi: hedef duyarlılığı sağlayan en yüksek eşik.

Sınıflandırıcı: özellikler eserin sinyallerinin aşama içi yüzdelik sıraları (research_similarity.parts: konu metni,
PICOS öğeleri, kavram gruplarının kelime puanı) ve yalnızca başlık mı; L2 cezalı lojistik regresyon (Newton). Eğitim
verisi örneklemin işaretleri ve altın set (ilgili). Başarısı 5 katlı çapraz doğrulamayla (AUC) birleşik puanla
karşılaştırılır. Puanı olasılıktır (0–1); eşik aynı arayüzle seçilir.

4.4.18: örneklemdeki eserlerin çapraz doğrulama tahmini (oof: eser, kendisinin olmadığı katlarla eğitilen modelden)
saklanır; sınıflandırıcıyla duyarlılık ve önerilen eşik bu tahminlerle ölçülür (eğitildiği işaretlerle ölçmek
iyimserdir: eşik yüksek seçilir, ilgili eser kaybedilir). AUC karşılaştırması yalnızca örneklemin işaretleriyle
(altın set eğitimde kalır, ölçümde yok; birleşik puanın AUC'si de aynı eserlerde).
"""

from __future__ import annotations

import math
import random

STRATA = 5              # aşama başına puan dilimi
SIZES = (100, 150, 200)
SIZE_DEFAULT = 150
MIN_CLASS = 8           # sınıflandırıcı için en az ilgili ve en az ilgisiz işaret
L2 = 1.0
BOOT = 400
FOLDS = 5


def draw(pool: list[tuple], size: int, seed: int | None = None) -> list[dict]:
    """pool: [(eser, temsilci, puan, yalnızca başlık mı)] (puanı olanlar). Dönüş: [{rid, work, stratum, weight}]."""
    rng = random.Random(seed) if seed is not None else random.SystemRandom()
    groups: dict[str, list] = {}
    for g in ("abstract", "title"):
        xs = sorted((x for x in pool if bool(x[3]) == (g == "title")), key=lambda x: (x[2], x[0]))
        if not xs:
            continue
        k = min(STRATA, len(xs))
        for i in range(k):
            groups[f"{g}:{i}"] = xs[i * len(xs) // k:(i + 1) * len(xs) // k]
    if not groups:
        return []
    size = max(1, min(size, sum(len(v) for v in groups.values())))
    # eşit dağıtım; küçük katmanın artanı diğerlerine
    alloc = {k: 0 for k in groups}
    left = size
    while left > 0:
        open_ = [k for k in groups if alloc[k] < len(groups[k])]
        if not open_:
            break
        share = max(1, left // len(open_))
        for k in open_:
            add = min(share, len(groups[k]) - alloc[k], left)
            alloc[k] += add
            left -= add
            if left <= 0:
                break
    out = []
    for k, xs in groups.items():
        if not alloc[k]:
            continue
        w = len(xs) / alloc[k]
        for x in rng.sample(xs, alloc[k]):
            out.append({"rid": int(x[1]), "work": int(x[0]), "stratum": k, "weight": round(w, 4)})
    return sorted(out, key=lambda x: x["rid"])


def _recall(items: list[dict], th: float) -> float | None:
    pos = sum(x["weight"] for x in items if x["rel"])
    if not pos:
        return None
    return sum(x["weight"] for x in items if x["rel"] and x["score"] >= th) / pos


def _boot(items: list[dict], th: float, seed: int = 0) -> tuple[float, float] | None:
    """Duyarlılığın %95 güven aralığı: katman içi yeniden örnekleme (ağırlıklar katmanın)."""
    by: dict[str, list] = {}
    for x in items:
        by.setdefault(x["stratum"], []).append(x)
    rng = random.Random(seed)
    vals = []
    for _ in range(BOOT):
        res = [rng.choice(v) for v in by.values() for _ in v]
        r = _recall(res, th)
        if r is not None:
            vals.append(r)
    if len(vals) < BOOT // 2:
        return None
    vals.sort()
    return vals[int(0.025 * len(vals))], vals[min(len(vals) - 1, int(0.975 * len(vals)))]


def evaluate(items: list[dict], th: float | None, target: float) -> dict:
    """items: [{score, rel (bool), weight, stratum}] tek aşamanın işaretli ve puanı olan eserleri. Dönüş: işaret
    sayıları, tahmini ilgili eser sayısı, eşikte duyarlılık (ve güven aralığı), kaybedilen tahmini ilgili eser,
    hedef duyarlılık için önerilen eşik."""
    n, pos = len(items), sum(1 for x in items if x["rel"])
    out = {"labeled": n, "relevant": pos, "irrelevant": n - pos,
           "est_relevant": round(sum(x["weight"] for x in items if x["rel"])), "threshold": th}
    if not pos:
        return {**out, "recall": None, "ci": None, "lost": 0, "suggested": None}
    if th is not None:
        r = _recall(items, th)
        out["recall"] = round(r, 4)
        ci = _boot(items, th)
        out["ci"] = [round(ci[0], 4), round(ci[1], 4)] if ci else None
        out["lost"] = round(sum(x["weight"] for x in items if x["rel"] and x["score"] < th))
    else:
        out |= {"recall": None, "ci": None, "lost": 0}
    # hedefi sağlayan en yüksek eşik: adaylar ilgili eserlerin puanları (eşik dahil kalır)
    best = None
    for t in sorted({x["score"] for x in items if x["rel"]}):
        if _recall(items, t) >= target:
            best = t
    out["suggested"] = None if best is None else math.floor(best * 1000) / 1000
    return out


def auc(scores: list[float], labels: list[bool]) -> float | None:
    """ROC eğrisi altındaki alan (eşitler yarım)."""
    pos = [s for s, y in zip(scores, labels) if y]
    neg = [s for s, y in zip(scores, labels) if not y]
    if not pos or not neg:
        return None
    win = sum((p > q) + 0.5 * (p == q) for p in pos for q in neg)
    return round(win / (len(pos) * len(neg)), 4)


def features(parts: list[float] | None, sparse: bool) -> list[float] | None:
    if not parts:
        return None
    return [1.0, *[float(v) for v in parts], 1.0 if sparse else 0.0]


def fit(X: list[list[float]], y: list[bool], l2: float = L2) -> list[float]:
    """L2 cezalı lojistik regresyon (Newton / IRLS; sabit terim cezasız)."""
    import numpy as np
    A, t = np.asarray(X, dtype=float), np.asarray(y, dtype=float)
    w = np.zeros(A.shape[1])
    pen = np.full(A.shape[1], l2)
    pen[0] = 0.0
    for _ in range(50):
        p = 1 / (1 + np.exp(-np.clip(A @ w, -30, 30)))
        g = A.T @ (p - t) + pen * w
        H = (A * (p * (1 - p))[:, None]).T @ A + np.diag(pen) + 1e-9 * np.eye(A.shape[1])
        step = np.linalg.solve(H, g)
        w -= step
        if np.max(np.abs(step)) < 1e-8:
            break
    return [round(float(v), 6) for v in w]


def predict(coef: list[float], x: list[float] | None) -> float | None:
    if x is None or len(x) != len(coef):
        return None
    z = sum(a * b for a, b in zip(coef, x))
    return 1 / (1 + math.exp(-max(-30.0, min(30.0, z))))


def cv_predict(X: list[list[float]], y: list[bool], folds: int = FOLDS) -> list[float] | None:
    """Çapraz doğrulama tahminleri (her öğe, kendisinin olmadığı katlarla eğitilen modelden; katlar sınıf başına sırayla
    dağıtılır, belirlenimci). Katlara bölünemiyorsa None."""
    idx_pos = [i for i, v in enumerate(y) if v]
    idx_neg = [i for i, v in enumerate(y) if not v]
    k = min(folds, len(idx_pos), len(idx_neg))
    if k < 2:
        return None
    fold = {}
    for lst in (idx_pos, idx_neg):
        for j, i in enumerate(lst):
            fold[i] = j % k
    pred = [0.0] * len(y)
    for f in range(k):
        tr = [i for i in range(len(y)) if fold[i] != f]
        coef = fit([X[i] for i in tr], [y[i] for i in tr])
        for i in range(len(y)):
            if fold[i] == f:
                pred[i] = predict(coef, X[i])
    return pred


def cv_auc(X: list[list[float]], y: list[bool], folds: int = FOLDS) -> float | None:
    """Çapraz doğrulamayla AUC."""
    pred = cv_predict(X, y, folds)
    return None if pred is None else auc(pred, list(y))


def train(rows: list[tuple]) -> dict:
    """rows: [(özellikler, ilgili mi, kaynak: "sample" | "gold")]. Dönüş: {coef, n_pos, n_neg, auc_cv, oof} ya da hata
    nedeni (error). oof: girdiyle aynı sırada çapraz doğrulama tahmini (özelliği olmayan satır ve bölünemeyen veri: None).
    auc_cv yalnızca örneklem satırlarında (altın set eğitimde kalır, ölçüme girmez)."""
    keep = [i for i, r in enumerate(rows) if r[0] is not None]
    X = [rows[i][0] for i in keep]
    y = [bool(rows[i][1]) for i in keep]
    pos, neg = sum(y), len(y) - sum(y)
    if pos < MIN_CLASS or neg < MIN_CLASS:
        return {"error": f"Sınıflandırıcı için en az {MIN_CLASS} ilgili ve {MIN_CLASS} ilgisiz işaretli eser gerekir "
                         f"(şu an {pos} ilgili, {neg} ilgisiz).", "n_pos": pos, "n_neg": neg}
    if len({len(x) for x in X}) != 1:
        return {"error": "Eserlerin sinyal sayısı farklı: puanları yeniden hesaplayın.", "n_pos": pos, "n_neg": neg}
    pred = cv_predict(X, y)
    oof: list[float | None] = [None] * len(rows)
    if pred is not None:
        for j, i in enumerate(keep):
            oof[i] = pred[j]
    smp = [i for i in keep if rows[i][2] != "gold" and oof[i] is not None]
    return {"coef": fit(X, y), "n_pos": pos, "n_neg": neg, "oof": oof,
            "auc_cv": auc([oof[i] for i in smp], [bool(rows[i][1]) for i in smp])}
