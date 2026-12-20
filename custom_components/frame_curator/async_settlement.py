"""Keep coordinated work's executor jobs owned until they settle."""

import asyncio
import logging
from contextvars import ContextVar

_LOGGER = logging.getLogger(__name__)
COORDINATED_WORK = ContextVar("frame_curator_coordinated_work", default=False)


class Drain:
    """Wait through repeated cancellation without cancelling the awaited job."""

    def __init__(self):
        self.cancelled = None

    async def wait(self, job):
        while not job.done():
            try:
                await asyncio.wait((job,))
            except asyncio.CancelledError as err:
                self.cancelled = err
        return job.result()

    def propagate(self):
        if self.cancelled is not None:
            raise self.cancelled


async def async_settle(job):
    """Propagate cancellation only after the owned job exits."""
    drain = Drain()
    try:
        return await drain.wait(job)
    except Exception:
        if drain.cancelled is not None:
            _LOGGER.exception("Frame Curator work failed after cancellation")
        raise
    finally:
        drain.propagate()


async def async_executor_job(hass, function, *args):
    """Do not expose an owned job to cancellation by the HA task tracker."""
    if not COORDINATED_WORK.get():
        return await hass.async_add_executor_job(function, *args)
    return await async_settle(asyncio.get_running_loop().run_in_executor(None, function, *args))


async def async_thread_job(function, *args):
    """Settle coordinated SQLite writes even if their coroutine cancels."""
    if not COORDINATED_WORK.get():
        return await asyncio.to_thread(function, *args)
    return await async_settle(asyncio.get_running_loop().run_in_executor(None, function, *args))
