# PhoneSimul

[![CI](https://github.com/satyanpadhy/PhoneSimul/actions/workflows/ci.yml/badge.svg)](https://github.com/satyanpadhy/PhoneSimul/actions/workflows/ci.yml)
[![License: GPL-3.0-or-later](https://img.shields.io/badge/license-GPL--3.0--or--later-blue.svg)](LICENSE)
![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue.svg)
![Platforms](https://img.shields.io/badge/platform-Windows%20%7C%20Linux%20%7C%20Docker-lightgrey.svg)

**An open-source SIP softphone for telecom developers and testers.** It is a desktop phone you can hear IVRs with, a scriptable test runner, and a load generator, and it can inject any custom SIP header into any message it sends.

![PhoneSimul during a call: dial pad on the left, SIP trace on the right showing the INVITE with the custom headers X-Tenant-ID and X-Test-Run highlighted](docs/images/gui-call-trace.png)

*A call in demo mode. The INVITE carries the custom headers from the Headers tab; `X-Test-Run` was filled in from the `${RUN_ID}` template.*

## Why

Teams that build on SIP have to prove their business logic works against real signalling. The usual tools each leave a gap:

- **Commercial softphones**: you cannot add the custom headers your platform expects from the A-party (e.g. `X-Tenant-ID`, `P-Asserted-Identity`, routing tags), and feature requests take months or never happen.
- **SIPp**: flexible but command-line only, XML-scripted, and you cannot *hear* an IVR announcement while the test runs.

PhoneSimul covers both: a GUI softphone for exploratory and IVR testing, plus a headless CLI with the same features for automation, CI and load testing.

## Features

| Area | What you get |
|---|---|
| Softphone | Register (multiple accounts), call, answer/decline, hold, mute, blind/attended transfer, DTMF (RFC 2833, SIP INFO, in-band), call history, SIP trace with filtering |
| Custom headers | Global, per-account and per-call headers for INVITE, REGISTER, BYE, REFER, INFO and responses; `${TEMPLATE}` variables; extra SDP attributes; custom multipart INVITE body |
| IVR testing | Hear prompts live; scripted `wait_for_audio` / `wait_for_silence`; WAV injection; call recording; DTMF capture |
| Scenarios | Validated YAML test flows with multi-call support, header/body/SDP assertions, negative tests, JUnit/JSON reports |
| Load testing | Paced call generation (rate, ramp-up, concurrency cap, hold time), PDD/setup percentiles, response-code breakdown, CI thresholds |
| UAS mode | `listen` answers, rejects or plays audio to incoming calls: an IVR stand-in or a load-test sink |
| Production | Strict config validation, secrets from env/file/OS keyring, JSON logs, SIP trace files, graceful SIGTERM, stable exit codes, Docker image |
| Extensible | Python plugins (directories or pip entry points), custom template variables |
| Demo mode | A simulated SIP peer: every feature works with no PJSIP and no server (`--demo`) |

## Install

You need Python 3.10 or later and Git. PhoneSimul is not on PyPI yet, so install it from a checkout:

```bash
git clone https://github.com/satyanpadhy/PhoneSimul.git
cd PhoneSimul
python -m venv .venv
source .venv/bin/activate            # Windows: .venv\Scripts\activate
pip install ".[gui]"                 # desktop softphone (adds PySide6)
```

| Command | Gives you |
|---|---|
| `pip install .` | Headless CLI only, for servers, containers and CI (no Qt) |
| `pip install ".[gui]"` | The desktop softphone as well |
| `pip install ".[all]"` | GUI plus OS keyring support for passwords |
| `pip install -e ".[dev,gui]"` | Development: tests, linters, editable install |

Without anything else, PhoneSimul runs in **demo mode** (below). Real SIP traffic also needs the PJSIP Python bindings (`pjsua2`), which you build once:

- **Linux / macOS:** `bash scripts/build_pjsip.sh` (about 3 minutes; no root needed).
- **Windows:** `powershell -ExecutionPolicy Bypass -File scripts\build_pjsip.ps1` (about 10 minutes; needs the free Visual Studio Build Tools and SWIG, no admin rights).
- **Docker:** `docker build -t phonesimul .` builds an image with everything included.

Step-by-step instructions for each platform: [docs/installation.md](docs/installation.md).

## 60-second demo (no PJSIP, no server)

```bash
phonesimul --demo                                              # GUI with a simulated far end
phonesimul --demo call 2000 -H 'X-Test: ${RANDOM_UUID}' -d 5   # one call from the CLI
phonesimul --demo scenario scenarios/                          # run the example test scenarios
phonesimul --demo loadtest "sip:echo@demo.phonesimul" --rate 10 --max-calls 100 --hold 2
```

In demo mode, numbers starting with `486` are busy, `404` are not found, `echo` echoes your DTMF back, and anything else answers after about 2 seconds. Details: [docs/quickstart.md](docs/quickstart.md).

## No PBX? Use the bundled test PBX

`deploy/test-pbx/` sets up a small Asterisk PBX on your own machine (inside WSL on Windows), so you can try real SIP calls without access to a phone system. It has two extensions, echo numbers, an IVR, busy and congestion numbers, TLS and an SRTP-only extension.

- **Windows:** double-click `PhoneSimul Test Menu.cmd`. It installs and starts the PBX and opens a menu of ready-made checks.
- **Linux:** `sudo bash deploy/test-pbx/install.sh`.

Details and the list of numbers: [deploy/test-pbx/README.md](deploy/test-pbx/README.md).

## First real call

```bash
phonesimul config init                     # writes ~/.phonesimul/config.yaml
# edit the account (sip_uri, auth_username); keep the password out of the file:
export PHONESIMUL_PASSWORD='secret'        # PowerShell: $env:PHONESIMUL_PASSWORD = 'secret'
phonesimul config validate
phonesimul register
phonesimul call 1000 -H "X-Tenant-ID: acme" -d 10
```

`configs/my_pbx.yaml` is a commented starting point for your own PBX: fill in four values and go.

## Make it your own

PhoneSimul is meant to be adapted to your platform, mostly without touching its code:

| You want to | Use | Guide |
|---|---|---|
| Send the headers your platform expects (tenant IDs, routing tags, `P-Asserted-Identity`, ...) | `headers:` in the config (global, per account, per call), `-H` on the CLI, or the GUI's Headers tab. Values can use templates like `${RUN_ID}` or `${CALLEE_URI}` | [Custom headers](docs/custom_headers.md) |
| Add SDP attributes or a custom INVITE body | `sdp_attributes:` and `invite_body:` | [Custom headers](docs/custom_headers.md) |
| Script a call flow and check the result (IVR menus, transfers, negative tests) | A YAML scenario: copy one from `scenarios/` | [Scenarios](docs/scenarios.md) |
| Run it in CI | `phonesimul scenario ... --report-format junit`; exit codes are stable | [Scenarios](docs/scenarios.md#reports) |
| Load test your platform | `phonesimul loadtest` or a profile in `profiles/` | [Load testing](docs/load_testing.md) |
| Add your own behaviour (new template variables, react to call events, auto-actions) | A Python plugin; two examples are in `src/phonesimul/plugins/examples/` | [Plugin development](docs/plugin_development.md) |
| Change the code itself | Fork the repository; the architecture guide explains the layers | [Architecture](docs/architecture.md), [Contributing](CONTRIBUTING.md) |

## Tested platforms

| Platform | Status |
|---|---|
| Windows 11, Python 3.14, PJSIP 2.15.1 | Verified against the bundled Asterisk test PBX: registration, calls, DTMF (RFC 2833 and SIP INFO), IVR scenarios, WAV playback and recording, hold/resume, blind and attended transfer, UDP, TCP, SRTP, `listen`, load tests up to 100 concurrent calls. TLS needs a PJSIP build with OpenSSL (`OPENSSL_DIR`) |
| Ubuntu 24.04 (WSL), PJSIP 2.15.1 | Verified: registration, calls, DTMF, IVR scenarios, `listen`, load tests, TLS with certificate verification, SRTP over TLS |
| Docker (`python:3.12-slim`) | Verified: registration, calls, DTMF, IVR scenarios, `listen`, load tests, clean shutdown on `docker stop` |
| macOS | Should work (the build script supports it), but not tested yet. Reports welcome |
| Real PBXs and SBCs | Not yet tested beyond Asterisk. Please open an issue with what you tried |

## Documentation

| Document | Contents |
|---|---|
| [Installation](docs/installation.md) | Python package, PJSIP build per OS, Docker, binaries, upgrading from 0.1 |
| [Quick start](docs/quickstart.md) | Demo walkthrough, first account, first scenario, first load test |
| [Configuration](docs/configuration.md) | Every config field, search order, secrets, TLS/SRTP/NAT examples |
| [Custom headers](docs/custom_headers.md) | Header layering, methods, template variables, SDP attributes, bodies |
| [CLI usage](docs/cli_usage.md) | Every command and option, exit codes, output streams, signals |
| [Scenarios](docs/scenarios.md) | Scenario schema, steps, assertions, reports, CI integration |
| [Load testing](docs/load_testing.md) | Pacing model, metrics, thresholds, scaling beyond 31 calls |
| [IVR testing](docs/ivr_testing.md) | Audio detection, DTMF methods, WAV playback, recording |
| [Deployment](docs/deployment.md) | Docker, systemd, Kubernetes, CI runners, networking, hardening |
| [Plugin development](docs/plugin_development.md) | Plugin API, events, threading rules, packaging |
| [Architecture](docs/architecture.md) | Layers, SIP worker thread, call lifecycle, event reference |
| [Troubleshooting](docs/troubleshooting.md) | Symptoms, causes and fixes |
| [Edge cases](docs/edge_cases.md) | Edge cases handled, and known limitations |
| [Changelog](CHANGELOG.md) / [Contributing](CONTRIBUTING.md) / [Security](SECURITY.md) | |

## Exit codes

| Code | Meaning |
|---|---|
| 0 | Success |
| 1 | The test ran and failed (call failed, assertion failed, threshold missed) |
| 2 | Bad arguments, invalid config or scenario file |
| 3 | PJSIP bindings missing or the SIP stack failed to start |
| 4 | Registration failed (`register`) |
| 130 | Interrupted (Ctrl+C / SIGTERM) |

## Project layout

```
src/phonesimul/
  app.py        PhoneSimulApp facade used by every frontend
  core/         SIP worker, engine (PJSIP), demo backend, calls, accounts, headers,
                config, media, load test engine, SIP message parsing (no UI imports)
  cli/          Click CLI, scenario engine, report formatting
  gui/          PySide6 desktop UI
  plugins/      plugin base class, loader, example plugins
  data/         packaged config template
configs/        example configurations (my_pbx.yaml: template for your own PBX)
scenarios/      example scenarios (all pass in --demo mode)
profiles/       example load test profile
scripts/        PJSIP build scripts, config_site.h, packaging
deploy/test-pbx local Asterisk test PBX and the Windows test menu
docs/           documentation
tests/          unit tests (no PJSIP needed) and integration tests
```

## Getting help and contributing

- **Questions, bugs and feature requests:** [open an issue](https://github.com/satyanpadhy/PhoneSimul/issues/new/choose). Include `phonesimul version`, your OS, and the command or scenario you ran. Remove passwords, real phone numbers and hostnames from configs and SIP traces first.
- **Security problems:** report them privately, as described in [SECURITY.md](SECURITY.md), not in a public issue.
- **Pull requests** are welcome: see [CONTRIBUTING.md](CONTRIBUTING.md) for the setup, checks and rules.

## License

GPL-3.0-or-later (required by PJSIP). See [LICENSE](LICENSE). You may use, modify and redistribute PhoneSimul; if you distribute a modified version, you must publish its source under the same licence.
