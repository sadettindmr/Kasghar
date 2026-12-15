"""4.4.3 y. Kaynak puanları ve z. yazımda kaynak seçimi (saf hesaplar; veritabanı yok).

Puan (0–100) = konuya yakınlık × 0,6 + önem × 0,4.
- Konuya yakınlık: eserin başlık + özet vektörünün araştırma konusu metnine (b–c adımları, n. adımın gömme modeli)
  kosinüs benzerliği; havuz içindeki sırası (yüzdelik). Vektör yoksa konu metninin kelimelerinin başlık + özette geçme
  oranı (kelime yöntemi).
- Önem: yıllık atıf (atıf / yayımdan bu yana yıl) havuz içindeki sırası × 0,8 + yenilik (yayım yılı sırası) × 0,2;
  atıf sayısı bilinmeyen eser yalnızca yenilikle ve ortanın altında (yüzdelik × 0,5) puanlanır.
- Rol: base makale 100 (her zaman önce), dahil edilen çalışma +10 (en çok 100).
Seçim (z.): kullanıcının "hiç" sabitlediği atlanır; önce base ve "her zaman", sonra puana göre; ilk N."""

from __future__ import annotations

import re

W_REL, W_IMP = 0.6, 0.4
INCLUDED_BONUS = 10.0
_STOP = set("""a an and are as at be by for from has have in into is it of on or that the their this to was were with
within without study studies using use based among between patients patient analysis model models""".split())


def words(s: str | None) -> set[str]:
    return {w for w in re.findall(r"[a-z][a-z0-9\-]{2,}", (s or "").lower()) if w not in _STOP}


def lexical(query: str, text: str) -> float:
    q = words(query)
    return len(q & words(text)) / len(q) if q else 0.0


def pct_rank(vals: list[float | None]) -> list[float | None]:
    """Yüzdelik sıra (0–100; eşitler ortalama sıra); None None kalır. Tek değer 100."""
    known = sorted(v for v in vals if v is not None)
    n = len(known)
    if not n:
        return [None] * len(vals)
    out = []
    for v in vals:
        if v is None:
            out.append(None)
            continue
        lo = sum(1 for x in known if x < v)
        eq = sum(1 for x in known if x == v)
        out.append(100.0 if n == 1 else round(100.0 * (lo + (eq - 1) / 2) / (n - 1), 1))
    return out


def importance(items: list[dict], this_year: int) -> list[float]:
    """items: {year, cited_by}. Yıllık atıf ve yenilik sırası."""
    cpy = [(x["cited_by"] / max(1, this_year - x["year"] + 1)) if x.get("cited_by") is not None and x.get("year")
           else None for x in items]
    c_p = pct_rank(cpy)
    y_p = pct_rank([x.get("year") for x in items])
    out = []
    for c, y in zip(c_p, y_p):
        y = 50.0 if y is None else y
        out.append(round(0.8 * c + 0.2 * y, 1) if c is not None else round(0.5 * (0.8 * 50 + 0.2 * y), 1))
    return out


def combine(relevance: float | None, imp: float, role: str) -> float:
    if role == "base":
        return 100.0
    s = W_REL * (relevance if relevance is not None else 50.0) + W_IMP * imp
    if role == "included":
        s += INCLUDED_BONUS
    return round(min(100.0, s), 1)


def select(items: list[dict], n: int) -> list[dict]:
    """items: {role, score, pinned}. Yazımın kaynakları: base ve 'always' önce, 'never' hiç; sonra puana göre ilk n."""
    pool = [x for x in items if x.get("pinned") != "never"]
    first = [x for x in pool if x.get("role") == "base" or x.get("pinned") == "always"]
    rest = sorted((x for x in pool if x not in first), key=lambda x: -(x.get("score") if x.get("score") is not None else -1))
    first.sort(key=lambda x: (x.get("role") != "base", -(x.get("score") or 0)))
    return (first + rest)[:max(0, n)] if len(first) <= n else first
