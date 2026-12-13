"""Unit tests for the EventBus."""

import threading

from phonesimul.core.events import EventBus, EventType


class TestEventBus:
    def test_subscribe_and_emit(self):
        bus = EventBus()
        received = []

        def handler(**kwargs):
            received.append(kwargs)

        bus.subscribe(EventType.CALL_STATE, handler)
        bus.emit(EventType.CALL_STATE, state="CONFIRMED", call_id=1)

        assert len(received) == 1
        assert received[0]["state"] == "CONFIRMED"

    def test_unsubscribe(self):
        bus = EventBus()
        received = []

        def handler(**kwargs):
            received.append(kwargs)

        bus.subscribe(EventType.CALL_STATE, handler)
        bus.unsubscribe(EventType.CALL_STATE, handler)
        bus.emit(EventType.CALL_STATE, state="test")

        assert len(received) == 0

    def test_multiple_subscribers(self):
        bus = EventBus()
        results = {"a": [], "b": []}

        bus.subscribe(EventType.ERROR, lambda **kw: results["a"].append(kw))
        bus.subscribe(EventType.ERROR, lambda **kw: results["b"].append(kw))
        bus.emit(EventType.ERROR, message="test")

        assert len(results["a"]) == 1
        assert len(results["b"]) == 1

    def test_handler_error_does_not_crash(self):
        bus = EventBus()
        received = []

        def bad_handler(**kwargs):
            raise RuntimeError("intentional error")

        def good_handler(**kwargs):
            received.append(kwargs)

        bus.subscribe(EventType.LOG, bad_handler)
        bus.subscribe(EventType.LOG, good_handler)

        # Should not raise
        bus.emit(EventType.LOG, message="test")
        assert len(received) == 1

    def test_clear_removes_all(self):
        bus = EventBus()
        received = []

        bus.subscribe(EventType.CALL_STATE, lambda **kw: received.append(1))
        bus.clear()
        bus.emit(EventType.CALL_STATE, state="test")

        assert len(received) == 0

    def test_thread_safety(self):
        bus = EventBus()
        results = []

        def handler(**kwargs):
            results.append(threading.current_thread().name)

        bus.subscribe(EventType.CALL_STATE, handler)

        threads = []
        for i in range(10):
            t = threading.Thread(
                target=lambda i=i: bus.emit(EventType.CALL_STATE, i=i),
                name=f"thread-{i}",
            )
            threads.append(t)
            t.start()

        for t in threads:
            t.join()

        assert len(results) == 10
