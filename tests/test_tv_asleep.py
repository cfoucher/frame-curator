"""2.1.0: the frame entry sets up and works while the TV is asleep or off."""

from __future__ import annotations

import asyncio
import random
import sqlite3
from contextlib import closing, nullcontext
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from homeassistant.exceptions import ConfigEntryAuthFailed, HomeAssistantError

import custom_components.frame_curator as api_init
from custom_components.frame_curator import (
    button,
    frame_store,
    image,
    media_player,
    number,
    select,
    sensor,
    switch,
    text,
)
from custom_components.frame_curator.api import (
    TV_ASLEEP_MESSAGE,
    AuthenticationRejectedError,
    DeviceUnavailableError,
    SamsungFrameClient,
    TvAsleepError,
)
from custom_components.frame_curator.cache import FrameCache
from custom_components.frame_curator.const import DOMAIN
from custom_components.frame_curator.frame_runtime import (
    TICK_GATED,
    FrameRuntime,
)
from custom_components.frame_curator.library_runtime import LibraryRuntime
from custom_components.frame_curator.playlist import Playlist
from custom_components.frame_curator.replica import ensure_replica_schema
from custom_components.frame_curator.runtime import SamsungFrameRuntimeData
from tests.ha_helpers import MockConfigEntry, MockEntityPlatform


def test_asleep_message_is_the_card_text():
    assert TV_ASLEEP_MESSAGE == "The TV is asleep or off the network"
    assert issubclass(TvAsleepError, HomeAssistantError)
    assert str(TvAsleepError()) == TV_ASLEEP_MESSAGE


# -- the client --------------------------------------------------------------


async def test_client_is_not_ready_until_the_handshake_and_then_notifies(hass, monkeypatch):
    client = SamsungFrameClient(hass, "frame.local", token="SAVED", port=8002)
    assert client.tv_ready is False
    calls = []
    remove = client.add_connection_listener(lambda: calls.append("up"))

    async def _awake(self, port):
        return None

    async def _run(func, timeout):
        return {"device": {"duid": "uuid:frame"}}

    monkeypatch.setattr(SamsungFrameClient, "_async_wait_for_awake_tv", _awake)
    monkeypatch.setattr(client, "_async_run_blocking_contained", _run)
    await client.async_connect_and_pair()
    assert client.tv_ready is True
    assert calls == ["up"]

    # A listener that raises never breaks the handshake or the others.
    client.add_connection_listener(MagicMock(side_effect=RuntimeError("boom")))
    remove()
    await client.async_connect_and_pair()
    assert calls == ["up"], "a removed listener is not called again"


# -- setup ------------------------------------------------------------------


def _client(**connect):
    client = MagicMock()
    client.host = "frame.local"
    client.token = "SAVED"
    client.tv_ready = False
    client.async_initialize_database = AsyncMock()
    client.async_connect_and_pair = AsyncMock(**connect)
    client.async_disconnect = AsyncMock()
    client.async_reset_connection = AsyncMock()
    client.async_get_artmode_status = AsyncMock(return_value="on")
    return client


def _setup_patches(hass, tmp_path, client):
    return (
        patch.object(hass.config, "path", side_effect=lambda *parts: str(tmp_path.joinpath(*parts))),
        patch("custom_components.frame_curator.api.SamsungFrameClient", return_value=client),
        patch.object(hass.config_entries, "async_forward_entry_setups", AsyncMock()),
        # 3.3.0: was the slideshow timer patch; the timer is gone.
        nullcontext(),
        patch.object(api_init, "TV_PROBE_SECONDS", 0.05),
        patch.object(api_init, "TV_RECONNECT_DELAYS", (0.01,)),
    )


async def _until(predicate, limit=2.0):
    loop = asyncio.get_running_loop()
    deadline = loop.time() + limit
    while not predicate():
        assert loop.time() < deadline, "timed out"
        await asyncio.sleep(0.01)


async def test_setup_succeeds_while_the_tv_is_unreachable_and_unload_stops_retrying(hass, tmp_path):
    entry = MockConfigEntry(domain=DOMAIN, data={"host": "frame.local", "token": "SAVED"})
    entry.add_to_hass(hass)
    client = _client(side_effect=DeviceUnavailableError("did not finish waking"))
    p = _setup_patches(hass, tmp_path, client)
    with p[0], p[1], p[2], p[3], p[4], p[5]:
        assert await api_init.async_setup_entry(hass, entry)
        assert entry.runtime_data.frame is not None
        # The background loop keeps knocking with back-off.
        await _until(lambda: client.async_connect_and_pair.await_count >= 3)
        with patch.object(hass.config_entries, "async_unload_platforms", AsyncMock(return_value=True)):
            assert await api_init.async_unload_entry(hass, entry)
        count = client.async_connect_and_pair.await_count
        await asyncio.sleep(0.1)
        assert client.async_connect_and_pair.await_count == count, "unload stops the loop"


async def test_a_later_answer_connects_persists_the_token_and_fills(hass, tmp_path):
    entry = MockConfigEntry(domain=DOMAIN, data={"host": "frame.local", "token": "SAVED"})
    entry.add_to_hass(hass)
    client = _client()
    attempts = 0
    # The answer must come after the setup probe; gate it on setup returning,
    # not on the probe and back-off timers racing on a loaded loop.
    probe_over = asyncio.Event()

    async def _connect():
        nonlocal attempts
        attempts += 1
        if attempts < 3:
            raise DeviceUnavailableError("asleep")
        await probe_over.wait()
        client.tv_ready = True
        client.token = "FRESH"

    client.async_connect_and_pair.side_effect = _connect
    p = _setup_patches(hass, tmp_path, client)
    with (
        p[0], p[1], p[2], p[3], p[4], p[5],
        # The answer comes after the probe, once the runtime is up.
        patch.object(api_init, "TV_RECONNECT_DELAYS", (0.1,)),
        patch.object(FrameRuntime, "request_fill") as fill,
    ):
        assert await api_init.async_setup_entry(hass, entry)
        assert not fill.called and not client.tv_ready, "still asleep when setup returns"
        probe_over.set()
        await _until(lambda: fill.called)
        await asyncio.sleep(0.05)
        assert attempts == 3, "no more attempts once connected"
        assert entry.data["token"] == "FRESH"
        with patch.object(hass.config_entries, "async_unload_platforms", AsyncMock(return_value=True)):
            assert await api_init.async_unload_entry(hass, entry)


async def test_a_later_invalid_token_starts_reauth(hass, tmp_path):
    entry = MockConfigEntry(domain=DOMAIN, data={"host": "frame.local", "token": "SAVED"})
    entry.add_to_hass(hass)
    # The rejection must come after the setup probe (inside it, setup raises
    # ConfigEntryAuthFailed by design): gate it on setup returning.
    probe_over = asyncio.Event()
    attempts: list[int] = []

    async def _asleep_then_rejected():
        attempts.append(1)
        if len(attempts) == 1:
            raise DeviceUnavailableError("asleep")
        await probe_over.wait()
        raise AuthenticationRejectedError("rejected")

    client = _client(side_effect=_asleep_then_rejected)
    p = _setup_patches(hass, tmp_path, client)
    with (
        p[0], p[1], p[2], p[3], p[4], p[5],
        patch.object(api_init, "TV_RECONNECT_DELAYS", (0.1,)),
        patch.object(MockConfigEntry, "async_start_reauth") as reauth,
    ):
        assert await api_init.async_setup_entry(hass, entry)
        probe_over.set()
        await _until(lambda: reauth.called)
        await asyncio.sleep(0.15)
        assert client.async_connect_and_pair.await_count == 2, "reauth ends the loop"
        with patch.object(hass.config_entries, "async_unload_platforms", AsyncMock(return_value=True)):
            assert await api_init.async_unload_entry(hass, entry)


async def test_an_invalid_token_during_the_probe_still_fails_setup_for_reauth(hass, tmp_path):
    entry = MockConfigEntry(domain=DOMAIN, data={"host": "frame.local", "token": "SAVED"})
    entry.add_to_hass(hass)
    client = _client(side_effect=AuthenticationRejectedError("rejected"))
    p = _setup_patches(hass, tmp_path, client)
    with p[0], p[1], p[2], p[3], p[4], p[5], pytest.raises(ConfigEntryAuthFailed):
        await api_init.async_setup_entry(hass, entry)
    assert getattr(entry, "runtime_data", None) is None


# -- 2.1.0 review: faster reconnect, kicks, a missed fill ----------------------


def test_reconnect_backoff_is_capped_near_a_minute():
    assert max(api_init.TV_RECONNECT_DELAYS) <= 120
    assert max(api_init.TV_RECONNECT_DELAYS) >= 60


async def test_short_retries_never_open_a_websocket_on_an_asleep_tv(hass, monkeypatch):
    """The REST wake gate runs before any socket, so frequent retries cannot
    put the 'Allow this device?' dialog on a TV that is asleep."""
    from custom_components.frame_curator import api

    monkeypatch.setattr(api, "WAKE_WAIT_SECONDS", 0.05)
    monkeypatch.setattr(api, "WAKE_POLL_SECONDS", 0.01)
    client = SamsungFrameClient(hass, "frame.local", token="SAVED", port=8002)
    monkeypatch.setattr(client, "_async_rest_ready", AsyncMock(return_value=False))
    make_tv = MagicMock(side_effect=AssertionError("a websocket was opened"))
    monkeypatch.setattr(client, "_make_tv", make_tv)
    for _ in range(5):
        with pytest.raises(DeviceUnavailableError, match="did not finish waking"):
            await client.async_connect_and_pair()
    make_tv.assert_not_called()
    assert client.tv_ready is False


async def test_kick_retries_at_once_and_stops_after_unload(hass, tmp_path):
    entry = MockConfigEntry(domain=DOMAIN, data={"host": "frame.local", "token": "SAVED"})
    entry.add_to_hass(hass)
    client = _client(side_effect=DeviceUnavailableError("asleep"))
    p = _setup_patches(hass, tmp_path, client)
    with p[0], p[1], p[2], p[3], p[4], patch.object(api_init, "TV_RECONNECT_DELAYS", (30,)):
        assert await api_init.async_setup_entry(hass, entry)
        await asyncio.sleep(0.05)
        count = client.async_connect_and_pair.await_count
        entry.runtime_data.kick_tv_connect()
        await _until(lambda: client.async_connect_and_pair.await_count == count + 1)
        # Awake: a kick does nothing.
        client.tv_ready = True
        entry.runtime_data.kick_tv_connect()
        await asyncio.sleep(0.05)
        assert client.async_connect_and_pair.await_count == count + 1
        client.tv_ready = False
        kick = entry.runtime_data.kick_tv_connect
        with patch.object(hass.config_entries, "async_unload_platforms", AsyncMock(return_value=True)):
            assert await api_init.async_unload_entry(hass, entry)
        kick()  # after unload: nothing restarts
    await asyncio.sleep(0.05)
    assert client.async_connect_and_pair.await_count == count + 1


async def test_kick_restarts_a_finished_loop_but_not_after_a_rejection(hass, tmp_path):
    entry = MockConfigEntry(domain=DOMAIN, data={"host": "frame.local", "token": "SAVED"})
    entry.add_to_hass(hass)
    client = _client(side_effect=[DeviceUnavailableError("asleep"), None, DeviceUnavailableError("asleep again")])
    p = _setup_patches(hass, tmp_path, client)
    with p[0], p[1], p[2], p[3], p[4], p[5]:
        assert await api_init.async_setup_entry(hass, entry)
        await _until(lambda: client.async_connect_and_pair.await_count == 2)
        await asyncio.sleep(0.02)  # the loop ended: connected
        client.tv_ready = False  # the client lost the TV again (reset)
        entry.runtime_data.kick_tv_connect()
        await _until(lambda: client.async_connect_and_pair.await_count >= 3)
        with patch.object(hass.config_entries, "async_unload_platforms", AsyncMock(return_value=True)):
            assert await api_init.async_unload_entry(hass, entry)

    entry2 = MockConfigEntry(domain=DOMAIN, data={"host": "frame.local", "token": "SAVED"})
    entry2.add_to_hass(hass)
    # The rejection must come after the setup probe: one inside the probe makes
    # setup raise ConfigEntryAuthFailed (by design). Gate it on an event set
    # once setup returned, not on the probe and back-off timers racing.
    probe_over = asyncio.Event()
    attempts: list[int] = []

    async def _asleep_then_rejected():
        attempts.append(1)
        if len(attempts) == 1:
            raise DeviceUnavailableError("asleep")
        await probe_over.wait()
        raise AuthenticationRejectedError("no")

    client2 = _client(side_effect=_asleep_then_rejected)
    p = _setup_patches(hass, tmp_path, client2)
    with p[0], p[1], p[2], p[3], p[4], p[5], patch.object(MockConfigEntry, "async_start_reauth") as reauth:
        assert await api_init.async_setup_entry(hass, entry2)
        probe_over.set()
        # The loop calls reauth and returns in the same step: once it is
        # called, the loop task is done.
        await _until(lambda: reauth.called)
        assert client2.async_connect_and_pair.await_count == 2
        entry2.runtime_data.kick_tv_connect()
        await asyncio.sleep(0.05)
        assert client2.async_connect_and_pair.await_count == 2, "reauth owns it now"
        with patch.object(hass.config_entries, "async_unload_platforms", AsyncMock(return_value=True)):
            assert await api_init.async_unload_entry(hass, entry2)


async def test_reset_button_and_set_artmode_kick_the_loop(hass, tmp_path):
    from custom_components.frame_curator import button

    hass.http = MagicMock(async_register_static_paths=AsyncMock())
    assert await api_init.async_setup(hass, {})
    entry = MockConfigEntry(domain=DOMAIN, data={"host": "frame.local", "token": "SAVED"})
    entry.add_to_hass(hass)
    client = _client(side_effect=DeviceUnavailableError("asleep"))
    client.async_set_artmode = AsyncMock(side_effect=DeviceUnavailableError("asleep"))
    client.async_tv_awake = AsyncMock(return_value=False)  # 2.1.1: REST wake gate
    p = _setup_patches(hass, tmp_path, client)
    with p[0], p[1], p[2], p[3], p[4], patch.object(api_init, "TV_RECONNECT_DELAYS", (30,)):
        assert await api_init.async_setup_entry(hass, entry)
        await asyncio.sleep(0.05)
        count = client.async_connect_and_pair.await_count
        await button.FrameResetConnectionButton(entry).async_press()
        client.async_reset_connection.assert_awaited()
        await _until(lambda: client.async_connect_and_pair.await_count == count + 1)
        target = SimpleNamespace(runtime=entry.runtime_data, entry=entry)
        with (
            patch.object(api_init, "async_resolve_action_targets", AsyncMock(return_value=[target])),
            # 2.1.1: the action reports the TV that did not answer.
            pytest.raises(HomeAssistantError, match=TV_ASLEEP_MESSAGE),
        ):
            await hass.services.async_call(DOMAIN, "set_artmode", {"enabled": True}, blocking=True)
        await _until(lambda: client.async_connect_and_pair.await_count == count + 2)
        with patch.object(hass.config_entries, "async_unload_platforms", AsyncMock(return_value=True)):
            assert await api_init.async_unload_entry(hass, entry)


async def test_a_handshake_during_runtime_setup_still_fills(hass, tmp_path):
    """The TV answered after the probe but before runtime.frame was set."""
    entry = MockConfigEntry(domain=DOMAIN, data={"host": "frame.local", "token": "SAVED"})
    entry.add_to_hass(hass)
    client = _client(side_effect=DeviceUnavailableError("asleep"))
    original = FrameRuntime.async_load

    async def _load(self):
        client.tv_ready = True  # the loop connected meanwhile, before runtime.frame
        await original(self)

    p = _setup_patches(hass, tmp_path, client)
    with p[0], p[1], p[2], p[3], p[4], p[5], patch.object(FrameRuntime, "async_load", _load), \
            patch.object(FrameRuntime, "request_fill") as fill:
        assert await api_init.async_setup_entry(hass, entry)
        fill.assert_called_once()
        with patch.object(hass.config_entries, "async_unload_platforms", AsyncMock(return_value=True)):
            assert await api_init.async_unload_entry(hass, entry)


# -- the frame runtime ------------------------------------------------------


class SleepyTv(MagicMock):
    """A client whose TV has not answered yet; ``wake`` finishes the handshake."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.host = "frame.local"
        self.tv_ready = False
        self._listeners = []
        self.async_get_artmode_status = AsyncMock(return_value="on")
        self.async_select_content = AsyncMock(return_value=True)
        self.async_upload_image = AsyncMock(return_value="MY_NEW")
        self.async_delete_content = AsyncMock(return_value=[])
        self.async_reconcile_on_tv = AsyncMock()
        self.async_get_library_data = AsyncMock(return_value={"items": []})
        self.async_get_brightness = AsyncMock(return_value=7)
        self.async_get_color_temperature = AsyncMock(return_value=1)
        self.async_get_artmode_setting = AsyncMock(return_value="2")
        self.async_get_state = AsyncMock(return_value={"status": "on", "content_id": None})

    def add_connection_listener(self, callback):
        self._listeners.append(callback)
        return lambda: self._listeners.remove(callback)

    def wake(self):
        self.tv_ready = True
        for callback in list(self._listeners):
            callback()


@pytest.fixture
def replica(tmp_path):
    path = str(tmp_path / "library_replica.db")
    with closing(sqlite3.connect(path)) as conn, conn:
        ensure_replica_schema(conn)
        for name in ("a.jpg", "b.jpg"):
            conn.execute(
                "INSERT INTO replica (name, tags, processed_at, file_size, revision) VALUES (?, '', '2026-01-01', 4, 1)",
                (name,),
            )
    return path


@pytest.fixture
async def sleepy(hass, tmp_path, replica):
    library = MagicMock(spec=LibraryRuntime)
    library.replica_path = replica
    library.cache = FrameCache(tmp_path / "cache")
    library.sync = MagicMock()
    library.client = MagicMock()
    db = str(tmp_path / "frame.db")
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute(
            "CREATE TABLE art_library (content_id TEXT PRIMARY KEY, created_at TIMESTAMP, "
            "last_displayed_at TIMESTAMP, on_tv INTEGER DEFAULT 0, is_favorite INTEGER DEFAULT 0, "
            "tags TEXT, category TEXT, source_file TEXT, deleted_at TIMESTAMP, "
            "width INTEGER, height INTEGER, name TEXT, crop_fp TEXT)"
        )
        conn.execute("PRAGMA user_version = 1")
        frame_store.ensure_frame_schema(conn)
        frame_store.save_playlist(conn, Playlist(["a.jpg", "b.jpg"], 0))
    tv = SleepyTv(name="tv")
    entry = MockConfigEntry(domain=DOMAIN, data={"host": "frame.local"}, options={}, title="Living")
    entry.add_to_hass(hass)
    frame = FrameRuntime(hass, entry, tv, library, db, rng=random.Random(0))
    await frame.async_load()
    entry.runtime_data = SamsungFrameRuntimeData(client=tv, frame=frame)
    yield frame
    await frame.async_shutdown()


async def test_tick_and_fill_are_gated_without_any_tv_call(sleepy):
    frame = sleepy
    tv = frame.client
    assert await frame.tick() == TICK_GATED
    assert frame.playlist() == Playlist(["a.jpg", "b.jpg"], 0), "a missed tick does not advance"
    await frame.fill_and_trim()
    tv.async_get_artmode_status.assert_not_awaited()
    tv.async_upload_image.assert_not_awaited()
    tv.async_reconcile_on_tv.assert_not_awaited()


@pytest.mark.parametrize("action", ["next", "previous", "show_now", "trim_tv"])
async def test_tv_actions_raise_the_asleep_error(sleepy, action):
    frame = sleepy
    args = ("b.jpg",) if action == "show_now" else ()
    with pytest.raises(TvAsleepError, match=TV_ASLEEP_MESSAGE):
        await getattr(frame, action)(*args)
    frame.client.async_get_artmode_status.assert_not_awaited()
    assert frame.playlist() == Playlist(["a.jpg", "b.jpg"], 0)


async def test_an_unanswered_art_mode_read_is_reported_as_asleep(sleepy):
    frame = sleepy
    frame.client.tv_ready = True
    frame.client.async_get_artmode_status.return_value = None
    with pytest.raises(TvAsleepError):
        await frame.next()
    # Art Mode off is not "asleep": the action is skipped quietly as before.
    frame.client.async_get_artmode_status.return_value = "off"
    await frame.next()
    assert frame.playlist().cursor == 0


async def test_db_only_actions_work_while_the_tv_is_asleep(sleepy):
    frame = sleepy
    await frame.move_to_end("a.jpg")
    assert frame.playlist().names == ["b.jpg", "a.jpg"]


async def test_services_carry_the_asleep_message(hass, sleepy):
    hass.http = MagicMock(async_register_static_paths=AsyncMock())
    assert await api_init.async_setup(hass, {})
    with (
        patch.object(
            api_init,
            "async_resolve_action_targets",
            AsyncMock(return_value=[SimpleNamespace(runtime=sleepy.entry.runtime_data)]),
        ),
        pytest.raises(HomeAssistantError, match=TV_ASLEEP_MESSAGE),
    ):
        await hass.services.async_call(DOMAIN, "playlist_next", {}, blocking=True)


# -- entities -----------------------------------------------------------------


async def _entities(module, hass, entry):
    add = MagicMock()
    await module.async_setup_entry(hass, entry, add)
    return [entity for call in add.call_args_list for entity in call.args[0]]


TV_BACKED = {
    "art_brightness",
    "art_color_temp",
    "motion_sensitivity",
    "motion_timer",
    "brightness_sensor",
    "art_mode",  # G
}


async def test_art_preview_announces_the_first_photo_after_the_tv_wakes(hass, sleepy):
    entry, tv = sleepy.entry, sleepy.client
    [entity] = await _entities(image, hass, entry)
    entity.hass = hass
    entity.platform = MockEntityPlatform(hass)
    entity.entity_id = "image.test"
    write = entity.async_write_ha_state = MagicMock()
    await entity.async_added_to_hass()
    coordinator = entry.runtime_data.coordinator
    await coordinator.async_refresh()  # asleep: no picture is known
    write.assert_not_called()
    assert entity.image_last_updated is None

    tv.async_get_state.return_value = {"status": "on", "content_id": "MY_A"}
    tv.wake()
    await hass.async_block_till_done()
    write.reset_mock()
    await coordinator.async_refresh()
    write.assert_called_once()
    assert entity.image_last_updated is not None
    await coordinator.async_refresh()
    write.assert_called_once()
    await coordinator.async_shutdown()


async def test_tv_entities_are_unavailable_until_the_tv_answers(hass, sleepy):
    entry = sleepy.entry
    tv = sleepy.client
    entities = []
    for module in (number, select, switch, sensor, text, button, image, media_player):
        entities += await _entities(module, hass, entry)
    for index, entity in enumerate(entities):
        entity.hass = hass
        entity.platform = MockEntityPlatform(hass)  # resolves translated names
        entity.entity_id = f"sensor.test_{index}"
    suffix = {e: (e.unique_id or "").removeprefix(f"{entry.entry_id}_") for e in entities}
    tv_backed = [e for e in entities if suffix[e] in TV_BACKED]
    assert {suffix[e] for e in tv_backed} == TV_BACKED
    player = [e for e in entities if isinstance(e, media_player.SamsungFrameMediaPlayer)]
    preview = [e for e in entities if isinstance(e, image.SamsungFrameArtImage)]
    assert player and preview
    tv_backed += player + preview

    # Setting up the platforms never talked to the TV.
    tv.async_get_state.assert_not_awaited()
    for entity in tv_backed:
        await entity.async_added_to_hass()
        assert entity.available is False, suffix[entity]
    tv.async_get_brightness.assert_not_awaited()
    tv.async_get_artmode_setting.assert_not_awaited()
    for entity in entities:
        if entity not in tv_backed:
            assert entity.available is True, suffix[entity]

    tv.wake()
    await hass.async_block_till_done()
    for entity in tv_backed:
        assert entity.available is True, suffix[entity]
    tv.async_get_brightness.assert_awaited()
    brightness = next(e for e in tv_backed if suffix[e] == "art_brightness")
    assert brightness.native_value == 7
    await entry.runtime_data.coordinator.async_shutdown()
