"""Yapay zekâ model önerisi (Admin > Ayarlar > Yapay zekâ > Görev yönlendirme; 4.0.3).

Uygulamanın çalıştığı bilgisayarın donanımı kendiliğinden okunur (konteynerin gördüğü çekirdek / bellek, mimari,
Docker Desktop; bilgisayarın belleği Docker Desktop'ta tahmin edilir, kullanıcı düzeltebilir) ve yerel Ollama'daki
yüklü modeller listelenir. Her görev için modele ayrılabilecek belleğe sığan en uygun yerel model önerilir: yüklü
model önce, yoksa Ollama kütüphanesinden indirilecek model. Öneriler yerel model (Ollama) içindir; bulut sağlayıcı
seçilen görevde not düşülür. Saf hesap (`recommend`) ile okuma (`detect`, `ollama_info`) ayrı: testler saf hesabı
sahte donanımla sınar.
"""

from __future__ import annotations

import os
import platform
import re

# Görev profili: boy (small: hızlı, çok eser; medium: toplu ama nitelikli; large: az eser, en iyi nitelik;
# embed: gömme modeli), bağlam penceresi (belirteç). Görev anahtarları ai.TASKS ile aynı.
PROFILES = {
    "keywords": ("large", 8192),
    "topic_screen": ("medium", 4096),
    "topic_leak": ("large", 8192),
    "topic_ai": ("embed", 8192),
    "sim_judge": ("medium", 8192),
    "ta_screen": ("medium", 8192),
    "ft_screen": ("large", 32768),
    "charms": ("large", 32768),
    "probast": ("large", 32768),
    "ref_match": ("medium", 8192),
    "writing": ("large", 32768),
    "cite_check": ("medium", 8192),
    "lang": ("small", 4096),
    "lang_filter": ("medium", 4096),
    "relations": ("small", 4096),
    "duplicates": ("medium", 4096),
    "pubtype": ("small", 4096),
    "prisma_report": ("large", 8192),
    "translate": ("medium", 8192),
    "search_chat": ("medium", 4096),
    "summary": ("medium", 16384),
    "lib_extract": ("large", 32768),
    "lib_report": ("large", 32768),
    "semantic": ("embed", 8192),
}
# Boy başına parametre üst sınırı (milyar; hız) ve modele ayrılan belleğin kullanılabilecek payı (toplu görevlerde
# bilgisayar başka işlere de yetsin diye pay)
TIER = {"small": (4.5, 0.45), "medium": (14.0, 0.75), "large": (999.0, 1.0)}
WHY = {
    "small": "Çok eserde kısa karar: küçük ve hızlı model yeterli.",
    "medium": "Toplu ama nitelik isteyen görev: belleğe rahat sığan orta boy model.",
    "large": "Az sayıda istek, nitelik önemli: belleğe sığan en büyük model.",
    "embed": "Gömme (vektör) modeli: çok dilli, küçük.",
}
# Ollama kütüphanesinden önerilebilecek modeller: (ad, parametre milyar, disk / bellek GB, Q4)
LIBRARY = [
    ("qwen3:1.7b", 1.7, 1.4), ("gemma3:4b", 4.3, 3.3), ("qwen3:8b", 8.2, 5.2), ("gemma3:12b", 12.2, 8.1),
    ("qwen3:14b", 14.8, 9.3), ("gemma3:27b", 27.4, 17.0), ("qwen3:32b", 32.8, 20.0), ("llama3.3:70b", 70.6, 43.0),
]
EMBED_DEFAULT = ("bge-m3", 0.57, 1.2)
EMBED_HINT = re.compile(r"embed|bge|e5|minilm|nomic|gte|bert", re.I)
COMMON_GB = (8, 16, 18, 24, 32, 36, 48, 64, 96, 128, 192)


def _read(path: str) -> str:
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return f.read()
    except OSError:
        return ""


def detect() -> dict:
    """Konteynerin gördüğü donanım. Docker Desktop (macOS / Windows) sanal makinesinde bellek bilgisayarınkinden
    azdır: bilgisayarın belleği Docker Desktop'ın varsayılanına (bilgisayarın yarısı) göre tahmin edilir."""
    mem = re.search(r"MemTotal:\s+(\d+)", _read("/proc/meminfo"))
    avail = re.search(r"MemAvailable:\s+(\d+)", _read("/proc/meminfo"))
    mem_gb = int(mem.group(1)) / 2**20 if mem else None
    lim = _read("/sys/fs/cgroup/memory.max").strip()
    if lim.isdigit() and mem_gb:
        mem_gb = min(mem_gb, int(lim) / 2**30)
    used_gb = mem_gb - int(avail.group(1)) / 2**20 if mem_gb and avail else None
    arch = platform.machine()
    apple = arch in ("aarch64", "arm64") and "0x61" in _read("/proc/cpuinfo")
    vm = "linuxkit" in _read("/proc/version")   # Docker Desktop
    return {"cpus": os.cpu_count(), "mem_gb": round(mem_gb, 1) if mem_gb else None,
            "used_gb": round(used_gb, 1) if used_gb is not None else None, "arch": arch, "apple": apple, "docker_desktop": vm}


def host_memory(hw: dict, override: float | None) -> tuple[float | None, str]:
    """(bilgisayarın belleği GB, kaynak: user | estimate | container)."""
    if override:
        return float(override), "user"
    if not hw.get("mem_gb"):
        return None, "container"
    if hw.get("docker_desktop"):
        guess = hw["mem_gb"] * 2
        return float(next((g for g in COMMON_GB if g >= guess - 0.6), round(guess))), "estimate"
    return float(round(hw["mem_gb"])), "container"


def model_budget(hw: dict, host_gb: float | None) -> float | None:
    """Modele ayrılabilecek bellek (GB). Apple Silicon'da GPU birleşik belleğin ~2/3'ünü kullanabilir; işletim sistemi
    ve uygulamalar için 4 GB, Docker'ın sanal makinesi için ayrılan belleğin yarısı (veritabanı) düşülür."""
    if not host_gb:
        return None
    docker = (hw.get("mem_gb") or 0) * 0.5 if hw.get("docker_desktop") else 0
    gpu_cap = host_gb * (0.66 if hw.get("apple") else 0.8)
    return round(max(1.0, min(gpu_cap, host_gb - 4 - docker)), 1)


def need_gb(size_gb: float, params_b: float, ctx: int) -> float:
    """Model + bağlam belleği (yaklaşık; Q4, gruplu dikkat)."""
    return size_gb + 0.4 + params_b * 0.06 * (ctx / 8192)


def _params(m: dict) -> float | None:
    s = str((m.get("details") or {}).get("parameter_size") or m.get("params") or "")
    x = re.match(r"([\d.]+)\s*([BM])", s, re.I)
    if x:
        return float(x.group(1)) / (1000 if x.group(2).upper() == "M" else 1)
    x = re.search(r":(\d+(?:\.\d+)?)b", m.get("name", ""), re.I)
    return float(x.group(1)) if x else None


def installed(models: list[dict]) -> list[dict]:
    """Ollama /api/tags → [{name, params_b, size_gb, embed}]."""
    out = []
    for m in models or []:
        fam = " ".join([str((m.get("details") or {}).get("family") or "")] + list((m.get("details") or {}).get("families") or []))
        out.append({"name": m.get("name") or m.get("model") or "", "params_b": _params(m),
                    "size_gb": round((m.get("size") or 0) / 2**30, 1),
                    "embed": bool(EMBED_HINT.search(m.get("name") or "") or "bert" in fam.lower())})
    return [x for x in out if x["name"]]


def _pick(cands: list[tuple[str, float, float]], tier: str, ctx: int, budget: float) -> tuple[str, float, float] | None:
    cap, share = TIER[tier]
    ok = [c for c in cands if c[1] <= cap and need_gb(c[2], c[1], ctx) <= budget * share]
    return max(ok, key=lambda c: c[1], default=None)


def recommend(hw: dict, host_gb: float | None, models: list[dict] | None, routing: dict | None = None,
              providers: list[dict] | None = None) -> dict:
    """Görev başına öneri. models None: Ollama'ya ulaşılamadı (yalnızca kütüphane önerisi)."""
    budget = model_budget(hw, host_gb)
    inst = installed(models or [])
    chat = [(m["name"], m["params_b"], m["size_gb"]) for m in inst if not m["embed"] and m["params_b"]]
    embeds = [m for m in inst if m["embed"]]
    by_id = {p["id"]: p for p in providers or []}
    out = {}
    for task, (tier, ctx) in PROFILES.items():
        rec = {"tier": tier, "ctx": ctx, "why": WHY[tier]}
        if tier == "embed":
            e = next((m for m in embeds if "bge-m3" in m["name"]), embeds[0] if embeds else None)
            rec |= {"model": e["name"] if e else EMBED_DEFAULT[0], "installed": bool(e), "params_b": e["params_b"] if e else EMBED_DEFAULT[1]}
        elif budget is None:
            rec |= {"model": None, "installed": False}
        else:
            have = _pick(chat, tier, ctx, budget)
            lib = _pick(LIBRARY, tier, ctx, budget)
            best = have or lib
            if best is None:   # hiçbiri sığmıyor: en küçük kütüphane modeli, uyarıyla
                best, rec["tight"] = LIBRARY[0], True
            rec |= {"model": best[0], "installed": best is have, "params_b": best[1],
                    "need_gb": round(need_gb(best[2], best[1], ctx), 1)}
            if have and lib and lib[1] >= have[1] * 1.5:   # kütüphanede belirgin büyük model sığıyorsa
                rec["better"] = lib[0]
        if not rec.get("installed") and rec.get("model"):
            rec["pull"] = f"ollama pull {rec['model']}"
        # görevin şu anki sağlayıcısı: bulutsa not; yerel ve modeli belleğe sığmıyorsa uyarı
        p = by_id.get((routing or {}).get(task)) if routing is not None else None
        if p:
            if p.get("cloud"):
                rec["current"] = "cloud"
            elif budget and tier != "embed":
                m = next((x for x in inst if x["name"] == p.get("model")), None)
                if m and m["params_b"] and need_gb(m["size_gb"], m["params_b"], ctx) > budget:
                    rec["current"] = "too_big"
        out[task] = rec
    return {"budget_gb": budget, "tasks": out}
