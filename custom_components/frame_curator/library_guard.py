"""Serialization for Library operations and their submitted workers."""

import asyncio
import logging
from collections.abc import Callable
from functools import wraps
from threading import Lock
from weakref import WeakKeyDictionary

_LOGGER = logging.getLogger(__name__)
_CURATOR_LOCKS = WeakKeyDictionary()


class LibraryReadBusy(Exception):
    """A writer owns or is queued for the Library guard."""


class _CuratorLock(asyncio.Lock):
    """Track pending acquisitions through the handoff between tasks."""

    def __init__(self) -> None:
        super().__init__()
        self._acquiring = 0

    async def acquire(self) -> bool:
        self._acquiring += 1
        try:
            return await super().acquire()
        finally:
            self._acquiring -= 1

    def available(self) -> bool:
        return not self.locked() and self._acquiring == 0

    async def try_acquire(self) -> bool:
        """Acquire without suspension, or leave the lock to a queued waiter."""
        if not self.available():
            return False
        return await super().acquire()


def curator_lock(hass) -> _CuratorLock:
    """Return the one curator-operation lock owned by this HA instance."""
    if (lock := _CURATOR_LOCKS.get(hass)) is None:
        lock = _CURATOR_LOCKS[hass] = _CuratorLock()
    return lock


def submit_library_job[T](hass, function: Callable[..., T], *args, on_result: Callable[[T], None] | None = None) -> asyncio.Future[T]:
    """Disarm queued work on failure, or settle after the worker and its result callback."""
    loop = asyncio.get_running_loop()
    settled = loop.create_future()
    claim = Lock()
    started = disarmed = False

    def settle_result(result: T) -> None:
        if on_result is not None:
            try:
                on_result(result)
            except BaseException as err:
                settled.set_exception(err)
                return
        settled.set_result(result)

    @wraps(function)
    def run():
        nonlocal started
        with claim:
            if disarmed:
                return
            started = True
        try:
            result = function(*args)
        except BaseException as err:
            loop.call_soon_threadsafe(settled.set_exception, err)
        else:
            loop.call_soon_threadsafe(settle_result, result)

    def disarm_unstarted() -> bool:
        nonlocal disarmed
        with claim:
            if started:
                return False
            disarmed = True
            return True

    def settle_unstarted(job):
        if job.cancelled():
            error = None
        elif (error := job.exception()) is None:
            return
        if not disarm_unstarted():
            return
        if error is None:
            settled.cancel()
        else:
            settled.set_exception(error)

    # An executor can enqueue the wrapper and then raise while starting its
    # thread. If the worker already claimed the job, it must settle first.
    try:
        submitted = hass.async_add_executor_job(run)
    except BaseException as error:
        if disarm_unstarted():
            raise
        failed = loop.create_future()

        def report_submission_error(worker, submission_error=error):
            if not worker.cancelled():
                worker.exception()
            failed.set_exception(submission_error)

        settled.add_done_callback(report_submission_error)
        return failed

    # HA can cancel its tracked Future, or the executor can fail before
    # invoking the wrapper. Disarm unstarted work before settling either case.
    submitted.add_done_callback(settle_unstarted)
    return settled


async def async_run_library_job[T](hass, function, *args) -> T:
    """Submit a blocking action and keep ownership until the worker settles."""
    return await async_wait_for_library_job(submit_library_job(hass, function, *args))


async def async_wait_for_library_job[T](job: asyncio.Future[T]) -> T:
    """Do not release a guard while a submitted operation can still act."""
    cancelled = None
    while not job.done():
        try:
            await asyncio.wait((job,))
        except asyncio.CancelledError as err:
            cancelled = err
    if cancelled is not None:
        if not job.cancelled() and job.exception() is not None:
            _LOGGER.error("Library operation failed after caller cancellation", exc_info=job.exception())
        raise cancelled
    return job.result()
