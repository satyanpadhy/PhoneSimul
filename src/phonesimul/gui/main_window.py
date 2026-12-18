"""Main window - the phone on the left, headers / trace / history / audio on the right.

All core events arrive on the SIP worker thread and are relayed to the Qt main thread
through a queued signal; no widget is ever touched from another thread. Every core call
is wrapped so a SIP error becomes a status message, never a crash.
"""

from __future__ import annotations

import logging
import sys
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any

from PySide6.QtCore import QObject, QTimer, QUrl, Signal
from PySide6.QtGui import QAction, QDesktopServices, QKeySequence
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QMessageBox,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from phonesimul import __version__
from phonesimul.app import PhoneSimulApp
from phonesimul.core.call_base import BaseCall, CallDirection
from phonesimul.core.config import (
    USER_CONFIG,
    AppConfig,
    keyring_set,
    load_config_or_default,
    save_config,
)
from phonesimul.core.errors import ConfigError, PhoneSimulError
from phonesimul.core.events import EventType
from phonesimul.core.logging_setup import configure_logging
from phonesimul.gui.account_dialog import AccountDialog
from phonesimul.gui.audio_settings import AudioSettings
from phonesimul.gui.call_history import CallHistory, CallRecord
from phonesimul.gui.header_editor import HeaderEditor
from phonesimul.gui.phone import PhoneView
from phonesimul.gui.sip_trace import SipTraceViewer
from phonesimul.gui.style import load_stylesheet, set_style_state

logger = logging.getLogger(__name__)

_QUALITY_POLL_MS = 3000

# docs/ next to the package in a source checkout or an unpacked release
DOCS_DIR = Path(__file__).resolve().parents[3] / "docs"


class _Relay(QObject):
    """Carries EventBus events from the SIP worker thread to the Qt main thread."""

    event = Signal(object, object)  # (EventType, kwargs)


class MainWindow(QMainWindow):
    def __init__(self, app_controller: PhoneSimulApp, config_path: Path | None = USER_CONFIG) -> None:
        super().__init__()
        self.app = app_controller
        self._config_path = config_path
        self._current_call: BaseCall | None = None
        self._quality_timer = QTimer(self, interval=_QUALITY_POLL_MS, timeout=self._poll_quality)
        self._registration: dict[str, tuple[bool, str]] = {}  # account id -> (ok, "code reason")

        self.setWindowTitle("PhoneSimul — Demo" if self.app.demo else "PhoneSimul")
        self.setMinimumSize(900, 650)
        self.resize(1040, 680)
        self.setStyleSheet(load_stylesheet())

        self._build()
        self._build_menus()
        self._connect()
        self._seed_registration()

        if self.app.offline_reason:
            self.phone.set_idle_text("SIP engine unavailable")
            self.status_backend.setText("offline")
            QMessageBox.warning(self, "SIP engine unavailable", self.app.offline_reason)

    # ── Layout ──────────────────────────────────────────────────

    def _build(self) -> None:
        central = QWidget()
        root = QHBoxLayout(central)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        self.setCentralWidget(central)

        side = QWidget(objectName="side")
        side.setFixedWidth(320)
        side_layout = QVBoxLayout(side)
        side_layout.setContentsMargins(16, 16, 16, 0)
        side_layout.setSpacing(0)

        account_row = QHBoxLayout()
        account_row.setSpacing(10)
        self.reg_dot = QLabel(objectName="dot")
        self.reg_dot.setFixedSize(8, 8)
        account_row.addWidget(self.reg_dot)
        self.account_combo = QComboBox(objectName="account")
        self.account_combo.setAccessibleName("Account")
        account_row.addWidget(self.account_combo, 1)
        side_layout.addLayout(account_row)

        self.phone = PhoneView()
        side_layout.addWidget(self.phone, 1)
        root.addWidget(side)

        self.tabs = QTabWidget(documentMode=True)
        self.tabs.tabBar().setDrawBase(False)
        self.header_editor = HeaderEditor()
        self.sip_trace = SipTraceViewer()
        self.call_history = CallHistory()
        self.audio_settings = AudioSettings(self.app.media_manager)
        self.tabs.addTab(self.header_editor, "Headers")
        self.tabs.addTab(self.sip_trace, "Trace")
        self.tabs.addTab(self.call_history, "History")
        self.tabs.addTab(self.audio_settings, "Audio")
        root.addWidget(self.tabs, 1)

        self.status_reg = QLabel()
        self.status_calls = QLabel()
        self.status_backend = QLabel("demo" if self.app.demo else "pjsip")
        self.statusBar().addWidget(self.status_reg, 1)
        self.statusBar().addPermanentWidget(self.status_calls)
        self.statusBar().addPermanentWidget(self.status_backend)
        self._refresh_accounts()
        self._update_status()

    def _build_menus(self) -> None:
        bar = self.menuBar()

        def action(menu: Any, text: str, slot: Callable[[], Any], shortcut: str | None = None) -> QAction:
            act = QAction(text, self)
            act.triggered.connect(slot)
            if shortcut:
                act.setShortcut(QKeySequence(shortcut))
            menu.addAction(act)
            return act

        file_menu = bar.addMenu("&File")
        action(file_menu, "Open Config…", self._open_config, "Ctrl+O")
        action(file_menu, "Save SIP Trace…", self.sip_trace.save_dialog, "Ctrl+S")
        file_menu.addSeparator()
        action(file_menu, "Quit", self.close, "Ctrl+Q")

        acc_menu = bar.addMenu("&Accounts")
        action(acc_menu, "Add Account…", self._add_account, "Ctrl+N")
        action(acc_menu, "Edit Account…", self._edit_account)
        action(acc_menu, "Remove Account", self._remove_account)
        acc_menu.addSeparator()
        action(acc_menu, "Register Now", lambda: self._guard(lambda: self._selected_account().register()))
        action(acc_menu, "Unregister", lambda: self._guard(lambda: self._selected_account().unregister()))

        call_menu = bar.addMenu("&Call")
        action(call_menu, "Hang Up All", lambda: self._guard(lambda: self.app.hangup_all(timeout=2)))
        if self.app.demo:
            call_menu.addSeparator()
            action(call_menu, "Simulate Incoming Call", self._simulate_incoming, "Ctrl+I")

        help_menu = bar.addMenu("&Help")
        action(help_menu, "Documentation", self._open_docs, "F1")
        action(help_menu, "About PhoneSimul", self._about)

    def _connect(self) -> None:
        self._handlers = {
            EventType.REGISTRATION_STATE: self._on_registration,
            EventType.CALL_STATE: self._on_call_state,
            EventType.INCOMING_CALL: self._on_incoming,
            EventType.SIP_MESSAGE_LOG: self._on_sip_message,
            EventType.ERROR: self._on_error,
        }
        self._relay = _Relay()
        # Connecting to a bound QObject method makes Qt queue cross-thread emits onto this thread
        self._relay.event.connect(self._dispatch)
        for event_type in self._handlers:
            self.app.event_bus.subscribe(event_type, lambda t=event_type, **kw: self._relay.event.emit(t, kw))

        self.account_combo.activated.connect(self._on_account_activated)
        p = self.phone
        p.call_requested.connect(self._on_make_call)
        p.hangup_requested.connect(self._on_hangup)
        p.answer_requested.connect(
            lambda: self._guard(lambda: self._current_call and self._current_call.answer())
        )
        p.reject_requested.connect(
            lambda: self._guard(lambda: self._current_call and self._current_call.reject(486))
        )
        p.dtmf_pressed.connect(lambda d: self._with_call(lambda c: c.send_dtmf(d)))
        p.hold_toggled.connect(lambda on: self._with_call(lambda c: c.hold() if on else c.unhold()))
        p.mute_toggled.connect(lambda on: self._with_call(lambda c: c.set_mute(on)))
        p.transfer_requested.connect(lambda uri: self._with_call(lambda c: c.transfer(self._dial_uri(uri))))
        p.play_requested.connect(lambda path: self._with_call(lambda c: c.play_file(path)))
        p.record_toggled.connect(self._on_record)
        self.call_history.number_selected.connect(self.phone.set_number)
        self.call_history.redial_requested.connect(self._on_redial)
        self.audio_settings.devices_changed.connect(self.app.media_manager.set_audio_devices)

    def _dispatch(self, event_type: EventType, data: dict[str, Any]) -> None:
        try:
            self._handlers[event_type](data)
        except Exception:
            logger.exception("GUI handler for %s failed", event_type.name)

    # ── Error handling ──────────────────────────────────────────

    def _guard(self, fn: Callable[[], Any]) -> Any:
        """Run a core action; show errors instead of raising into Qt."""
        try:
            return fn()
        except PhoneSimulError as exc:
            self.phone.show_message(str(exc), 8000)
            self.statusBar().showMessage(str(exc), 8000)
        except Exception as exc:  # never let a bug take the window down
            logger.exception("Action failed")
            self.phone.show_message(f"Error: {exc}", 8000)
        return None

    # ── Accounts ────────────────────────────────────────────────

    def _refresh_accounts(self, select: int | None = None) -> None:
        self.account_combo.clear()
        for acc in self.app.config.accounts:
            self.account_combo.addItem(acc.display_name or acc.sip_uri)
        if self.app.config.accounts:
            self.account_combo.insertSeparator(self.account_combo.count())
        self.account_combo.addItem("Add Account…")
        self.account_combo.setCurrentIndex(select if select is not None else 0)
        self._update_dot()

    def _on_account_activated(self, index: int) -> None:
        if index == self.account_combo.count() - 1:
            self._add_account()
        self._update_dot()

    def _account_index(self) -> int:
        index = self.account_combo.currentIndex()
        return index if 0 <= index < len(self.app.config.accounts) else 0

    def _selected_account(self) -> Any:
        if not self.app.config.accounts:
            raise ConfigError("no account configured")
        account = self.app.get_account(self.app.config.accounts[self._account_index()].id)
        if account is None:
            raise ConfigError("the SIP engine is offline")
        return account

    def _save(self) -> None:
        if not self._config_path:  # demo mode: nothing is persisted
            return
        try:
            save_config(self.app.config, self._config_path)
        except OSError as exc:
            logger.exception("Could not save config to %s", self._config_path)
            QMessageBox.warning(self, "Config not saved", f"{self._config_path}: {exc}")

    def _store_password(self, dialog: AccountDialog) -> bool:
        cfg = dialog.get_account_config()
        if cfg.password_keyring and dialog.new_password:
            try:
                keyring_set(cfg, dialog.new_password)
            except Exception as exc:
                QMessageBox.warning(self, "Keyring", f"Could not store the password: {exc}")
                return False
        return True

    def _add_account(self) -> None:
        dialog = AccountDialog(self)
        if dialog.exec() != AccountDialog.DialogCode.Accepted or not self._store_password(dialog):
            self._refresh_accounts(select=self._account_index())
            return
        if self._guard(lambda: self.app.add_account(dialog.get_account_config()) or True):
            self._save()
        self._refresh_accounts(select=len(self.app.config.accounts) - 1)

    def _edit_account(self) -> None:
        if not self.app.config.accounts:
            return self._add_account()
        index = self._account_index()
        current = self.app.config.accounts[index]
        dialog = AccountDialog(self, current)
        if dialog.exec() != AccountDialog.DialogCode.Accepted or not self._store_password(dialog):
            return None
        if self._guard(lambda: self.app.update_account(current.id, dialog.get_account_config()) or True):
            self._registration.pop(current.id, None)
            self._save()
        self._refresh_accounts(select=index)
        return None

    def _remove_account(self) -> None:
        if not self.app.config.accounts:
            return
        current = self.app.config.accounts[self._account_index()]
        answer = QMessageBox.question(
            self, "Remove account", f"Remove {current.display_name or current.sip_uri}?"
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        if self._guard(lambda: self.app.remove_account(current.id) or True):
            self._registration.pop(current.id, None)
            self._save()
        self._refresh_accounts()
        self._update_status()

    def _open_config(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Open config", str(Path.home()), "YAML (*.yaml *.yml)")
        if not path:
            return
        QMessageBox.information(self, "Open config",
                                f"Restart PhoneSimul with:\n\nphonesimul --config \"{path}\"")  # fmt: skip

    def _update_dot(self) -> None:
        accounts = self.app.config.accounts
        state = ""
        if accounts:
            acc_id = accounts[self._account_index()].id
            if acc_id in self._registration:
                ok, status = self._registration[acc_id]
                state = "ok" if ok else "fail"
                self.reg_dot.setToolTip(status)
        set_style_state(self.reg_dot, state)

    def _update_status(self) -> None:
        if self._registration:
            ok = sum(1 for good, _ in self._registration.values() if good)
            self.status_reg.setText(f"Registered {ok}/{len(self._registration)}")
        else:
            self.status_reg.setText("No registrations" if self.app.config.accounts else "No accounts")
        self.status_calls.setText(f"Calls: {len(self.app.active_calls)}")

    # ── Events ──────────────────────────────────────────────────

    def _seed_registration(self) -> None:
        """Show registrations that completed before this window subscribed to events.

        Accounts start registering in app.initialize(); on a slow machine (first Qt start-up,
        macOS CI) the result arrives before the window exists, and the status bar stayed at
        "No registrations".
        """
        for account in self.app.accounts:
            if account.reg_code and account.id not in self._registration:
                status = f"{account.reg_code} {account.reg_reason}".strip()
                self._registration[account.id] = (account.is_registered, status)
        self._update_dot()
        self._update_status()

    def _on_registration(self, data: dict) -> None:
        ok = data.get("is_registered", False)
        status = f"{data.get('code', '')} {data.get('reason', '')}".strip()
        self._registration[data.get("account_id", data.get("account_uri", ""))] = (ok, status)
        self._update_dot()
        self._update_status()
        if not ok and data.get("expires", 1):
            self.phone.show_message(f"Registration: {status}")

    def _on_incoming(self, data: dict) -> None:
        call: BaseCall | None = data.get("call")
        if call is None:
            return
        if self._current_call is not None and not self._current_call.is_ended:
            # One call at a time in the GUI: callers get busy (call waiting not supported)
            self._guard(lambda: call.reject(486))
            self._add_history(call, "missed", "Busy (in another call)")
            return
        self._current_call = call
        self.phone.show_incoming(call.remote_uri)
        self.raise_()
        self.activateWindow()
        QApplication.beep()

    def _poll_quality(self) -> None:
        """Refresh the live voice-quality line (a quick read of PJSIP's RTCP counters)."""
        call = self._current_call
        if call is None or not call.is_active or call.metrics.t_answered is None:
            self.phone.set_quality(None)
            return
        try:
            self.phone.set_quality(call.sample_quality())
        except PhoneSimulError:
            pass

    def _on_call_state(self, data: dict) -> None:
        call: BaseCall | None = data.get("call")
        if call is not None and call is not self._current_call:
            self._update_status()
            return
        state_text = data.get("state_text", "")
        reason = data.get("last_reason", "")
        self.phone.set_call_state(state_text, reason)
        if state_text == "CONFIRMED":
            self._quality_timer.start()
        elif state_text == "DISCONNECTED":
            self._quality_timer.stop()
        if state_text == "DISCONNECTED":
            if call is not None:
                answered = call.metrics.t_answered is not None
                direction = (
                    call.direction.value if answered or call.direction == CallDirection.OUTGOING else "missed"
                )
                self._add_history(call, direction, reason)
            self._current_call = None
        self._update_status()

    def _add_history(self, call: BaseCall, direction: str, status: str) -> None:
        self.call_history.add_record(
            CallRecord(
                remote_uri=call.remote_uri,
                direction=direction,  # type: ignore[arg-type]
                timestamp=datetime.now().isoformat(),
                duration_seconds=int(call.duration),
                status=status,
            )
        )

    def _on_sip_message(self, data: dict) -> None:
        self.sip_trace.append_message(data.get("direction", "recv"), data.get("message", ""))

    def _on_error(self, data: dict) -> None:
        message = data.get("message", "Unknown error")
        self.phone.show_message(message, 8000)
        self.statusBar().showMessage(message, 8000)

    # ── Actions ─────────────────────────────────────────────────

    def _dial_uri(self, text: str) -> str:
        account = self._selected_account()
        return self.app.normalize_target(text, account)

    def _on_make_call(self, uri: str) -> None:
        def make() -> BaseCall:
            return self.app.make_call(
                uri,
                account=self.app.config.accounts[self._account_index()].id
                if self.app.config.accounts
                else None,
                headers=self.header_editor.headers(),
            )

        call = self._guard(make)
        if call is not None:
            self._current_call = call
            self.phone.set_call_state("CALLING")

    def _on_hangup(self) -> None:
        if self._current_call and not self._current_call.is_ended:
            self._guard(self._current_call.hangup)
        else:
            self.phone.set_call_state("DISCONNECTED")

    def _on_redial(self, uri: str) -> None:
        self.phone.set_number(uri)
        self._on_make_call(uri)

    def _on_record(self, on: bool) -> None:
        call = self._current_call
        if call is None or not call.is_active:
            self.phone.set_recording(False)
            return
        if on:
            path, _ = QFileDialog.getSaveFileName(
                self,
                "Record call to",
                str(Path.home() / f"call-{datetime.now():%Y%m%d-%H%M%S}.wav"),
                "WAV (*.wav)",
            )
            if not path or self._guard(lambda: call.start_recording(path) or True) is None:
                self.phone.set_recording(False)
        else:
            saved = self._guard(call.stop_recording)
            if saved:
                self.statusBar().showMessage(f"Recording saved: {saved}", 8000)

    def _with_call(self, action: Callable[[BaseCall], Any]) -> None:
        if self._current_call and self._current_call.is_active:
            self._guard(lambda: action(self._current_call))  # type: ignore[arg-type]

    def _simulate_incoming(self) -> None:
        from phonesimul.core.demo import simulate_incoming_call

        self._guard(lambda: simulate_incoming_call(self._selected_account(), "sip:5551234@demo.phonesimul"))

    def _open_docs(self) -> None:
        if DOCS_DIR.is_dir():
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(DOCS_DIR)))
        else:
            QMessageBox.information(self, "Documentation",
                                    "The documentation is in the docs/ folder of the PhoneSimul source.")  # fmt: skip

    def _about(self) -> None:
        backend = (
            "demo (simulated)" if self.app.demo else ("PJSIP" if self.app.engine.is_running else "offline")
        )
        QMessageBox.about(
            self,
            "About PhoneSimul",
            f"<b>PhoneSimul {__version__}</b><br>Open-source SIP softphone for testing, IVR "
            f"automation and load generation.<br><br>Backend: {backend}<br>License: GPL-3.0-or-later",
        )

    def closeEvent(self, event) -> None:
        self.app.shutdown()
        event.accept()


def _load_startup_config(config_path: str | None) -> tuple[AppConfig, Path, str]:
    """(config, path account changes are saved to, error message if the file was invalid)."""
    try:
        config, found = load_config_or_default(config_path)
        return config, found or USER_CONFIG, ""
    except ConfigError as exc:
        return AppConfig(), Path(config_path) if config_path else USER_CONFIG, str(exc)


def launch_gui(config_path: str | None = None, demo: bool = False) -> None:
    """Launch the PhoneSimul GUI application."""
    qt_app = QApplication.instance() or QApplication(sys.argv)
    qt_app.setOrganizationName("PhoneSimul")
    qt_app.setApplicationName("PhoneSimul")
    qt_app.setApplicationVersion(__version__)

    config, save_path, error = _load_startup_config(config_path)
    configure_logging(config.logging)
    if error:
        QMessageBox.critical(None, "Invalid configuration",
                             f"{error}\n\nStarting with default settings; fix the file and restart.")  # fmt: skip
    app_controller = PhoneSimulApp(config=config, demo=demo)
    app_controller.initialize(strict=False)

    # Never overwrite a config that failed to load (the user's file would be lost)
    window = MainWindow(app_controller, config_path=None if demo or error else save_path)
    window.show()
    code = qt_app.exec()
    app_controller.shutdown()
    sys.exit(code)
