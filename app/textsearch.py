"""Kayıtların aranabilir metni ve konu sorgusu (araştırma j. Anahtar kelime taraması).

work_search (3.1.10; önceden kayıt başına record_search): eser başına ağırlıklı tsvector — eserin kayıtlarındaki
başlık (A), anahtar kelimeler / MeSH / konu terimleri (B), özet (C), dergi / kitap adı (D); başlık ve özet düzeltmeleri (record_edits) kaynaktaki değerin önüne geçer. İngilizce kök bulma
kullanılır (network = networks, predict = prediction); * ile önek araması (predict*). Türetilmiş veridir: kayıt
değişince (updated_at, başlık / özet düzeltmesi) ya da kural sürümü değişince yeniden üretilir, yedeğe girmez.
(meta içinden düz metin araması 1 milyon kayıtta terim başına 30–50 sn sürüyordu; dizinle terim başına ~1 sn.)

Konu sorgusu eser düzeyinde değerlendirilir: Kütüphane sorgu dili (query.py: AND / OR / NOT, "ifade", *, alan
önekleri) ayrıştırılır, her terim eserin herhangi bir kaydının seçilen alanlarında aranır ve Boole işleçleri eser
kümeleri üzerinde uygulanır (bir kaydın başlığındaki terim ile başka bir kaydın özetindeki terim AND ile eşleşir).
Tam metinler (fulltexts.text) dizine girmez, istendiğinde ayrıca aranır.
"""

from __future__ import annotations

import re
import threading
from collections import OrderedDict

import query as query_lang

CONFIG = "english"
VERSION = "1"            # kural değişirse artır (DERIVE_VERSION ile birlikte imzaya girer)
# Konu taramasının alanları → tsvector ağırlığı (tam metin ayrı)
WEIGHTS = {"title": "A", "keywords": "B", "abstract": "C", "journal": "D"}
FIELDS = ("title", "keywords", "abstract", "journal", "fulltext")
# query.py alan önekleri → konu alanı (diğerleri: yazar, DOI, PMID, etiket, yıl → kayıt sütunları)
QFIELD = {"title": "title", "keyword": "keywords", "abstract": "abstract", "journal": "journal", "fulltext": "fulltext"}
FT_LIMIT = 400_000       # tam metnin aranan ilk karakterleri (tsvector 1 MB sınırı)

_ED = "(SELECT e.value #>> '{{}}' FROM record_edits e WHERE e.record_id = r.id AND e.field = '{f}')"
TITLE = f"COALESCE(NULLIF({_ED.format(f='title')}, ''), r.title, '')"
ABSTRACT = f"left(COALESCE(NULLIF({_ED.format(f='abstract')}, ''), r.meta->>'abstract', ''), 200000)"
SUBJECTS = "CASE WHEN jsonb_typeof(r.meta->'subjects') = 'array' THEN r.meta->>'subjects' ELSE '' END"
TSV = (f"setweight(to_tsvector('{CONFIG}', {TITLE}), 'A') || setweight(to_tsvector('{CONFIG}', {SUBJECTS}), 'B') || "
       f"setweight(to_tsvector('{CONFIG}', {ABSTRACT}), 'C') || "
       f"setweight(to_tsvector('{CONFIG}', COALESCE(r.container, '')), 'D')")
# özeti ya da anahtar kelimesi var mı (yoksa eser yalnızca başlıkla aranabilir)
RICH = (f"({ABSTRACT} <> '' OR (jsonb_typeof(r.meta->'subjects') = 'array' "
        "AND jsonb_array_length(r.meta->'subjects') > 0))")
EDIT_TIME = "(SELECT max(e.edited_at) FROM record_edits e WHERE e.record_id = r.id AND e.field IN ('title', 'abstract'))"

# 3.1.10 eser başına tek satır (work_search): eserin tüm kayıtlarının vektörleri birleştirilir. Kayıtlar arasına
# SEP_GAP konumluk boşluk konur (ifade araması "a b" bir kaydın sonu ile ötekinin başını eşleştirmesin; kayıt başına
# dizindeki davranışla aynı), sonra ayraç sözcüğü silinir. Konu taraması eser kümeleriyle çalıştığı için sonuç kayıt
# başına dizinle aynıdır; dizin ~yarı satır sayısıyla kurulur ve aramada kayıtlara katılmak gerekmez.
SEP = "kasgharsep"
SEP_GAP = 100
REC_TSV = f"({TSV} || '{SEP}:{SEP_GAP}'::tsvector)"
STAMP = f"GREATEST(r.updated_at, {EDIT_TIME})"
UPSERT = f"""INSERT INTO work_search (work_id, tsv, rich, n_rec, id_sum, stamp, version)
    SELECT r.work_id, ts_delete(tsv_agg({REC_TSV} ORDER BY r.id), '{SEP}'), bool_or({RICH}), count(*), sum(r.id),
           max({STAMP}), %s
    FROM records r WHERE r.work_id = ANY(%s) GROUP BY r.work_id
    ON CONFLICT (work_id) DO UPDATE SET tsv = EXCLUDED.tsv, rich = EXCLUDED.rich, n_rec = EXCLUDED.n_rec,
                                       id_sum = EXCLUDED.id_sum, stamp = EXCLUDED.stamp, version = EXCLUDED.version"""

# Taranacak eserler (w: work_id; çağıran verir) ve dizindeki durumları (son parametre: sürüm). Eser satırı eskidir:
# yoksa, kural sürümü değiştiyse, kayıt kümesi değiştiyse (birleştirme / ayırma: kayıt sayısı ya da kimlik toplamı)
# ya da bir kaydı dizinlendikten sonra güncellendiyse / başlığı-özeti düzeltildiyse.
POOL = """e AS (SELECT record_id, max(edited_at) AS t FROM record_edits WHERE field IN ('title', 'abstract') GROUP BY 1),
          a AS (SELECT r.work_id, count(*) AS n, sum(r.id) AS ids, max(GREATEST(r.updated_at, e.t)) AS t
                FROM records r JOIN w ON w.work_id = r.work_id LEFT JOIN e ON e.record_id = r.id GROUP BY r.work_id),
          p AS (SELECT a.work_id, a.n, (s.work_id IS NULL OR s.version <> %s OR s.n_rec <> a.n OR s.id_sum <> a.ids
                                        OR s.stamp < a.t) AS stale
                FROM a LEFT JOIN work_search s ON s.work_id = a.work_id)"""


def status(conn, works_cte: str, params: tuple, version: str) -> dict:
    """works_cte: w(work_id) CTE'si (ve öncekileri), params: onun parametreleri. Sayılar eser başına (records: aday
    eserlerin kayıt sayısı, bilgi için)."""
    r = conn.execute(f"""WITH {works_cte}, {POOL} SELECT count(*) AS works, COALESCE(sum(n), 0) AS records,
                                count(*) FILTER (WHERE stale) AS missing FROM p""", (*params, version)).fetchone()
    return {"works": r["works"], "records": int(r["records"]), "missing": r["missing"],
            "indexed": r["works"] - r["missing"]}


def stale_ids(conn, works_cte: str, params: tuple, version: str) -> list[int]:
    """Dizine alınacak / yenilenecek eserler (work_id)."""
    return [r["work_id"] for r in conn.execute(
        f"WITH {works_cte}, {POOL} SELECT work_id FROM p WHERE stale ORDER BY work_id", (*params, version))]


def index_batch(conn, work_ids: list[int], version: str) -> None:
    conn.execute(UPSERT, (version, work_ids))


# --- sorgu -------------------------------------------------------------------------------------------------------

class TopicQueryError(ValueError):
    pass


_WORD = re.compile(r"[^\W_][\w'’\-]*\*?|\d[\w\-]*\*?", re.UNICODE)


def tsquery_text(text: str, weights: str = "") -> str | None:
    """Terim / ifade → to_tsquery metni: kelimeler <-> ile (ifade sırası), sondaki * önek araması, ağırlık harfleri
    alan kısıtı (ör. 'machine':AC <-> 'learning':*AC). Kelime yoksa None."""
    parts = []
    for w in _WORD.findall(text or ""):
        prefix = w.endswith("*")
        core = w.rstrip("*").replace("'", "").replace("’", "").strip("-")
        if core:
            parts.append(f"'{core}':{'*' if prefix else ''}{weights}" if prefix or weights else f"'{core}'")
    return " <-> ".join(parts) if parts else None


def parse(q: str):
    try:
        return query_lang.parse(q or "")
    except query_lang.QueryError as e:
        raise TopicQueryError(str(e))


# Terim sonuçları önbelleği: (tür, metin, imza) → eser kümesi. Bir eser kümesi yüz binlerce eleman olabilir; toplam
# eleman sayısı sınırlanır.
_cache: OrderedDict = OrderedDict()
_cache_lock = threading.Lock()
CACHE_ITEMS = 4_000_000


def _cached(key, fn) -> frozenset:
    with _cache_lock:
        if key in _cache:
            _cache.move_to_end(key)
            return _cache[key]
    val = frozenset(fn())
    with _cache_lock:
        _cache[key] = val
        while len(_cache) > 1 and sum(len(v) for v in _cache.values()) > CACHE_ITEMS:
            _cache.popitem(last=False)
    return val


def clear_cache() -> None:
    with _cache_lock:
        _cache.clear()


def _tsv_works(conn, tsq: str) -> set[int]:
    if not conn.execute(f"SELECT numnode(to_tsquery('{CONFIG}', %s)) AS n", (tsq,)).fetchone()["n"]:
        return set()
    return {r["work_id"] for r in conn.execute(
        f"SELECT s.work_id FROM work_search s WHERE s.tsv @@ to_tsquery('{CONFIG}', %s)", (tsq,))}


def _ft_works(conn, tsq: str) -> set[int]:
    if not conn.execute(f"SELECT numnode(to_tsquery('{CONFIG}', %s)) AS n", (tsq,)).fetchone()["n"]:
        return set()
    return {r["work_id"] for r in conn.execute(
        f"""SELECT DISTINCT fx.work_id FROM fulltexts ft JOIN records fx ON fx.id = ft.record_id
            WHERE COALESCE(ft.text, '') <> '' AND fx.work_id IS NOT NULL
              AND to_tsvector('{CONFIG}', left(ft.text, {FT_LIMIT})) @@ to_tsquery('{CONFIG}', %s)""", (tsq,))}


def check_terms(conn, node) -> None:
    """Aranamayan terimler (yalnızca çok yaygın kelimeler: the, of…) kullanıcıya bildirilir."""
    bad = []

    def walk(n):
        if n is None:
            return
        if isinstance(n, query_lang.Term):
            if n.field is None or n.field in QFIELD:
                tsq = tsquery_text(n.text)
                if not tsq or not conn.execute(f"SELECT numnode(to_tsquery('{CONFIG}', %s)) AS n",
                                               (tsq,)).fetchone()["n"]:
                    bad.append(n.text)
            return
        for c in n[1:]:
            walk(c)
    walk(node)
    if bad:
        raise TopicQueryError("Şu terimler aranamıyor (çok yaygın kelime ya da harf / rakam yok): "
                              + ", ".join(f"“{x}”" for x in bad[:5]))


def term_works(conn, term, fields: list[str], universe: frozenset, sig) -> frozenset:
    """Terimin geçtiği eserler (universe ile kesişim). Alan öneki yoksa seçilen alanlarda aranır."""
    if term.field is None or term.field in QFIELD:
        chosen = [QFIELD[term.field]] if term.field else list(fields)
        weights = "".join(WEIGHTS[f] for f in chosen if f in WEIGHTS)
        out: set[int] = set()
        if weights:
            tsq = tsquery_text(term.text, "" if len(weights) == len(WEIGHTS) else weights)
            if tsq:
                out |= _cached(("tsv", tsq, sig), lambda: _tsv_works(conn, tsq))
        if "fulltext" in chosen:
            tsq = tsquery_text(term.text)
            if tsq:
                out |= _cached(("ft", tsq, sig), lambda: _ft_works(conn, tsq))
        return frozenset(out) & universe
    # yazar, DOI, PMID, etiket, yıl: kayıt sütunları (Kütüphane'deki gibi)
    params: list = []
    cond = query_lang.to_sql(term, params, [])
    key = ("col", cond, tuple(params), sig)

    def run():
        return {r["work_id"] for r in conn.execute(
            f"SELECT DISTINCT r.work_id FROM records r WHERE r.work_id = ANY(%s) AND ({cond})", [list(universe)] + params)}
    return _cached(key, run) & universe


def term_fields(conn, text: str, universe: frozenset, sig) -> tuple[frozenset, frozenset] | None:
    """4.1.4 anahtar kelime taraması: serbest terimin geçtiği eserler (başlıkta, anahtar kelime / özette). Aranamayan
    terim (yalnızca çok yaygın kelimeler) None."""
    out = []
    for w in ("A", "BC"):
        tsq = tsquery_text(text, w)
        if not tsq or not conn.execute(f"SELECT numnode(to_tsquery('{CONFIG}', %s)) AS n", (tsq,)).fetchone()["n"]:
            return None
        out.append(_cached(("tsv", tsq, sig), lambda: _tsv_works(conn, tsq)) & universe)
    return out[0], out[1]


def evaluate(conn, node, fields: list[str], universe: frozenset, sig) -> frozenset:
    if node is None:
        return frozenset()
    if isinstance(node, query_lang.Term):
        return term_works(conn, node, fields, universe, sig)
    if node[0] == "NOT":
        return universe - evaluate(conn, node[1], fields, universe, sig)
    a = evaluate(conn, node[1], fields, universe, sig)
    if node[0] == "AND" and not a:
        return a
    b = evaluate(conn, node[2], fields, universe, sig)
    return (a & b) if node[0] == "AND" else (a | b)


# --- derlemeler ----------------------------------------------------------------------------------------
# Konu sorgusuna uyan eserlerde derleme işaretleri (research.REVIEW_SIGNALS). Düzenli ifadeler PostgreSQL ARE
# (\\m / \\M kelime sınırı), büyük / küçük harf duyarsız; yalnızca verilen eserlerin kayıtlarında çalışır (eşleşen
# küme küçüktür: 1 milyon eserin tamamında düz metin araması 30–50 sn sürer).
REVIEW_DESIGNS = ("Anlatı derlemesi", "Sistematik derleme", "Meta-analiz", "Kapsam derlemesi")
REVIEW_TITLE = (r"\m(reviews?|meta-?analys[ie]s|meta-?analytic|meta-?regression|meta-?synthesis|scoping|umbrella|"
                r"overview|bibliometrics?|scientometrics?|state[- ]of[- ]the[- ]art|literature survey|"
                r"evidence (map|synthesis))\M")
# "chart review", "retrospective review of medical records" gibi özgün çalışmalar ve hakem değerlendirmesi
NOT_REVIEW_TITLE = (r"\m(chart|charts|record|records|case[- ]notes?|notes|file|files|retrospective|peer|"
                    r"post[- ]?mortem|mortality|morbidity|utilization|drug|medication)[- ]reviews?\M")
REVIEW_JOURNAL = (r"(\mreviews\M|\mannual review\M|\mcochrane database\M|\mexpert review\M|"
                  r"\msystematic reviews\M|\mreview of\M)")
REVIEW_ABSTRACT = (r"(\mprisma\M|\mwe (systematically |comprehensively )?(searched|reviewed)\M|"
                   r"\m(databases?|literature) (was|were) (systematically |comprehensively )?searched\M|"
                   r"\msystematic(ally)? (literature )?search|\mthis (systematic |scoping |narrative |literature |umbrella )?review\M|"
                   r"\m(in|of) this review\M|\mpooled (estimates?|sensitivity|specificity|auc|auroc|analysis)\M|"
                   r"\mmeta-?analys[ie]s (was|were) (performed|conducted)\M|\mstudies (were|was) included\M)")
_REVIEW_SQL = {
    "type": "x.design_label = ANY(%(designs)s)",
    "title": f"regexp_replace(COALESCE(x.title, ''), '{NOT_REVIEW_TITLE}', ' ', 'gi') ~* '{REVIEW_TITLE}'",
    "journal": f"COALESCE(x.container, '') ~* '{REVIEW_JOURNAL}'",
    "abstract": f"left(COALESCE(x.meta->>'abstract', ''), 20000) ~* '{REVIEW_ABSTRACT}'",
}


def review_works(conn, works, signals, sig=None) -> dict[str, frozenset]:
    """İşaret → derleme olarak tanınan eserler (verilen eserler içinde). İşaret başına ayrı sorgu ve önbellek
    (sig: dizin / kayıt imzası; aynı eser kümesiyle tekrarlanan önizleme ve tamamlama yeniden hesaplanmaz)."""
    works = frozenset(works)
    if not works or not signals:
        return {k: frozenset() for k in signals}
    ids = sorted(works)

    def run(k):
        return (r["work_id"] for r in conn.execute(
            f"""SELECT x.work_id FROM records x WHERE x.work_id = ANY(%(works)s)
                GROUP BY x.work_id HAVING bool_or({_REVIEW_SQL[k]})""", {"works": ids, "designs": list(REVIEW_DESIGNS)}))
    return {k: _cached(("review", k, hash(works), len(works), sig), lambda k=k: run(k)) for k in signals}
