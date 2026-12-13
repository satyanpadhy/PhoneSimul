"""Custom SIP header editor — name/value table that always ends in a blank row to type into."""

from __future__ import annotations

import json

from PySide6.QtCore import QSettings, Qt
from PySide6.QtWidgets import (
    QCompleter,
    QHeaderView,
    QLineEdit,
    QStyledItemDelegate,
    QTableWidget,
    QTableWidgetItem,
)

from phonesimul.core.headers import HeaderInjector

_VARIABLES = [f"${{{name}}}" for name in [*HeaderInjector.BUILTIN_VARS, "SEQ"]]


class _ValueDelegate(QStyledItemDelegate):
    """Offers ${VARIABLE} completions while editing a header value."""

    def createEditor(self, parent, option, index):
        editor = super().createEditor(parent, option, index)
        if isinstance(editor, QLineEdit):
            editor.setCompleter(QCompleter(_VARIABLES, editor))
        return editor


class HeaderEditor(QTableWidget):
    """Headers added to every outgoing call. Persisted between sessions.

    Delete removes the selected rows; a row with no name is ignored.
    """

    def __init__(self, parent=None) -> None:
        super().__init__(0, 2, parent)
        self.setHorizontalHeaderLabels(["Name", "Value"])
        self.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.horizontalHeader().setDefaultAlignment(Qt.AlignmentFlag.AlignLeft)
        self.verticalHeader().setVisible(False)
        self.setShowGrid(False)
        self.setItemDelegateForColumn(1, _ValueDelegate(self))
        self.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)

        saved = QSettings().value("headers", "[]")
        self.set_headers([tuple(h) for h in json.loads(str(saved))])
        self.cellChanged.connect(self._on_cell_changed)

    def headers(self) -> list[tuple[str, str]]:
        """Return (name, value) pairs for every row with a name."""
        pairs = []
        for row in range(self.rowCount()):
            name, value = (self._text(row, col) for col in (0, 1))
            if name:
                pairs.append((name, value))
        return pairs

    def set_headers(self, headers: list[tuple[str, str]]) -> None:
        self.blockSignals(True)
        self.setRowCount(0)
        for name, value in headers:
            self._append_row(name, value)
        self._append_row()
        self.blockSignals(False)

    def _text(self, row: int, col: int) -> str:
        item = self.item(row, col)
        return item.text().strip() if item else ""

    def _append_row(self, name: str = "", value: str = "") -> None:
        row = self.rowCount()
        self.insertRow(row)
        self.setItem(row, 0, QTableWidgetItem(name))
        self.setItem(row, 1, QTableWidgetItem(value))

    def _on_cell_changed(self, row: int, _col: int) -> None:
        if row == self.rowCount() - 1 and (self._text(row, 0) or self._text(row, 1)):
            self.blockSignals(True)
            self._append_row()
            self.blockSignals(False)
        self._save()

    def _save(self) -> None:
        QSettings().setValue("headers", json.dumps(self.headers()))

    def keyPressEvent(self, event) -> None:
        deleting = event.key() in (Qt.Key.Key_Delete, Qt.Key.Key_Backspace)
        if deleting and self.state() != self.State.EditingState:
            rows = sorted({i.row() for i in self.selectedIndexes()}, reverse=True)
            for row in rows:
                if row < self.rowCount() - 1:  # keep the trailing blank row
                    self.removeRow(row)
            self._save()
        else:
            super().keyPressEvent(event)
