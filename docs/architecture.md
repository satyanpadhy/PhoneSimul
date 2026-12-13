# Architecture

## Layers

```mermaid
flowchart TB
    subgraph Frontends
        GUI["gui/ (PySide6)"]
        CLI["cli/ (Click: commands, scenarios, reports)"]
        PLG["plugins/"]
        API["your scripts"]
    end
    APP["app.py - PhoneSimulApp<br/>accounts, call registry, incoming policy, plugins"]
    subgraph core["core/ (no UI imports)"]
        BUS["events.py - EventBus"]
        W["worker.py - SipWorker thread"]
        CB["call_base.py - BaseCall / BaseAccount"]
        HDR["headers.py - HeaderInjector"]
        CFG["config.py - Pydantic models"]
        LT["loadtest.py"]
        MSG["sip_message.py - parsing, capture"]
        PJ["engine.py / account.py / call.py / transport.py / media.py<br/>PJSIP backend"]
        DEMO["demo.py - simulated backend"]
    end
    PJSUA["pjsua2 (PJSIP C library)"]
    GUI & CLI & PLG & API --> APP
    APP --> CB & HDR & CFG & BUS & W
    CB --> PJ & DEMO
    PJ --> PJSUA
    LT --> APP
```

Rules (from `instructions.md`, enforced in review):

1. `core/` never imports `gui/` or `cli/`.
2. `gui/` and `cli/` never import each other.
3. Frontends call core methods for actions and **receive state only through the EventBus**.
4. No hard-coded SIP URIs, passwords or servers: everything comes from config.

## The SIP worker thread

PJSUA2 from Python is only safe when every call into the library, and every destruction of a pj object, happens on a thread PJSIP knows about. Python callbacks also run under the GIL, so a library thread blocking on the GIL while Python waits on a library lock deadlocks. PhoneSimul therefore uses a single-owner model:

- PJSIP runs with **no internal SIP worker threads** (`uaConfig.threadCnt = 0`).
- One dedicated Python thread, the **SipWorker** (`core/worker.py`), owns the endpoint. In a loop it:
  1. runs queued commands in FIFO order,
  2. fires due timers (registration backoff, scheduled hangups, demo simulation, load-test holds),
  3. polls the stack with `Endpoint.libHandleEvents(poll_interval_ms)`, so **all SIP callbacks fire on this thread**.
- Any other thread calls `worker.call(fn)` (blocking, with a timeout) or `worker.submit(fn)` (a Future). Code already on the worker runs inline, so callbacks can use the public API without deadlocking.
- PJSIP media threads still exist for RTP. The only callback that can arrive on one (RFC 2833 `onDtmfDigit`) is immediately handed to the worker with `submit`.
- Demo mode uses the same worker with no poll function: simulated calls are just timers, so thousands of demo calls need no extra threads.

```mermaid
sequenceDiagram
    participant UI as GUI / CLI thread
    participant W as SipWorker thread
    participant PJ as PJSIP
    UI->>W: worker.call(make_call)
    W->>PJ: Call.makeCall()
    PJ-->>W: onCallState(CALLING) (callback on worker)
    W-->>UI: EventBus CALL_STATE (GUI: queued Qt signal)
    loop every poll
        W->>PJ: libHandleEvents(10 ms)
        PJ-->>W: callbacks (state, media, DTMF, transfer)
    end
```

The GUI receives events on the worker thread and re-emits them through a Qt signal (`_Relay`). Widgets are only ever touched on the Qt main thread.

## Backends

| | PJSIP backend | Demo backend |
|---|---|---|
| Classes | `PjsuaAccount`, `PjsuaCall` (`core/account.py`, `core/call.py`) | `DemoAccount`, `DemoCall` (`core/demo.py`) |
| Network | Real SIP/RTP | None |
| Events | From PJSIP callbacks | From timers, with realistic SIP message text |
| Audio levels | Real (`AudioMedia.getRxLevel()`) | Synthetic prompts |

Both subclass `BaseCall` / `BaseAccount` (`core/call_base.py`). These hold all state, metrics and the blocking `wait_*` helpers, so frontends cannot tell the backends apart.

## Call lifecycle

```mermaid
stateDiagram-v2
    [*] --> NULL
    NULL --> CALLING: make_call()
    NULL --> INCOMING: INVITE received
    CALLING --> EARLY: 18x
    CALLING --> CONNECTING: 2xx
    EARLY --> CONNECTING: 2xx
    INCOMING --> EARLY: answer(180) - sent automatically unless policy rejects
    INCOMING --> CONNECTING: answer(200)
    EARLY --> CONNECTING: answer(200)
    CONNECTING --> CONFIRMED: ACK
    CALLING --> DISCONNECTED: failure / CANCEL / setup timeout
    EARLY --> DISCONNECTED: failure / CANCEL / ring_timeout (480)
    INCOMING --> DISCONNECTED: reject()
    CONFIRMED --> DISCONNECTED: BYE (either side), max_call_duration
    DISCONNECTED --> [*]
```

Each call has a **stable `id`** from a process-wide counter, because PJSIP reuses its call slot ids. It records `CallMetrics` (`t_start`, `t_early`, `t_answered`, `t_ended`), from which PDD, setup time and duration are derived. On `DISCONNECTED` it cancels its timers, releases media, and leaves the app registry. The pj.Call object itself is released on the next worker turn, never inside its own callback.

## SIP message capture

With `engine.sip_trace: true`, PJSIP logs every packet at level 4, and `_LogWriter` (`core/engine.py`) turns them into `SIP_MESSAGE_LOG` events. `MessageCapture` (`core/sip_message.py`) routes them to calls by **Call-ID**. A call only learns its Call-ID after its INVITE has been sent, so messages for unknown Call-IDs wait in a bounded orphan buffer (200 dialogs) and are claimed when the call registers its Call-ID. Each call keeps up to 500 messages, parsed into `SipMessage` objects (headers with compact-form aliases, CSeq method on responses, body) for scenario assertions.

## Registration

- PJSIP's own retry is disabled (`retryIntervalSec = 0`). PhoneSimul retries failed registrations with **exponential backoff**: 1, 2, 4, ... seconds, capped at `reg_retry_max`, with **plus or minus 20% jitter**, so a fleet of agents does not re-register in lockstep after an outage.
- 401/403/407 failures count towards `reg_max_auth_failures` (default 3). After that, retries stop and an `ERROR` event is emitted, so bad credentials do not lock the account.
- `is_registered` is true only for a 2xx with `expires > 0`, so an unregister reports false.

## Incoming calls

The account wraps the PJSIP call and hands it to `PhoneSimulApp._on_incoming`, which:

1. registers the call and emits `INCOMING_CALL` (a subscriber may answer or reject it right there);
2. rejects with 486 when `max_calls` is exceeded or the app is shutting down;
3. applies the policy: `app.incoming_policy` (set by `listen` and scenarios), or the account's `incoming` config. `reject` sends `reject_code`. Otherwise it sends 180, auto-answers after `answer_delay` if `action: answer`, and sends 480 after `ring_timeout`.

Auto-answer media (play file, record) starts once the call is both CONFIRMED and has active audio, whichever event comes last.

## Shutdown order

`PhoneSimulApp.shutdown()` is idempotent:

1. Plugins `shutdown()` (reverse order)
2. Hang up all calls and wait up to `engine.shutdown_timeout`
3. Release pj.Call objects on the worker
4. Delete accounts (PJSIP sends REGISTER `Expires: 0`, waiting up to `shutdown_timeout`)
5. `libDestroy()` on the worker. The log writer is dropped only afterwards, because PJSIP logs until the end
6. Stop the worker (queued commands finish; pending futures fail instead of hanging)
7. Close the trace file and clear the EventBus

## Module map

| Module | Responsibility |
|---|---|
| `app.py` | `PhoneSimulApp`: lifecycle, accounts, `make_call`, target normalization, registry, incoming policy |
| `core/worker.py` | `SipWorker`: command queue, timers, stack polling |
| `core/events.py` | `EventBus`, `EventType` |
| `core/config.py` | Pydantic models, loading/search/saving, secrets |
| `core/call_base.py` | `BaseCall`, `BaseAccount`, `CallState`, `CallMetrics`, `CallServices` |
| `core/engine.py` | Endpoint config, codecs, log writer, transports, start/stop |
| `core/account.py` | PJSIP account mapping, registration backoff, incoming calls |
| `core/call.py` | PJSIP call operations and callbacks, players/recorders |
| `core/transport.py` | Transport creation, TLS settings |
| `core/media.py` | WAV validation, sound devices |
| `core/headers.py` | Header rules, templating, validation, SDP attributes |
| `core/sip_message.py` | SIP parsing, per-call capture |
| `core/demo.py` | Simulated backend |
| `core/loadtest.py` | Load generator and statistics |
| `core/logging_setup.py` | Text/JSON logging, rotation, SIP trace file |
| `core/errors.py` | Exceptions and exit codes |
| `cli/runner.py` | Commands |
| `cli/scenario.py` | Scenario schema and runner |
| `cli/reporter.py` | Text/JSON/CSV/JUnit output |
| `gui/*` | Main window, phone, header editor, trace, history, audio, account dialog |
| `plugins/*` | Plugin base class, loader, examples |

The event payload reference is in [plugin_development.md](plugin_development.md#events).
