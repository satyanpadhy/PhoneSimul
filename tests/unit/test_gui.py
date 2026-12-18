"""GUI smoke tests (pytest-qt, offscreen). Skipped when PySide6 is not installed."""

from __future__ import annotations

import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6")
pytest.importorskip("pytestqt")

from PySide6.QtCore import QSettings  # noqa: E402
from PySide6.QtWidgets import QMessageBox  # noqa: E402

from phonesimul.app import PhoneSimulApp  # noqa: E402
from phonesimul.core.config import AccountConfig  # noqa: E402


@pytest.fixture
def window(qtbot, tmp_path, monkeypatch):
    QSettings.setDefaultFormat(QSettings.Format.IniFormat)
    QSettings.setPath(QSettings.Format.IniFormat, QSettings.Scope.UserScope, str(tmp_path / "qsettings"))
    monkeypatch.setattr(QMessageBox, "warning", staticmethod(lambda *a, **k: None))
    from phonesimul.gui.main_window import MainWindow

    app = PhoneSimulApp(demo=True, load_plugins=False)
    app.initialize(strict=False)
    w = MainWindow(app, config_path=None)
    qtbot.addWidget(w)
    w.show()
    yield w
    app.shutdown()


def test_registration_shown(window, qtbot):
    qtbot.waitUntil(lambda: window.status_reg.text() == "Registered 1/1", timeout=5000)


def test_registration_done_before_window_is_shown(qtbot, tmp_path):
    """Registration can finish before the window subscribes to events (slow Qt start-up on
    macOS CI): the window must still show it."""
    QSettings.setDefaultFormat(QSettings.Format.IniFormat)
    QSettings.setPath(QSettings.Format.IniFormat, QSettings.Scope.UserScope, str(tmp_path / "qsettings"))
    from phonesimul.gui.main_window import MainWindow

    app = PhoneSimulApp(demo=True, load_plugins=False)
    app.initialize(strict=False)
    try:
        account = app.get_account()
        account.register()
        assert account.wait_for_registration(5)
        w = MainWindow(app, config_path=None)
        qtbot.addWidget(w)
        assert w.status_reg.text() == "Registered 1/1"
    finally:
        app.shutdown()


def test_outgoing_call_flow(window, qtbot):
    window.phone.number.setText("2000")
    window.phone._on_call_clicked()
    qtbot.waitUntil(lambda: window._current_call is not None and window._current_call.is_active, timeout=8000)
    # The core marks the call active on its own thread; the GUI only shows the in-call
    # controls once the queued CONFIRMED event is delivered, so wait for that too.
    qtbot.waitUntil(window.phone.controls.isVisible, timeout=5000)
    window.phone.dtmf_pressed.emit("5")
    window.phone._on_call_clicked()  # End
    qtbot.waitUntil(lambda: window._current_call is None, timeout=5000)
    assert window.call_history.topLevelItemCount() == 1
    assert "INVITE" in window.sip_trace.text()


def test_live_voice_quality_shown_during_call(window, qtbot):
    window._quality_timer.setInterval(100)
    window.phone.number.setText("2000")
    window.phone._on_call_clicked()
    qtbot.waitUntil(window.phone.controls.isVisible, timeout=8000)
    qtbot.waitUntil(lambda: window.phone.quality.text().startswith("MOS "), timeout=5000)
    assert "loss 0%" in window.phone.quality.text() and "jitter" in window.phone.quality.text()
    window.phone._on_call_clicked()  # End
    qtbot.waitUntil(lambda: window._current_call is None, timeout=5000)
    assert window.phone.quality.text() == ""
    assert not window._quality_timer.isActive()


def test_incoming_answer_and_waiting_call_rejected(window, qtbot):
    window._simulate_incoming()
    qtbot.waitUntil(lambda: window.phone.incoming.isVisible(), timeout=3000)
    window.phone.answer_requested.emit()
    qtbot.waitUntil(lambda: window._current_call is not None and window._current_call.is_active, timeout=3000)
    from phonesimul.core.demo import simulate_incoming_call

    second = simulate_incoming_call(window.app.get_account(), "sip:999@x")
    qtbot.waitUntil(lambda: second.is_ended, timeout=3000)
    assert second.last_status_code == 486
    window.phone.hangup_requested.emit()
    qtbot.waitUntil(lambda: window._current_call is None, timeout=3000)


def test_errors_become_messages(window, qtbot):
    window.phone.number.setText("bad uri")
    window.phone._on_call_clicked()
    assert "invalid destination" in window.phone.status.text()


def test_trace_filter(window, qtbot):
    window.sip_trace.append_message("send", "INVITE sip:a SIP/2.0\r\nCall-ID: one")
    window.sip_trace.append_message("recv", "SIP/2.0 200 OK\r\nCall-ID: two")
    window.sip_trace.filter.setText("/Call-ID: tw.$/")
    assert "200 OK" in window.sip_trace.view.toPlainText()
    assert "INVITE" not in window.sip_trace.view.toPlainText()


def test_account_dialog_builds_config(qtbot):
    from phonesimul.gui.account_dialog import AccountDialog

    dialog = AccountDialog(account=AccountConfig(sip_uri="sip:1@pbx", display_name="Old"))
    qtbot.addWidget(dialog)
    dialog.display_name.setText("New")
    dialog.store.setCurrentIndex(1)
    cfg = dialog.get_account_config()
    assert cfg.display_name == "New" and cfg.sip_uri == "sip:1@pbx" and cfg.registrar == "sip:pbx"
