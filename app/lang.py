"""Kayıt dili: kaynak bildiriyorsa o, bildirmiyorsa başlık ve özetten tahmin; ayrıca dil doğrulaması.

Yerleşik dil tespiti: fastText'in dil tanıma modeli lid.176.ftz (176 dil, ~0,9 MB, Facebook AI Research,
CC BY-SA 3.0) Docker imajına derlemede konur (LANGID_MODEL); çevrimdışı ve CPU'da çalışır (kayıt başına < 1 ms).
Model dosyası yoksa langdetect'e düşülür. Doğrulama sonucu (validate) kalıcıdır: record_annotations (kind 'lang');
uygulanan sonuç ("filled" / "corrected") kaydın dili olur ve kayıt yeniden üretilince, kaynaktan güncellenince ya da
eksik metadata tamamlamada sıfırlanmaz (db.UPSERT_RECORD / update_derived önce bu sonuca bakar).

Çok dilli kayıtlar: özet cümle cümle incelenir; İngilizcenin yanında başka bir dil de belirgin pay tutuyorsa
(ya da başlık açıkça başka dilde, özet yalnızca İngilizce ise) İngilizce kısım çeviri sayılır ve makalenin dili diğer
dildir. İngilizce dışında bildirilmiş bir dil İngilizceye hiçbir zaman otomatik düzeltilmez. Başlıklar "Her Kelime
Büyük" biçiminde saklandığı için tespitten önce küçük harfe çevrilir (büyük harfli İngilizce başlıklar Fince /
İtalyanca / Almanca sanılıyordu). Kural değişince RULE artar; eski kuralla değerlendirilmiş kayıtlar (elle seçilenler
hariç) bir kez yeniden değerlendirilir (db.LANG_UNCHECKED).
"""

from __future__ import annotations

import os
import re
import threading

from langdetect import DetectorFactory, LangDetectException, detect_langs

DetectorFactory.seed = 0  # aynı metin her seferinde aynı sonucu versin

MODEL_PATH = os.environ.get("LANGID_MODEL", "/opt/models/lid.176.ftz")
_model, _model_tried, _model_lock = None, False, threading.Lock()

MIN_LETTERS = 12       # daha kısa metinlerde tahmin güvenilmez
# Güven ölçütü: en olası dilin olasılığı ve ikinciye oranı (sıkıştırılmış fastText modeli olasılıkları temkinli
# verir: açık İngilizce bir başlık + özet ~0,74, yalnızca başlık ~0,5 alır; ikinci dil ise 10–100 kat geride kalır)
MIN_CONFIDENCE = 0.50
MIN_RATIO = 5.0


# ISO 639-2 (üç harfli; PubMed bunları kullanır) -> ISO 639-1. Listede olmayan
# üç harfli kodlar olduğu gibi kalır.
ISO639_2 = {
    "eng": "en", "tur": "tr", "ger": "de", "deu": "de", "fre": "fr", "fra": "fr",
    "spa": "es", "ita": "it", "por": "pt", "rus": "ru", "chi": "zh", "zho": "zh",
    "jpn": "ja", "kor": "ko", "dut": "nl", "nld": "nl", "pol": "pl", "swe": "sv",
    "nor": "no", "dan": "da", "fin": "fi", "cze": "cs", "ces": "cs", "slo": "sk",
    "slk": "sk", "slv": "sl", "hun": "hu", "gre": "el", "ell": "el", "heb": "he",
    "ara": "ar", "per": "fa", "fas": "fa", "ukr": "uk", "rum": "ro", "ron": "ro",
    "hrv": "hr", "scr": "hr", "srp": "sr", "bul": "bg", "lit": "lt", "lav": "lv",
    "est": "et", "ice": "is", "isl": "is", "ind": "id", "may": "ms", "msa": "ms",
    "tha": "th", "vie": "vi", "hin": "hi", "afr": "af", "cat": "ca", "glg": "gl",
    "baq": "eu", "eus": "eu", "wel": "cy", "cym": "cy", "geo": "ka", "kat": "ka",
    "arm": "hy", "hye": "hy", "alb": "sq", "sqi": "sq", "mac": "mk", "mkd": "mk",
    "bos": "bs", "aze": "az", "kaz": "kk", "urd": "ur", "ben": "bn", "lat": "la",
    "epo": "eo", "mao": "mi", "mri": "mi",
}
UNDETERMINED = {"und", "mul", "zxx", "mis"}  # belirsiz / çok dilli


def normalize(code: str | None) -> str | None:
    """'en-US', 'EN', 'eng' gibi değerleri iki harfli koda indirger."""
    if not code:
        return None
    code = code.strip().lower().replace("_", "-").split("-")[0]
    if code in UNDETERMINED or not re.fullmatch(r"[a-z]{2,3}", code):
        return None
    return ISO639_2.get(code, code)


def _fasttext():
    """fastText modeli (bir kez yüklenir); yoksa ya da yüklenemezse None."""
    global _model, _model_tried
    if _model_tried:
        return _model
    with _model_lock:
        if not _model_tried:
            try:
                if os.path.isfile(MODEL_PATH):
                    import fasttext  # fasttext-predict: yalnızca tahmin, numpy gerektirmez
                    _model = fasttext.load_model(MODEL_PATH)
            except Exception as e:  # model bozuk / paket yok: langdetect'e düşülür
                print(f"Dil modeli yüklenemedi ({MODEL_PATH}): {e}", flush=True)
                _model = None
            _model_tried = True
    return _model


def model_name() -> str:
    return "fasttext-lid176" if _fasttext() else "langdetect"


def _letters(text: str | None) -> int:
    return sum(ch.isalpha() for ch in text or "")


def predict(text: str | None, k: int = 3) -> list[tuple[str, float]]:
    """En olası diller (iki harfli kod, olasılık); metin kısaysa boş."""
    if not text or _letters(text) < MIN_LETTERS:
        return []
    m = _fasttext()
    if m:
        labels, probs = m.predict(" ".join(text.split()), k=k)  # fastText satır sonu kabul etmez
        out = []
        for label, p in zip(labels, probs):
            code = normalize(label.replace("__label__", ""))
            if code:
                out.append((code, round(float(p), 4)))
        return out
    try:
        return [(c, round(x.prob, 4)) for x in detect_langs(text)[:k] if (c := normalize(x.lang))]
    except LangDetectException:
        return []


def confident(top: list[tuple[str, float]], min_p: float = MIN_CONFIDENCE, ratio: float = MIN_RATIO) -> bool:
    """En olası dil yeterince olası ve ikinciden yeterince açık ara önde mi?"""
    if not top or top[0][1] < min_p:
        return False
    return len(top) < 2 or top[0][1] >= ratio * max(top[1][1], 1e-6)


# --- doğrulama (Kütüphane > İşlemler > Araçlar > Dil tespiti ve doğrulaması; Ön işlem adımı) ---
FILL_MIN, FILL_RATIO = 0.40, 5.0          # kaynakta dil yoksa uygulama ölçütü
CORRECT_MIN, CORRECT_RATIO = 0.60, 10.0   # güvenilmeyen kaynağın dilini düzeltme ölçütü (daha sıkı)
CORRECT_LETTERS = 150   # düzeltme yalnızca yeterince uzun metinde (başlık + özet)
RULE = 2                # doğrulama kuralının sürümü (record_annotations.data.rule)
# çok dilli özet: cümle başına tespit; bir dil "belirgin" = güvenli cümlelerdeki harflerin en az MIX_SHARE'i,
# en az MIX_LETTERS harf ve en az MIX_SENTENCES cümle (tek bir yabancı proje adı / yayıncı satırı sayılmaz)
SENT_SPLIT = re.compile(r"(?<=[.!?;])\s+")
SENT_LETTERS, SENT_MIN = 25, 0.50
MIX_SHARE, MIX_LETTERS, MIX_SENTENCES = 0.20, 200, 2
ABSTRACT_SCAN = 12000   # cümle incelemesinde özetin bakılan uzunluğu (tam metin tahmini ilk 1.500 karakterle)
# başlığın dili yalnızca çok açıksa sayılır (kısa tıbbi başlıklar sık yanılır: "Rituximab Use And …" → it)
TITLE_LETTERS, TITLE_STRONG, TITLE_MIN, TITLE_RATIO, TITLE_WORDS = 25, 0.95, 0.80, 10.0, 5
APPLIED = ("filled", "corrected", "manual")  # manual: kullanıcı elle seçti (Ön işlem > Dil tespiti)


def segment_languages(abstract: str | None) -> tuple[dict, dict, dict]:
    """Özetin cümle cümle dili: (harf sayısı, cümle sayısı, olasılık toplamı) dil başına; yalnızca güvenli cümleler."""
    letters, sentences, probs = {}, {}, {}
    text = " ".join((abstract or "").split())[:ABSTRACT_SCAN]
    for sent in SENT_SPLIT.split(text):
        n = _letters(sent)
        if n < SENT_LETTERS:
            continue
        top = predict(sent, k=1)
        if not top or top[0][1] < SENT_MIN:
            continue
        code, p = top[0]
        letters[code] = letters.get(code, 0) + n
        sentences[code] = sentences.get(code, 0) + 1
        probs[code] = probs.get(code, 0.0) + p
    return letters, sentences, probs


def title_language(title: str | None) -> str | None:
    """Başlığın dili, yalnızca çok açıksa (küçük harfe çevrilerek; uzun ve yüksek olasılıklı)."""
    if _letters(title) < TITLE_LETTERS:
        return None
    top = predict(title.lower(), k=2)
    if not top:
        return None
    if top[0][1] >= TITLE_STRONG or (len(title.split()) >= TITLE_WORDS and confident(top, TITLE_MIN, TITLE_RATIO)):
        return top[0][0]
    return None


def validate(meta: dict, reliable: bool = False) -> dict:
    """Kaydın başlık ve özetinden dil tahmini ve kaynağın bildirdiği dille karşılaştırma.
    Dönüş: {value (tahmin; yoksa 'und'), status, confidence, declared, top, model, rule, mixed?, title?}. status:
    agree (aynı), filled (kaynakta dil yok, tahmin uygulandı), corrected (güvenilmeyen kaynağın dili düzeltildi),
    disagree (uyuşmuyor; kaynak dili korunur: ör. PubMed'de İngilizce başlık ve özetli yabancı dilli makale),
    unknown (metin kısa ya da tahmin zayıf). reliable: kaynağın dil alanı yayıncı / indeksleyici bilgisi mi
    (Source.language_reliable); öyleyse hiçbir zaman düzeltilmez. mixed: çok dilli kayıtta belirgin dillerin payı
    (İngilizce + başka dil → makale İngilizce sayılmaz)."""
    title = meta.get("title") or ""
    abstract = " ".join((meta.get("abstract") or "").split())
    text = " ".join(filter(None, [title.lower(), abstract[:1500]]))
    top = predict(text, k=3)
    declared = normalize(meta.get("language"))
    best, conf = (top[0] if top else (None, 0.0))
    out = {"value": best or "und", "confidence": conf, "declared": declared, "top": top, "model": model_name(),
           "rule": RULE}

    # çok dilli mi? özetteki belirgin diller + açıkça başka dilde olan başlık
    letters, sentences, probs = segment_languages(abstract)
    total = sum(letters.values())
    langs = [c for c in letters if letters[c] >= MIX_LETTERS and sentences[c] >= MIX_SENTENCES
             and letters[c] >= MIX_SHARE * total]
    tl = title_language(title)
    if tl:
        out["title"] = tl
    if tl and tl != "en" and tl not in langs and set(langs) <= {"en"}:
        langs.append(tl)   # başlık başka dilde, özet (varsa) yalnızca İngilizce: İngilizce özet çeviridir
        letters[tl] = letters.get(tl, 0) + _letters(title)   # pay hesabında başlık da sayılır
        total += _letters(title)
    if len(langs) >= 2:
        out["mixed"] = {c: round(letters.get(c, 0) / total, 2) if total else 0.0 for c in langs}
        cands = [c for c in langs if c != "en"] or langs
        value = (declared if declared in cands else tl if tl in cands
                 else max(cands, key=lambda c: letters.get(c, 0)))
        n = sentences.get(value, 0)
        out.update(value=value, confidence=round(probs[value] / n, 4) if n else (conf if value == best else 0.0))
        if not declared:
            return {**out, "status": "filled"}
        if declared == value:
            return {**out, "status": "agree"}
        return {**out, "status": "disagree" if reliable else "corrected"}

    if not best:
        return {**out, "status": "unknown"}
    if not declared:
        return {**out, "status": "filled" if confident(top, FILL_MIN, FILL_RATIO) else "unknown"}
    if best == declared:
        return {**out, "status": "agree"}
    # küçük harf kısa başlıklarda bazen yanıltır ("reply to adelman et al" → fr): özgün yazımla tahmin kaynak diliyle
    # uyuşuyorsa uyuşuyor sayılır
    cased = predict(" ".join(filter(None, [title, abstract[:1500]])), k=1)
    if cased and cased[0][0] == declared:
        return {**out, "status": "agree", "value": declared, "confidence": cased[0][1]}
    # İngilizce dışında bildirilmiş dil İngilizceye düzeltilmez: İngilizce başlık / özet çoğu zaman çevirisidir
    if (not reliable and not (best == "en" and declared != "en") and confident(top, CORRECT_MIN, CORRECT_RATIO)
            and _letters(text) >= CORRECT_LETTERS):
        return {**out, "status": "corrected"}
    return {**out, "status": "disagree"}


def record_language(meta: dict) -> str:
    """Kaydın dil kodu; belirlenemezse boş dize (veritabanında 'bilinmiyor')."""
    declared = normalize(meta.get("language"))
    if declared:
        return declared
    res = validate(meta)
    return res["value"] if res["status"] == "filled" else ""
