"""Load test engine (demo backend), stats and reports."""

from __future__ import annotations

import csv
import io
import json

import pytest

from phonesimul.app import PhoneSimulApp
from phonesimul.cli.reporter import calls_csv, format_loadtest, format_progress
from phonesimul.core.config import AppConfig
from phonesimul.core.loadtest import CallRecord, LoadProfile, LoadTestRunner, LoadTestStats, percentile


@pytest.fixture
def app():
    cfg = AppConfig()
    cfg.engine.max_calls = 200
    a = PhoneSimulApp(cfg, demo=True, capture_messages=False, load_plugins=False)
    a.initialize()
    yield a
    a.shutdown()


def test_percentile():
    assert percentile([], 95) == 0.0
    assert percentile([5.0], 50) == 5.0
    assert percentile([1, 2, 3, 4], 50) == 2.5
    assert percentile(list(range(101)), 95) == 95


def test_profile_validation():
    for bad in (dict(targets=[]), dict(targets=["x"], rate=0), dict(targets=["x"], concurrency=0),
                dict(targets=["x"], total=0, duration=0), dict(targets=["x"], max_failure_rate=2)):  # fmt: skip
        with pytest.raises(ValueError):
            LoadProfile(**bad).validate()


def test_run_success(app):
    profile = LoadProfile(targets=["sip:9${CALL_INDEX}@demo.phonesimul"], rate=40, total=60,
                          concurrency=50, hold=0.5, setup_timeout=10, headers=["X-I: ${CALL_INDEX}"])  # fmt: skip
    stats = LoadTestRunner(app, profile, keep_records=True).run()
    d = stats.to_dict()
    assert d["calls_attempted"] == 60 and d["calls_connected"] == 60 and d["success_rate_pct"] == 100
    assert 0 < d["pdd_ms"]["p50"] <= d["pdd_ms"]["p95"] <= d["pdd_ms"]["max"]
    assert d["max_concurrent"] <= 50 and d["status_codes"] == {"200": 60}
    assert d["calls_per_second"] > 10
    assert sorted(r.index for r in stats.records) == list(range(60))
    assert app.wait_idle(5)


def test_concurrency_cap(app):
    profile = LoadProfile(targets=["2000"], rate=100, total=30, concurrency=5, hold=0.3, setup_timeout=10)
    stats = LoadTestRunner(app, profile).run()
    assert stats.max_concurrent <= 5 and stats.connected == 30


def test_failures_and_breakdown(app):
    profile = LoadProfile(targets=["2000", "486"], rate=50, total=20, concurrency=20, hold=0.2)
    d = LoadTestRunner(app, profile).run().to_dict()
    assert d["calls_connected"] == 10 and d["calls_failed"] == 10
    assert d["status_codes"]["486"] == 10 and d["error_breakdown"]["486 Busy Here"] == 10


def test_setup_timeout(app):
    profile = LoadProfile(targets=["noanswer"], rate=20, total=5, concurrency=5, setup_timeout=0.5, hold=0)
    d = LoadTestRunner(app, profile).run().to_dict()
    assert d["calls_timeout"] == 5 and d["error_breakdown"]["setup timeout"] == 5


def test_abort_on_failure_rate(app):
    profile = LoadProfile(targets=["486"], rate=100, total=500, concurrency=50, max_failure_rate=0.5)
    stats = LoadTestRunner(app, profile).run()
    assert stats.aborted.startswith("failure rate") and stats.attempted < 500


def test_stop(app):
    import threading

    runner = LoadTestRunner(app, LoadProfile(targets=["2000"], rate=10, total=0, duration=30, hold=0.2))
    threading.Timer(0.5, runner.stop, args=("interrupted",)).start()
    stats = runner.run()
    assert stats.aborted == "interrupted" and stats.elapsed < 10


def test_make_call_errors_counted(app):
    stats = LoadTestRunner(app, LoadProfile(targets=["bad target"], rate=50, total=5)).run()
    assert stats.errors == 5 and stats.to_dict()["calls_error"] == 5


def test_reports():
    s = LoadTestStats(keep_records=True)
    s.on_attempt()
    s.on_end(CallRecord(0, "t", 0.0, "connected", 200, "OK", 100.0, 500.0, 1.0))
    s.on_attempt()
    s.on_end(CallRecord(1, "t", 0.0, "failed", 503, "Service Unavailable", 50.0))
    assert "Success rate       : 50.0%" in format_loadtest(s)
    assert json.loads(format_loadtest(s, "json"))["status_codes"] == {"200": 1, "503": 1}
    rows = list(csv.DictReader(io.StringIO(format_loadtest(s, "csv"))))
    assert rows[0]["calls_attempted"] == "2" and rows[0]["pdd_ms_p95"]
    assert len(list(csv.DictReader(io.StringIO(calls_csv(s))))) == 2
    assert "attempted 2" in format_progress(s)
