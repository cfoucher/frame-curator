"""3.3.0: rotation by seen time, through the real frame setup and platforms.

The Art Mode coordinator polls a scripted ``async_get_state``; the frame
runtime's monotonic clock is a fake that each poll moves forward by 30 s.
"""

from __future__ import annotations

import asyncio
import inspect
import logging
import sqlite3
from contextlib import ExitStack, closing
from datetime import timedelta
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
)

import custom_components.frame_curator as api_init
from custom_components.frame_curator import frame_store
from custom_components.frame_curator.const import DOMAIN
from custom_components.frame_curator.playlist import Playlist

PKG = "custom_components.frame_curator"
POLL = 30.0
UPLOADS = {"a.jpg": "MY_A", "b.jpg": "MY_B", "c.jpg": "MY_C", "d.jpg": "MY_D"}


class Clock:
    """The frame runtime's monotonic clock."""

    def __init__(self) -> None:
        self.now = 10_000.0

    def __call__(self) -> float:
        return self.now


def _client() -> MagicMock:
    client = MagicMock(name="tv")
    client.host = "frame.local"
    client.token = "SAVED"
    client.tv_ready = True
    client.is_connected = True
    client.resize_mode = "smart"
    client.async_initialize_database = AsyncMock()
    client.async_connect_and_pair = AsyncMock()
    client.async_disconnect = AsyncMock()
    client.async_reset_connection = AsyncMock()
    client.async_get_artmode_status = AsyncMock(return_value="on")
    client.async_select_content = AsyncMock(return_value=True)
    client.async_upload_image = AsyncMock(return_value="MY_NEW")
    client.async_delete_content = AsyncMock(return_value=[])
    client.async_reconcile_on_tv = AsyncMock(return_value=None)
    client.async_get_state = AsyncMock(return_value={"status": "on", "content_id": "MY_A"})
    return client


def _db_path(tmp_path, entry) -> str:
    return str(tmp_path / "frame_curator" / f"art_library_{entry.entry_id}.db")


def _seed(path: str, names, cursor, uploads, seen=None) -> None:
    import os

    os.makedirs(os.path.dirname(path), exist_ok=True)
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS art_library (content_id TEXT PRIMARY KEY, "
            "created_at TIMESTAMP, last_displayed_at TIMESTAMP, on_tv INTEGER DEFAULT 0, "
            "is_favorite INTEGER DEFAULT 0, tags TEXT, category TEXT, source_file TEXT, "
            "deleted_at TIMESTAMP, width INTEGER, height INTEGER)"
        )
        frame_store.ensure_frame_schema(conn)
        frame_store.save_playlist(conn, Playlist(list(names), cursor))
        for name, content_id in uploads.items():
            conn.execute(
                "INSERT INTO art_library (content_id, created_at, on_tv, source_file, name) "
                "VALUES (?, '2026-01-01', 1, ?, ?)",
                (content_id, f"/media/frameart_cache/{name}", name),
            )
        if seen is not None:
            frame_store.save_seen(conn, *seen)


def _shown(path: str) -> list[str]:
    with closing(sqlite3.connect(path)) as conn:
        return [row[0] for row in conn.execute("SELECT name FROM shown ORDER BY rowid")]


def _load_seen(path: str):
    with closing(sqlite3.connect(path)) as conn:
        return frame_store.load_seen(conn)


class Rig:
    """One frame entry set up for real, with a scripted TV and clock."""

    def __init__(self, hass, tmp_path, entry, client, clock) -> None:
        self.hass = hass
        self.tmp_path = tmp_path
        self.entry = entry
        self.client = client
        self.clock = clock
        self.db = _db_path(tmp_path, entry)

    @property
    def frame(self):
        return self.entry.runtime_data.frame

    @property
    def coordinator(self):
        return self.entry.runtime_data.coordinator

    async def poll(self, content="MY_A", status="on", *, fail=False, dt=POLL, settle=True):
        """Move the clock ``dt`` seconds and run one coordinator refresh."""
        self.clock.now += dt
        if fail:
            self.client.async_get_state.side_effect = OSError("socket dropped")
        else:
            self.client.async_get_state.side_effect = None
            self.client.async_get_state.return_value = {"status": status, "content_id": content}
        await self.coordinator.async_refresh()
        if settle:
            await self.hass.async_block_till_done()

    async def polls(self, count, content="MY_A", status="on"):
        for _ in range(count):
            await self.poll(content, status)

    def selected(self) -> list[str]:
        return [call.args[0] for call in self.client.async_select_content.await_args_list]

    async def set_options(self, **changes):
        self.hass.config_entries.async_update_entry(
            self.entry, options={**self.entry.options, **changes}
        )
        await self.hass.async_block_till_done()


@pytest.fixture
async def rig(hass, tmp_path):
    """Factory: set up a frame entry with a playlist, uploads and saved seen time."""
    stack = ExitStack()
    clock = Clock()
    client = _client()
    stack.enter_context(
        patch.object(hass.config, "path", side_effect=lambda *parts: str(tmp_path.joinpath(*parts)))
    )
    stack.enter_context(patch(f"{PKG}.api.SamsungFrameClient", return_value=client))
    stack.enter_context(patch(f"{PKG}.frame_runtime._monotonic", clock))
    rigs: list[Rig] = []

    async def _make(
        *,
        options=None,
        names=("a.jpg", "b.jpg", "c.jpg", "d.jpg"),
        cursor=0,
        uploads=UPLOADS,
        seen=None,
        disabled=(),
        first="MY_A",
        first_status="on",
    ) -> Rig:
        entry = MockConfigEntry(
            domain=DOMAIN,
            data={"host": "frame.local", "token": "SAVED", "kind": "frame"},
            options={"slideshow_enabled": True, "slideshow_interval": 30, **(options or {})},
            version=4,
            minor_version=2,
        )
        entry.add_to_hass(hass)
        _seed(_db_path(tmp_path, entry), names, cursor, uploads, seen)
        registry = er.async_get(hass)
        for platform, unique_id in disabled:
            registry.async_get_or_create(
                platform,
                DOMAIN,
                unique_id.format(entry_id=entry.entry_id),
                config_entry=entry,
                disabled_by=er.RegistryEntryDisabler.USER,
            )
        client.async_get_state.return_value = {"status": first_status, "content_id": first}
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        made = Rig(hass, tmp_path, entry, client, clock)
        rigs.append(made)
        return made

    with stack:
        yield _make
        for made in rigs:
            if made.entry.state.recoverable and made.entry.runtime_data is not None:
                await hass.config_entries.async_unload(made.entry.entry_id)
        await hass.async_block_till_done()


async def test_rotates_after_interval_of_seen_time(hass, rig):
    r = await rig()  # the setup poll shows MY_A (the current item): adopted quietly
    assert r.frame.account.content_id == "MY_A"
    assert _shown(r.db) == []
    assert r.frame.playlist().cursor == 0

    await r.polls(59)  # 59 gaps: 29.5 minutes seen
    assert r.selected() == []
    assert r.frame.account.seen_seconds == 59 * POLL

    await r.poll()  # the 61st fresh poll: 30 minutes seen
    assert r.selected() == ["MY_B"]
    assert r.frame.playlist().cursor == 1
    assert _shown(r.db) == ["b.jpg"]
    assert r.frame.account.content_id == "MY_B"
    assert r.frame.account.seen_seconds == 0

    # The TV still reports the old picture once: not a manual pick.
    await r.poll("MY_A")
    await r.poll("MY_B")
    await r.poll("MY_B")
    assert r.frame.playlist().cursor == 1
    assert _shown(r.db) == ["b.jpg"]
    assert r.frame.account.content_id == "MY_B"
    assert r.frame.account.seen_seconds == POLL
    assert r.selected() == ["MY_B"]


async def test_first_poll_not_current_on_fresh_account_is_a_manual_pick(hass, rig):
    r = await rig(first="MY_C")
    assert r.frame.playlist().cursor == 2
    assert _shown(r.db) == ["c.jpg"]
    assert r.frame.account.content_id == "MY_C"


async def test_tv_off_time_not_counted(hass, rig):
    r = await rig()
    await r.polls(30)
    assert r.frame.account.seen_seconds == 900

    await r.polls(100, status="off")
    await r.polls(5, content=None, status=None)
    assert r.frame.account.seen_seconds == 900

    await r.poll()  # Art Mode back: a new segment, no credit for the gap
    assert r.frame.account.seen_seconds == 900
    await r.polls(29)
    assert r.selected() == []
    await r.poll()
    assert r.selected() == ["MY_B"]


async def test_stale_polls_not_counted(hass, rig):
    r = await rig()
    await r.polls(20)
    assert r.frame.account.seen_seconds == 600

    # One tolerated failure: the coordinator keeps the old data, marked stale.
    await r.poll(fail=True)
    assert r.coordinator.last_update_success is True
    assert r.coordinator.data["fresh"] is False
    await r.poll()
    assert r.frame.account.seen_seconds == 600, "no credit across a stale poll"
    await r.poll()
    assert r.frame.account.seen_seconds == 630

    # Two failures in a row: the second fails the update; neither counts.
    await r.poll(fail=True)
    await r.poll(fail=True)
    assert r.coordinator.last_update_success is False
    await r.poll()
    assert r.frame.account.seen_seconds == 630
    await r.poll()
    assert r.frame.account.seen_seconds == 660


async def test_minimum_five_minutes_after_art_mode_returns(hass, rig):
    r = await rig(
        options={"slideshow_interval": 120},
        seen=("MY_A", 119 * 60.0),
        first=None,
        first_status="off",
    )
    assert r.frame.account.seen_seconds == 119 * 60
    await r.poll()  # Art Mode on: the session starts here
    await r.polls(9)  # +4.5 min: seen 123.5 min, but the session is only 4.5 min old
    assert r.frame.account.seen_seconds >= 120 * 60
    assert r.selected() == []
    await r.poll()  # +5 min
    assert r.selected() == ["MY_B"]


async def test_manual_pick_in_playlist_moves_cursor_and_gets_full_turn(hass, rig):
    r = await rig()
    await r.polls(10)
    with patch.object(type(r.frame), "request_fill", autospec=True) as fill:
        await r.poll("MY_C")
        assert fill.called
    assert r.frame.playlist().cursor == 2
    assert _shown(r.db) == ["c.jpg"]
    assert r.frame.account.content_id == "MY_C"
    assert r.frame.account.seen_seconds == 0
    assert _load_seen(r.db) == ("MY_C", 0.0)

    await r.polls(59, "MY_C")
    assert r.selected() == []
    await r.poll("MY_C")
    assert r.selected() == ["MY_D"]
    assert r.frame.playlist().cursor == 3


async def test_manual_pick_outside_playlist_keeps_cursor(hass, rig):
    r = await rig(names=("a.jpg", "b.jpg", "c.jpg"), uploads={**UPLOADS, "z.jpg": "MY_Z"})
    # A picture that is not ours (pre-installed art, a personal photo).
    await r.poll("MY_X")
    assert r.frame.playlist().cursor == 0
    assert _shown(r.db) == []
    assert r.frame.account.content_id == "MY_X"
    # Our upload of an item outside the playlist.
    await r.poll("MY_Z")
    assert r.frame.playlist().cursor == 0
    assert r.frame.account.content_id == "MY_Z"

    await r.polls(60, "MY_Z")
    assert r.selected() == ["MY_B"]
    assert r.frame.playlist().cursor == 1


async def test_next_resets_seen_time(hass, rig):
    r = await rig()
    await r.polls(20)
    assert r.frame.account.seen_seconds == 600

    await r.frame.next()
    await hass.async_block_till_done()
    assert r.selected() == ["MY_B"]
    assert r.frame.account.content_id == "MY_B"
    assert r.frame.account.seen_seconds == 0
    assert _load_seen(r.db) == ("MY_B", 0.0)

    await r.poll("MY_A")  # the TV has not caught up yet: not a manual pick
    await r.poll("MY_B")
    await r.poll("MY_B")
    assert r.frame.playlist().cursor == 1
    assert r.frame.account.seen_seconds == POLL

    # Previous and Show now restart the count too.
    await r.frame.previous()
    await hass.async_block_till_done()
    assert (r.frame.account.content_id, r.frame.account.seen_seconds) == ("MY_A", 0)
    assert await r.frame.show_now("d.jpg") is True
    await hass.async_block_till_done()
    assert (r.frame.account.content_id, r.frame.account.seen_seconds) == ("MY_D", 0)
    assert _load_seen(r.db) == ("MY_D", 0.0)


async def test_rotation_off_never_advances_and_turning_on_starts_session(hass, rig):
    r = await rig(options={"slideshow_enabled": False})
    await r.polls(100)
    assert r.selected() == []
    assert r.frame.account.seen_seconds == 3000

    await r.set_options(slideshow_enabled=True)  # a session starts now
    await r.polls(9)  # 4.5 min after turning on
    assert r.selected() == []
    await r.poll()
    assert r.selected() == ["MY_B"]


@pytest.mark.parametrize("interval", [0, -5])
async def test_zero_or_negative_interval_never_advances(hass, rig, interval):
    r = await rig(options={"slideshow_interval": interval})
    await r.polls(30)
    assert r.selected() == []


async def test_interval_change_applies_next_poll(hass, rig):
    r = await rig(options={"slideshow_interval": 120})
    await r.polls(40)  # 20 minutes seen, the session is 20 minutes old
    assert r.selected() == []

    # Lowered below the seen time: one advance at the next poll, even when
    # polls arrive while the display is still in flight.
    gate = asyncio.Event()

    async def _slow_select(content_id, matte):
        await gate.wait()
        return True

    r.client.async_select_content.side_effect = _slow_select
    await r.set_options(slideshow_interval=10)
    assert r.selected() == []
    await r.poll(settle=False)
    for _ in range(5):
        await asyncio.sleep(0)
    await r.poll(settle=False)
    await r.poll(settle=False)
    gate.set()
    await hass.async_block_till_done()
    assert r.selected() == ["MY_B"]

    r.client.async_select_content.side_effect = None
    await r.polls(3, "MY_B")
    assert r.selected() == ["MY_B"]


async def test_restart_restores_seen_seconds(hass, rig):
    r = await rig()
    await r.polls(1)
    saved = _load_seen(r.db)
    await r.polls(2)  # 90 s seen; a save is due once 60 s have passed
    assert _load_seen(r.db) != saved
    assert _load_seen(r.db)[0] == "MY_A"
    await r.polls(17)
    assert r.frame.account.seen_seconds == 600

    await hass.config_entries.async_reload(r.entry.entry_id)
    await hass.async_block_till_done()
    assert _load_seen(r.db) == ("MY_A", 600.0)
    # The reload's setup poll shows MY_A: a new session, no credit.
    assert r.frame.account.content_id == "MY_A"
    assert r.frame.account.seen_seconds == 600
    assert r.frame.playlist().cursor == 0
    assert _shown(r.db) == []

    await r.polls(39)
    assert r.selected() == []
    await r.poll()
    assert r.selected() == ["MY_B"]


async def test_rotation_works_with_media_player_and_switch_disabled(hass, rig):
    r = await rig(
        disabled=(
            ("media_player", "{entry_id}"),
            ("switch", "{entry_id}_art_mode"),
        )
    )
    registry = er.async_get(hass)
    for platform, unique_id in (("media_player", r.entry.entry_id), ("switch", f"{r.entry.entry_id}_art_mode")):
        entity_id = registry.async_get_entity_id(platform, DOMAIN, unique_id)
        assert entity_id is not None
        assert hass.states.get(entity_id) is None

    # The coordinator keeps polling on its own schedule.
    before = r.client.async_get_state.await_count
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=31))
    await hass.async_block_till_done()
    assert r.client.async_get_state.await_count > before

    await r.polls(60)
    assert r.selected() == ["MY_B"]


async def test_no_fixed_timer_registered(hass, rig):
    with patch("homeassistant.helpers.event.async_track_time_interval") as track:
        r = await rig()
        await r.set_options(slideshow_interval=45)
        await r.set_options(slideshow_enabled=False)
        await r.set_options(slideshow_enabled=True)
    # HA's own image component registers one on first load; none may be ours.
    ours = [
        call
        for call in track.call_args_list
        if getattr(call.args[1], "__module__", "").startswith(PKG)
    ]
    assert ours == []
    for gone in (
        "_reload_slideshow_timer",
        "_run_slideshow_job",
        "_do_slideshow_rotation",
        "_schedule_slideshow_retry",
        "_timer_settings",
    ):
        assert not hasattr(api_init, gone), gone
    assert "async_track_time_interval" not in inspect.getsource(api_init)
    assert not hasattr(r.entry.runtime_data, "timer_unsub")


async def test_playlist_sensor_shows_seen_and_rotates_in(hass, rig):
    r = await rig()
    entity_id = er.async_get(hass).async_get_entity_id("sensor", DOMAIN, f"{r.entry.entry_id}_playlist")
    await r.polls(20)  # 10 minutes seen; the session is 10 minutes old
    attrs = hass.states.get(entity_id).attributes
    assert attrs["seen_minutes"] == 10.0
    assert attrs["rotates_in_minutes"] == 20.0

    await r.set_options(slideshow_enabled=False)
    await r.poll()
    attrs = hass.states.get(entity_id).attributes
    assert attrs["seen_minutes"] == 10.5
    assert attrs["rotates_in_minutes"] is None


def _our_warnings(caplog) -> list[str]:
    return [
        record.getMessage()
        for record in caplog.records
        if record.name.startswith(PKG) and record.levelno >= logging.WARNING
    ]


async def test_failing_due_advance_warns_once_per_episode(hass, rig, caplog):
    """Review fix: automatic retries of a due advance warn once, then log at debug."""
    r = await rig()
    caplog.set_level(logging.DEBUG, logger=PKG)
    r.client.async_select_content.return_value = False  # nothing can be shown
    await r.polls(59)
    caplog.clear()

    await r.polls(3)  # due: the advance fails on 3 consecutive polls
    assert r.client.async_select_content.await_count >= 3
    assert r.frame.playlist().cursor == 0
    assert len(_our_warnings(caplog)) == 1, _our_warnings(caplog)

    # The manual paths keep warning, even inside a quiet episode.
    caplog.clear()
    await r.frame.next()
    assert len(_our_warnings(caplog)) == 1, _our_warnings(caplog)
    assert r.frame.account.content_id == "MY_A"  # Next failed: no reset

    # A success ends the episode ...
    r.client.async_select_content.return_value = True
    await r.poll()
    assert r.frame.playlist().cursor == 1
    assert r.frame.account.content_id == "MY_B"

    # ... so the next failing episode warns once again.
    r.client.async_select_content.return_value = False
    await r.polls(59, "MY_B")
    caplog.clear()
    await r.polls(3, "MY_B")
    assert r.frame.playlist().cursor == 1
    assert len(_our_warnings(caplog)) == 1, _our_warnings(caplog)


async def test_failing_due_advance_warns_again_after_a_reset(hass, rig, caplog):
    """A manual pick (an account reset) starts a new episode."""
    r = await rig()
    caplog.set_level(logging.DEBUG, logger=PKG)
    r.client.async_select_content.return_value = False
    await r.polls(60)
    await r.polls(2)
    caplog.clear()
    await r.poll("MY_C")  # picked on the TV: the account resets
    assert r.frame.account.content_id == "MY_C"
    await r.polls(59, "MY_C")
    caplog.clear()
    await r.polls(2, "MY_C")
    assert len(_our_warnings(caplog)) == 1, _our_warnings(caplog)


async def test_shutdown_with_pending_manual_pick_does_no_db_work_after(hass, rig):
    """Review fix: shutdown cancels the pick task; the final save still happens."""
    r = await rig()
    await r.polls(4)
    frame = r.frame
    calls: list[str] = []
    real_db = frame._db

    async def _spy(func, *args):
        # Only the pick's own work: the entities stay loaded in this test (the
        # frame is shut down directly), and the Playlist sensor reads the DB.
        task = asyncio.current_task()
        name = task.get_name() if task is not None else ""
        if "manual pick" in name or "shutdown" in name or func is frame_store.save_seen:
            calls.append(getattr(func, "__name__", repr(func)))
        return await real_db(func, *args)

    frame._db = _spy
    # The pick is still looking up the uploads when the unload comes.
    gate = asyncio.Event()
    real_uploaded = frame._uploaded

    async def _slow_uploaded():
        await gate.wait()
        return await real_uploaded()

    frame._uploaded = _slow_uploaded
    await r.poll("MY_C", settle=False)  # schedules the manual pick
    for _ in range(5):
        await asyncio.sleep(0)
    assert frame.account.content_id == "MY_C"
    await frame.async_shutdown()
    after_shutdown = list(calls)
    gate.set()
    await hass.async_block_till_done()
    for _ in range(10):
        await asyncio.sleep(0)
    await hass.async_block_till_done()

    assert calls == after_shutdown, f"DB work after shutdown: {calls[len(after_shutdown):]}"
    assert "save_seen" in after_shutdown, "the final save happened during shutdown"
    assert _load_seen(r.db) == ("MY_C", 0.0)
    assert frame.playlist().cursor == 0
    assert _shown(r.db) == []
