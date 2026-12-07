"""Dosyadan içe aktarılan kayıtlar (BibTeX, RIS, CSL JSON; bkz. importers.py).

Arama yapılabilen bir kaynak değildir (searchable = False); içe aktarılan kayıtlar
diğer kaynaklarınkilerle aynı tabloda tutulur, aynı esere bağlanır ve dışa aktarılır.
"""

from __future__ import annotations

import hashlib
import json

from bibtex import MONTHS, apply_overrides, bib_escape, make_key, render_entry
from sources.base import Source

CSL_TO_BIB = {
    "article-journal": "article", "article-magazine": "article", "paper-conference": "inproceedings",
    "book": "book", "chapter": "incollection", "thesis": "phdthesis", "report": "techreport",
}
TYPE_LABELS = {
    "article-journal": "Dergi makalesi", "article-magazine": "Dergi makalesi",
    "paper-conference": "Bildiri", "book": "Kitap", "chapter": "Kitap bölümü",
    "thesis": "Tez", "report": "Rapor", "dataset": "Veri seti", "manuscript": "Yayımlanmamış",
    "webpage": "Web sayfası", "entry": "Başvuru maddesi", "standard": "Standart",
}


PT_LABELS = [("preprint", "Ön baskı (preprint)"), ("systematic review", "Sistematik derleme"),
             ("meta-analysis", "Meta-analiz"), ("randomized controlled trial", "Randomize kontrollü çalışma"),
             ("review", "Derleme"), ("case reports", "Olgu sunumu"), ("editorial", "Editöryal"),
             ("letter", "Mektup"), ("retracted publication", "Geri çekilmiş yayın"),
             ("published erratum", "Düzeltme (erratum)")]


class ImportedSource(Source):
    id = "import"
    type_terms = {**{f"CSL: {k}": v for k, v in TYPE_LABELS.items()}, "CSL: (diğerleri)": "Diğer",
                  **{f"PubMed PT: {pt}": lbl for pt, lbl in PT_LABELS}}
    type_note = ("Dosyadaki tür CSL türüne çevrilir (BibTeX, RIS TY, EndNote, WoS PT); PubMed/MEDLINE "
                 "dosyalarında yayın türleri (PT) önceliklidir.")
    name = "Dosyadan içe aktarma"
    abbr = "İÇ"
    description = ("BibTeX, RIS, CSL JSON, PubMed/MEDLINE, PubMed XML, EndNote, Web of Science veya CSV "
                   "dosyasından içe aktarılan kayıtlar.")
    searchable = False
    access_note = ""
    common_options = ()

    def summarize(self, item):
        authors, creators = [], []
        for a in item.get("authors") or []:
            if a.get("family"):
                authors.append(" ".join(x for x in (a.get("given"), a["family"]) if x))
                creators.append({"family": a["family"], "given": a.get("given"), "name": None})
            elif a.get("literal"):
                authors.append(a["literal"])
                creators.append({"family": None, "given": None, "name": a["literal"]})
        y, mo, d = item.get("year"), item.get("month"), item.get("day")
        published = (str(y) + (f"-{mo:02d}" if mo else "") + (f"-{d:02d}" if mo and d else "")) if y else None
        csl = item.get("type") or "document"
        label = TYPE_LABELS.get(csl, "Diğer")
        pts = {p.lower() for p in item.get("publication_types") or []}  # PubMed/MEDLINE PT
        for pt, lbl in PT_LABELS:
            if pt in pts:
                label = lbl
                break
        return {
            "title": item.get("title"), "authors": authors, "creators": creators,
            "year": y, "published": published, "container": item.get("container"),
            "entry_type": item.get("bibtex_type") if item.get("format") == "bibtex"
                          else CSL_TO_BIB.get(csl, "misc"),
            "type_label": label, "csl_type": csl,
            "language": item.get("language"), "doi": item.get("doi"), "url": item.get("url"),
            "publisher": item.get("publisher"), "volume": item.get("volume"),
            "issue": item.get("issue"), "pages": item.get("pages"),
            "issn": item.get("issn") or [], "isbn": item.get("isbn") or [],
            "subjects": item.get("keywords") or [], "abstract": item.get("abstract"),
            "cited_by": None, "pmid": item.get("pmid"), "pmcid": item.get("pmcid"),
        }

    def is_retracted(self, item):
        return any(p.lower() == "retracted publication" for p in item.get("publication_types") or [])

    def item_id(self, item):
        """DOI, PMID veya içerik özeti: aynı dosya tekrar içe aktarılırsa yinelenmez."""
        if item.get("doi"):
            return "doi:" + item["doi"].lower()
        if item.get("pmid"):
            return "pmid:" + str(item["pmid"])
        basis = {k: item.get(k) for k in ("title", "authors", "year", "container")}
        return "sha1:" + hashlib.sha1(json.dumps(basis, sort_keys=True).encode()).hexdigest()

    def to_bibtex(self, item, used_keys, overrides=None):
        m = self.summarize(item)
        fields = []

        def add(name, value, escape=True):
            if value not in (None, "", []):
                fields.append((name, bib_escape(str(value)) if escape else str(value)))

        names = []
        for a in item.get("authors") or []:
            if a.get("family"):
                names.append(bib_escape(f"{a['family']}, {a['given']}" if a.get("given") else a["family"]))
            elif a.get("literal"):
                names.append("{" + bib_escape(a["literal"]) + "}")
        fields.append(("author", " and ".join(names)))
        add("title", m["title"])
        entry = m["entry_type"] or "misc"
        add("journal" if entry == "article" else "booktitle" if entry in ("inproceedings", "incollection")
            else "howpublished", m["container"])
        add("publisher", m["publisher"])
        add("year", m["year"])
        if item.get("month"):
            fields.append(("month", MONTHS[item["month"] - 1]))
        add("volume", m["volume"])
        add("number", m["issue"])
        if m["pages"]:
            add("pages", m["pages"].replace("-", "--", 1) if "--" not in m["pages"] else m["pages"])
        add("issn", ", ".join(x for x in m["issn"] if x))
        add("isbn", ", ".join(x for x in m["isbn"] if x))
        add("doi", m["doi"], escape=False)
        add("pmid", m["pmid"], escape=False)
        add("pmcid", m["pmcid"], escape=False)
        add("url", m["url"], escape=False)
        add("keywords", ", ".join(x for x in m["subjects"] if x))
        add("abstract", m["abstract"])
        first = (item.get("authors") or [{}])[0]
        key = make_key(first.get("family") or first.get("literal"), m["year"], m["title"], used_keys)
        return render_entry(entry, key, apply_overrides(fields, overrides))
