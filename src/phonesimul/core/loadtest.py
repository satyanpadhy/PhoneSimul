"""Load test engine: paced call generation with a concurrency cap and per-call metrics.

Each generated call: INVITE -> wait for answer (setup timeout) -> hold -> BYE.
Calls are launched at `rate` calls/second (optionally ramped up), never more than
`concurrency` at once, until `total` calls were attempted or `duration` elapsed.
"""

from __future__ import annotations

import logging
import math
import random
import threading
import time
from array import array
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from phonesimul.core.call_base import BaseCall, CallState
from phonesimul.core.errors import CallError
from phonesimul.core.events import EventType

if TYPE_CHECKING:
    from phonesimul.app import PhoneSimulApp

logger = logging.getLogger(__name__)


@dataclass
class LoadProfile:
    """What to generate."""

    targets: list[str]
    rate: float = 1.0  # calls per second (fractional allowed: 0.2 = one call every 5 s)
    total: int = 10  # calls to attempt (0 = unlimited, bounded by duration)
    concurrency: int = 10
    duration: float = 60.0  # seconds of call generation (0 = until total is reached)
    hold: float = 5.0  # seconds each answered call stays up
    hold_jitter: float = 0.0  # +/- random seconds added to hold
    setup_timeout: float = 30.0  # max seconds from INVITE to answer
    ramp_up: float = 0.0  # seconds to reach the full rate
    account: str | None = None
    headers: list[Any] = field(default_factory=list)
    dtmf: str = ""  # digits sent after answer
    play_file: str = ""  # WAV injected after answer
    max_failure_rate: float = 0.0  # abort when exceeded (0..1, 0 = never), after 20 calls
    drain_timeout: float = 0.0  # extra wait for calls at the end (0 = hold + setup_timeout)

    def validate(self) -> None:
        if not self.targets:
            raise ValueError("at least one target is required")
        if self.rate <= 0:
            raise ValueError("rate must be > 0")
        if self.concurrency < 1:
            raise ValueError("concurrency must be >= 1")
        if self.total <= 0 and self.duration <= 0:
            raise ValueError("set total and/or duration, otherwise the test never ends")
        if self.hold < 0 or self.setup_timeout <= 0:
            raise ValueError("hold must be >= 0 and setup_timeout > 0")
        if not 0 <= self.max_failure_rate <= 1:
            raise ValueError("max_failure_rate must be between 0 and 1")


@dataclass
class CallRecord:
    index: int
    target: str
    started_at: float
    outcome: str = "pending"  # connected | failed | timeout | error
    status_code: int = 0
    reason: str = ""
    pdd_ms: float | None = None
    setup_ms: float | None = None
    duration_s: float = 0.0
    mos: float | None = None
    loss_pct: float | None = None
    jitter_ms: float | None = None


def percentile(values: array | list[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    k = (len(ordered) - 1) * pct / 100
    lo, hi = math.floor(k), math.ceil(k)
    if lo == hi:
        return float(ordered[int(k)])
    return float(ordered[lo] + (ordered[hi] - ordered[lo]) * (k - lo))


class LoadTestStats:
    """Thread-safe aggregate statistics (+ optional per-call records)."""

    def __init__(self, keep_records: bool = False) -> None:
        self._lock = threading.Lock()
        self.keep_records = keep_records
        self.records: list[CallRecord] = []
        self.attempted = 0
        self.connected = 0
        self.failed = 0
        self.timeouts = 0
        self.errors = 0  # could not even send the INVITE
        self.active = 0
        self.max_concurrent = 0
        self.status_codes: Counter[int] = Counter()
        self.failure_reasons: Counter[str] = Counter()
        self.pdd = array("d")
        self.setup = array("d")
        self.durations = array("d")
        self.mos = array("d")
        self.loss = array("d")
        self.jitter = array("d")
        self.started = time.monotonic()
        self.started_wall = time.time()
        self.finished: float | None = None
        self.generation_ended: float | None = None  # last call launched
        self.aborted = ""

    @property
    def completed(self) -> int:
        return self.connected + self.failed + self.timeouts + self.errors

    @property
    def elapsed(self) -> float:
        return (self.finished or time.monotonic()) - self.started

    def on_attempt(self) -> None:
        with self._lock:
            self.attempted += 1
            self.active += 1
            self.max_concurrent = max(self.max_concurrent, self.active)

    def on_error(self, record: CallRecord) -> None:
        with self._lock:
            self.errors += 1
            self.active = max(0, self.active - 1)
            self.failure_reasons[record.reason or "error"] += 1
            self._keep(record)

    def on_end(self, record: CallRecord) -> None:
        with self._lock:
            self.active = max(0, self.active - 1)
            if record.status_code:
                self.status_codes[record.status_code] += 1
            if record.pdd_ms is not None:
                self.pdd.append(record.pdd_ms)
            if record.outcome == "connected":
                self.connected += 1
                if record.setup_ms is not None:
                    self.setup.append(record.setup_ms)
                self.durations.append(record.duration_s)
                if record.mos is not None:
                    self.mos.append(record.mos)
                    self.loss.append(record.loss_pct or 0.0)
                    self.jitter.append(record.jitter_ms or 0.0)
            elif record.outcome == "timeout":
                self.timeouts += 1
                self.failure_reasons["setup timeout"] += 1
            else:
                self.failed += 1
                self.failure_reasons[f"{record.status_code} {record.reason}".strip()] += 1
            self._keep(record)

    def _keep(self, record: CallRecord) -> None:
        if self.keep_records:
            self.records.append(record)

    @property
    def failure_rate(self) -> float:
        done = self.completed
        return 0.0 if done == 0 else (self.failed + self.timeouts + self.errors) / done

    def to_dict(self) -> dict[str, Any]:
        with self._lock:
            done = self.completed
            elapsed = self.elapsed
            gen = ((self.generation_ended or time.monotonic()) - self.started) if self.attempted else 0.0

            def dist(values: array) -> dict[str, float]:
                if not values:
                    return {
                        "avg": 0.0,
                        "min": 0.0,
                        "max": 0.0,
                        "p50": 0.0,
                        "p90": 0.0,
                        "p95": 0.0,
                        "p99": 0.0,
                    }
                return {
                    "avg": round(sum(values) / len(values), 2),
                    "min": round(min(values), 2),
                    "max": round(max(values), 2),
                    "p50": round(percentile(values, 50), 2),
                    "p90": round(percentile(values, 90), 2),
                    "p95": round(percentile(values, 95), 2),
                    "p99": round(percentile(values, 99), 2),
                }

            return {
                "started_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(self.started_wall)),
                "elapsed_s": round(elapsed, 2),
                "calls_attempted": self.attempted,
                "calls_completed": done,
                "calls_connected": self.connected,
                "calls_failed": self.failed,
                "calls_timeout": self.timeouts,
                "calls_error": self.errors,
                "calls_active": self.active,
                "success_rate_pct": round(100 * self.connected / done, 2) if done else 0.0,
                "max_concurrent": self.max_concurrent,
                "calls_per_second": round(self.attempted / gen, 3) if gen > 0 else 0.0,
                "avg_pdd_ms": dist(self.pdd)["avg"],
                "avg_setup_ms": dist(self.setup)["avg"],
                "avg_duration_s": round(sum(self.durations) / len(self.durations), 3)
                if self.durations else 0.0,
                "pdd_ms": dist(self.pdd),
                "mos": dist(self.mos),
                "packet_loss_pct": dist(self.loss),
                "jitter_ms": dist(self.jitter),
                "calls_with_quality": len(self.mos),
                "setup_ms": dist(self.setup),
                "status_codes": {str(k): v for k, v in sorted(self.status_codes.items())},
                "error_breakdown": dict(self.failure_reasons.most_common()),
                "aborted": self.aborted,
            }  # fmt: skip


ProgressFn = Callable[[LoadTestStats], None]


class LoadTestRunner:
    """Runs a LoadProfile against an initialized PhoneSimulApp."""

    def __init__(self, app: PhoneSimulApp, profile: LoadProfile, keep_records: bool = False) -> None:
        profile.validate()
        self.app = app
        self.profile = profile
        self.stats = LoadTestStats(keep_records)
        self._stop = threading.Event()
        self._records: dict[int, CallRecord] = {}
        self._lock = threading.Lock()
        self._rng = random.Random()

    def stop(self, reason: str = "stopped") -> None:
        if not self.stats.aborted:
            self.stats.aborted = reason
        self._stop.set()

    # ── Event handling (worker thread) ──────────────────────────

    def _on_state(self, call: BaseCall | None = None, state: CallState | None = None, **_: Any) -> None:
        if call is None:
            return
        with self._lock:
            record = self._records.get(call.id)
        if record is None:
            return
        if state == CallState.CONFIRMED:
            self._on_answered(call)
        elif state == CallState.DISCONNECTED:
            with self._lock:
                self._records.pop(call.id, None)
            m = call.metrics
            record.status_code = call.last_status_code
            record.reason = call.last_reason
            record.pdd_ms = m.pdd_ms
            record.setup_ms = m.setup_ms
            record.duration_s = round(m.duration, 3)
            if call.quality is not None and call.quality.mos is not None:
                record.mos = call.quality.mos
                record.loss_pct = call.quality.loss_pct
                record.jitter_ms = call.quality.jitter_ms
            if call.user_data.get("lt_timeout"):
                record.outcome = "timeout"
            elif m.t_answered is not None:
                record.outcome = "connected"
            else:
                record.outcome = "failed"
            self.stats.on_end(record)

    def _on_answered(self, call: BaseCall) -> None:
        p = self.profile
        hold = max(0.0, p.hold + (self._rng.uniform(-p.hold_jitter, p.hold_jitter) if p.hold_jitter else 0))
        if p.dtmf:
            call._schedule(0.5, lambda: self._safe(call, lambda: call.send_dtmf(p.dtmf)))
        if p.play_file:
            call._schedule(0.1, lambda: self._safe(call, lambda: call.play_file(p.play_file, loop=True)))
        call._schedule(hold, lambda: self._safe(call, call.hangup))

    def _safe(self, call: BaseCall, fn: Callable[[], Any]) -> None:
        if call.is_ended:
            return
        try:
            fn()
        except Exception as exc:
            logger.debug("Load call #%d action failed: %s", call.id, exc)

    def _setup_timeout(self, call: BaseCall) -> None:
        if call.state not in (CallState.CONFIRMED, CallState.DISCONNECTED):
            call.user_data["lt_timeout"] = True
            self._safe(call, call.hangup)

    # ── Main loop (caller's thread) ─────────────────────────────

    def run(self, progress: ProgressFn | None = None, progress_interval: float = 5.0) -> LoadTestStats:
        p = self.profile
        unsubscribe = self.app.event_bus.subscribe(EventType.CALL_STATE, self._on_state)
        start = time.monotonic()
        self.stats.started = start
        next_progress = start + progress_interval
        launched = 0
        credit = 0.0
        last = start
        try:
            while not self._stop.is_set():
                now = time.monotonic()
                elapsed = now - start
                if p.duration > 0 and elapsed >= p.duration:
                    break
                if p.total > 0 and launched >= p.total:
                    break
                rate = p.rate if p.ramp_up <= 0 else p.rate * min(1.0, max(0.05, elapsed / p.ramp_up))
                credit = min(credit + (now - last) * rate, max(1.0, rate))  # no burst after a stall
                last = now
                while credit >= 1.0 and self.stats.active < p.concurrency:
                    if p.total > 0 and launched >= p.total:
                        break
                    credit -= 1.0
                    self._launch(launched)
                    launched += 1
                if (
                    p.max_failure_rate
                    and self.stats.completed >= 20
                    and self.stats.failure_rate > p.max_failure_rate
                ):
                    self.stop(f"failure rate {self.stats.failure_rate:.0%} exceeded {p.max_failure_rate:.0%}")
                    break
                if progress and now >= next_progress:
                    progress(self.stats)
                    next_progress = now + progress_interval
                time.sleep(min(0.01, 1.0 / rate / 4))
            self.stats.generation_ended = time.monotonic()
            self._drain(progress, progress_interval)
        finally:
            unsubscribe()
            self.stats.finished = time.monotonic()
        return self.stats

    def _launch(self, index: int) -> None:
        p = self.profile
        target = p.targets[index % len(p.targets)]
        record = CallRecord(index=index, target=target, started_at=time.time())
        self.stats.on_attempt()

        def start_on_worker() -> None:
            # On the worker, no call event can interleave between make_call() and the
            # record being registered (events are delivered on this same thread).
            resolved = self.app.header_injector.resolve(target, {"call_index": index})
            call = self.app.make_call(resolved, account=p.account, headers=p.headers, index=index)
            with self._lock:
                self._records[call.id] = record
            if call.is_ended:  # failed synchronously, before we were tracking it
                self._on_state(call=call, state=CallState.DISCONNECTED)
                return
            call._schedule(p.setup_timeout, lambda: self._setup_timeout(call))

        try:
            self.app.worker.call(start_on_worker)
        except (CallError, Exception) as exc:
            record.outcome, record.reason = "error", str(exc)
            self.stats.on_error(record)
            logger.debug("Load call %d could not start: %s", index, exc)

    def _drain(self, progress: ProgressFn | None, interval: float) -> None:
        p = self.profile
        limit = p.drain_timeout or (p.hold + p.hold_jitter + p.setup_timeout + 5)
        deadline = time.monotonic() + limit
        next_progress = time.monotonic() + interval
        while self.stats.active > 0 and time.monotonic() < deadline:
            if self._stop.is_set() and self.stats.aborted == "interrupted":
                break
            if progress and time.monotonic() >= next_progress:
                progress(self.stats)
                next_progress = time.monotonic() + interval
            time.sleep(0.05)
        if self.stats.active > 0:
            logger.warning("%d call(s) still active after drain: hanging up", self.stats.active)
            self.app.hangup_all(timeout=5)
            time.sleep(0.2)
