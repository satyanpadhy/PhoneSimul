# Quick start

## 1. Try it in demo mode

Demo mode replaces PJSIP with a simulated SIP peer. Registration, calls, SIP messages (including your custom headers), DTMF, IVR prompt audio levels, transfers and incoming calls are all simulated, so you can learn the tool with nothing installed but PhoneSimul.

The demo far end behaves according to the number you dial:

| Dialled user part | Far end |
|---|---|
| `486...`, `busy...` | 486 Busy Here (any 3-digit prefix from 400 to 699 returns that code, e.g. `503`) |
| `404...`, `nobody...` | 404 Not Found |
| `noanswer` | Rings until you cancel |
| `slow` | Answers after 8 s |
| `short` | Answers; the far end hangs up after 5 s |
| `echo` | Answers and echoes every DTMF digit back |
| anything else | Answers after about 2 s; the far end hangs up after 2 minutes |

After answering, the far end "plays" a 2-second prompt, then stays silent. Each DTMF digit triggers another 1.5-second prompt. A demo account whose user part starts with `fail` gets `403 Forbidden` on REGISTER.

### GUI

```bash
pip install ".[gui]"
phonesimul --demo
```

1. Type `2000` and press Enter. The status shows *Calling, Ringing*, then a timer.
2. Open the **Trace** tab to see the INVITE, the 180/200 responses and the ACK.
3. Add a row in the **Headers** tab, e.g. `X-Test` = `${RANDOM_UUID}`, and call again. The header appears in the INVITE with a fresh UUID each call.
4. **Call > Simulate Incoming Call** (Ctrl+I) shows the incoming-call banner. Answer or decline it.

### CLI

```bash
phonesimul --demo register
phonesimul --demo call 2000 -H 'X-Test: ${CALLEE_NUMBER}' --dtmf 123 -d 5
phonesimul --demo call 486 --expect-code 486      # negative test: exits 0 because 486 was expected
phonesimul --demo scenario scenarios/
phonesimul --demo loadtest "sip:echo@demo.phonesimul" --rate 10 --max-calls 100 --hold 2
phonesimul --demo listen --duration 10 --demo-interval 2
```

Use single quotes around `${...}` in bash so the shell does not expand it. PowerShell needs single quotes too.

## 2. Your first real account

You need the PJSIP bindings (see [installation.md](installation.md)).

**No PBX yet?** Start the local test PBX: Asterisk with two extensions plus echo, IVR and busy numbers, running in WSL or on Linux. One command sets it up and writes a ready config. See [deploy/test-pbx](../deploy/test-pbx/README.md). On Windows, the easiest way is to double-click **`PhoneSimul Test Menu.cmd`**. From PowerShell:

```powershell
. .\deploy\test-pbx\start-test-pbx.ps1
phonesimul -c configs\test_pbx.yaml call 700 -d 20 --dtmf 1 --dtmf-delay 8
```

For a real PBX, edit `configs/my_pbx.yaml` (4 values), or create a starter config:

```bash
phonesimul config init          # writes ~/.phonesimul/config.yaml
```

Edit the `accounts` section:

```yaml
accounts:
  - id: main
    sip_uri: "sip:1001@pbx.example.com"
    auth_username: "1001"
    password_env: PHONESIMUL_PASSWORD
```

The registrar defaults to the domain of `sip_uri`. Set `registrar:` or `proxy:` if yours differ. Provide the password through the environment, never in the file:

```bash
export PHONESIMUL_PASSWORD='secret'        # PowerShell: $env:PHONESIMUL_PASSWORD = 'secret'
phonesimul config validate                 # checks the file AND that the password is available
phonesimul register                        # exit 0 = registered, 4 = failed
phonesimul call 1000 -d 10                 # dials sip:1000@pbx.example.com
phonesimul call sip:8001@pbx.example.com --dtmf 1 --dtmf-delay 4 -d 15
```

The CLI uses your sound card, so you hear the far end. Add `--no-audio` on machines without one.

## 3. Your first scenario

```yaml
# my_test.yaml
name: "Reach the sales queue"
vars: {HOST: pbx.example.com}
steps:
  - action: call
    target: "sip:8001@${HOST}"
    headers: ["X-Test-Run: ${RUN_ID}"]
  - action: wait_for_audio
  - action: wait_for_silence
  - action: send_dtmf
    digits: "1"
  - action: wait
    duration: 5
  - action: hangup
assertions:
  - type: call_connected
  - type: no_errors
```

```bash
phonesimul scenario my_test.yaml --validate-only
phonesimul scenario my_test.yaml --report-format junit --report-file results/junit.xml
```

See [scenarios.md](scenarios.md) for every step and assertion.

## 4. Your first load test

```bash
phonesimul loadtest "sip:echo@pbx.example.com" --rate 2 --max-calls 20 --hold 10 \
    --report-format json --report-file results/run.json --min-success-rate 95
```

Start small. A stock PJSIP build supports about 31 concurrent calls. See [load_testing.md](load_testing.md#scaling) before going higher.
