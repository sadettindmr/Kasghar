"""Veritabanındaki kayıtları dosya biçimlerine dönüştürür.

Biçimler: BibTeX (.bib), RIS (.ris; Zotero, Mendeley, EndNote), CSV (.csv;
Excel vb.) ve CSL JSON (.json; Zotero, Pandoc).

Girdi eser listesidir: her eser, temsilci kaydı başta olmak üzere aynı yayının
kayıtlarıdır (db.export_works). Her eser dosyada tek girdi olur; temsilci kaydın
eksik alanları (PMID, özet, konular…) diğer kayıtlardan tamamlanır. Kayıtlar
kaynağın ham verisinden yeniden özetlenir; eski kayıtlar da güncel alanlarla çıkar.
"""

from __future__ import annotations

import csv
import io
import json
import re
import time

import catalog
from sources import SOURCES

FORMATS = {
    # anahtar: (dosya uzantısı, MIME türü, ad)
    "bibtex": ("bib", "application/x-bibtex", "BibTeX"),
    "ris": ("ris", "application/x-research-info-systems", "RIS"),
    "csv": ("csv", "text/csv", "CSV"),
    "csljson": ("json", "application/vnd.citationstyles.csl+json", "CSL JSON"),
    "endnote": ("xml", "application/xml", "EndNote XML"),
    "enw": ("enw", "application/x-endnote-refer", "EndNote (.enw)"),
}
# EndNote başvuru türleri (XML ref-type numarası, .enw %0 adı)
EN_TYPES = {
    "article-journal": (17, "Journal Article"), "paper-conference": (47, "Conference Paper"),
    "book": (6, "Book"), "chapter": (5, "Book Section"), "thesis": (32, "Thesis"),
    "report": (27, "Report"), "dataset": (59, "Dataset"), "article": (17, "Journal Article"),
    "webpage": (12, "Web Page"),
}

RIS_TYPES = {
    "article-journal": "JOUR", "paper-conference": "CPAPER", "book": "BOOK",
    "chapter": "CHAP", "thesis": "THES", "report": "RPRT", "dataset": "DATA",
    "article": "UNPB", "entry": "ENCYC", "standard": "STAND",
}

CSV_COLUMNS = [
    ("title", "Başlık"), ("authors", "Yazarlar"), ("year", "Yıl"),
    ("published", "Yayın tarihi"), ("container", "Yayın"), ("type_label", "Tür"),
    ("language", "Dil"), ("volume", "Cilt"), ("issue", "Sayı"), ("pages", "Sayfa"),
    ("publisher", "Yayıncı"), ("doi", "DOI"), ("pmid", "PMID"), ("pmcid", "PMCID"), ("url", "URL"), ("issn", "ISSN"),
    ("isbn", "ISBN"), ("subjects", "Konular"), ("tags", "Etiketler"), ("cited_by", "Atıf sayısı"),
    ("abstract", "Özet"), ("citation_key", "Atıf anahtarı"), ("source", "Kaynak"),
    ("added", "Eklenme"),
]


def _summary(work: list[dict]) -> dict:
    """Eserin birleştirilmiş özeti (temsilci kayıt esas alınır)."""
    meta = catalog.merge_meta([catalog.export_meta(row) for row in work])
    for field, value in (work[0].get("edits") or {}).items():  # elle düzeltmeler
        catalog.apply_edit(meta, field, value)
    return meta


def _keywords(meta: dict) -> list[str]:
    """Anahtar kelimeler: kaynağın konu terimleri ve kullanıcı etiketleri (yinelenmeden)."""
    return list(dict.fromkeys((meta.get("subjects") or []) + (meta.get("tags") or [])))


def _creators(meta: dict) -> list[dict]:
    if meta.get("creators"):
        return meta["creators"]
    # Eski özetlerde yalnızca "Ad Soyad" vardır: son sözcük soyadı sayılır
    out = []
    for name in meta.get("authors") or []:
        given, _, family = name.rpartition(" ")
        out.append({"family": family, "given": given or None, "name": None})
    return out


def _date_parts(meta: dict) -> list[int] | None:
    if meta.get("published"):
        return [int(x) for x in meta["published"].split("-")]
    return [meta["year"]] if meta.get("year") else None


# 3.2.1 biçimler eser eser üretilir (render_iter): büyük dışa aktarma parça parça okunup dosyaya akıtılır; eskiden bütün
# eserler ve dosyanın tamamı bellekte kuruluyordu (1,3 milyon eserde dakikalarca sürüp onlarca GB bellek istiyordu).
# Her biçim: (baş, öğe(eser, sıra) -> metin | None, ayraç, son(öğe sayısı)).

def _bibtex_parts(total: int):
    used: set[str] = set()

    def item(work, n):
        rep = work[0]
        source = SOURCES.get(rep["source"])
        if not source or rep.get("raw") is None:
            return None
        overrides = catalog.bibtex_overrides(_summary(work), edited=tuple(rep.get("edits") or ()))
        return source.to_bibtex(rep["raw"], used, overrides=overrides) + "\n"
    return (f"% Kasghar dışa aktarma: {total} kayıt, {time.strftime('%Y-%m-%d %H:%M')}\n\n", item, "",
            lambda n: "")


def _ris_item(work, n):
    row, m = work[0], _summary(work)
    lines = [("TY", RIS_TYPES.get(m.get("csl_type"), "GEN"))]
    add = lambda tag, value: value not in (None, "", []) and lines.append((tag, str(value)))
    add("TI", m.get("title"))
    for c in _creators(m):
        add("AU", ", ".join(filter(None, [c.get("family"), c.get("given")])) or c.get("name"))
    add("PY", m.get("year"))
    parts = _date_parts(m)
    if parts and len(parts) > 1:
        add("DA", "/".join(f"{n:02d}" if i else str(n) for i, n in enumerate(parts)) + "/")
    add("T2", m.get("container"))
    add("VL", m.get("volume"))
    add("IS", m.get("issue"))
    if m.get("pages"):
        sp, _, ep = str(m["pages"]).replace("--", "-").partition("-")
        add("SP", sp)
        add("EP", ep)
    add("PB", m.get("publisher"))
    for sn in (m.get("issn") or []) + (m.get("isbn") or []):
        add("SN", sn)
    add("DO", m.get("doi"))
    add("UR", m.get("url"))
    add("LA", m.get("language"))
    for kw in _keywords(m):  # konular ve kullanıcı etiketleri (Zotero'da etiket olur)
        add("KW", kw)
    add("AB", m.get("abstract"))
    add("ID", row.get("citation_key"))
    lines.append(("ER", ""))
    return "\r\n".join(f"{tag}  - {value}" for tag, value in lines)


def _csv_row(values) -> str:
    buf = io.StringIO()
    csv.writer(buf).writerow(values)
    return buf.getvalue()


def _csv_item(work, n):
    row, m = work[0], _summary(work)
    m.update(citation_key=row.get("citation_key"),
             source=", ".join(dict.fromkeys(r["source"] for r in work)),
             added=row["created_at"].strftime("%Y-%m-%d %H:%M"))
    return _csv_row(["; ".join(v) if isinstance(v := m.get(key), list) else ("" if v is None else v)
                     for key, _ in CSV_COLUMNS])


def _csljson_item(work, n):
    row, m = work[0], _summary(work)
    item = {"id": row.get("citation_key") or f"kasghar-{row['id']}",
            "type": m.get("csl_type") or "document"}
    names = []
    for c in _creators(m):
        names.append({"family": c["family"], "given": c.get("given")} if c.get("family")
                     else {"literal": c.get("name")})
    fields = {
        "title": m.get("title"), "author": names or None,
        "issued": {"date-parts": [p]} if (p := _date_parts(m)) else None,
        "container-title": m.get("container"), "volume": m.get("volume"),
        "issue": m.get("issue"), "page": m.get("pages"), "publisher": m.get("publisher"),
        "DOI": m.get("doi"), "URL": m.get("url"), "PMID": m.get("pmid"), "PMCID": m.get("pmcid"),
        "ISSN": ", ".join(m.get("issn") or []) or None,
        "ISBN": ", ".join(m.get("isbn") or []) or None,
        "language": m.get("language"), "abstract": m.get("abstract"),
        "keyword": ", ".join(_keywords(m)) or None,
    }
    item.update({k: v for k, v in fields.items() if v not in (None, "", [])})
    # json.dumps(liste, indent=2) ile aynı metin: her öğe iki boşluk içeride
    return "\n" + "\n".join("  " + line for line in json.dumps(item, ensure_ascii=False, indent=2).split("\n"))


def _endnote_item(work, n):
    """EndNote XML (File > Import > EndNote generated XML)."""
    from xml.sax.saxutils import escape as x

    def tag(name, value):
        return f"<{name}><style face=\"normal\" font=\"default\" size=\"100%\">{x(str(value))}</style></{name}>" if value not in (None, "") else ""
    row, m = work[0], _summary(work)
    num, name = EN_TYPES.get(m.get("csl_type"), (13, "Generic"))
    authors = "".join(tag("author", ", ".join(filter(None, [c.get("family"), c.get("given")])) or c.get("name"))
                      for c in _creators(m))
    return (f'<record><database name="Kasghar">Kasghar</database><source-app name="Kasghar">Kasghar</source-app>'
            f'<rec-number>{n}</rec-number><ref-type name="{name}">{num}</ref-type>'
            f'<contributors><authors>{authors}</authors></contributors>'
            f'<titles>{tag("title", m.get("title"))}{tag("secondary-title", m.get("container"))}</titles>'
            f'<pages>{x(str(m.get("pages") or ""))}</pages>'
            f'{tag("volume", m.get("volume"))}{tag("number", m.get("issue"))}'
            f'<keywords>{"".join(tag("keyword", k) for k in _keywords(m))}</keywords>'
            f'<dates>{tag("year", m.get("year"))}</dates>{tag("publisher", m.get("publisher"))}'
            f'{tag("isbn", ", ".join((m.get("issn") or []) + (m.get("isbn") or [])))}'
            f'{tag("accession-num", m.get("pmid"))}{tag("electronic-resource-num", m.get("doi"))}'
            f'{tag("abstract", m.get("abstract"))}{tag("language", m.get("language"))}'
            f'<urls><related-urls>{tag("url", m.get("url"))}</related-urls></urls>'
            f'{tag("label", row.get("citation_key"))}</record>')


def _enw_item(work, n):
    """EndNote / Refer etiketli biçim (.enw)."""
    row, m = work[0], _summary(work)
    lines = [f"%0 {EN_TYPES.get(m.get('csl_type'), (13, 'Generic'))[1]}"]
    add = lambda tag, value: value not in (None, "", []) and lines.append(f"{tag} {value}")
    for c in _creators(m):
        add("%A", ", ".join(filter(None, [c.get("family"), c.get("given")])) or c.get("name"))
    add("%T", m.get("title"))
    add("%J", m.get("container"))
    add("%D", m.get("year"))
    add("%V", m.get("volume"))
    add("%N", m.get("issue"))
    add("%P", m.get("pages"))
    add("%I", m.get("publisher"))
    add("%@", ", ".join((m.get("issn") or []) + (m.get("isbn") or [])))
    add("%R", m.get("doi"))
    add("%M", m.get("pmid"))
    add("%U", m.get("url"))
    add("%G", m.get("language"))
    for kw in _keywords(m):
        add("%K", kw)
    add("%X", (m.get("abstract") or "").replace("\n", " "))
    add("%F", row.get("citation_key"))
    return "\r\n".join(lines)


def _parts(fmt: str, total: int):
    if fmt == "bibtex":
        return _bibtex_parts(total)
    return {"ris": ("", _ris_item, "\r\n\r\n", lambda n: "\r\n"),
            "csv": ("\ufeff" + _csv_row([label for _, label in CSV_COLUMNS]), _csv_item, "", lambda n: ""),
            "csljson": ("[", _csljson_item, ",", lambda n: "\n]" if n else "]"),
            "endnote": ('<?xml version="1.0" encoding="UTF-8"?><xml><records>', _endnote_item, "",
                        lambda n: "</records></xml>"),
            "enw": ("", _enw_item, "\r\n\r\n", lambda n: "\r\n")}[fmt]


def render_iter(fmt: str, chunks, total: int):
    """Biçimin metni parça parça (chunks: eser listeleri; total: başlıktaki sayı)."""
    head, item, sep, tail = _parts(fmt, total)
    yield head
    n = 0
    for works in chunks:
        out = []
        for work in works:
            s = item(work, n + 1)
            if s is None:
                continue
            out.append(sep + s if n else s)
            n += 1
        if out:
            yield "".join(out)
    yield tail(n)


def summaries(works: list[list[dict]]) -> list[dict]:
    """Kaynakça için eser özetleri (birleştirilmiş, elle düzeltmeler uygulanmış)."""
    return [_summary(w) for w in works]


def render(fmt: str, works: list[list[dict]]) -> str:
    return "".join(render_iter(fmt, [works], len(works)))


def filename(fmt: str, label: str | None = None) -> str:
    base = re.sub(r"\W+", "_", label or "").strip("_").lower()[:40]
    stamp = time.strftime("%Y%m%d-%H%M")
    return f"kasghar_{base + '_' if base else ''}{stamp}.{FORMATS[fmt][0]}"
