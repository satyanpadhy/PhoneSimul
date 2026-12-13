"""The SIP worker: one thread that owns the SIP stack.

PJSUA2 from Python is only safe when every call into the library - and every destruction
of a pj object - happens on a thread PJSIP knows about. PhoneSimul therefore runs PJSIP
with no internal SIP worker threads (uaConfig.threadCnt = 0) and gives it one dedicated
thread that:

  * executes commands submitted from any thread (GUI, CLI, plugins) in FIFO order,
  * runs timers (registration backoff, scheduled hangups, demo simulation),
  * polls the SIP stack (Endpoint.libHandleEvents) so all PJSIP callbacks fire here.

Code already running on the worker thread (e.g. inside a PJSIP callback) calls straight
through instead of queueing, so callbacks can safely use the public API without deadlock.

The same worker drives demo mode (no poll function): simulated calls are plain timers,
so thousands of demo calls cost no extra threads.
"""

from __future__ import annotations

import heapq
import itertools
import logging
import threading
import time
from collections import deque
from collections.abc import Callable
from concurrent.futures import Future
from typing import Any, TypeVar

logger = logging.getLogger(__name__)

T = TypeVar("T")

DEFAULT_CALL_TIMEOUT = 15.0


class WorkerStoppedError(RuntimeError):
    """The worker is not running, so the command cannot be executed."""


class TimerHandle:
    """Handle returned by call_later(); cancel() prevents the callback from running."""

    __slots__ = ("when", "_cancelled")

    def __init__(self, when: float) -> None:
        self.when = when
        self._cancelled = False

    def cancel(self) -> None:
        self._cancelled = True

    @property
    def cancelled(self) -> bool:
        return self._cancelled


class SipWorker:
    """Single-threaded executor + timer wheel + SIP stack poller."""

    def __init__(self, name: str = "sip-worker", poll_ms: int = 10) -> None:
        self.name = name
        self.poll_ms = max(1, int(poll_ms))
        self._poll: Callable[[int], Any] | None = None
        self._queue: deque[tuple[Callable[[], Any], Future[Any]]] = deque()
        self._timers: list[tuple[float, int, TimerHandle, Callable[[], Any]]] = []
        self._seq = itertools.count()
        self._cond = threading.Condition()
        self._thread: threading.Thread | None = None
        self._running = False
        self._stopping = False

    # ── Lifecycle ───────────────────────────────────────────────

    @property
    def is_running(self) -> bool:
        return self._running

    def in_worker_thread(self) -> bool:
        return self._thread is not None and threading.current_thread() is self._thread

    def start(self) -> None:
        if self._running:
            return
        self._running = True
        self._stopping = False
        self._thread = threading.Thread(target=self._run, name=self.name, daemon=True)
        self._thread.start()

    def set_poller(self, poll: Callable[[int], Any] | None) -> None:
        """Install the SIP stack poll function (called with a timeout in ms). Worker-thread only."""
        self._poll = poll

    def stop(self, timeout: float = 10.0) -> None:
        """Finish queued commands, then stop. Timers that have not fired are dropped."""
        if not self._running or self._thread is None:
            return
        if self.in_worker_thread():
            raise RuntimeError("SipWorker.stop() must not be called from the worker thread")
        with self._cond:
            self._stopping = True
            self._cond.notify_all()
        self._thread.join(timeout)
        if self._thread.is_alive():
            logger.error("SIP worker did not stop within %.1fs", timeout)
        self._running = False
        self._thread = None

    # ── Submitting work ─────────────────────────────────────────

    def submit(self, fn: Callable[..., T], *args: Any, **kwargs: Any) -> Future[T]:
        """Queue fn(*args) on the worker; returns a Future. Runs inline if already on the worker."""
        future: Future[T] = Future()
        if self.in_worker_thread():
            _run_into(future, lambda: fn(*args, **kwargs))
            return future
        with self._cond:
            if not self._running or self._stopping:
                future.set_exception(WorkerStoppedError(f"{self.name} is not running"))
                return future
            self._queue.append((lambda: fn(*args, **kwargs), future))
            self._cond.notify()
        return future

    def call(
        self, fn: Callable[..., T], *args: Any, timeout: float = DEFAULT_CALL_TIMEOUT, **kwargs: Any
    ) -> T:
        """Run fn on the worker and wait for its result (re-raising its exception)."""
        return self.submit(fn, *args, **kwargs).result(timeout)

    def call_later(self, delay: float, fn: Callable[[], Any]) -> TimerHandle:
        """Run fn on the worker after `delay` seconds. Thread-safe."""
        when = time.monotonic() + max(0.0, delay)
        handle = TimerHandle(when)
        with self._cond:
            heapq.heappush(self._timers, (when, next(self._seq), handle, fn))
            self._cond.notify()
        return handle

    # ── Loop ────────────────────────────────────────────────────

    def _run(self) -> None:
        logger.debug("%s started", self.name)
        try:
            while True:
                with self._cond:
                    if self._stopping and not self._queue:
                        break
                    if self._poll is None and not self._queue and not self._due_timer():
                        self._cond.wait(self._idle_wait())
                    commands = list(self._queue)
                    self._queue.clear()
                for fn, future in commands:
                    _run_into(future, fn)
                self._run_due_timers()
                if self._poll is not None:
                    try:
                        # Short poll when work is waiting so commands are not delayed
                        self._poll(0 if self._queue else self.poll_ms)
                    except Exception:
                        logger.exception("SIP stack poll failed")
                        time.sleep(self.poll_ms / 1000)
        finally:
            # Anything still queued fails rather than hanging its caller forever
            with self._cond:
                pending = list(self._queue)
                self._queue.clear()
                self._timers.clear()
            for _, future in pending:
                if not future.done():
                    future.set_exception(WorkerStoppedError(f"{self.name} stopped"))
            logger.debug("%s stopped", self.name)

    def _due_timer(self) -> bool:
        return bool(self._timers) and self._timers[0][0] <= time.monotonic()

    def _idle_wait(self) -> float:
        if not self._timers:
            return 0.5
        return max(0.0, min(0.5, self._timers[0][0] - time.monotonic()))

    def _run_due_timers(self) -> None:
        now = time.monotonic()
        due: list[tuple[TimerHandle, Callable[[], Any]]] = []
        with self._cond:
            while self._timers and self._timers[0][0] <= now:
                _, _, handle, fn = heapq.heappop(self._timers)
                due.append((handle, fn))
        for handle, fn in due:
            if handle.cancelled:
                continue
            try:
                fn()
            except Exception:
                logger.exception("Timer callback failed")


def _run_into(future: Future[Any], fn: Callable[[], Any]) -> None:
    if not future.set_running_or_notify_cancel():
        return
    try:
        future.set_result(fn())
    except BaseException as exc:  # delivered to the caller, never kills the worker
        future.set_exception(exc)
