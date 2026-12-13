"""Plugin discovery: plugin directories and `phonesimul.plugins` entry points.

A plugin that fails to import or initialize is logged and skipped; it never stops the
application. Plugins run with the full privileges of PhoneSimul, so only directories
you control should be listed in `plugins.dirs`.
"""

from __future__ import annotations

import importlib.util
import inspect
import logging
import sys
from pathlib import Path
from typing import Any

from phonesimul.core.events import EventBus
from phonesimul.plugins.base import PhoneSimulPlugin

logger = logging.getLogger(__name__)

DEFAULT_PLUGIN_DIR = Path.home() / ".phonesimul" / "plugins"
ENTRY_POINT_GROUP = "phonesimul.plugins"


class PluginManager:
    """Discovers, loads and shuts down plugins."""

    def __init__(self) -> None:
        self._plugins: list[PhoneSimulPlugin] = []

    @property
    def loaded_plugins(self) -> list[PhoneSimulPlugin]:
        return list(self._plugins)

    def discover_and_load_config(self, cfg: Any, event_bus: EventBus, app: Any) -> int:
        """Load plugins as described by a PluginsConfig."""
        count = 0
        for directory in cfg.dirs:
            count += self.discover_and_load(directory, event_bus, app, cfg.allow, cfg.settings)
        if cfg.entry_points:
            count += self.load_entry_points(event_bus, app, cfg.allow, cfg.settings)
        return count

    def discover_and_load(
        self,
        plugin_dir: str | Path = DEFAULT_PLUGIN_DIR,
        event_bus: EventBus | None = None,
        engine: Any = None,
        allow: list[str] | None = None,
        settings: dict[str, dict[str, Any]] | None = None,
    ) -> int:
        """Load every *.py plugin in a directory. Returns the number loaded."""
        path = Path(plugin_dir).expanduser()
        if not path.is_dir():
            logger.debug("Plugin directory does not exist: %s", path)
            return 0
        loaded = 0
        for py_file in sorted(path.glob("*.py")):
            if py_file.name.startswith("_"):
                continue
            try:
                for plugin_cls in self._classes_in_file(py_file):
                    if self._activate(plugin_cls, event_bus, engine, allow, settings):
                        loaded += 1
            except Exception:
                logger.exception("Failed to load plugin file %s", py_file)
        return loaded

    def load_entry_points(
        self,
        event_bus: EventBus | None,
        app: Any,
        allow: list[str] | None = None,
        settings: dict[str, dict[str, Any]] | None = None,
    ) -> int:
        from importlib.metadata import entry_points

        loaded = 0
        for ep in entry_points(group=ENTRY_POINT_GROUP):
            try:
                obj = ep.load()
                if inspect.isclass(obj) and issubclass(obj, PhoneSimulPlugin):
                    if self._activate(obj, event_bus, app, allow, settings):
                        loaded += 1
                else:
                    logger.warning("Entry point %s is not a PhoneSimulPlugin subclass", ep.name)
            except Exception:
                logger.exception("Failed to load plugin entry point %s", ep.name)
        return loaded

    def _classes_in_file(self, path: Path) -> list[type[PhoneSimulPlugin]]:
        module_name = f"phonesimul_plugin_{path.stem}"
        spec = importlib.util.spec_from_file_location(module_name, path)
        if spec is None or spec.loader is None:
            return []
        module = importlib.util.module_from_spec(spec)
        sys.modules[module_name] = module  # dataclasses/pickling need the module registered
        spec.loader.exec_module(module)
        classes = [
            obj
            for _, obj in inspect.getmembers(module, inspect.isclass)
            if issubclass(obj, PhoneSimulPlugin)
            and obj is not PhoneSimulPlugin
            and obj.__module__ == module_name
            and not inspect.isabstract(obj)
        ]
        if not classes:
            logger.warning("No PhoneSimulPlugin subclass found in %s", path.name)
        return classes

    # Backwards compatible
    def _load_plugin_file(self, path: Path) -> PhoneSimulPlugin | None:
        classes = self._classes_in_file(path)
        return classes[0]() if classes else None

    def _activate(
        self,
        plugin_cls: type[PhoneSimulPlugin],
        event_bus: EventBus | None,
        app: Any,
        allow: list[str] | None,
        settings: dict[str, dict[str, Any]] | None,
    ) -> bool:
        plugin = plugin_cls()
        name = plugin.name
        if allow and name not in allow:
            logger.info("Plugin %s skipped (not in plugins.allow)", name)
            return False
        if any(p.name == name for p in self._plugins):
            logger.warning("Plugin %s already loaded; skipping duplicate", name)
            return False
        try:
            plugin.configure((settings or {}).get(name, {}))
            if event_bus is not None:
                plugin.initialize(event_bus, app)
        except Exception:
            logger.exception("Plugin %s failed to initialize", name)
            return False
        self._plugins.append(plugin)
        logger.info("Plugin loaded: %s v%s", name, plugin.version)
        return True

    def shutdown_all(self) -> None:
        for plugin in reversed(self._plugins):
            try:
                plugin.shutdown()
                logger.info("Plugin shut down: %s", plugin.name)
            except Exception:
                logger.exception("Error shutting down plugin %s", plugin.name)
        self._plugins.clear()
