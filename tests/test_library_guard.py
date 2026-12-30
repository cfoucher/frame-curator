"""Settlement tests for blocking jobs under the Library guard."""

import asyncio
import threading
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures.thread import BrokenThreadPool
from types import SimpleNamespace

import pytest

from custom_components.frame_curator.library_guard import (
    async_run_library_job,
    async_wait_for_library_job,
    curator_lock,
    submit_library_job,
)


async def test_try_acquire_leaves_released_guard_to_queued_writer(hass):
    guard = curator_lock(hass)
    waiting = asyncio.Event()
    entered = asyncio.Event()

    async def writer():
        waiting.set()
        async with guard:
            entered.set()

    async with guard:
        task = asyncio.create_task(writer())
        await waiting.wait()

    # The lock is released, but an earlier waiter owns the next turn.
    assert not guard.locked()
    assert not entered.is_set()
    assert not await guard.try_acquire()
    await asyncio.wait_for(task, 5)
    assert entered.is_set()


async def test_thread_start_failure_disarms_job_already_in_executor_queue(monkeypatch):
    loop = asyncio.get_running_loop()
    guard = asyncio.Lock()
    invoked = threading.Event()
    error = RuntimeError("cannot start the executor thread")
    real_start = threading.Thread.start
    attempts = 0

    def start(thread):
        nonlocal attempts
        if thread.name.startswith("guard-submit") and attempts == 0:
            attempts += 1
            raise error
        return real_start(thread)

    with ThreadPoolExecutor(max_workers=1, thread_name_prefix="guard-submit") as executor:
        def submit(function):
            return loop.run_in_executor(executor, function)

        hass = SimpleNamespace(async_add_executor_job=submit)
        with monkeypatch.context() as patcher:
            patcher.setattr(threading.Thread, "start", start)
            with pytest.raises(RuntimeError) as caught:
                async with guard:
                    await async_run_library_job(hass, invoked.set)

        assert caught.value is error
        assert attempts == 1
        assert not guard.locked()
        # The next submit starts the thread and drains the earlier queue entry.
        assert await asyncio.wait_for(submit(lambda: "next"), 5) == "next"
        assert not invoked.is_set()


@pytest.mark.parametrize("cancel", [False, True], ids=["submission-error", "repeated-cancellation"])
async def test_sync_submission_error_drains_worker_that_already_claimed_job(cancel):
    guard = asyncio.Lock()
    claimed = threading.Event()
    release = threading.Event()
    completed = threading.Event()
    dispatched = asyncio.Event()
    error = RuntimeError("submission failed after the worker started")

    def work():
        claimed.set()
        assert release.wait(5)
        completed.set()

    with ThreadPoolExecutor(max_workers=1) as executor:
        def submit(function):
            executor.submit(function)
            assert claimed.wait(5)
            dispatched.set()
            raise error

        hass = SimpleNamespace(async_add_executor_job=submit)

        async def caller():
            async with guard:
                await async_run_library_job(hass, work)

        waiting = asyncio.create_task(caller())
        try:
            await asyncio.wait_for(dispatched.wait(), 5)
            if cancel:
                waiting.cancel("first")
                await asyncio.sleep(0)
                waiting.cancel("second")
                await asyncio.sleep(0)
            assert guard.locked()
            assert not waiting.done()
            assert not completed.is_set()
            release.set()
            done, _ = await asyncio.wait((waiting,), timeout=5)
            assert waiting in done
            assert completed.is_set()
            assert not guard.locked()
            if cancel:
                with pytest.raises(asyncio.CancelledError, match="second"):
                    await waiting
            else:
                with pytest.raises(RuntimeError) as caught:
                    await waiting
                assert caught.value is error
        finally:
            release.set()
            await asyncio.gather(waiting, return_exceptions=True)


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
