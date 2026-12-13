# Edge cases

These are the edge cases identified during the 0.2 overhaul and how PhoneSimul handles each one, followed by the known limitations. Module names refer to `src/phonesimul/`.

## Configuration (`core/config.py`)

| Edge case | Handling |
|---|---|
| Typo in a key (`reg_expiry_sec`) silently ignored | Every model forbids extra keys. The error names the path, e.g. `engine.max_cals` (exit 2) |
| Relative paths break when run from another directory | TLS files, `password_file`, log/trace files, `invite_body.file`, plugin dirs and incoming `play_file`/`record_dir` resolve against the config file's folder; `~` and `$VARS` are expanded |
| URIs typed without a scheme, or malformed | `1001@pbx` becomes `sip:1001@pbx`. Invalid URIs are rejected at load time |
| Registrar or username left empty | When registering, the registrar defaults to the URI's domain (and port); `auth_username` and `id` default to the user part |
| Two accounts with the same id | Rejected; ids must be unique |
| Same transport type, port and address twice | Rejected |
| Several password sources set | Rejected (use exactly one) |
| `password_env` variable missing at runtime | Clear `ConfigError` naming the account and variable. `config validate` checks it up front |
| Plaintext password in a shared file | Warning logged. On POSIX, a second warning if the file is group/world readable |
| Partial write corrupts the config | `save_config` writes a temp file and renames it, with mode 600 on POSIX |
| File saved with a UTF-8 BOM (Windows editors) | Read as `utf-8-sig` |
| Empty file / non-mapping YAML | Empty means defaults; a list or scalar at the top level is a clear error |
| Config from a newer release | `config_version` higher than supported is rejected |
| `--account 1001` meant the id, not index 1001 | Ids and URIs are matched before numeric indexes |
| TURN configured without ICE | Rejected: TURN only works with `ice_enabled: true` |

## Registration (`core/account.py`)

| Edge case | Handling |
|---|---|
| Fleet of agents re-registering in lockstep after an outage | PJSIP's fixed retry is disabled. PhoneSimul retries with exponential backoff (1, 2, 4 ... capped at `reg_retry_max`) and plus or minus 20% jitter |
| Wrong credentials triggering fail2ban or lockout | After `reg_max_auth_failures` 401/403/407 responses, retries stop and an ERROR event explains why |
| Unregister reported as "registered" (200 OK, Expires: 0) | `is_registered` requires 2xx **and** `expires > 0` |
| Display names containing quotes or backslashes | Escaped and quoted in the identity URI |
| TCP/TLS account dialling URIs without `;transport=` (PJSIP_EUNSUPTRANSPORT) | `;transport=tcp|tls` is added to registrar, proxy and dialled URIs that lack one (`sips:` untouched) |
| Proxy without `;lr` falling back to strict routing | `;lr` is added to proxies |
| Account removed or edited while in a call | Its calls are hung up before the account is deleted |

## Call control (`core/call_base.py`, `core/call.py`, `app.py`)

| Edge case | Handling |
|---|---|
| PJSIP reuses call slot ids | Every call gets a stable process-wide `id` for events, history, reports and the registry |
| Dialling `1000`, `<sip:...>`, or input with spaces | A bare user is dialled at the account's domain; angle brackets are stripped; whitespace is rejected; `tel:` passes through |
| More calls than `engine.max_calls` | `make_call` raises a clear `CallError` before dialling. Incoming calls beyond the limit get 486 |
| `makeCall` fails synchronously (bad URI, no route) | The call is marked DISCONNECTED with the reason, removed from the registry, and `CallError` is raised |
| Deleting a pj.Call inside its own callback crashes PJSIP | The release happens on the next worker turn (`call_later(0)`) |
| Operations in the wrong state (hold before answer, answer an outgoing call, reject an answered call) | Rejected with a `CallError` that names the state |
| Hangup called twice, or after the far end hung up | No-op |
| Hangup meaning differs by state | BYE when answered, CANCEL when ringing out, a final response (default 603) when ringing in |
| Invalid DTMF digits, method or duration | Validated (`0-9*#A-D`, 40-5000 ms) before sending |
| Peer did not negotiate telephone-event | `auto` falls back to SIP INFO; `rfc2833` fails with an explanation |
| Forgotten or stuck calls on unattended systems | `engine.max_call_duration` hangs up answered calls after N seconds |
| Incoming call nobody answers | `ring_timeout` (default 60 s) rejects with 480 |
| Incoming call while shutting down | Rejected with 486 |
| Incoming REFER / Replaces creates a new call inside PJSIP | A wrapper is created for it and registered, so it is tracked and cleaned up |
| A plugin answers or rejects an incoming call inside its handler | The configured policy is skipped for that call |
| Auto-answer media requested before audio is up | Playback/recording starts only once the call is CONFIRMED **and** audio is active, whichever comes last |
| Successful transfer leaves our leg up | Hung up automatically (`hangup_after_transfer`) |

## Headers and templating (`core/headers.py`)

| Edge case | Handling |
|---|---|
| Header injection through values or variables (CR/LF/NUL) | Rejected at configuration, and re-checked after resolution. Bad headers are dropped and logged; the call proceeds |
| Duplicating stack-managed headers (Via, From, To, Call-ID, CSeq, Contact, Content-*, Max-Forwards, Route, Record-Route, compact forms) | Rejected |
| Invalid header names | Must be RFC 3261 tokens |
| Very large values | Limit of 4096 bytes per value |
| Global and per-call headers with the same name | The later layer replaces the earlier ones (case-insensitive) |
| Unknown `${VAR}` | Left in place and logged once per name (no log floods at load) |
| Need a literal `${...}` | `$${...}` |
| Missing variable needs a default | `${NAME:-fallback}` |
| SDP with LF instead of CRLF line endings | Line endings are preserved when attributes are inserted |

## Media and IVR (`core/media.py`, `core/call.py`)

| Edge case | Handling |
|---|---|
| Stereo / MP3 / 24-bit WAV failing mid-scenario | Validated before playback: RIFF/WAVE, mono, PCM16 or 8-bit A/u-law (WAVE_FORMAT_EXTENSIBLE understood, odd chunk padding handled), with an ffmpeg hint |
| Missing file | `MediaError` naming the path |
| Server or container with no sound card | Falls back to the null audio device with a warning |
| Device indexes change when headsets are plugged in | Devices are selected by **name** substring |
| Looping playback reporting "finished" every loop | End-of-file events are ignored for looping players |
| Recording to a missing folder / wrong extension | Folders are created; the path must end in `.wav`; templated names are allowed |
| Recording not finalized when the far end hangs up | Media is released on disconnect, which finalizes the file |
| Playback or recording with no audio stream (hold, media failure) | Clear error instead of a PJSIP failure |
| Level polling while the call ends | `wait_for_audio`/`wait_for_silence` return false on disconnect; a level query error reads as 0 |
| CLI calls taking over the speakers in automation | Scenarios and load tests use the null device; `call --no-audio` for ad-hoc calls |

## Load testing at scale (`core/loadtest.py`)

| Edge case | Handling |
|---|---|
| A call fails before its record is registered (event race) | Each launch runs on the SIP worker, so no event can interleave. Synchronous failures are counted explicitly |
| Generator stalls, then bursts many calls at once | The token bucket is capped at one second of credit |
| Far end slower than the rate | The hard `--concurrency` cap pauses launches instead of overrunning the stack |
| Unanswered calls hanging forever | `--setup-timeout` cancels them and counts them as `timeout` |
| Achieved calls/second diluted by drain time | `calls_per_second` uses the generation window only |
| Run never ends | Profile validation rejects `total: 0` with `duration: 0`. The drain phase is bounded, then all calls are hung up |
| Failing system under test wastes a long run | `--max-failure-rate` aborts after 20 completed calls |
| Memory growth over millions of calls | Per-call records are kept only when `--calls-csv` is requested; samples are compact float arrays |
| Trace parsing eats the CPU budget | SIP capture is off, PJSIP logs are capped at level 2, and null audio, 8 kHz and no echo canceller are forced |
| `max_calls` lower than the concurrency | Raised automatically to `concurrency + 4` |
| PJSIP compile-time limit (32 calls) | Startup error explains `PJSUA_MAX_CALLS` and points to `scripts/config_site.h` |
| Typos in a profile file | Unknown keys are rejected |

## Concurrency and threading (`core/worker.py`, `core/events.py`)

| Edge case | Handling |
|---|---|
| PJSIP called from unregistered threads, or GIL/library-lock deadlocks | One SIP worker thread owns PJSIP (`threadCnt = 0`). Everything else goes through `worker.call/submit` |
| A callback calls the public API (would deadlock waiting on itself) | Calls made on the worker thread run inline |
| RFC 2833 DTMF callback arrives on a PJSIP media thread | Handed to the worker with a non-blocking `submit` |
| An exception escaping into PJSIP's C++ | Every callback and the log writer catch and log everything |
| A failing event handler | Isolated and logged; other subscribers still run; the subscriber list is snapshotted, so subscribing during an emit is safe |
| A caller waiting forever on a stopped worker | Pending commands fail with `WorkerStoppedError`; `worker.call` has a timeout |
| GUI widgets touched from the SIP thread | Events are relayed through a queued Qt signal |
| Unbounded message buffers | Orphan buffer of 200 dialogs; at most 500 messages per call; GUI trace limited to 2000 messages |

## Shutdown and signals

| Edge case | Handling |
|---|---|
| `docker stop` / systemd / Kubernetes sends SIGTERM | Handled like Ctrl+C: calls hung up, accounts unregistered, reports written |
| User wants out immediately | A second Ctrl+C exits with 130 |
| Shutdown called twice, or after a failed start | Idempotent |
| PJSIP logging during `libDestroy` after the writer was freed | The log writer is released only after `libDestroy` |
| pj objects garbage-collected after `libDestroy` (process abort) | Calls are released on the worker before the endpoint is destroyed |
| Half-written report read by CI | Reports are written atomically (temp file + rename) |
| Scenario leaves calls up after a failure | Cleanup hangs up every call the scenario created, and restores the incoming policy |

## Scenarios (`cli/scenario.py`)

| Edge case | Handling |
|---|---|
| Typo in step 9 discovered after 8 calls | All files are fully validated before the first call |
| Step uses a call label that does not exist yet | Rejected at validation, with the step number |
| Scenario hangs on an unanswered wait | The scenario `timeout` watchdog caps every step's timeout |
| Bug or unexpected exception inside a step | That step fails with the exception text; the run continues to cleanup and reporting |
| `continue_on_failure` hides failures | The scenario still fails; only execution continues |
| Assertions skipped after an early failure | Assertions are always evaluated |
| `wait_for_incoming` catches an unrelated call | `from_pattern` filters callers; calls already claimed by another label are skipped |
| Negative tests | `expect: fail` / `expect_code` / `response_code` |

## Platform and environment

| Edge case | Handling |
|---|---|
| PJSIP not installed | Imports are optional. Commands exit 3 with build instructions; `--demo` works everywhere |
| No Qt on servers | PySide6 is an optional extra. The GUI prints the install hint |
| Port already in use | Error names the port and suggests `port: 0` |
| TLS transport fails | Error suggests checking the OpenSSL build and cert paths |
| Codec not in the build | Warning per codec; startup fails only if none of the listed codecs exist (and lists what does) |
| STUN unreachable | Ignored by default (`stun_ignore_failure`) |

## GUI (`gui/`)

| Edge case | Handling |
|---|---|
| A second call arrives during a call | Rejected with 486 and recorded as missed (call waiting is not supported) |
| SIP errors in actions | Shown in the status area and status bar; never an unhandled exception |
| Invalid config at startup | Error dialog; starts with defaults, and **never saves over the broken file** |
| PJSIP missing | Starts offline with an explanation; dialling shows the reason |
| Passwords typed into the account dialog | Stored in the OS keyring when available; otherwise written to the config file (mode 600 on POSIX), which triggers the plaintext-password warning on the next load |
| Invalid regex in the trace filter | Ignored until it becomes valid |

## Known limitations

- **No WebSocket (WS/WSS) transport.** PJSIP does not provide one; only UDP, TCP and TLS (IPv4 and IPv6).
- **ACK and CANCEL cannot carry custom headers.** The SIP stack builds them.
- **REGISTER header templates are resolved once**, when the account is created, not on every refresh.
- **The GUI handles one active call at a time.** The CLI, scenarios and load tests support many.
- **SHA-256 digest authentication** depends on the PJSIP version you build.
- **Demo mode simulates signalling only.** Audio levels are synthetic, and no RTP is sent.
- **The PJSIP code paths** (`core/engine.py`, `core/account.py`, `core/call.py`, `core/transport.py`) are written against the PJSUA2 API, but must be validated against a real PJSIP build in your environment. Run `tests/integration` with `PHONESIMUL_IT_CONFIG`, `PHONESIMUL_IT_TARGET` and optionally `PHONESIMUL_IT_BUSY` set.
- **Throughput is bounded by one Python thread** handling SIP events. Scale out across processes or hosts for very high call rates.
