"""4.5.5 "Çalışıyor" durumunda takılma: görev başlarken çökse de hata ile biter; bekleme süreleri bilgisayarın uykusunda
ileri sıçrayan duvar saatinden etkilenmez."""

from __future__ import annotations

import itertools
import time

import pytest

from helpers import wait_for


@pytest.fixture
def jumping_clock(monkeypatch):
    """Her okunuşta bir saat ilerleyen duvar saati (uykudan uyanma)."""
    clock = itertools.count(time.time(), 3600)
    monkeypatch.setattr(time, "time", lambda: next(clock))


def test_task_failing_before_start_ends_in_error(app_main, monkeypatch):
    import core
    ran = []

    def broken(category, action, *a, **k):
        if action.endswith("_scan_started"):
            raise KeyError("etiket yok")
    monkeypatch.setattr(core, "log_event", broken)
    job = core.ScanJob("maintenance", lambda progress, cancelled: ran.append(1))
    job.run()
    assert job.state == "error" and "KeyError" in job.error and job.finished and not ran


def test_wait_for_survives_clock_jump(jumping_clock):
    answers = iter([None, None, "bitti"])
    assert wait_for(lambda: next(answers), timeout=5, step=0.01) == "bitti"


def test_wait_for_still_times_out():
    with pytest.raises(AssertionError):
        wait_for(lambda: False, timeout=0.05, step=0.01)


def test_startup_database_wait_survives_clock_jump(app_main, monkeypatch, jumping_clock):
    from db import DatabaseUnavailable
    calls = []

    def jobs_in_state(states, kind=None):
        calls.append(1)
        if len(calls) < 3:
            raise DatabaseUnavailable("açılıyor")
        return []
    monkeypatch.setattr(app_main.db, "jobs_in_state", jobs_in_state)
    monkeypatch.setattr(app_main.time, "sleep", lambda s: None)
    assert app_main._wait_for_database(limit=900) is True and len(calls) == 3
