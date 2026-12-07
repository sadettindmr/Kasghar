"""4.1.6: h. ön elemenin onay penceresi. Önizleme sürerken onaya basılınca aynı hesap ikinci kez (paralel) yapılmaz,
ikinci istek ilkinin sonucunu bekler (araştırma başına kilit). Veritabanı yok: bağlantı ve imza sahte."""

from __future__ import annotations

import threading
import time

import api_research


class _Conn:
    def execute(self, sql, params=()):
        class R:
            def fetchone(self):
                return {"gold": None}
        return R()


def test_concurrent_screen_preview_computes_once(monkeypatch):
    calls = []

    def slow_screen(conn, pid, rows, crit, keep_gold=False):
        calls.append(pid)
        time.sleep(0.3)
        return {"counts": {"excluded": 1}}

    monkeypatch.setattr(api_research, "_screen", slow_screen)
    monkeypatch.setattr(api_research, "_metrics_sig", lambda conn, pid: ())
    monkeypatch.setattr(api_research, "_screen_cache", {})
    out = []
    ts = [threading.Thread(target=lambda: out.append(api_research._screen_cached(_Conn(), 99001, {}, {"years": True})))
          for _ in range(3)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert calls == [99001] and len(out) == 3 and all(o is out[0] for o in out)
    # ölçüt değişince yeniden hesaplanır
    api_research._screen_cached(_Conn(), 99001, {}, {"years": False})
    assert calls == [99001, 99001]
