"""Phone view - number field, call status, keypad, incoming-call banner, in-call controls."""

from __future__ import annotations

from typing import TYPE_CHECKING

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QFontMetrics
from PySide6.QtWidgets import (
    QFileDialog,
    QGridLayout,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from phonesimul.gui.style import set_style_state

if TYPE_CHECKING:
    from phonesimul.core.quality import QualityStats

_KEYS = "123456789*0#"
_NUMBER_PX = (22, 14)  # number font size: default, smallest when shrinking to fit

# Call states shown before the call is answered
_PROGRESS_TEXT = {"CALLING": "Calling…", "EARLY": "Ringing…", "CONNECTING": "Connecting…"}


class PhoneView(QWidget):
    """Dials, shows call progress, and controls the active call.

    Keypad digits extend the number when idle and send DTMF during a call.
    """

    call_requested = Signal(str)
    hangup_requested = Signal()
    answer_requested = Signal()
    reject_requested = Signal()
    dtmf_pressed = Signal(str)
    hold_toggled = Signal(bool)
    mute_toggled = Signal(bool)
    transfer_requested = Signal(str)
    play_requested = Signal(str)
    record_toggled = Signal(bool)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._in_call = False
        self._ringing_in = False
        self._seconds = 0
        self._idle_text = ""

        self._timer = QTimer(self, interval=1000, timeout=self._tick)
        self._message_timer = QTimer(self, singleShot=True, timeout=self._show_idle)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 16, 24, 24)
        layout.setSpacing(16)

        self.number = QLineEdit(objectName="number", alignment=Qt.AlignmentFlag.AlignCenter)
        self.number.setAccessibleName("Number")
        self.number.setPlaceholderText("Number or SIP URI")
        self.number.returnPressed.connect(self._on_call_clicked)
        self.number.textChanged.connect(self._fit_number)
        layout.addWidget(self.number)

        self.status = QLabel(objectName="status", alignment=Qt.AlignmentFlag.AlignCenter)
        self.status.setAccessibleName("Call status")
        self.status.setWordWrap(True)
        layout.addWidget(self.status)

        # Live voice quality (MOS, loss, jitter) while a call is up; keeps its space when empty
        self.quality = QLabel(objectName="quality", alignment=Qt.AlignmentFlag.AlignCenter)
        self.quality.setAccessibleName("Voice quality")
        self.quality.setToolTip("Estimated MOS, packet loss and jitter of the audio received from the far end")
        layout.addWidget(self.quality)

        # Incoming call banner
        self.incoming = QWidget(objectName="incoming")
        inc = QVBoxLayout(self.incoming)
        inc.setContentsMargins(14, 12, 14, 12)
        inc.addWidget(QLabel("Incoming call", objectName="incomingTitle"))
        self.incoming_from = QLabel(objectName="incomingFrom")
        self.incoming_from.setWordWrap(True)
        inc.addWidget(self.incoming_from)
        buttons = QHBoxLayout()
        self.answer_btn = QPushButton("Answer", objectName="answer")
        self.answer_btn.setAccessibleName("Answer incoming call")
        self.answer_btn.clicked.connect(self.answer_requested)
        self.decline_btn = QPushButton("Decline", objectName="decline")
        self.decline_btn.setAccessibleName("Decline incoming call")
        self.decline_btn.clicked.connect(self.reject_requested)
        buttons.addWidget(self.answer_btn)
        buttons.addWidget(self.decline_btn)
        inc.addLayout(buttons)
        self.incoming.hide()
        layout.addWidget(self.incoming)

        keypad = QGridLayout()
        keypad.setSpacing(12)
        for i, key in enumerate(_KEYS):
            btn = QPushButton(key, objectName="key")
            btn.setFixedSize(64, 64)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setAccessibleName(f"Key {key}")
            btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            btn.clicked.connect(lambda _=False, k=key: self._on_key(k))
            keypad.addWidget(btn, *divmod(i, 3), Qt.AlignmentFlag.AlignCenter)
        layout.addLayout(keypad)
        layout.addStretch()

        # In-call controls keep their space when hidden so nothing jumps
        self.controls = QWidget()
        policy = self.controls.sizePolicy()
        policy.setRetainSizeWhenHidden(True)
        self.controls.setSizePolicy(policy)
        grid = QGridLayout(self.controls)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setSpacing(8)
        self.hold_btn = self._control("Hold", checkable=True)
        self.hold_btn.toggled.connect(self.hold_toggled)
        self.mute_btn = self._control("Mute", checkable=True)
        self.mute_btn.toggled.connect(self.mute_toggled)
        transfer_btn = self._control("Transfer")
        transfer_btn.clicked.connect(self._on_transfer)
        play_btn = self._control("Play WAV")
        play_btn.clicked.connect(self._on_play)
        self.record_btn = self._control("Record", checkable=True)
        self.record_btn.toggled.connect(self.record_toggled)
        for i, btn in enumerate((self.hold_btn, self.mute_btn, transfer_btn)):
            grid.addWidget(btn, 0, i)
        grid.addWidget(play_btn, 1, 0, 1, 2)
        grid.addWidget(self.record_btn, 1, 2)
        layout.addWidget(self.controls)

        self.call_btn = QPushButton("Call", objectName="call")
        self.call_btn.setAccessibleName("Call or hang up")
        self.call_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.call_btn.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.call_btn.clicked.connect(self._on_call_clicked)
        layout.addWidget(self.call_btn)

        self._set_in_call(False)

    def _control(self, text: str, checkable: bool = False) -> QPushButton:
        btn = QPushButton(text, self.controls, objectName="control", checkable=checkable)
        btn.setAccessibleName(text)
        btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        btn.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        return btn

    # ── Public API ──────────────────────────────────────────────

    def set_idle_text(self, text: str) -> None:
        """Persistent status shown when no call or message is displayed."""
        self._idle_text = text
        if not self._in_call and not self._message_timer.isActive():
            self._show_idle()

    def show_message(self, text: str, msec: int = 5000) -> None:
        """Briefly replace the status with a message (errors, results)."""
        if not text:
            return
        if self._in_call:
            self.status.setToolTip(text)
            return
        self.status.setText(text)
        self._message_timer.start(msec)

    def set_number(self, uri: str) -> None:
        if not self._in_call:
            self.number.setText(uri)

    def show_incoming(self, remote_uri: str) -> None:
        self._ringing_in = True
        self.incoming_from.setText(remote_uri)
        self.incoming.show()
        self._set_in_call(True)
        self.status.setText("Ringing…")
        self.answer_btn.setFocus()

    def set_call_state(self, state_text: str, reason: str = "") -> None:
        """Reflect a call state (CALLING, EARLY, CONFIRMED, DISCONNECTED, ...)."""
        if state_text == "DISCONNECTED":
            self.incoming.hide()
            self._ringing_in = False
            self._set_in_call(False)
            self.show_message(reason)
            return
        if state_text == "INCOMING":
            return
        self._set_in_call(True)
        if state_text == "CONFIRMED":
            self.incoming.hide()
            self._ringing_in = False
            self._seconds = -1
            self._tick()
            self._timer.start()
            self.controls.show()
        elif state_text in _PROGRESS_TEXT and not self._ringing_in:
            self.status.setText(_PROGRESS_TEXT[state_text])

    def set_quality(self, q: QualityStats | None) -> None:
        """Show the received-audio quality, or clear it when there is none."""
        if q is None or q.mos is None:
            self.quality.clear()
            return
        self.quality.setText(f"MOS {q.mos:.1f}  ·  loss {q.loss_pct:g}%  ·  jitter {q.jitter_ms:g} ms")

    def set_recording(self, on: bool) -> None:
        self.record_btn.blockSignals(True)
        self.record_btn.setChecked(on)
        self.record_btn.blockSignals(False)

    # ── Internals ───────────────────────────────────────────────

    def _set_in_call(self, in_call: bool) -> None:
        self._in_call = in_call
        self.number.setReadOnly(in_call)
        self.call_btn.setText("End" if in_call else "Call")
        set_style_state(self.call_btn, "end" if in_call else "")
        if not in_call:
            self._timer.stop()
            self.quality.clear()
            self.controls.hide()
            for btn in (self.hold_btn, self.mute_btn, self.record_btn):
                btn.blockSignals(True)
                btn.setChecked(False)
                btn.blockSignals(False)
            self._show_idle()

    def _fit_number(self, text: str) -> None:
        """Shrink the number's font so long SIP URIs stay fully visible."""
        font = self.number.font()
        available = self.number.contentsRect().width() - 8
        size = _NUMBER_PX[0]
        while size > _NUMBER_PX[1]:
            font.setPixelSize(size)
            if QFontMetrics(font).horizontalAdvance(text) <= available:
                break
            size -= 1
        self.number.setStyleSheet(f"font-size: {size}px;")

    def _show_idle(self) -> None:
        if not self._in_call:
            self.status.setText(self._idle_text)

    def _tick(self) -> None:
        self._seconds += 1
        mins, secs = divmod(self._seconds, 60)
        hours, mins = divmod(mins, 60)
        self.status.setText(f"{hours}:{mins:02d}:{secs:02d}" if hours else f"{mins}:{secs:02d}")

    def _on_key(self, key: str) -> None:
        if self._in_call and not self._ringing_in:
            self.dtmf_pressed.emit(key)
        elif not self._in_call:
            self.number.insert(key)

    def _on_call_clicked(self) -> None:
        if self._ringing_in:
            self.reject_requested.emit()
        elif self._in_call:
            self.hangup_requested.emit()
        elif uri := self.number.text().strip():
            self.call_requested.emit(uri)

    def _on_transfer(self) -> None:
        uri, ok = QInputDialog.getText(self, "Transfer", "Transfer to (number or SIP URI)")
        if ok and uri.strip():
            self.transfer_requested.emit(uri.strip())

    def _on_play(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Play WAV into call", "", "WAV files (*.wav)")
        if path:
            self.play_requested.emit(path)

    def keyPressEvent(self, event) -> None:
        if self._in_call and not self._ringing_in and event.text() and event.text() in _KEYS:
            self.dtmf_pressed.emit(event.text())
        elif self._in_call and event.key() == Qt.Key.Key_Escape:
            (self.reject_requested if self._ringing_in else self.hangup_requested).emit()
        else:
            super().keyPressEvent(event)
