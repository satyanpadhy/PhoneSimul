"""Logging configuration: text or JSON lines, optional rotating file, SIP trace file."""

from __future__ import annotations

import json
import logging
import logging.handlers
import threading
import time
from pathlib import Path
from typing import Any

from phonesimul.core.config import LoggingConfig
from phonesimul.core.events import EventBus, EventType

TEXT_FORMAT = "%(asctime)s [%(levelname)s] %(name)s: %(message)s"


class JsonFormatter(logging.Formatter):
    """One JSON object per line - for log shippers (ELK, Loki, CloudWatch)."""

    def format(self, record: logging.LogRecord) -> str:
        data: dict[str, Any] = {
            "ts": time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(record.created))
            + f".{int(record.msecs):03d}Z",
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
            "thread": record.threadName,
        }
        if record.exc_info:
            data["exception"] = self.formatException(record.exc_info)
        return json.dumps(data, ensure_ascii=False)


_configured_handlers: list[logging.Handler] = []


def configure_logging(
    cfg: LoggingConfig | None = None,
    level: str | None = None,
    fmt: str | None = None,
    file: str | None = None,
) -> None:
    """(Re)configure the root logger. Explicit arguments override the config."""
    cfg = cfg or LoggingConfig()
    level_name = (level or cfg.level).upper()
    formatter: logging.Formatter = (
        JsonFormatter() if (fmt or cfg.format) == "json" else logging.Formatter(TEXT_FORMAT)
    )
    root = logging.getLogger()
    for handler in _configured_handlers:
        root.removeHandler(handler)
        handler.close()
    _configured_handlers.clear()

    console = logging.StreamHandler()
    console.setFormatter(formatter)
    handlers: list[logging.Handler] = [console]
    log_file = file if file is not None else cfg.file
    if log_file:
        Path(log_file).parent.mkdir(parents=True, exist_ok=True)
        fh = logging.handlers.RotatingFileHandler(
            log_file, maxBytes=cfg.max_bytes, backupCount=cfg.backup_count, encoding="utf-8"
        )
        fh.setFormatter(formatter)
        handlers.append(fh)
    for handler in handlers:
        root.addHandler(handler)
        _configured_handlers.append(handler)
    root.setLevel(getattr(logging, level_name, logging.INFO))
    # PJSIP's own chatter only at DEBUG unless asked for
    logging.getLogger("phonesimul.pjsip").setLevel(
        logging.DEBUG if level_name == "DEBUG" else logging.WARNING
    )


class SipTraceFile:
    """Appends every SIP message to a text file (rotated by size). Thread-safe."""

    def __init__(self, path: str, max_bytes: int = 50 * 1024 * 1024, backups: int = 5) -> None:
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self._handler = logging.handlers.RotatingFileHandler(
            path, maxBytes=max_bytes, backupCount=backups, encoding="utf-8"
        )
        self._handler.setFormatter(logging.Formatter("%(message)s"))
        self._lock = threading.Lock()
        self._unsubscribe: Any = None

    def attach(self, bus: EventBus) -> None:
        self._unsubscribe = bus.subscribe(EventType.SIP_MESSAGE_LOG, self._write)

    def _write(self, direction: str = "", message: str = "", **_: Any) -> None:
        stamp = (
            time.strftime("%Y-%m-%d %H:%M:%S", time.localtime()) + f".{int(time.time() * 1000) % 1000:03d}"
        )
        arrow = "-->" if direction == "send" else "<--"
        # SIP lines end in CRLF; the text-mode file adds its own CR on Windows ("\r\r\n" showed up
        # as a blank line after every header). Write plain newlines and let the file translate them.
        text = message.strip().replace("\r\n", "\n")
        record = logging.LogRecord("siptrace", logging.INFO, "", 0,
                                   f"{arrow} {stamp} {direction.upper()}\n{text}\n", None, None)  # fmt: skip
        with self._lock:
            self._handler.emit(record)

    def close(self) -> None:
        if self._unsubscribe:
            self._unsubscribe()
        self._handler.close()
