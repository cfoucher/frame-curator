"""Settlement tests for blocking jobs under the Library guard."""

import asyncio
import threading
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures.thread import BrokenThreadPool
from types import SimpleNamespace

import pytest

from custom_components.frame_curator.library_guard import async_wait_for_library_job, submit_library_job


async def test_executor_initializer_failure_settles_job():
    """A real executor can accept a job whose wrapper never starts."""
    loop = asyncio.get_running_loop()
    invoked = threading.Event()
    exposed = None

    def fail_initializer():
        raise RuntimeError("initializer failed")

    with ThreadPoolExecutor(max_workers=1, initializer=fail_initializer) as executor:
        def submit(function):
            nonlocal exposed
            exposed = loop.run_in_executor(executor, function)
            return exposed

        settled = submit_library_job(SimpleNamespace(async_add_executor_job=submit), invoked.set)
        done, _ = await asyncio.wait((exposed,), timeout=5)
        assert exposed in done
        original = exposed.exception()

    assert isinstance(original, BrokenThreadPool)
    assert settled.done()
    with pytest.raises(BrokenThreadPool) as error:
        await async_wait_for_library_job(settled)
    assert error.value is original
    assert not invoked.is_set()


@pytest.fixture
async def detached_executor():
    """Let an adapter fail its exposed future independently of its wrapper."""
    exposed = asyncio.get_running_loop().create_future()
    wrappers = []

    def submit(function):
        wrappers.append(function)
        return exposed

    return SimpleNamespace(async_add_executor_job=submit), exposed, wrappers


async def test_failed_submission_disarms_a_late_detached_wrapper(detached_executor):
    hass, exposed, wrappers = detached_executor
    invoked = threading.Event()
    original = BrokenThreadPool("worker unavailable")
    settled = submit_library_job(hass, invoked.set)

    exposed.set_exception(original)
    await asyncio.sleep(0)
    assert exposed.exception() is original
    await asyncio.to_thread(wrappers[0])

    assert not invoked.is_set()
    assert settled.exception() is original


async def test_cancelled_waiter_releases_guard_after_pre_start_failure(detached_executor):
    hass, exposed, wrappers = detached_executor
    invoked = threading.Event()
    original = BrokenThreadPool("worker unavailable")
    settled = submit_library_job(hass, invoked.set)
    caller_entered = asyncio.Event()
    guard = asyncio.Lock()

    async def caller():
        async with guard:
            caller_entered.set()
            await async_wait_for_library_job(settled)

    waiting = asyncio.create_task(caller())
    try:
        await caller_entered.wait()
        waiting.cancel()
        await asyncio.sleep(0)
        assert guard.locked()
        exposed.set_exception(original)
        done, _ = await asyncio.wait((waiting,), timeout=5)
        assert exposed.exception() is original
        assert waiting in done
        assert waiting.cancelled()
        assert not guard.locked()
        assert settled.exception() is original
        await asyncio.to_thread(wrappers[0])
        assert not invoked.is_set()
    finally:
        if not settled.done():
            settled.cancel()
        await asyncio.gather(waiting, return_exceptions=True)


async def test_failed_exposed_future_leaves_started_worker_in_charge(detached_executor):
    hass, exposed, wrappers = detached_executor
    loop = asyncio.get_running_loop()
    entered = asyncio.Event()
    release = threading.Event()

    def work():
        loop.call_soon_threadsafe(entered.set)
        assert release.wait(5)
        return "worker result"

    settled = submit_library_job(hass, work)
    worker = asyncio.create_task(asyncio.to_thread(wrappers[0]))
    try:
        await asyncio.wait_for(entered.wait(), 5)
        original = BrokenThreadPool("detached future failed")
        exposed.set_exception(original)
        await asyncio.sleep(0)
        assert exposed.exception() is original
        assert not settled.done()
    finally:
        release.set()
        await worker
    assert await async_wait_for_library_job(settled) == "worker result"
