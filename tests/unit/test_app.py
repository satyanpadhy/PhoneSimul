"""Application facade: lifecycle, accounts, target normalisation, offline mode."""

from __future__ import annotations

import pytest

from phonesimul.app import PhoneSimulApp
from phonesimul.core.config import AccountConfig, AppConfig
from phonesimul.core.engine import PJSIP_AVAILABLE
from phonesimul.core.errors import CallError, ConfigError, EngineUnavailableError


def acc(user: str, **kw) -> AccountConfig:
    return AccountConfig(sip_uri=f"sip:{user}@pbx.example.com", **kw)


@pytest.mark.skipif(PJSIP_AVAILABLE, reason="checks behaviour without PJSIP")
class TestWithoutPjsip:
    def test_strict_initialize_raises(self):
        app = PhoneSimulApp(AppConfig(accounts=[acc("1001")]))
        with pytest.raises(EngineUnavailableError, match="--demo"):
            app.initialize()
        assert not app.worker.is_running

    def test_offline_mode_keeps_config(self):
        app = PhoneSimulApp(AppConfig(accounts=[acc("1001")]))
        app.initialize(strict=False)
        try:
            assert app.offline_reason and not app.online and app.accounts == []
            app.add_account(acc("1002"))
            assert [a.id for a in app.config.accounts] == ["1001", "1002"]
            with pytest.raises(EngineUnavailableError):
                app.make_call("1000")
        finally:
            app.shutdown()


def test_context_manager_and_idempotent_shutdown():
    with PhoneSimulApp(demo=True, load_plugins=False) as app:
        assert app.online
    app.shutdown()  # second time is a no-op
    assert not app.worker.is_running


def test_demo_default_account_added():
    with PhoneSimulApp(demo=True, load_plugins=False) as app:
        assert app.get_account().id == "demo"


class TestAccounts:
    def test_add_update_remove(self, demo_app):
        demo_app.add_account(acc("2001"))
        assert demo_app.get_account("2001").sip_uri == "sip:2001@pbx.example.com"
        with pytest.raises(ConfigError, match="already exists"):
            demo_app.add_account(acc("2001"))
        demo_app.update_account("2001", acc("2001", display_name="Renamed"))
        assert demo_app.config.get_account("2001").display_name == "Renamed"
        assert [a.id for a in demo_app.accounts] == ["demo", "2001"]
        demo_app.remove_account("2001")
        assert demo_app.get_account("2001") is None and demo_app.config.get_account("2001") is None
        with pytest.raises(ConfigError):
            demo_app.remove_account("nope")

    def test_unknown_account_call(self, demo_app):
        with pytest.raises(CallError, match="no account"):
            demo_app.make_call("1000", account="nobody")


class TestTargets:
    @pytest.mark.parametrize(
        "given,expected",
        [
            ("1000", "sip:1000@demo.phonesimul"),
            (" <sip:1000@pbx> ", "sip:1000@pbx"),
            ("1000@other.example.com", "sip:1000@other.example.com"),
            ("sips:alice@pbx:5061", "sips:alice@pbx:5061"),
            ("tel:+15551234", "tel:+15551234"),
        ],
    )
    def test_normalize(self, demo_app, given, expected):
        assert demo_app.normalize_target(given, demo_app.get_account()) == expected

    @pytest.mark.parametrize("bad", ["", "  ", "10 00", "sip:a b@c"])
    def test_invalid(self, demo_app, bad):
        with pytest.raises(CallError):
            demo_app.normalize_target(bad, demo_app.get_account())

    def test_transport_param_added_for_tcp(self):
        from phonesimul.core.account import with_lr, with_transport_param

        assert with_transport_param("sip:1@pbx", "tcp") == "sip:1@pbx;transport=tcp"
        assert with_transport_param("sip:1@pbx;transport=udp", "tcp") == "sip:1@pbx;transport=udp"
        assert with_transport_param("sips:1@pbx", "tls") == "sips:1@pbx"
        assert with_transport_param("sip:1@pbx", "udp") == "sip:1@pbx"
        assert with_lr("sip:sbc") == "sip:sbc;lr" and with_lr("sip:sbc;lr") == "sip:sbc;lr"
