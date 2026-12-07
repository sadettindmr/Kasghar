"""
BibTeX yardımcıları. Kaynaklar kendi kayıt biçimlerini bu fonksiyonlarla
BibTeX'e dönüştürür.
"""

from __future__ import annotations

import html
import re
import unicodedata

MONTHS = ["jan", "feb", "mar", "apr", "may", "jun",
          "jul", "aug", "sep", "oct", "nov", "dec"]

_TAG_RE = re.compile(r"<\s*/?\s*([a-zA-Z][\w:.-]*)[^<>]*>")
# Kelime içinde kullanılan biçimlendirme etiketleri boşluk bırakmadan kaldırılır
# (H<sub>2</sub>O -> H2O); diğerleri (paragraf, satır sonu, kalın bölüm başlığı) boşluk olur.
_INLINE_TAGS = {"i", "em", "italic", "sub", "sup", "sc", "scp", "u", "underline",
                "span", "font", "small", "tt", "monospace"}
_BIBTEX_SPECIALS = {
    "\\": r"\textbackslash{}",
    "{": r"\{",
    "}": r"\}",
    "&": r"\&",
    "%": r"\%",
    "$": r"\$",
    "#": r"\#",
    "_": r"\_",
    "~": r"\textasciitilde{}",
    "^": r"\textasciicircum{}",
}


def _tag_replacement(m: re.Match) -> str:
    name = m.group(1).lower()
    local = name.rsplit(":", 1)[-1]
    return "" if local in _INLINE_TAGS or name.startswith("mml:") else " "


def clean_text(text: str) -> str:
    """HTML/JATS etiketlerini kaldırır, boşlukları sadeleştirir.

    Bazı yayıncılar etiketleri bir veya birkaç kez daha kodlayarak gönderir
    (&lt;i&gt;, &amp;amp;); bu yüzden kod çözme ve etiket temizleme metin
    değişmeyene kadar tekrarlanır.
    """
    for _ in range(4):
        cleaned = _TAG_RE.sub(_tag_replacement, html.unescape(text))
        if cleaned == text:
            break
        text = cleaned
    text = re.sub(r"\\[rnt]", " ", text)  # bazı kayıtlardaki ham "\r\n" dizileri
    return re.sub(r"\s+", " ", text).strip()


def bib_escape(text: str) -> str:
    """BibTeX/LaTeX özel karakterlerini kaçışlar (Unicode korunur)."""
    return "".join(_BIBTEX_SPECIALS.get(ch, ch) for ch in text)


def ascii_slug(text: str) -> str:
    text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    return re.sub(r"[^A-Za-z0-9]", "", text)


STOPWORDS = {"a", "an", "the", "on", "of", "in", "for", "and", "to", "with",
             "at", "by", "from", "is", "are", "bir", "ve", "ile"}


def make_key(family: str | None, year, title: str | None, used: set) -> str:
    """'soyadyılkelime' biçiminde, used kümesine göre benzersiz atıf anahtarı."""
    name = ascii_slug(family or "").lower()
    word = next((ascii_slug(w).lower() for w in clean_text(title or "").split()
                 if ascii_slug(w) and w.lower() not in STOPWORDS), "")
    base = f"{name or 'anon'}{year or 'nd'}{word}"
    key, suffix = base, ord("a")
    while key in used:
        key = f"{base}{chr(suffix)}"
        suffix += 1
    used.add(key)
    return key


RAW_FIELDS = {"doi", "url", "pmid", "pmcid"}  # kaçışlanmadan yazılan alanlar
REPLACE_FIELDS = {"title"}                     # override verilirse değiştirilen alanlar


def apply_overrides(fields: list[tuple[str, str]], overrides: dict | None) -> list[tuple[str, str]]:
    """Kaynağın ürettiği alanlara dışarıdan gelen değerleri uygular: REPLACE_FIELDS
    içindekiler değiştirilir, diğerleri yalnızca eksikse eklenir (ör. aynı eserin
    başka kaynaktaki kaydından gelen PMID)."""
    if not overrides:
        return fields
    out = list(fields)
    present = {name for name, value in out if value}
    for name, value in overrides.items():
        if value in (None, ""):
            continue
        force = name.startswith("!")  # "!alan": elle düzeltme, her zaman değiştirilir
        name = name.lstrip("!")
        value = str(value) if name in RAW_FIELDS else bib_escape(str(value))
        if (force or name in REPLACE_FIELDS) and name in present:
            out = [(n, value if n == name else v) for n, v in out]
        elif name not in present:
            out.append((name, value))
    return out


def render_entry(entry_type: str, key: str, fields: list[tuple[str, str]]) -> str:
    """Hazır (kaçışlanmış) alanlardan bir BibTeX girdisi üretir. 'month'
    değeri BibTeX makrosu olduğundan süslü parantezsiz yazılır."""
    body = ",\n".join(f"  {name} = {{{value}}}" if name != "month"
                      else f"  {name} = {value}"
                      for name, value in fields if value)
    return f"@{entry_type}{{{key},\n{body}\n}}\n"
