"""Biçimlendirilmiş kaynakça (APA 7, Vancouver, AMA, Harvard, IEEE, Chicago yazar-tarih).

Girdi export._summary ile birleştirilmiş eser özetleridir (elle düzeltmeler dahil). Çıktı düz
metin, HTML veya RTF'tir; RTF Word ve EndNote/Zotero ile açılabilir (italikler korunur).
EndNote'a kayıt olarak aktarmak için dışa aktarmadaki RIS, EndNote XML ve EndNote (.enw)
biçimleri kullanılır.
"""

from __future__ import annotations

import html
import re

STYLES = {
    "apa": "APA 7", "vancouver": "Vancouver", "ama": "AMA 11", "harvard": "Harvard",
    "ieee": "IEEE", "chicago": "Chicago (yazar-tarih)",
}
NUMBERED = {"vancouver", "ama", "ieee"}
I0, I1 = "\x01", "\x02"  # italik başlangıç / bitiş


def _it(text) -> str:
    return f"{I0}{text}{I1}" if text else ""


def _initials(given: str | None, dots=True, space=True) -> str:
    parts = [p for p in re.split(r"[\s.]+", given or "") if p]
    out = []
    for p in parts:
        sub = [x[0].upper() + ("." if dots else "") for x in p.split("-") if x]
        out.append("-".join(sub))
    return (" " if space and dots else "").join(out)


def _people(m: dict) -> list[dict]:
    out = []
    for c in m.get("creators") or []:
        if c.get("family"):
            out.append({"family": c["family"], "given": c.get("given") or ""})
        elif c.get("name"):
            out.append({"literal": c["name"]})
    if not out:
        for name in m.get("authors") or []:
            given, _, family = name.rpartition(" ")
            out.append({"family": family, "given": given})
    return out


def _name(p: dict, style: str) -> str:
    if p.get("literal"):
        return p["literal"]
    f, g = p["family"], p.get("given") or ""
    if style == "apa":
        return f"{f}, {_initials(g)}" if g else f
    if style in ("vancouver", "ama"):
        return f"{f} {_initials(g, dots=False, space=False)}".strip()
    if style == "harvard":
        return f"{f}, {_initials(g, space=False)}" if g else f
    if style == "ieee":
        return f"{_initials(g)} {f}".strip()
    return f"{f}, {g}".strip(", ")


def _authors(m: dict, style: str) -> str:
    ps = _people(m)
    if not ps:
        return ""
    names = [_name(p, style) for p in ps]
    if style == "apa":
        if len(names) > 20:
            return ", ".join(names[:19]) + ", … " + names[-1]
        return names[0] if len(names) == 1 else ", ".join(names[:-1]) + ", & " + names[-1]
    if style == "vancouver":
        return ", ".join(names[:6]) + (", et al" if len(names) > 6 else "")
    if style == "ama":
        return ", ".join(names[:3] if len(names) > 6 else names) + (", et al" if len(names) > 6 else "")
    if style == "harvard":
        return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]
    if style == "ieee":
        if len(names) > 6:
            return names[0] + " et al."
        return names[0] if len(names) == 1 else ", ".join(names[:-1]) + ", and " + names[-1]
    # chicago: ilk yazar Soyad, Ad; diğerleri Ad Soyad
    first = names[0]
    rest = [f"{p.get('given', '')} {p['family']}".strip() if not p.get("literal") else p["literal"] for p in ps[1:]]
    allp = [first] + rest
    if len(allp) > 10:
        return ", ".join(allp[:7]) + ", et al."
    return allp[0] if len(allp) == 1 else ", ".join(allp[:-1]) + ", and " + allp[-1]


def _pages(m: dict, dash="–") -> str:
    return str(m.get("pages") or "").replace("--", "-").replace("-", dash)


def entry(m: dict, style: str, n: int) -> str:
    a, y, t = _authors(m, style), m.get("year"), (m.get("title") or "").rstrip(".")
    j, v, i, pg, doi = m.get("container"), m.get("volume"), m.get("issue"), _pages(m), m.get("doi")
    if style == "apa":
        s = f"{a} ({y or 'n.d.'}). {t}."
        if j:
            s += f" {_it(j)}" + (f", {_it(v)}" if v else "") + (f"({i})" if i else "") + (f", {pg}" if pg else "") + "."
        return s + (f" https://doi.org/{doi}" if doi else "")
    if style in ("vancouver", "ama"):
        jj = _it(j) if style == "ama" else j
        s = f"{a}. {t}. {jj or ''}."
        s += f" {y or ''}" + (f";{v}" if v else "") + (f"({i})" if i else "") + (f":{pg}" if pg else "") + "."
        s = s.replace(" .", "").replace("..", ".")
        return (f"{n}. " if style == "vancouver" else f"{n}. ") + s + (f" doi:{doi}" if doi else "")
    if style == "harvard":
        s = f"{a} ({y or 'n.d.'}) ‘{t}’"
        if j:
            s += f", {_it(j)}" + (f", {v}" if v else "") + (f"({i})" if i else "") + (f", pp. {pg}" if pg else "")
        return s + "." + (f" doi:{doi}." if doi else "")
    if style == "ieee":
        s = f"[{n}] {a}, “{t},” " + (_it(j) if j else "")
        s += (f", vol. {v}" if v else "") + (f", no. {i}" if i else "") + (f", pp. {pg}" if pg else "") + (f", {y}" if y else "")
        return s + "." + (f" doi: {doi}." if doi else "")
    s = f"{a}. {y or 'n.d.'}. “{t}.”"
    if j:
        s += f" {_it(j)}" + (f" {v}" if v else "") + (f" ({i})" if i else "") + (f": {pg}" if pg else "") + "."
    return s + (f" https://doi.org/{doi}." if doi else "")


def _sort_key(m: dict):
    ps = _people(m)
    first = (ps[0].get("family") or ps[0].get("literal") or "") if ps else (m.get("title") or "")
    return (first.lower(), m.get("year") or 0, (m.get("title") or "").lower())


def build(metas: list[dict], style: str) -> list[str]:
    if style not in NUMBERED:
        metas = sorted(metas, key=_sort_key)
    return [entry(m, style, n) for n, m in enumerate(metas, 1)]


def _rtf_escape(text: str) -> str:
    out = []
    for ch in text.replace("\\", "\\\\").replace("{", "\\{").replace("}", "\\}"):
        out.append(ch if ord(ch) < 128 else f"\\u{ord(ch) if ord(ch) < 32768 else ord(ch) - 65536}?")
    return "".join(out)


def render(entries: list[str], fmt: str, style: str) -> str:
    if fmt == "txt":
        return "\r\n\r\n".join(e.replace(I0, "").replace(I1, "") for e in entries) + "\r\n"
    if fmt == "html":
        body = "\n".join(
            "<p>" + html.escape(e).replace(I0, "<i>").replace(I1, "</i>") + "</p>" for e in entries)
        return (f'<!doctype html><html><head><meta charset="utf-8"><title>Kaynakça ({STYLES[style]})</title>'
                '<style>body{font-family:"Times New Roman",serif;max-width:46em;margin:2em auto;line-height:1.6}'
                'p{padding-left:2em;text-indent:-2em;margin:0 0 .6em}</style></head><body>\n'
                f"{body}\n</body></html>\n")
    paras = []
    for e in entries:
        t = _rtf_escape(e).replace(I0, "{\\i ").replace(I1, "}")
        paras.append("\\pard\\li720\\fi-720\\sa120 " + t + "\\par")
    return "{\\rtf1\\ansi\\ansicpg1252\\deff0{\\fonttbl{\\f0 Times New Roman;}}\\f0\\fs24\n" + "\n".join(paras) + "\n}"


FORMATS = {"rtf": ("rtf", "application/rtf"), "html": ("html", "text/html"), "txt": ("txt", "text/plain")}
