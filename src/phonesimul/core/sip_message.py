"""Lightweight SIP message parsing and per-call message capture.

Used by scenario assertions ("the 200 OK must contain X-Route: ...") and the GUI trace.
Parsing is deliberately tolerant: a trace line that is not a well-formed SIP message is
kept as text and simply never matches an assertion.
"""

from __future__ import annotations

import re
import threading
import time
from collections import OrderedDict, deque
from dataclasses import dataclass, field

# Compact header forms (RFC 3261 section 7.3.3) mapped to full names, lower case
_COMPACT = {
    "i": "call-id", "m": "contact", "e": "content-encoding", "l": "content-length",
    "c": "content-type", "f": "from", "s": "subject", "k": "supported", "t": "to", "v": "via",
}  # fmt: skip
_CALL_ID_RE = re.compile(r"^(?:Call-ID|i)[ \t]*:[ \t]*(\S+)", re.IGNORECASE | re.MULTILINE)


@dataclass
class SipMessage:
    """A parsed SIP request or response."""

    direction: str  # "send" | "recv"
    raw: str
    timestamp: float = field(default_factory=time.time)
    method: str = ""  # request method, or the CSeq method for responses
    status_code: int = 0  # 0 for requests
    reason: str = ""
    request_uri: str = ""
    headers: list[tuple[str, str]] = field(default_factory=list)
    body: str = ""

    @property
    def is_request(self) -> bool:
        return self.status_code == 0

    @property
    def call_id(self) -> str:
        return self.header("Call-ID") or ""

    def header(self, name: str) -> str | None:
        """First value of a header (case-insensitive, compact forms understood)."""
        values = self.header_values(name)
        return values[0] if values else None

    def header_values(self, name: str) -> list[str]:
        wanted = _COMPACT.get(name.lower(), name.lower())
        return [v for n, v in self.headers if _COMPACT.get(n.lower(), n.lower()) == wanted]

    @property
    def summary(self) -> str:
        if self.is_request:
            return f"{self.method} {self.request_uri}"
        return f"{self.status_code} {self.reason} ({self.method})"

    def matches(self, direction: str = "any", method: str | None = None, status: int | None = None) -> bool:
        """Filter used by assertions. `method` matches requests and responses (via CSeq)."""
        if direction != "any" and self.direction != direction:
            return False
        if method and self.method.upper() != method.upper():
            return False
        return status is None or self.status_code == status


def parse_sip_message(raw: str, direction: str = "recv") -> SipMessage:
    """Parse SIP message text. Never raises."""
    msg = SipMessage(direction=direction, raw=raw)
    text = raw.replace("\r\n", "\n")
    head, _, body = text.partition("\n\n")
    msg.body = body
    lines = head.split("\n")
    if not lines:
        return msg
    first = lines[0].strip()
    if first.startswith("SIP/2.0 "):
        parts = first.split(" ", 2)
        if len(parts) >= 2 and parts[1].isdigit():
            msg.status_code = int(parts[1])
            msg.reason = parts[2] if len(parts) > 2 else ""
    else:
        parts = first.split(" ")
        if len(parts) >= 2:
            msg.method = parts[0].upper()
            msg.request_uri = parts[1]
    current: list[str] | None = None
    for line in lines[1:]:
        if line[:1] in (" ", "\t") and current is not None:  # folded header continuation
            current[1] += " " + line.strip()
            continue
        name, sep, value = line.partition(":")
        if not sep:
            continue
        current = [name.strip(), value.strip()]
        msg.headers.append(current)  # type: ignore[arg-type]
    msg.headers = [(n, v) for n, v in msg.headers]
    if msg.status_code:
        cseq = msg.header("CSeq") or ""
        msg.method = cseq.split()[-1].upper() if cseq.split() else ""
    return msg


def extract_call_id(raw: str) -> str:
    m = _CALL_ID_RE.search(raw)
    return m.group(1) if m else ""


class MessageCapture:
    """Routes SIP messages to the call they belong to, by Call-ID.

    A call only learns its Call-ID after the INVITE has been sent, so messages for unknown
    Call-IDs are parked in a bounded buffer and claimed when the call registers.
    """

    def __init__(self, per_call_limit: int = 500, orphan_limit: int = 200) -> None:
        self._lock = threading.Lock()
        self._by_call_id: dict[str, deque[SipMessage]] = {}
        self._orphans: OrderedDict[str, list[SipMessage]] = OrderedDict()
        self._per_call_limit = per_call_limit
        self._orphan_limit = orphan_limit

    def feed(self, direction: str, raw: str) -> SipMessage | None:
        call_id = extract_call_id(raw)
        if not call_id:
            return None
        msg = parse_sip_message(raw, direction)
        with self._lock:
            bucket = self._by_call_id.get(call_id)
            if bucket is not None:
                bucket.append(msg)
                return msg
            orphans = self._orphans.setdefault(call_id, [])
            orphans.append(msg)
            self._orphans.move_to_end(call_id)
            while len(self._orphans) > self._orphan_limit:
                self._orphans.popitem(last=False)
        return msg

    def track(self, call_id: str) -> deque[SipMessage]:
        """Start collecting messages for call_id; returns the live message list."""
        with self._lock:
            bucket = self._by_call_id.get(call_id)
            if bucket is None:
                bucket = deque(self._orphans.pop(call_id, []), maxlen=self._per_call_limit)
                self._by_call_id[call_id] = bucket
            return bucket

    def forget(self, call_id: str) -> None:
        with self._lock:
            self._by_call_id.pop(call_id, None)
            self._orphans.pop(call_id, None)
