"""Example plugin: a ${SIGNED_TIMESTAMP} template variable (HMAC-SHA256 signed timestamp).

Use it in any header:  headers: [{name: X-Timestamp-Sig, value: "${SIGNED_TIMESTAMP}"}]

Config (keep the key out of the file: point key_env at an environment variable):
    plugins:
      settings:
        timestamp_header:
          key_env: PHONESIMUL_HMAC_KEY
          add_header: X-Timestamp-Sig   # optional: also add the header to every INVITE
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import os
import time
from typing import Any

from phonesimul.core.config import HeaderRule
from phonesimul.core.events import EventBus
from phonesimul.plugins.base import PhoneSimulPlugin

logger = logging.getLogger(__name__)


class TimestampHeaderPlugin(PhoneSimulPlugin):
    name = "timestamp_header"
    version = "2.0.0"
    description = "Adds an HMAC-signed timestamp variable / header"

    def __init__(self) -> None:
        self._app: Any = None
        self._key = b""

    def initialize(self, event_bus: EventBus, app: Any) -> None:
        self._app = app
        key_env = self.settings.get("key_env", "PHONESIMUL_HMAC_KEY")
        key = os.environ.get(key_env, "")
        if not key:
            logger.warning("timestamp_header: %s is not set; using an insecure default key", key_env)
            key = "phonesimul-default-key"
        self._key = key.encode()
        app.header_injector.register_variable("SIGNED_TIMESTAMP", self._signed_timestamp)
        header = self.settings.get("add_header")
        if header:
            app.header_injector.add_rule(
                HeaderRule(name=header, value="${SIGNED_TIMESTAMP}", methods=["INVITE"])
            )

    def _signed_timestamp(self, ctx: dict[str, Any]) -> str:
        timestamp = str(int(time.time()))
        msg = f"{timestamp}:{ctx.get('call_id', '')}".encode()
        signature = hmac.new(self._key, msg, hashlib.sha256).hexdigest()[:16]
        return f"{timestamp}:{signature}"

    def shutdown(self) -> None:
        if self._app is not None:
            self._app.header_injector.unregister_variable("SIGNED_TIMESTAMP")
