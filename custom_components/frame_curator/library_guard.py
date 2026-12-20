"""Serialization for Library operations and their submitted workers."""

import asyncio
import logging
from functools import wraps
from threading import Lock
from weakref import WeakKeyDictionary

_LOGGER = logging.getLogger(__name__)
_CURATOR_LOCKS = WeakKeyDictionary()


def curator_lock(hass) -> asyncio.Lock:
    """Return the one curator-operation lock owned by this HA instance."""
    if (lock := _CURATOR_LOCKS.get(hass)) is None:
        lock = _CURATOR_LOCKS[hass] = asyncio.Lock()
    return lock


def submit_library_job[T](hass, function, *args) -> asyncio.Future[T]:
    """Resolve from the thread's actual exit, or disarm work still in the queue."""
    loop = asyncio.get_running_loop()
    settled = loop.create_future()
    claim = Lock()
    started = disarmed = False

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
            loop.call_soon_threadsafe(settled.set_result, result)

    def settle_unstarted(job):
        nonlocal disarmed
        if job.cancelled():
            error = None
        elif (error := job.exception()) is None:
            return
        with claim:
            if started:
                return
            disarmed = True
        if error is None:
            settled.cancel()
        else:
            settled.set_exception(error)

    # HA can cancel its tracked Future, or the executor can fail before
    # invoking the wrapper. Disarm unstarted work before settling either case.
    hass.async_add_executor_job(run).add_done_callback(settle_unstarted)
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
