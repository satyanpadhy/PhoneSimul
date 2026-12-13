"""Stylesheet loading and state-driven styling. All colors live in resources/style.qss."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtWidgets import QWidget

_RESOURCES = Path(__file__).parent / "resources"


def load_stylesheet() -> str:
    """Return style.qss with url(...) paths resolved against the resources folder."""
    qss = _RESOURCES / "style.qss"
    if not qss.exists():
        return ""
    return qss.read_text(encoding="utf-8").replace("url(", f"url({_RESOURCES.as_posix()}/")


def set_style_state(widget: QWidget, state: str) -> None:
    """Set the `state` property that style.qss selects on, e.g. QPushButton#call[state="end"]."""
    widget.setProperty("state", state)
    widget.style().unpolish(widget)
    widget.style().polish(widget)
