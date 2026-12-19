# Scenarios

A scenario is a YAML file that describes a call flow (steps) and what must be true afterwards (assertions). Run scenarios with `phonesimul scenario FILES_OR_DIRS`.

Every scenario is **fully validated before anything is dialled**:

- unknown actions, fields or assertion types are errors;
- a step that uses a call label before a `call` or `wait_for_incoming` step created it is an error.

`phonesimul scenario --validate-only scenarios/` checks files without making calls. Validation errors exit with code 2.

## File format

```yaml
name: "IVR main menu"            # default: file name
description: "..."
tags: [ivr, smoke]               # select with --tag
account: main                    # account id, OR a config file (e.g. ../configs/ivr.yaml)
vars:                            # ${NAME} in targets, digits, file names, messages, headers
  HOST: pbx.example.com
timeout: 300                     # watchdog for the whole scenario (s)
steps:
  - action: call
    target: "sip:8001@${HOST}"
  - ...
assertions:
  - type: call_connected
```

| Key | Default | Meaning |
|---|---|---|
| `name` | file stem | Shown in reports |
| `description` | `""` | |
| `tags` | `[]` | Filter with `--tag` |
| `account` | first account | Account id used by `call` steps. If it ends in `.yaml`/`.yml`, it is a config file (relative to the scenario) loaded for this scenario |
| `vars` | `{}` | Variables. Override with `--var NAME=VALUE` |
| `timeout` | 300 | Scenario watchdog: steps are cut short when it expires |
| `steps` | required (at least 1) | |
| `assertions` | `[]` | Checked after the steps, even when a step failed |

Relative file paths in steps (`play_audio`, `record_start`) are resolved from the scenario file's folder. Scenarios run headless by default: the sound card is not used when running against real PJSIP. Add `--audio` to hear the far end on the configured devices while a scenario runs (useful when writing or debugging one).

## Call labels

Every step has `call:` (default `main`) naming the call it acts on. `call` and `wait_for_incoming` create a labelled call, and later steps refer to it. This lets one scenario drive several calls:

```yaml
steps:
  - {action: call, call: customer, target: "sip:queue@${HOST}"}
  - {action: call, call: agent, target: "sip:agent7@${HOST}"}
  - {action: transfer, call: customer, to_call: agent}     # attended transfer
```

## Common step fields

| Field | Default | Meaning |
|---|---|---|
| `action` | required | Step type |
| `call` | `main` | Call label |
| `description` | `""` | Free text |
| `continue_on_failure` | `false` | Keep going after this step fails. The scenario still fails |

## Steps

| Action | Fields (default) | Behaviour |
|---|---|---|
| `call` | `target` (required), `account`, `headers` ([]), `body` (null), `timeout` (30), `expect` (`answer`), `expect_code` | Dial and wait for an answer. `expect: fail` passes only if the call is **not** answered, `expect: any` accepts both outcomes. `expect_code` requires that final response code. `headers` items are `"Name: value"` (INVITE) or `{name, value, methods}`. `body` is `{content_type, content}` or `{content_type, file}` |
| `wait_for_incoming` | `timeout` (30), `answer` (true), `code` (200), `delay` (0), `from_pattern` ("") | Wait for a call to our account whose caller URI matches the regex, then optionally answer it after `delay` |
| `answer` | `code` (200) | Answer a ringing incoming call (180-299) |
| `reject` | `code` (486) | Reject a ringing incoming call (300-699) |
| `wait` | `duration` (required) | Sleep |
| `wait_for_audio` | `timeout` (10), `threshold` (8), `min_duration` (0.2), `required` (true) | Wait until the far end sends audio above `threshold` (0-255) for `min_duration` s. `duration` is a deprecated alias for `timeout` |
| `wait_for_silence` | `timeout` (30), `threshold` (8), `min_duration` (1.0), `required` (true) | Wait until the far end is quiet for `min_duration` s, e.g. the end of a prompt |
| `send_dtmf` | `digits` (required), `method` (`auto`), `duration_ms` (160), `interval` (0) | Digits `0-9 * # A-D`. `interval` > 0 sends one digit at a time |
| `wait_for_dtmf` | `digits` (null), `count` (1), `timeout` (10) | Wait until `digits` appear in received DTMF, or `count` digits arrive |
| `play_audio` | `file` (required), `wait` (false), `loop` (false), `timeout` (300) | Inject a WAV into the call; `wait: true` blocks until it ends |
| `stop_audio` | | Stop playback |
| `record_start` | `file` (required, `.wav`, templated), `both_directions` (false), `transcribe` (false) | Record the far end (or both directions). `transcribe: true` turns the recording into text at `record_stop` (needs [speech recognition](ivr_testing.md#checking-what-the-ivr-says)) |
| `record_stop` | | Stop recording and finalize the file |
| `expect_speech` | `phrase` (required, templated), `match` (`contains`; or `exact`, `fuzzy`), `threshold` (0.8, fuzzy only), `required` (true) | Check the transcript of the last transcribed recording. `required: false` turns a miss into a note |
| `hold` / `unhold` | | re-INVITE sendonly / sendrecv |
| `transfer` | `target` or `to_call` (exactly one), `wait` (true), `timeout` (15) | Blind (`target`) or attended (`to_call` = label of another active call). `wait` waits for our leg to end |
| `hangup` | `code` (0), `timeout` (5) | Hang up and wait for the call to end |
| `wait_for_state` | `state` (required), `timeout` (30) | Wait for `CALLING`, `INCOMING`, `EARLY`, `CONNECTING`, `CONFIRMED` or `DISCONNECTED` |
| `wait_for_hangup` | `timeout` (60) | Wait for the far end to hang up |
| `log` | `message` (required) | Write a templated line to the log and report |
| `assert` | `check` (an assertion) | Check an assertion mid-flow; a failure fails the step |

## Assertions

Every assertion has `call` (default `main`). `no_errors` ignores it.

| Type | Fields (default) | Passes when |
|---|---|---|
| `call_connected` | `expected` (true) | The call was (or was not) answered |
| `response_code` | `expected` | Final response to the initial INVITE equals `expected` (200 if answered) |
| `min_duration` / `max_duration` | `expected` (s) | Connected time is at least / at most `expected` |
| `no_errors` | `expected` (true) | No ERROR events occurred during the scenario |
| `dtmf_received` | `expected` | The received DTMF contains `expected` |
| `max_pdd_ms` | `expected` | Post-dial delay (INVITE to first 18x) is at most `expected` |
| `max_setup_ms` | `expected` | INVITE to answer is at most `expected` |
| `min_mos` | `expected` (1-4.5) | Estimated MOS of the received audio is at least `expected` (fails if no RTP was received) |
| `max_packet_loss_pct` | `expected` | Received packet loss (%) is at most `expected` |
| `max_jitter_ms` | `expected` | Mean received jitter (ms) is at most `expected` |
| `speech_contains` | `phrase`, `match`, `threshold` | The phrase was heard in at least one transcribed recording of the call |
| `message_received` | `direction` (`recv`), `method`, `status`, `expected` (true) | A matching SIP message was (or was not) seen |
| `header_present` | `header`, `direction` (`recv`), `method`, `status`, `expected` (true) | A matching message carries the header |
| `header_matches` | `header`, `pattern` (regex), `direction`, `method`, `status` | A matching message has a header value matching the regex |
| `body_matches` | `pattern`, `direction`, `method`, `status` | A matching message body matches the regex |

Message filters:

- `direction` is `send`, `recv` or `any`.
- `method` matches requests of that method **and** responses whose CSeq has that method (`method: INVITE, status: 200` is the 200 OK to the INVITE).
- `status` restricts the match to responses with that code.

Message assertions need `engine.sip_trace: true` (the default).

```yaml
assertions:
  - {type: header_present, header: X-Correlation-ID, direction: send, method: INVITE}
  - {type: header_matches, header: X-Route, pattern: "^queue-(sales|billing)$", direction: recv, method: INVITE, status: 200}
  - {type: body_matches, pattern: "a=x-test-run", direction: send, method: INVITE}
  - {type: max_pdd_ms, expected: 3000}
```

## Negative tests

```yaml
steps:
  - action: call
    target: "sip:486@${HOST}"
    expect: fail
    expect_code: 486
assertions:
  - {type: call_connected, expected: false}
  - {type: response_code, expected: 486}
```

## Timeouts and cleanup

- Each step's timeout is capped by the time left on the scenario `timeout`.
- When a step fails, the remaining steps are skipped (unless the failed step has `continue_on_failure`), and assertions are still evaluated.
- At the end, every call the scenario created is hung up, whatever happened.
- While a scenario runs, incoming calls ring (they are not auto-answered) so that `wait_for_incoming` can pick them up.

## Running

```bash
phonesimul scenario scenarios/                                   # all files in the folder
phonesimul scenario a.yaml b.yaml --var HOST=pbx.example.com
phonesimul scenario scenarios/ --tag smoke --fail-fast
phonesimul scenario scenarios/ivr_test.yaml --repeat 50          # soak
phonesimul scenario scenarios/ --report-format json --report-file results/report.json
```

Scenarios that share a config share one SIP stack and registration. A scenario that names its own config file gets its own.

The examples in `scenarios/` use `HOST: demo.phonesimul`, so they all pass with `--demo`. Point them at a real system with `--var HOST=... --var EXT=...`. `scenarios/inbound/` holds the inbound example. It is kept out of the top folder because it waits for a call.

## Reports

| Format | Content |
|---|---|
| `text` | Per-scenario PASS/FAIL, each step with duration and message, each assertion |
| `json` | `{total, passed, failed, results: [...]}` with steps, assertions, errors and per-call metrics |
| `junit` | JUnit XML: one testcase per scenario run, failure message, step log in `system-out` |

### GitHub Actions

```yaml
- name: SIP regression
  env:
    PHONESIMUL_PASSWORD: ${{ secrets.PBX_PASSWORD }}
  run: |
    phonesimul -c configs/ci.yaml scenario scenarios/ --tag smoke \
      --report-format junit --report-file results/junit.xml
- uses: actions/upload-artifact@v4
  if: always()
  with: {name: sip-results, path: results/}
```

### GitLab CI

```yaml
sip-regression:
  image:
    name: phonesimul:latest        # built from this repository's Dockerfile
    entrypoint: [""]               # the image's entrypoint is `phonesimul`; GitLab needs a shell
  script:
    - phonesimul -c configs/ci.yaml scenario scenarios/ --report-format junit --report-file results/junit.xml
  artifacts:
    when: always
    reports:
      junit: results/junit.xml
```

PhoneSimul exits 1 when a scenario fails, so the job fails without extra scripting.
