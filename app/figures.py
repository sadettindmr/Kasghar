"""4.4.22 z. Makale yazımı: şekiller (PNG; matplotlib, Agg). Veri koddan gelir, yapay zekâ kullanılmaz.

Derleme: PRISMA 2020 akış şeması (Figure 1, 3a), dahil edilen çalışmaların yayın yılı (3b), ayırt edicilik (AUC /
C-istatistiği, veri çıkarımının "Discrimination measures" değerlerinden; 3f), yanlılık riski özeti (alan başına yüzde;
3g). Araştırma makalesi: kullanıcının yüklediği PNG / JPEG şekiller olduğu gibi.

Şekil girdisi tablo listesinde (bölüm → tablolar) {kind: "figure", fig, title, data, rows} olarak taşınır; rows atıf
numaralarını içeren etiketlerdir (dışa aktarmada yeniden numaralanır), PNG yalnızca dışa aktarmada çizilir (render)."""

from __future__ import annotations

import io
import re
import textwrap

DPI = 300
COLORS = {"low": "#2e9e44", "high": "#c0392b", "unclear": "#e6c229"}
LEVEL_EN = {"low": "Low", "high": "High", "unclear": "Unclear"}
REMOVED_EN = {"duplicates": "Duplicate records", "retracted": "Retracted publications and notices",
              "language": "Language (non-English)", "preprints": "Preprints", "date": "Outside the date range",
              "format": "Ineligible publication type", "search_sets": "Search set operations", "other": "Other reasons"}
IMAGE_MAGIC = {b"\x89PNG\r\n\x1a\n": "png", b"\xff\xd8\xff": "jpeg"}


def image_kind(data: bytes) -> str | None:
    return next((k for m, k in IMAGE_MAGIC.items() if data.startswith(m)), None)


def _plt():
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    plt.rcParams.update({"font.family": "DejaVu Sans", "font.size": 8, "axes.spines.top": False,
                         "axes.spines.right": False})
    return plt


def _png(fig) -> bytes:
    buf = io.BytesIO()
    fig.savefig(buf, format="png", dpi=DPI, bbox_inches="tight", facecolor="white")
    _plt().close(fig)
    return buf.getvalue()


def _n(v) -> str:
    return f"{int(v or 0):,}"


# --- derleme şekillerinin verisi -------------------------------------------------------------------------------------
def prisma_data(c: dict) -> dict:
    dbs = (c.get("identified") or {}).get("databases") or {}
    return {"identified": int((c.get("identified") or {}).get("total") or 0), "databases": dict(dbs),
            "removed": {k: int(v) for k, v in (c.get("removed_before") or {}).items() if v},
            "screened": int(c.get("records_screened") or 0), "screen_excluded": int(c.get("screening_excluded") or 0),
            "sought": int(c.get("sought") or 0), "not_retrieved": int(c.get("not_retrieved") or 0),
            "assessed": int(c.get("assessed") or 0), "ft_excluded": int(c.get("ft_excluded") or 0),
            "ft_reasons": {str(k): int(v) for k, v in (c.get("ft_reasons") or {}).items() if v},
            "included": int(c.get("included") or 0)}


_NUM = re.compile(r"(?<![\d.])(?:0?[.,]\d+|1(?:[.,]0+)?)(?![\d])")


def parse_auc(text: str | None) -> tuple[float, float | None, float | None] | None:
    """Metindeki ilk 0,5–1 arası değer (AUC / C) ve ardından gelen iki değer aralığı kapsıyorsa güven aralığı."""
    vals = []
    for m in _NUM.finditer(text or ""):
        try:
            v = float(m.group(0).replace(",", "."))
        except ValueError:
            continue
        if 0 <= v <= 1:
            vals.append(v)
    first = next((i for i, v in enumerate(vals) if v >= 0.5), None)
    if first is None:
        return None
    est = vals[first]
    lo, hi = (vals[first + 1:first + 3] + [None, None])[:2]
    if lo is None or hi is None or not lo <= est <= hi:
        lo = hi = None
    return est, lo, hi


def auc_rows(studies: list[dict], key: str = "discrimination") -> list[list[str]]:
    """studies: {n, label, values}. Satır: [etiket [n], est, lo, hi] (metin; atıf numarası etikette)."""
    out = []
    for s in studies:
        p = parse_auc((s.get("values") or {}).get(key))
        if p:
            out.append([f"{s['label']} [{s['n']}]", f"{p[0]:.3f}", "" if p[1] is None else f"{p[1]:.3f}",
                        "" if p[2] is None else f"{p[2]:.3f}"])
    return out


# --- çizim ------------------------------------------------------------------------------------------------------------
def _box(ax, x, y, w, h, text, fc="white", wrap=38, size=7):
    from matplotlib.patches import FancyBboxPatch
    ax.add_patch(FancyBboxPatch((x, y), w, h, boxstyle="round,pad=0.02,rounding_size=0.08", fc=fc, ec="#333",
                                lw=0.8))
    body = "\n".join(textwrap.fill(line, wrap) for line in text.split("\n"))
    ax.text(x + w / 2, y + h / 2, body, ha="center", va="center", fontsize=size, linespacing=1.25)


def _arrow(ax, x1, y1, x2, y2):
    ax.annotate("", xy=(x2, y2), xytext=(x1, y1), arrowprops={"arrowstyle": "-|>", "color": "#333", "lw": 0.8})


def prisma_png(d: dict) -> bytes:
    plt = _plt()
    fig, ax = plt.subplots(figsize=(7.2, 8.2))
    ax.set_xlim(0, 10)
    ax.set_ylim(0, 12)
    ax.axis("off")
    L, R, W = 1.1, 6.0, 3.9
    dbs = "\n".join(f"{k} (n = {_n(v)})" for k, v in d["databases"].items())
    ident = f"Records identified from databases (n = {_n(d['identified'])})" + (f":\n{dbs}" if dbs else "")
    removed = "Records removed before screening:\n" + ("\n".join(f"{REMOVED_EN.get(k, k)} (n = {_n(v)})"
                                                                 for k, v in d["removed"].items()) or "(n = 0)")
    reasons = "\n".join(f"{k} (n = {_n(v)})" for k, v in d["ft_reasons"].items())
    rows = [  # (y, sol metin, sağ metin)
        (10.0, ident, removed),
        (7.6, f"Records screened\n(n = {_n(d['screened'])})", f"Records excluded\n(n = {_n(d['screen_excluded'])})"),
        (5.6, f"Reports sought for retrieval\n(n = {_n(d['sought'])})",
         f"Reports not retrieved\n(n = {_n(d['not_retrieved'])})"),
        (3.6, f"Reports assessed for eligibility\n(n = {_n(d['assessed'])})",
         f"Reports excluded (n = {_n(d['ft_excluded'])})" + (f":\n{reasons}" if reasons else "")),
        (1.2, f"Studies included in review\n(n = {_n(d['included'])})", None)]
    hs = [1.7, 1.1, 1.1, 1.3, 1.1]
    for (y, left, right), h in zip(rows, hs):
        _box(ax, L, y, W, h, left)
        if right:
            rh = max(h, 0.28 * (right.count("\n") + 1) + 0.3)
            _box(ax, R, y + h / 2 - rh / 2, W, rh, right)
            _arrow(ax, L + W, y + h / 2, R, y + h / 2)
    for (y1, *_), (y2, *_), h2 in zip(rows, rows[1:], hs[1:]):
        _arrow(ax, L + W / 2, y1, L + W / 2, y2 + h2)
    for y, label in ((10.85, "Identification"), (6.6, "Screening"), (1.75, "Included")):
        ax.text(0.35, y, label, rotation=90, ha="center", va="center", fontsize=8, fontweight="bold", color="#1f4e79")
    return _png(fig)


def years_png(years: list[int]) -> bytes | None:
    ys = [int(y) for y in years if y]
    if not ys:
        return None
    plt = _plt()
    lo, hi = min(ys), max(ys)
    xs = list(range(lo, hi + 1))
    fig, ax = plt.subplots(figsize=(6.0, 2.8))
    ax.bar(xs, [ys.count(x) for x in xs], color="#1f4e79", width=0.7)
    ax.set_xlabel("Publication year")
    ax.set_ylabel("Included studies (n)")
    ax.set_xticks(xs if len(xs) <= 16 else xs[::max(1, len(xs) // 12)])
    ax.tick_params(axis="x", rotation=45 if len(xs) > 8 else 0)
    ax.yaxis.get_major_locator().set_params(integer=True)
    return _png(fig)


def auc_png(rows: list[list[str]]) -> bytes | None:
    pts = []
    for label, est, lo, hi in rows:
        pts.append((label, float(est), float(lo) if lo else None, float(hi) if hi else None))
    if len(pts) < 2:
        return None
    pts.sort(key=lambda p: p[1])
    plt = _plt()
    fig, ax = plt.subplots(figsize=(6.0, 0.6 + 0.28 * len(pts)))
    for i, (label, est, lo, hi) in enumerate(pts):
        if lo is not None:
            ax.plot([lo, hi], [i, i], color="#555", lw=0.9)
        ax.plot(est, i, "s", color="#1f4e79", ms=4)
    ax.set_yticks(range(len(pts)))
    ax.set_yticklabels([p[0] for p in pts])
    left = min([0.5] + [p[2] for p in pts if p[2] is not None] + [p[1] for p in pts])
    ax.set_xlim(max(0.0, left - 0.02), 1.0)
    ax.axvline(0.5, color="#999", lw=0.6, ls="--")
    ax.set_xlabel("AUC / C-statistic (95% CI where reported)")
    return _png(fig)


def rob_png(parts: list[dict]) -> bytes | None:
    """parts: [{label, rows: [(ad, {low, high, unclear})]}] — alan başına yüzde (yığılmış yatay çubuk)."""
    parts = [p for p in parts if p["rows"]]
    if not parts:
        return None
    plt = _plt()
    n_rows = sum(len(p["rows"]) for p in parts)
    fig, axes = plt.subplots(len(parts), 1, figsize=(6.4, 0.8 + 0.32 * n_rows + 0.4 * len(parts)), squeeze=False)
    for ax, p in zip(axes[:, 0], parts):
        names = [r[0] for r in p["rows"]][::-1]
        counts = [r[1] for r in p["rows"]][::-1]
        left = [0.0] * len(names)
        for lv in ("low", "unclear", "high"):
            vals = [100 * c.get(lv, 0) / max(1, sum(c.values())) for c in counts]
            ax.barh(names, vals, left=left, color=COLORS[lv], label=LEVEL_EN[lv], height=0.6)
            left = [a + b for a, b in zip(left, vals)]
        ax.set_xlim(0, 100)
        ax.set_title(p["label"], fontsize=8, loc="left")
        ax.set_xlabel("Studies (%)")
    axes[0, 0].legend(ncol=3, fontsize=7, loc="lower right", bbox_to_anchor=(1, 1.08), frameon=False)
    fig.tight_layout()
    return _png(fig)


def render(entry: dict) -> bytes | None:
    """Şekil girdisinin PNG'si (kullanıcının yüklediği görüntü olduğu gibi)."""
    kind, d = entry.get("fig"), entry.get("data") or {}
    if kind == "prisma":
        return prisma_png(d)
    if kind == "years":
        return years_png(d.get("years") or [])
    if kind == "auc":
        return auc_png(entry.get("rows") or [])
    if kind == "rob":
        return rob_png(d.get("parts") or [])
    if kind == "image":
        return entry.get("image")
    return None
