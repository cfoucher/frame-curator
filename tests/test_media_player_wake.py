"""2.1.5: media_player.turn_on wakes the TV like the Art Mode switch.

2.1.4's media player called client.async_set_artmode(True) directly: no
Wake-on-LAN, no power key, no retries, no error. It now runs the switch's
2.1.1 sequence (art_mode_on: wake, wait, verified retries), one per frame
shared with the switch and set_artmode, and, with a wake path, stays
available while the TV sleeps, showing off.
"""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from homeassistant.exceptions import HomeAssistantError

from custom_components.frame_curator import art_mode_on, media_player, switch
from custom_components.frame_curator.api import TV_ASLEEP_MESSAGE, TvAsleepError
from custom_components.frame_curator.const import DOMAIN
from custom_components.frame_curator.runtime import SamsungFrameRuntimeData
from tests.ha_helpers import MockConfigEntry, MockEntityPlatform

PKG = "custom_components.frame_curator"
WOL = {"use_wol_before_on": True, "mac_address": "aa:bb:cc:dd:ee:ff"}


@pytest.fixture(autouse=True)
def short_waits():
    with (
        patch.object(art_mode_on, "WAKE_ANSWER_SECONDS", 2),
        patch.object(art_mode_on, "WAKE_POLL_SECONDS", 0.01),
        patch.object(art_mode_on, "ART_ON_RETRY_SECONDS", 0.2),
        patch.object(art_mode_on, "ART_ON_RETRY_INTERVAL", 0.01),
        patch.object(art_mode_on, "HARD_BOUND_GRACE", 0.3),
    ):
        yield


@pytest.fixture
def options():
    return WOL


@pytest.fixture
async def frame(hass, options):
    client = MagicMock(name="tv")
    client.host = "frame.local"
    client.tv_ready = True
    client.is_connected = True
    client.add_connection_listener = MagicMock(return_value=lambda: None)
    client.async_set_artmode = AsyncMock()
    client.async_get_state = AsyncMock(return_value={"status": "off", "content_id": None})
    client.async_tv_awake = AsyncMock(return_value=True)
    client.async_poll_before_connect = AsyncMock()
    client.async_record_lost_poll = AsyncMock()
    entry = MockConfigEntry(domain=DOMAIN, data={"host": "frame.local"}, options=options, title="Living")
    entry.add_to_hass(hass)
    entry.runtime_data = SamsungFrameRuntimeData(client=client, frame=None)
    entry.runtime_data.kick_tv_connect = MagicMock(name="kick")
    added = []
    # Set up as asleep (no first refresh outside entry setup), then wake.
    client.tv_ready = False
    await media_player.async_setup_entry(hass, entry, lambda entities: added.extend(entities))
    client.tv_ready = True
    player = added[0]
    player.entity_id = "media_player.living"
    await player.async_added_to_hass()
    switch_added = MagicMock()
    await switch.async_setup_entry(hass, entry, switch_added)
    art = next(e for c in switch_added.call_args_list for e in c.args[0] if e.unique_id.endswith("_art_mode"))
    art.hass = hass
    art.platform = MockEntityPlatform(hass)  # resolves the translated name
    art.entity_id = "switch.living_art_mode"
    await art.async_added_to_hass()
    coordinator = entry.runtime_data.coordinator
    yield player, art, client, coordinator
    await coordinator.async_shutdown()


async def _fall_asleep(coordinator, client):
    client.async_get_state = AsyncMock(return_value={"status": "on", "content_id": None})
    await coordinator.async_refresh()
    client.async_get_state = AsyncMock(side_effect=OSError("asleep"))
    client.is_connected = False
    await coordinator.async_refresh()
    await coordinator.async_refresh()
    assert coordinator.last_update_success is False


async def test_turn_on_while_asleep_sends_wake_on_lan_and_reaches_art_mode(hass, frame):
    player, _art, client, coordinator = frame
    await _fall_asleep(coordinator, client)
    client.async_tv_awake = AsyncMock(side_effect=[False, False, True])
    wol = AsyncMock(return_value=True)
    with patch(f"{PKG}.async_send_wake_on_lan", wol), patch.object(coordinator, "async_request_refresh", AsyncMock()):
        await player.async_turn_on()
    wol.assert_awaited_once()
    client.async_set_artmode.assert_awaited_once_with(True, verify=True)


async def test_turn_on_while_awake_sends_no_wake_on_lan(hass, frame):
    player, _art, client, coordinator = frame
    coordinator.async_set_updated_data({"status": "off", "content_id": None})
    wol = AsyncMock(return_value=True)
    with patch(f"{PKG}.async_send_wake_on_lan", wol), patch.object(coordinator, "async_request_refresh", AsyncMock()):
        await player.async_turn_on()
    wol.assert_not_awaited()
    client.async_set_artmode.assert_awaited_once_with(True, verify=True)


async def test_turn_on_reports_a_wake_that_was_not_answered(hass, frame):
    player, _art, client, coordinator = frame
    await _fall_asleep(coordinator, client)
    client.async_tv_awake = AsyncMock(return_value=False)
    with (
        patch(f"{PKG}.async_send_wake_on_lan", AsyncMock(return_value=True)),
        patch.object(art_mode_on, "WAKE_ANSWER_SECONDS", 0.1),
        pytest.raises(HomeAssistantError, match="Sent Wake-on-LAN; the TV did not answer"),
    ):
        await player.async_turn_on()
    client.async_set_artmode.assert_not_awaited()


async def test_the_switch_and_the_media_player_share_one_sequence(hass, frame):
    player, art, client, coordinator = frame
    await _fall_asleep(coordinator, client)
    gate = asyncio.Event()
    client.async_tv_awake = AsyncMock(side_effect=[False, True, True, True])
    wol_calls = []

    async def _wol(_hass, _opts, _client):
        wol_calls.append(1)
        await gate.wait()  # hold the first sequence in its wake step
        return True

    with patch(f"{PKG}.async_send_wake_on_lan", _wol), patch.object(coordinator, "async_request_refresh", AsyncMock()):
        first = asyncio.create_task(art.async_turn_on())
        await asyncio.sleep(0.05)
        second = asyncio.create_task(player.async_turn_on())
        await asyncio.sleep(0.05)
        # The media player joined the running sequence: no Art call of its own yet.
        assert client.async_set_artmode.await_count == 0
        assert not second.done()
        gate.set()
        await asyncio.gather(first, second)
    assert len(wol_calls) == 1, "one wake for both"
    # The sequence's verified set plus the joiner's one quick verified apply.
    assert client.async_set_artmode.await_count == 2


@pytest.mark.parametrize("options", [WOL, {"use_power_key_on_off": True}])
async def test_a_wake_path_keeps_the_media_player_available_and_off_while_asleep(hass, frame, options):
    player, _art, client, coordinator = frame
    await _fall_asleep(coordinator, client)
    assert player.available is True
    assert player.state == "off"
    assert player.extra_state_attributes["connected"] is False
    assert player.extra_state_attributes["tv_reachable"] is False
    # Asleep since startup (no handshake) too.
    client.tv_ready = False
    assert player.available is True
    assert player.state == "off"
    assert player.extra_state_attributes["connected"] is False


@pytest.mark.parametrize("options", [{}])
async def test_without_a_wake_path_the_media_player_is_unavailable_while_asleep(hass, frame, options):
    player, _art, client, coordinator = frame
    await _fall_asleep(coordinator, client)
    assert player.available is False
    client.tv_ready = False
    assert player.available is False
    with pytest.raises(TvAsleepError, match=TV_ASLEEP_MESSAGE):
        await player.async_turn_on()


async def test_connected_is_false_while_asleep_since_startup(hass, frame):
    player, _art, client, coordinator = frame
    client.tv_ready = False
    client.is_connected = True  # a stale flag from an earlier session
    await coordinator.async_refresh()  # the poll answers {"status": None} while asleep
    assert coordinator.last_update_success is True
    assert player.extra_state_attributes["connected"] is False
    assert player.extra_state_attributes["tv_reachable"] is False
    client.tv_ready = True
    client.async_get_state = AsyncMock(return_value={"status": "on", "content_id": "MY_A"})
    await coordinator.async_refresh()
    assert player.extra_state_attributes["connected"] is True
    assert player.extra_state_attributes["tv_reachable"] is True
    assert player.state == "on"


async def test_turn_off_matches_the_switch(hass, frame):
    player, _art, client, coordinator = frame
    coordinator.async_set_updated_data({"status": "on", "content_id": None})
    with patch.object(coordinator, "async_request_refresh", AsyncMock()):
        await player.async_turn_off()
    client.async_set_artmode.assert_awaited_once_with(False, verify=True)
    client.tv_ready = False
    with pytest.raises(TvAsleepError):
        await player.async_turn_off()
