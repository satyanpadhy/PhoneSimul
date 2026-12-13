"""Demo backend + app call flows (no PJSIP)."""

from __future__ import annotations

import time

import pytest

from phonesimul.core.call_base import CallDirection, CallState
from phonesimul.core.config import IncomingCallPolicy, SdpAttribute
from phonesimul.core.demo import simulate_incoming_call
from phonesimul.core.errors import CallError
from phonesimul.core.events import EventType


def states_of(app):
    seen: list[str] = []
    app.event_bus.subscribe(EventType.CALL_STATE, lambda state_text="", **_: seen.append(state_text))
    return seen


def test_answered_call_lifecycle(demo_app):
    seen = states_of(demo_app)
    call = demo_app.make_call("2000")
    assert call.remote_uri == "sip:2000@demo.phonesimul"
    assert call.wait_for_answer(10)
    assert call.metrics.pdd_ms and call.metrics.setup_ms > call.metrics.pdd_ms
    call.hangup()
    assert call.wait_until_ended(5)
    assert seen == ["CALLING", "EARLY", "CONNECTING", "CONFIRMED", "DISCONNECTED"]
    assert call.last_status_code == 200
    assert any(m.summary.startswith("BYE") for m in call.messages)
    assert demo_app.active_calls == []


def test_pdd_starts_when_invite_is_sent(demo_app, monkeypatch):
    """Local work before the INVITE (e.g. SRTP init on the first call) is not post-dial delay."""
    from phonesimul.core.demo import DemoCall

    make = DemoCall._do_make_call

    def slow_make(self, dest_uri):
        time.sleep(1.5)
        make(self, dest_uri)

    monkeypatch.setattr(DemoCall, "_do_make_call", slow_make)
    call = demo_app.make_call("2000")
    assert call.wait_for_state(CallState.EARLY, timeout=10)
    assert call.metrics.invite_sent
    # The demo rings 0.6 s after the INVITE. Counting the 1.5 s before it would give >= 2.1 s;
    # the upper bound leaves room for slow CI runners.
    assert 500 <= call.metrics.pdd_ms < 1400
    call.hangup()


@pytest.mark.parametrize(
    "target,code", [("486", 486), ("busy", 486), ("404x", 404), ("603", 603), ("503", 503)]
)
def test_failures(demo_app, target, code):
    call = demo_app.make_call(target)
    assert call.wait_until_ended(5)
    assert call.last_status_code == code and call.metrics.t_answered is None


def test_cancel_while_ringing(demo_app):
    call = demo_app.make_call("noanswer")
    assert call.wait_for_state(CallState.EARLY, timeout=5)
    call.hangup()
    assert call.wait_until_ended(5)
    assert call.last_status_code == 487
    assert any(m.summary.startswith("CANCEL") for m in call.messages)


def test_headers_body_and_sdp_on_invite(demo_app):
    demo_app.header_injector.add_global_header("X-Global", "${CALLEE_NUMBER}")
    call = demo_app.make_call(
        "2000", headers=["X-Call: ${CALL_INDEX}"], index=7,
        body=("application/x-test+xml", "<id>${CALLEE_NUMBER}</id>"),
        sdp_attributes=[SdpAttribute(name="x-test", value="1")],
    )  # fmt: skip
    invite = call.find_messages("send", "INVITE")[0]
    assert invite.header("X-Global") == "2000"
    assert invite.header("X-Call") == "7"
    assert "multipart/mixed" in invite.header("Content-Type")
    assert "<id>2000</id>" in invite.body and "a=x-test:1" in invite.body
    call.hangup()


def test_ivr_audio_and_dtmf_echo(demo_app):
    call = demo_app.make_call("echo")
    assert call.wait_for_answer(10)
    assert call.wait_for_audio(timeout=3)
    assert call.wait_for_silence(min_duration=0.5, timeout=5)
    call.send_dtmf("1#", "sip_info")
    assert call.wait_for_dtmf("1#", timeout=3) == "1#"
    assert len(call.find_messages("send", "INFO")) == 2
    call.hangup()


def test_dtmf_validation(demo_app):
    call = demo_app.make_call("2000")
    with pytest.raises(CallError):
        call.send_dtmf("1")  # not answered yet
    call.wait_for_answer(10)
    for bad in ("", "12x", "1 2 x"):
        with pytest.raises(CallError, match="invalid DTMF"):
            call.send_dtmf(bad)
    with pytest.raises(CallError, match="unknown DTMF method"):
        call.send_dtmf("1", "smoke-signals")
    call.hangup()


def test_hold_unhold_transfer(demo_app):
    call = demo_app.make_call("2000")
    call.wait_for_answer(10)
    call.hold()
    assert call.on_hold
    call.unhold()
    assert not call.on_hold
    call.transfer("sip:3000@demo.phonesimul")
    assert call.wait_until_ended(5)  # hangup_after_transfer
    assert call.find_messages("send", "REFER")


def test_far_end_hangup(demo_app):
    call = demo_app.make_call("short")
    assert call.wait_for_answer(10)
    assert call.wait_until_ended(10)
    assert any(m.is_request and m.method == "BYE" and m.direction == "recv" for m in call.messages)


def test_max_concurrent_calls_enforced(demo_app):
    calls = [demo_app.make_call("noanswer") for _ in range(demo_app.config.engine.max_calls)]
    with pytest.raises(CallError, match="maximum concurrent"):
        demo_app.make_call("noanswer")
    demo_app.hangup_all()
    assert all(c.is_ended for c in calls)


def test_max_call_duration_safety(demo_app):
    demo_app.config.engine.max_call_duration = 0.5
    call = demo_app.make_call("2000")
    assert call.wait_for_answer(10)
    assert call.wait_until_ended(3)


def test_playback_and_recording(demo_app, tmp_path):
    import wave

    wav = tmp_path / "prompt.wav"
    with wave.open(str(wav), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(8000)
        w.writeframes(b"\x00\x00" * 2400)  # 0.3 s
    call = demo_app.make_call("2000")
    call.wait_for_answer(10)
    call.play_file(str(wav))
    assert call.wait_for_playback(3)
    call.start_recording(str(tmp_path / "rec" / "call-${CALL_INDEX}.wav"))
    time.sleep(0.2)
    path = call.stop_recording()
    assert path.endswith("call-0.wav")
    with wave.open(path) as r:
        assert r.getnchannels() == 1
    with pytest.raises(CallError, match=r"\.wav"):
        call.start_recording(str(tmp_path / "rec.mp3"))
    call.hangup()


class TestIncoming:
    def test_ring_then_answer(self, demo_app):
        incoming = []
        demo_app.event_bus.subscribe(EventType.INCOMING_CALL, lambda call=None, **_: incoming.append(call))
        call = simulate_incoming_call(demo_app.get_account(), "sip:555@x")
        assert call.direction == CallDirection.INCOMING and incoming == [call]
        assert call.wait_for_state(CallState.EARLY, timeout=2)  # 180 sent by policy "ring"
        call.answer()
        assert call.wait_for_answer(3)
        call.hangup()
        assert call.wait_until_ended(3)

    def test_auto_answer_policy(self, demo_app):
        demo_app.incoming_policy = IncomingCallPolicy(action="answer", answer_delay=0.1, max_duration=0.5)
        call = simulate_incoming_call(demo_app.get_account())
        assert call.wait_for_answer(3)
        assert call.wait_until_ended(3)

    def test_reject_policy(self, demo_app):
        demo_app.incoming_policy = IncomingCallPolicy(action="reject", reject_code=603)
        call = simulate_incoming_call(demo_app.get_account())
        assert call.wait_until_ended(2) and call.last_status_code == 603

    def test_ring_timeout(self, demo_app):
        demo_app.incoming_policy = IncomingCallPolicy(action="ring", ring_timeout=0.3)
        call = simulate_incoming_call(demo_app.get_account())
        assert call.wait_until_ended(3) and call.last_status_code == 480

    def test_answer_rules(self, demo_app):
        out = demo_app.make_call("noanswer")
        with pytest.raises(CallError):
            out.answer()
        with pytest.raises(CallError):
            out.reject()
        inc = simulate_incoming_call(demo_app.get_account())
        with pytest.raises(CallError):
            inc.answer(486)
        with pytest.raises(CallError):
            inc.reject(200)
        demo_app.hangup_all()


def test_registration_failure_account(demo_app):
    from phonesimul.core.config import AccountConfig

    acc = demo_app.add_account(AccountConfig(sip_uri="sip:failuser@demo.phonesimul"))
    assert acc is not None and not acc.wait_for_registration(3) and acc.reg_code == 403
