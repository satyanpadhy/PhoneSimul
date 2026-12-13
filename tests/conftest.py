"""Shared fixtures."""

from __future__ import annotations

import importlib
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SRC = str(ROOT / "src")
if SRC not in sys.path:
    sys.path.insert(0, SRC)

FAKES = str(Path(__file__).parent / "fakes")

# Modules that bind `pjsua2` at import time, in dependency order
_PJ_MODULES = [
    "phonesimul.core.media",
    "phonesimul.core.transport",
    "phonesimul.core.engine",
    "phonesimul.core.call",
    "phonesimul.core.account",
]


@pytest.fixture(autouse=True)
def _isolate_home(tmp_path, monkeypatch):
    """Never touch the real ~/.phonesimul or a config found in the CWD."""
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "home"))
    monkeypatch.delenv("PHONESIMUL_CONFIG", raising=False)
    monkeypatch.chdir(tmp_path)
    user_config = tmp_path / "home" / ".phonesimul" / "config.yaml"
    monkeypatch.setattr("phonesimul.core.config.USER_CONFIG", user_config)
    monkeypatch.setattr("phonesimul.cli.runner.USER_CONFIG", user_config)


@pytest.fixture
def demo_app():
    from phonesimul.app import PhoneSimulApp

    app = PhoneSimulApp(demo=True, load_plugins=False)
    app.initialize()
    assert app.get_account().wait_for_registration(5)
    yield app
    app.shutdown()


@pytest.fixture
def fake_pj():
    """Swap in tests/fakes/pjsua2.py so the PJSIP backend runs without a compiled PJSIP."""
    sys.path.insert(0, FAKES)
    sys.modules.pop("pjsua2", None)
    fake = importlib.import_module("pjsua2")
    for name in _PJ_MODULES:
        importlib.reload(importlib.import_module(name))
    try:
        yield fake
    finally:
        from phonesimul.core.engine import PhoneEngine

        PhoneEngine._instance = None
        sys.modules.pop("pjsua2", None)
        sys.path.remove(FAKES)
        for name in _PJ_MODULES:
            importlib.reload(importlib.import_module(name))
