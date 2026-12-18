# CLI usage

```
phonesimul [GLOBAL OPTIONS] COMMAND [OPTIONS] [ARGS]
```

`phonesimul` with no command opens the GUI. With a command it runs the CLI. The older `phonesimul --cli COMMAND ...` form also works.

## Output and signals

- **stdout** carries results only: reports (`--report-format json|csv|junit` without `--report-file`), `call --json`, `listen` events, the `register` table and `devices`.
- **stderr** carries logs, progress lines and human-readable messages.

So `phonesimul loadtest ... --report-format json > run.json` produces clean JSON.

Signals:

- **SIGINT (Ctrl+C) and SIGTERM** (`docker stop`, systemd, Kubernetes) stop gracefully: calls are hung up, accounts unregister, and reports are still written.
- **A second Ctrl+C** exits immediately with code 130.

## Exit codes

| Code | Meaning |
|---|---|
| 0 | Success |
| 1 | Test failed: call not answered, assertion failed, threshold missed, unexpected response |
| 2 | Usage error: bad option, invalid config or scenario, unknown account, missing password variable |
| 3 | PJSIP bindings missing or SIP stack failed to start (port in use, TLS init, ...) |
| 4 | `register`: at least one account failed to register |
| 130 | Interrupted |

## Global options

| Option | Meaning |
|---|---|
| `-c, --config FILE` | Config file (also `$PHONESIMUL_CONFIG`). See [configuration.md](configuration.md) for the search order |
| `--demo` | Use the simulated SIP peer: no PJSIP or server needed |
| `--log-level debug\|info\|warning\|error` | Log level (overrides `logging.level`) |
| `--log-format text\|json` | Log line format |
| `--log-file FILE` | Also log to a rotated file |
| `--trace-file FILE` | Write every SIP message to FILE (also enables capture during load tests) |
| `-v, --verbose` / `-q, --quiet` | Shortcuts for DEBUG / WARNING |
| `--version`, `-h, --help` | |

Global options go **before** the command: `phonesimul --demo -q call 2000`.

## register

Registers accounts and reports the result.

| Option | Default | Meaning |
|---|---|---|
| `-a, --account ID` | all | Repeatable |
| `--timeout S` | 10 | Seconds to wait for each result |
| `--watch` | off | Stay registered and print every change until Ctrl+C (soak / monitoring) |

```bash
phonesimul register                       # exit 0 or 4
phonesimul register -a main -a backup --watch
```

Accounts with `register_on_start: false` are registered when selected here.

## call

Makes one call. `TARGET` is a SIP URI, or just a number or user, which is dialled at the account's domain (`1000` becomes `sip:1000@<domain>`).

| Option | Default | Meaning |
|---|---|---|
| `-a, --account ID` | first | Account to call from |
| `-H, --header 'Name: value'` | | INVITE header, templated, repeatable |
| `-d, --duration S` | 0 | Hang up after S seconds once answered (0 = until Ctrl+C or the far end hangs up) |
| `--timeout S` | 30 | Give up (CANCEL) if not answered |
| `--dtmf DIGITS` | | Send after answer |
| `--dtmf-delay S` | 2 | Wait before sending DTMF |
| `--dtmf-method` | auto | `auto`, `rfc2833`, `sip_info`, `inband` |
| `--play-audio FILE` | | WAV to play into the call |
| `--record FILE` | | Record the far end to a WAV |
| `--expect-code N` | | Succeed only if the final response is N (e.g. 486 for a negative test) |
| `--no-audio` | off | Do not use the sound card |
| `--json` | off | Print the call result as JSON on stdout |

```bash
phonesimul call sip:8001@pbx.example.com -H 'X-Run: ${RUN_ID}' --dtmf 1 --dtmf-delay 5 -d 20
phonesimul call 486 --expect-code 486                # exits 0 when the far end is busy
phonesimul call 1000 -d 3 --no-audio --json > call.json
```

The `--json` output contains `id`, `direction`, `account`, `remote_uri`, `sip_call_id`, `state`, `status_code`, `reason`, `started_at`, `pdd_ms`, `setup_ms`, `duration_s` and `dtmf_received`.

## scenario

Runs YAML scenarios. See [scenarios.md](scenarios.md) for the format. `PATHS` are files or directories; directories run their `*.yaml`/`*.yml` files (non-recursive, sorted). Every file is validated before any call is made.

| Option | Default | Meaning |
|---|---|---|
| `--var NAME=VALUE` | | Override a scenario variable, repeatable |
| `--repeat N` | 1 | Run each scenario N times |
| `--fail-fast` | off | Stop at the first failure |
| `--tag TAG` | | Only run scenarios having this tag, repeatable |
| `--report-format text\|json\|junit` | text | Report format |
| `--report-file FILE` | stdout | Write the report here (the text summary still goes to stderr) |
| `--validate-only` | off | Check the files and exit without making calls |
| `--audio` | off | Use the sound card so you can hear the IVR (default is headless) |

```bash
phonesimul scenario scenarios/ --tag smoke --var HOST=pbx.example.com \
    --report-format junit --report-file results/junit.xml
phonesimul scenario scenarios/ivr_test.yaml --repeat 20 --fail-fast
```

## loadtest

Generates bulk calls. See [load_testing.md](load_testing.md). `TARGETS` are dialled round-robin and templated per call.

| Option | Default | Meaning |
|---|---|---|
| `--profile FILE` | | YAML profile; options given on the command line override it |
| `--rate CPS` | 1 | Calls per second (fractions allowed: 0.2 = one call every 5 s) |
| `--max-calls, --total N` | 10 | Calls to attempt (0 = unlimited, bounded by `--duration`) |
| `--concurrency N` | min(total, rate x (hold+jitter+5) + 1) | Max simultaneous calls |
| `--duration S` | 60 | Seconds of call generation (0 = until `--max-calls`) |
| `--hold S` | 5 | Seconds each answered call stays up |
| `--hold-jitter S` | 0 | Random +/- seconds added to `--hold` |
| `--setup-timeout S` | 30 | Max seconds from INVITE to answer; then CANCEL and count as timeout |
| `--ramp-up S` | 0 | Seconds to reach the full rate |
| `-a, --account ID` | first | Account |
| `-H, --header` | | INVITE header, templated per call |
| `--dtmf DIGITS` | | Sent 0.5 s after each answer |
| `--play-audio FILE` | | WAV looped into each call |
| `--report-format text\|json\|csv` | text | Report format |
| `--report-file FILE` | stdout | Report destination |
| `--calls-csv FILE` | | One row per call |
| `--progress-interval S` | 5 | Progress lines on stderr (0 = off) |
| `--min-success-rate PCT` | | Exit 1 if the success rate is lower |
| `--max-pdd-p95 MS` | | Exit 1 if p95 post-dial delay is higher |
| `--min-mos MOS` | | Exit 1 if the average estimated MOS (1-4.5) is lower |
| `--max-packet-loss PCT` | | Exit 1 if the average received packet loss is higher |
| `--max-failure-rate PCT` | 0 (off) | Abort the run once failures exceed PCT (checked after 20 completed calls) |
| `--trace / --no-trace` | off | Capture SIP messages (CPU cost at scale) |

```bash
phonesimul loadtest "sip:9${CALL_INDEX}@pbx.example.com" --rate 10 --max-calls 1000 \
    --concurrency 200 --hold 30 --hold-jitter 5 --ramp-up 30 \
    --report-format json --report-file results/run.json --calls-csv results/calls.csv \
    --min-success-rate 99 --max-pdd-p95 3000
phonesimul --demo loadtest --profile profiles/load_test.yaml --rate 20
```

## listen

Answers incoming calls as a UAS: an IVR stand-in, a test peer, or a load-test sink. It runs until Ctrl+C, SIGTERM or `--duration`.

Without `--account`, it binds `--transport`/`--port` and answers anything sent to that socket (no registration). With `--account`, it registers that account and answers its calls.

| Option | Default | Meaning |
|---|---|---|
| `-a, --account ID` | | Receive on a registered account |
| `--port N` | 5060 | Local SIP port (without `--account`) |
| `--transport udp\|tcp\|tls` | udp | |
| `--bind ADDR` | all | Local address to bind. Without it, the socket listens on all interfaces and the local URI uses the machine's primary IP |
| `--user NAME` | phonesimul | User part of the local URI |
| `--answer / --ring` | answer | Auto-answer, or only send 180 Ringing (with `--ring`, calls ring until the caller gives up: useful to test no-answer handling) |
| `--reject CODE` | | Reject every call with CODE (300-699) |
| `--answer-delay S` | 0 | Ring before answering |
| `--play-audio FILE` | | WAV played to callers |
| `--loop / --no-loop` | loop | Loop `--play-audio` |
| `--record-dir DIR` | | Record every call (`<timestamp>_call<N>.wav`) |
| `--max-duration S` | 0 | Hang up after S seconds |
| `--max-calls N` | 32 | Concurrent call limit (extra callers get 486) |
| `--duration S` | 0 | Exit after S seconds (0 = forever) |
| `--events text\|json` | text | Event lines on stdout (`incoming`, `answered`, `dtmf`, `ended`) |
| `--demo-interval S` | 5 | With `--demo`: seconds between simulated incoming calls |

```bash
phonesimul listen --port 5070 --play-audio prompts/welcome.wav --max-duration 60
phonesimul listen --reject 503 --events json
phonesimul -c configs/example_account.yaml listen -a testuser --answer-delay 2 --record-dir rec/
```

## devices

Lists audio devices. The names are what `media.capture_device` and `media.playback_device` match (case-insensitive substring).

## config

| Command | Meaning |
|---|---|
| `config init [PATH] [--force]` | Write a starter config (default `~/.phonesimul/config.yaml`) |
| `config validate [PATH]` | Validate the file, and check that password sources and `invite_body.file` resolve. Exit 2 if invalid |
| `config show` | Print the effective config with passwords masked |

## version

Prints the PhoneSimul and PJSIP versions, or says that PJSIP is not installed.
