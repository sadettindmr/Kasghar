"""Dil tespit araçları (4.1.11): fastText'in yanında kısa metinde (akademik başlık) güçlü yerleşik modeller.

Her araç bir `Detector`: anahtar, görünen ad, sürüm, `available()` ve `predict_many(metinler)` → metin başına en olası
dil (iki harfli kod, olasılık) ya da None. Uygulama araç adına göre dallanmaz: yeni araç = alt sınıf + DETECTORS.
Sonuçlar eser başına `lang_votes` tablosunda (detector = anahtar); yapay zekâ modelleri de aynı tabloda
(detector = "ai:<model>", api_ai_judge). Hepsi çevrimdışı çalışır (ağ isteği yok).

- fastText lid.176 (lang.py; kayıt başına tespit record_annotations'ta; burada yalnızca başlık / özet ayrı ayrı)
- MillID-tiny v1.5 (Baobab Tech, Apache-2.0; ~11 MB ONNX, 1.641 dil-yazı etiketi; 20–80 karakterde yüksek doğruluk).
  Model klasörü MILLID_MODEL (Dockerfile'larda ADD --checksum); ilk 255 bayta bakar.
- Lingua (lingua-language-detector, Apache-2.0; 1–5 harflik n-gram + kural, kısa metin için). Aday diller
  LINGUA_LANGS ile sınırlıdır (kütüphanede görülen diller): az aday dil kısa metinde doğruluğu artırır. Modeller
  görev sürerken bellekte tutulur, görev bitince bırakılır (release).

Eserin tek sonucu (`vote`): özetin dili (özet yoksa başlığın); başlık ve özet sonuçları ayrıca saklanır (arayüzde
üzerine gelince görünür)."""

from __future__ import annotations

import os
import re
import threading

import lang

MIN_LETTERS = 12        # daha kısa metinde tahmin yapılmaz (lang.MIN_LETTERS ile aynı)
ABSTRACT_MIN = 80       # bundan kısa özet karar dayanağı sayılmaz (ai_judge.ABSTRACT_MIN ile aynı)
ABSTRACT_CHARS = 1000   # özetin bakılan kısmı

# ISO 639-3 bireysel dil kodu → iki harfli kod (MillID etiketleri; lang.ISO639_2'de olmayanlar)
ISO639_3 = {
    "cmn": "zh", "arb": "ar", "pes": "fa", "prs": "fa", "zsm": "ms", "nob": "nb", "nno": "nn", "ekk": "et",
    "lvs": "lv", "swh": "sw", "swa": "sw", "uzn": "uz", "uzb": "uz", "azj": "az", "khk": "mn", "npi": "ne",
    "ory": "or", "ydd": "yi", "als": "sq", "tgl": "tl", "fil": "tl", "bel": "be", "tam": "ta", "tel": "te",
    "mar": "mr", "guj": "gu", "pan": "pa", "kan": "kn", "mal": "ml", "sin": "si", "mya": "my", "khm": "km",
    "lao": "lo", "amh": "am", "som": "so", "hau": "ha", "yor": "yo", "ibo": "ig", "zul": "zu", "xho": "xh",
    "gle": "ga", "mlt": "mt", "ltz": "lb",
}


# MillID'nin aday dilleri: kütüphanede görülen diller (kaynakların bildirdiği diller; Lingua'nınkiler + diğerleri)
LIB_LANGS = {"en", "es", "de", "zh", "fr", "pt", "ru", "id", "tr", "ja", "it", "th", "vi", "cs", "hu", "nl", "uk", "pl", "sv",
             "ko", "nb", "no", "nn", "fa", "da", "lt", "el", "hr", "ro", "fi", "ar", "ca", "ms", "sl", "he", "az", "et", "la",
             "uz", "sr", "bs", "is", "ur", "cy", "eo", "sk", "bg", "lv", "hi", "bn", "ka", "hy", "mk", "sq", "kk", "af", "gl", "eu"}


def code(label: str | None) -> str | None:
    """'eng_Latn', 'cmn_Hani', 'EN', 'tur' → iki harfli kod; belirsiz ('und_Latn') → None."""
    if not label:
        return None
    base = str(label).split("_")[0].strip().lower()
    return ISO639_3.get(base) or lang.normalize(base)


def _letters(text: str | None) -> int:
    return sum(ch.isalpha() for ch in text or "")


class Detector:
    key = ""
    name = ""
    version = ""
    note = ""          # arayüzde kısa açıklama

    def available(self) -> bool:
        return False

    def predict_many(self, texts: list[str]) -> list[tuple[str, float] | None]:
        raise NotImplementedError

    def release(self) -> None:
        """Bellekteki modeli bırakır (toplu görev bitince)."""

    def info(self) -> dict:
        return {"key": self.key, "name": self.name, "version": self.version, "note": self.note,
                "available": self.available(), "kind": "prob"}


class FastTextDetector(Detector):
    key, name, version = "fasttext", "fastText", "lid176"
    note = "fastText lid.176 (176 dil)"

    def available(self) -> bool:
        return lang.model_name().startswith("fasttext")

    def predict_many(self, texts):
        out = []
        for t in texts:
            top = lang.predict(t.lower(), k=1) if _letters(t) >= MIN_LETTERS else []   # başlıklar küçük harfle (lang.py)
            out.append(top[0] if top else None)
        return out


class MillIDDetector(Detector):
    key, name, version = "millid", "MillID", "tiny-v1.5"
    note = "MillID-tiny v1.5 (kısa metin; kütüphanede görülen diller)"
    THREADS = 2

    def __init__(self):
        self._model, self._tried, self._lock = None, False, threading.Lock()
        self._map, self._codes = None, []

    def _path(self) -> str:
        return os.environ.get("MILLID_MODEL", "/opt/models/millid-tiny-v1.5")

    def _load(self):
        if self._tried:
            return self._model
        with self._lock:
            if not self._tried:
                try:
                    if os.path.isfile(os.path.join(self._path(), "config.json")):
                        import numpy as np
                        from millid import LanguageIdentifier
                        m = LanguageIdentifier(self._path(), threads=self.THREADS, batch_size=64)
                        # aday diller: etiketler (dil-yazı) iki harfli koda toplanır, yalnızca LIB_LANGS (1.641 etiketin
                        # nadir dilleri kısa İngilizce başlıkları çekiyordu: "Reply to Adelman et al" → Pangasinan)
                        self._codes = sorted({c for lab in m.labels if (c := code(lab)) in LIB_LANGS})
                        col = {c: i for i, c in enumerate(self._codes)}
                        self._map = np.zeros((len(m.labels), len(self._codes)), dtype=np.float32)
                        for i, lab in enumerate(m.labels):
                            if (c := code(lab)) in col:
                                self._map[i, col[c]] = 1.0
                        self._model = m
                except Exception as e:   # paket / model yok: araç kullanılamaz
                    print(f"MillID yüklenemedi ({self._path()}): {e}", flush=True)
                    self._model = None
                self._tried = True
        return self._model

    def available(self) -> bool:
        if self._model is not None:
            return True
        try:
            import importlib.util
            return importlib.util.find_spec("millid") is not None and os.path.isfile(os.path.join(self._path(), "config.json"))
        except (ImportError, ValueError):
            return False

    def predict_many(self, texts):
        m = self._load()
        out: list = [None] * len(texts)
        idx = [i for i, t in enumerate(texts) if _letters(t) >= MIN_LETTERS]
        if not m or not idx:
            return out
        # küçük harfle ("Her Kelime Büyük" başlıklar İngilizce sayılmıyordu; noktalı büyük İ toplu kipte diğer metinlerin
        # puanını da değiştiriyordu, küçük harfte kalmaz). Olasılık aday diller arasında (Lingua gibi)
        probs = m.probabilities([" ".join(texts[i].lower().split()) for i in idx]) @ self._map
        for row, i in enumerate(idx):
            tot = float(probs[row].sum())
            if tot <= 0:
                continue
            j = int(probs[row].argmax())
            out[i] = (self._codes[j], round(float(probs[row, j]) / tot, 4))
        return out

    def release(self):
        with self._lock:
            self._model, self._tried, self._map = None, False, None


# Lingua'nın aday dilleri: kütüphanede görülen diller (Lingua'nın desteklediği; Özbekçe desteklenmiyor)
LINGUA_LANGS = ["en", "es", "de", "zh", "fr", "pt", "ru", "id", "tr", "ja", "it", "th", "vi", "cs", "hu", "nl", "uk", "pl",
                "sv", "ko", "nb", "fa", "da", "lt", "el", "hr", "ro", "fi", "ar", "ca", "ms", "sl", "he", "az", "et", "la"]


class LinguaDetector(Detector):
    key, name, version = "lingua", "Lingua", "2.2.0"
    note = "Lingua (kısa metin; kütüphanede görülen 36 dil)"

    def __init__(self):
        self._det, self._lock = None, threading.Lock()

    def available(self) -> bool:
        try:
            import importlib.util
            return importlib.util.find_spec("lingua") is not None
        except (ImportError, ValueError):
            return False

    def _load(self):
        with self._lock:
            if self._det is None and self.available():
                from lingua import IsoCode639_1, LanguageDetectorBuilder
                codes = [getattr(IsoCode639_1, c.upper()) for c in LINGUA_LANGS if hasattr(IsoCode639_1, c.upper())]
                self._det = LanguageDetectorBuilder.from_iso_codes_639_1(*codes).build()
            return self._det

    def predict_many(self, texts):
        d = self._load()
        if not d:
            return [None] * len(texts)
        out: list = []
        for t in texts:
            if _letters(t) < MIN_LETTERS:
                out.append(None)
                continue
            vals = d.compute_language_confidence_values(" ".join(t.split()))
            if not vals:
                out.append(None)
                continue
            best = vals[0]
            c = code(best.language.iso_code_639_1.name)
            out.append((c, round(float(best.value), 4)) if c else None)
        return out

    def release(self):
        with self._lock:
            self._det = None


DETECTORS: dict[str, Detector] = {d.key: d for d in (FastTextDetector(), MillIDDetector(), LinguaDetector())}
EXTRA = ("millid", "lingua")   # fastText'e ek, toplu taramada çalışan araçlar (fastText'in sonucu dil tespitinde)


def has_abstract(abstract: str | None) -> bool:
    return len(re.sub(r"\s+", " ", abstract or "").strip()) >= ABSTRACT_MIN


def vote_rows(det: Detector, works: list[dict]) -> list[dict]:
    """works: [{rid, title, abstract}] → araç başına eser sonucu {rid, value, confidence, title, title_p, abstract,
    abstract_p}. Tek sonuç: özetin dili (özet yoksa başlığın); ikisi de yoksa 'und'."""
    titles = det.predict_many([w.get("title") or "" for w in works])
    abs_idx = [i for i, w in enumerate(works) if has_abstract(w.get("abstract"))]
    abstracts = det.predict_many([" ".join((works[i]["abstract"] or "").split())[:ABSTRACT_CHARS] for i in abs_idx])
    ab = dict(zip(abs_idx, abstracts))
    out = []
    for i, w in enumerate(works):
        t, a = titles[i], ab.get(i)
        final = a or t
        out.append({"rid": w["rid"], "value": final[0] if final else "und", "confidence": final[1] if final else None,
                    "title": t[0] if t else None, "title_p": t[1] if t else None,
                    "abstract": a[0] if a else None, "abstract_p": a[1] if a else None})
    return out
