"""4.1.3: bütün işlerde tek kalan süre hesabı (common.EtaMeter) ve tek ilerleme yapısı (jobProgress)."""

from __future__ import annotations

from pathlib import Path


def test_eta_meter_waits_then_estimates():
    from common import EtaMeter
    m = EtaMeter()
    m.reset(0, 100, now=0.0)
    assert m.eta(0, 100, now=1.0) is None                 # ilerleme yok
    m.observe(2, 100, now=2.0)
    assert m.eta(2, 100, now=2.0) is None                 # ilk 5 sn tahmin yok (tek örnek çok oynuyordu)
    for t in range(3, 11):
        m.observe(t * 1, 100, now=float(t))               # saniyede 1
    assert abs(m.eta(10, 100, now=10.0) - 90) < 1
    assert m.eta(100, 100, now=50.0) == 0.0
    assert m.eta(5, 0, now=50.0) is None                  # toplam yok


def test_eta_meter_follows_speed_change_and_restarts():
    from common import EtaMeter
    m = EtaMeter()
    m.reset(0, 1000, now=0.0)
    for t in range(1, 101):
        m.observe(t, 1000, now=float(t))                  # 100 sn boyunca saniyede 1
    for t in range(101, 161):
        m.observe(100 + (t - 100) * 10, 1000, now=float(t))   # son 60 sn saniyede 10
    done = 100 + 60 * 10
    eta = m.eta(done, 1000, now=160.0)
    slow, fast = (1000 - done) / (done / 160), (1000 - done) / 10
    assert fast < eta < slow                              # ortalama ile son pencere birlikte
    m.observe(0, 50, now=161.0)                           # yeni toplam: ölçüm yeniden
    assert m.eta(0, 50, now=162.0) is None
    m.observe(5, 50, now=170.0, restart=False)
    assert m.eta(5, 50, now=170.0) is not None
    m.observe(5, 50, now=171.0, restart=True)             # yeni aşama
    assert m.eta(5, 50, now=172.0) is None


def test_scan_job_uses_meter():
    import core
    job = core.ScanJob.__new__(core.ScanJob)
    job.id, job.kind, job.state, job.stage, job.done, job.total = "j", "research_prep", "running", "A", 0, 0
    job.result = job.error = job.finished = job.persist = None
    job.started, job.detail, job.task_state = 0.0, None, {}
    job._eta = core.EtaMeter()
    job.progress("A", 0, 10)
    assert job.snapshot()["eta"] is None                  # henüz ilerleme yok


def test_one_progress_component():
    """Araştırma adımlarındaki süren işler ortak jobProgress ile çizilir; eski elle yazılmış sayaç / süre satırları yok."""
    static = Path(__file__).resolve().parents[1] / "app" / "static"
    js = (static / "research.js").read_text(encoding="utf-8") + (static / "ai-judge.js").read_text(encoding="utf-8")
    assert js.count("jobProgress(") >= 7
    assert "Klasör eşleştiriliyor: ${" not in js and "İndiriliyor: ${" not in js and "Hesaplanıyor: ${" not in js
    common = (static / "common.js").read_text(encoding="utf-8")
    assert "function progressTimes(" in common and 'class: "job-prog-head"' in common
    css = (static / "style.css").read_text(encoding="utf-8")
    assert ".job-prog > .bar { height: 8px; margin: 0; }" in css and ".rs-prep-item .bar" not in css
