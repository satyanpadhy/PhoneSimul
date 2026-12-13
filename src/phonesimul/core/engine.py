"""PJSUA2 Endpoint lifecycle.

The endpoint is created, configured, polled and destroyed on the SIP worker thread
(see core/worker.py). PJSIP is optional at import time so the rest of PhoneSimul
(config, demo mode, GUI layout, tests) works without it.
"""

from __future__ import annotations

import contextlib
import ctypes
import logging
import os
import re
import sys
from collections.abc import Iterator
from typing import Any

from phonesimul import __version__
from phonesimul.core.config import AppConfig, MediaConfig, TransportConfig
from phonesimul.core.errors import ConfigError, EngineUnavailableError, describe_pj_error
from phonesimul.core.events import EventBus, EventType
from phonesimul.core.transport import create_transport

logger = logging.getLogger(__name__)
pjsip_logger = logging.getLogger("phonesimul.pjsip")

try:
    import pjsua2 as pj

    PJSIP_AVAILABLE = True
except ImportError:
    pj = None  # type: ignore[assignment]
    PJSIP_AVAILABLE = False

INSTALL_HINT = (
    "PJSIP Python bindings (pjsua2) are not installed. Build them with scripts/build_pjsip.sh "
    "(Linux/macOS) or scripts/build_pjsip.ps1 (Windows), use the Docker image, or run with "
    "--demo to try PhoneSimul without a SIP stack. See docs/installation.md."
)


def _c_fflush() -> None:
    """Flush the C runtime's stdio buffers (PJSIP's default log writer uses printf)."""
    try:
        libc = ctypes.CDLL("ucrtbase") if sys.platform == "win32" else ctypes.CDLL(None)
        libc.fflush(None)
    except (OSError, AttributeError):  # pragma: no cover - exotic C runtimes
        pass


@contextlib.contextmanager
def _silence_c_stdout() -> Iterator[None]:
    """Send everything written to file descriptor 1 (stdout) to the null device for the block.

    No-op when there is no usable stdout (pythonw.exe GUI, some test runners).
    """
    try:
        sys.stdout.flush()
        saved = os.dup(1)
    except (OSError, ValueError, AttributeError):
        yield
        return
    devnull = os.open(os.devnull, os.O_WRONLY)
    try:
        os.dup2(devnull, 1)
        yield
    finally:
        _c_fflush()  # printf output still buffered must go to the null device, not to stdout later
        os.dup2(saved, 1)
        os.close(saved)
        os.close(devnull)


MAX_CALLS_HINT = (
    "The PJSIP build limits concurrent calls (PJSUA_MAX_CALLS, 32 by default). Rebuild PJSIP "
    "with the config_site.h from scripts/ (see docs/load_testing.md#scaling) or lower max_calls."
)

# PJSUA logs every SIP packet as "TX|RX <n> bytes <desc> to|from <addr>:\n<message>\n--end msg--"
_SIP_LOG_RE = re.compile(r"\b(TX|RX) \d+ bytes [^\n]*:\r?\n(.*?)\r?\n--end msg--", re.DOTALL)
_PJ_TO_PY = {0: logging.CRITICAL, 1: logging.ERROR, 2: logging.WARNING, 3: logging.INFO}
# Logged as an error for every busy port while PJSIP searches for a free RTP port pair (common
# when a caller and a listener share one host); a real failure surfaces as a call media error.
_RETRIED_BIND = re.compile(r"RTP socket bind\(\) at .* error: Address already in use")


def parse_sip_log(text: str) -> tuple[str, str] | None:
    """Extract (direction, message) from a PJSIP log entry, or None if it isn't a SIP packet."""
    match = _SIP_LOG_RE.search(text)
    if match is None:
        return None
    return ("send" if match.group(1) == "TX" else "recv", match.group(2).strip())


if PJSIP_AVAILABLE:

    class _LogWriter(pj.LogWriter):
        """Routes PJSIP logs to Python logging and SIP packets to the EventBus.

        Called from any PJSIP thread; must never raise into C++.
        """

        def __init__(self, event_bus: EventBus) -> None:
            super().__init__()
            self._event_bus = event_bus

        def write(self, entry: Any) -> None:
            try:
                packet = parse_sip_log(entry.msg)
                if packet is not None:
                    direction, message = packet
                    self._event_bus.emit(EventType.SIP_MESSAGE_LOG, direction=direction, message=message)
                    return
                level = _PJ_TO_PY.get(entry.level, logging.DEBUG)
                if level > logging.DEBUG and _RETRIED_BIND.search(entry.msg):
                    level = logging.DEBUG  # PJSIP moves on to the next RTP port pair
                if pjsip_logger.isEnabledFor(level):
                    pjsip_logger.log(level, "%s", entry.msg.rstrip())
            except Exception:  # pragma: no cover - never propagate into PJSIP
                pass


def build_ep_config(config: AppConfig, writer: Any = None) -> Any:
    """Map AppConfig to pj.EpConfig (pure: testable against a fake pjsua2)."""
    eng, media, nat = config.engine, config.media, config.nat
    ep_cfg = pj.EpConfig()

    ua = ep_cfg.uaConfig
    ua.userAgent = eng.user_agent or f"PhoneSimul/{__version__}"
    ua.maxCalls = eng.max_calls
    ua.threadCnt = 0  # all SIP processing on the SIP worker thread (see core/worker.py)
    ua.mainThreadOnly = False
    for server in nat.stun_servers:
        ua.stunServer.append(server)
    ua.stunIgnoreFailure = nat.stun_ignore_failure

    log = ep_cfg.logConfig
    # SIP packets are logged by PJSIP at level 4: the trace needs the writer to see them
    console = max(eng.console_log_level, 4) if eng.sip_trace else eng.console_log_level
    log.consoleLevel = console
    log.level = max(eng.log_level, console)
    log.msgLogging = bool(eng.sip_trace)
    if writer is not None:
        log.writer = writer

    apply_media_config(ep_cfg.medConfig, media)
    return ep_cfg


def apply_media_config(med: Any, media: MediaConfig) -> None:
    med.clockRate = media.clock_rate
    med.sndClockRate = media.snd_clock_rate
    med.channelCount = 1
    med.noVad = not media.vad
    med.jbMin = media.jitter_buffer_min
    med.jbMax = media.jitter_buffer_max
    if media.null_audio:
        # Headless, calls are not connected to the (null) sound device, so PJSIP would close it
        # after sndAutoCloseTime (1 s). The device's clock drives the conference bridge: without
        # it no RTP goes out (no RFC 2833 DTMF, no WAV playback) and audio levels stay at 0.
        med.sndAutoCloseTime = -1
    if media.echo_cancellation:
        med.ecTailLen = media.ec_tail_len
        webrtc = getattr(pj, "PJMEDIA_ECHO_WEBRTC", None)
        if webrtc is not None:
            med.ecOptions = webrtc
    else:
        med.ecTailLen = 0  # 0 disables echo cancellation


def configure_codecs(ep: Any, media: MediaConfig) -> list[str]:
    """Order codecs as configured; returns the enabled codec ids, highest priority first."""
    try:
        available = [(c.codecId, c.priority) for c in ep.codecEnum2()]
    except AttributeError:  # older PJSIP
        available = [(c.codecId, c.priority) for c in ep.codecEnum()]
    wanted = media.codecs
    priority: dict[str, int] = {}
    for i, name in enumerate(wanted):
        hits = [cid for cid, _ in available if cid.lower().startswith(name.lower())]
        if not hits:
            logger.warning("Codec %s is not available in this PJSIP build", name)
        for cid in hits:
            priority.setdefault(cid, max(255 - i, 2))
    if wanted and not priority:
        names = ", ".join(cid for cid, _ in available)
        raise ConfigError(f"none of the configured codecs are available; this build has: {names}")
    ceiling = max(255 - len(wanted) - 1, 1)
    for cid, current in available:
        if cid in priority:
            prio = priority[cid]
        elif media.codecs_exclusive:
            prio = 0  # disabled
        else:
            prio = min(current, ceiling)
        try:
            ep.codecSetPriority(cid, prio)
        except Exception:
            logger.debug("Cannot set priority of codec %s", cid)
    enabled = sorted((cid for cid, _ in available if priority.get(cid, 0) or not media.codecs_exclusive),
                     key=lambda c: -priority.get(c, 0))  # fmt: skip
    logger.info("Codecs (by priority): %s", ", ".join(enabled[:8]))
    return enabled


class PhoneEngine:
    """Owns the process-wide PJSUA2 Endpoint. Everything here runs on the SIP worker."""

    _instance: PhoneEngine | None = None

    def __init__(self, config: AppConfig, event_bus: EventBus, worker: Any) -> None:
        self.config = config
        self.event_bus = event_bus
        self.worker = worker
        self._ep: Any = None
        self._log_writer: Any = None
        self._transports: dict[tuple[str, bool], int] = {}
        self._started = False

    @classmethod
    def instance(cls) -> PhoneEngine | None:
        return cls._instance

    @property
    def is_available(self) -> bool:
        """True if the PJSIP bindings can be imported."""
        return PJSIP_AVAILABLE

    @property
    def is_running(self) -> bool:
        return self._started

    @property
    def endpoint(self) -> Any:
        return self._ep

    # ── Lifecycle ───────────────────────────────────────────────

    def start(self, media_manager: Any = None) -> None:
        """Create and start the endpoint on the worker. Raises EngineUnavailableError."""
        if not PJSIP_AVAILABLE:
            raise EngineUnavailableError(INSTALL_HINT)
        if PhoneEngine._instance is not None and PhoneEngine._instance is not self:
            raise EngineUnavailableError("another PhoneSimul engine is already running in this process")
        PhoneEngine._instance = self
        try:
            self.worker.call(lambda: self._start(media_manager), timeout=60)
        except Exception:
            PhoneEngine._instance = None
            raise

    def _start(self, media_manager: Any) -> None:
        self._ep = pj.Endpoint()
        try:
            self._log_writer = _LogWriter(self.event_bus)  # PJSIP keeps a raw pointer
            # Until libInit() applies our log config, PJSIP logs to C stdout at its compile-time
            # level; keep that out of stdout (it would corrupt --json / CSV output).
            with _silence_c_stdout():
                self._ep.libCreate()
                try:
                    self._ep.libInit(build_ep_config(self.config, self._log_writer))
                except Exception as exc:
                    detail = describe_pj_error(exc)
                    hint = f" {MAX_CALLS_HINT}" if self.config.engine.max_calls > 31 else ""
                    raise EngineUnavailableError(f"PJSIP initialisation failed: {detail}.{hint}") from exc

            transports = self.config.transports or [TransportConfig(type="udp")]
            for tcfg in transports:
                self._create_transport(tcfg)
            configure_codecs(self._ep, self.config.media)
            if media_manager is not None:
                media_manager.apply_config(
                    self.config.media.capture_device,
                    self.config.media.playback_device,
                    self.config.media.null_audio,
                )
            elif self.config.media.null_audio:
                self._ep.audDevManager().setNullDev()
            self._ep.libStart()
        except Exception:
            self._destroy()
            raise
        self._started = True
        self.worker.set_poller(self._poll)
        self.event_bus.emit(EventType.ENGINE_STATE, state="started")
        logger.info(
            "SIP engine started (PJSIP %s, max_calls=%d)",
            self._ep.libVersion().full,
            self.config.engine.max_calls,
        )

    def _poll(self, timeout_ms: int) -> None:
        if self._ep is not None:
            self._ep.libHandleEvents(timeout_ms)

    def _create_transport(self, tcfg: TransportConfig) -> int:
        tid = create_transport(self._ep, tcfg, security=self.config.security, nat=self.config.nat)
        self._transports.setdefault((tcfg.type, tcfg.ipv6), tid)
        return tid

    def transport_id(self, kind: str, ipv6: bool = False) -> int:
        """Transport id for an account (worker thread); created on demand on any port."""
        key = (kind, ipv6)
        if key not in self._transports:
            self._create_transport(TransportConfig(type=kind, ipv6=ipv6))  # type: ignore[arg-type]
        return self._transports[key]

    def handle_events(self, timeout_ms: int = 10) -> None:
        """Pump the stack (worker thread) - used while waiting during shutdown."""
        self._poll(timeout_ms)

    def hangup_all(self) -> None:
        if self._ep is not None:
            try:
                self._ep.hangupAllCalls()
            except Exception:
                logger.exception("hangupAllCalls failed")

    def set_null_audio_device(self) -> None:
        """Use no sound card (must be called before start(), or applies immediately)."""
        self.config.media.null_audio = True
        if self._started:
            self.worker.call(lambda: self._ep.audDevManager().setNullDev())

    def shutdown(self) -> None:
        """Destroy the endpoint (accounts and calls must already be released)."""
        if self._ep is not None and self.worker.is_running:
            try:
                self.worker.call(self._destroy, timeout=self.config.engine.shutdown_timeout + 10)
            except Exception:
                logger.exception("Error during engine shutdown")
        PhoneEngine._instance = None
        if self._started:
            self._started = False
            self.event_bus.emit(EventType.ENGINE_STATE, state="stopped")

    def _destroy(self) -> None:
        self.worker.set_poller(None)
        if self._ep is not None:
            try:
                self._ep.libDestroy()
                logger.info("SIP engine stopped")
            except Exception:
                logger.exception("libDestroy failed")
        self._ep = None
        self._log_writer = None  # only after libDestroy: PJSIP may log until then
        self._transports.clear()
        self._started = False
