"""End-to-end calls through real PJSIP."""

from __future__ import annotations

import os
import time

import pytest

from phonesimul.core.call_base import CallState


def test_call_headers_dtmf_hold_hangup(it_app, target):
    it_app.header_injector.add_global_header("X-PhoneSimul-IT", "${RUN_ID}-${SEQ}", methods=["INVITE"])
    call = it_app.make_call(target, headers=["X-Per-Call: integration"])
    assert call.wait_for_answer(30), f"{call.last_status_code} {call.last_reason}"
    assert call.sip_call_id
    invite = call.find_messages("send", "INVITE")
    assert invite and invite[0].header("X-Per-Call") == "integration"
    assert invite[0].header("X-PhoneSimul-IT")
    assert call.wait_for_state(CallState.CONFIRMED, timeout=1)
    call.send_dtmf("123")
    call.send_dtmf("4", "sip_info")
    call.hold()
    time.sleep(1)
    call.unhold()
    time.sleep(1)
    call.hangup()
    assert call.wait_until_ended(10)
    assert call.metrics.pdd_ms is not None and call.duration > 1.5


def test_busy(it_app):
    busy = os.environ.get("PHONESIMUL_IT_BUSY")
    if not busy:
        pytest.skip("PHONESIMUL_IT_BUSY not set")
    call = it_app.make_call(busy)
    assert call.wait_until_ended(30)
    assert call.last_status_code == 486


def test_small_load(it_app, target):
    from phonesimul.core.loadtest import LoadProfile, LoadTestRunner

    limit = min(it_app.config.engine.max_calls, 10)
    stats = LoadTestRunner(it_app, LoadProfile(targets=[target], rate=2, total=limit, concurrency=limit,
                                               hold=2, setup_timeout=20)).run()  # fmt: skip
    assert stats.connected == limit, stats.to_dict()["error_breakdown"]
