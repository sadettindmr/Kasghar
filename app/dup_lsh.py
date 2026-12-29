"""4.5.4 Mükerrer taramada aday üretimi için MinHash + LSH (yerel duyarlı karma). Saf hesap (numpy); veritabanı işi
db.Database._build_dup_scope'ta.

Neden: "aynı ilk yazar, yıl farkı ≤ 1" adayları yaygın soyadlarında (li, zhang, chen…) patlıyordu: 2,6 milyon kayıtta
200 kaydın 177 bin aday çifti vardı, 2.000 kayıtlık parça 20–280 sn, tam tarama saatler. Öneri kuralı zaten başlıkların
pg_trgm benzerliğini (trigram kümelerinin Jaccard oranı) ≥ 0,8 ister; MinHash bu oranı tahmin eder. İmza K = BANDS ×
ROWS değerdir; iki kaydın en az bir bandı (ROWS değerin tamamı) aynıysa adaydır. Jaccard J olan çiftin aday olma
olasılığı 1 − (1 − J^ROWS)^BANDS: J = 0,8 → %98,6, 0,85 → %99,7, 0,9 → ~%100; J = 0,15 → %0,02 (benzerlik yine
hesaplanır, yanlış aday öneri olmaz). Büyük yazar bloklarında (BLOCK_MAX üstü) yazar dalı yerine kullanılır; küçük
bloklarda yazar dalı sürer (sonuç eskisiyle aynı), aynı başlık ve ilk 40 karakter dalları her zaman.
"""

from __future__ import annotations

import numpy as np

BANDS = 14
ROWS = 6
K = BANDS * ROWS
PRIME = (1 << 31) - 1          # Mersenne asalı: a·h + b (a, b, h < 2³²) uint64'e sığar
SEED = 4504                    # sabit: aynı başlık her taramada aynı imzayı alır
BLOCK_MAX = 500                # (ilk yazar, yıl) bloğu bundan büyükse yazar dalı yerine LSH
BUCKET_MAX = 2000              # bu kadar kayıtta ortak bant (ör. "editorial") aday üretmez: aynı başlıklar md5 dalında

_rng = np.random.default_rng(SEED)
_A = _rng.integers(1, PRIME, size=K, dtype=np.uint64)
_B = _rng.integers(0, PRIME, size=K, dtype=np.uint64)
_MIX = np.uint64(0x9E3779B97F4A7C15)


def signatures(hashes: list[list[int]]) -> np.ndarray:
    """Kayıt başına trigram karmaları (PostgreSQL hashtext, int32) → (n, K) MinHash imzası (uint64, < PRIME). Trigramı
    olmayan kayıt satırı PRIME (hiçbir bantta eşleşmez değil: hepsi PRIME; çağıran bu kayıtları vermez)."""
    n = len(hashes)
    lens = np.fromiter((len(h) for h in hashes), dtype=np.int64, count=n)
    out = np.full((n, K), PRIME, dtype=np.uint64)
    if not n or not lens.sum():
        return out
    flat = np.fromiter((x & 0xFFFFFFFF for h in hashes for x in h), dtype=np.uint64, count=int(lens.sum()))
    has = lens > 0
    starts = np.concatenate(([0], np.cumsum(lens)[:-1]))[has]
    for k in range(K):
        v = (_A[k] * flat + _B[k]) % np.uint64(PRIME)
        out[has, k] = np.minimum.reduceat(v, starts)
    return out


def bands(sig: np.ndarray) -> np.ndarray:
    """(n, K) imza → (n, BANDS) bant karması (int64; bant numarası karmaya katılır: farklı bantlar çakışmaz)."""
    n = sig.shape[0]
    out = np.empty((n, BANDS), dtype=np.uint64)
    with np.errstate(over="ignore"):   # uint64 taşması karmanın parçası
        for b in range(BANDS):
            h = np.full(n, np.uint64(b + 1) * _MIX, dtype=np.uint64)
            for j in range(ROWS):
                h = (h ^ sig[:, b * ROWS + j]) * _MIX
                h ^= h >> np.uint64(29)
            out[:, b] = h
    return out.view(np.int64)


def candidate_probability(j: float) -> float:
    """Jaccard oranı j olan çiftin en az bir bantta eşleşme olasılığı."""
    return 1 - (1 - j ** ROWS) ** BANDS
