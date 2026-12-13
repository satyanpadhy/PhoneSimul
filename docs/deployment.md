# Deployment

| Mode | Install | Typical use |
|---|---|---|
| Desktop | `pip install ".[all]"` + PJSIP, or the release binary | Exploratory and IVR testing by ear |
| Headless server | `pip install .` + PJSIP | Scheduled regressions, `listen` test peer |
| Docker | `docker build -t phonesimul .` | Reproducible CI and load generators |
| CI runner | Docker image, or pip + PJSIP build cached | Scenario suites with JUnit reports |
| Kubernetes | Docker image as a Job | Load tests from inside the network |

## Docker

The image (`Dockerfile`) is built on `python:3.12-slim`:

- PJSIP is compiled with `scripts/config_site.h` (high call limits).
- PhoneSimul is installed headless.
- It runs as the non-root user `phonesimul` in `/work`.
- The entrypoint is `phonesimul`.

```bash
docker build -t phonesimul .
docker run --rm --network host \
  -e PHONESIMUL_PASSWORD \
  -v "$PWD/configs:/work/configs:ro" \
  -v "$PWD/scenarios:/work/scenarios:ro" \
  -v "$PWD/results:/work/results" \
  phonesimul -c configs/example_account.yaml scenario scenarios/ \
    --report-format junit --report-file results/junit.xml
```

- **Use host networking** (`--network host`, Linux). SIP and RTP across Docker NAT give wrong Contact/SDP addresses and one-way audio. If you cannot, publish the SIP port and the RTP range explicitly, and set `nat.public_address` to the host's address.
- Mount configs **read-only**, and a writable `results/` for reports, recordings and traces. The container user must be able to write there.
- `docker stop` sends SIGTERM. PhoneSimul hangs up, unregisters and writes its reports before exiting.

`docker-compose.yml` provides a one-shot `phonesimul` service (run any command with `docker compose run --rm phonesimul ...`) and an example `listen` service that acts as a UAS.

## systemd: a permanent test peer

```ini
# /etc/systemd/system/phonesimul-listen.service
[Unit]
Description=PhoneSimul UAS test peer
After=network-online.target
Wants=network-online.target

[Service]
User=phonesimul
Group=phonesimul
WorkingDirectory=/opt/phonesimul
EnvironmentFile=/etc/phonesimul/env          # PHONESIMUL_PASSWORD=... (chmod 600)
ExecStart=/opt/phonesimul/.venv/bin/phonesimul -c /etc/phonesimul/config.yaml \
    --log-format json listen --port 5070 --play-audio /opt/phonesimul/prompts/welcome.wav \
    --max-duration 120 --max-calls 200 --events json
Restart=on-failure
RestartSec=5
LimitNOFILE=65536
NoNewPrivileges=true
ProtectSystem=strict
ReadWritePaths=/var/log/phonesimul /var/lib/phonesimul
PrivateTmp=true

[Install]
WantedBy=multi-user.target
```

```bash
sudo systemctl daemon-reload && sudo systemctl enable --now phonesimul-listen
journalctl -u phonesimul-listen -f
```

## Kubernetes: a load test Job

```yaml
apiVersion: v1
kind: Secret
metadata: {name: phonesimul-sip}
stringData: {password: "change-me"}
---
apiVersion: v1
kind: ConfigMap
metadata: {name: phonesimul-config}
data:
  config.yaml: |
    config_version: 1
    engine: {max_calls: 300, sip_trace: false, max_call_duration: 600}
    media: {null_audio: true, rtp_port: 20000, rtp_port_range: 2000}
    logging: {format: json}
    accounts:
      - id: loadgen
        sip_uri: "sip:loadgen@pbx.example.com"
        password_env: PHONESIMUL_PASSWORD
---
apiVersion: batch/v1
kind: Job
metadata: {name: phonesimul-loadtest}
spec:
  backoffLimit: 0                   # a failed threshold should not be retried
  template:
    spec:
      restartPolicy: Never
      hostNetwork: true             # RTP without NAT; or expose a fixed RTP range
      containers:
        - name: phonesimul
          image: registry.example.com/phonesimul:0.2.0
          args: ["-c", "/config/config.yaml", "loadtest", "sip:9${CALL_INDEX}@pbx.example.com",
                 "--rate", "10", "--max-calls", "3000", "--concurrency", "250", "--hold", "30",
                 "--report-format", "json", "--min-success-rate", "99"]
          env:
            - name: PHONESIMUL_PASSWORD
              valueFrom: {secretKeyRef: {name: phonesimul-sip, key: password}}
          resources:
            requests: {cpu: "1", memory: 512Mi}
            limits: {cpu: "2", memory: 1Gi}
          volumeMounts: [{name: config, mountPath: /config, readOnly: true}]
      volumes: [{name: config, configMap: {name: phonesimul-config}}]
```

The JSON report goes to stdout (the pod log), and the Job's success or failure follows the exit code. `${CALL_INDEX}` is expanded by PhoneSimul, not by Kubernetes: Kubernetes only expands `$(VAR)`.

## CI runners

- Run `phonesimul --demo scenario scenarios/` on every commit. It needs no network and validates the scenario files.
- Run the real suite against a lab PBX, with `--report-format junit --report-file results/junit.xml` and the password from CI secrets via `password_env`.
- Keep `--trace-file results/sip-trace.txt` on CI. It is the first thing you need when a test fails.
- `.github/workflows/ci.yml` in this repository shows lint, type-check, unit tests and the demo smoke run. Integration tests run only when `PHONESIMUL_IT_TARGET` (and optionally `PHONESIMUL_IT_CONFIG`, `PHONESIMUL_IT_BUSY`) are set.

## Networking

| Traffic | Port | Notes |
|---|---|---|
| SIP UDP/TCP | `transports[].port` (0 = random) | Fixed ports only if something must reach you unregistered (e.g. `listen`) |
| SIP TLS | `transports[].port` (5061 by convention) | |
| RTP/RTCP | `media.rtp_port` .. `+ rtp_port_range` | 2 ports per call; open the range inbound on firewalls |
| STUN/TURN | your servers | Only when `nat.*` is configured |

Behind NAT, keep `nat.rewrite_contact: true` (the default) for registered accounts. Add `stun_servers`, or a static `public_address`, if the far end must send RTP to you through the NAT.

## Security hardening

- **Secrets:** use `password_env` (CI, Docker, Kubernetes Secrets), `password_file` (mode 600), or `password_keyring` (desktops). Plaintext `auth_password` logs a warning. `config show` masks passwords.
- **Least privilege:** the Docker image runs as a non-root user. Under systemd, use a dedicated user plus the sandboxing options above. PhoneSimul never needs root: SIP (5060/5061) and RTP ports are all above 1024.
- **TLS:** `tls_verify_server` defaults to `true`. Ship your CA with `tls_ca_file` rather than turning verification off.
- **Plugins** run with PhoneSimul's privileges. Only list directories you control in `plugins.dirs`, pin names with `plugins.allow`, or set `plugins.enabled: false` on shared machines.
- **Runaway calls:** set `engine.max_call_duration` (e.g. 3600) on unattended systems, so a forgotten call to a premium or IVR number cannot stay up forever.
- **Registration lockout:** after `reg_max_auth_failures` (default 3) rejected attempts, PhoneSimul stops retrying, so wrong credentials do not trigger fail2ban or account lockout.

## Logging and observability

- `logging.format: json` (or `--log-format json`) gives one JSON object per line for ELK, Loki or CloudWatch.
- `logging.file` rotates at `max_bytes`, keeping `backup_count` files.
- `logging.sip_trace_file` (or `--trace-file`) writes every SIP message, rotated at 50 MB x 5.
- Results are machine-readable: JUnit/JSON for scenarios, JSON/CSV for load tests (plus a per-call CSV), and stable exit codes (see [cli_usage.md](cli_usage.md#exit-codes)).

## Sizing

See [load_testing.md](load_testing.md#scaling). In short:

- Use a PJSIP build with `scripts/config_site.h` above about 31 calls.
- Set `ulimit -n` to 65536.
- Keep `sip_trace` off at scale.
- Scale out across instances rather than up.

## Upgrade and rollback

1. Run `phonesimul config validate` with the new version against every config, and `phonesimul scenario --validate-only` against every scenario folder.
2. Run the demo smoke suite, then your lab suite.
3. Keep the previous image tag or virtualenv. Rolling back is swapping it back: config files written by 0.2 keep `config_version: 1`.

## Production checklist

- [ ] PJSIP built with `scripts/config_site.h`; `phonesimul version` shows it
- [ ] `phonesimul config validate` passes; no plaintext passwords
- [ ] `engine.max_call_duration` set for unattended runs
- [ ] `media.null_audio: true` on servers; RTP range set and open in the firewall
- [ ] `ulimit -n` raised (or `LimitNOFILE`)
- [ ] JSON logs shipped; trace file enabled where debugging matters
- [ ] Reports and exit codes wired into CI or alerting
- [ ] Plugins restricted with `plugins.allow` (or disabled)
- [ ] TLS verification on, with the right CA
