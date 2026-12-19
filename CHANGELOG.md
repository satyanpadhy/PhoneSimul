# Changelog

This project follows [Semantic Versioning](https://semver.org/).

## [Unreleased]

### Fixed
- **WAV playback, recording and in-band DTMF stopped after hold/resume** (or any re-INVITE that restarts the media stream). The call gets a new conference-bridge port, and the player, recorder and tone generator are now reconnected to it. Found with the new `scenarios/test-pbx/echo_audio_hold.yaml` on Asterisk.
- **GUI status bar stayed at "No registrations"** when an account registered before the window was ready (slow start-up; failed the GUI test on macOS CI). The window now shows registrations that completed before it opened.
- **SIP trace files on Windows** (`--trace-file`, `logging.sip_trace_file`, GUI "Save...") had a blank line after every header: SIP's CRLF line ends were written as `\r\r\n`.
- **CI**: the demo smoke test ran the test-PBX scenario, which needs a real PBX (moved to `scenarios/test-pbx/`); the `pjsip` job lacked Qt's system libraries, which pytest-qt loads at start-up.
- **PDD and setup time** are now measured from the moment the INVITE is sent, not from when the call object was created. Local work before the INVITE was counted as post-dial delay: the first SRTP call of a process (libsrtp start-up) showed about 900 ms instead of 15 ms, and queued load-test calls were inflated too.
- **Test PBX**: the menu's echo test (option 3) never echoed, because extension 600 plays a 22-second prompt first. It now calls the new extension 601.
- **Test PBX**: `install.sh` no longer prints a procps warning ("screen size is bogus") when run from `wsl.exe`.

### Added
- **IVR speech recognition** (offline, optional): scenarios can check what the IVR actually says.
  - `record_start` gains `transcribe: true`; `record_stop` then transcribes the recording with [Vosk](https://alphacephei.com/vosk/) and saves the text next to the WAV;
  - new step `expect_speech` (`contains`, `exact` or `fuzzy` matching, numbers spelled out so `press 1` matches `press one`) and assertion `speech_contains`; transcripts appear in the JSON report;
  - `pip install "phonesimul[speech]"`, then `phonesimul speech download-model` (about 50 MB, English) and `phonesimul speech status`; `speech.model_path` in the config or `PHONESIMUL_SPEECH_MODEL` selects another model;
  - audio never leaves the machine. The packaged `.exe` does not bundle Vosk;
  - example: `scenarios/test-pbx/ivr_speech.yaml`.
- **Voice-quality metrics**: every answered call now records received packet loss, jitter (mean/max), RTT (when RTCP measures it) and an estimated MOS (simplified ITU-T G.107 E-model, codec-aware), from PJSIP's RTP/RTCP stream statistics.
  - `call.quality` / `call.sample_quality()` in the API, a `quality` object in `--json` output;
  - load tests report MOS, loss and jitter distributions (text, JSON, CSV, per-call CSV) and gain `--min-mos` and `--max-packet-loss` CI thresholds (also in profiles);
  - scenario assertions `min_mos`, `max_packet_loss_pct`, `max_jitter_ms`, with the example `scenarios/voice_quality.yaml`;
  - the GUI shows a live line under the call timer (`MOS 4.4 · loss 0% · jitter 1.2 ms`), refreshed every 3 s;
  - the estimate comes from network impairments only, not a listening test. Demo mode reports a simulated clean network.
- **Test PBX**:
  - TLS on port 5061 (TLS 1.2, self-signed certificate regenerated when the WSL address changes; `start-test-pbx.ps1` copies it to `configs/test_pbx_ca.pem`);
  - extension 1003, which requires SRTP (SDES);
  - number 601, an echo without a prompt;
  - `install.sh --check`, which `start-test-pbx.ps1` uses to reinstall the Asterisk configs when they change;
  - `scenarios/test-pbx/`: the IVR scenario (moved from `scenarios/test_pbx_ivr.yaml`) and a new echo, recording and hold scenario. Menu option 5 runs both.
- **README**: badges, a screenshot, install-from-GitHub steps, the test PBX, a "Make it your own" guide, tested platforms, and where to get help. Issue templates, project URLs, and private vulnerability reporting in `SECURITY.md`.
- Verified on real PJSIP 2.15.1 against the test PBX: WAV playback and recording (CLI, scenario steps, `listen`, load tests), hold/resume, blind and attended transfer, TCP, TLS with certificate verification (Linux build), and SRTP over UDP and TLS.

## [0.2.0] - 2026-12-10

A production-readiness overhaul. Read the **Breaking** section and [docs/installation.md](docs/installation.md#5-upgrading-from-01) before upgrading.

### Added
- **Local test PBX** (`deploy/test-pbx/`): Asterisk with extensions 1001 and 1002, plus echo, IVR, silent-sink, busy and congestion numbers. Set it up with one command on Windows (WSL: `start-test-pbx.ps1`) or Linux (`install.sh`). Also added: `scenarios/test_pbx_ivr.yaml`, and `configs/my_pbx.yaml` as a starting point for a real PBX.
- **`PhoneSimul Test Menu.cmd`**: double-click to start the test PBX and run checks from a numbered menu. For scripted runs: `menu.ps1 -Run A` runs all quick checks, and the exit code is the number of failures.
- **SIP worker thread**: a single thread owns PJSIP, the stack is polled, and commands and timers are marshalled to it. This removes thread-registration crashes, GIL deadlocks and GC aborts.
- **Shared call/account model** (`BaseCall`/`BaseAccount`) with metrics (PDD, setup, duration) and blocking helpers: `wait_for_answer`, `wait_for_state`, `wait_until_ended`, `wait_for_dtmf`, `wait_for_audio`, `wait_for_silence`, `wait_for_playback`.
- **Incoming calls**: answer, reject, ring timeout and per-account policy (`ring`, `answer`, `reject`), with auto-answer media (play, record, max duration).
- **Custom headers**:
  - per-method rules (`INVITE`, `REGISTER`, `BYE`, `REFER`, `INFO`, `RESPONSE`, `*`), and global < account < per-call layering;
  - new variables (`TIMESTAMP_MS`, `ISO_TIME`, `RANDOM_NUM`, `RUN_ID`, `HOSTNAME`, `CALLER_URI`, `CALLEE_URI`, `ACCOUNT`, `CALL_INDEX`), `${NAME:-fallback}`, `${ENV:VAR}` and `$${` escaping;
  - header validation;
  - SDP attributes (session and audio level) and a custom multipart INVITE body.
- **Media**: WAV injection and recording on PJSIP calls, WAV validation, sound-device selection by name, null-device fallback, in-band DTMF, and DTMF via SIP INFO carrying custom headers.
- **Transfers**: attended transfer (`transfer_attended`), incoming REFER handling, transfer status events.
- **Scenarios**:
  - a validated schema with call labels (multi-call), 21 step types including `wait_for_incoming`, `wait_for_silence`, `wait_for_dtmf`, `transfer`, `wait_for_hangup` and `assert`;
  - assertions on headers, bodies, messages, DTMF, PDD and setup time;
  - negative tests (`expect`, `expect_code`), `vars` / `--var`, tags, `--repeat`, `--fail-fast`, `--validate-only`;
  - JSON and JUnit reports.
- **Load test engine**: token-bucket pacing, ramp-up, concurrency cap, hold and jitter, setup timeout, percentiles (p50/p90/p95/p99), response-code and failure breakdowns, per-call CSV, YAML profiles, CI thresholds (`--min-success-rate`, `--max-pdd-p95`, `--max-failure-rate`) and progress output.
- **CLI commands**: `register` (`--watch`), `listen` (UAS), `devices`, `config init|validate|show`, `version`. Also `call --expect-code`, `--json`, `--record`, `--play-audio` and `--no-audio`.
- **Configuration**: transports list (UDP/TCP/TLS, IPv6, bind/public address), NAT (STUN list, TURN, ICE, rewrite options, keep-alive), RTP port range, codec exclusivity, session timers, PRACK, logging section, plugin settings.
- **Secrets**: `password_env`, `password_file`, `password_keyring`.
- **Logging**: JSON log format, rotating log files, SIP trace file.
- **Registration backoff**: exponential with jitter; retries stop after repeated auth failures.
- **Demo backend rewritten** to be event-driven: failure codes by number, `noanswer`/`slow`/`short`/`echo`, synthetic IVR prompts, incoming calls, transfers, recordings.
- **GUI**:
  - incoming-call banner, menu bar, status bar;
  - account edit/remove with keyring storage;
  - Play WAV and Record, Hang Up All, Simulate Incoming Call (demo);
  - SIP trace filter, pause and save;
  - errors shown instead of crashing.
- **Plugins**: wired into the app; `configure(settings)`, entry-point discovery, `plugins.allow`. The example plugins were rewritten to actually work.
- **Deployment and docs**: Dockerfile, docker-compose, CI and release workflows, `scripts/config_site.h` for high call limits, and full documentation in `docs/`.

### Changed
- STUN/ICE are **off** by default, and SRTP defaults to `disabled`.
- `engine.log_level` and `console_log_level` default to 3.
- Config search order: `--config`, `$PHONESIMUL_CONFIG`, `./phonesimul.yaml`, `~/.phonesimul/config.yaml`, defaults.
- Relative paths in configs resolve against the config file's folder.
- `phonesimul COMMAND` runs the CLI directly; `--cli` is still accepted.
- Reports and machine-readable output go to stdout, and logs and progress to stderr.
- `make_call` raises `CallError`/`EngineUnavailableError` instead of returning `None`.
- PJSIP is pinned to 2.15.1 in the build scripts.

### Fixed
- Load test calls were never hung up. `--max-calls` was treated as concurrency, PDD was measured from the test start, and failure counts were overwritten.
- `--play-audio`, `--record` and the scenario steps `play_audio`, `record_*` and `wait_for_audio` were no-ops.
- Account custom headers leaked onto other accounts' calls.
- `${CALLER_NUMBER}` and `${CALL_ID}` were never populated.
- `ws`/`wss` were accepted in config but crashed at transport creation (now rejected: PJSIP has no WebSocket transport).
- NAT, echo-cancellation and jitter-buffer settings were ignored.
- PJSIP exceptions from call operations could crash the GUI.
- Unregistration was reported as registered.
- Unknown scenario assertions silently passed.
- Found by running against a real PJSIP 2.15.1 build:
  - Headless (`null_audio`) calls stopped sending RTP after one second, because PJSIP auto-closed the null sound device that clocks the media. RFC 2833 DTMF, WAV playback and audio-level detection were lost. The null device now stays open.
  - PJSIP's start-up log went to stdout and corrupted `--json` and CSV output. `phonesimul version` printed about 20 lines of it.
  - RTP port retries (several instances on one host) were logged as errors. They are now debug lines.
  - `listen --demo` with `--duration` could crash its simulated-caller thread at shutdown.
  - Audio levels were always 0 on real PJSIP, so `wait_for_audio` and `wait_for_silence` could never work. Three causes:
    - pjsua2 names levels from the conference bridge's side, so `getRxLevel()` is the audio *we* send;
    - its levels are 0–100 %, not 0–255;
    - headless calls were connected to nothing, and the bridge only meters ports that send audio somewhere.

    PhoneSimul now reads `getTxLevel()`, scales it to 0–255, and connects headless calls to the null device when a level is first requested.
  - Choosing a sound device by name (`media.capture_device` / `playback_device`) failed with a `TypeError`: `AudioDevInfo.id` is an opaque SWIG pointer, not an int. Reading it also printed "swig/python detected a memory leak" on every exit.
- Found by building on Linux (WSL Ubuntu 24.04):
  - `scripts/config_site.h` set 4096 socket handles, which is more than glibc's fixed `FD_SETSIZE` of 1024. The build failed, and so would the Docker image. Linux builds now use the `epoll` I/O queue (`--enable-epoll`, `PHONESIMUL_EPOLL`). `select()` builds such as macOS use 1024.
  - `build_pjsip.sh` overrode SWIG's flags and dropped `-c++`; a silent fallback hid this.
  - `build_pjsip.sh` linked shared libraries that only root installed, so a normal user's virtualenv could not import `pjsua2`. The module is now linked statically and is self-contained.
- The Docker image could not build. The `config_site.h` socket limit was too high (fixed with epoll), and PJSIP's `make` needed setuptools, which `python:3.12-slim` no longer ships. Verified: the image builds (297 MB) and passes register, call, DTMF, busy, IVR-scenario and 100-call load-test checks against the test PBX, with a clean `docker stop`.
- `pyproject.toml` used the license format that setuptools deprecates on 2027-02-18. It now uses an SPDX string.
- `scripts/build_pjsip.ps1` could not build on Windows:
  - it picked the VS 2005 solution (`vs8` sorts after `vs14`);
  - it used the hard-coded VS 2015 toolset;
  - it built the `/MT` configuration, which can't be linked into Python;
  - it ran PJSIP's make-only `setup.py`;
  - PowerShell split SWIG's `-I` arguments.

  All five are fixed, and the module is now linked by the new `scripts/pjsua2_setup_win.py`.

### Breaking
- Unknown config keys are now errors.
- `${CALLEE_NUMBER}` / `${CALLER_NUMBER}` are now user parts only; use `${CALLEE_URI}` / `${CALLER_URI}` for full URIs.
- `nat.stun_server` became `nat.stun_servers` (a string is still accepted). Account `custom_headers` became `headers` (still accepted).
- The GUI requires the `gui` extra (`pip install ".[gui]"`).
- Plugins receive `initialize(event_bus, app)`, where `app` is the `PhoneSimulApp`, not the engine.
- `wait_for_audio` returns once audio is detected instead of sleeping for `duration` (`duration` is now an alias for `timeout`).

## [0.1.0]
- Initial prototype: GUI softphone, CLI `call`/`scenario`/`loadtest`, header templating, demo mode.
