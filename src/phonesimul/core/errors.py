"""Exception hierarchy and exit codes shared by every frontend."""

from __future__ import annotations

from enum import IntEnum


class ExitCode(IntEnum):
    """Process exit codes for the CLI. Stable: scripts and CI depend on them."""

    OK = 0
    FAILURE = 1  # the test ran and failed (call failed, assertion failed, threshold missed)
    USAGE = 2  # bad arguments or invalid configuration / scenario file
    ENGINE_UNAVAILABLE = 3  # PJSIP bindings missing or the SIP stack failed to start
    REGISTRATION_FAILED = 4
    INTERRUPTED = 130


class PhoneSimulError(Exception):
    """Base class for all PhoneSimul errors."""


class ConfigError(PhoneSimulError):
    """The configuration file is missing, unreadable or invalid."""


class EngineUnavailableError(PhoneSimulError):
    """PJSIP is not installed or the endpoint could not be started."""


class CallError(PhoneSimulError):
    """A call operation failed (invalid state, SIP stack error, ...)."""


class MediaError(PhoneSimulError):
    """A media operation failed (missing/unsupported WAV file, no active audio, ...)."""


class SpeechError(PhoneSimulError):
    """Speech recognition is unavailable (Vosk or its model missing) or failed."""


class HeaderError(PhoneSimulError, ValueError):
    """A custom header name or value is invalid."""


class ScenarioError(PhoneSimulError):
    """A scenario file is invalid."""


def describe_pj_error(exc: BaseException) -> str:
    """Return a readable message for a pjsua2.Error (or any exception).

    pjsua2.Error carries `reason`, `title` and `status` attributes and has an empty str().
    """
    reason = getattr(exc, "reason", None)
    if reason:
        title = getattr(exc, "title", "")
        status = getattr(exc, "status", "")
        return f"{reason} ({title}, status={status})" if title else str(reason)
    return str(exc) or exc.__class__.__name__
