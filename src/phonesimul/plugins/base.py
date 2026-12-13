"""Abstract base class for PhoneSimul plugins (see docs/plugin_development.md)."""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any

from phonesimul.core.events import EventBus


class PhoneSimulPlugin(ABC):
    """Base class for all plugins.

    1. Subclass PhoneSimulPlugin, set `name` and `version`.
    2. Implement initialize() and shutdown().
    3. Drop the .py file in a plugin directory (default ~/.phonesimul/plugins/) or publish
       it as a package with a `phonesimul.plugins` entry point.

    Event handlers run on the SIP worker thread: keep them fast and never block in them
    (schedule work with `app.worker.call_later()` instead of sleeping).
    """

    #: Per-plugin settings from config `plugins.settings.<name>` (set before initialize)
    settings: dict[str, Any] = {}

    @property
    @abstractmethod
    def name(self) -> str:
        """Unique plugin identifier."""

    @property
    @abstractmethod
    def version(self) -> str:
        """Plugin version string (semver recommended)."""

    @property
    def description(self) -> str:
        return ""

    def configure(self, settings: dict[str, Any]) -> None:
        """Receive `plugins.settings.<name>` from the config. Called before initialize()."""
        self.settings = dict(settings)

    @abstractmethod
    def initialize(self, event_bus: EventBus, app: Any) -> None:
        """Called when the plugin is loaded.

        Args:
            event_bus: Subscribe to events here.
            app: The PhoneSimulApp (header_injector, worker, make_call(), accounts, ...).
        """

    @abstractmethod
    def shutdown(self) -> None:
        """Called when the application is closing: unsubscribe and release resources."""
