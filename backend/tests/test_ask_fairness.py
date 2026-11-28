"""Fair sharing of the global LLM slots: per-user cap and acquire timeout."""

import asyncio
from uuid import uuid4

import pytest
from fastapi import HTTPException

from app.api import deps
from app.core.config import settings


@pytest.fixture
def slots(monkeypatch):
    """A tiny global pool so tests can exhaust it quickly."""
    monkeypatch.setattr(deps, "_ask_semaphore", asyncio.Semaphore(2))
    monkeypatch.setattr(deps, "_user_inflight", {})
    monkeypatch.setattr(settings, "ask_max_inflight_per_user", 1)
    monkeypatch.setattr(settings, "ask_acquire_timeout_s", 0.2)


def test_defaults():
    from app.core.config import Settings

    s = Settings()
    assert s.ask_max_inflight_per_user == 1
    assert s.ask_acquire_timeout_s == 60.0


@pytest.mark.asyncio
async def test_second_request_from_same_user_is_refused(slots):
    user = uuid4()
    async with deps.ask_slot(user):
        with pytest.raises(deps.AskBusy) as exc:
            async with deps.ask_slot(user):
                pass
    assert exc.value.status_code == 429
    assert exc.value.headers["Retry-After"]


@pytest.mark.asyncio
async def test_other_users_are_not_blocked_by_one_user(slots):
    async with deps.ask_slot(uuid4()):
        async with deps.ask_slot(uuid4()):
            pass


@pytest.mark.asyncio
async def test_full_pool_times_out_instead_of_waiting_forever(slots):
    async with deps.ask_slot(uuid4()), deps.ask_slot(uuid4()):
        with pytest.raises(deps.AskBusy) as exc:
            async with deps.ask_slot(uuid4()):
                pass
    assert exc.value.status_code == 503
    assert exc.value.headers["Retry-After"]


@pytest.mark.asyncio
async def test_slot_released_after_exception(slots):
    user = uuid4()
    with pytest.raises(RuntimeError):
        async with deps.ask_slot(user):
            raise RuntimeError("boom")
    async with deps.ask_slot(user):
        pass
    assert deps._ask_semaphore._value == 2
    assert deps._user_inflight == {}


@pytest.mark.asyncio
async def test_slot_released_after_cancellation(slots):
    user = uuid4()
    started = asyncio.Event()

    async def hold():
        async with deps.ask_slot(user):
            started.set()
            await asyncio.sleep(30)

    task = asyncio.create_task(hold())
    await started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert deps._ask_semaphore._value == 2
    assert deps._user_inflight == {}


@pytest.mark.asyncio
async def test_slot_released_when_stream_generator_is_closed(slots):
    user = uuid4()

    async def stream():
        async with deps.ask_slot(user):
            yield 1
            yield 2

    gen = stream()
    await gen.__anext__()
    await gen.aclose()  # client disconnect closes the generator mid-stream
    assert deps._ask_semaphore._value == 2
    assert deps._user_inflight == {}


@pytest.mark.asyncio
async def test_timed_out_waiter_leaves_no_residue(slots):
    async with deps.ask_slot(uuid4()), deps.ask_slot(uuid4()):
        with pytest.raises(deps.AskBusy):
            async with deps.ask_slot(uuid4()):
                pass
    assert deps._ask_semaphore._value == 2
    assert deps._user_inflight == {}


def test_busy_is_an_http_exception():
    assert issubclass(deps.AskBusy, HTTPException)
