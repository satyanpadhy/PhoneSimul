"""Command line interface (see docs/cli_usage.md).

Human-readable progress goes to stderr; reports (JSON/CSV/JUnit) go to stdout or
--report-file, so `phonesimul loadtest ... --report-format json > out.json` stays clean.
Exit codes are listed in phonesimul.core.errors.ExitCode.
"""

from __future__ import annotations

import json
import logging
import signal
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, NoReturn

import click
import yaml

from phonesimul import __version__
from phonesimul.app import PhoneSimulApp
from phonesimul.core.config import (
    USER_CONFIG,
    AccountConfig,
    AppConfig,
    IncomingCallPolicy,
    TransportConfig,
    find_config_path,
    load_config,
    save_config,
)
from phonesimul.core.errors import (
    CallError,
    ConfigError,
    EngineUnavailableError,
    ExitCode,
    HeaderError,
    MediaError,
    PhoneSimulError,
    ScenarioError,
)
from phonesimul.core.events import EventType
from phonesimul.core.headers import parse_header_line
from phonesimul.core.logging_setup import configure_logging

logger = logging.getLogger(__name__)


@dataclass
class CliState:
    config_path: str | None = None
    demo: bool = False
    log_level: str | None = None
    log_format: str | None = None
    log_file: str | None = None
    trace_file: str | None = None
    stop: threading.Event = field(default_factory=threading.Event)
    stop_reason: str = ""


def info(message: str) -> None:
    click.echo(message, err=True)


def fail(message: str, code: ExitCode = ExitCode.FAILURE) -> NoReturn:
    click.echo(f"Error: {message}", err=True)
    sys.exit(int(code))


def _install_signal_handlers(state: CliState) -> None:
    def handler(signum: int, _frame: Any) -> None:
        if state.stop.is_set():  # second Ctrl+C: leave immediately
            sys.exit(int(ExitCode.INTERRUPTED))
        state.stop_reason = "interrupted"
        state.stop.set()
        info("\nStopping... (press Ctrl+C again to force)")

    if threading.current_thread() is threading.main_thread():
        signal.signal(signal.SIGINT, handler)
        if hasattr(signal, "SIGTERM"):
            signal.signal(signal.SIGTERM, handler)  # docker stop / systemd / Kubernetes


def _load_config(state: CliState) -> AppConfig:
    try:
        path = find_config_path(state.config_path)
        if state.config_path and path is not None and not path.exists():
            fail(f"config file not found: {path}", ExitCode.USAGE)
        config = load_config(path) if path is not None else AppConfig()
    except ConfigError as exc:
        fail(str(exc), ExitCode.USAGE)
    if state.trace_file:
        config.logging.sip_trace_file = state.trace_file
    configure_logging(config.logging, state.log_level, state.log_format, state.log_file)
    return config


def _start_app(state: CliState, config: AppConfig, **kwargs: Any) -> PhoneSimulApp:
    app = PhoneSimulApp(config=config, demo=state.demo, **kwargs)
    app.event_bus.subscribe(
        EventType.ERROR, lambda message="", source="", **_: logger.debug("[%s] %s", source, message)
    )
    try:
        app.initialize()
    except EngineUnavailableError as exc:
        fail(str(exc), ExitCode.ENGINE_UNAVAILABLE)
    except ConfigError as exc:
        fail(str(exc), ExitCode.USAGE)
    return app


def _parse_headers(values: tuple[str, ...]) -> list[str]:
    for value in values:
        try:
            parse_header_line(value)
        except HeaderError as exc:
            raise click.BadParameter(str(exc), param_hint="--header") from exc
    return list(values)


def _parse_vars(values: tuple[str, ...]) -> dict[str, str]:
    out = {}
    for value in values:
        if "=" not in value:
            raise click.BadParameter(f"{value!r} (expected NAME=VALUE)", param_hint="--var")
        key, val = value.split("=", 1)
        out[key.strip()] = val
    return out


def _wait(state: CliState, seconds: float, until: Callable[[], bool] = lambda: False) -> bool:
    """Sleep up to `seconds` (forever if <= 0), waking for Ctrl+C or `until()`. True if stopped."""
    deadline = time.monotonic() + seconds if seconds > 0 else float("inf")
    while time.monotonic() < deadline:
        if state.stop.is_set():
            return True
        if until():
            return False
        state.stop.wait(min(0.1, max(0.0, deadline - time.monotonic())))
    return state.stop.is_set()


def _local_ip() -> str:
    """Primary local address (no packet is sent: connect() on UDP only picks a route)."""
    import socket

    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("192.0.2.1", 9))
            return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"


def _write_report(text: str, report_file: str | None) -> None:
    from phonesimul.cli.reporter import write_atomic

    if report_file:
        write_atomic(report_file, text)
        info(f"Report saved: {report_file}")
    else:
        click.echo(text, nl=False)


# ── Root group ──────────────────────────────────────────────────────


@click.group(context_settings={"help_option_names": ["-h", "--help"], "max_content_width": 100})
@click.option("--config", "-c", "config_path", type=click.Path(dir_okay=False), envvar="PHONESIMUL_CONFIG",
              help="Config file (default: ./phonesimul.yaml, then ~/.phonesimul/config.yaml).")  # fmt: skip
@click.option("--demo", is_flag=True, help="Simulated SIP peer: no PJSIP or server needed.")
@click.option("--log-level", type=click.Choice(["DEBUG", "INFO", "WARNING", "ERROR"], case_sensitive=False))
@click.option("--log-format", type=click.Choice(["text", "json"]), help="Log line format.")
@click.option("--log-file", type=click.Path(dir_okay=False), help="Also log to this (rotated) file.")
@click.option("--trace-file", type=click.Path(dir_okay=False), help="Write every SIP message here.")
@click.option("--verbose", "-v", is_flag=True, help="Shortcut for --log-level DEBUG.")
@click.option("--quiet", "-q", is_flag=True, help="Shortcut for --log-level WARNING.")
@click.version_option(__version__, prog_name="phonesimul")
@click.pass_context
def cli(ctx: click.Context, config_path: str | None, demo: bool, log_level: str | None,
        log_format: str | None, log_file: str | None, trace_file: str | None,
        verbose: bool, quiet: bool) -> None:  # fmt: skip
    """PhoneSimul - SIP softphone for testing, IVR automation and load generation."""
    level = "DEBUG" if verbose else ("WARNING" if quiet else log_level)
    ctx.obj = CliState(config_path, demo, level.upper() if level else None, log_format, log_file, trace_file)
    _install_signal_handlers(ctx.obj)


# ── register ────────────────────────────────────────────────────────


@cli.command()
@click.option("--account", "-a", "accounts", multiple=True, help="Account id (repeatable; default all).")
@click.option("--timeout", type=float, default=10.0, show_default=True, help="Seconds to wait.")
@click.option("--watch", is_flag=True, help="Stay registered and report changes until Ctrl+C.")
@click.pass_obj
def register(state: CliState, accounts: tuple[str, ...], timeout: float, watch: bool) -> None:
    """Register accounts and report the result (exit 4 if any fails)."""
    config = _load_config(state)
    if not config.accounts and not state.demo:
        fail("no accounts configured", ExitCode.USAGE)
    for ref in accounts:
        if config.get_account(ref) is None:
            fail(f"unknown account {ref!r}", ExitCode.USAGE)
    app = _start_app(state, config)
    try:
        selected = [a for a in app.accounts if not accounts or a.id in accounts]
        for acc in selected:
            if not acc.wants_registration:
                acc.register()
        all_ok = True
        for acc in selected:
            ok = acc.wait_for_registration(timeout)
            all_ok &= ok
            status = f"{acc.reg_code} {acc.reg_reason}".strip() or "no response"
            click.echo(f"{'OK  ' if ok else 'FAIL'}  {acc.id:<16} {acc.sip_uri:<40} {status}")
        if watch:
            info("Watching registrations (Ctrl+C to stop)...")
            app.event_bus.subscribe(
                EventType.REGISTRATION_STATE,
                lambda account_id="", code=0, reason="", expires=0, **_: click.echo(
                    f"{time.strftime('%H:%M:%S')}  {account_id}: {code} {reason} (expires {expires}s)"
                ),
            )
            _wait(state, 0)
    finally:
        app.shutdown()
    sys.exit(int(ExitCode.OK if all_ok else ExitCode.REGISTRATION_FAILED))


# ── call ────────────────────────────────────────────────────────────


@cli.command()
@click.argument("target")
@click.option("--account", "-a", help="Account id to call from (default: first).")
@click.option("--header", "-H", "headers", multiple=True, help="Custom INVITE header 'Name: value'.")
@click.option("--duration", "-d", type=float, default=0, help="Hang up after N seconds (0 = wait).")
@click.option("--timeout", type=float, default=30.0, show_default=True, help="Max seconds to answer.")
@click.option("--dtmf", help="DTMF digits to send after answer.")
@click.option("--dtmf-delay", type=float, default=2.0, show_default=True)
@click.option("--dtmf-method", type=click.Choice(["auto", "rfc2833", "sip_info", "inband"]), default="auto")
@click.option("--play-audio", type=click.Path(exists=True, dir_okay=False), help="WAV to play into the call.")
@click.option("--record", type=click.Path(dir_okay=False), help="Record the far end to this WAV.")
@click.option("--expect-code", type=int, help="Succeed only with this final response (e.g. 486).")
@click.option("--no-audio", is_flag=True, help="Do not use the sound card (headless).")
@click.option("--json", "as_json", is_flag=True, help="Print the call result as JSON.")
@click.pass_obj
def call(state: CliState, target: str, account: str | None, headers: tuple[str, ...], duration: float,
         timeout: float, dtmf: str | None, dtmf_delay: float, dtmf_method: str, play_audio: str | None,
         record: str | None, expect_code: int | None, no_audio: bool, as_json: bool) -> None:  # fmt: skip
    """Make one call. TARGET: sip:1000@pbx.example.com, or just 1000 (account's domain)."""
    config = _load_config(state)
    if not config.accounts and not state.demo:
        fail("no accounts configured (add one to your config, or use --demo)", ExitCode.USAGE)
    if no_audio:
        config.media.null_audio = True  # otherwise you hear the IVR on your speakers
    hdrs = _parse_headers(headers)
    app = _start_app(state, config)
    ok = False
    phone_call = None
    try:
        acc = app.get_account(account)
        if acc is None:
            fail(f"unknown account {account!r}", ExitCode.USAGE)
        if acc.wants_registration and not acc.wait_for_registration(10):
            info(
                f"Warning: account {acc.id} not registered ({acc.reg_code} {acc.reg_reason}); calling anyway"
            )
        info(f"Calling {app.normalize_target(target, acc)} from {acc.sip_uri}")
        app.event_bus.subscribe(
            EventType.CALL_STATE,
            lambda state_text="", last_status_code=0, last_reason="", **_: info(
                f"  {state_text:<12} {last_status_code or ''} {last_reason}".rstrip()
            ),
        )
        phone_call = app.make_call(target, account=acc.id, headers=hdrs)
        answered = False
        deadline = time.monotonic() + timeout
        while not state.stop.is_set() and time.monotonic() < deadline:
            if phone_call.wait_for_state("CONFIRMED", timeout=0.2):
                answered = True
                break
            if phone_call.is_ended:
                break
        if not answered and not phone_call.is_ended:
            info("No answer: cancelling" if not state.stop.is_set() else "Cancelling")
            phone_call.hangup()
        if answered:
            if record:
                phone_call.start_recording(record)
            if play_audio:
                phone_call.play_file(play_audio)
            if dtmf and not _wait(state, dtmf_delay, lambda: phone_call.is_ended):
                info(f"  sending DTMF {dtmf} ({dtmf_method})")
                phone_call.send_dtmf(dtmf, dtmf_method)
            if duration > 0:
                _wait(state, duration, lambda: phone_call.is_ended)
            else:
                info("Connected - press Ctrl+C to hang up")
                _wait(state, 0, lambda: phone_call.is_ended)
            if record and phone_call.recording_path:
                info(f"  recording saved: {phone_call.stop_recording()}")
            phone_call.hangup()
        phone_call.wait_until_ended(5)
        final = 200 if answered else phone_call.last_status_code
        ok = final == expect_code if expect_code is not None else answered
        if as_json:
            click.echo(json.dumps(phone_call.to_dict(), indent=2))
        else:
            info(f"Result: {'OK' if ok else 'FAILED'} ({final} {phone_call.last_reason}, "
                 f"pdd={phone_call.metrics.pdd_ms} ms, duration={phone_call.duration:.1f}s)")  # fmt: skip
    except (CallError, MediaError) as exc:
        info(f"Error: {exc}")
    finally:
        app.shutdown()
    if state.stop_reason == "interrupted" and not ok:
        sys.exit(int(ExitCode.INTERRUPTED))
    sys.exit(int(ExitCode.OK if ok else ExitCode.FAILURE))


# ── scenario ────────────────────────────────────────────────────────


@cli.command()
@click.argument("paths", nargs=-1, required=True, type=click.Path(exists=True))
@click.option("--var", "variables", multiple=True, help="Override a scenario variable NAME=VALUE.")
@click.option("--repeat", type=click.IntRange(1, 100000), default=1, show_default=True)
@click.option("--fail-fast", is_flag=True, help="Stop at the first failing scenario.")
@click.option("--tag", "tags", multiple=True, help="Only run scenarios with this tag.")
@click.option("--report-format", type=click.Choice(["text", "json", "junit"]), default="text")
@click.option("--report-file", type=click.Path(dir_okay=False), help="Write the report here.")
@click.option("--validate-only", is_flag=True, help="Check the files and exit (no calls).")
@click.option("--audio", is_flag=True, help="Use the sound card (hear the IVR); default is headless.")
@click.pass_obj
def scenario(state: CliState, paths: tuple[str, ...], variables: tuple[str, ...], repeat: int,
             fail_fast: bool, tags: tuple[str, ...], report_format: str, report_file: str | None,
             validate_only: bool, audio: bool) -> None:  # fmt: skip
    """Run YAML test scenarios (files or directories). Exit 1 if any fails."""
    from phonesimul.cli.reporter import format_scenarios
    from phonesimul.cli.scenario import Scenario, expand_paths, run_scenarios

    config = _load_config(state)
    try:
        if validate_only:
            files = expand_paths(paths)
            for f in files:
                Scenario.load(f)
                click.echo(f"OK  {f}")
            sys.exit(int(ExitCode.OK))
        results = run_scenarios(paths, config, demo=state.demo, variables=_parse_vars(variables),
                                repeat=repeat, fail_fast=fail_fast, tags=tags, audio=audio)  # fmt: skip
    except ScenarioError as exc:
        fail(str(exc), ExitCode.USAGE)
    except EngineUnavailableError as exc:
        fail(str(exc), ExitCode.ENGINE_UNAVAILABLE)
    if not results:
        fail("no scenarios to run (check --tag)", ExitCode.USAGE)
    if report_format != "text" or report_file:
        _write_report(format_scenarios(results, report_format), report_file)
        if report_file or report_format != "text":
            info(format_scenarios(results, "text"))
    else:
        click.echo(format_scenarios(results, "text"), nl=False)
    sys.exit(int(ExitCode.OK if all(r.passed for r in results) else ExitCode.FAILURE))


# ── loadtest ────────────────────────────────────────────────────────


@cli.command()
@click.argument("targets", nargs=-1)
@click.option(
    "--profile",
    type=click.Path(exists=True, dir_okay=False),
    help="YAML load profile; command-line options override it.",
)
@click.option(
    "--rate", type=click.FloatRange(min=0.01), default=1.0, show_default=True, help="Calls per second."
)
@click.option(
    "--max-calls",
    "--total",
    "total",
    type=click.IntRange(min=0),
    default=10,
    show_default=True,
    help="Calls to attempt in total (0 = unlimited, bounded by --duration).",
)
@click.option(
    "--concurrency",
    type=click.IntRange(min=1),
    default=None,
    help="Max simultaneous calls (default: min(total, rate x (hold+5))).",
)
@click.option(
    "--duration",
    type=click.FloatRange(min=0),
    default=60.0,
    show_default=True,
    help="Seconds of call generation (0 = until --max-calls).",
)
@click.option(
    "--hold", type=click.FloatRange(min=0), default=5.0, show_default=True, help="Seconds each call stays up."
)
@click.option(
    "--hold-jitter", type=click.FloatRange(min=0), default=0.0, help="Random +/- seconds on --hold."
)
@click.option("--setup-timeout", type=click.FloatRange(min=0.1), default=30.0, show_default=True)
@click.option("--ramp-up", type=click.FloatRange(min=0), default=0.0, help="Seconds to reach full rate.")
@click.option("--account", "-a", help="Account id to call from.")
@click.option("--header", "-H", "headers", multiple=True, help="INVITE header 'Name: value' (templated).")
@click.option("--dtmf", default="", help="DTMF to send after each answer.")
@click.option(
    "--play-audio", type=click.Path(exists=True, dir_okay=False), help="WAV to loop into each call."
)
@click.option("--report-format", type=click.Choice(["text", "json", "csv"]), default="text")
@click.option("--report-file", type=click.Path(dir_okay=False))
@click.option("--calls-csv", type=click.Path(dir_okay=False), help="Per-call results CSV.")
@click.option(
    "--progress-interval", type=click.FloatRange(min=0), default=5.0, show_default=True, help="0 = off."
)
@click.option("--min-success-rate", type=click.FloatRange(0, 100), help="Exit 1 if success % is lower.")
@click.option("--max-pdd-p95", type=click.FloatRange(min=0), help="Exit 1 if p95 PDD (ms) is higher.")
@click.option("--min-mos", type=click.FloatRange(1, 4.5),
              help="Exit 1 if the average estimated MOS is lower (needs calls with audio).")  # fmt: skip
@click.option("--max-packet-loss", type=click.FloatRange(0, 100),
              help="Exit 1 if the average packet loss (%) is higher.")  # fmt: skip
@click.option(
    "--max-failure-rate",
    type=click.FloatRange(0, 100),
    default=0,
    help="Abort above this failure % (after 20 calls).",
)
@click.option("--trace/--no-trace", default=False, help="Capture SIP messages (costs CPU at scale).")
@click.pass_obj
def loadtest(state: CliState, targets: tuple[str, ...], rate: float, total: int, concurrency: int | None,
             duration: float, hold: float, hold_jitter: float, setup_timeout: float, ramp_up: float,
             account: str | None, headers: tuple[str, ...], dtmf: str, play_audio: str | None,
             report_format: str, report_file: str | None, calls_csv: str | None, progress_interval: float,
             min_success_rate: float | None, max_pdd_p95: float | None, min_mos: float | None,
             max_packet_loss: float | None, max_failure_rate: float,
             trace: bool, profile: str | None) -> None:  # fmt: skip
    """Generate bulk calls and report PDD, setup time, success rate and failures.

    TARGETS are dialled round-robin; ${CALL_INDEX}, ${SEQ}, ${RANDOM_NUM} are expanded per call,
    e.g. "sip:1${CALL_INDEX}@pbx".
    """
    from phonesimul.cli.reporter import calls_csv as format_calls_csv
    from phonesimul.cli.reporter import format_loadtest, format_progress, write_atomic
    from phonesimul.core.loadtest import LoadProfile, LoadTestRunner

    if profile:
        ctx = click.get_current_context()
        try:
            data = yaml.safe_load(Path(profile).read_text(encoding="utf-8")) or {}
        except (OSError, yaml.YAMLError) as exc:
            fail(f"cannot read profile {profile}: {exc}", ExitCode.USAGE)
        known = {"targets", "rate", "total", "concurrency", "duration", "hold", "hold_jitter",
                 "setup_timeout", "ramp_up", "account", "headers", "dtmf", "play_audio",
                 "min_success_rate", "max_pdd_p95", "min_mos", "max_packet_loss",
                 "max_failure_rate"}  # fmt: skip
        unknown = set(data) - known
        if unknown:
            fail(f"{profile}: unknown keys {', '.join(sorted(unknown))}", ExitCode.USAGE)
        values = dict(locals())

        def pick(name: str) -> Any:
            source = ctx.get_parameter_source(name)
            given = source is not None and source.name != "DEFAULT"
            return values[name] if given or name not in data else data[name]

        targets = tuple(targets) or tuple(data.get("targets", ()))
        rate, total, concurrency, duration = (
            pick("rate"),
            pick("total"),
            pick("concurrency"),
            pick("duration"),
        )
        hold, hold_jitter, setup_timeout = pick("hold"), pick("hold_jitter"), pick("setup_timeout")
        ramp_up, account, dtmf, play_audio = (
            pick("ramp_up"),
            pick("account"),
            pick("dtmf"),
            pick("play_audio"),
        )
        min_success_rate, max_pdd_p95 = pick("min_success_rate"), pick("max_pdd_p95")
        min_mos, max_packet_loss = pick("min_mos"), pick("max_packet_loss")
        max_failure_rate = pick("max_failure_rate")
        headers = tuple(headers) or tuple(data.get("headers", ()))
    if not targets:
        fail("give at least one TARGET (or targets: in --profile)", ExitCode.USAGE)
    config = _load_config(state)
    if not config.accounts and not state.demo:
        fail("no accounts configured", ExitCode.USAGE)
    if total == 0 and duration == 0:
        fail("--max-calls 0 needs a --duration", ExitCode.USAGE)
    if concurrency is None:
        concurrency = max(1, int(rate * (hold + hold_jitter + 5)) + 1)
        if total:
            concurrency = min(concurrency, total)
    # Headless tuning: no sound card, no echo canceller, narrowband, quiet PJSIP
    config.engine.max_calls = max(config.engine.max_calls, concurrency + 4)
    config.engine.sip_trace = trace or bool(state.trace_file)
    config.engine.log_level = min(config.engine.log_level, 2)
    config.engine.console_log_level = min(config.engine.console_log_level, 2)
    config.media.null_audio = True
    config.media.echo_cancellation = False
    config.media.clock_rate = 8000
    load_profile = LoadProfile(
        targets=list(targets), rate=rate, total=total, concurrency=concurrency, duration=duration,
        hold=hold, hold_jitter=hold_jitter, setup_timeout=setup_timeout, ramp_up=ramp_up,
        account=account, headers=_parse_headers(headers), dtmf=dtmf, play_file=play_audio or "",
        max_failure_rate=max_failure_rate / 100,
    )  # fmt: skip
    try:
        load_profile.validate()
    except ValueError as exc:
        fail(str(exc), ExitCode.USAGE)
    app = _start_app(state, config, capture_messages=False)
    runner = LoadTestRunner(app, load_profile, keep_records=bool(calls_csv))
    info(f"Load test: {', '.join(targets)}")
    info(f"  rate {rate}/s  total {total or 'unlimited'}  concurrency {concurrency}  "
         f"duration {duration or 'unlimited'}s  hold {hold}s")  # fmt: skip
    watcher = threading.Thread(target=lambda: (state.stop.wait(), runner.stop(state.stop_reason or "stopped")),
                               daemon=True)  # fmt: skip
    watcher.start()
    try:
        stats = runner.run(
            progress=(lambda s: info(format_progress(s))) if progress_interval else None,
            progress_interval=progress_interval or 5.0,
        )
    finally:
        app.shutdown()
    report = format_loadtest(stats, report_format)
    _write_report(report, report_file)
    if report_file and report_format != "text":
        info(format_loadtest(stats, "text"))
    if calls_csv:
        write_atomic(calls_csv, format_calls_csv(stats))
        info(f"Per-call CSV saved: {calls_csv}")
    d = stats.to_dict()
    failed_checks = []
    if min_success_rate is not None and d["success_rate_pct"] < min_success_rate:
        failed_checks.append(f"success rate {d['success_rate_pct']}% < {min_success_rate}%")
    if max_pdd_p95 is not None and d["pdd_ms"]["p95"] > max_pdd_p95:
        failed_checks.append(f"p95 PDD {d['pdd_ms']['p95']} ms > {max_pdd_p95} ms")
    if min_mos is not None or max_packet_loss is not None:
        if not d["calls_with_quality"]:
            failed_checks.append("no voice-quality data to check (no call received RTP)")
        else:
            if min_mos is not None and d["mos"]["avg"] < min_mos:
                failed_checks.append(f"average MOS {d['mos']['avg']} < {min_mos}")
            if max_packet_loss is not None and d["packet_loss_pct"]["avg"] > max_packet_loss:
                failed_checks.append(
                    f"average packet loss {d['packet_loss_pct']['avg']}% > {max_packet_loss}%"
                )
    if stats.aborted and stats.aborted != "interrupted":
        failed_checks.append(f"aborted: {stats.aborted}")
    for check in failed_checks:
        info(f"THRESHOLD FAILED: {check}")
    if stats.aborted == "interrupted":
        sys.exit(int(ExitCode.INTERRUPTED))
    sys.exit(int(ExitCode.FAILURE if failed_checks else ExitCode.OK))


# ── listen (UAS) ────────────────────────────────────────────────────


@cli.command()
@click.option("--account", "-a", help="Receive on this (registered) account.")
@click.option("--port", type=click.IntRange(0, 65535), default=5060, show_default=True,
              help="Local SIP port when not using an account.")  # fmt: skip
@click.option("--transport", type=click.Choice(["udp", "tcp", "tls"]), default="udp", show_default=True)
@click.option("--bind", "bind_address", default="", help="Local address to bind.")
@click.option("--user", default="phonesimul", show_default=True, help="User part of the local URI.")
@click.option("--answer/--ring", "auto_answer", default=True, help="Auto-answer (default) or just ring.")
@click.option(
    "--reject", "reject_code", type=click.IntRange(300, 699), help="Reject every call with this code."
)
@click.option("--answer-delay", type=click.FloatRange(min=0), default=0.0, help="Seconds to ring first.")
@click.option("--play-audio", type=click.Path(exists=True, dir_okay=False), help="WAV to play to callers.")
@click.option("--loop/--no-loop", default=True, show_default=True, help="Loop --play-audio.")
@click.option("--record-dir", type=click.Path(file_okay=False), help="Record every call here.")
@click.option("--max-duration", type=click.FloatRange(min=0), default=0.0, help="Hang up after N s.")
@click.option("--max-calls", type=click.IntRange(min=1), default=32, show_default=True)
@click.option("--duration", type=click.FloatRange(min=0), default=0.0, help="Exit after N s (0 = forever).")
@click.option("--events", type=click.Choice(["text", "json"]), default="text", help="Event output format.")
@click.option(
    "--demo-interval", type=click.FloatRange(min=0.5), default=5.0, help="Demo: s between fake calls."
)
@click.pass_obj
def listen(state: CliState, account: str | None, port: int, transport: str, bind_address: str, user: str,
           auto_answer: bool, reject_code: int | None, answer_delay: float, play_audio: str | None, loop: bool,
           record_dir: str | None, max_duration: float, max_calls: int, duration: float, events: str,
           demo_interval: float) -> None:  # fmt: skip
    """Answer incoming calls (UAS / IVR stand-in / load test sink) until Ctrl+C."""
    config = _load_config(state)
    config.engine.max_calls = max(config.engine.max_calls, max_calls)
    if not state.demo:
        config.media.null_audio = True
    if account is None:
        config.transports = [TransportConfig(type=transport, port=port, bind_address=bind_address)]  # type: ignore[arg-type]
        host = bind_address or _local_ip()
        local = AccountConfig(id="listen", sip_uri=f"sip:{user}@{host}:{port}", register_on_start=False,
                              transport=transport)  # type: ignore[arg-type]  # fmt: skip
        config.accounts = [local]
    elif config.get_account(account) is None:
        fail(f"unknown account {account!r}", ExitCode.USAGE)
    app = _start_app(state, config)
    if reject_code:
        policy = IncomingCallPolicy(action="reject", reject_code=reject_code)
    else:
        policy = IncomingCallPolicy(
            action="answer" if auto_answer else "ring", answer_delay=answer_delay,
            play_file=play_audio or "", loop_playback=loop, record_dir=record_dir or "",
            max_duration=max_duration, ring_timeout=0 if not auto_answer else 120,
        )  # fmt: skip
    app.incoming_policy = policy
    counters = {"received": 0, "answered": 0}

    def emit(kind: str, **data: Any) -> None:
        if events == "json":
            click.echo(json.dumps({"ts": time.time(), "event": kind, **data}), err=False)
        else:
            click.echo(
                f"{time.strftime('%H:%M:%S')}  {kind:<10} " + " ".join(f"{k}={v}" for k, v in data.items())
            )

    def on_incoming(call: Any = None, remote_uri: str = "", **_: Any) -> None:
        counters["received"] += 1
        emit("incoming", call=call.id if call else "", from_uri=remote_uri)

    def on_state(call: Any = None, state_text: str = "", last_status_code: int = 0, last_reason: str = "",
                 **_: Any) -> None:  # fmt: skip
        if call is None or call.direction.value != "incoming":
            return
        if state_text == "CONFIRMED":
            counters["answered"] += 1
            emit("answered", call=call.id)
        elif state_text == "DISCONNECTED":
            emit(
                "ended",
                call=call.id,
                code=last_status_code,
                reason=last_reason,
                duration=round(call.duration, 1),
            )

    def on_dtmf(call: Any = None, digit: str = "", **_: Any) -> None:
        emit("dtmf", call=call.id if call else "", digit=digit)

    app.event_bus.subscribe(EventType.INCOMING_CALL, on_incoming)
    app.event_bus.subscribe(EventType.CALL_STATE, on_state)
    app.event_bus.subscribe(EventType.DTMF_RECEIVED, on_dtmf)
    acc = app.get_account(account)
    info(f"Listening on {acc.sip_uri if acc else '?'} ({transport}); "
         f"{'rejecting ' + str(reject_code) if reject_code else ('answering' if auto_answer else 'ringing')}"
         " - Ctrl+C to stop")  # fmt: skip
    try:
        if state.demo and acc is not None:
            from phonesimul.core.demo import simulate_incoming_call
            from phonesimul.core.worker import WorkerStoppedError

            def fake_caller() -> None:
                n = 0
                while not state.stop.wait(demo_interval):
                    n += 1
                    try:
                        simulate_incoming_call(acc, f"sip:555{n:04d}@demo.phonesimul")
                    except WorkerStoppedError:
                        return  # app shut down (e.g. --duration elapsed)

            threading.Thread(target=fake_caller, daemon=True).start()
        _wait(state, duration)
    finally:
        app.shutdown()
        info(f"Received {counters['received']} call(s), answered {counters['answered']}")
    sys.exit(int(ExitCode.OK))


# ── devices / config / version ─────────────────────────────────────


@cli.command()
@click.pass_obj
def devices(state: CliState) -> None:
    """List audio devices (names are what media.capture_device / playback_device match)."""
    config = _load_config(state)
    config.accounts = []
    app = _start_app(state, config, load_plugins=False)
    try:
        for d in app.media_manager.list_audio_devices():
            kind = "/".join(k for k, ok in (("in", d.is_input), ("out", d.is_output)) if ok)
            click.echo(f"{d.index:>3}  {kind:<7} {d.name}  [{d.driver}]")
    finally:
        app.shutdown()


@cli.group("speech")
def speech_group() -> None:
    """Offline speech recognition for IVR prompt checks (needs phonesimul[speech])."""


@speech_group.command("status")
@click.pass_obj
def speech_status(state: CliState) -> None:
    """Show whether Vosk and a speech model are available (exit 1 if not)."""
    from phonesimul.core import speech

    configured = ""
    target = find_config_path(state.config_path)
    if target is not None:
        try:
            configured = load_config(target).speech.model_path
        except ConfigError:
            pass
    problem = speech.availability(configured)
    model = speech.resolve_model_path(configured)
    click.echo(f"model: {model or 'not found'}")
    if problem:
        fail(problem)
    click.echo("OK  speech recognition is available (audio stays on this machine)")


@speech_group.command("download-model")
def speech_download_model() -> None:
    """Download the small English Vosk model (about 50 MB) to ~/.phonesimul/models."""
    from phonesimul.core import speech
    from phonesimul.core.errors import SpeechError

    click.echo(f"Downloading {speech.MODEL_URL} (only the model is fetched; no audio is sent)")
    try:
        path = speech.download_model()
    except SpeechError as exc:
        fail(str(exc))
    click.echo(f"OK  model at {path}")


@cli.group("config")
def config_group() -> None:
    """Validate, show or create configuration files."""


@config_group.command("validate")
@click.argument("path", required=False, type=click.Path(dir_okay=False))
@click.pass_obj
def config_validate(state: CliState, path: str | None) -> None:
    """Validate a config file (exit 2 if invalid). Also checks password sources."""
    target = find_config_path(path or state.config_path)
    if target is None:
        fail("no config file found", ExitCode.USAGE)
    try:
        config = load_config(target)
        for acc in config.accounts:
            acc.resolve_password()
        if config.invite_body:
            config.invite_body.read()
    except ConfigError as exc:
        fail(str(exc), ExitCode.USAGE)
    click.echo(f"OK  {target}  ({len(config.accounts)} account(s))")


@config_group.command("show")
@click.pass_obj
def config_show(state: CliState) -> None:
    """Print the effective configuration (passwords masked)."""
    target = find_config_path(state.config_path)
    try:
        config = load_config(target) if target else AppConfig()
    except ConfigError as exc:
        fail(str(exc), ExitCode.USAGE)
    data = config.model_dump(mode="json")
    for acc in data["accounts"]:
        if acc.get("auth_password"):
            acc["auth_password"] = "********"
    for section, key in (("nat", "turn_password"), ("security", "tls_privkey_password")):
        if data[section].get(key):
            data[section][key] = "********"
    click.echo(f"# source: {target or 'built-in defaults'}")
    click.echo(yaml.safe_dump(data, sort_keys=False), nl=False)


@config_group.command("init")
@click.argument("path", required=False, type=click.Path(dir_okay=False))
@click.option("--force", is_flag=True, help="Overwrite an existing file.")
def config_init(path: str | None, force: bool) -> None:
    """Write a starter config (default ~/.phonesimul/config.yaml)."""
    from importlib.resources import files

    target = Path(path) if path else USER_CONFIG
    if target.exists() and not force:
        fail(f"{target} exists (use --force to overwrite)", ExitCode.USAGE)
    template = files("phonesimul").joinpath("data/config_template.yaml").read_text(encoding="utf-8")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(template, encoding="utf-8")
    click.echo(f"Wrote {target} - edit the account section, then: phonesimul config validate")


@cli.command()
def version() -> None:
    """Show PhoneSimul and PJSIP versions."""
    click.echo(f"phonesimul {__version__}")
    try:
        import pjsua2 as pj

        # No libCreate(): it is not needed for the version and logs ~20 lines to the console
        click.echo(f"pjsip {pj.Endpoint().libVersion().full}")
    except ImportError:
        click.echo("pjsip not installed (demo mode only)")
    except Exception as exc:  # pragma: no cover
        click.echo(f"pjsip error: {exc}")


def main() -> None:
    """Console entry point for `phonesimul-cli`."""
    try:
        cli(standalone_mode=True)
    except PhoneSimulError as exc:  # pragma: no cover - last-resort guard
        fail(str(exc))


# Keep save_config importable from here for scripts that used it
__all__ = ["cli", "main", "save_config"]
