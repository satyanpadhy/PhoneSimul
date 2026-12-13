"""Thread-safe event bus decoupling the core engine from GUI/CLI frontends and plugins.

Core emits events; frontends subscribe. Handlers run synchronously on the emitting thread
(usually the SIP worker thread), so they must be quick and must not block: GUIs marshal
to their own thread, CLIs set flags or put work on a queue.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from enum import Enum, auto
from typing import Any

logger = logging.getLogger(__name__)

Handler = Callable[..., Any]


class EventType(Enum):
    """All event types emitted by the core. Payload keys are documented in docs/architecture.md."""

    # Registration: account_uri, code, reason, is_registered, expires
    REGISTRATION_STATE = auto()

    # Call lifecycle: call, call_id, state, state_text, last_status_code, last_reason,
    # remote_uri, direction, duration
    CALL_STATE = auto()
    # call, call_id, active (bool: audio flowing), on_hold
    CALL_MEDIA_STATE = auto()
    # call, call_id, remote_uri, account_uri
    INCOMING_CALL = auto()
    # call, call_id, status_code, reason, final
    TRANSFER_STATUS = auto()

    # SIP messaging: direction ("send"|"recv"), message (full text)
    SIP_MESSAGE_LOG = auto()

    # Media / DTMF: call, call_id, digit, method
    DTMF_RECEIVED = auto()
    # call, call_id, rx_level (0-255, remote party), tx_level
    AUDIO_LEVEL = auto()
    # call, call_id, path
    PLAYBACK_FINISHED = auto()

    # System: state ("started"|"stopped")
    ENGINE_STATE = auto()
    # source, message, [call_id]
    ERROR = auto()
    LOG = auto()


class EventBus:
    """Thread-safe publish/subscribe bus. A failing handler never affects others or the core."""

    def __init__(self) -> None:
        self._subscribers: dict[EventType, list[Handler]] = {}
        self._wildcard: list[Handler] = []
        self._lock = threading.Lock()

    def subscribe(self, event_type: EventType, callback: Handler) -> Callable[[], None]:
        """Register a callback for an event type. Returns a function that unsubscribes it."""
        with self._lock:
            self._subscribers.setdefault(event_type, []).append(callback)
        return lambda: self.unsubscribe(event_type, callback)

    def subscribe_all(self, callback: Callable[..., Any]) -> Callable[[], None]:
        """Register a callback for every event; it receives `event_type=` plus the payload."""
        with self._lock:
            self._wildcard.append(callback)

        def unsubscribe() -> None:
            with self._lock:
                if callback in self._wildcard:
                    self._wildcard.remove(callback)

        return unsubscribe

    def unsubscribe(self, event_type: EventType, callback: Handler) -> None:
        """Remove a previously registered callback (no error if it was not registered)."""
        with self._lock:
            handlers = self._subscribers.get(event_type)
            if handlers and callback in handlers:
                handlers.remove(callback)

    def has_subscribers(self, event_type: EventType) -> bool:
        """True if anything listens for event_type: lets hot paths skip building payloads."""
        with self._lock:
            return bool(self._subscribers.get(event_type)) or bool(self._wildcard)

    def emit(self, event_type: EventType, **kwargs: Any) -> None:
        """Deliver an event to all subscribers. Handler exceptions are logged and swallowed."""
        with self._lock:
            listeners = list(self._subscribers.get(event_type, ()))
            wildcard = list(self._wildcard)
        for cb in listeners:
            try:
                cb(**kwargs)
            except Exception:
                logger.exception("Event handler %r failed for %s", cb, event_type.name)
        for cb in wildcard:
            try:
                cb(event_type=event_type, **kwargs)
            except Exception:
                logger.exception("Wildcard handler %r failed for %s", cb, event_type.name)

    def clear(self) -> None:
        """Remove all subscribers. Used during shutdown."""
        with self._lock:
            self._subscribers.clear()
            self._wildcard.clear()
