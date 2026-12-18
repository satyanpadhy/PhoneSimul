# Load testing

`phonesimul loadtest` generates calls at a controlled rate and reports success rate, post-dial delay, setup time and failure breakdowns. It is CLI-only and headless.

```bash
phonesimul -c configs/production_loadtest.yaml loadtest "sip:9${CALL_INDEX}@pbx.example.com" \
    --rate 10 --max-calls 1000 --concurrency 200 --hold 30 --ramp-up 30 \
    --report-format json --report-file results/run.json --min-success-rate 99
```

## How a run works

Each call goes through these phases:

1. **INVITE**. The target is templated per call. Several targets are dialled round-robin.
2. **Setup.** If the call is not answered within `--setup-timeout`, it is cancelled and counted as a **timeout**.
3. **Hold.** An answered call stays up for `--hold` seconds (plus or minus a random `--hold-jitter`). Optionally `--dtmf` is sent after 0.5 s, and `--play-audio` loops into the call.
4. **BYE.**

The generator runs until either `--max-calls` calls have been *attempted* or `--duration` seconds have passed, whichever comes first. Set either one to 0 to disable it, but not both. Then it drains: it waits up to `hold + hold_jitter + setup_timeout + 5` s for calls in flight, and hangs up whatever is left.

Pacing details:

- **Rate** is a token bucket. Calls are launched evenly at `--rate` per second, and fractional rates are fine.
- **No bursts after a stall.** If the generator was blocked, at most one second's worth of calls is caught up.
- **Ramp-up** increases the rate linearly from 5% to 100% over `--ramp-up` seconds.
- **Concurrency** is a hard cap. When `--concurrency` calls are active, launching pauses, so the achieved rate drops below `--rate` if calls last longer than `concurrency / rate`. The default is `min(total, rate x (hold + hold_jitter + 5) + 1)`.
- **Abort.** `--max-failure-rate PCT` stops generation early once more than PCT% of completed calls failed, checked after 20 completed calls. The run is reported as aborted and exits 1.

## Profiles

Keep a run's parameters in a file. Options given on the command line override the profile.

```yaml
# profiles/load_test.yaml
targets: ["sip:echo@demo.phonesimul"]
rate: 5
total: 50
concurrency: 30
duration: 60
hold: 5
setup_timeout: 10
headers:
  - "X-Load-Run: ${RUN_ID}"
  - "X-Call-Index: ${CALL_INDEX}"
```

```bash
phonesimul --demo loadtest --profile profiles/load_test.yaml --rate 20
```

Allowed keys: `targets`, `rate`, `total`, `concurrency`, `duration`, `hold`, `hold_jitter`, `setup_timeout`, `ramp_up`, `account`, `headers`, `dtmf`, `play_audio`, `min_success_rate`, `max_pdd_p95`, `min_mos`, `max_packet_loss`, `max_failure_rate`. Unknown keys are an error.

## Engine tuning applied automatically

For the duration of a load test, the config is adjusted:

- `media.null_audio: true`, `echo_cancellation: false`, `clock_rate: 8000`
- `engine.max_calls` raised to at least `concurrency + 4`
- PJSIP log levels capped at 2
- `engine.sip_trace` off, unless you pass `--trace` or `--trace-file` (parsing every message costs CPU)

## Metrics

| Field | Meaning |
|---|---|
| `calls_attempted` | INVITEs we tried to send |
| `calls_connected` | Calls answered (2xx) |
| `calls_failed` | Calls that ended with a final failure response (4xx-6xx) or ended before answer |
| `calls_timeout` | Not answered within `--setup-timeout` |
| `calls_error` | Could not even be started (e.g. local limit, invalid URI) |
| `success_rate_pct` | connected / completed x 100 |
| `max_concurrent` | Peak simultaneous calls |
| `calls_per_second` | attempted / generation time (from start until the last call was launched; drain time is excluded) |
| `pdd_ms` | Post-dial delay: INVITE to first 18x, or to the final response when there was no 18x. avg/min/max/p50/p90/p95/p99 |
| `setup_ms` | INVITE to 200 OK, for connected calls only. Same statistics |
| `avg_duration_s` | Mean connected time |
| `status_codes` | Final response code counts, e.g. `{"200": 980, "486": 20}` |
| `error_breakdown` | Failure reasons with counts: `"486 Busy Here"`, `"setup timeout"`, error messages |
| `aborted` | Why the run stopped early (empty if it completed) |

Percentiles use linear interpolation over all samples.

## CI thresholds

| Option | Fails the run (exit 1) when |
|---|---|
| `--min-success-rate PCT` | success rate < PCT |
| `--max-pdd-p95 MS` | p95 PDD > MS |
| `--min-mos MOS` | average estimated MOS < MOS (fails if no call received RTP) |
| `--max-packet-loss PCT` | average packet loss > PCT |
| `--max-failure-rate PCT` | failures exceed PCT during the run (generation stops early) |

Ctrl+C or SIGTERM stops generation, drains, writes the report and exits 130.

## Reports

```bash
--report-format text|json|csv --report-file results/run.json   # summary
--calls-csv results/calls.csv                                     # one row per call
```

The per-call CSV has the columns `index`, `target`, `started_at`, `outcome` (connected/failed/timeout/error), `status_code`, `reason`, `pdd_ms`, `setup_ms` and `duration_s`. Records are only kept in memory when `--calls-csv` is given. Report files are written atomically.

Progress lines go to stderr every `--progress-interval` seconds:

```
[    6.0s] attempted 120  active 85  ok 35  failed 0  cps 19.963  pdd p95 612.71ms
```

## Dry runs and test peers

- `phonesimul --demo loadtest ...` runs the whole generator against the simulated peer, with no PJSIP, network or PBX. Use it to check profiles, thresholds and CI wiring. Demo numbers such as `486...` or `noanswer` let you exercise the failure paths.
- `phonesimul listen` on a second machine (or on another port) is a far end you control:

```bash
# far end: answer everything, play a prompt, hang up after 20 s
phonesimul listen --port 5070 --play-audio prompts/prompt.wav --max-duration 20 --max-calls 500
# generator
phonesimul -c configs/local_sipp.yaml loadtest "sip:load@192.0.2.50:5070" --rate 5 --max-calls 200
```

## Scaling

### Compile-time limits

A stock PJSIP build is sized for a desk phone. Above about 31 simultaneous calls, `libInit` fails or new calls are refused. PhoneSimul's error message points here.

Build PJSIP with `scripts/config_site.h`, which the build scripts and the Dockerfile do automatically. It raises:

| Setting | Value | Why |
|---|---|---|
| `PJSUA_MAX_CALLS` | 1024 | Concurrent calls |
| `PJ_IOQUEUE_MAX_HANDLES` (+ `FD_SETSIZE` on Windows) | 4096 | Each call uses an RTP and an RTCP socket |
| `PJSIP_MAX_TSX_COUNT`, `PJSIP_MAX_DIALOG_COUNT` | raised | Transactions and dialogs in flight |
| `PJSUA_MAX_ACC` | 64 | Accounts |

Then set `engine.max_calls` in the config. The load test raises it automatically to `concurrency + 4`.

### Operating system

- **File descriptors.** Each call needs at least 2 UDP sockets: `ulimit -n 65536`, or `LimitNOFILE=65536` in systemd.
- **RTP ports.** Each call takes an RTP/RTCP pair from `media.rtp_port` onwards. Set `rtp_port_range` (e.g. 20000 + 10000) and open that UDP range in the firewall, on both ends.
- **Docker.** Use `--network host`. NAT in front of thousands of RTP ports is slow and causes one-way audio.

### CPU and memory

The following are guidance, not guarantees. Measure on your own hardware.

- Signalling-only calls with null audio and trace off are cheap. A few hundred concurrent calls per core is a reasonable starting expectation.
- Calls with media (`--play-audio`, transcoding codecs) cost far more. Expect tens per core, not hundreds.
- Keep `engine.sip_trace` off and the log level low. Python handles every SIP event on one thread (the SIP worker), so per-message work is the bottleneck.

To check headroom, watch the PDD percentiles while raising the rate. Rising p95 PDD with a healthy far end means the generator itself is saturated.

### Scaling out

Run several instances rather than one huge one: on different hosts, or on one host with different SIP ports and RTP ranges (separate configs). Give each a distinct header (e.g. `X-Load-Node: ${HOSTNAME}`), and merge the JSON reports. Each instance's `${RUN_ID}` header lets the PBX side correlate traffic per instance.
