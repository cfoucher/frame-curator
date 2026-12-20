"""Serialization for Library operations and their submitted workers."""

import asyncio
import logging
from weakref import WeakKeyDictionary

_LOGGER = logging.getLogger(__name__)
_CURATOR_LOCKS = WeakKeyDictionary()


def curator_lock(hass) -> asyncio.Lock:
    """Return the one curator-operation lock owned by this HA instance."""
    if (lock := _CURATOR_LOCKS.get(hass)) is None:
        lock = _CURATOR_LOCKS[hass] = asyncio.Lock()
    return lock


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
