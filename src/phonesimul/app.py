"""Application facade used by every frontend (GUI, CLI, plugins, your own scripts).

    with PhoneSimulApp(config_path="phonesimul.yaml") as app:
        call = app.make_call("sip:1000@pbx.example.com", headers=["X-Test: 1"])
        if call.wait_for_answer(timeout=30):
            call.send_dtmf("123")
            call.hangup()

The app owns the SIP worker thread, the engine (PJSIP) or demo backend, accounts, the
call registry, header templating, the incoming-call policy and plugins.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Iterable
from datetime import datetime
from pathlib import Path
from typing import Any

from phonesimul.core.call_base import (
    BaseAccount,
    BaseCall,
    CallDirection,
    CallServices,
    CallState,
)
from phonesimul.core.config import (
    AccountConfig,
    AppConfig,
    IncomingCallPolicy,
    SdpAttribute,
    load_config,
    parse_sip_uri,
)
from phonesimul.core.errors import CallError, ConfigError, EngineUnavailableError
from phonesimul.core.events import EventBus, EventType
from phonesimul.core.headers import HeaderInjector, HeaderInput
from phonesimul.core.logging_setup import SipTraceFile
from phonesimul.core.media import MediaManager
from phonesimul.core.sip_message import MessageCapture
from phonesimul.core.worker import SipWorker

logger = logging.getLogger(__name__)

# Backwards-compatible re-exports
PhoneAccount = BaseAccount
PhoneCall = BaseCall


class PhoneSimulApp:
    """Central controller. Thread-safe; frontends call it from their own threads."""

    DEMO_ACCOUNT = AccountConfig(
        id="demo",
        display_name="Demo",
        sip_uri="sip:1001@demo.phonesimul",
        registrar="sip:demo.phonesimul",
        auth_username="1001",
    )

    def __init__(
        self,
        config: AppConfig | None = None,
        config_path: str | Path | None = None,
        demo: bool = False,
        *,
        capture_messages: bool = True,
        load_plugins: bool = True,
    ) -> None:
        if config is not None:
            self.config = config
        elif config_path is not None:
            self.config = load_config(config_path)
        else:
            self.config = AppConfig()
        self.demo = demo
        self.event_bus = EventBus()
        self.worker = SipWorker(poll_ms=self.config.engine.poll_interval_ms)
        self.header_injector = HeaderInjector(self.config.headers, self.config.sdp_attributes)
        self.capture = MessageCapture() if capture_messages and self.config.engine.sip_trace else None
        self.services = CallServices(
            event_bus=self.event_bus,
            worker=self.worker,
            injector=self.header_injector,
            config=self.config,
            capture=self.capture,
            on_ended=self._on_call_ended,
            on_incoming=self._on_incoming,
            register_call=self._track,
        )
        self.media_manager = MediaManager(self.worker, demo=demo)

        from phonesimul.core.engine import PhoneEngine

        self.engine = PhoneEngine(self.config, self.event_bus, self.worker)
        self.accounts: list[BaseAccount] = []
        self.incoming_policy: IncomingCallPolicy | None = None  # overrides account policies
        self.offline_reason = ""
        self._load_plugins = load_plugins
        self._calls: dict[int, BaseCall] = {}
        self._calls_lock = threading.Lock()
        self._trace_file: SipTraceFile | None = None
        self._unsubscribers: list[Any] = []
        self._initialized = False
        self._shutting_down = False

        from phonesimul.plugins.loader import PluginManager

        self.plugins = PluginManager()

    # ── Lifecycle ───────────────────────────────────────────────

    def __enter__(self) -> PhoneSimulApp:
        self.initialize()
        return self

    def __exit__(self, *exc: object) -> None:
        self.shutdown()

    @property
    def online(self) -> bool:
        """True when calls can be made (demo mode or a running SIP engine)."""
        return self._initialized and (self.demo or self.engine.is_running)

    def initialize(self, strict: bool = True) -> None:
        """Start the SIP stack, create accounts, load plugins.

        strict=False (GUI) keeps the app usable without PJSIP: `offline_reason` explains
        why calls are unavailable instead of raising.
        """
        if self._initialized:
            logger.warning("App already initialized")
            return
        self.worker.start()
        if self.capture is not None:
            capture = self.capture
            self._unsubscribers.append(
                self.event_bus.subscribe(
                    EventType.SIP_MESSAGE_LOG,
                    lambda direction="recv", message="", **_: capture.feed(direction, message),
                )
            )
        # Auto-answer media (playback/recording) starts once the call is up AND has audio,
        # whichever of the two events comes last
        self._unsubscribers.append(
            self.event_bus.subscribe(EventType.CALL_MEDIA_STATE, self._start_auto_media)
        )
        self._unsubscribers.append(self.event_bus.subscribe(EventType.CALL_STATE, self._start_auto_media))
        if self.config.logging.sip_trace_file:
            self._trace_file = SipTraceFile(self.config.logging.sip_trace_file)
            self._trace_file.attach(self.event_bus)

        if self.demo:
            if not self.config.accounts:
                self.config.accounts.append(self.DEMO_ACCOUNT.model_copy(deep=True))
        else:
            try:
                self.engine.start(self.media_manager)
            except EngineUnavailableError as exc:
                if strict:
                    self._stop_worker()
                    raise
                self.offline_reason = str(exc)
                logger.error("%s", exc)
                self.event_bus.emit(EventType.ERROR, source="engine", message=str(exc))

        self._initialized = True
        if self.demo or self.engine.is_running:
            for acc_cfg in list(self.config.accounts):
                try:
                    self._create_account(acc_cfg)
                except ConfigError as exc:
                    if strict:
                        self.shutdown()
                        raise
                    self.event_bus.emit(EventType.ERROR, source="account", message=str(exc))

        if self._load_plugins and self.config.plugins.enabled:
            self.plugins.discover_and_load_config(self.config.plugins, self.event_bus, self)
        logger.info(
            "PhoneSimul ready: %d account(s), backend=%s",
            len(self.accounts),
            "demo" if self.demo else ("pjsip" if self.engine.is_running else "offline"),
        )

    def shutdown(self) -> None:
        """Hang up calls, unregister accounts, stop the stack. Idempotent."""
        if self._shutting_down:
            return
        self._shutting_down = True
        try:
            if self._initialized:
                logger.info("PhoneSimul shutting down...")
                self.plugins.shutdown_all()
                self.hangup_all(timeout=self.config.engine.shutdown_timeout)
                self._release_calls()
                for account in self.accounts:
                    try:
                        account.shutdown()
                    except Exception:
                        logger.exception("Error shutting down account %s", account.id)
                self.accounts.clear()
                if not self.demo:
                    self.engine.shutdown()
            self._stop_worker()
            for unsubscribe in self._unsubscribers:
                unsubscribe()
            self._unsubscribers.clear()
            if self._trace_file is not None:
                self._trace_file.close()
                self._trace_file = None
            self.event_bus.clear()
        finally:
            self._initialized = False
            self._shutting_down = False

    def _stop_worker(self) -> None:
        if self.worker.is_running:
            self.worker.stop(timeout=self.config.engine.shutdown_timeout + 5)

    def _release_calls(self) -> None:
        """Drop pj.Call objects on the worker before the endpoint is destroyed."""
        with self._calls_lock:
            calls = list(self._calls.values())
            self._calls.clear()

        def release() -> None:
            for call in calls:
                rel = getattr(call, "_release", None)
                if rel is not None:
                    try:
                        rel()
                    except Exception:
                        logger.exception("Releasing call #%d failed", call.id)

        if self.worker.is_running:
            try:
                self.worker.call(release)
            except Exception:
                logger.exception("Releasing calls failed")

    # ── Accounts ────────────────────────────────────────────────

    def _create_account(self, acc_cfg: AccountConfig) -> BaseAccount:
        account: BaseAccount
        if self.demo:
            from phonesimul.core.demo import DemoAccount

            account = DemoAccount(acc_cfg, self.services)
        else:
            from phonesimul.core.account import PjsuaAccount

            account = PjsuaAccount(acc_cfg, self.services, self.engine)
        self.worker.call(account.create)  # type: ignore[attr-defined]
        self.accounts.append(account)
        return account

    def add_account(self, acc_cfg: AccountConfig) -> BaseAccount | None:
        """Add an account to the config and (if online) create/register it now."""
        if any(a.id == acc_cfg.id for a in self.config.accounts):
            raise ConfigError(f"an account with id {acc_cfg.id!r} already exists")
        self.config.accounts.append(acc_cfg)
        if self.online:
            return self._create_account(acc_cfg)
        return None

    def remove_account(self, ref: str | int) -> None:
        acc_cfg = self.config.get_account(ref)
        if acc_cfg is None:
            raise ConfigError(f"no account {ref!r}")
        account = self.get_account(acc_cfg.id)
        if account is not None:
            for call in self.active_calls:
                if call.account is account:
                    call.hangup()
            account.shutdown()
            self.accounts.remove(account)
        self.config.accounts.remove(acc_cfg)

    def update_account(self, ref: str | int, new_cfg: AccountConfig) -> BaseAccount | None:
        old = self.config.get_account(ref)
        if old is None:
            raise ConfigError(f"no account {ref!r}")
        index = self.config.accounts.index(old)
        if new_cfg.id != old.id and any(a.id == new_cfg.id for a in self.config.accounts):
            raise ConfigError(f"an account with id {new_cfg.id!r} already exists")
        self.remove_account(old.id)
        self.config.accounts.insert(index, new_cfg)
        if self.online:
            account = self._create_account(new_cfg)
            self.accounts.remove(account)
            self.accounts.insert(min(index, len(self.accounts)), account)
            return account
        return None

    def get_account(self, ref: str | int | None = None) -> BaseAccount | None:
        """Account by id, SIP URI or index (None = first)."""
        if not self.accounts:
            return None
        if ref is None or ref == "":
            return self.accounts[0]
        if isinstance(ref, int):
            return self.accounts[ref] if 0 <= ref < len(self.accounts) else None
        for acc in self.accounts:
            if ref in (acc.id, acc.sip_uri, acc.sip_uri.removeprefix("sip:")):
                return acc
        if ref.isdigit() and int(ref) < len(self.accounts):
            return self.accounts[int(ref)]
        return None

    def get_active_account(self, index: int = 0) -> BaseAccount | None:
        return self.get_account(index)

    # ── Calls ───────────────────────────────────────────────────

    def normalize_target(self, dest: str, account: BaseAccount) -> str:
        """Turn user input into a dialable URI: '1000' -> sip:1000@<account domain>."""
        target = dest.strip().strip("<>").strip()
        if not target or any(c.isspace() for c in target):
            raise CallError(f"invalid destination {dest!r}")
        if target.startswith("tel:"):
            return target
        if not target.startswith(("sip:", "sips:")):
            if "@" not in target:
                domain = account.config.domain
                if not domain:
                    raise CallError(f"{dest!r} has no host and account {account.id} has no domain")
                target = f"{target}@{domain}"
            target = f"sip:{target}"
        if parse_sip_uri(target) is None:
            raise CallError(f"invalid SIP URI {dest!r}")
        if not self.demo:
            from phonesimul.core.account import with_transport_param

            target = with_transport_param(target, account.config.transport)
        return target

    def make_call(
        self,
        dest_uri: str,
        account_index: int | str | None = None,
        extra_headers: Iterable[HeaderInput] | None = None,
        *,
        account: int | str | None = None,
        headers: Iterable[HeaderInput] | None = None,
        body: tuple[str, str] | None = None,
        sdp_attributes: Iterable[SdpAttribute] | None = None,
        variables: dict[str, Any] | None = None,
        index: int = 0,
    ) -> BaseCall:
        """Place an outbound call. Raises CallError (or EngineUnavailableError).

        `headers` are per-call; plain 'Name: value' strings / tuples apply to INVITE only,
        HeaderRule objects to the methods they name.
        """
        if not self.online:
            raise EngineUnavailableError(self.offline_reason or "PhoneSimul is not initialized")
        ref = account if account is not None else account_index
        acc = self.get_account(ref)
        if acc is None:
            raise CallError(f"no account {ref!r}" if ref not in (None, "") else "no account configured")
        limit = self.config.engine.max_calls
        if len(self.active_calls) >= limit:
            raise CallError(f"maximum concurrent calls reached ({limit}); raise engine.max_calls")
        target = self.normalize_target(dest_uri, acc)
        call = acc.create_call(CallDirection.OUTGOING)
        call.index = index
        if variables:
            call.user_data["vars"] = dict(variables)
        call.add_headers([*(extra_headers or ()), *(headers or ())])
        for attr in sdp_attributes or ():
            call.add_sdp_attribute(attr)
        if body is not None:
            call.set_body(*body)
        self._track(call)
        try:
            call.make_call(target)
        except Exception:
            self._untrack(call)
            raise
        return call

    @property
    def calls(self) -> list[BaseCall]:
        with self._calls_lock:
            return list(self._calls.values())

    @property
    def active_calls(self) -> list[BaseCall]:
        return [c for c in self.calls if not c.is_ended]

    def get_call(self, call_id: int) -> BaseCall | None:
        with self._calls_lock:
            return self._calls.get(call_id)

    def _track(self, call: BaseCall) -> None:
        with self._calls_lock:
            self._calls[call.id] = call

    def _untrack(self, call: BaseCall) -> None:
        with self._calls_lock:
            self._calls.pop(call.id, None)

    def _on_call_ended(self, call: BaseCall) -> None:
        # The registry only holds live calls; whoever made the call keeps its object
        self._untrack(call)

    def hangup_all(self, timeout: float = 5.0) -> None:
        """Hang up every call and wait (up to timeout) for them to end."""
        calls = self.active_calls
        for call in calls:
            try:
                call.hangup()
            except Exception as exc:
                logger.warning("Hangup of call #%d failed: %s", call.id, exc)
        deadline = time.monotonic() + timeout
        for call in calls:
            if not call.wait_until_ended(max(0.0, deadline - time.monotonic())):
                logger.warning("Call #%d did not end within %.1fs", call.id, timeout)

    def wait_idle(self, timeout: float = 30.0) -> bool:
        """Wait until no call is active."""
        deadline = time.monotonic() + timeout
        while self.active_calls:
            if time.monotonic() >= deadline:
                return False
            time.sleep(0.05)
        return True

    # ── Incoming calls (worker thread) ──────────────────────────

    def _on_incoming(self, call: BaseCall) -> None:
        policy = self.incoming_policy or call.account.config.incoming
        self._track(call)
        self.event_bus.emit(
            EventType.INCOMING_CALL,
            call=call,
            call_id=call.id,
            remote_uri=call.remote_uri,
            account_uri=call.account.sip_uri,
            account=call.account,
        )
        if call.is_ended:  # a subscriber already answered/rejected
            return
        if len(self.active_calls) > self.config.engine.max_calls or self._shutting_down:
            call._do_hangup(486)
            return
        if policy.action == "reject":
            call._do_hangup(policy.reject_code)
            return
        if call.state == CallState.INCOMING:
            call._do_answer(180)
        if policy.action == "answer":
            call.user_data["auto_media"] = policy
            if policy.answer_delay > 0:
                call._schedule(policy.answer_delay, lambda: self._auto_answer(call))
            else:
                self._auto_answer(call)
        if policy.ring_timeout > 0:

            def ring_timeout() -> None:
                if call.state in (CallState.INCOMING, CallState.EARLY):
                    logger.info("Incoming call #%d not answered in %.0fs", call.id, policy.ring_timeout)
                    call._do_hangup(480)

            call._schedule(policy.ring_timeout, ring_timeout)

    def _auto_answer(self, call: BaseCall) -> None:
        if call.state in (CallState.INCOMING, CallState.EARLY):
            try:
                call._do_answer(200)
            except Exception:
                logger.exception("Auto-answer of call #%d failed", call.id)

    def _start_auto_media(self, call: BaseCall | None = None, **_: Any) -> None:
        if call is None or "auto_media" not in call.user_data:
            return
        if not (call.is_active and call.audio_active):
            return
        policy: IncomingCallPolicy | None = call.user_data.pop("auto_media", None)
        if policy is None:
            return
        try:
            if policy.play_file:
                call.play_file(policy.play_file, loop=policy.loop_playback)
            if policy.record_dir:
                stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
                call.start_recording(str(Path(policy.record_dir) / f"{stamp}_call{call.id}.wav"))
        except Exception as exc:
            logger.error("Incoming call #%d media setup failed: %s", call.id, exc)
        if policy.max_duration > 0:
            call._schedule(policy.max_duration, lambda: call._do_hangup(0))
