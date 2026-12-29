"""Veritabanı araması için sorgu dili: mantıksal işleçler, tırnaklı ifadeler,
parantez, alan önekleri ve joker.

Örnekler:
    sepsis neonatal                  iki kelime birlikte aransın (boşluk = AND)
    sepsis OR septicemia             kelimelerden biri aransın (VEYA da kullanılabilir)
    sepsis NOT covid / sepsis -covid bu kelime hariç tutulsun (DEĞİL da kullanılabilir)
    "septic shock"                   ifade aynen aransın
    (sepsis OR sirs) AND child*      gruplama; * ile önek araması
    title:sepsis author:smith        alan önekleri (bkz. FIELDS)
    year:2016  year:2016-2018  year:>2017

Çıktı, records tablosu (takma adı r) üzerinde bir SQL koşulu ve parametreleridir.
İşleçler büyük harfle yazılmalıdır; küçük harfli "and" sıradan kelime sayılır.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

# Alan adı (ve Türkçe karşılığı) -> aranacak SQL ifadeleri. "fulltext" eserin tam
# metinlerinde arar.
FT_EXISTS = ("EXISTS (SELECT 1 FROM fulltexts ft JOIN records fr ON fr.id = ft.record_id "
             "WHERE fr.work_id = r.work_id AND ft.text ILIKE {p})")
FIELDS = {
    "title": ["r.title"],
    "author": ["r.authors"],
    "journal": ["r.container"],
    "doi": ["r.doi"],
    "abstract": ["r.meta->>'abstract'"],
    "keyword": ["r.meta->>'subjects'"],
    "pmid": ["r.meta->>'pmid'"],
    "fulltext": [FT_EXISTS],
    # kullanıcı etiketleri (eserin herhangi bir kaydındaki 'tags' düzeltmesi)
    "tag": ["EXISTS (SELECT 1 FROM record_edits te JOIN records tr ON tr.id = te.record_id "
            "WHERE tr.work_id = r.work_id AND te.field = 'tags' AND te.value::text ILIKE {p})"],
}
ALIASES = {"başlık": "title", "baslik": "title", "ti": "title",
           "yazar": "author", "au": "author",
           "dergi": "journal", "yayın": "journal", "yayin": "journal", "ta": "journal",
           "özet": "abstract", "ozet": "abstract", "ab": "abstract",
           "konu": "keyword", "kw": "keyword", "mesh": "keyword",
           "tam": "fulltext", "tammetin": "fulltext", "ft": "fulltext",
           "etiket": "tag", "tags": "tag",
           "yıl": "year", "yil": "year", "py": "year"}
DEFAULT_FIELDS = ["title", "author", "journal", "doi", "pmid"]
# 4.5.4 alan öneksiz terim PMID'de yalnızca rakamsa aranır: meta->>'pmid' her satırda JSONB meta'yı açtırıyordu (2,6
# milyon kayıtta "sepsis" aramasının ilk sayfası 106 sn; PMID rakamdır, kelime eşleşemez)
_PMID_TEXT = re.compile(r"^[\d*]+$")
# 4.5.4 Kütüphane arama dizini (work_search; textsearch.py) hazırsa özet ve anahtar kelime terimleri dizinden aranır
# (kelime esaslı, İngilizce kök; JSONB meta içinde düz metin araması 1 milyon eserde terim başına 30–120 sn). Dizinden
# sonra eklenen kayıtlar dizin güncellenene kadar düz metinle aranır (FTS.since).
FTS_WEIGHT = {"abstract": "C", "keyword": "B"}
FTS_CONFIG = "english"
OPS = {"AND": "AND", "VE": "AND", "OR": "OR", "VEYA": "OR", "NOT": "NOT", "DEĞİL": "NOT", "DEGIL": "NOT"}

_TOKEN = re.compile(r'\s*(?:(\()|(\))|(-)(?=\S)|([^\s:()"]+):(?=\S)|"([^"]*)"?|([^\s()"]+))')


class QueryError(ValueError):
    pass


@dataclass
class Term:
    field: str | None
    text: str
    phrase: bool = False


def tokenize(q: str) -> list:
    tokens, pos = [], 0
    while pos < len(q):
        m = _TOKEN.match(q, pos)
        if not m or m.end() == pos:
            if q[pos:].strip():
                raise QueryError("Sorgu çözümlenemedi.")
            break
        pos = m.end()
        lp, rp, minus, field, phrase, word = m.groups()
        if lp:
            tokens.append("(")
        elif rp:
            tokens.append(")")
        elif minus:
            tokens.append("NOT")
        elif field is not None:
            name = ALIASES.get(field.lower(), field.lower())
            if name in FIELDS or name == "year":
                tokens.append(("FIELD", name))
            else:  # bilinmeyen önek: sıradan kelime (ör. "COVID-19:")
                m2 = re.compile(r'[^\s()"]+').match(q, m.start(4))
                pos = m2.end()
                tokens.append(Term(None, m2.group(0)))
        elif phrase is not None:
            tokens.append(Term(None, phrase, True))
        elif word in OPS:
            tokens.append(OPS[word])
        elif word:
            tokens.append(Term(None, word))
    return tokens


class _Parser:
    def __init__(self, tokens: list):
        self.t, self.i = tokens, 0

    def peek(self):
        return self.t[self.i] if self.i < len(self.t) else None

    def take(self):
        tok = self.peek()
        self.i += 1
        return tok

    def parse(self):
        if not self.t:
            return None
        node = self.or_expr()
        if self.peek() is not None:
            raise QueryError("Kapanmamış veya fazla parantez var.")
        return node

    def or_expr(self):
        node = self.and_expr()
        while self.peek() == "OR":
            self.take()
            node = ("OR", node, self.and_expr())
        return node

    def and_expr(self):
        node = self.not_expr()
        while self.peek() not in (None, ")", "OR"):
            if self.peek() == "AND":
                self.take()
            node = ("AND", node, self.not_expr())
        return node

    def not_expr(self):
        if self.peek() == "NOT":
            self.take()
            return ("NOT", self.not_expr())
        return self.atom()

    def atom(self):
        tok = self.take()
        if tok == "(":
            node = self.or_expr()
            if self.take() != ")":
                raise QueryError("Kapanmamış parantez var.")
            return node
        if isinstance(tok, tuple) and tok[0] == "FIELD":
            return _with_field(self.atom(), tok[1])
        if isinstance(tok, Term):
            return tok
        if tok is None:
            raise QueryError("Sorgu eksik: bir işleçten sonra terim bekleniyor.")
        raise QueryError(f"Beklenmeyen ifade: {tok}")


def _with_field(node, field):
    if isinstance(node, Term):
        return Term(field, node.text, node.phrase)
    if node[0] == "NOT":
        return ("NOT", _with_field(node[1], field))
    return (node[0], _with_field(node[1], field), _with_field(node[2], field))


def parse(q: str):
    return _Parser(tokenize(q or "")).parse()


def _like(text: str) -> str:
    text = text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return "%" + text.replace("*", "%") + "%"


_YEAR = re.compile(r"^(?:(\d{4})\s*-\s*(\d{4})|([<>]=?)\s*(\d{4})|(\d{4}))$")


def _year_sql(text: str, params: list) -> str:
    m = _YEAR.match(text.strip())
    if not m:
        raise QueryError(f"Geçersiz yıl: {text} (ör. year:2016, year:2016-2018, year:>2017)")
    if m.group(1):
        params += [int(m.group(1)), int(m.group(2))]
        return "r.year BETWEEN %s AND %s"
    if m.group(3):
        params.append(int(m.group(4)))
        return f"r.year {m.group(3)} %s"
    params.append(int(m.group(5)))
    return "r.year = %s"


@dataclass
class FTS:
    """Kütüphane arama dizininin durumu: since = son dizin güncellemesi (sonra eklenen kayıtlar düz metinle)."""
    since: object


def _fts_text(text: str, weight: str) -> str | None:
    """Terim → to_tsquery metni (kelimeler <-> ile, sondaki * önek); kelime içi * ya da kelimesiz terimde None
    (düz metin araması)."""
    if "*" in text.rstrip("*").replace("* ", " "):
        return None
    words = re.findall(r"[^\W_][\w'’\-]*\*?|\d[\w\-]*\*?", text, re.UNICODE)
    parts = []
    for w in words:
        prefix = w.endswith("*")
        core = w.rstrip("*").replace("'", "").replace("’", "").strip("-")
        if core:
            parts.append(f"'{core}':{'*' if prefix else ''}{weight}")
    return " <-> ".join(parts) if parts else None


def to_sql(node, params: list, default_fields: list[str], fts: FTS | None = None) -> str:
    if isinstance(node, Term):
        if node.field == "year":
            return _year_sql(node.text, params)
        if fts is not None and node.field in FTS_WEIGHT:
            tsq = _fts_text(node.text, FTS_WEIGHT[node.field])
            if tsq:
                # eser düzeyinde (eserin herhangi bir kaydında; liste eser başına); dizinden sonra eklenenler düz metinle
                params += [tsq, fts.since, _like(node.text)]
                return (f"r.work_id IN (SELECT s.work_id FROM work_search s WHERE s.tsv @@ to_tsquery('{FTS_CONFIG}', %s) "
                        f"UNION SELECT n.work_id FROM records n WHERE n.created_at > %s AND {FIELDS[node.field][0].replace('r.', 'n.')} ILIKE %s)")
        fields = [node.field] if node.field else [f for f in default_fields if f != "pmid" or _PMID_TEXT.match(node.text)]
        exprs = [e for f in fields for e in FIELDS[f]]
        parts = []
        for e in exprs:
            params.append(_like(node.text))
            # Sütun doğrudan karşılaştırılır (trigram dizinleri kullanılabilsin); boş alanların NULL'u
            # NOT tarafında COALESCE ile ele alınır
            parts.append(e.format(p="%s") if "{p}" in e else f"{e} ILIKE %s")
        if not parts:   # aranacak alan kalmadı
            return "false"
        return "(" + " OR ".join(parts) + ")"
    if node[0] == "NOT":
        return f"NOT COALESCE({to_sql(node[1], params, default_fields, fts)}, false)"
    return f"({to_sql(node[1], params, default_fields, fts)} {node[0]} {to_sql(node[2], params, default_fields, fts)})"


def where(q: str, include_fulltext: bool = False, fts: FTS | None = None) -> tuple[str | None, list]:
    """Sorgudan SQL koşulu. Boş sorgu için (None, []). fts: Kütüphane arama dizini hazırsa (özet / anahtar kelime)."""
    node = parse(q)
    if node is None:
        return None, []
    params: list = []
    fields = DEFAULT_FIELDS + (["fulltext"] if include_fulltext else [])
    return to_sql(node, params, fields, fts), params


def positive_terms(q: str, any_field: bool = False) -> list[str]:
    """Özet parçacığı (snippet) ve vurgulama için: NOT altında olmayan terimler. any_field:
    alan belirtilmiş terimler de (title:, abstract: …; yıl hariç)."""
    out = []

    def walk(node, negated=False):
        if node is None:
            return
        if isinstance(node, Term):
            if not negated and (node.field in (None, "fulltext") or (any_field and node.field != "year")):
                out.append(node.text.replace("*", ""))
            return
        if node[0] == "NOT":
            walk(node[1], not negated)
        else:
            walk(node[1], negated)
            walk(node[2], negated)

    try:
        walk(parse(q))
    except QueryError:
        pass
    return [t for t in out if t]
