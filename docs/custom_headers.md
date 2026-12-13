# Custom SIP headers

Custom header injection is PhoneSimul's core feature. You define headers once, choose which SIP messages carry them, and use template variables that resolve fresh for every message.

## Where headers come from

Headers are merged from three layers for each outgoing message:

```
global (config `headers`)  <  account (`accounts[].headers`)  <  per call (CLI -H, scenario, GUI, API)
```

A later layer **replaces** every earlier header of the same name, compared case-insensitively. A per-call `X-Tenant` therefore overrides the global one. Several headers with the same name *within one layer* are all sent, which is useful for headers like `Diversion`.

```yaml
headers:                                   # global
  - {name: X-Tenant, value: default-tenant}
  - {name: X-Correlation-ID, value: "${RANDOM_UUID}", methods: [INVITE, BYE]}
accounts:
  - id: main
    sip_uri: "sip:1001@pbx.example.com"
    headers:                               # account
      - {name: X-Tenant, value: acme}      # replaces the global X-Tenant for this account
      - {name: P-Asserted-Identity, value: "<sip:+15550100@pbx.example.com>", methods: [INVITE]}
```

```bash
phonesimul call 1000 -H "X-Tenant: per-call-override" -H 'X-Run: ${RUN_ID}'
```

## Which messages carry them

Each rule has a `methods` list. The default is `["*"]`, meaning every method PhoneSimul can decorate.

| Method | Sent when |
|---|---|
| `INVITE` | The initial INVITE, and re-INVITEs for hold and resume |
| `REGISTER` | Registration (see the note below) |
| `BYE` | Hanging up an answered call |
| `REFER` | Blind and attended transfer |
| `INFO` | SIP INFO DTMF |
| `RESPONSE` | Our responses to incoming INVITEs (180 Ringing, 200 OK, and rejections such as 486) |

ACK and CANCEL cannot carry custom headers: the SIP stack builds them itself.

Per-call headers given as plain strings (CLI `-H`, GUI Headers tab, scenario `"Name: value"`) apply to **INVITE only**. In scenarios you can use the long form to target other methods:

```yaml
headers:
  - "X-Simple: applies to INVITE"
  - name: X-Test-Scenario
    value: ivr-main-menu
    methods: [INVITE, BYE]
```

**REGISTER headers are resolved once, when the account is created.** Re-registrations reuse the same values, so `${TIMESTAMP}` in a REGISTER header does not change on refresh.

## Template variables

Variables resolve when each message is built, so every call (and every message, for `SEQ`) gets fresh values.

| Variable | Value |
|---|---|
| `${TIMESTAMP}` | Unix time in seconds |
| `${TIMESTAMP_MS}` | Unix time in milliseconds |
| `${ISO_TIME}` | UTC ISO-8601 time with milliseconds |
| `${RANDOM_UUID}` | New UUID4 |
| `${RANDOM_NUM}` | Random 6-digit number |
| `${SEQ}` | Process-wide counter: 1, 2, 3, ... (increments on every use) |
| `${RUN_ID}` | 12 hex characters, constant for the whole process: correlates a test run |
| `${HOSTNAME}` | Machine hostname |
| `${CALL_ID}` | SIP Call-ID of the call. With PJSIP it is empty in the initial INVITE (assigned as it is sent) and set for later messages (BYE, re-INVITE, INFO) |
| `${CALLER_URI}` / `${CALLEE_URI}` | Full URIs of the calling and called party |
| `${CALLER_NUMBER}` / `${CALLEE_NUMBER}` | User parts only, e.g. `1000` |
| `${ACCOUNT}` | Account id |
| `${CALL_INDEX}` | Position of the call in a load test (0, 1, 2, ...) |
| `${NAME}` | A scenario variable (`vars:` / `--var`) or a plugin-registered variable |

Syntax:

| Form | Meaning |
|---|---|
| `${NAME}` | Variable value. Unknown variables are left as-is and logged once |
| `${NAME:-fallback}` | Fallback text when NAME is unknown or empty |
| `${ENV:VAR}` | Environment variable VAR (empty if unset) |
| `$${NAME}` | A literal `${NAME}` |

Names are case-insensitive. Plugin variables override built-ins with the same name.

## Safety rules

Headers are validated when they are configured, and again after template resolution:

- Names must be RFC 3261 tokens (letters, digits, and the symbols allowed in a token).
- Values must not contain CR, LF or NUL. This prevents header injection, including through variables.
- Values are limited to 4096 bytes.
- These **reserved** headers are built by the SIP stack and are rejected: `Via`, `From`, `To`, `Call-ID`, `CSeq`, `Content-Length`, `Content-Type`, `Contact`, `Max-Forwards`, `Route`, `Record-Route`, and the compact forms `v f t i l c m`.

A header that becomes invalid after resolution is dropped with an error in the log, and the call still proceeds.

**Message size:** RFC 3261 says UDP requests larger than about 1300 bytes should go over TCP. If you add many or large headers, add a TCP transport (`transports: [{type: udp}, {type: tcp}]`) or use `transport: tcp` on the account.

## SDP attributes

Extra `a=` lines are added to every SDP PhoneSimul generates: offers, answers and re-INVITEs.

```yaml
sdp_attributes:                       # global; also per account (accounts[].sdp_attributes)
  - {name: x-test-run, value: "${RUN_ID}"}         # session level (before the first m= line)
  - {name: x-media-tag, value: "leg-a", level: audio}  # appended to every m=audio section
  - {name: x-flag}                                  # a=x-flag (no value)
```

## Custom INVITE body

```yaml
invite_body:
  content_type: application/vnd.example+xml
  content: "<route tenant='${ACCOUNT}' run='${RUN_ID}'/>"   # or: file: bodies/route.xml
```

The body is sent as an extra part of a `multipart/mixed` INVITE next to the SDP, and its content is templated. Scenarios can set a per-call body with the `body:` field of a `call` step.

## Where to set headers

| Place | Scope |
|---|---|
| Config `headers:` | Global: every account and call |
| Config `accounts[].headers:` | One account |
| CLI `call -H` / `loadtest -H` | One call / every load-test call (INVITE) |
| Scenario `call` step `headers:` | One scenario call (string = INVITE, or a rule with `methods`) |
| GUI **Headers** tab | Every call placed from the GUI (INVITE). Persisted between sessions |
| Python API | `app.make_call(uri, headers=[...])`, `app.header_injector.add_global_header(...)` |
| Plugins | `app.header_injector.register_variable("NAME", fn)` and `add_rule(HeaderRule(...))` |

## Verifying

- In the GUI **Trace** tab, custom `X-` headers are highlighted.
- From the CLI, `--trace-file trace.txt` writes every SIP message.
- In scenarios, assert on what was sent or received:

```yaml
assertions:
  - {type: header_present, header: X-Correlation-ID, direction: send, method: INVITE}
  - {type: header_matches, header: X-Route, pattern: "^queue-", direction: recv, status: 200}
```
