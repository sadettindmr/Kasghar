"""4.4.19 z. Makale yazımında atıf denetimi (saf; veritabanı yok): yazılmış bölümlerdeki her atıflı cümle ve o cümlede
atıf yapılan her kaynak bir çifttir; yapay zekâ çift başına kaynağın (başlık, özet, dahil edilen çalışmada veri
çıkarımı değerleri, tam metin varsa cümleye en yakın parçaları) cümleyi destekleyip desteklemediğini söyler:
destekliyor / kısmen / desteklemiyor / belirsiz (verilen metin yetmiyor), gerekçe ve kaynaktan birebir alıntı.
Destekliyor / kısmen yargısının alıntısı kaynakta birebir bulunmazsa yargı belirsize düşer (ai_layer.apply_quotes).

Sonuç öneridir: metne kod dokunmaz. Kullanıcı sorunlu atıfı tek tıkla kaldırabilir (remove: cümledeki köşeli
parantezden o numara çıkar) ya da uygun sayabilir (dismissed). Denetim bölüm metninin imzasıyla saklanır; metin
değişince sonuç eskir (stale) ve yeniden denetlenir (önbellek değişmeyen çiftleri yeniden sormaz)."""

from __future__ import annotations

import hashlib
import re

import ai_layer
import ft_passages
from writing import _CITE, _compress, _expand

PROMPT_VERSION = "4.4.19"
VERDICTS = ("supported", "partial", "not_supported", "unclear")
FLAGGED = ("not_supported", "partial", "unclear")      # kullanıcıya gösterilen (destekliyor dışındakiler)
SENTENCE_MAX = 800            # cümle (karakter)
ABSTRACT_MAX = 2500
PASSAGE_BUDGET = 2500         # tam metinden cümleye yakın parçalar (karakter)
EXTRACT_MAX = 1200            # veri çıkarımı değerleri
BATCH = 3                     # istek başına çift
PAIRS_MAX = 600               # bir denetimde en çok çift (bölüm başına sınır yok; toplam)

# kısaltmalar cümle sonu sayılmaz
_ABBR = re.compile(r"\b(?:e\.g|i\.e|et al|vs|cf|approx|Fig|Figs|Tab|No|Eq|Ref|Refs|ca|resp)\.$", re.I)
_DOTS = re.compile(r"(?<!\.)\.\.(?!\.)")      # "et al. [2]." atıf atılınca "et al.." olmasın
_SPLIT = re.compile(r"(?<=[.!?])\s+(?=[\"“(\[]?[A-Z0-9])")


def sig(text: str) -> str:
    return hashlib.sha1((text or "").encode()).hexdigest()[:16]


def sentences(text: str) -> list[str]:
    """Paragrafları cümlelere böler (kısaltma ve ondalık sayıdan sonra bölmez)."""
    out: list[str] = []
    for para in re.split(r"\n\s*\n|\n", text or ""):
        para = para.strip()
        if not para:
            continue
        parts, buf = _SPLIT.split(para), ""
        for p in parts:
            buf = f"{buf} {p}" if buf else p
            if _ABBR.search(buf):
                continue
            out.append(buf)
            buf = ""
        if buf:
            out.append(buf)
    return out


def pairs(text: str, n_refs: int) -> list[dict]:
    """Atıflı cümle × kaynak numarası çiftleri: {sentence, n}; aynı cümlede aynı numara bir kez."""
    out: list[dict] = []
    for s in sentences(text):
        seen: list[int] = []
        for m in _CITE.finditer(s):
            seen += [x for x in _expand(m.group(1)) if 1 <= x <= n_refs and x not in seen]
        out += [{"sentence": s, "n": n} for n in seen]
    return out


def claim(sentence: str) -> str:
    """Modele giden iddia: atıf parantezleri atılmış cümle."""
    s = _DOTS.sub(".", re.sub(r" +([.,;:])", r"\1", _CITE.sub("", sentence)))
    return " ".join(s.split())[:SENTENCE_MAX]


def remove_number(sentence: str, n: int) -> str:
    """Cümledeki köşeli parantezlerden n numarasını çıkarır (boşalan parantez ve önündeki boşluk atılır)."""
    def fix(m):
        rest = [x for x in _expand(m.group(1)) if x != n]
        return f"[{_compress(rest)}]" if rest else ""
    s = _CITE.sub(fix, sentence)
    return _DOTS.sub(".", re.sub(r" +([.,;:])", r"\1", re.sub(r"  +", " ", s))).strip()


def remove(text: str, sentence: str, n: int) -> tuple[str, str] | None:
    """Metinde cümleyi bulup n atıfını çıkarır. Dönüş: (yeni metin, yeni cümle); cümle metinde yoksa None."""
    m = re.search(r"\s+".join(map(re.escape, (sentence or "").split())), text or "") if (sentence or "").strip() else None
    if not m:
        return None
    new = remove_number(m.group(0), n)
    return text[:m.start()] + new + text[m.end():], new


# --- yapay zekâ istemi ------------------------------------------------------------------------------------------------
SYSTEM = (
    "You check citations in a scientific manuscript. For each item you get one sentence (the claim) and ONE reference "
    "cited in it: its title, abstract and, when available, extracted data and full-text excerpts. Judge only whether "
    "THIS reference supports THIS claim, using only the given reference text (not your own knowledge).\n"
    "verdict: \"supported\" — the reference text states or directly shows the claim (or the part of it the citation is "
    "for); \"partial\" — it supports part of the claim, or a weaker / more general version of it; \"not_supported\" — "
    "the reference text is about something else, or contradicts the claim; \"unclear\" — the given text is too short or "
    "too general to judge (for example only a title, or the claim concerns details not in the abstract).\n"
    "A background sentence that cites a study as an example of a topic is supported when the reference is clearly about "
    "that topic. Numbers in the claim attributed to the reference must match the reference text.\n"
    "quote: for supported / partial, the exact words (verbatim, at most 40 words) from the reference text that support "
    "it; null otherwise. reason: one short sentence in English (at most 30 words).")


def spec() -> ai_layer.Spec:
    item = {"type": "object", "properties": {
        "verdict": {"type": "string", "enum": list(VERDICTS), "x-default": "unclear"},
        "quote": {"type": ["string", "null"], "maxLength": 400},
        "reason": {"type": ["string", "null"], "maxLength": 400},
        "confidence": ai_layer.CONFIDENCE}, "required": ["verdict"]}
    return ai_layer.Spec(task="cite_check", version=PROMPT_VERSION, system=SYSTEM, item=item, item_tokens=170,
                         lead="Check these {n} citation(s):", decision="verdict", unsure=("unclear",),
                         quote_rule=("verdict", ("supported", "partial"), "unclear"))


def _txt(s, n: int) -> str:
    s = " ".join(str(s or "").split())
    return s if len(s) <= n else s[:n - 1].rstrip() + "…"


def ref_parts(fulltext: str | None) -> list[str]:
    """Kaynağın tam metninin parçaları (kaynakçası atılmış); cümleye göre seçilir."""
    return ft_passages.chunks(ft_passages.strip_references(fulltext)) if fulltext else []


def item(pid, sentence: str, ref: dict, parts: list[str]) -> dict:
    """ref: {n, title, year, first_author, container, abstract, extracted}. ai_layer öğesi (id, text, sources)."""
    c = claim(sentence)
    sel = ft_passages.select(parts, ft_passages.lexical_scores(parts, [c]), PASSAGE_BUDGET) if parts else []
    meta = " · ".join(str(v) for v in (ref.get("first_author"), ref.get("year"), ref.get("container")) if v)
    abstract = _txt(ref.get("abstract"), ABSTRACT_MAX)
    extracted = _txt(ref.get("extracted"), EXTRACT_MAX)
    text = (f"Claim: {c}\nReference [{ref['n']}]: {_txt(ref.get('title'), 400)}" + (f" ({meta})" if meta else "")
            + f"\nAbstract: {abstract or '(no abstract)'}"
            + (f"\nExtracted data: {extracted}" if extracted else "")
            + ("\nFull-text excerpts:\n" + "\n".join(f"- {p}" for p in sel) if sel else ""))
    return {"id": pid, "text": text, "sources": [ref.get("title"), abstract, extracted, *sel]}


def counts(items: list[dict]) -> dict:
    out = {v: 0 for v in VERDICTS}
    out["error"] = out["dismissed"] = 0
    for x in items:
        if x.get("dismissed"):
            out["dismissed"] += 1
        out[x.get("verdict") or "error"] = out.get(x.get("verdict") or "error", 0) + 1
    return out
