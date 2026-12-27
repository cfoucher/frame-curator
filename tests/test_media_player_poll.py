"""Poll-tolerance behavior for the Frame media player coordinator."""

import logging
from datetime import timedelta
from unittest.mock import AsyncMock, MagicMock

from homeassistant.config_entries import ConfigEntryState
from homeassistant.helpers.update_coordinator import UpdateFailed

from custom_components.frame_curator.api import DeviceUnavailableError
from custom_components.frame_curator.compat import create_entry_coordinator
from custom_components.frame_curator.const import DOMAIN
from custom_components.frame_curator.media_player import (
    SamsungFrameMediaPlayer,
)
from custom_components.frame_curator.media_player import (
    async_setup_entry as async_setup_media_player,
)
from custom_components.frame_curator.runtime import (
    SamsungFrameRuntimeData,
)
from tests.ha_helpers import MockConfigEntry


def _media_player(hass, entry, client):
    """Build the entity exactly as the platform does, with the real poll closure."""

    async def update_method():
        """Mirror the platform closure: look the poll up on the client each time."""
        return await client.async_get_state()

    coordinator = create_entry_coordinator(
        hass,
        logging.getLogger(__name__),
        entry,
        name="test-frame",
        update_method=update_method,
        update_interval=timedelta(seconds=30),
    )
    entry.runtime_data = SamsungFrameRuntimeData(
        client=client,
        coordinator=coordinator,
    )
    return SamsungFrameMediaPlayer(hass, entry, coordinator)


async def test_first_failed_poll_keeps_previous_data(hass):
    """One dropped socket keeps the last poll; a second consecutive one fails."""
    entry = MockConfigEntry(domain=DOMAIN, data={"host": "frame.local"})
    entry.add_to_hass(hass)
    entry.mock_state(hass, ConfigEntryState.SETUP_IN_PROGRESS)
    client = MagicMock()
    client.async_get_state = AsyncMock(
        side_effect=[
            {"status": "on", "content_id": "MY_F0012"},
            DeviceUnavailableError("socket dropped"),
            DeviceUnavailableError("socket dropped"),
            {"status": "on", "content_id": "MY_F0012"},
            DeviceUnavailableError("socket dropped"),
        ]
    )
    entry.runtime_data = SamsungFrameRuntimeData(client=client)
    add_entities = MagicMock()

    await async_setup_media_player(hass, entry, add_entities)
    coordinator = entry.runtime_data.coordinator
    # 3.3.0: an answer is marked fresh; kept data is marked stale.
    fresh = {"status": "on", "content_id": "MY_F0012", "fresh": True}
    stale = {**fresh, "fresh": False}
    assert coordinator.data == fresh

    # First consecutive failure: tolerated, previous data kept (stale).
    await coordinator.async_refresh()
    assert coordinator.last_update_success is True
    assert coordinator.data == stale

    # Second consecutive failure: the entity becomes unavailable.
    await coordinator.async_refresh()
    assert coordinator.last_update_success is False

    # A successful poll resets the counter, so the next single failure is
    # tolerated again instead of immediately dropping the entity.
    await coordinator.async_refresh()
    assert coordinator.last_update_success is True
    assert coordinator.data == fresh

    await coordinator.async_refresh()
    assert coordinator.last_update_success is True
    assert coordinator.data == stale


async def test_second_failed_poll_raises_update_failed_without_a_traceback(hass, caplog):
    """Two consecutive failures are a coordinator error, not an unexpected crash."""
    entry = MockConfigEntry(domain=DOMAIN, data={"host": "frame.local"})
    entry.add_to_hass(hass)
    entry.mock_state(hass, ConfigEntryState.SETUP_IN_PROGRESS)
    client = MagicMock()
    client.async_get_state = AsyncMock(
        side_effect=[
            {"status": "on", "content_id": "MY_F0012"},
            DeviceUnavailableError("socket dropped"),
            DeviceUnavailableError("socket dropped"),
            DeviceUnavailableError("socket dropped"),
        ]
    )
    client.async_record_lost_poll = AsyncMock()
    entry.runtime_data = SamsungFrameRuntimeData(client=client)
    caplog.set_level(logging.DEBUG)

    await async_setup_media_player(hass, entry, MagicMock())
    coordinator = entry.runtime_data.coordinator

    await coordinator.async_refresh()
    assert coordinator.last_update_success is True
    assert coordinator.last_exception is None

    caplog.clear()
    await coordinator.async_refresh()
    assert coordinator.last_update_success is False
    assert isinstance(coordinator.last_exception, UpdateFailed)
    assert coordinator.data["content_id"] == "MY_F0012"
    assert "Unexpected error fetching frame_curator_art_mode data" not in caplog.text
    assert "Error fetching frame_curator_art_mode data: socket dropped" in caplog.text

    # While the TV stays unreachable the coordinator logs no repeated errors,
    # and the last poll's data is still available.
    caplog.clear()
    await coordinator.async_refresh()
    assert coordinator.last_update_success is False
    assert isinstance(coordinator.last_exception, UpdateFailed)
    assert coordinator.data["content_id"] == "MY_F0012"
    assert "Error fetching" not in caplog.text
    assert "Unexpected error fetching" not in caplog.text


async def test_state_uses_coordinator_data_when_client_disconnected(hass):
    """A cached poll must not flip the state to off just because the socket closed."""
    entry = MockConfigEntry(domain=DOMAIN, data={"host": "frame.local"})
    entry.add_to_hass(hass)
    client = MagicMock()
    client.is_connected = False
    entity = _media_player(hass, entry, client)
    entity.coordinator.data = {"status": "on"}

    assert entity.state == "on"
    assert entity.extra_state_attributes["connected"] is False

    # A failed poll must read as disconnected even while the socket is up.
    client.is_connected = True
    entity.coordinator.last_update_success = False
    assert entity.extra_state_attributes["connected"] is False
