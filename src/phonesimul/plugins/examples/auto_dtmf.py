"""Example plugin: send a DTMF sequence automatically after each call connects.

Config:
    plugins:
      settings:
        auto_dtmf:
          digits: "1234#"
          delay: 3.0          # seconds after answer
          method: auto        # auto | rfc2833 | sip_info | inband
          direction: outgoing # outgoing | incoming | both
"""

from __future__ import annotations

import logging
from typing import Any

from phonesimul.core.events import EventBus, EventType
from phonesimul.plugins.base import PhoneSimulPlugin

logger = logging.getLogger(__name__)


class AutoDtmfPlugin(PhoneSimulPlugin):
    name = "auto_dtmf"
    version = "2.0.0"
    description = "Auto-send DTMF digits after a call connects"

    def __init__(self) -> None:
        self._app: Any = None
        self._unsubscribe: Any = None

    def initialize(self, event_bus: EventBus, app: Any) -> None:
        self._app = app
        self._unsubscribe = event_bus.subscribe(EventType.CALL_STATE, self._on_call_state)
        logger.info("AutoDTMF: digits=%s delay=%ss", self.digits, self.delay)

    @property
    def digits(self) -> str:
        return str(self.settings.get("digits", "1"))

    @property
    def delay(self) -> float:
        return float(self.settings.get("delay", 3.0))

    def _on_call_state(self, call: Any = None, state_text: str = "", **_: Any) -> None:
        if call is None or state_text != "CONFIRMED":
            return
        wanted = self.settings.get("direction", "outgoing")
        if wanted != "both" and call.direction.value != wanted:
            return
        # Handlers run on the SIP worker: schedule, never sleep here
        self._app.worker.call_later(self.delay, lambda: self._send(call))

    def _send(self, call: Any) -> None:
        if not call.is_active:
            return
        try:
            call.send_dtmf(self.digits, self.settings.get("method", "auto"))
            logger.info("AutoDTMF: sent %s on call #%d", self.digits, call.id)
        except Exception as exc:
            logger.warning("AutoDTMF: could not send DTMF on call #%d: %s", call.id, exc)

    def shutdown(self) -> None:
        if self._unsubscribe:
            self._unsubscribe()
