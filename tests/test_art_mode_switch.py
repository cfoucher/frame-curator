"""2.1.0: the Art Mode switch follows the media player's poll.

2.1.1: with a wake path it stays available while the TV sleeps, and On wakes
the TV, waits for it and turns Art Mode on with retries (art_mode_on).
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from homeassistant.exceptions import HomeAssistantError
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    MockEntityPlatform,
)

from custom_components.frame_curator import art_mode_on, switch
from custom_components.frame_curator.api import (
    TV_ASLEEP_MESSAGE,
    DeviceUnavailableError,
    TvAsleepError,
)
from custom_components.frame_curator.const import DOMAIN
from custom_components.frame_curator.media_player import ensure_art_coordinator
from custom_components.frame_curator.runtime import SamsungFrameRuntimeData


@pytest.fixture
def options():
    return {}


@pytest.fixture
async def art(hass, options):
    client = MagicMock(name="tv")
    client.host = "frame.local"
    client.tv_ready = True
    client.add_connection_listener = MagicMock(return_value=lambda: None)
    client.async_set_artmode = AsyncMock()
    client.async_get_state = AsyncMock(return_value={"status": "off", "content_id": None})
    client.async_tv_awake = AsyncMock(return_value=True)  # 2.1.1: the REST wake gate
    entry = MockConfigEntry(domain=DOMAIN, data={"host": "frame.local"}, options=options, title="Living")
    entry.add_to_hass(hass)
    entry.runtime_data = SamsungFrameRuntimeData(client=client, frame=None)
    entry.runtime_data.kick_tv_connect = MagicMock(name="kick")
    add = MagicMock()
    await switch.async_setup_entry(hass, entry, add)
    entities = [e for call in add.call_args_list for e in call.args[0]]
    found = [e for e in entities if e.unique_id == f"{entry.entry_id}_art_mode"]
    assert len(found) == 1, [e.unique_id for e in entities]
    entity = found[0]
    entity.hass = hass
    entity.platform = MockEntityPlatform(hass)  # resolves the translated name
    entity.entity_id = "switch.living_art_mode"
    coordinator = entry.runtime_data.coordinator
    assert coordinator is ensure_art_coordinator(hass, entry), "one shared coordinator"
    await entity.async_added_to_hass()
    yield entity, client, coordinator
    await coordinator.async_shutdown()


async def test_identity(art):
    entity, _client, _coordinator = art
    assert entity.translation_key == "art_mode"
    assert entity.icon == "mdi:image-frame"


async def test_state_follows_the_coordinator(art):
    entity, _client, coordinator = art
    assert entity.is_on is None, "nothing polled yet"
    coordinator.async_set_updated_data({"status": "on", "content_id": "MY_A"})
    assert entity.is_on is True
    coordinator.async_set_updated_data({"status": "off", "content_id": None})
    assert entity.is_on is False
    coordinator.async_set_updated_data({"status": None, "content_id": None})
    assert entity.is_on is None


async def test_turn_on_and_off_call_set_artmode_optimistically_then_refresh(art):
    entity, client, coordinator = art
    coordinator.async_set_updated_data({"status": "off", "content_id": None})
    with patch.object(coordinator, "async_request_refresh", AsyncMock()) as refresh:
        await entity.async_turn_on()
        # 2.1.1: the switch asks for a verified result.
        client.async_set_artmode.assert_awaited_once_with(True, verify=True)
        assert entity.is_on is True, "optimistic"
        refresh.assert_awaited_once()
        await entity.async_turn_off()
        client.async_set_artmode.assert_awaited_with(False, verify=True)
        assert entity.is_on is False


async def test_the_optimistic_state_holds_until_the_poll_agrees_or_10_s(art):
    entity, _client, coordinator = art
    coordinator.async_set_updated_data({"status": "off", "content_id": None})
    clock = [1000.0]
    with (
        patch.object(switch, "monotonic", lambda: clock[0]),
        patch.object(coordinator, "async_request_refresh", AsyncMock()),
    ):
        await entity.async_turn_on()
        # A poll that still says off (the TV is slow) does not flip it back.
        clock[0] += 3
        coordinator.async_set_updated_data({"status": "off", "content_id": None})
        assert entity.is_on is True
        # The poll agrees: the poll owns the state again.
        coordinator.async_set_updated_data({"status": "on", "content_id": None})
        coordinator.async_set_updated_data({"status": "off", "content_id": None})
        assert entity.is_on is False
        # Never agreeing: after 10 s the poll wins.
        await entity.async_turn_on()
        clock[0] += 11
        coordinator.async_set_updated_data({"status": "off", "content_id": None})
        assert entity.is_on is False


async def test_unavailable_while_the_tv_is_unreachable(art):
    entity, client, coordinator = art
    coordinator.async_set_updated_data({"status": "on", "content_id": None})
    assert entity.available is True
    client.tv_ready = False
    assert entity.available is False
    with pytest.raises(TvAsleepError, match=TV_ASLEEP_MESSAGE):
        await entity.async_turn_on()
    client.async_set_artmode.assert_not_awaited()


WOL = {"use_wol_before_on": True, "mac_address": "aa:bb:cc:dd:ee:ff"}


@pytest.mark.parametrize("options", [WOL, {"use_power_key_on_off": True}])
async def test_a_wake_path_keeps_the_switch_available_while_asleep(art, options):
    entity, client, _coordinator = art
    client.tv_ready = False
    assert entity.available is True


PKG = "custom_components.frame_curator"


@pytest.fixture(autouse=True)
def short_waits():
    """2.1.1: the wake wait (60 s) and the Art Mode retries (45 s); short here."""
    with (
        # Real time: wide enough for a loaded test machine.
        patch.object(art_mode_on, "WAKE_ANSWER_SECONDS", 2),
        patch.object(art_mode_on, "WAKE_POLL_SECONDS", 0.01),
        patch.object(art_mode_on, "ART_ON_RETRY_SECONDS", 0.2),
        patch.object(art_mode_on, "ART_ON_RETRY_INTERVAL", 0.01),
        patch.object(art_mode_on, "HARD_BOUND_GRACE", 0.3),
    ):
        yield


@pytest.mark.parametrize("options", [WOL])
async def test_turn_on_while_asleep_wakes_waits_for_the_handshake_then_applies(hass, art, options):
    entity, client, _coordinator = art
    client.tv_ready = False
    # REST answers on the third probe; the kicked loop then finishes the handshake.
    client.async_tv_awake = AsyncMock(side_effect=[False, False, True])
    kick = entity._entry.runtime_data.kick_tv_connect
    kick.side_effect = lambda: setattr(client, "tv_ready", client.async_tv_awake.await_count >= 3)
    wol = AsyncMock(return_value=True)
    apply = AsyncMock()
    with patch(f"{PKG}.async_send_wake_on_lan", wol), patch(f"{PKG}.async_apply_artmode", apply):
        await entity.async_turn_on()
    wol.assert_awaited_once()
    kick.assert_called()
    apply.assert_awaited_once()
    assert apply.await_args.args[1:] == (WOL, client, True)
    assert apply.await_args.kwargs == {"verify": True, "send_wol": False, "power_key": False}
    assert entity.is_on is True


@pytest.mark.parametrize("options", [WOL])
async def test_turn_on_while_asleep_reports_a_wake_that_was_not_answered(hass, art, options):
    entity, client, _coordinator = art
    client.tv_ready = False
    client.async_tv_awake = AsyncMock(return_value=False)
    wol = AsyncMock(return_value=True)
    apply = AsyncMock()
    with (
        patch(f"{PKG}.async_send_wake_on_lan", wol),
        patch(f"{PKG}.async_apply_artmode", apply),
        pytest.raises(HomeAssistantError, match="Sent Wake-on-LAN; the TV did not answer"),
    ):
        await entity.async_turn_on()
    wol.assert_awaited_once()
    entity._entry.runtime_data.kick_tv_connect.assert_called()
    apply.assert_not_awaited()
    assert entity.is_on is False, "off, not unknown"
    assert entity.available is True


@pytest.mark.parametrize("options", [{"use_power_key_on_off": True}])
async def test_power_key_only_reports_a_tv_that_did_not_answer(art, options):
    entity, client, _coordinator = art
    client.tv_ready = False
    client.async_tv_awake = AsyncMock(return_value=False)
    apply = AsyncMock(side_effect=DeviceUnavailableError("no socket"))
    with (
        patch(f"{PKG}.async_apply_artmode", apply),
        pytest.raises(TvAsleepError, match=TV_ASLEEP_MESSAGE),
    ):
        await entity.async_turn_on()
    apply.assert_awaited_once()  # one attempt: nothing to wait for
    entity._entry.runtime_data.kick_tv_connect.assert_called()


async def _fall_asleep(coordinator, client):
    """The TV answered at start, then stopped answering: two failed polls."""
    client.async_get_state = AsyncMock(return_value={"status": "on", "content_id": None})
    await coordinator.async_refresh()
    assert coordinator.last_update_success is True
    client.async_get_state = AsyncMock(side_effect=OSError("asleep"))
    await coordinator.async_refresh()  # tolerated
    await coordinator.async_refresh()  # raises: the poll failed
    assert coordinator.last_update_success is False


@pytest.mark.parametrize("options", [WOL, {"use_power_key_on_off": True}])
async def test_a_tv_that_falls_asleep_after_start_keeps_the_switch_available(art, options):
    entity, client, coordinator = art
    await _fall_asleep(coordinator, client)
    assert client.tv_ready is True, "the handshake stays done"
    assert entity.available is True
    assert entity.is_on is False, "off (pressable), not the stale poll's on"


@pytest.mark.parametrize("options", [{}])
async def test_without_a_wake_path_a_failed_poll_still_makes_it_unavailable(art, options):
    entity, client, coordinator = art
    await _fall_asleep(coordinator, client)
    assert entity.available is False


@pytest.mark.parametrize("options", [WOL])
async def test_turn_on_after_falling_asleep_wakes_waits_for_an_answer_then_applies(hass, art, options):
    entity, client, coordinator = art
    await _fall_asleep(coordinator, client)
    # REST reports the TV on at the third probe after the magic packet.
    client.async_tv_awake = AsyncMock(side_effect=[False, False, True])
    wol = AsyncMock(return_value=True)
    apply = AsyncMock()
    with (
        patch(f"{PKG}.async_send_wake_on_lan", wol),
        patch(f"{PKG}.async_apply_artmode", apply),
        patch.object(coordinator, "async_request_refresh", AsyncMock()),
    ):
        await entity.async_turn_on()
    wol.assert_awaited_once()
    entity._entry.runtime_data.kick_tv_connect.assert_called()
    assert client.async_tv_awake.await_count == 3
    apply.assert_awaited_once()
    assert apply.await_args.kwargs == {"verify": True, "send_wol": False, "power_key": False}
    assert entity.is_on is True


@pytest.mark.parametrize("options", [WOL])
async def test_turn_on_joins_the_frames_single_sequence(hass, art, options):
    """Review fix: one wake-and-retry sequence per client (runtime)."""
    entity, _client, coordinator = art
    sequence = AsyncMock()
    with (
        patch.object(art_mode_on, "async_turn_art_mode_on", sequence),
        patch.object(coordinator, "async_request_refresh", AsyncMock()),
    ):
        await entity.async_turn_on()
    assert sequence.await_args.kwargs["runtime"] is entity._entry.runtime_data


@pytest.mark.parametrize("options", [WOL])
async def test_an_awake_tv_gets_art_mode_at_once_without_wake_on_lan(hass, art, options):
    entity, client, coordinator = art
    coordinator.async_set_updated_data({"status": "off", "content_id": None})
    wol = AsyncMock(return_value=True)
    with (
        patch(f"{PKG}.async_send_wake_on_lan", wol),
        patch.object(coordinator, "async_request_refresh", AsyncMock()),
    ):
        await entity.async_turn_on()
    wol.assert_not_awaited()
    client.async_set_artmode.assert_awaited_once_with(True, verify=True)
    assert entity.is_on is True


@pytest.mark.parametrize("options", [WOL])
async def test_a_woken_tv_that_never_enters_art_mode_is_reported(hass, art, options):
    entity, client, coordinator = art
    await _fall_asleep(coordinator, client)
    client.async_tv_awake = AsyncMock(side_effect=[False, True])
    client.async_set_artmode.side_effect = HomeAssistantError("Art Mode is still off on frame.local")
    with (
        patch(f"{PKG}.async_send_wake_on_lan", AsyncMock(return_value=True)),
        pytest.raises(HomeAssistantError, match="Woke the TV but it did not enter Art Mode"),
    ):
        await entity.async_turn_on()
    assert client.async_set_artmode.await_count >= 2, "retried"
    assert entity.is_on is False


@pytest.mark.parametrize("options", [{}])
async def test_an_awake_tv_that_does_not_switch_is_reported(hass, art, options):
    entity, client, coordinator = art
    coordinator.async_set_updated_data({"status": "off", "content_id": None})
    client.async_set_artmode.side_effect = HomeAssistantError("Art Mode is still off on frame.local")
    with pytest.raises(HomeAssistantError, match="did not enter Art Mode.*Art Mode is still off"):
        await entity.async_turn_on()
    assert entity.is_on is False


@pytest.mark.parametrize("options", [WOL])
async def test_turn_off_while_asleep_is_still_the_asleep_error(art, options):
    entity, client, _coordinator = art
    client.tv_ready = False
    with pytest.raises(TvAsleepError):
        await entity.async_turn_off()
    client.async_set_artmode.assert_not_awaited()


@pytest.mark.parametrize(
    ("error", "message"),
    [
        (DeviceUnavailableError("no answer"), TV_ASLEEP_MESSAGE),
        (TimeoutError(), TV_ASLEEP_MESSAGE),
        (RuntimeError("boom"), "Could not turn Art Mode on: boom"),
    ],
)
async def test_errors_raise_a_clear_message(art, error, message):
    entity, client, coordinator = art
    coordinator.async_set_updated_data({"status": "off", "content_id": None})
    client.async_set_artmode.side_effect = error
    with pytest.raises(HomeAssistantError, match=message):
        await entity.async_turn_on()
    assert entity.is_on is False, "no optimistic state after a failure"
