"""Security behavior for artwork selected through the Media panel."""

import logging
from unittest.mock import AsyncMock, MagicMock, call, patch
from urllib.parse import quote

import pytest
from homeassistant.exceptions import HomeAssistantError
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.samsung_frame_art_director.compat import create_entry_coordinator
from custom_components.samsung_frame_art_director.const import DOMAIN
from custom_components.samsung_frame_art_director.media_player import (
    SamsungFrameMediaPlayer,
)
from custom_components.samsung_frame_art_director.runtime import (
    SamsungFrameRuntimeData,
)


def _media_player(hass, entry, client, frame=None):
    coordinator = create_entry_coordinator(
        hass,
        logging.getLogger(__name__),
        entry,
        name="test-frame",
    )
    entry.runtime_data = SamsungFrameRuntimeData(
        client=client,
        frame=frame,
        coordinator=coordinator,
    )
    return SamsungFrameMediaPlayer(hass, entry, coordinator)


async def test_media_player_rejects_a_path_bearing_media_identifier(hass, tmp_path):
    """A crafted Media Source URI never reaches the frame or the file system."""
    outside = tmp_path / "secret.png"
    outside.write_bytes(b"secret")
    client = MagicMock()
    client.async_upload_image = AsyncMock()
    frame = MagicMock()
    frame.show_now = AsyncMock(return_value=True)
    entry = MockConfigEntry(domain=DOMAIN, data={"host": "frame.local"})
    entry.add_to_hass(hass)
    entity = _media_player(hass, entry, client, frame)
    media_id = f"media-source://{DOMAIN}/{quote(str(outside), safe='')}"

    with pytest.raises(HomeAssistantError, match="library item"):
        await entity.async_play_media("image", media_id)

    frame.show_now.assert_not_awaited()
    client.async_upload_image.assert_not_awaited()


async def test_media_player_without_frame_runtime_raises(hass):
    entry = MockConfigEntry(domain=DOMAIN, data={"host": "frame.local"})
    entry.add_to_hass(hass)
    entity = _media_player(hass, entry, MagicMock())

    with pytest.raises(HomeAssistantError):
        await entity.async_play_media("image", f"media-source://{DOMAIN}/a.jpg")


async def test_media_player_power_keeps_existing_art_mode_semantics(hass):
    """Entity power remains Art Mode and never routes through IP Control."""
    client = MagicMock()
    client.tv_ready = True
    client.async_set_artmode = AsyncMock()
    client.async_tv_awake = AsyncMock(return_value=True)
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            "host": "frame.local",
            "ip_control_token": "IP-TOKEN",
            "ip_control_port": 1516,
        },
    )
    entry.add_to_hass(hass)
    entity = _media_player(hass, entry, client)

    # The poll refreshes after a change (2.1.5, as the switch); this test's
    # coordinator has no update method.
    with patch.object(entity.coordinator, "async_request_refresh", AsyncMock()):
        await entity.async_turn_on()
        await entity.async_turn_off()

    # 2.1.5: the Art Mode switch's verified path (wake, retries, errors).
    assert client.async_set_artmode.await_args_list == [call(True, verify=True), call(False, verify=True)]
