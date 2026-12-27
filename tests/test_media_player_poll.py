"""Poll-tolerance behavior for the Frame media player coordinator."""

import asyncio
import logging
import time
from datetime import timedelta
from unittest.mock import AsyncMock, MagicMock

import pytest
from homeassistant.components.homeassistant.services import async_setup_services
from homeassistant.config_entries import ConfigEntryState
from homeassistant.helpers.entity_component import EntityComponent
from homeassistant.helpers.update_coordinator import UpdateFailed
from samsungtvws.async_rest import SamsungTVAsyncRest
from samsungtvws.exceptions import ResponseError

from custom_components.frame_curator.api import DeviceUnavailableError, SamsungFrameClient
from custom_components.frame_curator.compat import create_entry_coordinator
from custom_components.frame_curator.const import DOMAIN
from custom_components.frame_curator.media_player import (
    SamsungFrameMediaPlayer,
    ensure_art_coordinator,
)
from custom_components.frame_curator.media_player import (
    async_setup_entry as async_setup_media_player,
)
from custom_components.frame_curator.runtime import (
    SamsungFrameRuntimeData,
)
from tests.ha_helpers import MockConfigEntry


@pytest.fixture
async def poll_with_rest(hass, monkeypatch):
    """Exercise the coordinator and health with a controllable TV transport."""
    entry = MockConfigEntry(domain=DOMAIN, data={"host": "frame.local"})
    entry.add_to_hass(hass)
    client = SamsungFrameClient(hass, "frame.local")
    client._tv_ready = True
    entry.runtime_data = SamsungFrameRuntimeData(client=client)
    coordinator = ensure_art_coordinator(hass, entry)
    rest_started = asyncio.Event()
    rest_release = asyncio.Event()
    rest_calls = []
    rest = AsyncMock(return_value={"device": {"PowerState": "on"}})
    art = AsyncMock(side_effect=TimeoutError("Art did not answer"))
    art_budgets = []

    async def rest_request(*_args):
        rest_calls.append(asyncio.current_task())
        rest_started.set()
        await rest_release.wait()
        return await rest()

    async def run_tv_io(fn, timeout, **_kwargs):
        if fn.__name__ == "_read":
            art_budgets.append(timeout)
            return await art()
        # On the unpatched branch the same REST request runs in a thread.
        info = await rest_request()
        power = info["device"]["PowerState"]
        return power == "on", power == "on"

    monkeypatch.setattr(client, "_async_run_blocking_contained", run_tv_io)
    monkeypatch.setattr(SamsungTVAsyncRest, "rest_device_info", rest_request)
    yield entry, client, coordinator, art, art_budgets, rest, rest_started, rest_release, rest_calls
    rest_release.set()
    await asyncio.gather(*rest_calls, return_exceptions=True)


@pytest.mark.parametrize("rest_mode", ["silent", "slow"])
async def test_second_lost_update_entity_finishes_and_marks_the_player_off(hass, monkeypatch, rest_mode):
    """A 1.5-read deadline must not cancel the refresh or leave stale Art Mode."""
    async_setup_services(hass)
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={"host": "frame.local"},
        options={"use_wol_before_on": True, "mac_address": "aa:bb:cc:dd:ee:ff"},
    )
    entry.add_to_hass(hass)
    client = SamsungFrameClient(hass, "frame.local")
    client._tv_ready = True
    tv = MagicMock()
    art = tv.art.return_value
    art.get_artmode.return_value = "on"
    art.get_current.return_value = {"content_id": "MY_A"}
    monkeypatch.setattr(client, "_make_tv", lambda **_: tv)
    entry.runtime_data = SamsungFrameRuntimeData(client=client)
    coordinator = ensure_art_coordinator(hass, entry)
    await coordinator.async_refresh()
    player = SamsungFrameMediaPlayer(hass, entry, coordinator)
    player.entity_id = "media_player.test_frame"
    player._attr_device_info = None  # This test registers the entity, not its device.
    component = EntityComponent(logging.getLogger(__name__), "media_player", hass)
    await component.async_add_entities([player])

    rest_started = asyncio.Event()
    rest_release = asyncio.Event()

    async def rest_request(_tv):
        rest_started.set()
        await rest_release.wait()
        if rest_mode == "silent":
            raise TimeoutError
        return {"device": {"PowerState": "off"}}

    monkeypatch.setattr(SamsungTVAsyncRest, "rest_device_info", rest_request)
    art.get_artmode.side_effect = art.get_current.side_effect = ConnectionRefusedError("first lost poll")
    await coordinator.async_refresh()
    assert hass.states.get(player.entity_id).state == "on"

    read_seconds = 1  # Scale the TV's 10 s per call to one second.

    def silent_art():
        time.sleep(read_seconds)
        raise TimeoutError("Art request timed out")

    art.get_artmode.side_effect = art.get_current.side_effect = silent_art
    try:
        async with asyncio.timeout(1.5 * read_seconds):
            await hass.services.async_call(
                "homeassistant", "update_entity", {"entity_id": player.entity_id}, blocking=True
            )
        state = hass.states.get(player.entity_id)
        assert state.state == "off"
        assert state.attributes["tv_reachable"] is False
        await asyncio.wait_for(rest_started.wait(), timeout=1)
        assert not rest_release.is_set()
    finally:
        rest_release.set()
        await client.async_reset_connection(close=True)
        await player.async_remove()
        await coordinator.async_shutdown()


@pytest.mark.parametrize("ready", [True, False], ids=["art-read", "before-connect"])
@pytest.mark.parametrize("response", ["silent", "slow", "refused"])
async def test_rest_adds_no_wait_to_first_or_later_failed_polls(poll_with_rest, ready, response):
    _, client, coordinator, _, art_budgets, rest, rest_started, rest_release, rest_calls = poll_with_rest
    client._tv_ready = ready
    client._art_handshake_failed = not ready
    if response == "refused":
        rest.side_effect = ConnectionRefusedError
        rest_release.set()
    elif response == "silent":
        rest.side_effect = TimeoutError
    else:
        rest.return_value = {"device": {"PowerState": "off"}}

    # Simulate expiry of the full Art budget without a real 10-second sleep.
    # Keep REST open until AFTER the poll returns: it must add no wait at all.
    polls = []
    try:
        for attempt in range(3):
            poll = asyncio.create_task(coordinator.async_refresh())
            polls.append(poll)
            done, _ = await asyncio.wait({poll}, timeout=0.25)
            assert poll in done, "REST held the refresh open after the Art read ended"
            await poll
            assert coordinator.last_update_success is not ready
            if ready and attempt == 0:
                assert not rest_calls
        assert art_budgets == ([10, 10, 10] if ready else [])
        await asyncio.wait_for(rest_started.wait(), timeout=1)
        if response != "refused":
            assert len(rest_calls) == 1, "One REST question must cover repeated polls while it is open"
            assert not rest_calls[0].done()
    finally:
        rest_release.set()
        await asyncio.gather(*polls, *rest_calls, return_exceptions=True)

    assert not client.health.awake
    assert not client.health.causes


async def test_good_art_poll_discards_late_rest_power_and_failure(poll_with_rest):
    _, client, coordinator, art, _, _, rest_started, rest_release, rest_calls = poll_with_rest
    outcomes = []
    client.health.on_outcome = lambda *outcome: outcomes.append(outcome)
    await coordinator.async_refresh()
    failed = asyncio.create_task(coordinator.async_refresh())
    try:
        await asyncio.wait_for(rest_started.wait(), timeout=1)
        art.side_effect = None
        art.return_value = {"status": "off", "content_id": None}
        # Call the update directly to exercise late evidence even on the old
        # code, whose awaited REST request still holds the refresh lock.
        assert (await coordinator.update_method())["status"] == "off"
    finally:
        rest_release.set()
        await asyncio.gather(failed, *rest_calls, return_exceptions=True)

    assert not client.health.awake
    assert outcomes == [("art_connection", True, False)]


async def test_even_a_late_on_answer_cannot_overwrite_art_error_reply(poll_with_rest, monkeypatch):
    _, client, coordinator, art, _, _, _, _, _ = poll_with_rest
    requested = asyncio.Event()
    release = asyncio.Event()
    probe_tasks = []
    outcomes = []
    client.health.on_outcome = lambda *outcome: outcomes.append(outcome)

    async def rest_request(_tv):
        probe_tasks.append(asyncio.current_task())
        requested.set()
        try:
            await release.wait()
        except asyncio.CancelledError:
            await release.wait()
        return {"device": {"PowerState": "on"}}

    monkeypatch.setattr(SamsungTVAsyncRest, "rest_device_info", rest_request)
    await coordinator.async_refresh()
    await coordinator.async_refresh()
    try:
        await asyncio.wait_for(requested.wait(), timeout=1)
        reply = DeviceUnavailableError("Art replied, but sent no data")
        reply.tv_replied = True
        reply.__cause__ = ResponseError("Art error reply")
        art.side_effect = reply
        await coordinator.async_refresh()
    finally:
        release.set()
        await asyncio.gather(*probe_tasks, return_exceptions=True)

    assert not client.health.awake
    assert outcomes == [("art_connection", True, False)]


async def test_awake_probe_counts_lost_art_and_allows_next_probe(poll_with_rest):
    _, client, coordinator, _, _, _, rest_started, rest_release, rest_calls = poll_with_rest
    outcomes = []
    client.health.on_outcome = lambda *outcome: outcomes.append(outcome)
    await coordinator.async_refresh()
    failed = asyncio.create_task(coordinator.async_refresh())
    try:
        await asyncio.wait_for(rest_started.wait(), timeout=1)
        assert failed.done(), "The poll must finish before the awake evidence arrives"
        assert not outcomes
    finally:
        rest_release.set()
        await asyncio.gather(failed, *rest_calls, return_exceptions=True)

    assert client.health.awake
    assert outcomes == [("art_connection", False, False)]
    rest_started.clear()
    await coordinator.async_refresh()
    await asyncio.wait_for(rest_started.wait(), timeout=1)
    await rest_calls[-1]
    assert len(outcomes) == 2


@pytest.mark.parametrize("action", ["unload", "reload", "remove"])
async def test_entry_teardown_cancels_and_awaits_pending_poll_probe(hass, monkeypatch, poll_with_rest, action):
    entry, client, coordinator, _, _, _, rest_started, rest_release, rest_calls = poll_with_rest
    entry.mock_state(hass, ConfigEntryState.LOADED)
    monkeypatch.setattr(hass.config_entries, "async_unload_platforms", AsyncMock(return_value=True))

    async def setup_replacement(*_args, **_kwargs):
        entry.runtime_data = SamsungFrameRuntimeData(client=SamsungFrameClient(hass, client.host))
        entry.mock_state(hass, ConfigEntryState.LOADED)
        return True

    if action == "reload":
        hass.config.components.add(DOMAIN)
        monkeypatch.setattr(hass.config_entries, "async_setup", setup_replacement)

    await coordinator.async_refresh()
    failed = asyncio.create_task(coordinator.async_refresh())
    try:
        await asyncio.wait_for(rest_started.wait(), timeout=1)
        result = await asyncio.wait_for(getattr(hass.config_entries, f"async_{action}")(entry.entry_id), timeout=1)
        assert result == ({"require_restart": False} if action == "remove" else True)
        assert rest_calls[0].cancelled(), "Teardown returned before the pending REST question was cancelled"
        # Invoke the old callback after HA shuts its coordinator down.
        with pytest.raises(UpdateFailed):
            await coordinator.update_method()
        await asyncio.sleep(0)
        assert len(rest_calls) == 1, "An old coordinator must not start another probe after teardown"
        assert not client.health.awake
    finally:
        rest_release.set()
        await asyncio.gather(failed, *rest_calls, return_exceptions=True)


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
