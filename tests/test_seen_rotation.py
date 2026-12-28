"""3.3.0: rotation by seen time, through the real frame setup and platforms.

The Art Mode coordinator polls a scripted ``async_get_state``; the frame
runtime's monotonic clock is a fake that each poll moves forward by 30 s.
"""

from __future__ import annotations

import asyncio
import inspect
import itertools
import logging
import sqlite3
from contextlib import ExitStack, closing
from datetime import datetime, timedelta
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util

import custom_components.frame_curator as api_init
from custom_components.frame_curator import frame_store
from custom_components.frame_curator.const import DOMAIN
from custom_components.frame_curator.playlist import Playlist
from tests.ha_helpers import MockConfigEntry, async_fire_time_changed

PKG = "custom_components.frame_curator"
POLL = 30.0
# The wall clock follows the fake monotonic clock from here (see the rig).
WALL0 = datetime(2026, 1, 1, tzinfo=dt_util.UTC)
UPLOADS = {"a.jpg": "MY_A", "b.jpg": "MY_B", "c.jpg": "MY_C", "d.jpg": "MY_D"}


class Clock:
    """The frame runtime's monotonic clock."""

    def __init__(self) -> None:
        self.now = 10_000.0
        self.jitter = 0.0  # wall clock only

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
            "deleted_at TIMESTAMP, width INTEGER, height INTEGER, name TEXT, crop_fp TEXT)"
        )
        conn.execute("PRAGMA user_version = 1")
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
    stack.enter_context(
        patch(f"{PKG}.sensor._utcnow", lambda: WALL0 + timedelta(seconds=clock.now + clock.jitter))
    )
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
            if made.entry.state.recoverable and getattr(made.entry, "runtime_data", None) is not None:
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
    # Settle setup's background fill and sync run before counting: their
    # refresh write restarts the 60 s throttle (see ..._when_rotation_turns_off).
    await hass.async_block_till_done(wait_background_tasks=True)
    entity_id = er.async_get(hass).async_get_entity_id("sensor", DOMAIN, f"{r.entry.entry_id}_playlist")
    await r.polls(20)  # 10 minutes seen; the session is 10 minutes old
    attrs = hass.states.get(entity_id).attributes
    assert attrs["seen_minutes"] == 10.0
    assert attrs["rotates_in_minutes"] == 20.0

    await r.set_options(slideshow_enabled=False)  # shown at once, without a poll
    attrs = hass.states.get(entity_id).attributes
    assert attrs["seen_minutes"] == 10.0
    assert attrs["rotates_in_minutes"] is None


# -- 3.3.1: the Playlist sensor writes the seen time at most once a minute -------


def _entity_writes(hass, r, domain, unique_id) -> tuple[str, list]:
    """Record one entity's state writes (each one is a recorder row)."""
    from homeassistant.const import EVENT_STATE_CHANGED

    entity_id = er.async_get(hass).async_get_entity_id(domain, DOMAIN, unique_id)
    writes: list = []

    def _listen(event) -> None:
        if event.data.get("entity_id") == entity_id:
            writes.append(event.data["new_state"])

    r.entry.async_on_unload(hass.bus.async_listen(EVENT_STATE_CHANGED, _listen))
    return entity_id, writes


def _playlist_writes(hass, r) -> tuple[str, list]:
    return _entity_writes(hass, r, "sensor", f"{r.entry.entry_id}_playlist")


def _preview_writes(hass, r) -> tuple[str, list]:
    return _entity_writes(hass, r, "image", f"{r.entry.entry_id}_art_preview")


async def test_playlist_sensor_writes_seen_time_at_most_once_a_minute(hass, rig):
    r = await rig()
    # Settle setup's background work: its refresh write would land in the count.
    await hass.async_block_till_done(wait_background_tasks=True)
    await r.polls(3)
    _, writes = _playlist_writes(hass, r)
    await r.polls(8)  # 4 minutes of Art Mode polls, every 30 s
    assert 4 <= len(writes) <= 5, [w.attributes["seen_minutes"] for w in writes]
    # Each write carries the seen time of its own poll.
    last = writes[-1].attributes
    assert r.frame.account.seen_seconds == 11 * POLL  # 5.5 minutes seen
    assert last["seen_minutes"] in (5.0, 5.5), "at most one poll behind"
    assert last["cursor"] == 0
    assert last["current"] == "a.jpg"
    # Counting is unaffected: rotation still happens at 30 minutes seen.
    await r.polls(60 - 11)
    assert r.selected() == ["MY_B"]


async def test_playlist_sensor_writes_at_once_when_the_picture_changes(hass, rig):
    r = await rig()
    # Settle setup's background work: its refresh write would land in the count.
    await hass.async_block_till_done(wait_background_tasks=True)
    await r.polls(2)
    entity_id, writes = _playlist_writes(hass, r)
    # Find a poll that wrote: the next one comes 30 s later, inside the minute.
    for _ in range(4):
        before = len(writes)
        await r.poll()
        if len(writes) > before:
            break
    assert writes, "no write in 2 minutes"
    before = len(writes)
    await r.poll("MY_X")  # a picture that is not ours: cursor and counts unchanged
    assert len(writes) == before + 1, "a picture change is written at once"
    assert hass.states.get(entity_id).attributes["seen_minutes"] == 0.0
    assert r.frame.account.content_id == "MY_X"


async def test_playlist_sensor_writes_at_once_when_rotation_turns_off(hass, rig):
    r = await rig()
    # Setup starts a fill and a sync run as background tasks, which
    # async_block_till_done() does not wait for. Their refresh write restarts
    # the 60 s throttle, so if it landed mid-count, poll 20 fell inside the
    # minute and the state stayed at 9.5. Settle them before counting.
    await hass.async_block_till_done(wait_background_tasks=True)
    entity_id, writes = _playlist_writes(hass, r)
    await r.polls(20)
    attrs = hass.states.get(entity_id).attributes
    assert attrs["seen_minutes"] == 10.0
    before = len(writes)
    await r.set_options(slideshow_enabled=False)
    assert len(writes) == before + 1, "Rotation turning off is written at once"
    assert writes[-1].attributes["rotates_in_minutes"] is None
    assert writes[-1].attributes["seen_minutes"] == 10.0
    assert hass.states.get(entity_id).attributes["rotates_in_minutes"] is None
    await r.poll()
    assert len(writes) == before + 1, "the next poll is inside the minute"


# -- next_rotation_at: when the picture on screen is due --------------------------
#
# The setup poll is at 10_000 with nothing seen and an interval of 30 minutes,
# so the first picture is due at 11_800.


def _iso(seconds) -> str:
    return (WALL0 + timedelta(seconds=seconds)).isoformat()


def _playlist_attrs(hass, r) -> dict:
    entity_id = er.async_get(hass).async_get_entity_id(
        "sensor", DOMAIN, f"{r.entry.entry_id}_playlist"
    )
    return hass.states.get(entity_id).attributes


def _next_at(hass, r) -> str | None:
    return _playlist_attrs(hass, r)["next_rotation_at"]


async def _settled(hass, rig, **kwargs) -> Rig:
    """A rig whose setup work is done: its refresh write lands in no count."""
    r = await rig(**kwargs)
    await hass.async_block_till_done(wait_background_tasks=True)
    return r


async def test_next_rotation_at_stays_identical_over_many_polls(hass, rig):
    r = await _settled(hass, rig)
    first = _next_at(hass, r)
    assert first == _iso(11_800)
    assert "." not in first, "whole seconds"
    for dt in (*[POLL] * 10, 20, 45, 31, 75):
        await r.poll(dt=dt)
        assert _next_at(hass, r) == first
    for jitter in (0.4, -0.4, 0.9, -0.9, 0.0):
        r.clock.jitter = jitter
        await r.poll()
        assert _next_at(hass, r) == first


async def test_next_rotation_at_moves_once_for_a_clock_correction(hass, rig):
    r = await _settled(hass, rig)
    r.clock.jitter = 5.0
    for _ in range(5):
        await r.poll()
        assert _next_at(hass, r) == _iso(11_805)


async def test_next_rotation_at_moves_once_for_a_gap_over_90_s(hass, rig):
    r = await _settled(hass, rig)
    await r.polls(2)
    await r.poll(dt=120)  # only 90 s are credited
    assert _next_at(hass, r) == _iso(11_830)
    for _ in range(5):
        await r.poll()
        assert _next_at(hass, r) == _iso(11_830)


async def test_next_rotation_at_keeps_the_write_count(hass, rig):
    r = await _settled(hass, rig)
    await r.polls(3)
    _, writes = _playlist_writes(hass, r)
    for jitter in (0.4, -0.4, 0.9, -0.9) * 2:
        r.clock.jitter = jitter
        await r.poll()
    assert 4 <= len(writes) <= 5
    assert {w.attributes["next_rotation_at"] for w in writes} == {_iso(11_800)}


@pytest.mark.parametrize(
    "kwargs",
    [
        {"options": {"slideshow_enabled": False}},
        {"options": {"slideshow_interval": 0}},
        {"names": ("a.jpg",)},
        {"names": ()},
    ],
    ids=["rotation off", "interval 0", "one picture", "no picture"],
)
async def test_next_rotation_at_is_null_when_it_never_rotates(hass, rig, kwargs):
    r = await _settled(hass, rig, **kwargs)
    await r.polls(2)
    assert _next_at(hass, r) is None


async def test_next_rotation_at_is_null_while_the_photo_is_not_confirmed(hass, rig):
    r = await _settled(hass, rig)
    await r.polls(2)
    assert _next_at(hass, r) == _iso(11_800)
    await r.poll(status="off")
    assert _next_at(hass, r) is None
    await r.poll()
    assert _next_at(hass, r) == _iso(11_860)
    await r.poll(fail=True)  # one failed poll is tolerated, but counts nothing
    assert _next_at(hass, r) is None
    await r.poll()
    assert _next_at(hass, r) == _iso(11_920)
    await r.poll(fail=True)
    await r.poll(fail=True)  # the TV is unreachable
    assert _next_at(hass, r) is None


async def test_next_rotation_at_waits_for_the_poll_that_confirms_next(hass, rig):
    r = await _settled(hass, rig)
    await r.polls(2)
    await r.frame.next()
    await hass.async_block_till_done()
    assert _next_at(hass, r) is None
    await r.poll("MY_A")  # the TV still reports the old picture
    assert _next_at(hass, r) is None
    await r.poll("MY_B")
    assert _next_at(hass, r) == _iso(11_920)


async def test_next_rotation_at_follows_the_options_at_once(hass, rig):
    r = await _settled(hass, rig)
    await r.polls(12)  # 6 minutes seen
    _, writes = _playlist_writes(hass, r)
    for changes, expected in (
        ({"slideshow_interval": 60}, _iso(13_600)),
        ({"slideshow_interval": 5}, _iso(10_300)),  # already past
        ({"slideshow_enabled": False}, None),
    ):
        before = len(writes)
        await r.set_options(**changes)  # and no poll
        assert _next_at(hass, r) == expected
        assert len(writes) > before


@pytest.mark.parametrize(("seen", "due"), [(600.0, 11_200), (1790.0, 10_300)])
async def test_next_rotation_at_after_a_restart(hass, rig, seen, due):
    """The saved seen time counts, and Art Mode gets its 5 minutes."""
    r = await _settled(hass, rig, seen=("MY_A", seen))
    assert _next_at(hass, r) == _iso(due)


async def test_next_rotation_at_is_null_after_a_restart_until_a_good_poll(hass, rig):
    r = await _settled(hass, rig, seen=("MY_A", 600.0), first_status="off")
    assert _next_at(hass, r) is None
    await r.poll()
    assert _next_at(hass, r) is not None


# -- next_photo_text: the same time as a ready text for a dashboard label ---------


@pytest.mark.parametrize(
    ("seconds", "text"),
    [
        (86_400, "Next photo in 24 h"),
        (7200, "Next photo in 2 h"),
        (4379, "Next photo in 1 h 12 min"),
        (300, "Next photo in 5 min"),
        (60, "Next photo in 1 min"),
        (59, "Changing soon"),
        (0, "Changing soon"),
        (-300, "Changing soon"),
        (-301, None),
        (None, None),
    ],
)
def test_next_photo_text_values(seconds, text):
    from custom_components.frame_curator.sensor import next_photo_text

    at = None if seconds is None else WALL0 + timedelta(seconds=seconds)
    assert next_photo_text(at, WALL0) == text


async def test_next_photo_text_is_unrecorded_and_not_in_the_write_key(hass, rig):
    from custom_components.frame_curator.sensor import FramePlaylistSensor

    assert "next_photo_text" in FramePlaylistSensor._unrecorded_attributes
    r = await _settled(hass, rig)
    texts = (f"t{i}" for i in itertools.count())
    with patch(f"{PKG}.sensor.next_photo_text", side_effect=texts):
        await r.polls(3)
        _, writes = _playlist_writes(hass, r)
        await r.polls(8)
    # A text that differs at every call still writes once a minute only.
    assert 4 <= len(writes) <= 5
    assert writes[-1].attributes["next_photo_text"].startswith("t")


async def test_next_photo_text_appears_and_goes_with_the_time(hass, rig):
    r = await _settled(hass, rig)

    def _shown_text():
        attrs = _playlist_attrs(hass, r)
        return attrs["next_photo_text"], attrs["next_rotation_at"]

    due = _iso(11_800)
    assert _shown_text() == ("Next photo in 30 min", due)
    await r.poll()  # inside the minute: no write, so the label is late
    assert _shown_text() == ("Next photo in 30 min", due)
    await r.poll()
    assert _shown_text() == ("Next photo in 29 min", due)
    _, writes = _playlist_writes(hass, r)
    await r.poll(status="off")
    assert _shown_text() == (None, None)
    assert len(writes) == 1
    await r.poll()
    assert _shown_text() == ("Next photo in 29 min", _iso(11_860))
    assert len(writes) == 2


async def test_next_photo_text_goes_away_five_minutes_after_a_failed_change(hass, rig):
    r = await _settled(hass, rig)
    r.client.async_select_content.return_value = False
    await r.polls(62)
    assert _playlist_attrs(hass, r)["next_photo_text"] == "Changing soon"
    await r.polls(10)
    assert _playlist_attrs(hass, r)["next_photo_text"] is None
    assert _next_at(hass, r) == _iso(11_800)


async def test_next_photo_text_is_empty_after_a_large_interval_cut(hass, rig):
    """Seen for 20 minutes, then an interval of 5: due 15 minutes ago. The
    label is empty until the next poll changes the picture."""
    r = await _settled(hass, rig)
    await r.polls(40)
    await r.set_options(slideshow_interval=5)
    assert _next_at(hass, r) == _iso(10_300)
    assert _playlist_attrs(hass, r)["next_photo_text"] is None
    await r.poll()
    assert r.selected() == ["MY_B"]


async def _two_phases(r, count, dt, after_phase):
    """The same polls with the text, then without it."""
    for text in (True, False):
        with ExitStack() as stack:
            if not text:
                stack.enter_context(patch(f"{PKG}.sensor.next_photo_text", return_value=None))
            for _ in range(count):
                await r.poll(dt=dt)
        await after_phase()


@pytest.mark.parametrize(("dt", "count"), [(30.0, 360), (32.0, 338)])
async def test_next_photo_text_adds_no_write(hass, rig, dt, count):
    r = await _settled(hass, rig, options={"slideshow_interval": 1440})
    await r.polls(4)
    _, writes = _playlist_writes(hass, r)
    phases = []

    async def _count():
        phases.append([w.attributes["next_photo_text"] for w in writes])
        writes.clear()

    await _two_phases(r, count, dt, _count)
    with_text, without_text = phases
    assert len(with_text) == len(without_text) > 100
    assert len(set(with_text)) > 100
    assert set(without_text) == {None}


async def test_recorder_stores_neither_the_text_nor_more_rows(hass, rig, tmp_path):
    """The real recorder, on a database file (it refuses one in memory)."""
    from homeassistant.components.recorder import get_instance
    from homeassistant.components.recorder.db_schema import StateAttributes, States
    from homeassistant.helpers import recorder as recorder_helper
    from homeassistant.setup import async_setup_component

    recorder_helper.async_initialize_recorder(hass)  # bootstrap does this in a real start
    config = {"db_url": f"sqlite:///{tmp_path}/recorder.db", "commit_interval": 0}
    assert await async_setup_component(hass, "recorder", {"recorder": config})
    r = await _settled(hass, rig, options={"slideshow_interval": 1440})
    await r.polls(4)

    def _read():
        with recorder_helper.session_scope(hass=hass, read_only=True) as session:
            stored = [row.shared_attrs for row in session.query(StateAttributes)]
            return session.query(States).count(), stored

    counts = []

    async def _count():
        await get_instance(hass).async_block_till_done()
        counts.append(await get_instance(hass).async_add_executor_job(_read))

    await _count()
    await _two_phases(r, 60, 32.0, _count)
    states = [count for count, _ in counts]
    assert states[1] - states[0] == states[2] - states[1] > 0
    stored = counts[-1][1]
    assert len(stored) == len(counts[0][1])
    assert any('"cursor"' in attrs for attrs in stored), "attributes are stored at all"
    assert not [a for a in stored if "next_photo_text" in a or "next_rotation_at" in a]


# -- The Art preview image announces a new picture at the poll that sees it ------


async def test_art_preview_writes_nothing_while_the_photo_stays(hass, rig):
    r = await _settled(hass, rig)
    entity_id, writes = _preview_writes(hass, r)
    before = hass.states.get(entity_id).state
    assert before != "unknown"
    drop = r.client._drop_art_preview_cache
    drop.reset_mock()
    await r.polls(20)
    await r.poll(fail=True)
    await r.poll()
    await r.poll(status="off")
    await r.poll(content=None, status="off")
    await r.poll()
    assert writes == []
    assert hass.states.get(entity_id).state == before
    drop.assert_not_called()


async def test_art_preview_writes_exactly_once_for_a_new_photo(hass, rig):
    r = await _settled(hass, rig)
    entity_id, writes = _preview_writes(hass, r)
    before = hass.states.get(entity_id).state
    await r.polls(3)
    drop = r.client._drop_art_preview_cache
    drop.reset_mock()
    await r.poll("MY_X")
    assert len(writes) == 1
    assert writes[0].state != before
    drop.assert_called_once()  # the next request must not get the old picture
    await r.polls(5, "MY_X")
    assert len(writes) == 1
    await r.poll("MY_A")
    assert len(writes) == 2


async def test_a_fetch_after_the_image_write_finds_the_new_id_on_the_media_player(hass, rig):
    """The preview reads the picture that the media player reports."""
    from homeassistant.const import EVENT_STATE_CHANGED
    from homeassistant.core import callback

    r = await _settled(hass, rig)
    image_id, _ = _preview_writes(hass, r)
    player_id = er.async_get(hass).async_get_entity_id("media_player", DOMAIN, r.entry.entry_id)
    seen = []

    async def _fetch():
        seen.append(hass.states.get(player_id).attributes["content_id"])

    @callback
    def _changed(event):
        if event.data["entity_id"] == image_id:
            # A browser asks after the state write, so in a later loop step. An
            # eager task would run before the media player writes its state.
            hass.async_create_task(_fetch(), eager_start=False)

    stop = hass.bus.async_listen(EVENT_STATE_CHANGED, _changed)
    await r.poll("MY_X")
    stop()
    assert seen == ["MY_X"]


async def test_art_preview_announces_with_the_media_player_disabled(hass, rig):
    r = await _settled(hass, rig, disabled=(("media_player", "{entry_id}"),))
    _, writes = _preview_writes(hass, r)
    await r.poll("MY_X")
    assert len(writes) == 1


async def _second_preview(hass, r):
    from custom_components.frame_curator import image

    add = MagicMock()
    await image.async_setup_entry(hass, r.entry, add)
    return add.call_args.args[0][0]


async def test_async_image_never_changes_image_last_updated(hass, rig):
    """Only a poll announces a picture: a fetch must not add a second change."""
    r = await _settled(hass, rig)
    entity = await _second_preview(hass, r)
    stamp = dt_util.utcnow()
    entity._last_content_id = "MY_A"
    entity._attr_image_last_updated = stamp
    r.client.async_get_current_art = AsyncMock(
        return_value={"content_id": "MY_OTHER", "image": None}
    )
    assert await entity.async_image() is None
    assert entity.image_last_updated == stamp
    assert entity._last_content_id == "MY_A"


async def test_art_preview_accepts_a_coordinator_without_data(hass, rig):
    """No poll has run yet: the coordinator counts as successful, without data."""
    r = await _settled(hass, rig)
    entity = await _second_preview(hass, r)
    entity._coordinator = r.coordinator
    with patch.object(r.coordinator, "data", None):
        assert r.coordinator.last_update_success is True
        assert entity._note_poll() is False
    assert entity.image_last_updated is None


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
        # 3.4.0: writes go through the generation guard; name the real one.
        real = args[1] if func is frame_store.guarded_write else func
        if "manual pick" in name or "shutdown" in name or real is frame_store.save_seen:
            calls.append(getattr(real, "__name__", repr(real)))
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


# -- final-review fix wave ------------------------------------------------------


async def test_tolerated_failures_every_5_minutes_do_not_hold_a_due_picture(hass, rig):
    """A stale poll is neutral for the session: it never restarts the minimum."""
    r = await rig(seen=("MY_A", 1800.0))  # due, once the session is 5 min old
    advanced_at = None
    for _ in range(3):
        for _ in range(8):
            await r.poll(r.frame.account.content_id)
        await r.poll(fail=True)  # one dropped socket per 5 minutes, tolerated
        assert r.coordinator.last_update_success is True
        await r.poll(r.frame.account.content_id)
        if advanced_at is None and r.selected():
            advanced_at = r.clock.now - 10_000.0
    # Session from the setup poll: stale at +270 s, the live poll at +300 s is due.
    assert advanced_at == 300
    assert r.selected() == ["MY_B"]


async def test_real_update_failure_ends_the_session(hass, rig):
    r = await rig(seen=("MY_A", 1800.0))
    await r.polls(7)  # +210 s
    await r.poll(fail=True)  # +240 s, tolerated: neutral
    await r.poll(fail=True)  # +270 s, the update fails: unreachable
    assert r.coordinator.last_update_success is False
    await r.poll()  # +300 s: a new session starts here
    assert r.frame.account.session_start == r.clock.now
    await r.polls(9)  # +570 s
    assert r.selected() == []
    await r.poll()  # +600 s: 5 minutes into the new session
    assert r.selected() == ["MY_B"]


async def test_art_mode_off_ends_the_session_and_the_minimum_reapplies(hass, rig):
    r = await rig(seen=("MY_A", 1800.0))
    await r.polls(5)
    await r.poll(None, "off")
    await r.poll()  # Art Mode back: a new session
    start = r.clock.now
    await r.polls(9)
    assert r.selected() == []
    await r.poll()
    assert r.clock.now - start == 300
    assert r.selected() == ["MY_B"]


def test_playlist_sensor_seen_attributes_are_not_recorded():
    from custom_components.frame_curator.sensor import FramePlaylistSensor

    assert {
        "seen_minutes", "rotates_in_minutes", "next_rotation_at"
    } <= FramePlaylistSensor._unrecorded_attributes


async def test_empty_playlist_never_spawns_an_advance(hass, rig):
    r = await rig(names=(), uploads={}, seen=("MY_A", 7200.0))
    entity_id = er.async_get(hass).async_get_entity_id(
        "sensor", DOMAIN, f"{r.entry.entry_id}_playlist"
    )
    with patch.object(type(r.frame), "_advance_seen", autospec=True) as advance:
        await r.polls(20)
    advance.assert_not_called()
    assert r.frame._advance_task is None
    assert hass.states.get(entity_id).attributes["rotates_in_minutes"] is None


def _poll_inside_save_playlist(hass, r, content):
    """Patch save_playlist so its first call runs one poll showing ``content``."""
    real = frame_store.save_playlist
    fired = []

    def _save(conn, playlist):
        if not fired:
            fired.append(True)
            asyncio.run_coroutine_threadsafe(r.poll(content, settle=False), hass.loop).result(5)
        return real(conn, playlist)

    return patch.object(frame_store, "save_playlist", _save), fired


async def test_poll_during_next_db_writes_is_not_a_manual_pick(hass, rig):
    r = await rig()
    await r.polls(3)
    patcher, fired = _poll_inside_save_playlist(hass, r, "MY_B")
    with patcher:
        await r.frame.next()
        await hass.async_block_till_done()
    assert fired
    assert r.selected() == ["MY_B"]
    assert r.frame.playlist().cursor == 1
    assert _shown(r.db) == ["b.jpg"], "recorded once, not again as a manual pick"
    assert (r.frame.account.content_id, r.frame.account.seen_seconds) == ("MY_B", 0)


async def test_poll_during_previous_db_writes_is_not_a_manual_pick(hass, rig):
    r = await rig(cursor=1, first="MY_B")
    await r.polls(3, "MY_B")
    patcher, fired = _poll_inside_save_playlist(hass, r, "MY_A")
    with patcher:
        await r.frame.previous()
        await hass.async_block_till_done()
    assert fired
    assert r.selected() == ["MY_A"]
    assert r.frame.playlist().cursor == 0
    assert _shown(r.db) == [], "Previous never records as shown"
    assert (r.frame.account.content_id, r.frame.account.seen_seconds) == ("MY_A", 0)


async def test_seen_time_saved_on_home_assistant_stop(hass, rig):
    from homeassistant.const import EVENT_HOMEASSISTANT_STOP

    ours: list[dict] = []
    bus_type = type(hass.bus)  # slotted: patch the class
    real_listen = bus_type.async_listen

    def _listen(bus, event_type, listener, *args, **kwargs):
        remove = real_listen(bus, event_type, listener, *args, **kwargs)
        if event_type != EVENT_HOMEASSISTANT_STOP or not getattr(
            listener, "__module__", ""
        ).startswith(PKG):
            return remove
        record = {"removed": False}
        ours.append(record)

        def _remove():
            record["removed"] = True
            remove()

        return _remove

    with patch.object(bus_type, "async_listen", _listen):
        r = await rig()
    assert len(ours) == 1, "the frame listens for the stop event"
    await r.polls(3)  # 90 s seen; the debounced save wrote 60 s
    assert _load_seen(r.db) == ("MY_A", 60.0)

    hass.bus.async_fire(EVENT_HOMEASSISTANT_STOP)
    await hass.async_block_till_done()
    assert _load_seen(r.db) == ("MY_A", 90.0)

    await hass.config_entries.async_unload(r.entry.entry_id)
    await hass.async_block_till_done()
    assert ours[0]["removed"] is True
