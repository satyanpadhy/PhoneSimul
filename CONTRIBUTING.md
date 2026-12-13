# Contributing

## Development setup

Fork the repository on GitHub, then:

```bash
git clone https://github.com/<you>/PhoneSimul.git
cd PhoneSimul
python -m venv .venv
source .venv/bin/activate              # Windows: .venv\Scripts\activate
pip install -e ".[dev,gui]"
pre-commit install                     # optional
```

PJSIP is optional for most work: unit tests and demo mode need no SIP stack. To work on the PJSIP backend (`core/engine.py`, `core/account.py`, `core/call.py`, `core/transport.py`), build the bindings with `scripts/build_pjsip.sh` or `scripts/build_pjsip.ps1`.

## Checks

```bash
ruff check src tests            # lint
ruff format --check src tests   # formatting
mypy src/phonesimul             # types
pytest tests/unit -q            # unit tests (no PJSIP needed)
phonesimul --demo scenario scenarios/ --report-format junit --report-file results/junit.xml
```

Integration tests need a real SIP target and are skipped otherwise. The local test PBX in [deploy/test-pbx](deploy/test-pbx/README.md) provides one:

```bash
export PHONESIMUL_IT_CONFIG=configs/my_lab.yaml
export PHONESIMUL_IT_TARGET=sip:echo@pbx.example.com
export PHONESIMUL_IT_BUSY=sip:busy@pbx.example.com     # optional
pytest tests/integration -v
```

Everything runs in CI (`.github/workflows/ci.yml`).

## Demo mode for development

`--demo` exercises every frontend path without a network. Prefer adding demo behaviour to `core/demo.py` over mocking, so that new features can be tested end to end in unit tests and in the scenario smoke run.

## Architecture rules

These are not negotiable (see [docs/architecture.md](docs/architecture.md)):

1. `core/` must never import from `gui/` or `cli/`.
2. `gui/` and `cli/` are interchangeable frontends and never import each other.
3. Core-to-frontend communication goes through the `EventBus`. Frontends call core methods for actions.
4. **All PJSIP calls and pj object lifetimes stay on the SIP worker thread.** Use `worker.call/submit/call_later`. Never delete a pj object inside its own callback, and never block inside an event handler.
5. No hard-coded SIP URIs, passwords or server addresses: configuration is file-based.
6. Never crash on SIP errors. Catch them, log them, and surface them as `EventType.ERROR` or a `PhoneSimulError` subclass.
7. New config fields need a default, validation, and an entry in `docs/configuration.md`.

## Style

- Python 3.10+, type hints on public functions, docstrings on public classes and methods.
- Ruff (line length 110). UTF-8, LF line endings (enforced by `.gitattributes`); YAML with 2-space indentation.
- Keep CLI output split: results to stdout, human messages and logs to stderr.

## Pull request checklist

- [ ] `ruff`, `mypy` and `pytest tests/unit` pass
- [ ] `phonesimul --demo scenario scenarios/` passes
- [ ] New behaviour has unit tests (demo backend where possible)
- [ ] Docs updated (configuration, CLI, scenarios, edge cases) and a `CHANGELOG.md` entry added
- [ ] No secrets, real phone numbers or customer hostnames in code, configs, tests or traces
- [ ] Exit codes and report formats unchanged, or the change is documented as breaking

## License

By contributing you agree that your contributions are licensed under GPL-3.0-or-later.
