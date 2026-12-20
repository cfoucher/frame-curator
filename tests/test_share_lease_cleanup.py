"""A failed Share descriptor close removes the enrollment's publication trust."""

import asyncio
import threading

import pytest

from custom_components.frame_curator import inbox_coordination as gate
from custom_components.frame_curator import primary_share
from custom_components.frame_curator.primary_writer import WriterBlocked
from tests.test_primary_writer import (
    _available_elsewhere,
    _fixture_checkpoint,
    enrolled_fixture,
    enrolled_service,
    pytestmark,
)

assert pytestmark and enrolled_fixture and enrolled_service


@pytest.mark.parametrize("outcome", ["success", "validation", "cancellation", "mismatch"])
async def test_share_cleanup_failure_revokes_publication(hass, enrolled_service, monkeypatch, outcome):
    storage, entry, _, _ = enrolled_service
    primary = entry.runtime_data.primary
    publication_read = primary_share.async_published_read
    async with publication_read(hass, primary) as first:
        expected = first.publication
    if outcome == "mismatch":
        _fixture_checkpoint(storage, expected.counter + 1)

    close_error = OSError("injected Share lock close failure")
    validation_error = ValueError("injected Share validation failure")
    track_close = gate._track_close

    def fail_lock_close(stack, fd, resource, errors):
        if resource == "lock":
            stack.callback(errors.append, (resource, close_error))
        return track_close(stack, fd, resource, errors)

    def reject(_result):
        raise validation_error

    with monkeypatch.context() as patch:
        patch.setattr(gate, "_track_close", fail_lock_close)
        if outcome == "cancellation":
            started = asyncio.Event()
            release = threading.Event()

            def read():
                hass.loop.call_soon_threadsafe(started.set)
                assert release.wait(5)

            async def read_lease():
                async with publication_read(hass, primary) as lease:
                    await lease.read(read, lambda _result: None)

            task = asyncio.create_task(read_lease())
            try:
                await asyncio.wait_for(started.wait(), 5)
                task.cancel("cancel Share request")
                await asyncio.sleep(0)
                assert not task.done()
                assert not _available_elsewhere(storage.lock)
            finally:
                release.set()
                with pytest.raises(asyncio.CancelledError, match="cancel Share request") as caught:
                    await task
        elif outcome == "validation":
            with pytest.raises(ValueError) as caught:
                async with publication_read(hass, primary) as lease:
                    await lease.read(lambda: None, reject)
            assert caught.value is validation_error
        else:
            message = "changed between leases" if outcome == "mismatch" else "descriptor cleanup failed"
            with pytest.raises(WriterBlocked, match=message) as caught:
                async with publication_read(hass, primary, expected_publication=expected):
                    assert outcome == "success"

    assert _available_elsewhere(storage.lock)
    with pytest.raises(WriterBlocked, match="re-enrollment is required"):
        await primary.writer.async_check_ready()
    assert caught.value.cleanup_errors == (("lock", close_error),)
