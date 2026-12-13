"""Integration tests need a real PJSIP build and a SIP server. They are skipped unless:

    PHONESIMUL_IT_CONFIG  config file with at least one account (password via password_env)
    PHONESIMUL_IT_TARGET  URI that answers (echo / IVR / SIPp uas_answer.xml)
    PHONESIMUL_IT_BUSY    optional URI that answers 486

Local example without a PBX (two terminals):
    sipp -sf scenarios/sipp/uas_answer.xml -i 127.0.0.1 -p 5070
    PHONESIMUL_IT_CONFIG=configs/local_sipp.yaml \
    PHONESIMUL_IT_TARGET=sip:service@127.0.0.1:5070 pytest tests/integration -v
"""

from __future__ import annotations

import os

import pytest

try:
    import pjsua2  # noqa: F401

    HAVE_PJSIP = True
except ImportError:
    HAVE_PJSIP = False


def pytest_collection_modifyitems(config, items):
    reason = None
    if not HAVE_PJSIP:
        reason = "pjsua2 not installed"
    elif not os.environ.get("PHONESIMUL_IT_CONFIG") or not os.environ.get("PHONESIMUL_IT_TARGET"):
        reason = "set PHONESIMUL_IT_CONFIG and PHONESIMUL_IT_TARGET"
    here = os.path.dirname(os.path.abspath(__file__))
    for item in items:
        # This hook sees every collected test, not just this folder's
        if not str(item.fspath).startswith(here):
            continue
        item.add_marker(pytest.mark.integration)
        if reason:
            item.add_marker(pytest.mark.skip(reason=reason))


@pytest.fixture
def it_app():
    from phonesimul.app import PhoneSimulApp
    from phonesimul.core.config import load_config

    cfg = load_config(os.environ["PHONESIMUL_IT_CONFIG"])
    cfg.media.null_audio = True
    app = PhoneSimulApp(cfg, load_plugins=False)
    app.initialize()
    yield app
    app.shutdown()


@pytest.fixture
def target() -> str:
    return os.environ["PHONESIMUL_IT_TARGET"]
