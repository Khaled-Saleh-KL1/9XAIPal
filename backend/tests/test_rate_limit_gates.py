"""The Redis gates that keep provider requests inside their limits."""
import threading
import time
import uuid

from app.core import rate_limit


def test_only_one_holder_of_a_turn_at_a_time():
    name, events = f"test-{uuid.uuid4().hex}", []

    def second():
        with rate_limit.exclusive_sync(name, 10):
            events.append("second")

    with rate_limit.exclusive_sync(name, 10):
        thread = threading.Thread(target=second)
        thread.start()
        time.sleep(0.3)
        events.append("first done")
    thread.join(timeout=10)

    assert events == ["first done", "second"]


def test_a_spent_budget_is_remembered_and_expires():
    name = f"test-{uuid.uuid4().hex}"
    assert not rate_limit.is_blocked_sync(name)

    rate_limit.set_blocked_sync(name, 1)

    assert rate_limit.is_blocked_sync(name)
    time.sleep(1.2)
    assert not rate_limit.is_blocked_sync(name)


def test_turns_count_up():
    name = f"test-{uuid.uuid4().hex}"
    assert [rate_limit.next_turn_sync(name) for _ in range(3)] == [0, 1, 2]
