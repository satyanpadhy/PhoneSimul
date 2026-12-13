"""The PJSIP backend driven against tests/fakes/pjsua2.py.

The fake asserts every pjsua2 call happens on the SIP worker thread and delivers
callbacks from libHandleEvents(), so these tests cover the threading model, config
mapping and callback wiring - everything except PJSIP's own SIP behaviour (that is what
tests/integration is for).
"""

from __future__ import annotations

import pytest

from phonesimul.core.config import AccountConfig, AppConfig, HeaderRule, SdpAttribute, parse_config


@pytest.fixture
def pj_app(fake_pj):
    from phonesimul.app import PhoneSimulApp

    cfg = AppConfig(
        accounts=[AccountConfig(sip_uri="sip:1001@pbx.example.com", auth_password="pw",
                                display_name='Test "QA" User',
                                headers=[HeaderRule(name="X-Reg", value="r", methods=["REGISTER"])])],
        headers=[HeaderRule(name="X-Global", value="${CALLEE_NUMBER}", methods=["INVITE"])],
        sdp_attributes=[SdpAttribute(name="x-test", value="1")],
    )  # fmt: skip
    app = PhoneSimulApp(cfg, load_plugins=False)
    app.initialize()
    yield app, fake_pj
    app.shutdown()


def test_engine_config_mapping(fake_pj):
    from phonesimul.core.engine import build_ep_config

    cfg = parse_config({"engine": {"max_calls": 8, "log_level": 2, "console_log_level": 1, "sip_trace": True},
                        "media": {"echo_cancellation": False, "vad": True, "clock_rate": 8000},
                        "nat": {"stun_servers": ["stun.example.com"]}})  # fmt: skip
    ep = build_ep_config(cfg)
    assert ep.uaConfig.threadCnt == 0 and ep.uaConfig.maxCalls == 8
    assert ep.uaConfig.stunServer == ["stun.example.com"]
    assert ep.logConfig.consoleLevel == 4 and ep.logConfig.level == 4  # raised for the trace
    assert ep.medConfig.ecTailLen == 0 and ep.medConfig.noVad is False and ep.medConfig.clockRate == 8000
    cfg.engine.sip_trace = False
    assert build_ep_config(cfg).logConfig.msgLogging is False


def test_null_audio_keeps_sound_clock_running(fake_pj):
    """Headless, the null device must never auto-close: its clock drives RTP out (RFC 2833 DTMF,
    WAV playback) and the received-audio levels. Found on a real PJSIP build."""
    from phonesimul.core.engine import build_ep_config

    assert build_ep_config(parse_config({"media": {"null_audio": True}})).medConfig.sndAutoCloseTime == -1
    # With a sound card, PJSIP's default (release the headset when idle) is kept
    assert build_ep_config(parse_config({})).medConfig.sndAutoCloseTime == 1


def test_retried_rtp_bind_error_logged_at_debug(fake_pj, caplog):
    import logging
    from types import SimpleNamespace

    from phonesimul.core.engine import _LogWriter
    from phonesimul.core.events import EventBus

    writer = _LogWriter(EventBus())
    with caplog.at_level(logging.DEBUG, logger="phonesimul.pjsip"):
        writer.write(SimpleNamespace(level=1, msg="pjsua_media.c ..RTP socket bind() at 0.0.0.0:4002 error: "
                                                  "Address already in use (WSAEADDRINUSE)"))  # fmt: skip
        writer.write(SimpleNamespace(level=1, msg="pjsua_media.c  Unable to create media transport"))
    levels = [(r.levelno, r.getMessage()[:30]) for r in caplog.records]
    assert levels[0][0] == logging.DEBUG
    assert levels[1][0] == logging.ERROR  # other errors keep their level


def test_silence_c_stdout_hides_fd1_and_restores_it(capfd):
    import os

    from phonesimul.core.engine import _silence_c_stdout

    with _silence_c_stdout():
        os.write(1, b"pjsip start-up noise\n")
    os.write(1, b"after\n")
    assert capfd.readouterr().out == "after\n"


def test_account_config_mapping(fake_pj):
    from phonesimul.core.account import build_account_config

    app = parse_config({
        "nat": {"ice_enabled": True, "turn_server": "turn.example.com", "turn_username": "u",
                "turn_password": "p", "turn_transport": "tcp", "public_address": "203.0.113.5"},
        "security": {"srtp_mode": "mandatory"},
        "media": {"rtp_port": 20000, "rtp_port_range": 1000},
    })  # fmt: skip
    acc = AccountConfig(sip_uri="sip:1001@pbx", display_name='A "B"', transport="tcp", proxy="sbc.example.com",
                        session_timer="required", prack="optional", reg_expiry=120)  # fmt: skip
    cfg = build_account_config(acc, app, 3, "secret", [("X-Reg", "1")])
    assert cfg.idUri == '"A \\"B\\"" <sip:1001@pbx>'
    assert cfg.regConfig.registrarUri == "sip:pbx;transport=tcp"
    assert cfg.regConfig.retryIntervalSec == 0 and cfg.regConfig.timeoutSec == 120
    assert [(h.hName, h.hValue) for h in cfg.regConfig.headers] == [("X-Reg", "1")]
    assert cfg.sipConfig.proxies == ["sip:sbc.example.com;transport=tcp;lr"]
    assert cfg.sipConfig.transportId == 3
    cred = cfg.sipConfig.authCreds[0]
    assert (cred.username, cred.data, cred.realm) == ("1001", "secret", "*")
    assert cfg.callConfig.timerUse == fake_pj.PJSUA_SIP_TIMER_REQUIRED
    assert cfg.callConfig.prackUse == fake_pj.PJSUA_100REL_OPTIONAL
    assert cfg.natConfig.turnEnabled and cfg.natConfig.turnConnType == fake_pj.PJ_TURN_TP_TCP
    assert cfg.mediaConfig.transportConfig.port == 20000
    assert cfg.mediaConfig.transportConfig.publicAddress == "203.0.113.5"
    assert cfg.mediaConfig.srtpUse == fake_pj.PJMEDIA_SRTP_MANDATORY
    assert cfg.mediaConfig.srtpSecureSignaling == 0  # auto: TCP account must not require TLS


def test_codecs(fake_pj):
    from phonesimul.core.engine import configure_codecs
    from phonesimul.core.errors import ConfigError

    ep = fake_pj.Endpoint()
    ep._owner = None
    media = parse_config({"media": {"codecs": ["PCMA/8000", "opus"], "codecs_exclusive": True}}).media
    enabled = configure_codecs(ep, media)
    assert enabled[:2] == ["PCMA/8000/1", "opus/48000/2"]
    assert ep.codec_priorities["PCMU/8000/1"] == 0
    with pytest.raises(ConfigError, match="none of the configured codecs"):
        configure_codecs(ep, parse_config({"media": {"codecs": ["AMR-WB"]}}).media)


def test_too_many_calls_has_hint(fake_pj):
    from phonesimul.app import PhoneSimulApp
    from phonesimul.core.errors import EngineUnavailableError

    app = PhoneSimulApp(parse_config({"engine": {"max_calls": 100}}), load_plugins=False)
    with pytest.raises(EngineUnavailableError, match="PJSUA_MAX_CALLS"):
        app.initialize()


def test_port_in_use_message(fake_pj):
    from phonesimul.app import PhoneSimulApp
    from phonesimul.core.errors import EngineUnavailableError

    cfg = parse_config(
        {
            "transports": [
                {"type": "udp", "port": 5060},
                {"type": "udp", "port": 5060, "bind_address": "10.0.0.1"},
            ]
        }
    )
    with pytest.raises(EngineUnavailableError, match="in use"):
        PhoneSimulApp(cfg, load_plugins=False).initialize()


def test_sound_devices_selected_by_name(fake_pj, monkeypatch):
    """Device indexes are list positions: real pjsua2's AudioDevInfo.id is an opaque SWIG pointer."""
    from phonesimul.app import PhoneSimulApp

    monkeypatch.setattr(fake_pj._AudDevManager, "devices", [
        ("Wave mapper", 2, 2), ("Microphone (Realtek)", 2, 0),
        ("Headset (Nothing Headphone (1))", 2, 0), ("Headphones (Nothing Headphone (", 0, 2),
    ])  # fmt: skip
    cfg = AppConfig()
    cfg.media.capture_device, cfg.media.playback_device = "nothing", "NOTHING"
    app = PhoneSimulApp(cfg, load_plugins=False)
    app.initialize()
    try:
        adm = fake_pj.Endpoint.instance().audDevManager()
        assert (adm.capture_dev, adm.playback_dev, adm.null) == (2, 3, False)
    finally:
        app.shutdown()


def test_headless_call_is_metered_via_null_device(fake_pj):
    """Headless calls are connected to nothing; the bridge only meters a port that transmits
    somewhere, so asking for the level must connect the call to the null device (once)."""
    from phonesimul.app import PhoneSimulApp

    cfg = AppConfig(accounts=[AccountConfig(sip_uri="sip:1001@pbx.example.com", auth_password="pw")])
    cfg.media.null_audio = True
    app = PhoneSimulApp(cfg, load_plugins=False)
    app.initialize()
    try:
        call = app.make_call("2000")
        assert call.wait_for_answer(5)
        playback = fake_pj.Endpoint.instance().audDevManager().getPlaybackDevMedia()
        assert playback not in call._aud.sinks  # nothing connected until a level is needed
        assert call.rx_level() == 255
        call.rx_level()
        assert call._aud.sinks.count(playback) == 1
    finally:
        app.shutdown()


def test_register_call_and_teardown(pj_app):
    app, pj = pj_app
    acc = app.get_account()
    assert acc.wait_for_registration(5) and acc.reg_code == 200
    ep = pj.Endpoint.instance()
    assert ep.config.uaConfig.threadCnt == 0 and ep.started

    call = app.make_call("2000", headers=["X-Call: 1"])
    assert call.wait_for_answer(5)
    invite = call._pj.sent[0][1]
    assert [(h.hName, h.hValue) for h in invite.txOption.headers] == [("X-Global", "2000"), ("X-Call", "1")]
    assert "a=x-test:1" in call._pj.sdp.wholeSdp  # onCallSdpCreated hook
    assert call.audio_active and call.rx_level() == 255  # pjsua2 100 % -> PhoneSimul 0-255
    assert call.sip_call_id.startswith("fake-")

    call.send_dtmf("12")
    call.send_dtmf("3", "sip_info")
    kinds = [k for k, _ in call._pj.sent]
    assert "DTMF" in kinds and "INFO" in kinds
    call.hold()
    call.unhold()
    assert call._pj.sent[-1][1].opt.flag == pj.PJSUA_CALL_UNHOLD
    call.hangup()
    assert call.wait_until_ended(5) and call.last_status_code == 200
    # The pj.Call is released on a later worker turn, never inside its own callback
    app.worker.call(lambda: None)
    assert app.wait_idle(2)


def test_busy_and_invalid_uri(pj_app):
    from phonesimul.core.errors import CallError

    app, _ = pj_app
    busy = app.make_call("486")
    assert busy.wait_until_ended(5) and busy.last_status_code == 486
    with pytest.raises(CallError, match="invalid"):
        app.make_call("has space")
    assert app.active_calls == []


def test_media_ops(pj_app, tmp_path):
    import wave

    app, _ = pj_app
    wav = tmp_path / "p.wav"
    with wave.open(str(wav), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(8000)
        w.writeframes(b"\x00\x00" * 80)
    call = app.make_call("2000")
    assert call.wait_for_answer(5)
    call.play_file(str(wav), loop=True)
    assert call._player is not None and call._player.options == 0
    call.start_recording(str(tmp_path / "r.wav"), both_directions=True)
    assert call._recorder in call._aud.sinks
    call.send_dtmf("5", "inband")
    assert call._tone.digits == ["5"]
    assert call.stop_recording().endswith("r.wav")
    call.hangup()
    call.wait_until_ended(5)


def test_media_survives_stream_restart(pj_app, tmp_path):
    """A re-INVITE that restarts the stream (hold/resume) gives the call a new conference port:
    the WAV player, recorder and tone generator must be reconnected to it (found on Asterisk:
    a looped WAV went silent after hold/resume)."""
    import wave

    app, pj = pj_app
    wav = tmp_path / "p.wav"
    with wave.open(str(wav), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(8000)
        w.writeframes(b"\x00\x00" * 80)
    call = app.make_call("2000")
    assert call.wait_for_answer(5)
    call.play_file(str(wav), loop=True)
    call.start_recording(str(tmp_path / "r.wav"))
    call.send_dtmf("5", "inband")

    def restart_stream():
        call._pj.audio = pj.AudioMedia(level=100)
        call._pj.onCallMediaState(None)
        return call._pj.audio

    new_port = app.worker.call(restart_stream)
    assert call._aud is new_port
    assert new_port in call._player.sinks
    assert call._recorder in new_port.sinks
    assert new_port in call._tone.sinks
    call.hangup()
    call.wait_until_ended(5)


def test_registration_backoff_and_lockout(fake_pj):
    from phonesimul.app import PhoneSimulApp

    errors = []
    cfg = AppConfig(accounts=[AccountConfig(sip_uri="sip:failuser@pbx", reg_max_auth_failures=2)])
    app = PhoneSimulApp(cfg, load_plugins=False)
    app.event_bus.subscribe(__import__("phonesimul.core.events", fromlist=["EventType"]).EventType.ERROR,
                            lambda message="", **_: errors.append(message))  # fmt: skip
    app.initialize()
    try:
        acc = app.get_account()
        assert not acc.wait_for_registration(3) and acc.reg_code == 403
        import time

        deadline = time.time() + 6
        while not errors and time.time() < deadline:
            time.sleep(0.1)
        assert errors and "Retries stopped" in errors[0]
        assert acc._attempts == 1 and not acc._want_registered
    finally:
        app.shutdown()


def test_stack_raises_on_wrong_thread(fake_pj):
    ep = fake_pj.Endpoint()
    ep.libCreate()
    import threading

    failures = []
    t = threading.Thread(target=lambda: failures.append(pytest.raises(AssertionError, ep.libStart)))
    t.start()
    t.join()
    assert failures
