"""SIP message parsing and per-call capture."""

from __future__ import annotations

from phonesimul.core.sip_message import MessageCapture, extract_call_id, parse_sip_message

INVITE = (
    "INVITE sip:1000@pbx SIP/2.0\r\n"
    "Via: SIP/2.0/UDP 10.0.0.1:5060;branch=z9hG4bK1\r\n"
    "i: abc@10.0.0.1\r\n"
    "CSeq: 1 INVITE\r\n"
    "X-Long: part one\r\n"
    "  part two\r\n"
    "X-Multi: a\r\n"
    "X-Multi: b\r\n"
    "Content-Length: 3\r\n\r\nv=0"
)
OK = "SIP/2.0 200 OK\r\nCall-ID: abc@10.0.0.1\r\nCSeq: 1 INVITE\r\nX-Route: east\r\n\r\n"


def test_request():
    m = parse_sip_message(INVITE, "send")
    assert m.is_request and m.method == "INVITE" and m.request_uri == "sip:1000@pbx"
    assert m.call_id == "abc@10.0.0.1"  # compact form
    assert m.header("x-long") == "part one part two"  # folded
    assert m.header_values("X-Multi") == ["a", "b"]
    assert m.body == "v=0"
    assert m.summary == "INVITE sip:1000@pbx"


def test_response_method_from_cseq():
    m = parse_sip_message(OK, "recv")
    assert (m.status_code, m.reason, m.method) == (200, "OK", "INVITE")
    assert m.matches("recv", "INVITE", 200) and not m.matches("send") and not m.matches(status=180)


def test_garbage_never_raises():
    for text in ("", "\r\n", "garbage", "SIP/2.0 abc", ":::"):
        parse_sip_message(text)


def test_extract_call_id():
    assert extract_call_id(OK) == "abc@10.0.0.1"
    assert extract_call_id("no call id here") == ""


def test_capture_claims_orphans():
    cap = MessageCapture()
    cap.feed("send", INVITE)  # before the call knows its Call-ID
    msgs = cap.track("abc@10.0.0.1")
    cap.feed("recv", OK)
    assert [m.summary for m in msgs] == ["INVITE sip:1000@pbx", "200 OK (INVITE)"]
    cap.forget("abc@10.0.0.1")
    cap.feed("recv", OK)
    assert len(msgs) == 2


def test_capture_bounded():
    cap = MessageCapture(per_call_limit=5, orphan_limit=3)
    for i in range(10):
        cap.feed("recv", f"SIP/2.0 200 OK\r\nCall-ID: c{i}\r\n\r\n")
    assert len(cap._orphans) == 3
    msgs = cap.track("x")
    for _ in range(10):
        cap.feed("recv", "SIP/2.0 200 OK\r\nCall-ID: x\r\n\r\n")
    assert len(msgs) == 5
