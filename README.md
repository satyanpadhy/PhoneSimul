# PhoneSimul

**An open-source SIP softphone for telecom developers and testers.** It is a desktop phone you can hear IVRs with, a scriptable test runner, and a load generator, and it can inject any custom SIP header into any message it sends.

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

```bash
pip install .            # headless CLI (servers, containers, CI): no Qt
pip install ".[gui]"     # desktop softphone (adds PySide6)
pip install ".[all]"     # GUI + OS keyring support
```

Real SIP traffic needs the PJSIP Python bindings (`pjsua2`). Build them with `scripts/build_pjsip.sh` (Linux/macOS) or `scripts/build_pjsip.ps1` (Windows), or use the Docker image, which has them built in. See [docs/installation.md](docs/installation.md).

## 60-second demo (no PJSIP, no server)

```bash
phonesimul --demo                                              # GUI with a simulated far end
phonesimul --demo call 2000 -H 'X-Test: ${RANDOM_UUID}' -d 5   # one call from the CLI
phonesimul --demo scenario scenarios/                          # run the example test scenarios
phonesimul --demo loadtest "sip:echo@demo.phonesimul" --rate 10 --max-calls 100 --hold 2
```

In demo mode, numbers starting with `486` are busy, `404` are not found, `echo` echoes your DTMF back, and anything else answers after about 2 seconds. Details: [docs/quickstart.md](docs/quickstart.md).

## First real call

```bash
phonesimul config init                     # writes ~/.phonesimul/config.yaml
# edit the account (sip_uri, auth_username); keep the password out of the file:
export PHONESIMUL_PASSWORD='secret'
phonesimul config validate
phonesimul register
phonesimul call 1000 -H "X-Tenant-ID: acme" -d 10
```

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
configs/        example configurations
scenarios/      example scenarios (all pass in --demo mode)
profiles/       example load test profile
scripts/        PJSIP build scripts, config_site.h, packaging
docs/           documentation
tests/          unit tests (no PJSIP needed) and integration tests
```

## License

GPL-3.0-or-later (required by PJSIP). See [LICENSE](LICENSE).
