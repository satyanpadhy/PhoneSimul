"""Configuration models, loading, validation and secret resolution.

Every setting lives in YAML validated by these Pydantic models. Unknown keys are rejected
(a typo such as `reg_expiry_sec` must fail loudly, not be silently ignored), and relative
file paths are resolved against the directory of the config file, not the current
working directory.

Config file search order (first hit wins):
    1. --config / explicit path
    2. $PHONESIMUL_CONFIG
    3. ./phonesimul.yaml
    4. ~/.phonesimul/config.yaml
    5. built-in defaults (no accounts)
"""

from __future__ import annotations

import logging
import os
import re
import stat
import tempfile
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import (
    AliasChoices,
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    field_validator,
    model_validator,
)

from phonesimul.core.errors import ConfigError

logger = logging.getLogger(__name__)

CONFIG_ENV_VAR = "PHONESIMUL_CONFIG"
USER_DIR = Path.home() / ".phonesimul"
USER_CONFIG = USER_DIR / "config.yaml"
CONFIG_VERSION = 1

_URI_RE = re.compile(
    r"^(?P<scheme>sips?):(?:(?P<user>[^@\s;]+)@)?(?P<host>\[[0-9a-fA-F:.]+\]|[^:;@\s>]+)"
    r"(?::(?P<port>\d{1,5}))?(?P<params>;[^\s]*)?$"
)
_HEADER_NAME_RE = re.compile(r"^[A-Za-z0-9!%'*+\-.^_`|~]+$")
_CODEC_RE = re.compile(r"^[A-Za-z0-9\-_.]+(/\d+(/\d+)?)?$")
_HOSTPORT_RE = re.compile(r"^[A-Za-z0-9\-.:\[\]]+$")

SIP_METHODS = ("INVITE", "REGISTER", "BYE", "REFER", "INFO", "RESPONSE")
# Headers the SIP stack builds itself; adding a second copy produces an invalid message.
RESERVED_HEADERS = frozenset(
    {
        "via", "v", "from", "f", "to", "t", "call-id", "i", "cseq", "content-length", "l",
        "content-type", "c", "contact", "m", "max-forwards", "route", "record-route",
    }
)  # fmt: skip
TransportType = Literal["udp", "tcp", "tls"]


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", validate_assignment=True, populate_by_name=True)


def parse_sip_uri(uri: str) -> dict[str, str] | None:
    """Split a SIP URI into scheme/user/host/port/params, or None if it is not a SIP URI."""
    m = _URI_RE.match(uri.strip().strip("<>"))
    return {k: (v or "") for k, v in m.groupdict().items()} if m else None


def _normalize_uri(value: str, field: str, allow_empty: bool = False) -> str:
    v = value.strip().strip("<>")
    if not v:
        if allow_empty:
            return ""
        raise ValueError(f"{field} must not be empty")
    if not v.startswith(("sip:", "sips:")):
        v = f"sip:{v}"
    if parse_sip_uri(v) is None:
        raise ValueError(f"{field} is not a valid SIP URI: {value!r}")
    return v


# ── Media / NAT / security ──────────────────────────────────────────


class MediaConfig(_Model):
    """Audio/media engine settings."""

    clock_rate: Literal[8000, 16000, 32000, 44100, 48000] = 16000
    snd_clock_rate: int = Field(default=0, ge=0, description="Sound device rate, 0 = clock_rate")
    echo_cancellation: bool = True
    ec_tail_len: int = Field(default=200, ge=0, le=1000)
    vad: bool = Field(default=False, description="Voice activity detection (silence suppression)")
    codecs: list[str] = Field(default_factory=lambda: ["PCMU/8000", "PCMA/8000"])
    codecs_exclusive: bool = Field(default=False, description="Disable every codec not listed in `codecs`")
    jitter_buffer_min: int = Field(default=-1, ge=-1)
    jitter_buffer_max: int = Field(default=-1, ge=-1)
    rtp_port: int = Field(default=4000, ge=0, le=65535, description="First RTP port, 0 = any")
    rtp_port_range: int = Field(default=0, ge=0, le=65535, description="0 = unlimited")
    null_audio: bool = Field(default=False, description="No sound card (headless servers)")
    capture_device: str = Field(default="", description="Input device name (substring)")
    playback_device: str = Field(default="", description="Output device name (substring)")

    @field_validator("codecs")
    @classmethod
    def _check_codecs(cls, v: list[str]) -> list[str]:
        for codec in v:
            if not _CODEC_RE.match(codec):
                raise ValueError(f"invalid codec id {codec!r} (expected e.g. 'PCMU/8000')")
        return v


class NatConfig(_Model):
    """NAT traversal. Off by default: for LAN PBXs STUN only adds delay and wrong addresses."""

    stun_servers: list[str] = Field(
        default_factory=list, validation_alias=AliasChoices("stun_servers", "stun_server")
    )
    stun_ignore_failure: bool = True
    ice_enabled: bool = False
    turn_server: str = ""
    turn_username: str = ""
    turn_password: str = Field(default="", repr=False)
    turn_transport: Literal["udp", "tcp", "tls"] = "udp"
    rewrite_contact: bool = Field(default=True, description="Fix Contact from rport/received")
    rewrite_via: bool = True
    sdp_nat_rewrite: bool = False
    keepalive_interval: int = Field(default=15, ge=0, description="UDP keep-alive seconds, 0=off")
    public_address: str = Field(default="", description="Address advertised in SIP/SDP")

    @field_validator("stun_servers", mode="before")
    @classmethod
    def _stun_list(cls, v: Any) -> Any:
        if isinstance(v, str):
            return [v] if v.strip() else []
        return v

    @field_validator("stun_servers")
    @classmethod
    def _check_stun(cls, v: list[str]) -> list[str]:
        for server in v:
            if not _HOSTPORT_RE.match(server):
                raise ValueError(f"invalid STUN server {server!r} (expected host[:port])")
        return v

    @model_validator(mode="after")
    def _turn_needs_ice(self) -> NatConfig:
        if self.turn_server and not self.ice_enabled:
            raise ValueError("turn_server requires ice_enabled: true")
        return self


class SecurityConfig(_Model):
    """TLS and SRTP settings."""

    srtp_mode: Literal["disabled", "optional", "mandatory"] = "disabled"
    srtp_secure_signaling: Literal["auto", "none", "tls", "sips"] = Field(
        default="auto",
        description="auto = require TLS for SRTP only on TLS accounts (PJSIP default rejects UDP)",
    )
    tls_ca_file: str = ""
    tls_cert_file: str = ""
    tls_privkey_file: str = ""
    tls_privkey_password: str = Field(default="", repr=False)
    tls_verify_server: bool = True
    tls_verify_client: bool = False
    tls_method: Literal["default", "tlsv1_2", "tlsv1_3"] = "default"


# ── Transports ──────────────────────────────────────────────────────


class TransportConfig(_Model):
    """A SIP listening transport."""

    type: TransportType = "udp"
    port: int = Field(default=0, ge=0, le=65535, description="0 = any free port")
    port_range: int = Field(default=0, ge=0, le=65535, description="Try port..port+range")
    bind_address: str = ""
    public_address: str = ""
    ipv6: bool = False


# ── Headers / SDP / body ────────────────────────────────────────────


class HeaderRule(_Model):
    """A custom SIP header. `methods` limits which outgoing messages carry it."""

    name: str
    value: str = ""
    methods: list[str] = Field(default_factory=lambda: ["*"])

    @field_validator("name")
    @classmethod
    def _check_name(cls, v: str) -> str:
        v = v.strip()
        if not _HEADER_NAME_RE.match(v):
            raise ValueError(f"invalid header name {v!r}")
        if v.lower() in RESERVED_HEADERS:
            raise ValueError(f"{v} is generated by the SIP stack and cannot be set")
        return v

    @field_validator("value")
    @classmethod
    def _check_value(cls, v: str) -> str:
        if "\r" in v or "\n" in v:
            raise ValueError("header value must not contain CR/LF")
        return v

    @field_validator("methods")
    @classmethod
    def _check_methods(cls, v: list[str]) -> list[str]:
        methods = [m.strip().upper() for m in v] or ["*"]
        for m in methods:
            if m != "*" and m not in SIP_METHODS:
                raise ValueError(f"unsupported method {m!r}; use * or {', '.join(SIP_METHODS)}")
        return methods


class SdpAttribute(_Model):
    """Extra SDP attribute line (a=name:value) added to every SDP PhoneSimul generates."""

    name: str
    value: str = ""
    level: Literal["session", "audio"] = "session"

    @field_validator("name")
    @classmethod
    def _check_name(cls, v: str) -> str:
        v = v.strip().removeprefix("a=")
        if not v or not re.match(r"^[A-Za-z0-9\-_.]+$", v):
            raise ValueError(f"invalid SDP attribute name {v!r}")
        return v

    @field_validator("value")
    @classmethod
    def _check_value(cls, v: str) -> str:
        if "\r" in v or "\n" in v:
            raise ValueError("SDP attribute value must not contain CR/LF")
        return v


class MessageBodyConfig(_Model):
    """A custom body for the initial INVITE, sent as an extra multipart/mixed part next to SDP."""

    content_type: str
    content: str = ""
    file: str = ""

    @field_validator("content_type")
    @classmethod
    def _check_ctype(cls, v: str) -> str:
        if not re.match(r"^[\w.+\-]+/[\w.+\-]+$", v.strip()):
            raise ValueError(f"invalid content type {v!r} (expected type/subtype)")
        return v.strip()

    @model_validator(mode="after")
    def _one_source(self) -> MessageBodyConfig:
        if self.content and self.file:
            raise ValueError("give either content or file, not both")
        return self

    def read(self) -> str:
        if self.file:
            try:
                return Path(self.file).read_text(encoding="utf-8")
            except OSError as exc:
                raise ConfigError(f"cannot read body file {self.file}: {exc}") from exc
        return self.content


# ── Accounts ────────────────────────────────────────────────────────


class IncomingCallPolicy(_Model):
    """What to do with incoming calls on an account (frontends may override)."""

    action: Literal["ring", "answer", "reject"] = "ring"
    answer_delay: float = Field(default=0.0, ge=0, le=3600)
    reject_code: int = Field(default=486, ge=400, le=699)
    ring_timeout: float = Field(default=60.0, ge=0, description="0 = ring forever")
    play_file: str = ""
    loop_playback: bool = False
    record_dir: str = ""
    max_duration: float = Field(default=0.0, ge=0, description="Auto hangup, 0 = never")


class AccountConfig(_Model):
    """A SIP account / user agent identity."""

    id: str = Field(default="", description="Short name used to select the account")
    display_name: str = ""
    sip_uri: str
    registrar: str = ""
    proxy: list[str] = Field(default_factory=list)
    auth_username: str = ""
    auth_password: str = Field(default="", repr=False)
    password_env: str = Field(default="", description="Read the password from this env var")
    password_file: str = Field(default="", description="Read the password from this file")
    password_keyring: bool = Field(default=False, description="Read from the OS keyring")
    auth_realm: str = "*"
    transport: TransportType = "udp"
    register_on_start: bool = Field(
        default=True, validation_alias=AliasChoices("register_on_start", "register")
    )
    reg_expiry: int = Field(default=300, ge=10, le=86400)
    reg_retry_max: int = Field(default=60, ge=1, le=3600, description="Backoff cap, seconds")
    reg_max_auth_failures: int = Field(default=3, ge=1, le=100)
    session_timer: Literal["inactive", "optional", "required", "always"] = "optional"
    prack: Literal["inactive", "optional", "required"] = "inactive"
    headers: list[HeaderRule] = Field(
        default_factory=list, validation_alias=AliasChoices("headers", "custom_headers")
    )
    sdp_attributes: list[SdpAttribute] = Field(default_factory=list)
    incoming: IncomingCallPolicy = Field(default_factory=IncomingCallPolicy)

    @field_validator("sip_uri")
    @classmethod
    def _check_uri(cls, v: str) -> str:
        return _normalize_uri(v, "sip_uri")

    @field_validator("registrar")
    @classmethod
    def _check_registrar(cls, v: str) -> str:
        return _normalize_uri(v, "registrar", allow_empty=True)

    @field_validator("proxy", mode="before")
    @classmethod
    def _proxy_list(cls, v: Any) -> Any:
        if isinstance(v, str):
            return [v] if v.strip() else []
        return v

    @field_validator("proxy")
    @classmethod
    def _check_proxy(cls, v: list[str]) -> list[str]:
        return [_normalize_uri(p, "proxy") for p in v if p.strip()]

    @model_validator(mode="after")
    def _defaults(self) -> AccountConfig:
        parts = parse_sip_uri(self.sip_uri) or {}
        if not self.auth_username and parts.get("user"):
            object.__setattr__(self, "auth_username", parts["user"])
        if not self.id:
            object.__setattr__(self, "id", parts.get("user") or parts.get("host", "account"))
        if self.register_on_start and not self.registrar and parts.get("host"):
            scheme = "sips" if self.sip_uri.startswith("sips:") else "sip"
            port = f":{parts['port']}" if parts.get("port") else ""
            object.__setattr__(self, "registrar", f"{scheme}:{parts['host']}{port}")
        secret_sources = sum(bool(x) for x in (self.password_env, self.password_file, self.password_keyring))
        if secret_sources > 1:
            raise ValueError("use only one of password_env, password_file, password_keyring")
        return self

    @property
    def user(self) -> str:
        return (parse_sip_uri(self.sip_uri) or {}).get("user", "")

    @property
    def domain(self) -> str:
        parts = parse_sip_uri(self.sip_uri) or {}
        return parts.get("host", "") + (f":{parts['port']}" if parts.get("port") else "")

    def resolve_password(self) -> str:
        """Return the password from env / file / keyring / inline (in that precedence)."""
        if self.password_env:
            value = os.environ.get(self.password_env)
            if value is None:
                raise ConfigError(f"account {self.id!r}: environment variable {self.password_env} is not set")
            return value
        if self.password_file:
            try:
                return Path(self.password_file).read_text(encoding="utf-8").strip()
            except OSError as exc:
                raise ConfigError(f"account {self.id!r}: cannot read password file: {exc}") from exc
        if self.password_keyring:
            return keyring_get(self)
        return self.auth_password


KEYRING_SERVICE = "phonesimul"


def keyring_get(acc: AccountConfig) -> str:
    try:
        import keyring  # optional dependency: pip install phonesimul[keyring]
    except ImportError as exc:
        raise ConfigError("password_keyring requires: pip install 'phonesimul[keyring]'") from exc
    value = keyring.get_password(KEYRING_SERVICE, acc.sip_uri)
    if value is None:
        raise ConfigError(f"account {acc.id!r}: no password in keyring for {acc.sip_uri}")
    return value


def keyring_set(acc: AccountConfig, password: str) -> None:
    import keyring

    keyring.set_password(KEYRING_SERVICE, acc.sip_uri, password)


# ── Engine / logging / plugins ──────────────────────────────────────


class EngineConfig(_Model):
    """SIP stack settings."""

    max_calls: int = Field(
        default=4, ge=1, le=4096, description="Concurrent calls; >31 needs a tuned PJSIP build"
    )
    log_level: int = Field(default=3, ge=0, le=6, description="PJSIP log verbosity")
    console_log_level: int = Field(default=3, ge=0, le=6)
    sip_trace: bool = Field(default=True, description="Capture SIP messages (trace/assertions)")
    user_agent: str = ""
    poll_interval_ms: int = Field(default=10, ge=1, le=100)
    shutdown_timeout: float = Field(default=5.0, ge=0, le=120)
    max_call_duration: float = Field(default=0.0, ge=0, description="Safety hangup, 0 = never")
    hangup_after_transfer: bool = True


class LoggingConfig(_Model):
    """Application logging."""

    level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"
    format: Literal["text", "json"] = "text"
    file: str = ""
    max_bytes: int = Field(default=10 * 1024 * 1024, ge=0)
    backup_count: int = Field(default=5, ge=0)
    sip_trace_file: str = Field(default="", description="Write every SIP message here")


class PluginsConfig(_Model):
    """Plugin discovery."""

    enabled: bool = True
    dirs: list[str] = Field(default_factory=lambda: [str(USER_DIR / "plugins")])
    entry_points: bool = Field(default=True, description="Load 'phonesimul.plugins' entry points")
    allow: list[str] = Field(default_factory=list, description="Plugin names to load; empty=all")
    settings: dict[str, dict[str, Any]] = Field(default_factory=dict)


class SpeechConfig(_Model):
    """Offline speech recognition for IVR prompt assertions (needs `phonesimul[speech]`)."""

    model_path: str = Field(
        default="", description="Vosk model folder; empty = $PHONESIMUL_SPEECH_MODEL or ~/.phonesimul/models"
    )


class AppConfig(_Model):
    """Top-level application configuration."""

    config_version: int = CONFIG_VERSION
    engine: EngineConfig = Field(default_factory=EngineConfig)
    media: MediaConfig = Field(default_factory=MediaConfig)
    nat: NatConfig = Field(default_factory=NatConfig)
    security: SecurityConfig = Field(default_factory=SecurityConfig)
    logging: LoggingConfig = Field(default_factory=LoggingConfig)
    transports: list[TransportConfig] = Field(default_factory=list)
    headers: list[HeaderRule] = Field(default_factory=list)
    sdp_attributes: list[SdpAttribute] = Field(default_factory=list)
    invite_body: MessageBodyConfig | None = None
    accounts: list[AccountConfig] = Field(default_factory=list)
    plugins: PluginsConfig = Field(default_factory=PluginsConfig)
    speech: SpeechConfig = Field(default_factory=SpeechConfig)

    @field_validator("config_version")
    @classmethod
    def _check_version(cls, v: int) -> int:
        if v > CONFIG_VERSION:
            raise ValueError(f"config_version {v} is newer than this PhoneSimul supports")
        return v

    @model_validator(mode="after")
    def _unique_accounts(self) -> AppConfig:
        seen: set[str] = set()
        for acc in self.accounts:
            if acc.id in seen:
                raise ValueError(f"duplicate account id {acc.id!r}; set a unique `id` per account")
            seen.add(acc.id)
        ports = [(t.type, t.port, t.bind_address, t.ipv6) for t in self.transports if t.port]
        if len(ports) != len(set(ports)):
            raise ValueError("two transports use the same type, port and address")
        return self

    def get_account(self, ref: str | int | None) -> AccountConfig | None:
        """Look up an account by id, SIP URI, or index; None/'' means the first."""
        if not self.accounts:
            return None
        if ref is None or ref == "":
            return self.accounts[0]
        if isinstance(ref, int):
            return self.accounts[ref] if 0 <= ref < len(self.accounts) else None
        for acc in self.accounts:  # ids and URIs win over indexes ("1001" is an id)
            if ref in (acc.id, acc.sip_uri, acc.sip_uri.removeprefix("sip:")):
                return acc
        if ref.isdigit() and int(ref) < len(self.accounts):
            return self.accounts[int(ref)]
        return None


# ── Loading / saving ────────────────────────────────────────────────


def find_config_path(explicit: str | Path | None = None) -> Path | None:
    """Return the config path to use, following the documented search order."""
    if explicit:
        return Path(explicit).expanduser()
    env = os.environ.get(CONFIG_ENV_VAR)
    if env:
        return Path(env).expanduser()
    for candidate in (Path("phonesimul.yaml"), USER_CONFIG):
        if candidate.exists():
            return candidate
    return None


def format_validation_error(exc: ValidationError) -> str:
    lines = []
    for err in exc.errors():
        loc = ".".join(str(p) for p in err["loc"]) or "<root>"
        msg = err["msg"].removeprefix("Value error, ")
        lines.append(f"  - {loc}: {msg}")
    return "\n".join(lines)


def parse_config(raw: Any, base_dir: Path | None = None, source: str = "<config>") -> AppConfig:
    """Validate a raw mapping into an AppConfig, resolving relative paths against base_dir."""
    if raw is None:
        raw = {}
    if not isinstance(raw, dict):
        raise ConfigError(f"{source}: top level must be a mapping, got {type(raw).__name__}")
    try:
        config = AppConfig.model_validate(raw)
    except ValidationError as exc:
        raise ConfigError(f"{source} is invalid:\n{format_validation_error(exc)}") from exc
    if base_dir is not None:
        _resolve_paths(config, base_dir)
    return config


def load_config(path: str | Path) -> AppConfig:
    """Load and validate a YAML config file. Raises ConfigError with a readable message."""
    config_path = Path(path).expanduser()
    if not config_path.exists():
        raise ConfigError(f"config file not found: {config_path}")
    try:
        text = config_path.read_text(encoding="utf-8-sig")
        raw = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise ConfigError(f"{config_path}: invalid YAML: {exc}") from exc
    except (OSError, UnicodeDecodeError) as exc:
        raise ConfigError(f"cannot read {config_path}: {exc}") from exc
    config = parse_config(raw, config_path.resolve().parent, str(config_path))
    _warn_insecure(config, config_path)
    logger.info("Configuration loaded from %s", config_path)
    return config


def load_config_or_default(path: str | Path | None = None) -> tuple[AppConfig, Path | None]:
    """Load the config found by find_config_path(), or defaults if none exists."""
    found = find_config_path(path)
    if found is None:
        return AppConfig(), None
    return load_config(found), found


def _resolve(base: Path, value: str) -> str:
    if not value:
        return value
    p = Path(os.path.expandvars(value)).expanduser()
    return str(p if p.is_absolute() else (base / p).resolve())


def _resolve_paths(config: AppConfig, base: Path) -> None:
    sec = config.security
    for field in ("tls_ca_file", "tls_cert_file", "tls_privkey_file"):
        setattr(sec, field, _resolve(base, getattr(sec, field)))
    config.logging.file = _resolve(base, config.logging.file)
    config.logging.sip_trace_file = _resolve(base, config.logging.sip_trace_file)
    if config.invite_body and config.invite_body.file:
        config.invite_body.file = _resolve(base, config.invite_body.file)
    config.plugins.dirs = [_resolve(base, d) for d in config.plugins.dirs]
    for acc in config.accounts:
        acc.password_file = _resolve(base, acc.password_file)
        acc.incoming.play_file = _resolve(base, acc.incoming.play_file)
        acc.incoming.record_dir = _resolve(base, acc.incoming.record_dir)


def _warn_insecure(config: AppConfig, path: Path) -> None:
    if any(a.auth_password for a in config.accounts):
        logger.warning(
            "%s stores a plaintext password; prefer password_env, password_file or "
            "password_keyring (see docs/configuration.md#secrets)",
            path,
        )
        if os.name == "posix":
            try:
                mode = path.stat().st_mode
                if mode & (stat.S_IRGRP | stat.S_IROTH):
                    logger.warning("%s is readable by other users (chmod 600 it)", path)
            except OSError:
                pass


def save_config(config: AppConfig, path: str | Path) -> None:
    """Write config as YAML atomically (temp file + rename), owner-only permissions."""
    config_path = Path(path).expanduser()
    config_path.parent.mkdir(parents=True, exist_ok=True)
    data = config.model_dump(mode="json", exclude_defaults=True)
    data["config_version"] = CONFIG_VERSION
    text = yaml.safe_dump(data, default_flow_style=False, sort_keys=False, allow_unicode=True)
    fd, tmp = tempfile.mkstemp(prefix=".phonesimul-", suffix=".yaml", dir=config_path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        if os.name == "posix":
            os.chmod(tmp, 0o600)
        os.replace(tmp, config_path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    logger.info("Configuration saved to %s", config_path)
