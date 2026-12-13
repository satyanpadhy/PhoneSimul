"""SIP worker: ordering, re-entrancy, timers, errors, shutdown."""

from __future__ import annotations

import threading
import time

import pytest

from phonesimul.core.worker import SipWorker, WorkerStoppedError


@pytest.fixture
def worker():
    w = SipWorker(poll_ms=5)
    w.start()
    yield w
    if w.is_running:
        w.stop()


def test_runs_on_worker_thread(worker):
    assert worker.call(lambda: threading.current_thread().name) == "sip-worker"


def test_fifo_order(worker):
    seen: list[int] = []
    futures = [worker.submit(seen.append, i) for i in range(100)]
    for f in futures:
        f.result(2)
    assert seen == list(range(100))


def test_reentrant_call_does_not_deadlock(worker):
    assert worker.call(lambda: worker.call(lambda: 42)) == 42


def test_exception_propagates_and_worker_survives(worker):
    with pytest.raises(ZeroDivisionError):
        worker.call(lambda: 1 / 0)
    assert worker.call(lambda: "alive") == "alive"


def test_call_later_and_cancel(worker):
    hits: list[str] = []
    worker.call_later(0.05, lambda: hits.append("a"))
    handle = worker.call_later(0.05, lambda: hits.append("b"))
    handle.cancel()
    worker.call_later(0.0, lambda: hits.append("now"))
    time.sleep(0.25)
    assert hits == ["now", "a"]


def test_timers_fire_in_time_order(worker):
    hits: list[int] = []
    for delay in (0.15, 0.05, 0.10):
        worker.call_later(delay, lambda d=delay: hits.append(int(d * 100)))
    time.sleep(0.4)
    assert hits == [5, 10, 15]


def test_poller_called(worker):
    polls: list[int] = []
    worker.call(lambda: worker.set_poller(polls.append))
    time.sleep(0.1)
    worker.call(lambda: worker.set_poller(None))
    assert polls and all(ms in (0, 5) for ms in polls)


def test_failing_timer_does_not_kill_worker(worker):
    worker.call_later(0, lambda: 1 / 0)
    time.sleep(0.05)
    assert worker.call(lambda: 1) == 1


def test_submit_after_stop_fails_fast():
    w = SipWorker()
    w.start()
    w.stop()
    with pytest.raises(WorkerStoppedError):
        w.call(lambda: 1, timeout=1)


def test_stop_drains_queue():
    w = SipWorker()
    w.start()
    seen: list[int] = []
    for i in range(20):
        w.submit(seen.append, i)
    w.stop()
    assert seen == list(range(20))


def test_stop_from_worker_refused(worker):
    with pytest.raises(RuntimeError):
        worker.call(worker.stop)
