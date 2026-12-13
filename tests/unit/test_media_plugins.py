"""WAV validation, logging setup, plugin loading."""

from __future__ import annotations

import json
import logging
import struct
import wave

import pytest

from phonesimul.core.config import PluginsConfig
from phonesimul.core.errors import MediaError
from phonesimul.core.events import EventBus, EventType
from phonesimul.core.logging_setup import JsonFormatter, SipTraceFile
from phonesimul.core.media import validate_wav
from phonesimul.plugins.loader import PluginManager


def make_wav(path, channels=1, width=2, rate=8000, frames=800):
    with wave.open(str(path), "wb") as w:
        w.setnchannels(channels)
        w.setsampwidth(width)
        w.setframerate(rate)
        w.writeframes(b"\x00" * width * channels * frames)
    return path


class TestWav:
    def test_valid(self, tmp_path):
        info = validate_wav(make_wav(tmp_path / "ok.wav"))
        assert (info.channels, info.sample_rate, info.bits) == (1, 8000, 16)
        assert info.duration == pytest.approx(0.1)

    def test_stereo_rejected_with_hint(self, tmp_path):
        with pytest.raises(MediaError, match="mono.*ffmpeg"):
            validate_wav(make_wav(tmp_path / "s.wav", channels=2))

    def test_8bit_pcm_rejected(self, tmp_path):
        with pytest.raises(MediaError, match="unsupported encoding"):
            validate_wav(make_wav(tmp_path / "8.wav", width=1))

    def test_not_wav(self, tmp_path):
        p = tmp_path / "x.wav"
        p.write_bytes(b"ID3\x03not a wav at all")
        with pytest.raises(MediaError, match="not a WAV"):
            validate_wav(p)

    def test_missing(self, tmp_path):
        with pytest.raises(MediaError, match="not found"):
            validate_wav(tmp_path / "missing.wav")

    def test_alaw_accepted(self, tmp_path):
        p = tmp_path / "alaw.wav"
        fmt = struct.pack("<HHIIHH", 6, 1, 8000, 8000, 1, 8)
        data = b"\xd5" * 800
        p.write_bytes(b"RIFF" + struct.pack("<I", 4 + 8 + 16 + 8 + len(data)) + b"WAVE"
                      + b"fmt " + struct.pack("<I", 16) + fmt + b"data" + struct.pack("<I", len(data)) + data)  # fmt: skip
        assert validate_wav(p).format_tag == 6


class TestLogging:
    def test_json_formatter(self):
        rec = logging.LogRecord("x", logging.INFO, "", 0, "hello %s", ("w",), None)
        data = json.loads(JsonFormatter().format(rec))
        assert data["message"] == "hello w" and data["level"] == "INFO"

    def test_trace_file(self, tmp_path):
        bus = EventBus()
        trace = SipTraceFile(str(tmp_path / "t" / "trace.log"))
        trace.attach(bus)
        bus.emit(EventType.SIP_MESSAGE_LOG, direction="send", message="INVITE sip:x SIP/2.0")
        trace.close()
        text = (tmp_path / "t" / "trace.log").read_text()
        assert "--> " in text and "INVITE sip:x" in text

    def test_trace_file_has_no_doubled_carriage_returns(self, tmp_path):
        """SIP's CRLF line ends must not become "\\r\\r\\n" (a blank line after every header on Windows)."""
        bus = EventBus()
        path = tmp_path / "trace.log"
        trace = SipTraceFile(str(path))
        trace.attach(bus)
        bus.emit(EventType.SIP_MESSAGE_LOG, direction="send",
                 message="INVITE sip:x SIP/2.0\r\nVia: SIP/2.0/UDP h\r\nX-Run: 1\r\n\r\n")
        trace.close()
        raw = path.read_bytes()
        assert b"\r\r" not in raw
        lines = raw.decode().splitlines()
        assert lines[1:4] == ["INVITE sip:x SIP/2.0", "Via: SIP/2.0/UDP h", "X-Run: 1"]


PLUGIN = """
from phonesimul.plugins.base import PhoneSimulPlugin
class Hello(PhoneSimulPlugin):
    name = "hello"
    version = "1.0"
    def initialize(self, event_bus, app):
        app.header_injector.register_variable("HELLO", lambda ctx: self.settings.get("word", "hi"))
    def shutdown(self):
        pass
"""


class TestPlugins:
    def test_load_configure_shutdown(self, tmp_path, demo_app):
        (tmp_path / "hello.py").write_text(PLUGIN)
        (tmp_path / "broken.py").write_text("raise RuntimeError('boom')")
        (tmp_path / "_private.py").write_text(PLUGIN)
        pm = PluginManager()
        cfg = PluginsConfig(dirs=[str(tmp_path)], entry_points=False, settings={"hello": {"word": "yo"}})
        assert pm.discover_and_load_config(cfg, demo_app.event_bus, demo_app) == 1
        assert demo_app.header_injector.resolve("${HELLO}") == "yo"
        assert pm.discover_and_load_config(cfg, demo_app.event_bus, demo_app) == 0  # duplicate skipped
        pm.shutdown_all()
        assert pm.loaded_plugins == []

    def test_allow_list(self, tmp_path, demo_app):
        (tmp_path / "hello.py").write_text(PLUGIN)
        cfg = PluginsConfig(dirs=[str(tmp_path)], entry_points=False, allow=["other"])
        assert PluginManager().discover_and_load_config(cfg, demo_app.event_bus, demo_app) == 0

    def test_missing_dir(self):
        assert PluginManager().discover_and_load("/definitely/not/here") == 0

    def test_example_plugins(self, demo_app):
        from phonesimul.plugins.examples.auto_dtmf import AutoDtmfPlugin
        from phonesimul.plugins.examples.custom_header_generator import TimestampHeaderPlugin

        ts = TimestampHeaderPlugin()
        ts.configure({"add_header": "X-Sig"})
        ts.initialize(demo_app.event_bus, demo_app)
        auto = AutoDtmfPlugin()
        auto.configure({"digits": "42", "delay": 0.1})
        auto.initialize(demo_app.event_bus, demo_app)
        call = demo_app.make_call("echo")
        assert call.wait_for_dtmf("42", timeout=8) == "42"  # sent by the plugin, echoed back
        invite = call.find_messages("send", "INVITE")[0]
        assert ":" in invite.header("X-Sig")
        call.hangup()
        auto.shutdown()
        ts.shutdown()
