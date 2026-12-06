"""Regression tests for retrying a slideshow tick when the TV does not answer."""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

import custom_components.frame_curator as api_init
from custom_components.frame_curator.const import DOMAIN
from custom_components.frame_curator.frame_runtime import (
    TICK_DONE,
    TICK_GATED,
    TICK_UNKNOWN,
)
from custom_components.frame_curator.runtime import (
    SamsungFrameRuntimeData,
)


@pytest.fixture
def client():
    """A Frame client whose Art Mode status each test overrides."""
    frame_client = MagicMock()
    frame_client.host = "frame.local"
    frame_client.token = "SAVED"
    frame_client.async_disconnect = AsyncMock()
    return frame_client


class _Frame:
    """Stand-in frame runtime: a tick reports the TV's Art Mode answer.

    The real gating is covered in ``test_frame_runtime.py``; these tests are
    about the retry scheduling around it.
    """

    def __init__(self, client):
        self.client = client
        self.library = MagicMock()
        self.ticks = 0

    async def tick(self):
        self.ticks += 1
        status = await self.client.async_get_artmode_status()
        if status is None:
            return TICK_UNKNOWN
        return TICK_DONE if status == "on" else TICK_GATED

    async def async_shutdown(self):
        return None


@pytest.fixture
def entry(hass, client):
    """A loaded config entry whose runtime owns ``client``."""
    config_entry = MockConfigEntry(
        domain=DOMAIN,
        data={"host": "frame.local", "token": "SAVED"},
    )
    config_entry.add_to_hass(hass)
    config_entry.runtime_data = SamsungFrameRuntimeData(client=client, frame=_Frame(client))
    return config_entry


def _capture_call_later(monkeypatch, scheduled):
    """Replace ``async_call_later`` with a recorder; return the cancel mocks."""

    def _fake_call_later(hass, delay, callback):
        cancel = MagicMock()
        scheduled.append({"delay": delay, "callback": callback, "cancel": cancel})
        return cancel

    monkeypatch.setattr(api_init, "async_call_later", _fake_call_later)


async def test_unknown_status_schedules_one_retry(hass, entry, client, monkeypatch):
    """An unknown Art Mode read defers the tick instead of dropping the interval."""
    scheduled = []
    _capture_call_later(monkeypatch, scheduled)
    client.async_get_artmode_status = AsyncMock(return_value=None)

    await api_init._do_slideshow_rotation(hass, entry, client)

    assert scheduled == [{"delay": 300, "callback": scheduled[0]["callback"], "cancel": scheduled[0]["cancel"]}]
    assert entry.runtime_data.slideshow_retries == 1


async def test_known_off_does_not_retry(hass, entry, client, monkeypatch):
    """A definite 'off' is a good read: the tick waits for the next interval."""
    scheduled = []
    _capture_call_later(monkeypatch, scheduled)
    client.async_get_artmode_status = AsyncMock(return_value="off")

    await api_init._do_slideshow_rotation(hass, entry, client)

    assert scheduled == []
    assert entry.runtime_data.slideshow_retries == 0


async def test_retry_stops_after_three(hass, entry, client, monkeypatch):
    """Three unanswered retries stop the loop instead of retrying forever."""
    scheduled = []
    _capture_call_later(monkeypatch, scheduled)
    client.async_get_artmode_status = AsyncMock(return_value=None)
    entry.runtime_data.slideshow_retries = 3

    await api_init._do_slideshow_rotation(hass, entry, client)

    assert scheduled == []
    assert entry.runtime_data.slideshow_retries == 3


async def test_retry_after_unload_does_nothing(hass, entry, client, monkeypatch):
    """A retry landing after the entry unloaded must not raise."""
    scheduled = []
    _capture_call_later(monkeypatch, scheduled)
    client.async_get_artmode_status = AsyncMock(return_value=None)
    entry.runtime_data = None

    await api_init._do_slideshow_rotation(hass, entry, client)

    assert scheduled == []


async def test_good_read_resets_retry_counter(hass, entry, client, monkeypatch):
    """A TV that answers again clears the retry budget for the next drop."""
    scheduled = []
    _capture_call_later(monkeypatch, scheduled)
    client.async_get_artmode_status = AsyncMock(return_value="on")
    entry.runtime_data.slideshow_retries = 2

    await api_init._do_slideshow_rotation(hass, entry, client)

    assert entry.runtime_data.slideshow_retries == 0
    assert scheduled == []
    assert entry.runtime_data.frame.ticks == 1


async def test_entry_without_frame_does_nothing(hass, entry, client, monkeypatch):
    """A runtime without a frame (not set up yet) makes no TV call."""
    scheduled = []
    _capture_call_later(monkeypatch, scheduled)
    client.async_get_artmode_status = AsyncMock(return_value=None)
    entry.runtime_data.frame = None

    await api_init._do_slideshow_rotation(hass, entry, client)

    client.async_get_artmode_status.assert_not_awaited()
    assert scheduled == []


async def test_unload_cancels_a_pending_retry(hass, entry, client, monkeypatch):
    """Unloading the entry cancels a retry that has not fired yet."""
    scheduled = []
    _capture_call_later(monkeypatch, scheduled)
    client.async_get_artmode_status = AsyncMock(return_value=None)

    await api_init._do_slideshow_rotation(hass, entry, client)
    assert len(scheduled) == 1
    frame = entry.runtime_data.frame

    with patch.object(hass.config_entries, "async_unload_platforms", AsyncMock(return_value=True)):
        assert await api_init.async_unload_entry(hass, entry)

    scheduled[0]["cancel"].assert_called_once()
    assert entry.runtime_data is None
    frame.library.unregister_frame.assert_called_once_with(entry.entry_id)


async def test_retry_firing_after_unload_does_nothing(hass, entry, client, monkeypatch):
    """A retry callback that fires after unload neither raises nor schedules work."""
    scheduled = []
    _capture_call_later(monkeypatch, scheduled)
    client.async_get_artmode_status = AsyncMock(return_value=None)

    await api_init._do_slideshow_rotation(hass, entry, client)
    callback = scheduled[0]["callback"]

    entry.runtime_data = None
    callback(None)  # must not raise

    assert scheduled == [scheduled[0]]
