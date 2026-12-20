"""Nonblocking published snapshots for the enrolled Share routes."""

from collections.abc import Awaitable, Callable
from contextlib import ExitStack, asynccontextmanager, contextmanager
from dataclasses import dataclass

from . import inbox_coordination as gate
from .library_guard import async_wait_for_library_job, submit_library_job
from .primary_writer import (
    WriterBlocked,
    _generation_history,
    _invalidate_enrollment,
    _observe_generation,
    try_reader_curator,
)


@dataclass(frozen=True)
class Publication:
    enrollment: str
    counter: int
    records: tuple
    database: tuple


@dataclass(frozen=True)
class PublishedRead:
    publication: Publication
    read: Callable[..., Awaitable]


def require_observed_publication(hass, publication):
    """Refuse old evidence without re-observing an already superseded counter."""
    if _generation_history(hass).get(publication.enrollment) != (publication.counter, publication.records):
        raise WriterBlocked("Primary Share publication is no longer current")


_READ_ERRORS = (OSError, ValueError, RuntimeError, WriterBlocked, gate.CoordinationBlocked)


def _sample(storage, directory, lock, mount, errors):
    counter, records, database = storage._reader_snapshot(directory, lock, mount, errors)
    return Publication(storage.enrollment, counter, records, database)


def _open(storage, stack, errors):
    directory, lock, mount = gate._open_gate(
        str(storage.gate_path), storage.gate_exclusions, stack, errors, shared=True,
    )
    try:
        return directory, lock, mount, _sample(storage, directory, lock, mount, errors)
    except _READ_ERRORS as error:
        # The shared gate was admitted. An invalid publication under it is
        # loss of continuity, even if cancellation wins the caller's result.
        return error


def _check(storage, lease, errors):
    directory, lock, mount, publication = lease
    current = _sample(storage, directory, lock, mount, errors)
    return current, current == publication


@contextmanager
def _publication_stack(hass, enrollment, errors):
    """Release the gate and revoke trust if any tracked close fails."""
    try:
        with ExitStack() as stack:
            yield stack
    except BaseException as err:
        gate._attach_cleanup_errors(err, errors)
        raise
    finally:
        if errors:
            _invalidate_enrollment(hass, enrollment)
    if errors:
        error = WriterBlocked("Primary Share descriptor cleanup failed")
        gate._attach_cleanup_errors(error, errors)
        raise error


@asynccontextmanager
async def async_published_read(hass, primary, *, expected_publication=None):
    """Prove publication under the same shared gate and immediate curator guard."""
    writer = primary.writer
    writer._require_current()
    errors = []

    def observe(publication):
        _observe_generation(hass, publication.enrollment, publication.counter, publication.records)

    def observe_open(opened):
        if isinstance(opened, BaseException):
            _invalidate_enrollment(hass, writer.storage.enrollment)
            raise WriterBlocked("Primary Share publication verification failed") from opened
        observe(opened[3])

    with writer._track_reader(), _publication_stack(hass, writer.storage.enrollment, errors) as stack:
        lease = await async_wait_for_library_job(submit_library_job(
            hass, _open, writer.storage, stack, errors, on_result=observe_open,
        ))
        async with try_reader_curator(hass, stack.close) as admitted:
            if not admitted:
                raise WriterBlocked("Primary Share curator guard is busy")
            writer._require_current()
            publication = lease[3]
            if expected_publication is not None and publication != expected_publication:
                raise WriterBlocked("Primary Share publication changed between leases")

            async def snapshot(read, validate):
                def checked_read():
                    result = read()
                    try:
                        current, unchanged = _check(writer.storage, lease, errors)
                    except _READ_ERRORS as err:
                        return result, None, err
                    if unchanged:
                        validate(result)
                    return result, current, None

                def observe_result(result):
                    _, current, error = result
                    if error is not None:
                        _invalidate_enrollment(hass, publication.enrollment)
                        raise WriterBlocked("Primary Share publication verification failed") from error
                    observe(current)
                    if current != publication:
                        _invalidate_enrollment(hass, publication.enrollment)
                        raise WriterBlocked("Primary Share publication changed within the lease")

                result, _, _ = await async_wait_for_library_job(submit_library_job(
                    hass, checked_read, on_result=observe_result,
                ))
                writer._require_current()
                return result

            yield PublishedRead(publication, snapshot)
