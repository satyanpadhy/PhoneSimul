"""Call history — recent calls, persisted to ~/.phonesimul/call_history.json."""

from __future__ import annotations

import json
import logging
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from typing import Literal

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QHeaderView, QMenu, QTreeWidget, QTreeWidgetItem

logger = logging.getLogger(__name__)


@dataclass
class CallRecord:
    """A single call history entry."""

    remote_uri: str
    direction: Literal["incoming", "outgoing", "missed"]
    timestamp: str  # ISO 8601
    duration_seconds: int = 0
    status: str = ""

    @property
    def outcome(self) -> str:
        """Duration if the call connected, otherwise the reason it ended."""
        if self.duration_seconds > 0:
            mins, secs = divmod(self.duration_seconds, 60)
            return f"{mins}:{secs:02d}"
        return self.status


class CallHistory(QTreeWidget):
    """Click a call to load its number; double-click to call it again."""

    number_selected = Signal(str)
    redial_requested = Signal(str)

    MAX_ENTRIES = 200

    def __init__(self, parent=None, history_file: Path | None = None) -> None:
        super().__init__(parent)
        self._records: list[CallRecord] = []
        self._history_file = history_file or Path.home() / ".phonesimul" / "call_history.json"

        self.setColumnCount(3)
        self.setHeaderHidden(True)
        self.setRootIsDecorated(False)
        self.header().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.header().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        self.header().setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        self.header().setStretchLastSection(False)
        self.itemClicked.connect(lambda item: self.number_selected.emit(item.text(0)))
        self.itemDoubleClicked.connect(lambda item: self.redial_requested.emit(item.text(0)))

        self._load()

    def add_record(self, record: CallRecord) -> None:
        self._records = [record, *self._records][: self.MAX_ENTRIES]
        self._refresh()
        self._save()

    def clear_history(self) -> None:
        self._records.clear()
        self._refresh()
        self._save()

    def _refresh(self) -> None:
        self.clear()
        for record in self._records:
            try:
                when = datetime.fromisoformat(record.timestamp).strftime("%b %d  %H:%M")
            except (ValueError, TypeError):
                when = ""
            item = QTreeWidgetItem([record.remote_uri, record.outcome, when])
            item.setTextAlignment(1, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            item.setTextAlignment(2, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            self.addTopLevelItem(item)

    def contextMenuEvent(self, event) -> None:
        menu = QMenu(self)
        menu.addAction("Clear History", self.clear_history).setEnabled(bool(self._records))
        menu.exec(event.globalPos())

    def _save(self) -> None:
        try:
            self._history_file.parent.mkdir(parents=True, exist_ok=True)
            data = [asdict(r) for r in self._records]
            self._history_file.write_text(json.dumps(data, indent=2), encoding="utf-8")
        except OSError:
            logger.warning("Could not save call history to %s", self._history_file)

    def _load(self) -> None:
        try:
            if self._history_file.exists():
                data = json.loads(self._history_file.read_text(encoding="utf-8"))
                self._records = [CallRecord(**entry) for entry in data]
                self._refresh()
        except (OSError, ValueError, TypeError):
            logger.warning("Ignoring unreadable call history at %s", self._history_file)
