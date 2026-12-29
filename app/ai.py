"""Yapay zekâ ağ geçidi (v4 hibrit kullanım kararı, 8 Kasım 2026).

Sağlayıcılar Admin > Ayarlar > Yapay zekâ'da tanımlanır (settings.json > "ai"): hazır bulut API'leri (Google Gemini —
ücretsiz katman —, OpenAI, Anthropic, OpenRouter, Groq, Mistral), OpenAI uyumlu herhangi bir yeni API (adres, anahtar,
model alanları girilerek) ve bilgisayardaki yerel uygulamalar (Ollama, LM Studio; Docker'dan host.docker.internal).
Dört istek biçimi (kind) vardır: gemini, openai (OpenAI uyumlu), anthropic, ollama. Her sağlayıcıda model, sağlayıcının
model listesinden seçilir (liste sunuyorsa) ya da elle yazılır.

Hız sınırı: sağlayıcı başına dakikalık ve günlük istek sınırı (rpm / rpd) uygulama tarafında uygulanır; günlük sayaç
veritabanında (app_state ai_usage:<sağlayıcı>:<tarih>, Pasifik saatiyle — Gemini kotaları gece yarısı PT'de sıfırlanır)
tutulur, sınıra gelince istek gönderilmez (ücretsiz katmanı aşmamak için). Kullanıcının e-postası hiçbir sağlayıcıya
gönderilmez; çağrılar Günlük'e içerik olmadan (görev, sağlayıcı, model, süre, belirteç) yazılır. Kayıt verisi (başlık /
özet / tam metin) bulut sağlayıcıya ancak sağlayıcıda "kayıt verisi gönderilebilir" onayı verilmişse gönderilir.
"""

from __future__ import annotations

import json
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from collections import deque
from datetime import datetime, timedelta, timezone

USER_AGENT = "Kasghar (research assistant)"
TIMEOUT = 60
KINDS = {"gemini": "Google Gemini API", "openai": "OpenAI uyumlu (/v1/chat/completions)",
         "anthropic": "Anthropic Messages API", "ollama": "Ollama (/api/chat)"}

# Hazır sağlayıcılar. limits: model adına göre varsayılan sınırlar (ilk eşleşen; kullanıcı değiştirebilir). Gemini
# ücretsiz katman sınırları sık değişir (Ekim 2026: Flash ~5 RPM / 20 RPD, Flash-Lite ~10–15 RPM / 500 RPD, Pro
# ücretsiz değil); güncel değer Google AI Studio > Rate limits'te görülür.
PRESETS = {
    "gemini": {"name": "Google Gemini (ücretsiz katman)", "kind": "gemini", "cloud": True, "key": "required",
               "base_url": "https://generativelanguage.googleapis.com/v1beta", "model": "gemini-flash-lite-latest",
               "key_url": "https://aistudio.google.com/apikey", "limits_url": "https://aistudio.google.com/rate-limit",
               "limits": [("flash-lite", 10, 500), ("flash", 5, 20), ("pro", 0, 0), ("", 5, 20)],
               "note": "Ücretsiz katmanda Google gönderilen içeriği ürünlerini geliştirmek için kullanabilir; "
                       "yayımlanmamış ya da gizli metin göndermeyin."},
    "openai": {"name": "OpenAI", "kind": "openai", "cloud": True, "key": "required",
               "base_url": "https://api.openai.com/v1", "model": "", "key_url": "https://platform.openai.com/api-keys"},
    "anthropic": {"name": "Anthropic (Claude)", "kind": "anthropic", "cloud": True, "key": "required",
                  "base_url": "https://api.anthropic.com/v1", "model": "", "key_url": "https://console.anthropic.com/settings/keys"},
    "openrouter": {"name": "OpenRouter", "kind": "openai", "cloud": True, "key": "required",
                   "base_url": "https://openrouter.ai/api/v1", "model": "", "key_url": "https://openrouter.ai/keys"},
    "groq": {"name": "Groq", "kind": "openai", "cloud": True, "key": "required",
             "base_url": "https://api.groq.com/openai/v1", "model": "", "key_url": "https://console.groq.com/keys"},
    "mistral": {"name": "Mistral", "kind": "openai", "cloud": True, "key": "required",
                "base_url": "https://api.mistral.ai/v1", "model": "", "key_url": "https://console.mistral.ai/api-keys"},
    "ollama": {"name": "Ollama (bu bilgisayarda)", "kind": "ollama", "cloud": False, "key": "none",
               "base_url": "http://host.docker.internal:11434", "model": "", "ctx": 8192,
               "note": "Ollama'yı Mac'te kurup çalıştırın (GPU ile); veri bilgisayardan çıkmaz. Öneri (16 GB bellek): "
                       "qwen3.5:9b (tarama önerisi, anahtar kelime; en isabetli), gemma3:4b (daha hızlı, daha az isabetli)."},
    "lmstudio": {"name": "LM Studio (bu bilgisayarda)", "kind": "openai", "cloud": False, "key": "optional",
                 "base_url": "http://host.docker.internal:1234/v1", "model": "",
                 "note": "Bağlam uzunluğu LM Studio'da model yüklenirken ayarlanır; buraya aynı değeri yazın."},
    "custom": {"name": "Yeni API", "kind": "openai", "cloud": True, "key": "optional", "base_url": "", "model": "",
               "note": "Adresi, anahtarı ve isteğe bağlı modeli girin; istek biçimi çoğu serviste OpenAI uyumludur."},
}

# Yapay zekâ görevleri (yönlendirme tablosu). READY: uygulamada çalışan görevler; diğerleri sırayla gelecek.
READY = {"keywords", "topic_screen", "topic_leak", "ta_screen", "ft_screen", "lang", "lang_filter", "relations", "duplicates", "pubtype", "prisma_report", "topic_ai", "sim_judge", "charms", "ref_match", "writing", "cite_check", "probast", "search_chat", "summary", "lib_extract", "lib_report", "translate", "semantic"}
TASKS = {
    "keywords": "Anahtar kelime ve arama sorgusu önerisi (d)",
    "topic_screen": "Anahtar kelime taramasında yapay zekâ bandına karar önerisi (j)",
    "topic_leak": "Anahtar kelime taramasında kaçak denetimi: örneklemde ikinci görüş ve kaçan eserlerden terim önerisi (j)",
    "topic_ai": "Konu benzerliği (n): gömme modeli (Ollama: bge-m3)",
    "sim_judge": "Konu benzerliğinde eşik bandına karar önerisi: PICOS ve çalışma tipi (n)",
    "ta_screen": "Başlık-özet taramasında karar önerisi (p)",
    "ft_screen": "Tam metin taramasında karar önerisi (s)",
    "charms": "Tam metinden veri çıkarımı: CHARMS (u); üç model",
    "ref_match": "Eksik tam metinlerde PDF ile kaynak eşleştirme önerisi (w)",
    "writing": "Makale yazımı: bölüm taslakları (z)",
    "probast": "Yanlılık riskinde sinyal sorularına öneri: PROBAST+AI / PROBAST (ü)",
    "cite_check": "Makale yazımında atıf denetimi: kaynak cümleyi destekliyor mu (z)",
    "lang": "Dil kararı: tespit edilemeyen ve kaynakla uyuşmayan kayıtlar",
    "lang_filter": "Dil karşılaştırmasında düz metinden süzgeç",
    "relations": "İlişki önerilerinde karar önerisi (ön baskı, düzeltme…)",
    "duplicates": "Mükerrer önerilerinde karar önerisi (kesin olmayanlar)",
    "pubtype": "Yayın türü önerisi: türü güvenilir bilinmeyen eserler (Ayarlar > Yayın türleri, h.)",
    "prisma_report": "PRISMA rapor metni (literatür taraması)",
    "translate": "Kütüphane: başlık ve özetin Türkçeye çevirisi (özgün metin korunur)",
    "search_chat": "Literatür taramasında sohbetle arama: istekten sorgu ve form önerisi",
    "summary": "Kütüphane: tam metinden yapılandırılmış özet (raporda eser özetleri de)",
    "lib_extract": "Kütüphane: işaretli eserlerden veri çıkarımı",
    "lib_report": "Kütüphane: işaretli eserlerden rapor metni",
    "semantic": "Kütüphane: anlamsal arama ve benzer eserler: gömme modeli (Ollama: bge-m3)",
}


class AIError(RuntimeError):
    pass


class HTTPError(AIError):
    """Sağlayıcı HTTP hatası (code: durum kodu)."""

    def __init__(self, msg: str, code: int):
        super().__init__(msg)
        self.code = code


class ConnectError(AIError):
    """Sağlayıcıya ulaşılamadı (Ollama kapalı, bilgisayar uykudan yeni uyandı, ağ yok): toplu görev durmaz, bekler."""


class LimitReached(AIError):
    def __init__(self, msg: str, retry_after: float | None = None):
        super().__init__(msg)
        self.retry_after = retry_after   # dakikalık sınırda bekleme süresi (sn); günlük sınırda None


# Bağlam penceresi: modelin bir istekte okuyabildiği belirteç sayısı (girdi + yanıt). Sağlayıcı başına
# ayarlanır (ctx); boşsa istek biçimine göre varsayılan. Ollama'ya num_ctx olarak gönderilir (gönderilmezse Ollama
# küçük bir varsayılanla uzun metni sessizce keser); diğerlerinde yalnızca girdi bütçesi için kullanılır.
DEFAULT_CTX = {"ollama": 8192, "gemini": 1_000_000, "anthropic": 200_000}
CTX_MIN, CTX_MAX = 2048, 2_000_000
CHARS_PER_TOKEN = 3   # temkinli (İngilizce ~4; sayılar, kısaltmalar ve Türkçe daha az)


def ctx_tokens(p: dict) -> int:
    return p.get("ctx") or DEFAULT_CTX.get(p.get("kind"), 32_768 if p.get("cloud") else 8192)


def input_budget(p: dict, max_tokens: int, reserve: int = 400) -> int:
    """İsteğe sığacak en çok girdi karakteri (bağlam − yanıt − yönerge payı)."""
    return max(2000, (ctx_tokens(p) - max_tokens - reserve) * CHARS_PER_TOKEN)


COOLDOWN_DEFAULT = 2   # yerel sağlayıcıda toplu görev istekleri arası varsayılan bekleme (sn)


def clean_hours(v) -> str | None:
    """Çalışma saatleri "SS-SS" (ör. "23-07": gece 23.00'ten sabah 07.00'ye); boş: her zaman."""
    v = str(v or "").strip()
    if not v:
        return None
    m = re.fullmatch(r"(\d{1,2})(?::00)?\s*-\s*(\d{1,2})(?::00)?", v)
    if not m or not all(0 <= int(x) <= 23 for x in m.groups()) or m.group(1) == m.group(2):
        raise AIError("Çalışma saatlerini SS-SS biçiminde yazın (ör. 23-07); boş bırakırsanız her zaman çalışır.")
    return f"{int(m.group(1)):02d}-{int(m.group(2)):02d}"


def in_hours(hours: str | None, hour: int) -> bool:
    if not hours:
        return True
    a, b = (int(x) for x in hours.split("-"))
    return a <= hour < b if a < b else (hour >= a or hour < b)


def default_limits(preset: str, model: str) -> tuple[int | None, int | None]:
    """Hazır sağlayıcının model adına göre varsayılan (dakikalık, günlük) istek sınırı; yoksa (None, None)."""
    for part, rpm, rpd in PRESETS.get(preset, {}).get("limits", []):
        if part in (model or "").lower():
            return rpm, rpd
    return None, None


def clean_provider(d: dict, old: dict | None = None) -> dict:
    """Sağlayıcı kaydını doğrular. api_key verilmezse (None) eskisi korunur, "" silinir."""
    old = old or {}
    preset = d.get("preset") or old.get("preset") or "custom"
    if preset not in PRESETS:
        raise AIError("Bilinmeyen sağlayıcı türü.")
    p = PRESETS[preset]
    kind = d.get("kind") or old.get("kind") or p["kind"]
    if kind not in KINDS:
        raise AIError("Bilinmeyen istek biçimi.")
    base = (d.get("base_url") if d.get("base_url") is not None else old.get("base_url") or p["base_url"]).strip().rstrip("/")
    if not re.match(r"^https?://[^\s/]+", base):
        raise AIError("Geçerli bir adres girin (http:// ya da https:// ile).")
    name = (d.get("name") or old.get("name") or p["name"]).strip()[:80]
    model = (d.get("model") if d.get("model") is not None else old.get("model") or p.get("model") or "").strip()[:120]

    def num(k):
        v = d.get(k, old.get(k))
        if v in (None, ""):
            return None
        try:
            return max(0, int(v))
        except (TypeError, ValueError):
            raise AIError("Sınırlar ve bağlam penceresi tam sayı olmalı.")
    out = {"id": old.get("id") or uuid.uuid4().hex[:10], "preset": preset, "kind": kind, "name": name, "base_url": base,
           "model": model, "enabled": bool(d.get("enabled", old.get("enabled", True))),
           "cloud": bool(d.get("cloud", old.get("cloud", p["cloud"]))),
           "allow_data": bool(d.get("allow_data", old.get("allow_data", not p["cloud"]))),
           "rpm": num("rpm"), "rpd": num("rpd"), "ctx": num("ctx") if "ctx" in d or "ctx" in old else p.get("ctx"),
           # yerel modelde yük sınırı — toplu görevde istekler arası bekleme (sn), işlemci çekirdeği (Ollama
           # num_thread), görevlerin çalışacağı saatler ("23-07"; boş: her zaman)
           "cooldown": num("cooldown") if "cooldown" in d or "cooldown" in old else (None if p["cloud"] else COOLDOWN_DEFAULT),
           "threads": num("threads"), "hours": clean_hours(d.get("hours", old.get("hours")))}
    if out["threads"] is not None and not 1 <= out["threads"] <= 64:
        raise AIError("İşlemci çekirdeği sınırı 1 ile 64 arasında olmalı (boş: sınırsız).")
    if out["cooldown"] is not None and out["cooldown"] > 600:
        raise AIError("İstekler arası bekleme en çok 600 sn olabilir.")
    if out["ctx"] is not None and not CTX_MIN <= out["ctx"] <= CTX_MAX:
        raise AIError(f"Bağlam penceresi {CTX_MIN:,} ile {CTX_MAX:,} belirteç arasında olmalı (boş: varsayılan).".replace(",", "."))
    key = d.get("api_key")
    out["api_key"] = old.get("api_key") if key is None else (key.strip() or None)
    if p["key"] == "required" and not out["api_key"]:
        raise AIError("Bu sağlayıcı için API anahtarı gerekli.")
    if out["rpm"] is None and out["rpd"] is None and p.get("limits"):
        out["rpm"], out["rpd"] = default_limits(preset, model)
    return out


def public(p: dict) -> dict:
    """Arayüze gönderilen görünüm: anahtar yok, yalnızca kayıtlı mı ve son 4 karakteri."""
    k = p.get("api_key") or ""
    return {**{x: v for x, v in p.items() if x != "api_key"}, "key_set": bool(k), "key_hint": k[-4:] if len(k) >= 12 else None}


# --- istekler --------------------------------------------------------------------------------------------------

def _request(url: str, headers: dict, body: dict | None = None, timeout: int = TIMEOUT) -> dict:
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method="POST" if body is not None else "GET",
                                 headers={"User-Agent": USER_AGENT, "Accept": "application/json",
                                          **({"Content-Type": "application/json"} if body is not None else {}), **headers})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8") or "{}")
    except urllib.error.HTTPError as e:
        try:
            detail = json.loads(e.read().decode("utf-8", "replace"))
            msg = (detail.get("error") or {}).get("message") if isinstance(detail.get("error"), dict) else detail.get("error")
            msg = msg or detail.get("message") or str(detail)[:300]
        except Exception:
            msg = e.reason
        if e.code == 429:
            raise HTTPError(f"Sağlayıcının hız / kota sınırı aşıldı (HTTP 429): {msg}", e.code)
        if e.code in (401, 403):
            raise HTTPError(f"Yetki hatası (HTTP {e.code}): API anahtarını denetleyin. {msg}", e.code)
        raise HTTPError(f"HTTP {e.code}: {msg}", e.code)
    except urllib.error.URLError as e:
        raise ConnectError(f"Bağlanılamadı: {e.reason}. Adres doğru mu, uygulama / servis çalışıyor mu?")
    except (TimeoutError, OSError) as e:
        raise ConnectError(f"Bağlantı hatası: {e}")
    except ValueError:
        raise AIError("Sağlayıcı geçersiz bir yanıt döndürdü.")


def _headers(p: dict) -> dict:
    k = p.get("api_key")
    if p["kind"] == "gemini":
        return {"x-goog-api-key": k} if k else {}
    if p["kind"] == "anthropic":
        return {"x-api-key": k or "", "anthropic-version": "2023-06-01"}
    return {"Authorization": f"Bearer {k}"} if k else {}


def list_models(p: dict) -> list[dict]:
    """Sağlayıcının sunduğu modeller: [{id, name}] (üretken / sohbet modelleri)."""
    base, kind = p["base_url"], p["kind"]
    if kind == "gemini":
        out, token = [], None
        for _ in range(10):
            q = "?pageSize=200" + (f"&pageToken={urllib.parse.quote(token)}" if token else "")
            r = _request(f"{base}/models{q}", _headers(p), timeout=20)
            for m in r.get("models") or []:
                if "generateContent" in (m.get("supportedGenerationMethods") or []):
                    mid = (m.get("name") or "").removeprefix("models/")
                    out.append({"id": mid, "name": m.get("displayName") or mid})
            token = r.get("nextPageToken")
            if not token:
                break
        return out
    if kind == "ollama":
        r = _request(f"{base}/api/tags", {}, timeout=10)
        return [{"id": m["name"], "name": m["name"]} for m in r.get("models") or [] if m.get("name")]
    r = _request(f"{base}/models", _headers(p), timeout=20)
    items = r.get("data") if isinstance(r.get("data"), list) else r.get("models") or []
    return sorted(({"id": m.get("id"), "name": m.get("display_name") or m.get("name") or m.get("id")}
                   for m in items if isinstance(m, dict) and m.get("id")), key=lambda x: x["id"])


# Ollama modeli istekten sonra bellekte ne kadar tutsun. Ollama'nın varsayılanı 5 dk: 16 GB'lık Mac'te 9B model
# (~6,5 GB) Docker ve PostgreSQL'le birlikte belleği doldurup sistemi swap'a itiyordu. Tek seferlik isteklerde kısa;
# toplu görevde istekler arasında yeniden yüklenmesin diye görev boyunca tutulur, görev bitince boşaltılır (unload).
KEEP_ALIVE_ONCE = "30s"
KEEP_ALIVE_TASK = "5m"


def single_model(p: dict) -> None:
    """Ollama'da yalnızca bu model (bu bağlam penceresiyle) yüklü kalsın. Aynı model farklı bağlamla (ör.
    “Ollama” ve “Ollama 32k”) ya da başka bir model birlikte yüklenirse bellek ikiye katlanıp 16 GB'lık Mac'i
    kilitleyebiliyordu: yeni istekten önce diğerleri boşaltılır."""
    try:
        loaded = (_request(f"{p['base_url']}/api/ps", {}, timeout=5).get("models") or [])
    except AIError:
        return
    for m in loaded:
        name, ctx = m.get("name") or m.get("model"), m.get("context_length")
        if name != p["model"] or (ctx and ctx != ctx_tokens(p)):
            try:
                _request(f"{p['base_url']}/api/generate", {}, {"model": name, "keep_alive": 0}, timeout=30)
            except AIError:
                pass


def unload(p: dict) -> None:
    """Ollama modelini bellekten hemen boşaltır (toplu görev bitince). Hata önemsizdir."""
    if p.get("kind") != "ollama" or not p.get("model"):
        return
    try:
        _request(f"{p['base_url']}/api/generate", {}, {"model": p["model"], "keep_alive": 0}, timeout=30)
    except AIError:
        pass


# 4.1.1 yanıt şeması (ai_layer): Ollama format, Gemini responseJsonSchema, OpenAI uyumlu response_format (json_schema);
# Anthropic'te şema yönergededir. Şemayı reddeden OpenAI uyumlu / Gemini servisi (HTTP 400) bir kez şemasız denenir ve
# bu sağlayıcı-model için şema bir daha gönderilmez (uygulama açık kaldıkça); doğrulama her durumda kodda yapılır.
_NO_SCHEMA: set[tuple] = set()


def generate(p: dict, prompt: str, system: str | None = None, max_tokens: int = 512, temperature: float = 0.2,
             json_mode: bool = False, keep_alive: str | None = None, schema: dict | None = None) -> dict:
    """Tek istek: {text, input_tokens, output_tokens}. Sınır denetimi ve kayıt call()'da. json_mode: yanıt JSON
    (Ollama format, Gemini responseMimeType; diğerlerinde yönergeyle); schema: yanıt bu JSON şemasıyla kısıtlanır."""
    if schema is not None and (p.get("base_url"), p.get("model")) not in _NO_SCHEMA and p.get("kind") in ("openai", "gemini"):
        try:
            return _generate(p, prompt, system, max_tokens, temperature, True, keep_alive, schema)
        except HTTPError as e:
            if e.code != 400:
                raise
            _NO_SCHEMA.add((p.get("base_url"), p.get("model")))
    return _generate(p, prompt, system, max_tokens, temperature, json_mode or schema is not None, keep_alive,
                     schema if p.get("kind") == "ollama" else None)


def _generate(p: dict, prompt: str, system: str | None, max_tokens: int, temperature: float, json_mode: bool,
              keep_alive: str | None, schema: dict | None) -> dict:
    if not p.get("model"):
        raise AIError("Model seçilmemiş.")
    base, kind, model = p["base_url"], p["kind"], p["model"]
    if kind == "gemini":
        body = {"contents": [{"role": "user", "parts": [{"text": prompt}]}],
                "generationConfig": {"maxOutputTokens": max_tokens, "temperature": temperature,
                                     **({"responseMimeType": "application/json"} if json_mode else {}),
                                     **({"responseJsonSchema": schema} if schema else {})}}
        if system:
            body["systemInstruction"] = {"parts": [{"text": system}]}
        r = _request(f"{base}/models/{urllib.parse.quote(model)}:generateContent", _headers(p), body)
        cands = r.get("candidates") or []
        text = "".join(x.get("text", "") for x in ((cands[0].get("content") or {}).get("parts") or [])) if cands else ""
        if not cands:
            reason = (r.get("promptFeedback") or {}).get("blockReason")
            raise AIError(f"Yanıt yok{f' (engellendi: {reason})' if reason else ''}.")
        if not text and cands[0].get("finishReason") == "MAX_TOKENS":
            raise AIError("Yanıt, yanıt uzunluğu sınırına takıldı (düşünen modellerde düşünme payı da sayılır).")
        u = r.get("usageMetadata") or {}
        return {"text": text, "input_tokens": u.get("promptTokenCount"), "output_tokens": u.get("candidatesTokenCount")}
    if kind == "anthropic":
        body = {"model": model, "max_tokens": max_tokens, "temperature": temperature,
                "messages": [{"role": "user", "content": prompt}]}
        if system:
            body["system"] = system
        r = _request(f"{base}/messages", _headers(p), body)
        text = "".join(x.get("text", "") for x in r.get("content") or [] if x.get("type") == "text")
        u = r.get("usage") or {}
        return {"text": text, "input_tokens": u.get("input_tokens"), "output_tokens": u.get("output_tokens")}
    msgs = ([{"role": "system", "content": system}] if system else []) + [{"role": "user", "content": prompt}]
    if kind == "ollama":
        # think: false — düşünen modellerde (qwen3.5…) düşünme belirteçleri yanıt payını tüketmesin
        body = {"model": model, "messages": msgs, "stream": False, "think": False, "keep_alive": keep_alive or KEEP_ALIVE_ONCE,
                "options": {"temperature": temperature, "num_predict": max_tokens, "num_ctx": ctx_tokens(p)}}
        if p.get("threads"):
            body["options"]["num_thread"] = p["threads"]
        single_model(p)
        if json_mode:
            body["format"] = schema or "json"
        r = _request(f"{base}/api/chat", {}, body, timeout=600)
        return {"text": (r.get("message") or {}).get("content", ""), "input_tokens": r.get("prompt_eval_count"),
                "output_tokens": r.get("eval_count")}
    body = {"model": model, "messages": msgs, "max_tokens": max_tokens, "temperature": temperature}
    if schema:
        body["response_format"] = {"type": "json_schema", "json_schema": {"name": "result", "schema": schema}}
    r = _request(f"{base}/chat/completions", _headers(p), body,
                 timeout=TIMEOUT if p.get("cloud") else 600)   # yerel uygulama: model yüklenirken uzun sürebilir
    ch = r.get("choices") or []
    u = r.get("usage") or {}
    return {"text": ((ch[0].get("message") or {}).get("content") or "") if ch else "",
            "input_tokens": u.get("prompt_tokens"), "output_tokens": u.get("completion_tokens")}


def embed(p: dict, texts: list[str], keep_alive: str | None = None) -> dict:
    """3.1.12 gömme (embedding) isteği: {vectors: [[float]], input_tokens}. Ollama /api/embed, OpenAI uyumlu
    /embeddings, Gemini batchEmbedContents; Anthropic'in gömme API'si yok."""
    if not p.get("model"):
        raise AIError("Gömme modeli seçilmemiş.")
    base, kind, model = p["base_url"], p["kind"], p["model"]
    if kind == "ollama":
        body = {"model": model, "input": texts, "truncate": True, "keep_alive": keep_alive or KEEP_ALIVE_ONCE,
                "options": {"num_ctx": ctx_tokens(p)}}
        if p.get("threads"):
            body["options"]["num_thread"] = p["threads"]
        single_model(p)
        r = _request(f"{base}/api/embed", {}, body, timeout=600)
        vecs = r.get("embeddings") or []
        tokens = r.get("prompt_eval_count")
    elif kind == "gemini":
        m = model if model.startswith("models/") else f"models/{model}"
        r = _request(f"{base}/{m}:batchEmbedContents", _headers(p),
                     {"requests": [{"model": m, "content": {"parts": [{"text": x}]}} for x in texts]})
        vecs = [e.get("values") or [] for e in r.get("embeddings") or []]
        tokens = None
    elif kind == "openai":
        r = _request(f"{base}/embeddings", _headers(p), {"model": model, "input": texts},
                     timeout=TIMEOUT if p.get("cloud") else 600)
        vecs = [d.get("embedding") or [] for d in sorted(r.get("data") or [], key=lambda d: d.get("index", 0))]
        tokens = (r.get("usage") or {}).get("prompt_tokens")
    else:
        raise AIError(f"“{p['name']}” gömme (embedding) desteklemiyor; Ollama, OpenAI uyumlu ya da Gemini sağlayıcısı seçin.")
    if len(vecs) != len(texts) or any(not v for v in vecs):
        raise AIError("Sağlayıcı gömme vektörü döndürmedi (model bir gömme modeli mi?).")
    return {"vectors": vecs, "input_tokens": tokens, "output_tokens": None}


# --- hız sınırı ------------------------------------------------------------------------------------------------

_PT = timezone(timedelta(hours=-8))   # kotaların sıfırlandığı Pasifik saati (yaz saati farkı önemsiz: temkinli)
_minute: dict[str, deque] = {}
_local_locks: dict[str, threading.Lock] = {}   # yerel sağlayıcı adresi → tek istek
_conn_logged: dict[str, float] = {}
_lock = threading.Lock()


def usage_key(pid: str) -> str:
    return f"ai_usage:{pid}:{datetime.now(_PT).date().isoformat()}"


class Gateway:
    """Sağlayıcı çağrıları: sınır denetimi, sayaç, günlük kaydı. store: (get(key) -> str|None, set(key, value))."""

    def __init__(self, get_state, set_state, log=None):
        self.get_state, self.set_state, self.log = get_state, set_state, log

    def used_today(self, pid: str) -> int:
        try:
            return int(self.get_state(usage_key(pid)) or 0)
        except (TypeError, ValueError):
            return 0

    def check(self, p: dict) -> None:
        if p.get("rpd") is not None and self.used_today(p["id"]) >= p["rpd"]:
            raise LimitReached(f"“{p['name']}” için günlük istek sınırına ({p['rpd']}) ulaşıldı; sayaç Pasifik saatiyle "
                               "gece yarısı sıfırlanır (Türkiye saatiyle 11.00).")
        if p.get("rpm") is not None:
            with _lock:
                q = _minute.setdefault(p["id"], deque())
                now = time.monotonic()
                while q and now - q[0] > 60:
                    q.popleft()
                if len(q) >= p["rpm"]:
                    wait = (60 - (now - q[0]) + 1) if q else 60
                    raise LimitReached(f"“{p['name']}” için dakikalık istek sınırına ({p['rpm']}) ulaşıldı; "
                                       f"{int(wait)} sn sonra yeniden deneyin.", retry_after=wait)

    def call(self, p: dict, prompt: str, task: str, system: str | None = None, max_tokens: int = 512,
             record_data: bool = False, json_mode: bool = False, temperature: float = 0.2,
             keep_alive: str | None = None, schema: dict | None = None) -> dict:
        """Görev çağrısı. record_data: istek kayıt verisi (başlık / özet / tam metin) içeriyor mu (bulutta onay ister);
        schema: yanıtın JSON şeması (ai_layer)."""
        return self._invoke(p, task, record_data,
                            lambda: generate(p, prompt, system, max_tokens, temperature, json_mode, keep_alive, schema))

    def embed(self, p: dict, texts: list[str], task: str, record_data: bool = True,
              keep_alive: str | None = None) -> dict:
        """3.1.12 gömme çağrısı (aynı sınırlar, sayaç ve günlük; bir istek = bir toplu gömme)."""
        return self._invoke(p, task, record_data, lambda: embed(p, texts, keep_alive))

    def _invoke(self, p: dict, task: str, record_data: bool, fn) -> dict:
        if not p.get("enabled", True):
            raise AIError(f"“{p['name']}” kapalı.")
        if record_data and p.get("cloud") and not p.get("allow_data"):
            raise AIError(f"“{p['name']}” bulut sağlayıcısına kayıt verisi gönderme onayı verilmemiş (Admin > Ayarlar > Yapay zekâ).")
        self.check(p)
        local = None if p.get("cloud") else _local_locks.setdefault(p["base_url"], threading.Lock())
        with _lock:
            _minute.setdefault(p["id"], deque()).append(time.monotonic())
        self.set_state(usage_key(p["id"]), str(self.used_today(p["id"]) + 1))
        t0 = time.time()
        try:
            if local:   # yerel uygulamaya aynı anda tek istek (görev + anahtar kelime önerisi üst üste binmesin)
                with local:
                    t0 = time.time()
                    out = fn()
            else:
                out = fn()
        except AIError as e:
            # bağlantı hatası (Ollama kapalı) görev beklerken dakikada bir tekrarlanır: Günlük'e 10 dk'da bir yazılır
            quiet = isinstance(e, ConnectError) and time.monotonic() - _conn_logged.get(p["id"], -1e9) < 600
            if isinstance(e, ConnectError) and not quiet:
                _conn_logged[p["id"]] = time.monotonic()
            if self.log and not quiet:
                self.log("ai_error", f"Yapay zekâ çağrısı başarısız ({p['name']}, {p.get('model')}, {task}): {e}",
                         {"provider": p["id"], "model": p.get("model"), "task": task}, "warn")
            raise
        dur = round(time.time() - t0, 2)
        if self.log:   # içerik yazılmaz
            self.log("ai_call", f"Yapay zekâ çağrısı: {p['name']} · {p.get('model')} · {task} · {dur} sn",
                     {"provider": p["id"], "model": p.get("model"), "task": task, "duration_s": dur,
                      "input_tokens": out.get("input_tokens"), "output_tokens": out.get("output_tokens")}, "info")
        return {**out, "duration_s": dur}
