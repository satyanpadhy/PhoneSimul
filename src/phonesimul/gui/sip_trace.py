"""SIP message trace with syntax highlighting, filtering and export."""

from __future__ import annotations

import re
from collections import deque
from datetime import datetime

from PySide6.QtGui import QColor, QFont, QFontDatabase, QSyntaxHighlighter, QTextCharFormat
from PySide6.QtWidgets import (
    QCheckBox,
    QFileDialog,
    QHBoxLayout,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)


def _fmt(color: str, bold: bool = False) -> QTextCharFormat:
    fmt = QTextCharFormat()
    fmt.setForeground(QColor(color))
    if bold:
        fmt.setFontWeight(QFont.Weight.Bold)
    return fmt


class SipHighlighter(QSyntaxHighlighter):
    """Colors direction lines, methods, response codes, and header names."""

    _RULES = [
        (re.compile(r"^→ .*"), _fmt("#4cb782", bold=True)),
        (re.compile(r"^← .*"), _fmt("#7c8cf8", bold=True)),
        (re.compile(r"^[A-Za-z][A-Za-z0-9\-]*(?=:)"), _fmt("#8a8f98")),
        (
            re.compile(
                r"^(INVITE|ACK|BYE|CANCEL|REGISTER|OPTIONS|INFO|UPDATE|"
                r"REFER|SUBSCRIBE|NOTIFY|MESSAGE|PRACK|PUBLISH)\b"
            ),
            _fmt("#e6e6e6", bold=True),
        ),
        (re.compile(r"^SIP/2\.0 [12]\d\d\b.*"), _fmt("#4cb782", bold=True)),
        (re.compile(r"^SIP/2\.0 [3-6]\d\d\b.*"), _fmt("#eb5757", bold=True)),
        (re.compile(r"^X-[A-Za-z0-9\-]*(?=:)"), _fmt("#e2b340", bold=True)),  # custom headers
    ]

    def highlightBlock(self, text: str) -> None:
        for pattern, fmt in self._RULES:
            for m in pattern.finditer(text):
                self.setFormat(m.start(), m.end() - m.start(), fmt)


class SipTraceViewer(QWidget):
    """Bounded log of SIP packets with a filter box (text or /regex/), pause and save."""

    MAX_MESSAGES = 2000

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._messages: deque[tuple[str, str]] = deque(maxlen=self.MAX_MESSAGES)
        self._pattern: re.Pattern[str] | None = None

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        bar = QWidget(objectName="traceBar")
        row = QHBoxLayout(bar)
        row.setContentsMargins(12, 8, 12, 8)
        self.filter = QLineEdit(placeholderText="Filter: text, Call-ID, or /regex/")
        self.filter.setAccessibleName("Trace filter")
        self.filter.textChanged.connect(self._on_filter)
        row.addWidget(self.filter, 1)
        self.pause = QCheckBox("Pause")
        self.pause.setAccessibleName("Pause trace")
        row.addWidget(self.pause)
        save = QPushButton("Save…")
        save.setAccessibleName("Save trace")
        save.clicked.connect(self.save_dialog)
        row.addWidget(save)
        clear = QPushButton("Clear")
        clear.setAccessibleName("Clear trace")
        clear.clicked.connect(self.clear)
        row.addWidget(clear)
        layout.addWidget(bar)

        self.view = QPlainTextEdit(objectName="trace")
        self.view.setReadOnly(True)
        self.view.setMaximumBlockCount(self.MAX_MESSAGES * 20)
        self.view.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        font = QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont)
        font.setFamilies(["Cascadia Code", "SF Mono", "Consolas", font.family()])
        self.view.setFont(font)
        self._highlighter = SipHighlighter(self.view.document())
        layout.addWidget(self.view, 1)

    def append_message(self, direction: str, message: str) -> None:
        """Append a packet; direction is 'send' or 'recv'."""
        arrow = "→" if direction == "send" else "←"
        timestamp = datetime.now().strftime("%H:%M:%S.%f")[:-3]
        entry = f"{arrow} {timestamp}\n{message.strip()}\n"
        self._messages.append((entry, message))
        if self.pause.isChecked() or not self._matches(message):
            return
        bar = self.view.verticalScrollBar()
        at_bottom = bar.value() == bar.maximum()
        self.view.appendPlainText(entry)
        if at_bottom:  # follow the tail unless the user scrolled up to read
            bar.setValue(bar.maximum())

    def _matches(self, message: str) -> bool:
        if self._pattern is None:
            return True
        return bool(self._pattern.search(message))

    def _on_filter(self, text: str) -> None:
        text = text.strip()
        if not text:
            self._pattern = None
        elif len(text) > 2 and text.startswith("/") and text.endswith("/"):
            try:
                self._pattern = re.compile(text[1:-1], re.IGNORECASE)
            except re.error:
                return
        else:
            self._pattern = re.compile(re.escape(text), re.IGNORECASE)
        self._rerender()

    def _rerender(self) -> None:
        self.view.setPlainText("\n".join(e for e, m in self._messages if self._matches(m)))
        self.view.verticalScrollBar().setValue(self.view.verticalScrollBar().maximum())

    def clear(self) -> None:
        self._messages.clear()
        self.view.clear()

    def text(self) -> str:
        return "\n".join(e for e, _ in self._messages)

    def save_dialog(self) -> None:
        path, _ = QFileDialog.getSaveFileName(
            self, "Save SIP trace", f"sip-trace-{datetime.now():%Y%m%d-%H%M%S}.txt", "Text (*.txt)"
        )
        if path:
            with open(path, "w", encoding="utf-8") as f:
                f.write(self.text().replace("\r\n", "\n"))  # no "\r\r\n" on Windows
