"""Unit tests for SIP packet extraction from PJSIP log entries."""

from phonesimul.core.engine import parse_sip_log

TX_ENTRY = (
    "23:01:02.345 pjsua_core.c  .TX 512 bytes Request msg INVITE/cseq=1 (tdta0x1) "
    "to UDP 10.0.0.1:5060:\n"
    "INVITE sip:1000@pbx SIP/2.0\r\n"
    "X-Test: 1\r\n"
    "\n--end msg--"
)

RX_ENTRY = (
    "23:01:02.400 pjsua_core.c  .RX 300 bytes Response msg 180/INVITE/cseq=1 (rdata0x2) "
    "from UDP 10.0.0.1:5060:\n"
    "SIP/2.0 180 Ringing\n"
    "--end msg--"
)


class TestParseSipLog:
    def test_tx_is_send(self):
        assert parse_sip_log(TX_ENTRY) == ("send", "INVITE sip:1000@pbx SIP/2.0\r\nX-Test: 1")

    def test_rx_is_recv(self):
        assert parse_sip_log(RX_ENTRY) == ("recv", "SIP/2.0 180 Ringing")

    def test_ordinary_log_line_is_ignored(self):
        assert parse_sip_log("23:01:02.345 pjsua_acc.c  Registration sent") is None
