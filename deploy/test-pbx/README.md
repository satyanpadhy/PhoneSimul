# Local test PBX

A small Asterisk PBX for trying PhoneSimul without a real phone system. It covers registration with a password, calls, DTMF, an IVR, busy and congestion responses, transfers, UDP/TCP/TLS, SRTP and load tests. It runs entirely on your machine.

## Windows: double-click

Double-click **`PhoneSimul Test Menu.cmd`** in the PhoneSimul folder. It starts the PBX and opens a menu:

| Key | What it does |
|---|---|
| `1` | Register both extensions |
| `2` | Call the IVR and press 1; you hear it on your speakers or headset |
| `3` | 20-second echo test: speak and hear yourself |
| `4` | Busy test |
| `5` | Automated scenarios in `scenarios\test-pbx`: IVR, echo audio and recording, hold |
| `6` | 50-call load test |
| `7` | Integration tests |
| `8` | Call any number |
| `9` | Open the PhoneSimul window (GUI) |
| `A` | All quick checks |
| `S` | Stop the PBX |

The same checks also run without the menu, for example from a scheduled task:

```powershell
powershell -ExecutionPolicy Bypass -File deploy\test-pbx\menu.ps1 -Run A     # exit code = number of failures
```

## Windows: PowerShell

You need WSL with Ubuntu (`wsl --install -d Ubuntu`). In PowerShell, from the PhoneSimul folder:

```powershell
. .\deploy\test-pbx\start-test-pbx.ps1
```

The leading `. ` matters: it also sets `PHONESIMUL_PASSWORD` in your window. The first run installs Asterisk inside Ubuntu, which takes a few minutes. Each run:

- starts Asterisk and keeps WSL running in the background;
- writes `configs\test_pbx.yaml` with extensions **1001** and **1002**;
- writes `configs\test_pbx_ca.pem`, the PBX's self-signed TLS certificate;
- prints the password.

Run it again after every reboot, because the WSL IP address can change (the TLS certificate is then regenerated for the new address). It also reinstalls the Asterisk configs when the files in this folder have changed. To stop the PBX:

```powershell
. .\deploy\test-pbx\start-test-pbx.ps1 -Stop
```

## Linux

```bash
sudo bash deploy/test-pbx/install.sh
export PHONESIMUL_PASSWORD="$(sudo cat /etc/asterisk/phonesimul-test-password)"
```

Then copy `configs/my_pbx.yaml` and point it at `sip:1001@127.0.0.1`.

## Numbers

| Dial | What happens | Good for |
|---|---|---|
| `600` | Says "echo test" (a 22 s prompt), then echoes your audio and DTMF back | Audio path, `wait_for_audio` |
| `601` | Echoes your audio and DTMF back at once, no prompt | Playback/recording checks: a played WAV comes back and is recorded |
| `700` | IVR menu (~20 s). Press `1` or `2` and it repeats your digit, says goodbye and hangs up. Any other key: "invalid" and the menu again | DTMF, IVR scenarios |
| `800` | Answers and stays silent until you hang up | Load tests |
| `486` | 486 Busy Here | Busy handling, `expect_code: 486` |
| `503` | 503 Service Unavailable | Failure handling |
| `1001`, `1002` | Rings that extension, if it is registered | Calls between two accounts, inbound tests, transfers |
| `1003` | Extension that requires SRTP (SDES); calls with plain RTP get 488 | SRTP tests |

## TCP, TLS and SRTP

| Transport | Port |
|---|---|
| UDP, TCP | 5060 |
| TLS (TLS 1.2, self-signed certificate) | 5061 |

TLS needs a PJSIP build with OpenSSL. The Linux and Docker builds have it. The Windows build from `scripts\build_pjsip.ps1` has it only if `OPENSSL_DIR` was set; otherwise creating a TLS transport fails with `PJSIP_EUNSUPTRANSPORT`.

Copy `configs\test_pbx.yaml` and change it like this. `register_on_start` and the rest stay as they are:

```yaml
transports:
  - type: tls                      # or tcp
    port: 0
security:
  tls_ca_file: test_pbx_ca.pem     # relative to the config file; written by start-test-pbx.ps1
  tls_verify_server: true
  srtp_mode: mandatory             # for 1003; "optional" also works with 1001/1002
  srtp_secure_signaling: auto      # over UDP/TCP use "none": PJSIP otherwise refuses SRTP without TLS
accounts:
  - id: "1003"
    sip_uri: "sip:1003@<PBX IP>"
    registrar: "sip:<PBX IP>"
    auth_username: "1003"
    password_env: PHONESIMUL_PASSWORD
    transport: tls                 # or tcp: adds ;transport=... to the registrar and dialled URIs
```

```powershell
phonesimul -c configs\my_tls.yaml call 601 -d 6 --play-audio tone.wav --record echo.wav
```

## Try it

```powershell
phonesimul -c configs\test_pbx.yaml register
phonesimul -c configs\test_pbx.yaml call 700 -d 20 --dtmf 1 --dtmf-delay 8    # hear the IVR
phonesimul -c configs\test_pbx.yaml scenario scenarios\test-pbx      # IVR + echo/recording/hold scenarios
phonesimul -c configs\test_pbx.yaml loadtest 800 -a 1001 --rate 10 --max-calls 100 --hold 5
```

Integration tests:

```powershell
$ip = ((wsl -d Ubuntu -e hostname -I).Trim() -split "\s+")[0]
$env:PHONESIMUL_IT_CONFIG = (Resolve-Path configs\test_pbx.yaml).Path
$env:PHONESIMUL_IT_TARGET = "sip:600@$ip"
$env:PHONESIMUL_IT_BUSY   = "sip:486@$ip"
python -m pytest tests/integration -v
```

## Files

| File | Installed as |
|---|---|
| `pjsip.conf` | `/etc/asterisk/pjsip.conf` (`@PASSWORD@` replaced) |
| `extensions.conf` | `/etc/asterisk/extensions.conf` (the dial plan) |
| `install.sh` | Installs Asterisk and the files above. The originals are kept as `*.orig` |
| `start-test-pbx.ps1` | Windows helper: WSL keep-alive and `configs\test_pbx.yaml` |

To check on Asterisk: `wsl -u root asterisk -rvvv` opens its console (`pjsip show contacts`, `core show channels`; `exit` to leave).

This setup is for local testing only. It uses one shared password and a self-signed certificate. Don't expose it on a network.

To remove it: `wsl -u root apt remove asterisk`, then restore `/etc/asterisk/*.orig` if you want the defaults back.
