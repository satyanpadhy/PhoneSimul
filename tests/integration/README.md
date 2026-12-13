# Integration tests

These exercise the real PJSIP backend and are skipped unless `pjsua2` is importable and
`PHONESIMUL_IT_CONFIG` / `PHONESIMUL_IT_TARGET` are set. See `conftest.py` for the
variables and a SIPp-based local setup; CI runs them in the `pjsip` job when the
repository variables are configured.
