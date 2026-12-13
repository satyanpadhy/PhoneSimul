"""PJSIP SIP account: registration with backoff, incoming calls, config mapping."""

from __future__ import annotations

import logging
import random
from typing import TYPE_CHECKING, Any

from phonesimul.core.call_base import BaseAccount, CallDirection, CallServices
from phonesimul.core.config import AccountConfig, AppConfig, parse_sip_uri
from phonesimul.core.errors import describe_pj_error
from phonesimul.core.events import EventType

if TYPE_CHECKING:
    from phonesimul.core.call import PjsuaCall
    from phonesimul.core.engine import PhoneEngine
    from phonesimul.core.worker import TimerHandle

logger = logging.getLogger(__name__)

try:
    import pjsua2 as pj

    PJSIP_AVAILABLE = True
except ImportError:
    pj = None  # type: ignore[assignment]
    PJSIP_AVAILABLE = False

AUTH_FAILURE_CODES = (401, 403, 407)


def with_transport_param(uri: str, transport: str) -> str:
    """Add ;transport=tcp|tls to a sip: URI that has none, so requests use the account's
    transport instead of failing with 'unsupported transport'."""
    if not uri or transport == "udp" or uri.startswith("sips:"):
        return uri
    parts = parse_sip_uri(uri)
    if parts is None or "transport=" in parts["params"].lower():
        return uri
    return f"{uri};transport={transport}"


def with_lr(uri: str) -> str:
    """Proxies must be loose-routing (;lr) or PJSIP falls back to strict routing."""
    return uri if ";lr" in uri.lower() else f"{uri};lr"


def format_id_uri(acc: AccountConfig) -> str:
    if not acc.display_name:
        return acc.sip_uri
    name = acc.display_name.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{name}" <{acc.sip_uri}>'


def _enum(*names: str, default: int = 0) -> int:
    for name in names:
        if hasattr(pj, name):
            return int(getattr(pj, name))
    return default


def build_account_config(
    acc: AccountConfig,
    app: AppConfig,
    transport_id: int,
    password: str,
    reg_headers: list[tuple[str, str]] | None = None,
) -> Any:
    """Map AccountConfig (+ global NAT/security/media) to pj.AccountConfig."""
    cfg = pj.AccountConfig()
    cfg.idUri = format_id_uri(acc)

    reg = cfg.regConfig
    reg.registrarUri = with_transport_param(acc.registrar, acc.transport)
    reg.registerOnAdd = bool(acc.registrar) and acc.register_on_start
    reg.timeoutSec = acc.reg_expiry
    reg.retryIntervalSec = 0  # PhoneSimul does its own jittered exponential backoff
    reg.dropCallsOnFail = False
    reg.unregWaitMsec = int(app.engine.shutdown_timeout * 1000)
    for name, value in reg_headers or ():
        hdr = pj.SipHeader()
        hdr.hName, hdr.hValue = name, value
        reg.headers.append(hdr)

    sip = cfg.sipConfig
    for proxy in acc.proxy:
        sip.proxies.append(with_lr(with_transport_param(proxy, acc.transport)))
    if acc.auth_username:
        sip.authCreds.append(pj.AuthCredInfo("digest", acc.auth_realm or "*", acc.auth_username, 0, password))
    sip.transportId = transport_id

    call = cfg.callConfig
    call.timerUse = {
        "inactive": _enum("PJSUA_SIP_TIMER_INACTIVE", default=0),
        "optional": _enum("PJSUA_SIP_TIMER_OPTIONAL", default=1),
        "required": _enum("PJSUA_SIP_TIMER_REQUIRED", default=2),
        "always": _enum("PJSUA_SIP_TIMER_ALWAYS", default=3),
    }[acc.session_timer]
    call.prackUse = {
        "inactive": _enum("PJSUA_100REL_NOT_USED", default=0),
        "required": _enum("PJSUA_100REL_MANDATORY", default=1),
        "optional": _enum("PJSUA_100REL_OPTIONAL", default=2),
    }[acc.prack]

    nat_cfg, nat = cfg.natConfig, app.nat
    nat_cfg.iceEnabled = nat.ice_enabled
    nat_cfg.contactRewriteUse = 1 if nat.rewrite_contact else 0
    nat_cfg.viaRewriteUse = 1 if nat.rewrite_via else 0
    nat_cfg.sdpNatRewriteUse = 1 if nat.sdp_nat_rewrite else 0
    nat_cfg.udpKaIntervalSec = nat.keepalive_interval
    if nat.turn_server:
        nat_cfg.turnEnabled = True
        nat_cfg.turnServer = nat.turn_server
        nat_cfg.turnUserName = nat.turn_username
        nat_cfg.turnPasswordType = 0
        nat_cfg.turnPassword = nat.turn_password
        nat_cfg.turnConnType = _enum(f"PJ_TURN_TP_{nat.turn_transport.upper()}", default=17)

    med = cfg.mediaConfig
    med.transportConfig.port = app.media.rtp_port
    med.transportConfig.portRange = app.media.rtp_port_range
    if nat.public_address:
        med.transportConfig.publicAddress = nat.public_address
    sec = app.security
    med.srtpUse = {
        "disabled": _enum("PJMEDIA_SRTP_DISABLED", default=0),
        "optional": _enum("PJMEDIA_SRTP_OPTIONAL", default=1),
        "mandatory": _enum("PJMEDIA_SRTP_MANDATORY", default=2),
    }[sec.srtp_mode]
    # PJSIP's default requires TLS signalling whenever SRTP is on, which rejects every
    # UDP/TCP call with PJSIP_ESESSIONINSECURE. "auto" only requires it on TLS accounts.
    med.srtpSecureSignaling = {
        "auto": 1 if acc.transport == "tls" else 0,
        "none": 0,
        "tls": 1,
        "sips": 2,
    }[sec.srtp_secure_signaling]
    return cfg


class PjsuaAccount(BaseAccount):
    """A registered (or local) PJSIP account."""

    def __init__(self, config: AccountConfig, services: CallServices, engine: PhoneEngine) -> None:
        super().__init__(config, services)
        self.engine = engine
        self._pj: Any = None
        self._retry_timer: TimerHandle | None = None
        self._attempts = 0
        self._auth_failures = 0
        self._closing = False
        self._want_registered = False

    @property
    def pj_account(self) -> Any:
        return self._pj

    def create(self) -> None:
        """Create the PJSIP account (worker thread)."""
        password = self.config.resolve_password()
        tid = self.engine.transport_id(self.config.transport)
        reg_headers = self.services.injector.headers_for(
            "REGISTER", [self.config.headers], {"account": self.id, "caller": self.sip_uri}
        )
        cfg = build_account_config(self.config, self.services.config, tid, password, reg_headers)
        self._pj = _PjAccount(self)
        self._want_registered = bool(cfg.regConfig.registerOnAdd)
        self._pj.create(cfg, False)
        logger.info("Account %s created (%s, register=%s)", self.id, self.sip_uri, self._want_registered)

    # ── Registration (public: any thread) ──────────────────────

    def register(self) -> None:
        def do() -> None:
            self._want_registered = True
            self._attempts = self._auth_failures = 0
            if self._pj is not None:
                self._pj.setRegistration(True)

        self.services.worker.call(do)

    def unregister(self) -> None:
        def do() -> None:
            self._want_registered = False
            self._cancel_retry()
            if self._pj is not None and self.is_registered:
                try:
                    self._pj.setRegistration(False)
                except Exception as exc:
                    logger.warning("Unregister %s failed: %s", self.id, describe_pj_error(exc))

        self.services.worker.call(do)

    def shutdown(self) -> None:
        """Delete the account (PJSIP sends REGISTER Expires: 0). Worker thread or any."""

        def do() -> None:
            self._closing = True
            self._cancel_retry()
            if self._pj is not None:
                try:
                    self._pj.shutdown()
                except Exception:
                    logger.exception("Error shutting down account %s", self.id)
                self._pj = None
            self.is_registered = False

        if self.services.worker.is_running:
            self.services.worker.call(do)

    def create_call(self, direction: CallDirection = CallDirection.OUTGOING) -> PjsuaCall:
        from phonesimul.core.call import PjsuaCall

        return PjsuaCall(self, direction)

    # ── Callbacks (worker thread) ───────────────────────────────

    def _on_reg_state(self, code: int, reason: str, expires: int) -> None:
        self._set_registration(code, reason, expires)
        ok = 200 <= code < 300
        logger.log(
            logging.INFO if ok else logging.WARNING,
            "Registration %s: %d %s (expires %ds)",
            self.id, code, reason, expires,
        )  # fmt: skip
        if ok:
            self._attempts = self._auth_failures = 0
            return
        if self._closing or not self._want_registered:
            return
        if code in AUTH_FAILURE_CODES:
            self._auth_failures += 1
            if self._auth_failures >= self.config.reg_max_auth_failures:
                self._want_registered = False
                message = (
                    f"Registration of {self.id} rejected {self._auth_failures}x with {code} "
                    f"{reason}: check the credentials. Retries stopped to avoid account lockout."
                )
                logger.error(message)
                self.services.event_bus.emit(EventType.ERROR, source="account", message=message)
                return
        self._schedule_retry()

    def _schedule_retry(self) -> None:
        self._cancel_retry()
        self._attempts += 1
        base = min(float(self.config.reg_retry_max), 2.0 ** (self._attempts - 1))
        delay = base * random.uniform(0.8, 1.2)  # jitter: thousands of agents must not sync up
        logger.info("Retrying registration of %s in %.1fs (attempt %d)", self.id, delay, self._attempts)
        self._retry_timer = self.services.worker.call_later(delay, self._retry)

    def _retry(self) -> None:
        self._retry_timer = None
        if self._pj is not None and self._want_registered and not self._closing:
            try:
                self._pj.setRegistration(True)
            except Exception as exc:
                logger.warning("Re-register of %s failed: %s", self.id, describe_pj_error(exc))
                self._schedule_retry()

    def _cancel_retry(self) -> None:
        if self._retry_timer is not None:
            self._retry_timer.cancel()
            self._retry_timer = None

    def _on_incoming(self, pj_call_id: int) -> None:
        from phonesimul.core.call import PjsuaCall

        call = PjsuaCall(self, CallDirection.INCOMING)
        call._attach(pj_call_id)
        handler = self.services.on_incoming
        if handler is None:
            call._do_hangup(486)
            return
        handler(call)


if PJSIP_AVAILABLE:

    class _PjAccount(pj.Account):
        """pj.Account subclass forwarding callbacks to the PjsuaAccount wrapper."""

        def __init__(self, owner: PjsuaAccount) -> None:
            super().__init__()
            self._owner = owner

        def onRegState(self, prm: Any) -> None:
            try:
                self._owner._on_reg_state(int(prm.code), str(prm.reason), int(prm.expiration))
            except Exception:
                logger.exception("onRegState failed")

        def onIncomingCall(self, prm: Any) -> None:
            try:
                self._owner._on_incoming(prm.callId)
            except Exception:
                logger.exception("onIncomingCall failed")
