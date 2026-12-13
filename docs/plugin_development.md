# Plugin development

Plugins are Python classes that react to PhoneSimul events and use the application API. For example, a plugin can add signed headers, auto-send DTMF, push call results to a dashboard, or answer calls according to your own rules.

## The base class

```python
from phonesimul.plugins.base import PhoneSimulPlugin

class MyPlugin(PhoneSimulPlugin):
    name = "my_plugin"          # unique; used by plugins.allow / plugins.settings
    version = "1.0.0"
    description = "What it does"

    def configure(self, settings: dict) -> None:   # optional; default stores self.settings
        super().configure(settings)

    def initialize(self, event_bus, app) -> None:  # required
        ...

    def shutdown(self) -> None:                     # required
        ...
```

| Hook | When | Notes |
|---|---|---|
| `configure(settings)` | Before `initialize` | Receives `plugins.settings.<name>` from the config. The default implementation stores it in `self.settings` |
| `initialize(event_bus, app)` | After the SIP stack and accounts are up | Subscribe to events here. `app` is the `PhoneSimulApp` |
| `shutdown()` | First step of application shutdown (in reverse load order) | Unsubscribe; release resources |

An exception in any hook is logged and that plugin is skipped. It never stops PhoneSimul.

### What `app` gives you

| Attribute / method | Use |
|---|---|
| `app.header_injector` | `register_variable(name, fn)`, `unregister_variable`, `add_rule(HeaderRule(...))`, `add_global_header(name, value, methods)`, `resolve(template, ctx)` |
| `app.make_call(uri, account=..., headers=[...])` | Place calls; returns a call object |
| `app.accounts`, `app.get_account(ref)` | Accounts (`id`, `sip_uri`, `is_registered`, `register()`, `unregister()`) |
| `app.calls`, `app.active_calls`, `app.get_call(id)` | Live calls |
| `app.worker.call_later(delay, fn)` | Schedule work on the SIP worker thread |
| `app.worker.submit(fn)` | Run something on the SIP worker; returns a Future |
| `app.config` | The validated `AppConfig` |
| `app.demo` | True in demo mode |
| `app.incoming_policy` | Override the incoming call policy (`IncomingCallPolicy`) |

Call objects offer:

- **Control:** `answer()`, `reject(code)`, `hangup()`, `hold()`, `unhold()`, `send_dtmf(digits, method)`, `transfer(uri)`, `transfer_attended(other)`, `set_mute()`, `play_file(path, loop)`, `start_recording(path)`, `stop_recording()`.
- **State:** `id`, `direction`, `state`, `remote_uri`, `sip_call_id`, `last_status_code`, `metrics`, `messages`, `dtmf_received`, `user_data` (a dict for your own state).

## Threading rules

Event handlers run **on the SIP worker thread**, the same thread that drives the SIP stack:

1. **Never block** in a handler: no `time.sleep`, network calls or long computations. A blocked handler freezes all signalling.
2. **Schedule delayed work** with `app.worker.call_later(seconds, fn)`, which runs `fn` later on the worker.
3. **Do slow I/O on your own thread** (e.g. a `queue.Queue` consumed by a background thread that posts to an HTTP API).
4. **Call methods** (`call.send_dtmf()`, `call.hangup()`, ...) are safe from any thread, including the worker.
5. **The `wait_*` helpers** (`wait_for_answer`, `wait_for_audio`, ...) block, so they must **never** be called from a handler.

## Events

Subscribe with `event_bus.subscribe(EventType.X, handler)`; it returns a function that unsubscribes. Handlers receive keyword arguments, so always accept `**_` to stay compatible when keys are added.

| Event | Payload |
|---|---|
| `REGISTRATION_STATE` | `account`, `account_id`, `account_uri`, `code`, `reason`, `is_registered`, `expires` |
| `CALL_STATE` | `call`, `call_id`, `state` (CallState), `state_text`, `last_status_code`, `last_reason`, `remote_uri`, `direction`, `duration` |
| `INCOMING_CALL` | `call`, `call_id`, `remote_uri`, `account_uri`, `account` |
| `CALL_MEDIA_STATE` | `call`, `call_id`, `active`, `on_hold`, `remote_hold` |
| `TRANSFER_STATUS` | `call`, `call_id`, `status_code`, `reason`, `final` |
| `DTMF_RECEIVED` | `call`, `call_id`, `digit`, `method` |
| `PLAYBACK_FINISHED` | `call`, `call_id`, `path` |
| `SIP_MESSAGE_LOG` | `direction` (`send`/`recv`), `message` (full text). Only with `engine.sip_trace` |
| `ENGINE_STATE` | `state` (`started`/`stopped`) |
| `ERROR` | `source`, `message`, optionally `call`, `call_id` |

`event_bus.subscribe_all(handler)` receives every event with an extra `event_type=` argument.

An `INCOMING_CALL` handler may answer or reject the call itself. If it does, the configured policy is skipped.

## Examples

### Auto-DTMF (shipped: `plugins/examples/auto_dtmf.py`)

```python
def initialize(self, event_bus, app):
    self._app = app
    self._unsubscribe = event_bus.subscribe(EventType.CALL_STATE, self._on_call_state)

def _on_call_state(self, call=None, state_text="", **_):
    if call is not None and state_text == "CONFIRMED":
        # schedule - never sleep in a handler
        self._app.worker.call_later(self.delay, lambda: self._send(call))
```

```yaml
plugins:
  settings:
    auto_dtmf: {digits: "1234#", delay: 3.0, method: auto, direction: outgoing}
```

### Signed timestamp variable (shipped: `plugins/examples/custom_header_generator.py`)

This plugin registers `${SIGNED_TIMESTAMP}` (an HMAC-SHA256 of the time and Call-ID, keyed from an environment variable), and can optionally add it as a header to every INVITE:

```yaml
headers:
  - {name: X-Timestamp-Sig, value: "${SIGNED_TIMESTAMP}", methods: [INVITE]}
plugins:
  settings:
    timestamp_header: {key_env: PHONESIMUL_HMAC_KEY}
```

To use a shipped example, copy it into a plugin directory:

```bash
mkdir -p ~/.phonesimul/plugins
cp src/phonesimul/plugins/examples/auto_dtmf.py ~/.phonesimul/plugins/
```

## Discovery

| Source | How |
|---|---|
| Directories | Every `*.py` file (not starting with `_`) in `plugins.dirs` (default `~/.phonesimul/plugins`). All non-abstract `PhoneSimulPlugin` subclasses *defined in that file* are loaded |
| Entry points | Installed packages exposing the `phonesimul.plugins` group (`plugins.entry_points: true`) |

`plugins.allow: [name, ...]` loads only the named plugins. `plugins.enabled: false` disables plugins entirely. A plugin whose name is already loaded is skipped.

### Packaging a plugin

```toml
# pyproject.toml of your plugin package
[project]
name = "phonesimul-acme-headers"
version = "1.0.0"
dependencies = ["phonesimul>=0.2"]

[project.entry-points."phonesimul.plugins"]
acme_headers = "acme_headers.plugin:AcmeHeadersPlugin"
```

`pip install phonesimul-acme-headers`, and the plugin loads on the next start.

## Testing plugins

Use demo mode. Every event fires as it would with PJSIP:

```python
from phonesimul.app import PhoneSimulApp
from my_plugin import MyPlugin

app = PhoneSimulApp(demo=True, load_plugins=False)
app.initialize()
plugin = MyPlugin()
plugin.configure({"digits": "9"})
plugin.initialize(app.event_bus, app)
call = app.make_call("echo")
assert call.wait_for_answer(10)
assert call.wait_for_dtmf("9", timeout=10)     # demo "echo" returns our DTMF
plugin.shutdown()
app.shutdown()
```

Or run the CLI with a plugin directory: `phonesimul --demo call echo -d 5` loads `~/.phonesimul/plugins`.
