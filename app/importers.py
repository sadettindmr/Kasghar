"""Metaveri dosyalarını içe aktarma. Desteklenen biçimler:

- BibTeX (.bib), RIS (.ris; Zotero, Mendeley, EndNote, Scopus, Embase/Ovid, Cochrane, ProQuest…)
- CSL JSON (.json; Zotero, Kasghar)
- PubMed / MEDLINE (.nbib, .txt: PubMed "Save > Format: PubMed")
- PubMed XML (.xml: PubMed "Save > Format: XML", EFetch)
- EndNote XML (.xml) ve EndNote / Refer etiketli (.enw)
- Web of Science düz metin (.txt: "Plain text file") ve sekmeyle ayrılmış (.txt: "Tab delimited")
- CSV / TSV (.csv, .tsv: Scopus, PubMed CSV, Web of Science, Kasghar ve sütun adları tanınan diğerleri)

Her biçim ortak bir sözlüğe dönüştürülür (sources/imported.py bu sözlüğü
"raw" olarak saklar ve özetler):

    {type (CSL), title, authors: [{family, given, literal}], year, month, day,
     container, volume, issue, pages, publisher, doi, pmid, pmcid, issn, isbn,
     url, abstract, keywords, language, key, format}
"""

from __future__ import annotations

import csv
import io
import json
import re
import xml.etree.ElementTree as ET

from bibtex import clean_text

# --------------------------------------------------------------------------- #
# Ortak yardımcılar
# --------------------------------------------------------------------------- #
BIB_TO_CSL = {
    "article": "article-journal", "inproceedings": "paper-conference",
    "conference": "paper-conference", "book": "book", "incollection": "chapter",
    "inbook": "chapter", "phdthesis": "thesis", "mastersthesis": "thesis",
    "techreport": "report", "proceedings": "book", "misc": "document",
    "online": "webpage", "unpublished": "manuscript",
}
RIS_TO_CSL = {
    "JOUR": "article-journal", "JFULL": "article-journal", "MGZN": "article-magazine",
    "CPAPER": "paper-conference", "CONF": "paper-conference", "BOOK": "book",
    "EDBOOK": "book", "CHAP": "chapter", "THES": "thesis", "RPRT": "report",
    "DATA": "dataset", "UNPB": "manuscript", "ENCYC": "entry", "STAND": "standard",
    "ELEC": "webpage", "GEN": "document",
}
MONTHS = {m: i for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}
_DOI = re.compile(r"10\.\d{4,9}/\S+", re.I)


def _doi(value: str | None) -> str | None:
    m = _DOI.search(value or "")
    return m.group(0).rstrip(".,;)]}>").lower() if m else None


def _split_name(name: str) -> dict:
    name = name.strip()
    if name.startswith("{") and name.endswith("}") and name.count("{") == 1:
        return {"literal": name[1:-1].strip()}  # kurum/ekip yazarı: {WHO Group}
    name = name.strip("{}")
    if not name:
        return {}
    if "," in name:
        family, _, given = name.partition(",")
        return {"family": family.strip(), "given": given.strip() or None}
    if " " not in name:
        return {"family": name}
    given, _, family = name.rpartition(" ")
    return {"family": family, "given": given}


def _int(value) -> int | None:
    m = re.search(r"\d{1,4}", str(value or ""))
    return int(m.group(0)) if m else None


def _month(value) -> int | None:
    if value is None:
        return None
    v = str(value).strip().lower()
    if v.isdigit():
        n = int(v)
        return n if 1 <= n <= 12 else None
    return MONTHS.get(v[:3])


def _clean(item: dict) -> dict:
    out = {k: v for k, v in item.items() if v not in (None, "", [], {})}
    for k in ("issn", "isbn", "keywords"):
        if out.get(k):
            out[k] = list(dict.fromkeys(out[k]))
    for k in ("title", "container", "abstract", "publisher"):
        if out.get(k):
            out[k] = clean_text(out[k])
    return out


# --------------------------------------------------------------------------- #
# BibTeX
# --------------------------------------------------------------------------- #
_ACCENTS = {"'": "\u0301", "`": "\u0300", "^": "\u0302", '"': "\u0308", "~": "\u0303",
            "=": "\u0304", ".": "\u0307", "u": "\u0306", "v": "\u030c", "H": "\u030b",
            "c": "\u0327", "k": "\u0328"}
_SPECIAL = {r"\i": "ı", r"\o": "ø", r"\O": "Ø", r"\ss": "ß", r"\ae": "æ", r"\AE": "Æ",
            r"\l": "ł", r"\L": "Ł", r"\aa": "å", r"\AA": "Å", r"\oe": "œ"}


def latex_to_text(s: str) -> str:
    import unicodedata
    s = re.sub(r"\\([%&$#_{}])", r"\1", s)
    s = s.replace(r"\textasciitilde{}", "~").replace(r"\textasciicircum{}", "^")
    s = s.replace(r"\textbackslash{}", "\\").replace("--", "–").replace("~", " ")

    def accent(m):
        mark, slash, letter = m.group(1), m.group(2) or m.group(4), m.group(3) or m.group(5)
        if slash:  # \'{\i} -> í
            letter = "i" if letter in ("i", "j") else _SPECIAL.get("\\" + letter, letter)
        return unicodedata.normalize("NFC", letter + _ACCENTS[mark])
    s = re.sub(r"\\([`'^\"~=.uvHck])\s*(?:\{\s*(\\?)(\w)\s*\}|(\\?)(\w))", accent, s)
    for k, v in _SPECIAL.items():
        s = re.sub(re.escape(k) + r"(?![a-zA-Z])\s*", v, s)
    s = re.sub(r"\\(emph|textit|textbf|textsc|mathrm|text)\s*", "", s)
    return re.sub(r"\s+", " ", s.replace("{", "").replace("}", "")).strip()


def _bib_value(text: str, i: int) -> tuple[str, int]:
    """i konumundaki alan değerini (süslü parantezli, tırnaklı veya düz; # ile
    birleştirilmiş olabilir) okur."""
    parts = []
    while True:
        while i < len(text) and text[i].isspace():
            i += 1
        if i < len(text) and text[i] in "{\"":
            close = "}" if text[i] == "{" else '"'
            depth, j = 0, i
            while j < len(text):
                ch = text[j]
                if ch == "\\":
                    j += 2
                    continue
                if text[i] == "{":
                    depth += ch == "{"
                    depth -= ch == "}"
                    if depth == 0:
                        break
                elif ch == '"' and j > i and depth == 0:
                    break
                elif ch == "{":
                    depth += 1
                elif ch == "}":
                    depth -= 1
                j += 1
            parts.append(text[i + 1:j])
            i = j + 1
        else:
            m = re.compile(r"[^,}\s#]+").match(text, i)
            parts.append(m.group(0) if m else "")
            i = m.end() if m else i
        while i < len(text) and text[i].isspace():
            i += 1
        if i < len(text) and text[i] == "#":
            i += 1
            continue
        return "".join(parts), i


def parse_bibtex(text: str) -> list[dict]:
    items = []
    for m in re.finditer(r"@\s*(\w+)\s*[{(]", text):
        kind = m.group(1).lower()
        if kind in ("comment", "string", "preamble"):
            continue
        i = m.end()
        km = re.compile(r"\s*([^,\s]*)\s*,").match(text, i)
        if not km:
            continue
        key, i = km.group(1), km.end()
        fields = {}
        while i < len(text):
            fm = re.compile(r"\s*([\w:.+-]+)\s*=").match(text, i)
            if not fm:
                break
            value, i = _bib_value(text, fm.end())
            fields[fm.group(1).lower()] = value
            em = re.compile(r"\s*,?").match(text, i)
            i = em.end()
            if i < len(text) and text[i] in "})":
                break
        f = {k: latex_to_text(v) for k, v in fields.items()}
        authors = [_split_name(a) for a in re.split(r"\s+and\s+", fields.get("author", "")) if a.strip()]
        authors = [{"literal": latex_to_text(a["literal"])} if a.get("literal") else
                   {"family": latex_to_text(a["family"]),
                    "given": latex_to_text(a["given"]) if a.get("given") else None}
                   for a in authors if a]
        items.append(_clean({
            "format": "bibtex", "key": key, "bibtex_type": kind,
            "type": BIB_TO_CSL.get(kind, "document"),
            "title": f.get("title"), "authors": authors,
            "year": _int(f.get("year") or f.get("date")), "month": _month(f.get("month")),
            "container": f.get("journal") or f.get("journaltitle") or f.get("booktitle"),
            "volume": f.get("volume"), "issue": f.get("number") or f.get("issue"),
            "pages": (f.get("pages") or "").replace("–", "-") or None,
            "publisher": f.get("publisher") or f.get("school") or f.get("institution"),
            "doi": _doi(f.get("doi")), "pmid": f.get("pmid"), "pmcid": f.get("pmcid"),
            "issn": [x.strip() for x in re.split(r"[,;]", f.get("issn", "")) if x.strip()],
            "isbn": [x.strip() for x in re.split(r"[,;]", f.get("isbn", "")) if x.strip()],
            "url": f.get("url"), "abstract": f.get("abstract"),
            "keywords": [x.strip() for x in re.split(r"[,;]", f.get("keywords", "")) if x.strip()],
            "language": f.get("language") or f.get("langid"),
        }))
    return items


# --------------------------------------------------------------------------- #
# RIS
# --------------------------------------------------------------------------- #
def parse_ris(text: str) -> list[dict]:
    items, cur = [], None
    last = None
    for line in text.splitlines():
        m = re.match(r"^([A-Z][A-Z0-9])  -\s?(.*)$", line.rstrip())
        if not m:
            # bazı dışa aktarıcılar uzun özetleri etiketsiz devam satırlarıyla yazar
            if cur is not None and last and line.strip() and last in cur and isinstance(cur[last], str):
                cur[last] += " " + line.strip()
            continue
        tag, value = m.group(1), m.group(2).strip()
        if tag == "TY":
            cur = {"_type": value, "AU": [], "KW": [], "SN": []}
            continue
        if cur is None:
            continue
        if tag == "ER":
            items.append(_ris_item(cur))
            cur = None
        elif tag in ("AU", "A1"):
            cur["AU"].append(value)
            last = None
        elif tag in ("KW", "SN"):
            cur[tag].append(value)
        else:
            cur.setdefault(tag, value)
            last = tag
    if cur:
        items.append(_ris_item(cur))
    return items


def _ris_item(r: dict) -> dict:
    date = r.get("DA") or r.get("PY") or r.get("Y1") or ""
    parts = [p for p in re.split(r"[/-]", date) if p]
    sp, ep = r.get("SP"), r.get("EP")
    issn = [s for s in r["SN"] if re.match(r"^\d{4}-?\d{3}[\dXx]$", s)]
    isbn = [s for s in r["SN"] if s not in issn]
    return _clean({
        "format": "ris", "key": r.get("ID"), "type": RIS_TO_CSL.get(r["_type"], "document"),
        "title": r.get("TI") or r.get("T1"), "authors": [_split_name(a) for a in r["AU"]],
        "year": _int(parts[0]) if parts else None,
        "month": _month(parts[1]) if len(parts) > 1 else None,
        "container": r.get("T2") or r.get("JO") or r.get("JF") or r.get("BT"),
        "volume": r.get("VL"), "issue": r.get("IS"),
        "pages": f"{sp}-{ep}" if sp and ep else sp,
        "publisher": r.get("PB"), "doi": _doi(r.get("DO") or r.get("M3")),
        "pmid": r.get("AN") if (r.get("AN") or "").isdigit() else None,
        "issn": issn, "isbn": isbn, "url": r.get("UR"),
        "abstract": r.get("AB") or r.get("N2"), "keywords": r["KW"], "language": r.get("LA"),
    })


# --------------------------------------------------------------------------- #
# CSL JSON
# --------------------------------------------------------------------------- #
def parse_csljson(text: str) -> list[dict]:
    data = json.loads(text)
    if isinstance(data, dict):
        data = data.get("items") or [data]
    items = []
    for c in data:
        if not isinstance(c, dict):
            continue
        parts = ((c.get("issued") or {}).get("date-parts") or [[None]])[0] or [None]
        authors = []
        for a in c.get("author") or []:
            if a.get("family"):
                authors.append({"family": a["family"], "given": a.get("given")})
            elif a.get("literal"):
                authors.append({"literal": a["literal"]})
        items.append(_clean({
            "format": "csljson", "key": c.get("id") if isinstance(c.get("id"), str) else None,
            "type": c.get("type") or "document", "title": c.get("title"), "authors": authors,
            "year": _int(parts[0]), "month": _month(parts[1]) if len(parts) > 1 else None,
            "day": _int(parts[2]) if len(parts) > 2 else None,
            "container": c.get("container-title"), "volume": c.get("volume"),
            "issue": c.get("issue"), "pages": c.get("page"), "publisher": c.get("publisher"),
            "doi": _doi(c.get("DOI")), "pmid": c.get("PMID"), "pmcid": c.get("PMCID"),
            "issn": [x.strip() for x in str(c.get("ISSN") or "").split(",") if x.strip()],
            "isbn": [x.strip() for x in str(c.get("ISBN") or "").split(",") if x.strip()],
            "url": c.get("URL"), "abstract": c.get("abstract"),
            "keywords": [x.strip() for x in str(c.get("keyword") or "").split(",") if x.strip()],
            "language": c.get("language"),
        }))
    return items


# --------------------------------------------------------------------------- #
# PubMed / MEDLINE (.nbib) ve Web of Science düz metin: etiketli satırlar
# --------------------------------------------------------------------------- #
MEDLINE_TYPES = {"journal article": "article-journal", "review": "article-journal",
                 "preprint": "article", "book": "book", "book chapter": "chapter"}


def _tagged_records(text: str, tag_re: str, cont_prefix: str, start_tag: str, end_tag: str | None):
    """Etiketli kayıtları [(etiket, değer)] listelerine böler; devam satırları önceki değere eklenir."""
    records, cur, last = [], None, None
    for raw in text.splitlines():
        line = raw.rstrip()
        m = re.match(tag_re, line)
        if m:
            tag, value = m.group(1).strip(), (m.group(2) or "").strip()
            if tag == start_tag:
                if cur:
                    records.append(cur)
                cur = []
            if cur is None:
                continue
            if end_tag and tag == end_tag:
                records.append(cur)
                cur, last = None, None
                continue
            cur.append([tag, value])
            last = cur[-1]
        elif line.startswith(cont_prefix) and line.strip() and last is not None and cur is not None:
            last[1] += " " + line.strip()
        elif not line.strip() and cur and not end_tag:
            records.append(cur)
            cur, last = None, None
    if cur:
        records.append(cur)
    return records


def _multi(rec, *tags):
    return [v for t, v in rec if t in tags]


def _first(rec, *tags):
    for tag in tags:
        for t, v in rec:
            if t == tag and v:
                return v
    return None


def parse_medline(text: str) -> list[dict]:
    items = []
    for rec in _tagged_records(text, r"^([A-Z]{2,4})\s*- (.*)$", "      ", "PMID", None):
        fau = _multi(rec, "FAU") or _multi(rec, "AU")
        authors = [_split_name(a) for a in fau]
        authors += [{"literal": c} for c in _multi(rec, "CN")]
        dp = _first(rec, "DP") or ""
        ids = _multi(rec, "AID", "LID")
        doi = next((_doi(x) for x in ids if "[doi]" in x), None)
        pts = [p.lower() for p in _multi(rec, "PT")]
        ctype = next((MEDLINE_TYPES[p] for p in pts if p in MEDLINE_TYPES), "article-journal")
        pmc = _first(rec, "PMC")
        items.append(_clean({
            "format": "medline", "type": ctype, "title": (_first(rec, "TI", "BTI") or "").rstrip("."),
            "authors": authors, "year": _int(dp), "month": _month(dp.split(" ")[1]) if len(dp.split(" ")) > 1 else None,
            "container": _first(rec, "JT", "TA"), "volume": _first(rec, "VI"), "issue": _first(rec, "IP"),
            "pages": _first(rec, "PG"), "publisher": _first(rec, "PB"), "doi": doi,
            "pmid": _first(rec, "PMID"), "pmcid": pmc,
            "issn": [re.sub(r"\s*\(.*\)$", "", x) for x in _multi(rec, "IS")],
            "isbn": _multi(rec, "ISBN"), "abstract": _first(rec, "AB"),
            "keywords": [k.lstrip("*") for k in _multi(rec, "MH", "OT")],
            "language": _first(rec, "LA"), "publication_types": _multi(rec, "PT"),
        }))
    return items


WOS_TYPES = {"J": "article-journal", "B": "book", "S": "chapter", "P": "patent", "C": "paper-conference"}


def _wos_item(get, many) -> dict:
    af = many("AF") or many("AU")
    sp, ep = get("BP"), get("EP")
    return _clean({
        "format": "wos", "type": WOS_TYPES.get((get("PT") or "J")[:1], "article-journal"),
        "title": get("TI"), "authors": [_split_name(a) for a in af],
        "year": _int(get("PY")), "month": _month((get("PD") or "")[:3]),
        "container": get("SO"), "volume": get("VL"), "issue": get("IS"),
        "pages": f"{sp}-{ep}" if sp and ep else (sp or get("AR")), "publisher": get("PU"),
        "doi": _doi(get("DI")), "pmid": get("PM"), "issn": [x for x in (get("SN"), get("EI")) if x],
        "isbn": [x for x in (get("BN"),) if x], "abstract": get("AB"),
        "keywords": many("DE") + many("ID"), "language": get("LA"), "key": get("UT"),
        "publication_types": [x.strip() for x in (get("DT") or "").split(";") if x.strip()],
    })


def parse_wos(text: str) -> list[dict]:
    items = []
    for rec in _tagged_records(text, r"^([A-Z][A-Z0-9])(?: (.*))?$", "   ", "PT", "ER"):
        def get(tag, rec=rec):
            vals = _multi(rec, tag)
            return " ".join(vals) if vals else None

        def many(tag, rec=rec):
            out = []
            for v in _multi(rec, tag):
                out += [x.strip() for x in re.split(r";\s*|\s{2,}", v) if x.strip()] if tag in ("DE", "ID") else [v]
            return out
        items.append(_wos_item(get, many))
    return items


# --------------------------------------------------------------------------- #
# EndNote / Refer etiketli (.enw)
# --------------------------------------------------------------------------- #
ENW_TYPES = {"journal article": "article-journal", "book": "book", "book section": "chapter",
             "conference proceedings": "paper-conference", "conference paper": "paper-conference",
             "thesis": "thesis", "report": "report", "electronic article": "article-journal",
             "web page": "webpage", "dataset": "dataset"}


def parse_enw(text: str) -> list[dict]:
    items = []
    for rec in _tagged_records(text, r"^(%[0-9A-Z@!#$&()*+^>~?])\s(.*)$", "", "%0", None):
        g = lambda t, rec=rec: _first(rec, t)
        sp = g("%P")
        items.append(_clean({
            "format": "enw", "type": ENW_TYPES.get((g("%0") or "").lower(), "document"),
            "title": g("%T"), "authors": [_split_name(a) for a in _multi(rec, "%A")],
            "year": _int(g("%D")), "container": g("%J") or g("%B"), "volume": g("%V"),
            "issue": g("%N"), "pages": sp, "publisher": g("%I"), "doi": _doi(g("%R")),
            "pmid": g("%M") if (g("%M") or "").isdigit() else None,
            "issn": [x for x in (g("%@"),) if x], "url": g("%U"), "abstract": g("%X"),
            "keywords": [k.strip() for v in _multi(rec, "%K") for k in re.split(r"[;\n]", v) if k.strip()],
            "language": g("%G"),
        }))
    return items


# --------------------------------------------------------------------------- #
# XML: PubMed (PubmedArticleSet) ve EndNote XML (<xml><records>)
# --------------------------------------------------------------------------- #
def parse_pubmed_xml(text: str) -> list[dict]:
    from sources.pubmed import PubMedSource, parse_efetch
    src = PubMedSource()
    items = []
    for raw in parse_efetch(text.encode("utf-8")):
        m = src.summarize(raw)
        items.append(_clean({
            "format": "pubmed-xml", "type": m.get("csl_type") or "article-journal", "title": m.get("title"),
            "authors": [{"literal": c["name"]} if c.get("name") else {"family": c.get("family"), "given": c.get("given")}
                        for c in m.get("creators") or []],
            "year": m.get("year"), "container": m.get("container"), "volume": m.get("volume"),
            "issue": m.get("issue"), "pages": m.get("pages"), "publisher": m.get("publisher"),
            "doi": _doi(m.get("doi")), "pmid": m.get("pmid"), "pmcid": m.get("pmcid"),
            "issn": m.get("issn") or [], "isbn": m.get("isbn") or [], "abstract": m.get("abstract"),
            "keywords": m.get("subjects") or [], "language": m.get("language"),
        }))
    return items


ENX_TYPES = {"17": "article-journal", "6": "book", "5": "chapter", "10": "paper-conference",
             "47": "paper-conference", "32": "thesis", "27": "report", "12": "webpage", "59": "dataset"}


def parse_endnote_xml(text: str) -> list[dict]:
    root = ET.fromstring(text.encode("utf-8"))
    tx = lambda e: re.sub(r"\s+", " ", "".join(e.itertext())).strip() if e is not None else None
    items = []
    for r in root.iter("record"):
        f = lambda path, r=r: tx(r.find(path))
        rt = r.find("ref-type")
        dates = f("dates/year")
        items.append(_clean({
            "format": "endnote-xml", "type": ENX_TYPES.get((rt.text or "").strip() if rt is not None else "", "document"),
            "title": f("titles/title"), "authors": [_split_name(tx(a)) for a in r.findall("contributors/authors/author") if tx(a)],
            "year": _int(dates), "container": f("titles/secondary-title") or f("periodical/full-title"),
            "volume": f("volume"), "issue": f("number"), "pages": f("pages"), "publisher": f("publisher"),
            "doi": _doi(f("electronic-resource-num")), "pmid": (f("accession-num") or "") if (f("accession-num") or "").isdigit() else None,
            "issn": [x for x in (f("isbn"),) if x and re.match(r"^\d{4}-?\d{3}[\dXx]$", x)],
            "isbn": [x for x in (f("isbn"),) if x and not re.match(r"^\d{4}-?\d{3}[\dXx]$", x)],
            "url": f("urls/related-urls/url"), "abstract": f("abstract"),
            "keywords": [tx(k) for k in r.findall("keywords/keyword") if tx(k)], "language": f("language"),
        }))
    return items


def parse_xml(text: str) -> list[dict]:
    head = text[:3000]
    if "PubmedArticle" in head or "PubmedBookArticle" in head:
        return parse_pubmed_xml(text)
    try:
        return parse_endnote_xml(text)
    except ET.ParseError as e:
        raise ValueError(f"XML dosyası okunamadı: {e}") from None


# --------------------------------------------------------------------------- #
# CSV / TSV (Scopus, PubMed CSV, Web of Science sekmeli, Kasghar CSV ve benzerleri)
# --------------------------------------------------------------------------- #
CSV_COLUMNS = {  # alan: sütun adları (küçük harf); ilk dolu olan kullanılır
    "title": ["title", "article title", "ti", "document title", "başlık"],
    "authors_full": ["author full names", "af", "authors full names"],
    "authors": ["authors", "author", "au", "yazarlar", "creators"],
    "year": ["year", "publication year", "py", "yıl", "pubyear"],
    "container": ["source title", "journal/book", "journal", "so", "container", "dergi", "publication title", "secondary title"],
    "volume": ["volume", "vl", "cilt"], "issue": ["issue", "is", "number", "sayı"],
    "page_start": ["page start", "bp"], "page_end": ["page end", "ep"], "pages": ["pages", "page", "sayfa"],
    "doi": ["doi", "di"], "pmid": ["pubmed id", "pmid", "pm"], "pmcid": ["pmcid"],
    "abstract": ["abstract", "ab", "özet"], "publisher": ["publisher", "pu", "yayıncı"],
    "issn": ["issn", "sn"], "eissn": ["eissn", "ei"], "isbn": ["isbn", "bn"],
    "keywords": ["author keywords", "keywords", "de", "anahtar kelimeler", "konular", "subjects"],
    "keywords2": ["index keywords", "id", "mesh terms"],
    "language": ["language of original document", "language", "la", "dil"],
    "url": ["link", "url"], "type": ["document type", "dt", "type", "tür"],
}


def parse_csv(text: str) -> list[dict]:
    sample = text[:5000]
    delim = "\t" if sample.count("\t") > sample.count(",") else ","
    reader = csv.DictReader(io.StringIO(text), delimiter=delim)
    cols = {c.strip().lower().lstrip("﻿"): c for c in (reader.fieldnames or [])}
    pick = {k: next((cols[n] for n in names if n in cols), None) for k, names in CSV_COLUMNS.items()}
    if not pick["title"]:
        raise ValueError("CSV dosyasında başlık (Title) sütunu bulunamadı.")
    items = []
    for row in reader:
        g = lambda k, row=row: (row.get(pick[k]) or "").strip() if pick[k] else ""
        if not g("title"):
            continue
        names = g("authors_full") or g("authors")
        sep = ";" if ";" in names else ("," if names.count(",") > 1 and " and " not in names else " and ")
        authors = [_split_name(re.sub(r"\s*\(\d+\)$", "", a)) for a in names.split(sep) if a.strip()] if names else []
        sp, ep = g("page_start"), g("page_end")
        kw = [k.strip() for k in re.split(r";", g("keywords") + (";" + g("keywords2") if g("keywords2") else "")) if k.strip()]
        items.append(_clean({
            "format": "csv", "publication_types": [g("type")] if g("type") else [],
            "type": "article-journal" if not g("type") or re.search(r"article|review|letter|editorial", g("type").lower()) else
                    ("book" if g("type").lower() == "book" else "chapter" if "chapter" in g("type").lower() else
                     "paper-conference" if "conference" in g("type").lower() else "document"),
            "title": g("title"), "authors": authors, "year": _int(g("year")), "container": g("container"),
            "volume": g("volume"), "issue": g("issue"), "pages": f"{sp}-{ep}" if sp and ep else (sp or g("pages")),
            "publisher": g("publisher"), "doi": _doi(g("doi")), "pmid": g("pmid") if g("pmid").isdigit() else None,
            "pmcid": g("pmcid"), "issn": [x for x in (g("issn"), g("eissn")) if x], "isbn": [x for x in (g("isbn"),) if x],
            "url": g("url"), "abstract": g("abstract"), "keywords": kw, "language": g("language"),
        }))
    return items


PARSERS = {"bibtex": parse_bibtex, "ris": parse_ris, "csljson": parse_csljson, "medline": parse_medline,
           "wos": parse_wos, "enw": parse_enw, "xml": parse_xml, "csv": parse_csv}


def detect_format(filename: str, text: str) -> str | None:
    name = (filename or "").lower()
    head = text.lstrip()[:3000]
    if name.endswith((".bib", ".bibtex")):
        return "bibtex"
    if name.endswith(".json") or head.startswith(("[", "{")):
        return "csljson"
    if head.startswith("<") or name.endswith(".xml"):
        return "xml"
    if re.search(r"^TY  - ", head, re.M):
        return "ris"
    if re.search(r"^PMID- ?\d+", head, re.M):
        return "medline"
    if re.search(r"^(FN |VR |PT [A-Z]$)", head, re.M) and re.search(r"^ER\s*$", text, re.M):
        return "wos"
    if re.search(r"^%0 ", head, re.M):
        return "enw"
    first = head.splitlines()[0].lower() if head else ""
    if name.endswith((".csv", ".tsv")) or (("\t" in first or "," in first) and
                                           re.search(r"\b(title|ti|article title)\b", first)):
        return "csv"
    if "@" in text and re.search(r"@\s*\w+\s*[{(]", text):
        return "bibtex"
    return None


def parse(filename: str, data: bytes) -> tuple[str, list[dict]]:
    text = data.decode("utf-8-sig", errors="replace")
    fmt = detect_format(filename, text)
    if not fmt:
        raise ValueError("Dosya biçimi tanınamadı (BibTeX, RIS, CSL JSON, PubMed/MEDLINE, PubMed XML, EndNote XML/ENW, Web of Science veya CSV bekleniyor).")
    try:
        return fmt, PARSERS[fmt](text)
    except json.JSONDecodeError as e:
        raise ValueError(f"CSL JSON dosyası okunamadı: {e}") from None
    except (csv.Error, ET.ParseError) as e:
        raise ValueError(f"Dosya okunamadı: {e}") from None
