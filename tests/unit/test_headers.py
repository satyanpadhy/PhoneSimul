"""Header injection, templating, layering, SDP attributes."""

from __future__ import annotations

import re
import threading
import uuid

import pytest

from phonesimul.core.config import HeaderRule, SdpAttribute
from phonesimul.core.errors import HeaderError
from phonesimul.core.headers import (
    RUN_ID,
    HeaderInjector,
    apply_sdp_attributes,
    parse_header_line,
    to_rules,
    validate_header,
)


@pytest.fixture
def inj():
    return HeaderInjector()


class TestVariables:
    def test_timestamp(self, inj):
        assert inj.resolve("${TIMESTAMP}").isdigit()
        assert len(inj.resolve("${TIMESTAMP_MS}")) >= 13

    def test_uuid(self, inj):
        uuid.UUID(inj.resolve("${RANDOM_UUID}"))
        assert inj.resolve("${RANDOM_UUID}") != inj.resolve("${RANDOM_UUID}")

    def test_random_num_six_digits(self, inj):
        assert re.fullmatch(r"\d{6}", inj.resolve("${RANDOM_NUM}"))

    def test_run_id_constant(self, inj):
        assert inj.resolve("${RUN_ID}") == inj.resolve("${RUN_ID}") == RUN_ID

    def test_numbers_are_user_parts(self, inj):
        ctx = {"caller": "sip:1001@pbx", "callee": "sip:2000@pbx;transport=tcp"}
        assert inj.resolve("${CALLER_NUMBER}->${CALLEE_NUMBER}", ctx) == "1001->2000"
        assert inj.resolve("${CALLEE_URI}", ctx) == "sip:2000@pbx;transport=tcp"

    def test_seq_increments_threadsafe(self, inj):
        out: list[int] = []
        lock = threading.Lock()

        def work():
            for _ in range(200):
                v = int(inj.resolve("${SEQ}"))
                with lock:
                    out.append(v)

        threads = [threading.Thread(target=work) for _ in range(5)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        assert sorted(out) == list(range(1, 1001))

    def test_context_case_insensitive(self, inj):
        assert inj.resolve("${tenant}/${TENANT}", {"tenant": "t1"}) == "t1/t1"

    def test_fallback(self, inj):
        assert inj.resolve("${MISSING:-def}") == "def"
        assert inj.resolve("${EMPTY:-def}", {"EMPTY": ""}) == "def"
        assert inj.resolve("${X:-def}", {"X": "set"}) == "set"

    def test_env(self, inj, monkeypatch):
        monkeypatch.setenv("PS_HDR", "fromenv")
        assert inj.resolve("${ENV:PS_HDR}|${ENV:PS_UNSET_VAR}") == "fromenv|"

    def test_escape(self, inj):
        assert inj.resolve("$${TIMESTAMP}") == "${TIMESTAMP}"

    def test_unknown_left_in_place(self, inj):
        assert inj.resolve("a ${NOPE} b") == "a ${NOPE} b"

    def test_no_dollar_fast_path(self, inj):
        assert inj.resolve("plain") == "plain"
        assert inj.resolve("") == ""

    def test_custom_variable_overrides(self, inj):
        inj.register_variable("TIMESTAMP", lambda ctx: "fixed")
        assert inj.resolve("${TIMESTAMP}") == "fixed"
        inj.unregister_variable("TIMESTAMP")
        assert inj.resolve("${TIMESTAMP}").isdigit()

    def test_variable_names(self, inj):
        inj.register_variable("MINE", lambda ctx: "x")
        names = inj.variable_names()
        assert {"SEQ", "RUN_ID", "MINE", "CALLEE_NUMBER"} <= set(names)


class TestValidation:
    def test_parse_line(self):
        assert parse_header_line("X-Test:  a: b ") == ("X-Test", "a: b")

    @pytest.mark.parametrize("line", ["NoColon", ": value", "Bad Name: v"])
    def test_bad_lines(self, line):
        with pytest.raises(HeaderError):
            parse_header_line(line)

    def test_reserved(self):
        with pytest.raises(HeaderError, match="SIP stack"):
            validate_header("Call-ID", "x")

    def test_injection(self):
        with pytest.raises(HeaderError):
            validate_header("X-A", "ok\r\nBYE sip:x SIP/2.0")

    def test_too_long(self):
        with pytest.raises(HeaderError, match="longer"):
            validate_header("X-A", "a" * 5000)


class TestLayering:
    def test_method_filter(self, inj):
        inj.add_rule(HeaderRule(name="X-All", value="1"))
        inj.add_rule(HeaderRule(name="X-Reg", value="2", methods=["REGISTER"]))
        assert [n for n, _ in inj.headers_for("INVITE")] == ["X-All"]
        assert [n for n, _ in inj.headers_for("REGISTER")] == ["X-All", "X-Reg"]

    def test_later_layer_overrides_case_insensitive(self, inj):
        inj.add_global_header("X-Tenant", "global")
        inj.add_global_header("X-Keep", "k")
        account = [HeaderRule(name="x-tenant", value="account")]
        call = to_rules(["X-Call: c"], ["INVITE"])
        assert inj.headers_for("INVITE", [account, call]) == [
            ("X-Keep", "k"),
            ("x-tenant", "account"),
            ("X-Call", "c"),
        ]

    def test_same_name_repeats_within_layer(self, inj):
        inj.add_global_header("Diversion", "<sip:a@x>")
        inj.add_global_header("Diversion", "<sip:b@x>")
        assert len(inj.headers_for("INVITE")) == 2

    def test_per_call_strings_default_to_invite(self, inj):
        assert inj.resolve_headers(["X-A: 1"], method="BYE") == []
        assert inj.resolve_headers(["X-A: 1"]) == [("X-A", "1")]

    def test_variable_expanding_to_crlf_is_dropped(self, inj):
        inj.register_variable("EVIL", lambda ctx: "x\r\nVia: y")
        inj.add_global_header("X-E", "${EVIL}")
        assert inj.headers_for("INVITE") == []

    def test_context_used(self, inj):
        inj.add_global_header("X-To", "${CALLEE_NUMBER}")
        assert inj.headers_for("INVITE", context={"callee": "sip:42@h"}) == [("X-To", "42")]


class TestSdp:
    SDP = "v=0\r\no=- 1 1 IN IP4 1.2.3.4\r\ns=-\r\nt=0 0\r\nm=audio 4000 RTP/AVP 0\r\na=sendrecv\r\n"

    def test_session_and_audio(self):
        out = apply_sdp_attributes(self.SDP, [SdpAttribute(name="x-session", value="1"),
                                              SdpAttribute(name="x-media", level="audio")])  # fmt: skip
        lines = out.split("\r\n")
        assert lines.index("a=x-session:1") < lines.index("m=audio 4000 RTP/AVP 0")
        assert lines.index("a=x-media") > lines.index("a=sendrecv")
        assert out.endswith("\r\n")

    def test_lf_preserved_and_no_media(self):
        out = apply_sdp_attributes(
            "v=0\ns=-\n", [SdpAttribute(name="x", value="${V}")], lambda s: s.replace("${V}", "9")
        )
        assert out == "v=0\ns=-\na=x:9\n"

    def test_noop(self):
        assert apply_sdp_attributes(self.SDP, []) == self.SDP

    def test_attribute_validation(self):
        assert SdpAttribute(name="a=foo").name == "foo"
        with pytest.raises(ValueError):
            SdpAttribute(name="bad name")
