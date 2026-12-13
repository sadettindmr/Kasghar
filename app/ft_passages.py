"""s. Tam metin taraması: yapay zekâ önerisi için tam metnin ilgili bölümleri (4.2.3, v4 tasarımı §7.2).

Tam metin dil modelinin bağlamına sığmaz; kaynakça ve gürültülü kısımlar da kararı bulandırır. Metin kaynakçası atılıp
parçalara bölünür, her parça ölçüt metinlerine (PICOS öğeleri, çalışma tasarımı, protokoldeki ölçütler) benzerliğine
göre puanlanır (gömme modeliyle; gömme yoksa kelime örtüşmesiyle) ve her ölçüt için en benzer parçalar sırayla, bütçe
dolana kadar seçilir. Seçilen parçalar metindeki sırasıyla döner. Saf modül: veritabanı ve ağ yok.
"""

from __future__ import annotations

import re

CHUNK = 1200          # parça uzunluğu (karakter)
OVERLAP = 150         # ardışık parçaların örtüşmesi
MIN_CHUNK = 200       # bundan kısa son parça bir öncekine katılır
_REFS = re.compile(r"\n\s*(?:\d+\.?\s*)?(references|bibliography|literature cited|works cited)\s*:?\s*\n", re.I)
_WORD = re.compile(r"[a-z][a-z0-9\-]{2,}")
_STOP = frozenset("the and for with from that this were was are not have has had been their which these those than "
                  "into between among about after before during under over such other both each more most only also "
                  "study studies patients patient using used use based".split())


def strip_references(text: str) -> str:
    """Metnin ikinci yarısındaki son kaynakça başlığından sonrası atılır."""
    text = text or ""
    last = None
    for m in _REFS.finditer(text):
        last = m
    if last and last.start() > len(text) * 0.5:
        return text[:last.start()]
    return text


def chunks(text: str, size: int = CHUNK, overlap: int = OVERLAP) -> list[str]:
    """Metni boşluk sınırında, örtüşen parçalara böler (boşluklar sadeleştirilir)."""
    t = " ".join((text or "").split())
    out, i = [], 0
    while i < len(t):
        end = min(len(t), i + size)
        if end < len(t):
            cut = t.rfind(" ", i + size // 2, end)
            end = cut if cut > 0 else end
        out.append(t[i:end].strip())
        if end >= len(t):
            break
        j = t.find(" ", max(end - overlap, i + 1))   # örtüşme kelime başından başlar
        i = j + 1 if 0 <= j < end else end
    if len(out) > 1 and len(out[-1]) < MIN_CHUNK:
        out[-2] = out[-2] + " " + out.pop()
    return [x for x in out if x]


def words(text: str) -> set[str]:
    return {w for w in _WORD.findall((text or "").lower()) if w not in _STOP}


def lexical_scores(parts: list[str], queries: list[str]) -> list[list[float]]:
    """Parça × sorgu: sorgu kelimelerinin parçada geçen oranı (gömme yokken)."""
    qs = [words(q) for q in queries]
    out = []
    for p in parts:
        w = words(p)
        out.append([len(q & w) / len(q) if q else 0.0 for q in qs])
    return out


def select(parts: list[str], scores: list[list[float]], budget: int) -> list[str]:
    """Her ölçüt için sırayla bir sonraki en benzer parça seçilir (ölçütler arasında dönerek), bütçe dolana kadar;
    seçilenler metindeki sırasıyla döner. scores: parça × ölçüt."""
    if not parts:
        return []
    nq = len(scores[0]) if scores else 0
    if not nq:
        return _fit(parts, range(len(parts)), budget)
    ranked = [sorted(range(len(parts)), key=lambda i: -scores[i][j]) for j in range(nq)]
    picked, used, pos = [], 0, [0] * nq
    while True:
        moved = False
        for j in range(nq):
            while pos[j] < len(parts) and ranked[j][pos[j]] in picked:
                pos[j] += 1
            if pos[j] >= len(parts):
                continue
            i = ranked[j][pos[j]]
            if used + len(parts[i]) > budget:
                continue
            picked.append(i)
            used += len(parts[i]) + 8
            moved = True
        if not moved:
            break
    return [parts[i] for i in sorted(picked)]


def _fit(parts: list[str], order, budget: int) -> list[str]:
    out, used = [], 0
    for i in order:
        if used + len(parts[i]) > budget:
            break
        out.append(parts[i])
        used += len(parts[i]) + 8
    return out
