"""4.4.7: kaynakların hız sınırı / bütçe bekleme dosyaları kalıcı veri klasöründe (DATA_DIR/ratelimit)."""
import os
import time

import common
from common import RateLimiter


def test_state_dir_is_under_data_dir():
    assert common.STATE_DIR == os.path.join(os.environ["DATA_DIR"], "ratelimit")
    assert ".cache" not in common.STATE_DIR


def test_wait_survives_new_limiter_and_reset():
    name = "v447-budget"
    RateLimiter.reset(name)
    lim = RateLimiter(name, default_interval=0)
    with lim.slot():
        lim.cooldown(7200)  # yanıt: kaynak 2 saat beklenmesini bildirdi (ör. günlük bütçe doldu)
    path = os.path.join(os.environ["DATA_DIR"], "ratelimit", f"ratelimit-{name}.json")
    assert os.path.isfile(path)
    # yeniden kurulum / yeni süreç: dosyayı okuyan yeni nesne beklemeyi bilir
    assert RateLimiter.blocked_until(name) > time.time() + 3600
    RateLimiter.reset(name)
    assert RateLimiter.blocked_until(name) is None
