"""Demo backend: a simulated SIP peer so PhoneSimul runs without PJSIP or a server.

DemoAccount/DemoCall implement the same interface as the PJSIP backend and emit the same
events (REGISTRATION_STATE, CALL_STATE, SIP_MESSAGE_LOG with realistic messages carrying
the resolved custom headers, DTMF_RECEIVED, ...). Everything is driven by timers on the
SIP worker, so a load test with thousands of demo calls needs no extra threads.

The dialed user part picks the far end's behaviour:

    486..., busy          486 Busy Here            (any 3-digit 400-699 prefix: that code)
    404..., nobody        404 Not Found
    noanswer              rings until cancelled
    slow                  answers after 8 s
    short                 answers, far end hangs up after 5 s
    echo                  answers and echoes every DTMF digit back
    anything else         answers after ~2 s; far end hangs up after 2 minutes

After answer the far end "plays" a 2 s IVR prompt (audible to wait_for_audio), then is
silent; each DTMF digit received triggers another 1.5 s prompt. An account whose user
part starts with "fail" gets 403 Forbidden on REGISTER.
"""

from __future__ import annotations

import functools
import logging
import random
import time
import uuid
import wave

from phonesimul.core.call_base import (
    BaseAccount,
    BaseCall,
    CallDirection,
    CallServices,
    CallState,
)
from phonesimul.core.config import AccountConfig, parse_sip_uri
from phonesimul.core.errors import CallError
from phonesimul.core.events import EventType
from phonesimul.core.headers import apply_sdp_attributes
from phonesimul.core.media import validate_wav
from phonesimul.core.quality import QualityStats

logger = logging.getLogger(__name__)

LOCAL_IP = "192.0.2.10"  # TEST-NET addresses: never routable
REMOTE_IP = "192.0.2.20"
FAR_END_HANGUP_SECONDS = 120.0
PROMPT_SECONDS = 2.0
PROMPT_LEVEL = 120

REASONS = {
    400: "Bad Request", 401: "Unauthorized", 403: "Forbidden", 404: "Not Found",
    408: "Request Timeout", 410: "Gone", 480: "Temporarily Unavailable", 484: "Address Incomplete",
    486: "Busy Here", 487: "Request Terminated", 488: "Not Acceptable Here",
    500: "Server Internal Error", 502: "Bad Gateway", 503: "Service Unavailable",
    504: "Server Time-out", 600: "Busy Everywhere", 603: "Decline", 604: "Does Not Exist Anywhere",
}  # fmt: skip


def _token() -> str:
    return uuid.uuid4().hex[:10]


def reason_phrase(code: int) -> str:
    return REASONS.get(code, "OK" if 200 <= code < 300 else "Error")


class DemoAccount(BaseAccount):
    """Simulated account: registration is a scripted 401 challenge + 200 OK."""

    def __init__(self, config: AccountConfig, services: CallServices) -> None:
        super().__init__(config, services)
        self._registered_once = False

    def create(self) -> None:
        if self.wants_registration:
            self.services.worker.call_later(0.3, self._simulate_register)

    def register(self) -> None:
        self.services.worker.call_later(0.1, self._simulate_register)

    def unregister(self) -> None:
        if self.is_registered:
            self.services.worker.call_later(0, lambda: self._simulate_register(expires=0))

    def shutdown(self) -> None:
        self.is_registered = False

    def create_call(self, direction: CallDirection = CallDirection.OUTGOING) -> DemoCall:
        return DemoCall(self, direction)

    def _simulate_register(self, expires: int | None = None) -> None:
        exp = self.config.reg_expiry if expires is None else expires
        registrar = self.config.registrar or f"sip:{self.config.domain}"
        call_id = f"{_token()}@{LOCAL_IP}"
        base = [
            f"Via: SIP/2.0/UDP {LOCAL_IP}:5060;rport;branch=z9hG4bK{_token()}",
            f"From: <{self.sip_uri}>;tag={_token()}",
            f"To: <{self.sip_uri}>",
            f"Call-ID: {call_id}",
        ]
        custom = [
            f"{n}: {v}"
            for n, v in self.services.injector.headers_for(
                "REGISTER", [self.config.headers], {"account": self.id, "caller": self.sip_uri}
            )
        ]
        fail = self.config.user.lower().startswith("fail")
        exchange = [
            ("send", f"REGISTER {registrar} SIP/2.0", ["CSeq: 1 REGISTER", f"Expires: {exp}", *custom]),
            ("recv", "SIP/2.0 401 Unauthorized",
             ["CSeq: 1 REGISTER", f'WWW-Authenticate: Digest realm="demo", nonce="{_token()}"']),
            ("send", f"REGISTER {registrar} SIP/2.0",
             ["CSeq: 2 REGISTER", f"Expires: {exp}", *custom,
              f'Authorization: Digest username="{self.config.auth_username}", realm="demo"']),
            ("recv", "SIP/2.0 403 Forbidden" if fail else "SIP/2.0 200 OK",
             ["CSeq: 2 REGISTER"] + ([] if fail else [f"Contact: <{self.sip_uri}>;expires={exp}"])),
        ]  # fmt: skip
        for direction, first, extra in exchange:
            text = "\r\n".join([first, *base, *extra, "Content-Length: 0"]) + "\r\n\r\n"
            self.services.event_bus.emit(EventType.SIP_MESSAGE_LOG, direction=direction, message=text)
        if fail:
            self._set_registration(403, "Forbidden", 0)
        else:
            self._set_registration(200, "OK", exp)


class DemoCall(BaseCall):
    """A simulated call (either direction)."""

    def __init__(self, account: BaseAccount, direction: CallDirection = CallDirection.OUTGOING):
        super().__init__(account, direction)
        self._rng = random.Random()
        self._dialog_id = f"{_token()}@{LOCAL_IP}"
        self._from_tag = _token()
        self._to_tag = _token()
        self._cseq = 0
        self._has_to_tag = False
        self._behaviour = "answer"
        self._failure: tuple[int, str] | None = None
        self._speech: tuple[float, float] = (0.0, 0.0)  # (start, end) of far-end "prompt"
        self._record_started = 0.0
        self._incoming_headers: list[str] = []

    # ── Outgoing ────────────────────────────────────────────────

    def _do_make_call(self, dest_uri: str) -> None:
        parts = parse_sip_uri(dest_uri)
        if parts is None and not dest_uri.startswith("tel:"):
            self._update_state(CallState.DISCONNECTED, 0, "Invalid URI")
            raise CallError(f"invalid destination URI {dest_uri!r}")
        user = (parts["user"] if parts else dest_uri[4:]).lower()
        code = int(user[:3]) if user[:3].isdigit() else 0
        if user.startswith("busy"):
            code = 486
        elif user.startswith("nobody"):
            code = 404
        if 400 <= code <= 699:
            self._failure = (code, reason_phrase(code))
        for name in ("noanswer", "slow", "short", "echo"):
            if user.startswith(name):
                self._behaviour = name
        self._set_sip_call_id(self._dialog_id)
        body = self.invite_body()
        sdp = self._sdp("sendrecv")
        extra = [f"{n}: {v}" for n, v in self.headers_for("INVITE")]
        if body:
            boundary = _token()
            extra.append(f"Content-Type: multipart/mixed;boundary={boundary}")
            payload = (
                f"--{boundary}\r\nContent-Type: application/sdp\r\n\r\n{sdp}\r\n"
                f"--{boundary}\r\nContent-Type: {body[0]}\r\n\r\n{body[1]}\r\n--{boundary}--"
            )
            self._send("INVITE", extra, payload, content_type=False)
        else:
            self._send("INVITE", extra, sdp)
        self._update_state(CallState.CALLING)
        self._schedule(0.1, lambda: self._recv_response(100, "Trying", "INVITE"))
        self._schedule(0.6, self._progress)

    def _progress(self) -> None:
        if self._ended:
            return
        if self._failure:
            self._recv_response(*self._failure, "INVITE")
            self._send("ACK")
            self._update_state(CallState.DISCONNECTED, *self._failure)
            return
        self._recv_response(180, "Ringing", "INVITE")
        self._update_state(CallState.EARLY, 180, "Ringing")
        if self._behaviour == "noanswer":
            return
        delay = 8.0 if self._behaviour == "slow" else self._rng.uniform(1.2, 2.2)
        self._schedule(delay, self._far_end_answers)

    def _far_end_answers(self) -> None:
        if self._ended:
            return
        self._recv_response(200, "OK", "INVITE", self._sdp("sendrecv"))
        self._update_state(CallState.CONNECTING, 200, "OK")
        self._send("ACK")
        self._connected()
        hangup_after = 5.0 if self._behaviour == "short" else FAR_END_HANGUP_SECONDS
        self._schedule(hangup_after, self._far_end_hangs_up)

    def _connected(self) -> None:
        self._update_state(CallState.CONFIRMED, 200, "OK")
        self._set_media(True)
        now = time.monotonic()
        self._speech = (now + 0.2, now + 0.2 + PROMPT_SECONDS)

    def _far_end_hangs_up(self) -> None:
        if self._ended or self.state != CallState.CONFIRMED:
            return
        self._recv_request("BYE")
        self._finish(200, "Normal call clearing")

    # ── Incoming (simulate_incoming) ────────────────────────────

    def simulate_incoming(self, from_uri: str, headers: list[str] | None = None) -> None:
        """Worker thread: an INVITE arrives from `from_uri`."""
        self.remote_uri = from_uri
        self._set_sip_call_id(self._dialog_id)
        self._incoming_headers = list(headers or [])
        self._recv_request("INVITE", self._sdp("sendrecv"), self._incoming_headers, reply=False)
        self._emit("send", "SIP/2.0 100 Trying", self._in_dialog_headers("INVITE", tag=False))
        self._update_state(CallState.INCOMING)

    def _do_answer(self, code: int) -> None:
        custom = [f"{n}: {v}" for n, v in self.headers_for("RESPONSE")]
        if code < 200:
            self._emit("send", f"SIP/2.0 {code} {reason_phrase(code) if code != 180 else 'Ringing'}",
                       self._in_dialog_headers("INVITE") + custom)  # fmt: skip
            self._update_state(CallState.EARLY, code)
            return
        headers = self._in_dialog_headers("INVITE") + [f"Contact: <{self.local_uri}>", *custom]
        self._emit("send", "SIP/2.0 200 OK", headers, self._sdp("sendrecv"))
        self._update_state(CallState.CONNECTING, 200, "OK")
        self._schedule(0.05, self._incoming_acked)

    def _incoming_acked(self) -> None:
        if self._ended:
            return
        self._emit("recv", f"ACK {self.local_uri} SIP/2.0", self._in_dialog_headers("ACK"))
        self._connected()

    # ── Common operations ───────────────────────────────────────

    def _do_hangup(self, code: int) -> None:
        if self._ended:
            return
        if self.state == CallState.CONFIRMED:
            self._send("BYE", [f"{n}: {v}" for n, v in self.headers_for("BYE")])
            self._recv_response(200, "OK", "BYE")
            self._finish(200, "Normal call clearing")
        elif self.direction == CallDirection.INCOMING:
            code = code or 603
            custom = [f"{n}: {v}" for n, v in self.headers_for("RESPONSE")]
            self._emit("send", f"SIP/2.0 {code} {reason_phrase(code)}",
                       self._in_dialog_headers("INVITE") + custom)  # fmt: skip
            self._finish(code, reason_phrase(code))
        else:
            self._send("CANCEL")
            self._recv_response(200, "OK", "CANCEL")
            self._recv_response(487, "Request Terminated", "INVITE")
            self._send("ACK")
            self._finish(487, "Request Terminated")

    def _finish(self, code: int, reason: str) -> None:
        if self.recording_path:
            self._do_stop_recording()
        if self.metrics.t_answered is not None:
            self._store_quality()
        self._update_state(CallState.DISCONNECTED, code, reason)

    def _do_hold(self) -> None:
        self._reinvite("sendonly")

    def _do_unhold(self) -> None:
        self._reinvite("sendrecv")

    def _reinvite(self, direction: str) -> None:
        self._send("INVITE", [f"{n}: {v}" for n, v in self.headers_for("INVITE")], self._sdp(direction))
        answer = "recvonly" if direction == "sendonly" else "sendrecv"
        self._recv_response(200, "OK", "INVITE", self._sdp(answer))
        self._send("ACK")

    def _do_send_dtmf(self, digits: str, method: str, duration_ms: int) -> None:
        if method == "sip_info":
            for digit in digits:
                self._send(
                    "INFO",
                    [f"{n}: {v}" for n, v in self.headers_for("INFO")]
                    + ["Content-Type: application/dtmf-relay"],
                    f"Signal={digit}\r\nDuration={duration_ms}",
                    content_type=False,
                )
                self._recv_response(200, "OK", "INFO")
        # RFC 2833 / in-band DTMF travel in RTP: no SIP message to show
        now = time.monotonic()
        self._speech = (now + 0.3, now + 0.3 + 1.5)  # the IVR reacts with a new prompt
        if self._behaviour == "echo":
            for i, digit in enumerate(digits):
                self._schedule(0.2 + 0.25 * i, functools.partial(self._on_dtmf, digit, "rfc2833"))

    def _do_transfer(self, dest_uri: str) -> None:
        self._send("REFER", [f"Refer-To: <{dest_uri}>", f"Referred-By: <{self.local_uri}>",
                             *(f"{n}: {v}" for n, v in self.headers_for("REFER"))])  # fmt: skip
        self._recv_response(202, "Accepted", "REFER")

        def notify() -> None:
            if self._ended:
                return
            self._recv_request("NOTIFY", "SIP/2.0 200 OK", ["Event: refer", "Content-Type: message/sipfrag"])
            self.services.event_bus.emit(
                EventType.TRANSFER_STATUS, call=self, call_id=self.id,
                status_code=200, reason="OK", final=True,
            )  # fmt: skip
            if self.services.config.engine.hangup_after_transfer:
                self._do_hangup(0)

        self._schedule(0.4, notify)

    def _do_transfer_attended(self, target: BaseCall) -> None:
        self._do_transfer(f"{target.remote_uri}?Replaces={target.sip_call_id}")

    def _do_set_mute(self, mute: bool) -> None:
        pass

    def _do_play_file(self, path: str, loop: bool) -> None:
        info = validate_wav(path)
        if not loop:
            self._schedule(max(info.duration, 0.05), self._playback_finished)

    def _do_stop_playback(self) -> None:
        pass

    def _do_start_recording(self, path: str, both: bool) -> None:
        self._record_started = time.monotonic()
        self.recording_path = path

    def _do_stop_recording(self) -> None:
        path = self.recording_path
        if not path:
            return
        seconds = min(time.monotonic() - self._record_started, 600.0)
        try:
            with wave.open(path, "wb") as w:  # a valid silent WAV of the recorded length
                w.setnchannels(1)
                w.setsampwidth(2)
                w.setframerate(8000)
                w.writeframes(b"\x00\x00" * int(seconds * 8000))
        except OSError:
            logger.exception("Demo recording could not be written to %s", path)

    def _do_sample_quality(self) -> QualityStats | None:
        # Simulated: a clean network (no loss, 1.2 ms jitter, 20 ms RTT).
        packets = max(1, int(self.metrics.duration * 50))
        return QualityStats.from_counters("PCMU", packets, packets, 0, 1200.0, 2500.0, 20000.0)

    def _do_rx_level(self) -> int:
        start, end = self._speech
        return PROMPT_LEVEL if self.state == CallState.CONFIRMED and start <= time.monotonic() < end else 0

    # ── SIP message construction ────────────────────────────────

    def _sdp(self, direction: str) -> str:
        sdp = (
            "v=0\r\n"
            f"o=- {self.id} 1 IN IP4 {LOCAL_IP}\r\n"
            "s=PhoneSimul\r\n"
            f"c=IN IP4 {LOCAL_IP}\r\n"
            "t=0 0\r\n"
            "m=audio 4000 RTP/AVP 0 8 101\r\n"
            "a=rtpmap:0 PCMU/8000\r\n"
            "a=rtpmap:8 PCMA/8000\r\n"
            "a=rtpmap:101 telephone-event/8000\r\n"
            f"a={direction}\r\n"
        )
        ctx = self.context()
        return apply_sdp_attributes(
            sdp, self.sdp_attributes(), lambda s: self.services.injector.resolve(s, ctx)
        )

    def _dialog_headers(self, cseq: int, method: str, to_tag: bool = True) -> list[str]:
        to = f"<{self.remote_uri}>" + (f";tag={self._to_tag}" if to_tag else "")
        return [
            f"Via: SIP/2.0/UDP {LOCAL_IP}:5060;rport;branch=z9hG4bK{_token()}",
            "Max-Forwards: 70",
            f"From: <{self.local_uri}>;tag={self._from_tag}",
            f"To: {to}",
            f"Call-ID: {self._dialog_id}",
            f"CSeq: {cseq} {method}",
        ]

    def _in_dialog_headers(self, method: str, tag: bool = True) -> list[str]:
        """Headers of a message in a dialog the far end started (incoming call)."""
        return [
            f"Via: SIP/2.0/UDP {REMOTE_IP}:5060;branch=z9hG4bK{_token()}",
            f"From: <{self.remote_uri}>;tag={self._to_tag}",
            f"To: <{self.local_uri}>" + (f";tag={self._from_tag}" if tag else ""),
            f"Call-ID: {self._dialog_id}",
            f"CSeq: 1 {method}",
        ]

    def _emit(
        self, direction: str, first_line: str, headers: list[str], body: str = "",
        content_type: bool = True,
    ) -> None:  # fmt: skip
        lines = [first_line, *headers]
        if body and content_type:
            lines.append("Content-Type: application/sdp")
        lines.append(f"Content-Length: {len(body.encode())}")
        text = "\r\n".join(line for line in lines if line) + "\r\n\r\n" + body
        self.services.event_bus.emit(EventType.SIP_MESSAGE_LOG, direction=direction, message=text)

    def _send(self, method: str, extra: list[str] | None = None, body: str = "",
              content_type: bool = True) -> None:  # fmt: skip
        if self.direction == CallDirection.INCOMING:
            headers = [
                f"Via: SIP/2.0/UDP {LOCAL_IP}:5060;rport;branch=z9hG4bK{_token()}",
                f"From: <{self.local_uri}>;tag={self._from_tag}",
                f"To: <{self.remote_uri}>;tag={self._to_tag}",
                f"Call-ID: {self._dialog_id}",
                f"CSeq: {self._next_cseq(method)} {method}",
            ]
        else:
            cseq = self._next_cseq(method)
            headers = self._dialog_headers(cseq, method, to_tag=self._has_to_tag and method != "CANCEL")
        headers += [f"Contact: <{self.local_uri}>", "User-Agent: PhoneSimul (demo)", *(extra or [])]
        self._emit("send", f"{method} {self.remote_uri} SIP/2.0", headers, body, content_type)

    def _next_cseq(self, method: str) -> int:
        if method not in ("ACK", "CANCEL"):
            self._cseq += 1
        return max(self._cseq, 1)

    def _recv_response(self, code: int, reason: str, method: str, body: str = "") -> None:
        self._has_to_tag = self._has_to_tag or code > 100
        headers = self._dialog_headers(self._cseq or 1, method, to_tag=code > 100)
        if 200 <= code < 300 and method == "INVITE":
            headers.append(f"Contact: <sip:{REMOTE_IP}:5060>")
        self._emit("recv", f"SIP/2.0 {code} {reason}", headers, body)

    def _recv_request(self, method: str, body: str = "", extra: list[str] | None = None,
                      reply: bool = True) -> None:  # fmt: skip
        headers = [
            f"Via: SIP/2.0/UDP {REMOTE_IP}:5060;branch=z9hG4bK{_token()}",
            f"From: <{self.remote_uri}>;tag={self._to_tag}",
            f"To: <{self.local_uri}>" + ("" if method == "INVITE" else f";tag={self._from_tag}"),
            f"Call-ID: {self._dialog_id}",
            f"CSeq: 1 {method}",
            *(extra or []),
        ]
        sdp_body = body.startswith("v=0")
        self._emit("recv", f"{method} {self.local_uri} SIP/2.0", headers, body, content_type=sdp_body)
        if reply:
            self._emit("send", "SIP/2.0 200 OK", headers)


def simulate_incoming_call(
    account: BaseAccount, from_uri: str = "sip:5551234@demo.phonesimul",
    headers: list[str] | None = None,
) -> DemoCall:  # fmt: skip
    """Make the demo far end call `account` (any thread). Returns the new call."""
    call = DemoCall(account, CallDirection.INCOMING)

    def start() -> None:
        call.simulate_incoming(from_uri, headers)
        handler = account.services.on_incoming
        if handler is not None:
            handler(call)

    account.services.worker.call(start)
    return call
