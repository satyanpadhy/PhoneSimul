"""Voice-quality metrics: MOS estimate, stats from PJSIP counters, call/loadtest/scenario wiring."""

from __future__ import annotations

import pytest

from phonesimul.core.quality import QualityStats, estimate_mos


def test_mos_clean_network_is_toll_quality():
    assert 4.3 <= estimate_mos(0, 1, 20, "PCMU") <= 4.5


def test_mos_degrades_with_loss_jitter_and_delay():
    clean = estimate_mos(0, 1, 20)
    assert estimate_mos(5, 1, 20) < clean
    assert estimate_mos(0, 80, 20) < clean
    assert estimate_mos(0, 1, 800) < clean
    assert estimate_mos(30, 100, 600) < 2.0


def test_mos_bounds_and_codec_effect():
    assert estimate_mos(100, 500, 5000) == 1.0
    assert estimate_mos(0, 0, 0, "opus") <= 4.5
    # a low-bitrate codec has a lower ceiling and suffers more from the same loss
    assert estimate_mos(0, 1, 20, "GSM") < estimate_mos(0, 1, 20, "PCMU")
    assert estimate_mos(0, 1, 20, "unknown-codec") == estimate_mos(0, 1, 20, "PCMU")


def test_from_counters():
    q = QualityStats.from_counters("PCMU/8000", 95, 100, 5, 2500.0, 9000.0, 42000.0)
    assert q.loss_pct == 5.0 and q.packets_lost == 5
    assert q.jitter_ms == 2.5 and q.jitter_max_ms == 9.0 and q.rtt_ms == 42.0
    assert q.mos is not None and q.mos < 4.3


def test_negative_loss_from_duplicates_is_clamped():
    q = QualityStats.from_counters("PCMU", 100, 100, -3, 0.0, 0.0, None)
    assert q.packets_lost == 0 and q.loss_pct == 0.0 and q.rtt_ms is None


def test_no_packets_means_no_mos():
    q = QualityStats.from_counters("PCMU", 0, 50, 0, 0.0, 0.0, None)
    assert q.mos is None and q.loss_pct == 0.0


def test_to_dict_is_json_ready():
    import json

    d = QualityStats.from_counters("PCMU", 10, 10, 0, 1000.0, 2000.0, None).to_dict()
    assert json.loads(json.dumps(d))["packets_rx"] == 10


def test_call_collects_quality_before_hangup(fake_pj):
    from phonesimul.app import PhoneSimulApp
    from phonesimul.core.config import AccountConfig, AppConfig

    app = PhoneSimulApp(
        AppConfig(accounts=[AccountConfig(sip_uri="sip:1001@pbx.example.com", auth_password="pw")]),
        load_plugins=False,
    )
    app.initialize()
    try:
        call = app.make_call("2000")
        assert call.wait_for_answer(5)
        live = call.sample_quality()
        assert live is not None and live.codec == "PCMU" and live.packets_rx == 500
        assert live.loss_pct == pytest.approx(0.99, abs=0.01)
        call.hangup()
        assert call.wait_until_ended(5)
        # the fake (like PJSIP) refuses stats once disconnected: the last sample is kept
        assert call.quality is not None and call.quality.mos == live.mos
        assert call.to_dict()["quality"]["packets_rx"] == 500
        assert call.sample_quality() is call.quality
    finally:
        app.shutdown()


def test_unanswered_call_has_no_quality(fake_pj):
    from phonesimul.app import PhoneSimulApp
    from phonesimul.core.config import AccountConfig, AppConfig

    app = PhoneSimulApp(
        AppConfig(accounts=[AccountConfig(sip_uri="sip:1001@pbx.example.com", auth_password="pw")]),
        load_plugins=False,
    )
    app.initialize()
    try:
        call = app.make_call("486")
        assert call.wait_until_ended(5)
        assert call.quality is None and call.to_dict()["quality"] is None
    finally:
        app.shutdown()


def test_loadtest_aggregates_and_reports_quality():
    from phonesimul.cli.reporter import calls_csv, format_loadtest
    from phonesimul.core.loadtest import CallRecord, LoadTestStats

    s = LoadTestStats(keep_records=True)
    for i, (mos, loss, jit) in enumerate([(4.4, 0.0, 1.0), (4.0, 1.0, 5.0), (3.2, 4.0, 20.0)]):
        s.on_attempt()
        rec = CallRecord(i, "t", 0.0, "connected", 200, "OK", 100.0, 500.0, 1.0, mos, loss, jit)
        s.on_end(rec)
    s.on_attempt()
    s.on_end(CallRecord(3, "t", 0.0, "failed", 503, "Service Unavailable"))
    d = s.to_dict()
    assert d["calls_with_quality"] == 3
    assert d["mos"]["avg"] == pytest.approx(3.87, abs=0.01) and d["mos"]["min"] == 3.2
    assert d["packet_loss_pct"]["max"] == 4.0 and d["jitter_ms"]["max"] == 20.0
    text = format_loadtest(s)
    assert "MOS (estimated)" in text and "Packet loss %" in text
    assert "mos_avg" in format_loadtest(s, "csv")
    assert "mos" in calls_csv(s).splitlines()[0]


def test_loadtest_without_quality_omits_lines():
    from phonesimul.cli.reporter import format_loadtest
    from phonesimul.core.loadtest import CallRecord, LoadTestStats

    s = LoadTestStats()
    s.on_attempt()
    s.on_end(CallRecord(0, "t", 0.0, "connected", 200, "OK", 1.0, 2.0, 1.0))
    assert s.to_dict()["calls_with_quality"] == 0
    assert "MOS" not in format_loadtest(s)
