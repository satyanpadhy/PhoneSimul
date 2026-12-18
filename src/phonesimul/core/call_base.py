"""Backend-independent call and account model.

`BaseCall` holds state, metrics and the blocking `wait_*` helpers used by the CLI and
scenarios. The PJSIP backend (core/call.py) and the demo backend (core/demo.py) only
implement the SIP-specific operations, so every frontend works identically on both.

Threading: state changes happen on the SIP worker thread (`_update_state` & co.);
public methods may be called from any thread; `wait_*` methods must NOT be called from
the worker thread (they would block the stack they are waiting on).
"""

from __future__ import annotations

import itertools
import logging
import threading
import time
from collections import deque
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from enum import Enum
from typing import TYPE_CHECKING, Any

from phonesimul.core.config import AccountConfig, AppConfig, HeaderRule, SdpAttribute
from phonesimul.core.errors import CallError
from phonesimul.core.events import EventBus, EventType
from phonesimul.core.headers import HeaderInjector, HeaderInput, to_rules
from phonesimul.core.quality import QualityStats
from phonesimul.core.sip_message import MessageCapture, SipMessage

if TYPE_CHECKING:
    from phonesimul.core.worker import SipWorker, TimerHandle

logger = logging.getLogger(__name__)

DTMF_DIGITS = set("0123456789*#ABCDabcd")
DTMF_METHODS = ("auto", "rfc2833", "sip_info", "inband")
AUDIO_POLL_INTERVAL = 0.05


class CallState(str, Enum):
    NULL = "NULL"
    CALLING = "CALLING"
    INCOMING = "INCOMING"
    EARLY = "EARLY"
    CONNECTING = "CONNECTING"
    CONFIRMED = "CONFIRMED"
    DISCONNECTED = "DISCONNECTED"


class CallDirection(str, Enum):
    OUTGOING = "outgoing"
    INCOMING = "incoming"


@dataclass
class CallMetrics:
    """Timing of one call. Monotonic clock; `created_at` is wall-clock for reports."""

    created_at: float = field(default_factory=time.time)
    # Creation time, then (outgoing calls) reset when the INVITE is sent: local work before it
    # (media/SRTP setup, worker queueing in load tests) is not post-dial delay.
    t_start: float = field(default_factory=time.monotonic)
    invite_sent: bool = False
    t_early: float | None = None
    t_answered: float | None = None
    t_ended: float | None = None

    def _ms(self, t: float | None) -> float | None:
        return None if t is None else round((t - self.t_start) * 1000, 2)

    @property
    def pdd_ms(self) -> float | None:
        """Post-dial delay: INVITE -> first ringing/progress (or final response if none)."""
        if self.t_early is not None:
            return self._ms(self.t_early)
        if self.t_answered is not None:
            return self._ms(self.t_answered)
        return self._ms(self.t_ended)

    @property
    def setup_ms(self) -> float | None:
        """INVITE -> answer."""
        return self._ms(self.t_answered)

    @property
    def duration(self) -> float:
        """Seconds since answer (until hangup); 0 if never answered."""
        if self.t_answered is None:
            return 0.0
        end = self.t_ended if self.t_ended is not None else time.monotonic()
        return max(0.0, end - self.t_answered)


@dataclass
class CallServices:
    """What a call needs from the application."""

    event_bus: EventBus
    worker: SipWorker
    injector: HeaderInjector
    config: AppConfig
    capture: MessageCapture | None = None
    on_ended: Callable[[BaseCall], None] | None = None
    # Incoming call arrived (app applies ring/answer/reject policy)
    on_incoming: Callable[[BaseCall], None] | None = None
    # The stack created a call by itself (incoming REFER / Replaces): track it
    register_call: Callable[[BaseCall], None] | None = None


class BaseAccount:
    """A SIP identity. Registration state is updated by the backend."""

    def __init__(self, config: AccountConfig, services: CallServices) -> None:
        self.config = config
        self.services = services
        self.is_registered = False
        self.reg_code = 0
        self.reg_reason = ""
        self.reg_expires = 0
        self._reg_event = threading.Condition()
        self._reg_seen = False

    @property
    def id(self) -> str:
        return self.config.id

    @property
    def sip_uri(self) -> str:
        return self.config.sip_uri

    @property
    def display_name(self) -> str:
        return self.config.display_name or self.config.sip_uri

    @property
    def wants_registration(self) -> bool:
        return bool(self.config.registrar) and self.config.register_on_start

    def _set_registration(self, code: int, reason: str, expires: int) -> None:
        self.reg_code, self.reg_reason, self.reg_expires = code, reason, expires
        self.is_registered = 200 <= code < 300 and expires > 0
        with self._reg_event:
            self._reg_seen = True
            self._reg_event.notify_all()
        self.services.event_bus.emit(
            EventType.REGISTRATION_STATE,
            account=self,
            account_id=self.id,
            account_uri=self.sip_uri,
            code=code,
            reason=reason,
            is_registered=self.is_registered,
            expires=expires,
        )

    def wait_for_registration(self, timeout: float = 10.0) -> bool:
        """Block until the first registration result arrives; True if registered."""
        deadline = time.monotonic() + timeout
        with self._reg_event:
            while not self._reg_seen:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                self._reg_event.wait(remaining)
        return self.is_registered

    # Backend hooks
    def register(self) -> None:
        raise NotImplementedError

    def unregister(self) -> None:
        raise NotImplementedError

    def shutdown(self) -> None:
        raise NotImplementedError

    def create_call(self, direction: CallDirection = CallDirection.OUTGOING) -> BaseCall:
        raise NotImplementedError


class BaseCall:
    """One call (either direction). Subclasses implement the `_do_*` operations."""

    _ids = itertools.count(1)

    def __init__(self, account: BaseAccount, direction: CallDirection = CallDirection.OUTGOING) -> None:
        self.id = next(BaseCall._ids)  # stable; PJSIP reuses its own call slot ids
        self.account = account
        self.services = account.services
        self.direction = direction
        self.state = CallState.NULL
        self.state_text = "NULL"
        self.last_status_code = 0
        self.last_reason = ""
        self.remote_uri = ""
        self.local_uri = account.sip_uri
        self.sip_call_id = ""
        self.on_hold = False
        self.remote_hold = False
        self.muted = False
        self.audio_active = False
        self.recording_path = ""
        self.playing = ""
        self.index = 0  # position in a load test / batch (template ${CALL_INDEX})
        self.metrics = CallMetrics()
        self.quality: QualityStats | None = None  # last RTP/RTCP sample (loss, jitter, RTT, MOS)
        self.messages: deque[SipMessage] = deque(maxlen=500)
        self.user_data: dict[str, Any] = {}
        self._dtmf: list[str] = []
        self._headers: list[HeaderRule] = []
        self._sdp_attrs: list[SdpAttribute] = []
        self._body: tuple[str, str] | None = None
        self._cond = threading.Condition()
        self._timers: list[TimerHandle] = []
        self._ended = False

    # ── Read-only state ─────────────────────────────────────────

    @property
    def call_id(self) -> int:
        return self.id

    @property
    def is_active(self) -> bool:
        """True while the call is answered and not yet ended."""
        return self.state == CallState.CONFIRMED

    @property
    def is_ended(self) -> bool:
        return self.state == CallState.DISCONNECTED

    @property
    def duration(self) -> float:
        return self.metrics.duration

    @property
    def dtmf_received(self) -> str:
        with self._cond:
            return "".join(self._dtmf)

    @property
    def caller_uri(self) -> str:
        return self.local_uri if self.direction == CallDirection.OUTGOING else self.remote_uri

    @property
    def callee_uri(self) -> str:
        return self.remote_uri if self.direction == CallDirection.OUTGOING else self.local_uri

    def context(self) -> dict[str, Any]:
        """Variables available to header/SDP/body templates for this call."""
        return {
            "call_id": self.sip_call_id,
            "caller": self.caller_uri,
            "callee": self.callee_uri,
            "account": self.account.id,
            "call_index": self.index,
            **self.user_data.get("vars", {}),
        }

    def to_dict(self) -> dict[str, Any]:
        m = self.metrics
        return {
            "id": self.id,
            "direction": self.direction.value,
            "account": self.account.id,
            "remote_uri": self.remote_uri,
            "sip_call_id": self.sip_call_id,
            "state": self.state.value,
            "status_code": self.last_status_code,
            "reason": self.last_reason,
            "started_at": m.created_at,
            "pdd_ms": m.pdd_ms,
            "setup_ms": m.setup_ms,
            "duration_s": round(m.duration, 3),
            "dtmf_received": self.dtmf_received,
            "quality": self.quality.to_dict() if self.quality else None,
        }

    def __repr__(self) -> str:
        return (
            f"<{type(self).__name__} #{self.id} {self.direction.value} {self.remote_uri} {self.state.value}>"
        )

    # ── Per-call customisation (set before make_call / answer) ──

    def add_header(self, name: str, value: str, methods: Iterable[str] = ("INVITE",)) -> None:
        self._headers += to_rules([(name, value)], list(methods))

    def add_headers(self, headers: Iterable[HeaderInput], methods: Iterable[str] = ("INVITE",)) -> None:
        self._headers += to_rules(headers, list(methods))

    def add_sdp_attribute(self, attr: SdpAttribute) -> None:
        self._sdp_attrs.append(attr)

    def set_body(self, content_type: str, content: str) -> None:
        """Extra INVITE body part (sent as multipart/mixed alongside the SDP)."""
        self._body = (content_type, content)

    def headers_for(self, method: str) -> list[tuple[str, str]]:
        return self.services.injector.headers_for(
            method, [self.account.config.headers, self._headers], self.context()
        )

    def sdp_attributes(self) -> list[SdpAttribute]:
        return [*self.services.injector.sdp_attributes, *self.account.config.sdp_attributes, *self._sdp_attrs]

    def invite_body(self) -> tuple[str, str] | None:
        if self._body:
            ctype, content = self._body
        elif self.services.config.invite_body:
            ctype = self.services.config.invite_body.content_type
            content = self.services.config.invite_body.read()
        else:
            return None
        return ctype, self.services.injector.resolve(content, self.context())

    # ── Operations (thread-safe; backend-specific parts in _do_*) ──

    def _run(self, fn: Callable[[], Any], what: str) -> Any:
        try:
            return self.services.worker.call(fn)
        except CallError:
            raise
        except Exception as exc:
            from phonesimul.core.errors import describe_pj_error

            message = f"{what} failed: {describe_pj_error(exc)}"
            logger.error("Call #%d %s", self.id, message)
            self.services.event_bus.emit(
                EventType.ERROR, source="call", message=message, call=self, call_id=self.id
            )
            raise CallError(message) from exc

    def make_call(self, dest_uri: str) -> None:
        if self.state != CallState.NULL:
            raise CallError("make_call() can only be used once per call object")
        self.remote_uri = dest_uri
        self._run(lambda: self._do_make_call(dest_uri), f"Call to {dest_uri}")

    def answer(self, code: int = 200) -> None:
        if self.direction != CallDirection.INCOMING:
            raise CallError("only incoming calls can be answered")
        if self.state not in (CallState.INCOMING, CallState.EARLY):
            raise CallError(f"cannot answer a call in state {self.state.value}")
        if not 100 < code < 300:
            raise CallError("answer code must be 1xx or 2xx; use reject() for failures")
        self._run(lambda: self._do_answer(code), "Answer")

    def reject(self, code: int = 486) -> None:
        if self.direction != CallDirection.INCOMING or self.state not in (
            CallState.INCOMING,
            CallState.EARLY,
        ):
            raise CallError("only unanswered incoming calls can be rejected")
        if not 300 <= code <= 699:
            raise CallError("reject code must be 3xx-6xx")
        self._run(lambda: self._do_hangup(code), "Reject")

    def hangup(self, code: int = 0) -> None:
        """End the call: BYE if answered, CANCEL if ringing out, response if ringing in."""
        if self._ended or self.state == CallState.DISCONNECTED:
            return
        self._run(lambda: self._do_hangup(code), "Hangup")

    def hold(self) -> None:
        self._require_active("hold")
        if not self.on_hold:
            self._run(self._do_hold, "Hold")
            self.on_hold = True

    def unhold(self) -> None:
        self._require_active("resume")
        if self.on_hold:
            self._run(self._do_unhold, "Resume")
            self.on_hold = False

    def send_dtmf(self, digits: str, method: str = "auto", duration_ms: int = 160) -> None:
        self._require_active("send DTMF")
        digits = digits.replace(" ", "")
        bad = set(digits) - DTMF_DIGITS
        if not digits or bad:
            raise CallError(f"invalid DTMF digits {digits!r} (allowed: 0-9 * # A-D)")
        if method not in DTMF_METHODS:
            raise CallError(f"unknown DTMF method {method!r}; use one of {', '.join(DTMF_METHODS)}")
        if not 40 <= duration_ms <= 5000:
            raise CallError("DTMF duration must be 40-5000 ms")
        self._run(lambda: self._do_send_dtmf(digits.upper(), method, duration_ms), "DTMF")

    def transfer(self, dest_uri: str) -> None:
        """Blind transfer (REFER)."""
        self._require_active("transfer")
        self._run(lambda: self._do_transfer(dest_uri), f"Transfer to {dest_uri}")

    def transfer_attended(self, target: BaseCall) -> None:
        """Attended transfer: REFER with Replaces pointing at `target` (another active call)."""
        self._require_active("transfer")
        if not target.is_active:
            raise CallError("attended transfer target call is not active")
        self._run(lambda: self._do_transfer_attended(target), "Attended transfer")

    # Backwards-compatible name
    def transfer_blind(self, dest_uri: str) -> None:
        self.transfer(dest_uri)

    def set_mute(self, mute: bool) -> None:
        self._run(lambda: self._do_set_mute(mute), "Mute")
        self.muted = mute

    def toggle_mute(self, mute: bool) -> None:
        self.set_mute(mute)

    def play_file(self, path: str, loop: bool = False) -> None:
        """Inject a WAV file into the call's outgoing audio (what the far end hears)."""
        self._require_active("play audio")
        from phonesimul.core.media import validate_wav

        validate_wav(path)
        self._run(lambda: self._do_play_file(path, loop), "Playback")
        self.playing = path

    def stop_playback(self) -> None:
        self._run(self._do_stop_playback, "Stop playback")
        self.playing = ""

    def start_recording(self, path: str, both_directions: bool = False) -> None:
        """Record what the far end sends (or both directions) to a WAV file."""
        self._require_active("record")
        from pathlib import Path

        out = Path(self.services.injector.resolve(str(path), self.context()))
        if out.suffix.lower() != ".wav":
            raise CallError("recording path must end in .wav")
        out.parent.mkdir(parents=True, exist_ok=True)
        self._run(lambda: self._do_start_recording(str(out), both_directions), "Recording")
        self.recording_path = str(out)

    def stop_recording(self) -> str:
        path = self.recording_path
        self._run(self._do_stop_recording, "Stop recording")
        self.recording_path = ""
        return path

    def rx_level(self) -> int:
        """Current level (0-255) of audio received from the far end; 0 without audio."""
        try:
            return int(self.services.worker.call(self._do_rx_level, timeout=2.0))
        except Exception:
            return 0

    def sample_quality(self) -> QualityStats | None:
        """Read the call's RTP/RTCP statistics now (loss, jitter, RTT, estimated MOS).

        Returns the last good sample once media has stopped; None if no audio was received.
        """
        if not self._ended and self.is_active:
            self._run(self._store_quality, "read quality")
        return self.quality

    def _store_quality(self) -> None:
        """Worker thread: refresh `self.quality` (keeps the previous sample if none is readable)."""
        try:
            q = self._do_sample_quality()
        except Exception:
            return
        if q is not None and q.packets_rx + q.packets_tx > 0:
            self.quality = q

    def _require_active(self, what: str) -> None:
        if self.state != CallState.CONFIRMED:
            raise CallError(f"cannot {what}: call is {self.state.value}")

    # ── Waiting helpers (never call from the worker thread) ────

    def wait_for_state(self, *states: CallState | str, timeout: float = 30.0) -> bool:
        wanted = {CallState(s) for s in states}
        deadline = time.monotonic() + timeout
        with self._cond:
            while self.state not in wanted:
                if self.state == CallState.DISCONNECTED:
                    return False
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return False
                self._cond.wait(remaining)
        return True

    def wait_for_answer(self, timeout: float = 30.0) -> bool:
        return self.wait_for_state(CallState.CONFIRMED, timeout=timeout)

    def wait_until_ended(self, timeout: float = 30.0) -> bool:
        deadline = time.monotonic() + timeout
        with self._cond:
            while self.state != CallState.DISCONNECTED:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return False
                self._cond.wait(remaining)
        return True

    def wait_for_dtmf(self, expected: str | None = None, count: int = 1, timeout: float = 10.0) -> str:
        """Wait until `expected` appears in received DTMF (or `count` digits arrive)."""
        target = expected.upper() if expected else None
        deadline = time.monotonic() + timeout
        with self._cond:
            while True:
                got = "".join(self._dtmf)
                if (target and target in got) or (not target and len(got) >= count):
                    return got
                remaining = deadline - time.monotonic()
                if remaining <= 0 or self.state == CallState.DISCONNECTED:
                    return got
                self._cond.wait(remaining)

    def wait_for_audio(self, threshold: int = 8, min_duration: float = 0.2, timeout: float = 10.0) -> bool:
        """Wait until the far end sends audio above `threshold` for `min_duration` seconds."""
        return self._wait_level(lambda lvl: lvl >= threshold, min_duration, timeout)

    def wait_for_silence(self, threshold: int = 8, min_duration: float = 1.0, timeout: float = 30.0) -> bool:
        """Wait until the far end is quiet (below `threshold`) for `min_duration` seconds:
        e.g. the end of an IVR prompt."""
        return self._wait_level(lambda lvl: lvl < threshold, min_duration, timeout)

    def _wait_level(self, ok: Callable[[int], bool], min_duration: float, timeout: float) -> bool:
        deadline = time.monotonic() + timeout
        since: float | None = None
        while time.monotonic() < deadline:
            if self.state == CallState.DISCONNECTED:
                return False
            level = self.rx_level() if self.audio_active else 0
            now = time.monotonic()
            if ok(level):
                since = since if since is not None else now
                if now - since >= min_duration:
                    return True
            else:
                since = None
            time.sleep(AUDIO_POLL_INTERVAL)
        return False

    def wait_for_playback(self, timeout: float = 300.0) -> bool:
        deadline = time.monotonic() + timeout
        with self._cond:
            while self.playing:
                remaining = deadline - time.monotonic()
                if remaining <= 0 or self.state == CallState.DISCONNECTED:
                    return not self.playing
                self._cond.wait(remaining)
        return True

    def find_messages(
        self, direction: str = "any", method: str | None = None, status: int | None = None
    ) -> list[SipMessage]:
        return [m for m in list(self.messages) if m.matches(direction, method, status)]

    # ── State updates (worker thread) ──────────────────────────

    def _schedule(self, delay: float, fn: Callable[[], Any]) -> None:
        self._timers.append(self.services.worker.call_later(delay, fn))

    def _set_sip_call_id(self, call_id: str) -> None:
        if call_id and call_id != self.sip_call_id:
            self.sip_call_id = call_id
            capture = self.services.capture
            if capture is not None:
                self.messages = capture.track(call_id)

    def _update_state(self, state: CallState, code: int = 0, reason: str = "") -> None:
        if self._ended:
            return
        previous = self.state
        now = time.monotonic()
        if code:
            self.last_status_code = code
        if reason:
            self.last_reason = reason
        if state == CallState.CALLING and not self.metrics.invite_sent:
            self.metrics.t_start = now  # the stack enters CALLING as it sends the INVITE
            self.metrics.invite_sent = True
        if state == CallState.EARLY and self.metrics.t_early is None:
            self.metrics.t_early = now
        if state == CallState.CONFIRMED and self.metrics.t_answered is None:
            self.metrics.t_answered = now
            max_dur = self.services.config.engine.max_call_duration
            if max_dur > 0:
                self._schedule(max_dur, lambda: self._safety_hangup(max_dur))
        if state == CallState.DISCONNECTED:
            self.metrics.t_ended = now
            self._ended = True
            self.audio_active = False
            self.playing = ""
            for timer in self._timers:
                timer.cancel()
            self._timers.clear()
        with self._cond:
            self.state = state
            self.state_text = state.value
            self._cond.notify_all()
        if state != previous or state == CallState.EARLY:
            self.services.event_bus.emit(
                EventType.CALL_STATE,
                call=self,
                call_id=self.id,
                state=state,
                state_text=state.value,
                last_status_code=self.last_status_code,
                last_reason=self.last_reason,
                remote_uri=self.remote_uri,
                direction=self.direction.value,
                duration=self.metrics.duration,
            )
        if state == CallState.DISCONNECTED:
            capture = self.services.capture
            if capture is not None and self.sip_call_id:
                # Keep messages on this object for assertions; stop routing new ones
                self.messages = deque(self.messages, maxlen=self.messages.maxlen)
                capture.forget(self.sip_call_id)
            if self.services.on_ended is not None:
                self.services.on_ended(self)

    def _safety_hangup(self, limit: float) -> None:
        if self.state == CallState.CONFIRMED:
            logger.warning("Call #%d exceeded max_call_duration (%.0fs): hanging up", self.id, limit)
            try:
                self._do_hangup(0)
            except Exception:
                logger.exception("Safety hangup failed")

    def _on_dtmf(self, digit: str, method: str = "") -> None:
        with self._cond:
            self._dtmf.append(digit.upper())
            self._cond.notify_all()
        self.services.event_bus.emit(
            EventType.DTMF_RECEIVED, call=self, call_id=self.id, digit=digit.upper(), method=method
        )

    def _set_media(self, active: bool, remote_hold: bool = False) -> None:
        self.audio_active = active
        self.remote_hold = remote_hold
        self.services.event_bus.emit(
            EventType.CALL_MEDIA_STATE,
            call=self,
            call_id=self.id,
            active=active,
            on_hold=self.on_hold,
            remote_hold=remote_hold,
        )

    def _playback_finished(self) -> None:
        path = self.playing
        with self._cond:
            self.playing = ""
            self._cond.notify_all()
        self.services.event_bus.emit(EventType.PLAYBACK_FINISHED, call=self, call_id=self.id, path=path)

    # ── Backend operations (run on the worker thread) ──────────

    def _do_make_call(self, dest_uri: str) -> None:
        raise NotImplementedError

    def _do_answer(self, code: int) -> None:
        raise NotImplementedError

    def _do_hangup(self, code: int) -> None:
        raise NotImplementedError

    def _do_hold(self) -> None:
        raise NotImplementedError

    def _do_unhold(self) -> None:
        raise NotImplementedError

    def _do_send_dtmf(self, digits: str, method: str, duration_ms: int) -> None:
        raise NotImplementedError

    def _do_transfer(self, dest_uri: str) -> None:
        raise NotImplementedError

    def _do_transfer_attended(self, target: BaseCall) -> None:
        raise NotImplementedError

    def _do_set_mute(self, mute: bool) -> None:
        raise NotImplementedError

    def _do_play_file(self, path: str, loop: bool) -> None:
        raise NotImplementedError

    def _do_stop_playback(self) -> None:
        raise NotImplementedError

    def _do_start_recording(self, path: str, both: bool) -> None:
        raise NotImplementedError

    def _do_stop_recording(self) -> None:
        raise NotImplementedError

    def _do_sample_quality(self) -> QualityStats | None:
        return None

    def _do_rx_level(self) -> int:
        return 0
