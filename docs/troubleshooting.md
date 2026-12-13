# Troubleshooting

First steps for almost any problem:

```bash
phonesimul config validate
phonesimul -v --trace-file trace.txt call 1000 -d 5     # debug log + every SIP message
```

## Installation and startup

**"PJSIP Python bindings (pjsua2) are not installed" (exit 3)**
- Cause: `import pjsua2` fails in this Python environment.
- Fix: build the bindings (`scripts/build_pjsip.sh` / `scripts/build_pjsip.ps1`) into the *same* virtualenv, or use the Docker image. `phonesimul version` confirms. Until then, everything works with `--demo`.

**"The GUI needs PySide6" (exit 3)**
- Cause: installed without the GUI extra.
- Fix: `pip install ".[gui]"`. Headless use needs no GUI: run a command, e.g. `phonesimul --help`.

**"... is invalid: - engine.max_cals: Extra inputs are not permitted" (exit 2)**
- Cause: unknown or misspelled key. Unknown keys are rejected on purpose.
- Fix: correct the key named in the message; see [configuration.md](configuration.md).

**"environment variable PHONESIMUL_PASSWORD is not set" (exit 2)**
- Cause: the account uses `password_env` and the variable is missing in this shell, service or container.
- Fix: export it. In Docker pass `-e PHONESIMUL_PASSWORD`; in systemd use `EnvironmentFile=`.

**"cannot create UDP transport on port 5060: ... address already in use" (exit 3)**
- Cause: another softphone, SIPp, Asterisk or PhoneSimul instance owns the port.
- Fix: use `port: 0` (any free port) for clients, or pick another port.

**"PJSIP initialisation failed ... PJSUA_MAX_CALLS"**, or calls beyond the 31st fail
- Cause: a stock PJSIP build is limited to 32 calls and 64 sockets.
- Fix: rebuild with `scripts/config_site.h` ([load_testing.md](load_testing.md#scaling)), or lower `max_calls` / `--concurrency`.

**"none of the configured codecs are available"**
- Cause: `media.codecs` lists codecs missing from your PJSIP build (e.g. opus without libopus).
- Fix: use codecs from the list printed in the error.

## Registration

**401/403 repeated, then "Retries stopped to avoid account lockout"**
- Cause: wrong username, password or realm. After `reg_max_auth_failures` (3) rejections, PhoneSimul stops retrying.
- Fix: check `auth_username` (defaults to the URI user part), the password source and `auth_realm`, then run `phonesimul register` again.

**408 Request Timeout / no response**
- Cause: registrar unreachable, firewall, wrong port, or the wrong transport.
- Fix: check the registrar host and port, and the firewall (UDP 5060 outbound and replies). For TCP/TLS PBXs set `transport: tcp|tls`. Retries continue with backoff up to `reg_retry_max`.

**Registered, but incoming calls never arrive**
- Cause: NAT. The PBX sends to a private Contact address, or the NAT mapping expires.
- Fix: keep `nat.rewrite_contact: true`, keep `keepalive_interval` at 15-30 s, and lower `reg_expiry` (e.g. 120) if the NAT times out quickly.

## Calls

**"Unsupported transport" / PJSIP_EUNSUPTRANSPORT with TCP**
- Cause: the request URI resolves to UDP while the account is bound to TCP.
- Fix: PhoneSimul adds `;transport=tcp|tls` to registrar, proxy and dialled URIs that lack it. If you dial a full URI with `;transport=udp` from a TCP account, remove that parameter.

**PJSIP_ESESSIONINSECURE when SRTP is on**
- Cause: PJSIP's default requires TLS signalling for SRTP.
- Fix: keep `security.srtp_secure_signaling: auto` (requires TLS only on TLS accounts), or use `none`.

**One-way or no audio**
- Cause: NAT or firewall on RTP, or Docker NAT.
- Fix: open the `media.rtp_port`/`rtp_port_range` range. Use `--network host` in Docker. Set `nat.public_address` (static NAT) or `stun_servers` with `ice_enabled`.

**"maximum concurrent calls reached (4)"**
- Cause: the `engine.max_calls` limit.
- Fix: raise it in the config (load tests raise it automatically).

**Calls drop after exactly N seconds**
- Cause: `engine.max_call_duration`, `listen --max-duration`, or `incoming.max_duration`; or the far end's session timer.
- Fix: check those settings. Try `session_timer: inactive` if the PBX's session-timer refresh fails.

## Headers

**My header is missing from the message**
- Cause: one of the following.
  - The method filter: per-call `-H` / GUI headers apply to INVITE only. Use a rule with `methods: [BYE]`, etc.
  - It is a reserved header (Via, From, To, Contact, Content-Type, ...). These are rejected; see the log.
  - The value contained CR/LF after template resolution, so it was dropped with an error.
  - A later layer defined the same name and replaced it.
- Fix: check the INVITE in `--trace-file`, and correct the rule's `methods`, name or value.

**Large INVITEs fail over UDP**
- Cause: the message is over ~1300 bytes.
- Fix: add a TCP transport, or use `transport: tcp`.

**A literal `${NAME}` appears in a header**
- Cause: unknown variable (logged once as "Unresolved template variable").
- Fix: check the spelling, or use `${NAME:-fallback}`. In bash, single-quote values so the shell does not expand them.

## Media and IVR

**"... has 2 channels; PhoneSimul needs mono" / "unsupported encoding"**
- Fix: `ffmpeg -i in.wav -ac 1 -ar 8000 -acodec pcm_s16le out.wav`.

**"No sound devices found: using the null audio device"**
- Cause: server, container or RDP session without audio hardware.
- Fix: expected on servers. Set `media.null_audio: true` to silence the warning. For desktops, check `phonesimul devices` and `capture_device`/`playback_device`.

**wait_for_audio never succeeds / wait_for_silence fires mid-prompt**
- Fix: raise `threshold` on noisy lines, or raise `min_duration` for silence above the IVR's internal pauses. See [ivr_testing.md](ivr_testing.md).

**DTMF not detected by the IVR**
- Cause: the peer did not negotiate `telephone-event`, or expects a different method.
- Fix: with `method: auto`, PhoneSimul falls back to SIP INFO. Try `sip_info` or `inband` explicitly, and use `interval: 0.3` for IVRs that drop fast digits.
- Versions before 0.2.0 sent no RTP at all once a headless (`null_audio`) call was a second old, so RFC 2833 DTMF and WAV playback were lost while SIP INFO worked. Upgrade if you see that pattern.

**Many "RTP socket bind() at 0.0.0.0:4000 error: Address already in use" lines at debug level**
- Cause: two PhoneSimul instances (e.g. `listen` and `call`, or a load test) on one host both start at `media.rtp_port: 4000`. PJSIP moves on to the next free port pair, so calls are not affected.
- Fix: none needed. To avoid it, give one instance a different `media.rtp_port` (e.g. 20000).

## Scenarios and load tests

**"step 3 (send_dtmf) uses call 'agent' before it exists"**
- Fix: create the call label with a `call` or `wait_for_incoming` step first, or fix the `call:` label.

**"no SIP messages captured (is engine.sip_trace enabled?)"**
- Fix: set `engine.sip_trace: true` for header, message and body assertions.

**Load test rate lower than `--rate`**
- Cause: `--concurrency` is reached because calls last longer than concurrency / rate.
- Fix: raise `--concurrency`, or shorten `--hold`.

## Reporting a bug

Include:

- `phonesimul version`
- the command you ran
- `phonesimul config show` output (passwords are masked)
- a debug log (`-v --log-file debug.log`)
- the SIP trace (`--trace-file trace.txt`)

Remove phone numbers and hostnames you do not want to share.
