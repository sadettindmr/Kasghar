"""p. Başlık ve özet taramasında aktif öğrenme (4.3.3, v4 tasarımı Faz 7, §7.2 "p. başlık-özet"). Saf hesap (numpy).

Model: eserin gömme vektörü (n. Konu benzerliğinin modeliyle work_embeddings'te; yoksa sıfır vektör) ve n.'nin birleşik
puanı üzerinde sınıf ağırlıklı ridge sınıflandırıcı (etiket +1 ilgili, -1 ilgisiz; dahil ve belirsiz kararlar ilgili,
hariç ilgisiz; altın set ve n.'nin doğrulama örneklemindeki işaretler de eğitime girer). Az etiket / çok boyutta dual
çözüm (n × n), çok etikette primal (d × d): her kararda yeniden eğitim yüz milisaniyeler sürer. Karar bekleyen eserler
puana göre sıralanır (en olası ilgili önce).

Kalibrasyon: puan tek değişkenli lojistikle olasılığa çevrilir (etiketli eserlerde); karar bekleyenlerin olasılık
toplamı "tahmini kalan ilgili eser" sayısıdır (yalnızca bilgi; eğitim kümesinde uydurulduğu için iyimser olabilir).

Durma kuralı (SAFE yaklaşımının sezgisel kısmı): en son verilen ardışık "hariç" kararı sayısı STREAK eşiğine ulaştıysa
ve altın setin taramadaki bütün eserleri bulunduysa (dahil / belirsiz) kural sağlanır. Eşik havuzun %5'i, en az 20, en
çok 100 eser. Kalan eserleri dışlamak kullanıcının onayıyla yapılır ve PRISMA'da ayrı nedenle sayılır.
"""

from __future__ import annotations

import math

MIN_CLASS = 3            # sıralama için en az ilgili ve en az ilgisiz etiket (yoksa n.'nin puanıyla sıralanır)
LAMBDA = 1.0
STREAK_SHARE = 0.05
STREAK_MIN, STREAK_MAX = 20, 100


def fit(X, y, lam: float = LAMBDA):
    """Sınıf ağırlıklı ridge (sabit terimli). X: n × d, y: 0 / 1. Dönüş: (w, b)."""
    import numpy as np
    A = np.asarray(X, dtype=np.float64)
    t = np.where(np.asarray(y, dtype=bool), 1.0, -1.0)
    pos = max(1, int((t > 0).sum()))
    neg = max(1, int((t < 0).sum()))
    c = np.where(t > 0, len(t) / (2 * pos), len(t) / (2 * neg))   # dengeli sınıf ağırlığı
    mu = (c[:, None] * A).sum(0) / c.sum()                        # sabit terim: ağırlıklı merkezleme
    tm = (c * t).sum() / c.sum()
    Z = A - mu
    s = np.sqrt(c)
    Zs, ts = Z * s[:, None], (t - tm) * s
    n, d = Zs.shape
    if n <= d:   # dual: w = Zsᵀ (Zs Zsᵀ + λI)⁻¹ ts
        alpha = np.linalg.solve(Zs @ Zs.T + lam * np.eye(n), ts)
        w = Zs.T @ alpha
    else:
        w = np.linalg.solve(Zs.T @ Zs + lam * np.eye(d), Zs.T @ ts)
    b = tm - mu @ w
    return w, float(b)


def score(X, model):
    import numpy as np
    w, b = model
    return np.asarray(X, dtype=np.float64) @ w + b


def calibrate(scores, y) -> tuple[float, float]:
    """Tek değişkenli lojistik (Newton, hafif ceza): p = 1 / (1 + exp(-(a·s + c)))."""
    import numpy as np
    s = np.asarray(scores, dtype=float)
    t = np.asarray(y, dtype=float)
    a, c = 1.0, 0.0
    for _ in range(50):
        z = np.clip(a * s + c, -30, 30)
        p = 1 / (1 + np.exp(-z))
        g = np.array([((p - t) * s).sum() + 0.01 * a, (p - t).sum()])
        wv = p * (1 - p)
        H = np.array([[(wv * s * s).sum() + 0.01, (wv * s).sum()], [(wv * s).sum(), wv.sum() + 1e-9]])
        step = np.linalg.solve(H, g)
        a, c = a - step[0], c - step[1]
        if np.abs(step).max() < 1e-8:
            break
    return float(a), float(c)


def prob(s, cal: tuple[float, float]):
    import numpy as np
    a, c = cal
    return 1 / (1 + np.exp(-np.clip(a * np.asarray(s, dtype=float) + c, -30, 30)))


def streak_needed(total: int) -> int:
    """Durma kuralı için gereken ardışık hariç kararı sayısı (havuzun %5'i, 20–100; küçük havuzda havuz kadar)."""
    return max(1, min(total, max(STREAK_MIN, min(STREAK_MAX, math.ceil(STREAK_SHARE * total)))))


def streak(decisions: list[str]) -> int:
    """En yeniden eskiye sıralı kararlarda baştaki ardışık "exclude" sayısı."""
    n = 0
    for d in decisions:
        if d != "exclude":
            break
        n += 1
    return n


def stopping(candidates: int, undecided: int, last: list[str], gold_total: int, gold_found: int,
             est_remaining: float | None) -> dict:
    """Durma kuralının durumu. last: en yeniden eskiye kullanıcı kararları (dahil / belirsiz / hariç)."""
    need = streak_needed(candidates)
    st = streak(last)
    met = bool(undecided) and st >= need and gold_found >= gold_total
    return {"streak": st, "needed": need, "gold_total": gold_total, "gold_found": gold_found, "met": met,
            "est_remaining": None if est_remaining is None else round(est_remaining, 1), "undecided": undecided}
