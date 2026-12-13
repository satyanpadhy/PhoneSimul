"""Registration against a real registrar (accounts with a registrar only)."""

from __future__ import annotations

import pytest


def test_register_and_unregister(it_app):
    accounts = [a for a in it_app.accounts if a.wants_registration]
    if not accounts:
        pytest.skip("no account with a registrar in PHONESIMUL_IT_CONFIG")
    acc = accounts[0]
    assert acc.wait_for_registration(15), f"{acc.reg_code} {acc.reg_reason}"
    assert acc.reg_expires > 0
    acc.unregister()
