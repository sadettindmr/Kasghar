"""4.5.3 yük testi (çalışan bir kurulumda): okuma uçlarına aynı anda çok istek gönderir, yanıt sürelerini raporlar.

Yalnızca GET istekleri gönderir (veri değişmez). Kullanım:
    python tests/load.py --base http://localhost:8787 --requests 300 --workers 8
Parola ayarlıysa tarayıcıdaki kasghar_session çerezini --cookie ile verin. Çıkış kodu: hata ya da p95 sınırı aşıldıysa 1.
"""

from __future__ import annotations

import argparse
import statistics
import sys
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor

PATHS = ["/api/about", "/api/records?page_size=20", "/api/records?page_size=20&sort=year", "/api/records/facets",
         "/api/records?page_size=20&q=sepsis", "/api/db/status", "/library", "/api/duplicates/summary"]


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--base", default="http://localhost:8787")
    ap.add_argument("--requests", type=int, default=300)
    ap.add_argument("--workers", type=int, default=8)
    ap.add_argument("--p95", type=float, default=5.0, help="p95 sınırı (sn)")
    ap.add_argument("--cookie", default="", help="kasghar_session çerezi (parola ayarlıysa)")
    a = ap.parse_args()
    headers = {"Cookie": f"kasghar_session={a.cookie}"} if a.cookie else {}

    def one(i: int):
        path = PATHS[i % len(PATHS)]
        t0 = time.perf_counter()
        try:
            with urllib.request.urlopen(urllib.request.Request(a.base + path, headers=headers), timeout=120) as r:
                r.read()
                code = r.status
        except urllib.error.HTTPError as e:
            code = e.code
        except OSError:
            code = 0
        return path, code, time.perf_counter() - t0

    t0 = time.perf_counter()
    with ThreadPoolExecutor(a.workers) as ex:
        res = list(ex.map(one, range(a.requests)))
    wall = time.perf_counter() - t0
    bad = [r for r in res if r[1] != 200]
    print(f"{len(res)} istek, {a.workers} eşzamanlı, {wall:.1f} sn ({len(res) / wall:.1f} istek/sn); hata: {len(bad)}")
    print(f"{'uç':48} {'n':>4} {'medyan':>8} {'p95':>8} {'en çok':>8}")
    worst = 0.0
    for p in PATHS:
        ts = sorted(t for q, c, t in res if q == p)
        if not ts:
            continue
        p95 = ts[min(len(ts) - 1, int(len(ts) * 0.95))]
        worst = max(worst, p95)
        print(f"{p:48} {len(ts):>4} {statistics.median(ts):>7.2f}s {p95:>7.2f}s {ts[-1]:>7.2f}s")
    for path, code, _ in bad[:10]:
        print(f"HATA {code} {path}")
    return 1 if bad or worst > a.p95 else 0


if __name__ == "__main__":
    sys.exit(main())
