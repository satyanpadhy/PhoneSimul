# Configuration

All settings live in one YAML file validated against a strict schema. To work with it:

- `phonesimul config init [PATH]` writes a starter file.
- `phonesimul config validate [PATH]` checks it (exit code 2 if invalid).
- `phonesimul config show` prints the effective settings with passwords masked.

## Where the config comes from

The first match wins:

1. `--config / -c PATH`
2. The `$PHONESIMUL_CONFIG` environment variable
3. `./phonesimul.yaml` in the working directory
4. `~/.phonesimul/config.yaml`
5. Built-in defaults (no accounts)

The GUI saves account changes back to the file it loaded, or to `~/.phonesimul/config.yaml`. It never overwrites a file that failed to load.

## Validation rules

- **Unknown keys are errors.** A typo such as `max_cals` fails with `engine.max_cals: Extra inputs are not permitted`.
- **Relative paths are resolved against the config file's folder**, not the working directory. This applies to TLS files, `password_file`, `logging.file`, `logging.sip_trace_file`, `invite_body.file`, `plugins.dirs`, and `incoming.play_file` / `incoming.record_dir`. `~` and `$VARS` are expanded.
- **URIs are normalized.** `1001@pbx` becomes `sip:1001@pbx`; malformed URIs are rejected.
- Account `id`s must be unique, and two transports cannot share the same type, port and address.
- `config_version` newer than this release is rejected.

## Top-level keys

| Key | Type | Default | Purpose |
|---|---|---|---|
| `config_version` | int | `1` | Schema version |
| `engine` | map | see below | SIP stack |
| `media` | map | see below | Audio, codecs, RTP |
| `nat` | map | see below | STUN/TURN/ICE, NAT rewriting |
| `security` | map | see below | TLS, SRTP |
| `logging` | map | see below | Log level/format/files |
| `transports` | list | `[]` (one UDP transport on any port) | SIP listening sockets |
| `headers` | list of header rules | `[]` | Global custom headers ([custom_headers.md](custom_headers.md)) |
| `sdp_attributes` | list | `[]` | Extra SDP `a=` lines for every call |
| `invite_body` | map or null | `null` | Extra INVITE body part (multipart/mixed) |
| `accounts` | list | `[]` | SIP identities |
| `plugins` | map | see below | Plugin discovery |
| `speech` | map | see below | Offline speech recognition for IVR checks |

### engine

| Field | Type | Default | Meaning |
|---|---|---|---|
| `max_calls` | int 1-4096 | `4` | Concurrent calls. Above 31 needs a PJSIP build with `scripts/config_site.h` |
| `log_level` | int 0-6 | `3` | PJSIP verbosity |
| `console_log_level` | int 0-6 | `3` | PJSIP level passed to PhoneSimul's logger |
| `sip_trace` | bool | `true` | Capture SIP messages (GUI trace, scenario assertions, trace file). Raises PJSIP's log level to 4 internally |
| `user_agent` | str | `PhoneSimul/<version>` | `User-Agent` header |
| `poll_interval_ms` | int 1-100 | `10` | SIP worker poll timeout. Lower means less latency and more CPU |
| `shutdown_timeout` | float 0-120 | `5` | Seconds to wait for hangups/unregistration on exit |
| `max_call_duration` | float | `0` | Safety: hang up any answered call after N seconds (0 = never) |
| `hangup_after_transfer` | bool | `true` | Hang up our leg once a transfer succeeds |

### media

| Field | Type | Default | Meaning |
|---|---|---|---|
| `clock_rate` | 8000/16000/32000/44100/48000 | `16000` | Conference bridge rate |
| `snd_clock_rate` | int | `0` | Sound device rate (0 = `clock_rate`) |
| `echo_cancellation` | bool | `true` | Echo canceller (WebRTC AEC when available) |
| `ec_tail_len` | int 0-1000 | `200` | Echo tail in ms |
| `vad` | bool | `false` | Silence suppression |
| `codecs` | list | `["PCMU/8000", "PCMA/8000"]` | Priority order (prefix match, e.g. `opus`) |
| `codecs_exclusive` | bool | `false` | Disable every codec not listed |
| `jitter_buffer_min` / `jitter_buffer_max` | int | `-1` | Jitter buffer bounds in ms (-1 = auto) |
| `rtp_port` | int | `4000` | First RTP port (0 = any) |
| `rtp_port_range` | int | `0` | Size of the RTP port range (0 = unlimited) |
| `null_audio` | bool | `false` | No sound card. Used automatically when no devices exist |
| `capture_device` / `playback_device` | str | `""` | Device **name substring** (list them with `phonesimul devices`) |

If none of the listed codecs exist in the PJSIP build, startup fails and the error lists the available codecs.

### nat

| Field | Type | Default | Meaning |
|---|---|---|---|
| `stun_servers` | list of `host[:port]` | `[]` | STUN servers (`stun_server: "x"` is accepted) |
| `stun_ignore_failure` | bool | `true` | Start even if STUN is unreachable |
| `ice_enabled` | bool | `false` | ICE for media |
| `turn_server` / `turn_username` / `turn_password` | str | `""` | TURN relay (requires `ice_enabled: true`) |
| `turn_transport` | udp/tcp/tls | `udp` | Transport to the TURN server |
| `rewrite_contact` | bool | `true` | Update Contact from the `rport`/`received` the registrar saw |
| `rewrite_via` | bool | `true` | Same for Via |
| `sdp_nat_rewrite` | bool | `false` | Rewrite SDP addresses with the public address |
| `keepalive_interval` | int | `15` | UDP keep-alive seconds (0 = off) |
| `public_address` | str | `""` | Address to advertise in SIP and SDP (static NAT, cloud VMs) |

### security

| Field | Type | Default | Meaning |
|---|---|---|---|
| `srtp_mode` | disabled/optional/mandatory | `disabled` | SRTP (SDES) |
| `srtp_secure_signaling` | auto/none/tls/sips | `auto` | `auto` requires TLS for SRTP only on TLS accounts. PJSIP's own default rejects SRTP over UDP/TCP with `PJSIP_ESESSIONINSECURE` |
| `tls_ca_file`, `tls_cert_file`, `tls_privkey_file` | path | `""` | TLS material |
| `tls_privkey_password` | str | `""` | Key passphrase |
| `tls_verify_server` | bool | `true` | Verify the server certificate |
| `tls_verify_client` | bool | `false` | Require client certificates (TLS server side) |
| `tls_method` | default/tlsv1_2/tlsv1_3 | `default` | Protocol version |

### logging

| Field | Type | Default | Meaning |
|---|---|---|---|
| `level` | DEBUG/INFO/WARNING/ERROR | `INFO` | Application log level |
| `format` | text/json | `text` | `json` = one JSON object per line |
| `file` | path | `""` | Also log to this file (rotated) |
| `max_bytes` / `backup_count` | int | `10485760` / `5` | Rotation |
| `sip_trace_file` | path | `""` | Write every SIP message here (rotated at 50 MB, 5 files) |

The CLI's `--log-level`, `--log-format`, `--log-file` and `--trace-file` override these settings.

### transports

A list of listening sockets. If empty, one UDP transport on any free port is created. Accounts automatically get a transport of their `transport` type, created on demand if needed.

| Field | Type | Default | Meaning |
|---|---|---|---|
| `type` | udp/tcp/tls | `udp` | Protocol (WebSocket is not available in PJSIP) |
| `port` | int | `0` | 0 = any free port. Use 5060 to receive unregistered calls |
| `port_range` | int | `0` | Try `port .. port+range` if busy |
| `bind_address` | str | `""` | Local address |
| `public_address` | str | `""` | Advertised address (overrides `nat.public_address`) |
| `ipv6` | bool | `false` | IPv6 transport |

### accounts

| Field | Type | Default | Meaning |
|---|---|---|---|
| `id` | str | user part of `sip_uri` | Name used by `--account`, scenarios and load tests |
| `display_name` | str | `""` | Display name (quoted/escaped automatically) |
| `sip_uri` | SIP URI | required | Identity, e.g. `sip:1001@pbx.example.com` |
| `registrar` | SIP URI | `sip:<domain of sip_uri>` when registering | Registrar |
| `proxy` | URI or list | `[]` | Outbound proxies/SBCs (`;lr` added automatically) |
| `auth_username` | str | user part of `sip_uri` | Digest username |
| `auth_password` | str | `""` | Plaintext password (discouraged, see [Secrets](#secrets)) |
| `password_env` / `password_file` / `password_keyring` | str / path / bool | off | Password source (use one at most) |
| `auth_realm` | str | `*` | Digest realm (`*` = any) |
| `transport` | udp/tcp/tls | `udp` | For tcp/tls, `;transport=` is added to registrar, proxy and dialled URIs that lack it |
| `register_on_start` (alias `register`) | bool | `true` | Register at startup |
| `reg_expiry` | int 10-86400 | `300` | REGISTER expiry seconds |
| `reg_retry_max` | int | `60` | Backoff cap in seconds for failed registrations |
| `reg_max_auth_failures` | int | `3` | Stop retrying after this many 401/403/407 failures |
| `session_timer` | inactive/optional/required/always | `optional` | RFC 4028 session timers |
| `prack` | inactive/optional/required | `inactive` | 100rel / PRACK |
| `headers` (alias `custom_headers`) | list | `[]` | Account-level header rules |
| `sdp_attributes` | list | `[]` | Account-level SDP attributes |
| `incoming` | map | see below | Incoming call policy |

`accounts[].incoming`:

| Field | Default | Meaning |
|---|---|---|
| `action` | `ring` | `ring` (a person or scenario answers), `answer` (auto-answer), `reject` |
| `answer_delay` | `0` | Seconds to ring before auto-answering |
| `reject_code` | `486` | Response for `reject` (400-699) |
| `ring_timeout` | `60` | Send 480 if nobody answers within N s (0 = ring forever) |
| `play_file` / `loop_playback` | `""` / `false` | WAV to play after auto-answer |
| `record_dir` | `""` | Record auto-answered calls here |
| `max_duration` | `0` | Hang up auto-answered calls after N s |

`phonesimul listen` and scenarios override this policy while they run.

### plugins

| Field | Default | Meaning |
|---|---|---|
| `enabled` | `true` | Load plugins at all |
| `dirs` | `["~/.phonesimul/plugins"]` | Directories scanned for `*.py` plugins |
| `entry_points` | `true` | Load installed `phonesimul.plugins` entry points |
| `allow` | `[]` | Only load these plugin names (empty = all found) |
| `settings` | `{}` | Per-plugin settings: `settings: {auto_dtmf: {digits: "1#"}}` |

### speech

| Field | Default | Meaning |
|---|---|---|
| `model_path` | `""` | Folder of a Vosk model. Empty = `$PHONESIMUL_SPEECH_MODEL`, then `~/.phonesimul/models/vosk-model-small-en-us-0.15` (see [IVR testing](ivr_testing.md#checking-what-the-ivr-says)) |

## Secrets

Do not commit passwords. Each account takes **at most one** password source. Precedence: `password_env`, then `password_file`, then `password_keyring`, then `auth_password`.

| Option | Example | Notes |
|---|---|---|
| `password_env` | `password_env: PBX_PASSWORD` | Best for CI, Docker, Kubernetes secrets. Startup fails clearly if the variable is unset |
| `password_file` | `password_file: secrets/1001.txt` | File content, trailing whitespace stripped. Relative to the config file |
| `password_keyring` | `password_keyring: true` | OS keyring (`pip install ".[keyring]"`), service `phonesimul`, key = `sip_uri`. The GUI stores passwords here when available |
| `auth_password` | `auth_password: secret` | Works, but logs a warning. On POSIX it also warns if the file is readable by group/others |

Store the secret in the keyring once:

```bash
python -c "import keyring; keyring.set_password('phonesimul', 'sip:1001@pbx.example.com', 'secret')"
```

`phonesimul config validate` also checks that every password source resolves. Config files written by PhoneSimul are created atomically, with mode 600 on POSIX. `turn_password` and `tls_privkey_password` are plaintext fields, so keep files that use them private (`chmod 600`).

## Examples

### TCP and TLS

```yaml
transports:
  - {type: udp, port: 5060}
  - {type: tcp, port: 5060}
  - {type: tls, port: 5061}
security:
  tls_ca_file: certs/ca.pem          # relative to this file
  tls_verify_server: true
accounts:
  - id: tls-user
    sip_uri: "sip:1001@pbx.example.com"
    transport: tls                   # registrar/proxy/targets get ;transport=tls
    password_env: PBX_PASSWORD
```

### SRTP

```yaml
security:
  srtp_mode: mandatory               # or optional
  srtp_secure_signaling: auto        # TLS required only for TLS accounts
```

### Behind NAT

```yaml
nat:
  stun_servers: ["stun.example.com:3478"]
  ice_enabled: true
  turn_server: "turn.example.com:3478"
  turn_username: phonesimul
  turn_password: "..."
  keepalive_interval: 15
# or, with a static 1:1 NAT (cloud VM):
#  public_address: 203.0.113.10
```

### RTP ports for a firewall

```yaml
media:
  rtp_port: 20000
  rtp_port_range: 10000              # 20000-29999/udp; each call uses an RTP+RTCP pair
```

### Codecs

```yaml
media:
  codecs: ["opus", "PCMA/8000", "PCMU/8000"]
  codecs_exclusive: true             # offer only these
```

### Custom headers, SDP and body

```yaml
headers:
  - {name: X-Correlation-ID, value: "${RANDOM_UUID}", methods: [INVITE]}
sdp_attributes:
  - {name: x-test-run, value: "${RUN_ID}", level: session}
invite_body:
  content_type: application/vnd.example+xml
  file: bodies/routing.xml
```

See [custom_headers.md](custom_headers.md).
