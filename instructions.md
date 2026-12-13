# PhoneSimul — Implementation Instructions

> You are building **PhoneSimul**, an open-source, cross-platform SIP softphone with a GUI, CLI mode, custom SIP header injection, IVR testing capabilities, and a performance/load testing mode. Follow these instructions exactly, in order, phase by phase.

---

## Technology Stack

| Layer | Technology | Why |
|:---|:---|:---|
| **SIP/Media Engine** | **PJSIP** via **PJSUA2** C++ API (Python bindings) | Industry-standard, complete SIP+RTP+NAT stack, <20 MB RAM, native custom header support |
| **GUI** | **PySide6** (Qt6 for Python) | Native cross-platform UI, no Chromium overhead, rich widget set |
| **CLI** | **Click** (Python) | Clean subcommand structure, auto-generated help |
| **Config** | **YAML** via PyYAML, validated with **Pydantic** | Human-readable, schema-enforced |
| **Packaging** | **PyInstaller** or **Nuitka** | Single-file executables per platform |
| **Testing** | **pytest** + **pytest-qt** | Standard Python testing with Qt widget test support |
| **Language** | **Python 3.10+** | PJSUA2 bindings available, rapid development, cross-platform |

---

## Project Structure

Create this exact directory layout. Every file listed below must exist.

```
PhoneSimul/
├── README.md
├── LICENSE                          # GPL-3.0-or-later (required by PJSIP)
├── pyproject.toml
├── requirements.txt
│
├── src/
│   └── phonesimul/
│       ├── __init__.py              # Package version string
│       ├── __main__.py              # Entry point: parse --cli flag, launch GUI or CLI
│       ├── app.py                   # Bootstrap: init engine, then hand off to gui or cli
│       │
│       ├── core/                    # ⚠ MUST NOT import from gui/ or cli/
│       │   ├── __init__.py
│       │   ├── engine.py            # PJSUA2 Endpoint lifecycle (create, init, start, destroy)
│       │   ├── account.py           # SIP account: register, unregister, auth, state callbacks
│       │   ├── call.py              # Call: make, answer, reject, hold, resume, transfer, DTMF
│       │   ├── headers.py           # Custom SIP header injection with variable templating
│       │   ├── media.py             # Audio devices, RTP file injection, call recording
│       │   ├── transport.py         # Transport creation: UDP, TCP, TLS, WebSocket
│       │   ├── config.py            # YAML/JSON config loader with Pydantic models
│       │   └── events.py            # Thread-safe EventBus (Observer pattern)
│       │
│       ├── gui/                     # Depends on core/ only. Communicates via EventBus.
│       │   ├── __init__.py
│       │   ├── main_window.py       # QMainWindow: assembles all panels
│       │   ├── dialpad.py           # Dial pad widget (0-9, *, #)
│       │   ├── call_panel.py        # Active call controls: hold, mute, transfer, duration
│       │   ├── header_editor.py     # QTableWidget for custom header key-value editing
│       │   ├── sip_trace.py         # QPlainTextEdit with SIP message syntax highlighting
│       │   ├── account_dialog.py    # QDialog for account CRUD
│       │   ├── audio_settings.py    # Audio device dropdowns + volume + test button
│       │   ├── call_history.py      # QListWidget of recent calls
│       │   ├── stats_dashboard.py   # Live graphs for load testing (Phase 3)
│       │   ├── resources/
│       │   │   ├── icons/           # SVG icons for call, hangup, hold, mute, etc.
│       │   │   ├── style.qss        # Qt stylesheet (dark theme)
│       │   │   └── theme.py         # Color constants, font definitions
│       │   └── utils.py             # GUI helpers (thread-safe signal emitters)
│       │
│       ├── cli/                     # Depends on core/ only. Never imports gui/.
│       │   ├── __init__.py
│       │   ├── runner.py            # Click CLI: subcommands (call, scenario, loadtest)
│       │   ├── scenario.py          # YAML scenario parser and step executor
│       │   └── reporter.py          # Output stats to stdout / JSON / CSV
│       │
│       └── plugins/
│           ├── __init__.py
│           ├── loader.py            # Discover + load plugins via importlib
│           ├── base.py              # Abstract base: name, version, initialize(), shutdown()
│           └── examples/
│               ├── auto_dtmf.py     # Example: auto-send DTMF sequence on call connect
│               └── custom_header_generator.py  # Example: dynamic header generation
│
├── tests/
│   ├── conftest.py
│   ├── unit/
│   │   ├── test_headers.py          # Header injection, variable resolution
│   │   ├── test_call.py             # Call state management
│   │   ├── test_account.py          # Account config parsing
│   │   ├── test_config.py           # Config loading + validation
│   │   └── test_scenario.py         # Scenario YAML parsing
│   └── integration/
│       ├── test_registration.py     # Register against local Asterisk
│       └── test_call_flow.py        # End-to-end call with header verification
│
├── scenarios/                       # Example scenario files
│   ├── basic_call.yaml
│   ├── ivr_test.yaml
│   └── load_test.yaml
│
├── configs/
│   ├── default.yaml                 # Default engine + media settings
│   └── example_account.yaml         # Example account config
│
├── scripts/
│   ├── build_pjsip.sh               # Build PJSIP + Python bindings (Linux/macOS)
│   ├── build_pjsip.ps1              # Build PJSIP + Python bindings (Windows)
│   └── package.py                   # PyInstaller/Nuitka packaging
│
├── docs/
│   ├── quickstart.md
│   ├── custom_headers.md
│   ├── cli_usage.md
│   ├── plugin_development.md
│   └── architecture.md
│
└── .github/workflows/
    ├── ci.yml                       # Lint (ruff), type-check (mypy), test (pytest)
    └── release.yml                  # Build platform installers on tag push
```

---

## Architecture Rules (Non-Negotiable)

1. **`core/` is the single source of truth.** It contains all SIP logic, media handling, and business rules. It must NEVER import from `gui/` or `cli/`.
2. **`gui/` and `cli/` are interchangeable frontends.** They import from `core/` and subscribe to the `EventBus` for state updates. They must NEVER import from each other.
3. **All core↔frontend communication goes through `EventBus`.** Core emits events; frontends subscribe. Frontends call core methods directly for actions (make call, send DTMF, etc.).
4. **Thread safety:** PJSUA2 runs on its own worker threads. All GUI updates from PJSUA2 callbacks must be marshalled to the Qt main thread via `QMetaObject.invokeMethod` or Qt signals.
5. **Configuration is always file-based (YAML).** No hardcoded SIP URIs, passwords, or server addresses anywhere in the source code.

---

## Implementation Order

Build and test each step before moving to the next. Each step produces a working, testable checkpoint.

---

### Step 1: Project Scaffolding & PJSIP Integration

**Goal:** Verify PJSIP Python bindings work. Create project skeleton.

1. Create the full directory structure listed above (empty `__init__.py` files everywhere).
2. Create `pyproject.toml`:

```toml
[project]
name = "phonesimul"
version = "0.1.0"
description = "Open-source SIP softphone with custom header injection, IVR testing, and load testing"
requires-python = ">=3.10"
license = {text = "GPL-3.0-or-later"}
dependencies = [
    "PySide6>=6.6",
    "pyyaml>=6.0",
    "click>=8.0",
    "pydantic>=2.0",
]

[project.optional-dependencies]
dev = [
    "pytest>=7.0",
    "pytest-qt>=4.0",
    "ruff>=0.1",
    "mypy>=1.0",
    "pre-commit>=3.0",
]

[project.scripts]
phonesimul = "phonesimul.__main__:main"

[build-system]
requires = ["setuptools>=68.0"]
build-backend = "setuptools.backends._legacy:_Backend"
```

3. Create `scripts/build_pjsip.sh`:

```bash
#!/bin/bash
set -e
PJSIP_VERSION="2.14.1"  # Pin to stable release

# Clone and build
git clone --depth 1 --branch ${PJSIP_VERSION} https://github.com/pjsip/pjproject.git /tmp/pjproject
cd /tmp/pjproject

# Configure with OpenSSL for TLS/SRTP
./configure --enable-shared --with-openssl

make dep && make

# Build Python bindings
cd pjsip-apps/src/swig/python
make
pip install .

echo "PJSUA2 Python bindings installed successfully."
python -c "import pjsua2; print('pjsua2 version:', pjsua2.Endpoint().libVersion().full)"
```

4. Create `scripts/build_pjsip.ps1` (Windows equivalent using Visual Studio).

5. Implement `core/engine.py`:

```python
import pjsua2 as pj
from phonesimul.core.events import EventBus, EventType

class PhoneEngine:
    """Singleton wrapper around the PJSUA2 Endpoint."""

    def __init__(self, config: dict, event_bus: EventBus):
        self.event_bus = event_bus
        self.ep = pj.Endpoint()
        self.ep.libCreate()

        ep_cfg = pj.EpConfig()
        ep_cfg.uaConfig.userAgent = f"PhoneSimul/{config.get('version', '0.1.0')}"
        ep_cfg.uaConfig.maxCalls = config.get("max_calls", 4)

        # Logging
        ep_cfg.logConfig.level = config.get("log_level", 5)
        ep_cfg.logConfig.consoleLevel = config.get("console_log_level", 4)

        # Media
        ep_cfg.medConfig.clockRate = config.get("clock_rate", 16000)
        ep_cfg.medConfig.ecOptions = pj.PJMEDIA_ECHO_WEBRTC
        ep_cfg.medConfig.ecTailLen = config.get("ec_tail_len", 200)

        self.ep.libInit(ep_cfg)

    def create_transport(self, transport_type: str, port: int = 0) -> None:
        tp_cfg = pj.TransportConfig()
        tp_cfg.port = port
        type_map = {
            "udp": pj.PJSIP_TRANSPORT_UDP,
            "tcp": pj.PJSIP_TRANSPORT_TCP,
            "tls": pj.PJSIP_TRANSPORT_TLS,
        }
        if transport_type not in type_map:
            raise ValueError(f"Unsupported transport: {transport_type}")
        self.ep.transportCreate(type_map[transport_type], tp_cfg)

    def set_codec_priorities(self, codecs: list[str]) -> None:
        for i, codec in enumerate(codecs):
            try:
                self.ep.codecSetPriority(codec, 255 - i)
            except Exception:
                pass  # Codec not available, skip

    def start(self) -> None:
        self.ep.libStart()

    def shutdown(self) -> None:
        self.ep.libDestroy()
```

6. Implement `core/events.py`:

```python
from typing import Callable
from enum import Enum, auto
import threading

class EventType(Enum):
    REGISTRATION_STATE = auto()
    CALL_STATE = auto()
    CALL_MEDIA_STATE = auto()
    INCOMING_CALL = auto()
    SIP_MESSAGE_LOG = auto()
    DTMF_RECEIVED = auto()
    AUDIO_LEVEL = auto()
    ERROR = auto()

class EventBus:
    """Thread-safe publish-subscribe event bus."""

    def __init__(self):
        self._subscribers: dict[EventType, list[Callable]] = {}
        self._lock = threading.Lock()

    def subscribe(self, event_type: EventType, callback: Callable) -> None:
        with self._lock:
            self._subscribers.setdefault(event_type, []).append(callback)

    def unsubscribe(self, event_type: EventType, callback: Callable) -> None:
        with self._lock:
            if event_type in self._subscribers:
                self._subscribers[event_type].remove(callback)

    def emit(self, event_type: EventType, **kwargs) -> None:
        with self._lock:
            listeners = list(self._subscribers.get(event_type, []))
        for cb in listeners:
            try:
                cb(**kwargs)
            except Exception as e:
                print(f"[EventBus] Handler error for {event_type}: {e}")
```

**Test checkpoint:** `python -c "from phonesimul.core.engine import PhoneEngine; print('OK')"` must succeed.

---

### Step 2: Configuration System

**Goal:** Load all settings from YAML, validated by Pydantic models.

1. Implement `core/config.py` with these Pydantic models:

```python
from pydantic import BaseModel, Field
from typing import Optional
from pathlib import Path
import yaml

class MediaConfig(BaseModel):
    clock_rate: int = 16000
    echo_cancellation: bool = True
    ec_tail_len: int = 200
    codecs: list[str] = Field(default=["PCMU/8000", "PCMA/8000"])

class NatConfig(BaseModel):
    stun_server: str = "stun.l.google.com:19302"
    turn_server: str = ""
    turn_username: str = ""
    turn_password: str = ""
    ice_enabled: bool = True

class SecurityConfig(BaseModel):
    srtp_mode: str = "optional"  # disabled | optional | mandatory
    tls_ca_file: str = ""
    tls_cert_file: str = ""
    tls_privkey_file: str = ""

class CustomHeader(BaseModel):
    name: str
    value: str

class AccountConfig(BaseModel):
    display_name: str = ""
    sip_uri: str
    registrar: str
    proxy: str = ""
    auth_username: str
    auth_password: str
    transport: str = "udp"
    custom_headers: list[CustomHeader] = []

class EngineConfig(BaseModel):
    max_calls: int = 4
    log_level: int = 5
    console_log_level: int = 4

class AppConfig(BaseModel):
    engine: EngineConfig = EngineConfig()
    media: MediaConfig = MediaConfig()
    nat: NatConfig = NatConfig()
    security: SecurityConfig = SecurityConfig()
    accounts: list[AccountConfig] = []

def load_config(path: Path) -> AppConfig:
    with open(path, "r") as f:
        raw = yaml.safe_load(f)
    return AppConfig(**raw)
```

2. Create `configs/default.yaml` with sensible defaults matching the model above.

**Test checkpoint:** Write `tests/unit/test_config.py` — load a sample YAML, verify all fields parse correctly, verify validation errors on bad input.

---

### Step 3: SIP Account Registration

**Goal:** Register with a real SIP server, see "Registered" state.

1. Implement `core/account.py`:

```python
import pjsua2 as pj
from phonesimul.core.events import EventBus, EventType
from phonesimul.core.config import AccountConfig

class PhoneAccount(pj.Account):
    def __init__(self, event_bus: EventBus):
        super().__init__()
        self.event_bus = event_bus

    def configure(self, acc_config: AccountConfig) -> None:
        cfg = pj.AccountConfig()
        cfg.idUri = acc_config.sip_uri
        cfg.regConfig.registrarUri = acc_config.registrar
        if acc_config.proxy:
            cfg.sipConfig.proxies.append(acc_config.proxy)

        # Auth
        cred = pj.AuthCredInfo("digest", "*",
                               acc_config.auth_username, 0,
                               acc_config.auth_password)
        cfg.sipConfig.authCreds.append(cred)

        # NAT
        cfg.natConfig.iceEnabled = True
        cfg.natConfig.turnEnabled = bool(acc_config.transport)

        self.create(cfg)

    def onRegState(self, prm: pj.OnRegStateParam) -> None:
        info = self.getInfo()
        self.event_bus.emit(
            EventType.REGISTRATION_STATE,
            account_uri=info.uri,
            code=prm.code,
            reason=prm.reason,
            is_registered=(prm.code // 100 == 2),
        )

    def onIncomingCall(self, prm: pj.OnIncomingCallParam) -> None:
        self.event_bus.emit(
            EventType.INCOMING_CALL,
            call_id=prm.callId,
            account=self,
        )
```

2. Implement `core/transport.py` — wrapper that reads `AppConfig.security` to set TLS params on TLS transports.

**Test checkpoint:** Run `python -m phonesimul --cli register --config configs/my_test.yaml` → see registration 200 OK in logs.

---

### Step 4: Custom SIP Header Injection

**Goal:** This is the project's killer feature. Make it work flawlessly.

1. Implement `core/headers.py`:

```python
import pjsua2 as pj
import uuid
import time

class HeaderInjector:
    """Manages global and per-call custom SIP headers with variable templating."""

    BUILTIN_VARS = {
        "TIMESTAMP": lambda ctx: str(int(time.time())),
        "RANDOM_UUID": lambda ctx: str(uuid.uuid4()),
        "CALL_ID": lambda ctx: ctx.get("call_id", ""),
        "CALLER_NUMBER": lambda ctx: ctx.get("caller", ""),
        "CALLEE_NUMBER": lambda ctx: ctx.get("callee", ""),
    }

    def __init__(self):
        self._global_headers: list[tuple[str, str]] = []

    def set_global_headers(self, headers: list[tuple[str, str]]) -> None:
        self._global_headers = list(headers)

    def add_global_header(self, name: str, value: str) -> None:
        self._global_headers.append((name, value))

    def remove_global_header(self, name: str) -> None:
        self._global_headers = [(n, v) for n, v in self._global_headers if n != name]

    def clear_global_headers(self) -> None:
        self._global_headers.clear()

    def resolve(self, template: str, context: dict | None = None) -> str:
        ctx = context or {}
        result = template
        for var_name, resolver in self.BUILTIN_VARS.items():
            placeholder = f"${{{var_name}}}"
            if placeholder in result:
                result = result.replace(placeholder, resolver(ctx))
        # Also resolve any context-provided variables
        for key, val in ctx.items():
            result = result.replace(f"${{{key}}}", str(val))
        return result

    def build_tx_option(
        self,
        per_call_headers: list[tuple[str, str]] | None = None,
        context: dict | None = None,
    ) -> pj.SipTxOption:
        tx = pj.SipTxOption()
        all_headers = self._global_headers + (per_call_headers or [])
        for name, value in all_headers:
            hdr = pj.SipHeader()
            hdr.hName = name
            hdr.hValue = self.resolve(value, context)
            tx.headers.append(hdr)
        return tx
```

**Test checkpoint:** Write `tests/unit/test_headers.py`:
- Verify variable resolution (`${TIMESTAMP}` produces a number, `${RANDOM_UUID}` produces a valid UUID).
- Verify `build_tx_option` returns correct `SipHeader` objects.
- Verify global + per-call headers merge correctly.
- Verify `remove_global_header` works.

---

### Step 5: Call Management

**Goal:** Make and receive calls with custom headers, hear audio, send DTMF.

1. Implement `core/call.py`:

```python
import pjsua2 as pj
from phonesimul.core.headers import HeaderInjector
from phonesimul.core.events import EventBus, EventType

class PhoneCall(pj.Call):
    def __init__(self, account: pj.Account, event_bus: EventBus,
                 call_id: int = pj.PJSUA_INVALID_ID):
        super().__init__(account, call_id)
        self.event_bus = event_bus
        self._per_call_headers: list[tuple[str, str]] = []

    def add_header(self, name: str, value: str) -> None:
        self._per_call_headers.append((name, value))

    def make_call(self, dest_uri: str, header_injector: HeaderInjector) -> None:
        prm = pj.CallOpParam(True)
        context = {"callee": dest_uri}
        prm.txOption = header_injector.build_tx_option(self._per_call_headers, context)
        self.makeCall(dest_uri, prm)

    def answer_call(self, code: int = 200) -> None:
        prm = pj.CallOpParam()
        prm.statusCode = code
        self.answer(prm)

    def hold(self) -> None:
        prm = pj.CallOpParam(True)
        self.setHold(prm)

    def unhold(self) -> None:
        prm = pj.CallOpParam(True)
        prm.opt.flag = pj.PJSUA_CALL_UNHOLD
        self.reinvite(prm)

    def send_dtmf(self, digits: str, method: str = "rfc2833") -> None:
        if method == "rfc2833":
            self.dialDtmf(digits)
        elif method == "sip_info":
            prm = pj.CallSendDtmfParam()
            prm.method = pj.PJSUA_DTMF_METHOD_SIP_INFO
            prm.digits = digits
            self.sendDtmf(prm)

    def transfer_blind(self, dest_uri: str) -> None:
        prm = pj.CallOpParam()
        self.xfer(dest_uri, prm)

    def onCallState(self, prm: pj.OnCallStateParam) -> None:
        ci = self.getInfo()
        self.event_bus.emit(
            EventType.CALL_STATE,
            call_id=ci.id,
            state=ci.state,
            state_text=ci.stateText,
            last_reason=ci.lastReason,
            remote_uri=ci.remoteUri,
        )

    def onCallMediaState(self, prm: pj.OnCallMediaStateParam) -> None:
        ci = self.getInfo()
        for mi in ci.media:
            if (mi.type == pj.PJMEDIA_TYPE_AUDIO and
                    mi.status == pj.PJSUA_CALL_MEDIA_ACTIVE):
                aud = self.getAudioMedia(mi.index)
                # Wire to speaker and mic
                ep = pj.Endpoint.instance()
                ep.audDevManager().getPlaybackDevMedia().startTransmit(aud)
                aud.startTransmit(ep.audDevManager().getCaptureDevMedia())
                self.event_bus.emit(EventType.CALL_MEDIA_STATE,
                                   call_id=ci.id, audio_media=aud)
```

2. Implement `core/media.py`:
   - `list_audio_devices()` → returns list of input/output device info.
   - `set_audio_devices(input_id, output_id)` → configure active devices.
   - `inject_wav_file(call, wav_path)` → create `pj.AudioMediaPlayer`, connect to call's audio media.
   - `record_call(call, output_path)` → create `pj.AudioMediaRecorder`, connect to call's audio media.

**Test checkpoint:** Make a call to a SIP echo service or local Asterisk, verify two-way audio works, verify custom headers appear in a Wireshark capture or server logs.

---

### Step 6: GUI — Main Window & Dial Pad

**Goal:** Functional GUI that can register, dial, and display call state.

1. Create `gui/resources/style.qss` — implement a **dark theme**:
   - Background: `#1a1a2e` (deep navy)
   - Surface: `#16213e` (dark blue)
   - Primary accent: `#0f3460` (medium blue)
   - Highlight: `#e94560` (coral red) for call/hangup buttons
   - Text: `#eaeaea`
   - Use border-radius, subtle box-shadows, and smooth transitions for a modern, premium feel.

2. Implement `gui/main_window.py`:
   - `QMainWindow` with a central widget using `QHBoxLayout`:
     - **Left panel (220px fixed):** Call history list + contacts.
     - **Center panel (expanding):** Dial pad widget (top) + active call controls (bottom).
     - **Bottom dock:** Tabbed panel — "Custom Headers" | "SIP Trace" | "Settings".
   - Menu bar: File (Quit), Accounts (Add/Edit/Remove), Help (About).
   - Status bar: shows registration state, active call count.

3. Implement `gui/dialpad.py`:
   - `QWidget` containing:
     - `QLineEdit` for SIP URI input (editable, with placeholder: `sip:number@host`).
     - 4×3 grid of `QPushButton` (1–9, *, 0, #). Style: circular, 56px diameter, hover glow effect.
     - Call button (green), Hang Up button (red), below the grid.
   - On Call pressed: read URI from input, invoke `core` to make a call.
   - During active call, DTMF pad digits invoke `call.send_dtmf()`.

4. Implement `gui/call_panel.py`:
   - Shows active call info: remote URI, call duration (QTimer updating every second), call state.
   - Buttons: Hold/Resume toggle, Mute toggle, Transfer (opens input dialog), Record toggle.

5. Implement `gui/header_editor.py`:
   - `QTableWidget` with 2 columns: Header Name, Header Value.
   - "Add Row" button, "Remove Selected" button.
   - Reads/writes to `HeaderInjector` global headers.
   - Show a tooltip hint about supported variables: `${TIMESTAMP}`, `${RANDOM_UUID}`, etc.

6. Implement `gui/sip_trace.py`:
   - `QPlainTextEdit` (read-only) that subscribes to `EventType.SIP_MESSAGE_LOG`.
   - Syntax highlighting: SIP methods (INVITE, ACK, BYE) in one color, response codes in another, headers in another.
   - Filter bar: checkboxes for methods, direction (inbound/outbound).
   - "Clear" and "Copy All" buttons.

7. Implement `gui/account_dialog.py`:
   - `QDialog` with fields matching `AccountConfig` model.
   - "Test" button that attempts registration and reports result.

8. Implement `gui/audio_settings.py`:
   - Dropdowns for input device, output device.
   - Volume sliders (using `pj.Endpoint.instance().audDevManager()`).
   - "Test Audio" button (plays a short tone).

9. Implement `gui/call_history.py`:
   - `QListWidget` showing recent calls (direction icon, remote URI, timestamp, duration).
   - Double-click to redial.
   - Persist to a local SQLite database (`~/.phonesimul/call_history.db`).

10. Implement `gui/utils.py`:
    - `ThreadSafeSignal` class: bridges PJSIP thread callbacks to Qt main thread using `pyqtSignal` / `Signal`.

**Test checkpoint:** Launch GUI, register an account, make a call, see SIP trace, add custom headers, verify headers in trace.

---

### Step 7: CLI Mode

**Goal:** Full CLI for scripted use, CI/CD, and headless environments.

1. Implement `cli/runner.py` using Click:

```python
import click

@click.group()
@click.option("--config", "-c", default="configs/default.yaml", help="Config file path")
@click.pass_context
def cli(ctx, config):
    """PhoneSimul CLI — SIP softphone for testing and automation."""
    ctx.ensure_object(dict)
    ctx.obj["config_path"] = config

@cli.command()
@click.argument("target")                              # sip:number@host
@click.option("--header", "-H", multiple=True)         # "X-Key: value"
@click.option("--duration", "-d", type=int, default=0) # 0 = until manual hangup
@click.option("--play-audio", type=click.Path())       # WAV file to inject
@click.option("--record", type=click.Path())            # Record to file
@click.option("--dtmf", type=str)                       # DTMF digits to send after connect
@click.option("--dtmf-delay", type=float, default=2.0)  # Seconds to wait before DTMF
@click.pass_context
def call(ctx, target, header, duration, play_audio, record, dtmf, dtmf_delay):
    """Make a single SIP call."""
    # Parse headers from "Name: Value" format
    # Initialize engine, account, make call
    # Wait for duration or Ctrl+C
    ...

@cli.command()
@click.argument("scenario_file", type=click.Path(exists=True))
@click.pass_context
def scenario(ctx, scenario_file):
    """Execute a YAML test scenario."""
    ...

@cli.command()
@click.argument("target")
@click.option("--rate", type=int, default=1, help="Calls per second")
@click.option("--max-calls", type=int, default=10)
@click.option("--duration", type=int, default=60, help="Test duration in seconds")
@click.option("--report-format", type=click.Choice(["text", "json", "csv"]), default="text")
@click.option("--report-file", type=click.Path())
@click.pass_context
def loadtest(ctx, target, rate, max_calls, duration, report_format, report_file):
    """Run a load test — generate bulk concurrent calls."""
    ...
```

2. Implement `cli/scenario.py`:
   - Parse YAML scenario files (format defined below).
   - Execute steps sequentially: `call`, `wait`, `send_dtmf`, `wait_for_audio`, `hangup`, `assert`.
   - Return pass/fail with details.

3. Implement `cli/reporter.py`:
   - Collect stats during load test: calls_attempted, calls_connected, calls_failed, avg_pdd, avg_duration.
   - Output to stdout (pretty table), JSON file, or CSV file.

4. Wire `__main__.py`:

```python
import sys

def main():
    if "--cli" in sys.argv:
        sys.argv.remove("--cli")
        from phonesimul.cli.runner import cli
        cli()
    else:
        from phonesimul.gui.main_window import launch_gui
        launch_gui()

if __name__ == "__main__":
    main()
```

**Test checkpoint:** `phonesimul --cli call sip:echo@server --header "X-Test: 1" --duration 10` succeeds.

---

### Step 8: Scenario File Format

Implement support for this exact YAML schema in `cli/scenario.py`:

```yaml
name: "IVR Main Menu Test"
description: "Navigates IVR: press 1 for sales, then press 2 for billing"
account: configs/my_account.yaml

steps:
  - action: call
    target: "sip:8001@pbx.example.com"
    headers:
      - name: "X-Test-Run"
        value: "${RANDOM_UUID}"
    timeout: 30

  - action: wait
    duration: 5              # seconds

  - action: send_dtmf
    digits: "1"
    method: rfc2833           # or sip_info

  - action: wait
    duration: 3

  - action: send_dtmf
    digits: "2"

  - action: play_audio
    file: "audio/test_prompt.wav"  # inject into RTP stream

  - action: wait
    duration: 10

  - action: hangup

assertions:
  - type: call_connected
    expected: true
  - type: min_duration
    expected: 15
  - type: no_errors
    expected: true
```

Supported actions: `call`, `wait`, `send_dtmf`, `play_audio`, `record_start`, `record_stop`, `hangup`, `hold`, `unhold`.

Supported assertion types: `call_connected`, `min_duration`, `max_duration`, `no_errors`, `response_code`.

---

### Step 9: Load Testing Mode

**Goal:** CLI-only, headless, high-performance bulk call generation.

1. In `cli/runner.py`'s `loadtest` command:
   - Initialize engine with `max_calls` set to the `--max-calls` value.
   - Create a call generator loop: spawn `--rate` calls per second until `--max-calls` is reached or `--duration` expires.
   - Each call follows a simple scenario: INVITE → wait for 200 OK → hold for X seconds → BYE.
   - Track per-call metrics: setup time (INVITE sent → 200 received), duration, final status code.

2. Optimize for performance:
   - Disable echo cancellation in load test mode.
   - Use null audio device (`pj.Endpoint.instance().audDevManager().setNullDev()`).
   - Reduce log level to 2 or lower.
   - Set clock rate to 8000.

3. Statistics to collect and report:
   - `calls_attempted`: Total INVITE sent.
   - `calls_connected`: Total 200 OK received.
   - `calls_failed`: Total non-2xx final responses.
   - `calls_timeout`: Total calls exceeding timeout.
   - `avg_pdd_ms`: Average post-dial delay in milliseconds.
   - `avg_duration_s`: Average call duration.
   - `max_concurrent`: Peak concurrent active calls.
   - `error_breakdown`: Dict of SIP response codes → counts.

**Test checkpoint:** `phonesimul --cli loadtest sip:echo@server --rate 5 --max-calls 50 --duration 30 --report-format json --report-file results.json` → produces valid JSON report with all stats.

---

### Step 10: Plugin System

**Goal:** Allow third-party Python modules to extend PhoneSimul.

1. Implement `plugins/base.py`:

```python
from abc import ABC, abstractmethod
from phonesimul.core.events import EventBus

class PhoneSimulPlugin(ABC):
    @property
    @abstractmethod
    def name(self) -> str: ...

    @property
    @abstractmethod
    def version(self) -> str: ...

    @abstractmethod
    def initialize(self, event_bus: EventBus, engine) -> None: ...

    @abstractmethod
    def shutdown(self) -> None: ...
```

2. Implement `plugins/loader.py`:
   - Scan a configurable plugin directory (`~/.phonesimul/plugins/`).
   - Each plugin is a `.py` file containing a class that subclasses `PhoneSimulPlugin`.
   - Use `importlib.util.spec_from_file_location` to load modules dynamically.
   - Call `initialize()` on load, `shutdown()` on app exit.
   - Log plugin name + version on load.

3. Create example plugins in `plugins/examples/`:
   - `auto_dtmf.py` — Subscribes to `CALL_MEDIA_STATE`, waits 3 seconds, sends a configurable DTMF sequence.
   - `custom_header_generator.py` — Adds a cryptographic timestamp header to every outgoing INVITE.

---

### Step 11: Testing & CI

1. Write all unit tests in `tests/unit/`:
   - `test_headers.py`: variable resolution, header merging, edge cases (empty value, special chars).
   - `test_config.py`: valid config, missing fields (defaults applied), invalid values (ValidationError).
   - `test_scenario.py`: parse valid scenario, reject invalid actions, reject missing required fields.
   - `test_call.py`: call state transitions, DTMF method selection.
   - `test_account.py`: account config to PJSUA2 AccountConfig mapping.

2. Write integration tests in `tests/integration/` (require Docker Asterisk):
   - `test_registration.py`: register, verify 200 OK, unregister.
   - `test_call_flow.py`: register, call extension, verify connected, send DTMF, hangup.

3. Create `.github/workflows/ci.yml`:

```yaml
name: CI
on: [push, pull_request]

jobs:
  lint:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-python@v5
        with: { python-version: "3.12" }
      - run: pip install ruff mypy
      - run: ruff check src/
      - run: mypy src/phonesimul/

  test:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-python@v5
        with: { python-version: "3.12" }
      - run: bash scripts/build_pjsip.sh
      - run: pip install -e ".[dev]"
      - run: pytest tests/unit/ -v

  integration:
    runs-on: ubuntu-latest
    services:
      asterisk:
        image: andrius/asterisk:latest
        ports: ["5060:5060/udp", "5060:5060/tcp"]
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-python@v5
        with: { python-version: "3.12" }
      - run: bash scripts/build_pjsip.sh
      - run: pip install -e ".[dev]"
      - run: pytest tests/integration/ -v
```

---

### Step 12: Packaging & Distribution

1. Create `scripts/package.py`:
   - Use PyInstaller to create single-file executables:
     ```bash
     pyinstaller --onefile --name phonesimul --add-data "configs:configs" src/phonesimul/__main__.py
     ```
   - Or use Nuitka for better performance:
     ```bash
     nuitka --standalone --onefile --output-filename=phonesimul src/phonesimul/__main__.py
     ```

2. Create `.github/workflows/release.yml`:
   - Trigger on tag push (`v*`).
   - Build matrix: Windows (exe), Linux (AppImage), macOS (dmg).
   - Upload artifacts to GitHub Releases.

---

## Supported SIP Features Checklist

The implementation must support all of these. Check each off during development:

### Registration
- [ ] REGISTER with configurable expiry
- [ ] Digest auth (MD5, SHA-256)
- [ ] Multiple simultaneous accounts
- [ ] Auto re-registration on expiry
- [ ] Unregister on shutdown (Expires: 0)

### Transports
- [ ] UDP (default, port 5060)
- [ ] TCP
- [ ] TLS (with configurable CA/cert/key files)
- [ ] WebSocket (WS/WSS) — for WebRTC gateway interop

### Call Features
- [ ] Outbound INVITE
- [ ] Inbound call answer / reject (486) / busy (600)
- [ ] Hold / Resume (re-INVITE)
- [ ] Blind transfer (REFER)
- [ ] Attended transfer
- [ ] DTMF: RFC 2833 (in-band RTP events)
- [ ] DTMF: SIP INFO (out-of-band)
- [ ] Multi-line (2+ concurrent calls)
- [ ] Call timer

### Custom Headers
- [ ] Global headers (applied to all outgoing requests)
- [ ] Per-call headers
- [ ] Per-method headers (INVITE only, REGISTER only, etc.)
- [ ] Variable templating: `${TIMESTAMP}`, `${RANDOM_UUID}`, `${CALL_ID}`, `${CALLER_NUMBER}`, `${CALLEE_NUMBER}`
- [ ] Custom SDP attributes
- [ ] Custom message body (e.g., `application/custom+xml`)

### Media
- [ ] G.711 µ-law (PCMU)
- [ ] G.711 A-law (PCMA)
- [ ] Opus (if available in PJSIP build)
- [ ] Configurable codec priority
- [ ] Audio device enumeration and selection
- [ ] Echo cancellation (WebRTC AEC)
- [ ] WAV file injection into RTP stream
- [ ] Call recording to WAV
- [ ] Null audio device for headless/load testing

### Security
- [ ] SRTP (SDES key exchange): disabled / optional / mandatory
- [ ] TLS for signaling
- [ ] Credential storage (OS keyring or encrypted file — never plaintext in config)

### NAT Traversal
- [ ] STUN client
- [ ] TURN client
- [ ] ICE (full, not lite)
- [ ] rport in Via
- [ ] Keep-alive (CRLF for TCP/TLS, OPTIONS ping for UDP)

---

## Performance Targets

| Metric | Target |
|:---|:---|
| RAM — GUI idle, 1 account | < 60 MB |
| RAM — GUI, 1 active call | < 80 MB |
| RAM — CLI, 1 call, no GUI | < 30 MB |
| Startup — GUI | < 3 seconds |
| Startup — CLI | < 1 second |
| Call setup overhead (software-added) | < 50 ms |
| DTMF injection latency | < 20 ms |
| Load test — concurrent calls, no media | 500+ |
| Load test — concurrent calls, with media | 50+ |

---

## GUI Design Specifications

### Theme: Dark, Modern, Professional
- **Background:** `#1a1a2e`
- **Surface/Card:** `#16213e`
- **Primary:** `#0f3460`
- **Accent/Highlight:** `#e94560`
- **Success (registered/connected):** `#4ecca3`
- **Text primary:** `#eaeaea`
- **Text secondary:** `#a0a0b0`
- **Font:** System default or "Inter" / "Segoe UI" if available
- **Border radius:** 8px on cards/panels, 50% on dial pad buttons
- **Transitions:** 150ms ease on hover/focus state changes

### Minimum Window Size
- Width: 900px
- Height: 650px
- Resizable, with proper `QSplitter` for left/center panels.

### Accessibility
- All interactive elements must have `setAccessibleName()`.
- Keyboard navigation: Tab through all controls, Enter to activate buttons.
- High-contrast text (WCAG AA minimum: 4.5:1 contrast ratio).

---

## Error Handling Rules

1. **Never crash on SIP errors.** All PJSUA2 exceptions must be caught, logged, and surfaced to the user via `EventBus.emit(EventType.ERROR, ...)`.
2. **Never block the UI thread.** All PJSIP operations run on background threads; use Qt signals to update UI.
3. **Graceful shutdown.** On app exit: unregister all accounts (REGISTER with Expires: 0), hang up all active calls, then `ep.libDestroy()`.
4. **Config validation on load.** If config is invalid, show a clear error message and open the settings dialog (GUI) or print error and exit (CLI).
5. **Network errors.** If transport fails, retry with exponential backoff (1s, 2s, 4s, ..., max 60s). Emit `EventType.ERROR` on each failure.

---

## File Encoding & Style

- All Python files: UTF-8, LF line endings.
- All YAML files: UTF-8, 2-space indentation.
- Python style: Ruff-formatted (default profile), type hints on all public functions, docstrings on all public classes and methods.
- Max line length: 100 characters.
