"""SIP transport creation (UDP/TCP/TLS, IPv4/IPv6) with TLS settings and clear errors."""

from __future__ import annotations

import logging
from typing import Any

from phonesimul.core.config import NatConfig, SecurityConfig, TransportConfig
from phonesimul.core.errors import EngineUnavailableError, describe_pj_error

logger = logging.getLogger(__name__)

try:
    import pjsua2 as pj

    PJSIP_AVAILABLE = True
except ImportError:  # pragma: no cover
    pj = None  # type: ignore[assignment]
    PJSIP_AVAILABLE = False

SUPPORTED_TRANSPORTS = ("udp", "tcp", "tls")


def get_supported_transports() -> list[str]:
    """Transport types PhoneSimul can create. (WebSocket is not part of PJSIP.)"""
    return list(SUPPORTED_TRANSPORTS)


def transport_type_id(kind: str, ipv6: bool = False) -> Any:
    if kind not in SUPPORTED_TRANSPORTS:
        raise ValueError(f"unsupported transport {kind!r}; valid: {', '.join(SUPPORTED_TRANSPORTS)}")
    name = f"PJSIP_TRANSPORT_{kind.upper()}{'6' if ipv6 else ''}"
    return getattr(pj, name)


def build_transport_config(
    tcfg: TransportConfig, security: SecurityConfig | None = None, nat: NatConfig | None = None
) -> Any:
    """Map a TransportConfig to pj.TransportConfig."""
    tp = pj.TransportConfig()
    tp.port = tcfg.port
    tp.portRange = tcfg.port_range
    if tcfg.bind_address:
        tp.boundAddress = tcfg.bind_address
    public = tcfg.public_address or (nat.public_address if nat else "")
    if public:
        tp.publicAddress = public
    if tcfg.type == "tls" and security is not None:
        tls = tp.tlsConfig
        if security.tls_ca_file:
            tls.CaListFile = security.tls_ca_file
        if security.tls_cert_file:
            tls.certFile = security.tls_cert_file
        if security.tls_privkey_file:
            tls.privKeyFile = security.tls_privkey_file
        if security.tls_privkey_password:
            tls.password = security.tls_privkey_password
        tls.verifyServer = security.tls_verify_server
        tls.verifyClient = security.tls_verify_client
        method = {
            "tlsv1_2": "PJSIP_TLSV1_2_METHOD",
            "tlsv1_3": "PJSIP_TLSV1_3_METHOD",
        }.get(security.tls_method)
        if method and hasattr(pj, method):
            tls.method = getattr(pj, method)
    return tp


def create_transport(
    endpoint: Any,
    tcfg: TransportConfig | str,
    port: int = 0,
    security: SecurityConfig | None = None,
    nat: NatConfig | None = None,
) -> int:
    """Create a transport on the endpoint (worker thread). Returns the PJSIP transport id."""
    if not PJSIP_AVAILABLE:
        raise EngineUnavailableError("PJSIP not available: cannot create a transport")
    if isinstance(tcfg, str):
        tcfg = TransportConfig(type=tcfg, port=port)  # type: ignore[arg-type]
    try:
        tid = endpoint.transportCreate(
            transport_type_id(tcfg.type, tcfg.ipv6), build_transport_config(tcfg, security, nat)
        )
    except Exception as exc:
        detail = describe_pj_error(exc)
        hint = ""
        if "address already in use" in detail.lower() or "EADDRINUSE" in detail:
            hint = f" - port {tcfg.port} is in use (another softphone/SIPp?); use port: 0"
        elif tcfg.type == "tls":
            hint = " - check that PJSIP was built with OpenSSL and the cert/key paths"
        raise EngineUnavailableError(
            f"cannot create {tcfg.type.upper()} transport on port {tcfg.port}: {detail}{hint}"
        ) from exc
    logger.info("Transport %s%s created on port %s (id=%s)",
                tcfg.type.upper(), "6" if tcfg.ipv6 else "", tcfg.port or "auto", tid)  # fmt: skip
    return int(tid)
