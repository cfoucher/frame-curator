"""The playlist-driven frame runtime: tick, next, previous, show now, fill, trim."""

from __future__ import annotations

import asyncio
import io
import json
import random
import sqlite3
import sys
import threading
from contextlib import closing
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import voluptuous as vol
from homeassistant.components import persistent_notification
from homeassistant.components.persistent_notification.const import UpdateType
from homeassistant.core import callback
from homeassistant.helpers import entity_registry as er
from PIL import Image
from samsungtvws.exceptions import ConnectionFailure, ResponseError
from websocket import WebSocketConnectionClosedException, WebSocketTimeoutException

import custom_components.frame_curator as api_init
from custom_components.frame_curator import frame_store
from custom_components.frame_curator.api import (
    SamsungFrameClient,
    UploadCircuitOpen,
    UploadTimeoutError,
)
from custom_components.frame_curator.cache import FrameCache
from custom_components.frame_curator.const import DOMAIN
from custom_components.frame_curator.frame_runtime import (
    TICK_DONE,
    TICK_GATED,
    TICK_UNKNOWN,
    FrameRuntime,
)
from custom_components.frame_curator.health import FrameHealth
from custom_components.frame_curator.library_runtime import LibraryRuntime
from custom_components.frame_curator.playlist import Playlist
from custom_components.frame_curator.replica import (
    ApplyResult,
    ensure_replica_schema,
)
from custom_components.frame_curator.rules import ERROR_EMPTY, picture_id
from custom_components.frame_curator.runtime import SamsungFrameRuntimeData
from custom_components.frame_curator.seen_time import SeenTimeAccount
from custom_components.frame_curator.share_client import SourceError
from custom_components.frame_curator.windows import WindowConfig
from tests.ha_helpers import MockConfigEntry

ROWS = [
    # name, tags, processed_at
    ("a.jpg", "nature, sky", "2026-01-01"),
    ("b.jpg", "nature", "2026-01-02"),
    ("c.jpg", "city", "2026-01-03"),
    ("d.jpg", "nature, city", "2026-01-04"),
]


def _jpeg() -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", (64, 36), "navy").save(buffer, "JPEG")
    return buffer.getvalue()


def _add_replica_row(path, name, tags, processed_at):
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.execute(
            "INSERT OR REPLACE INTO replica (name, tags, processed_at, file_size, sha256, revision) "
            "VALUES (?, ?, ?, ?, ?, 1)",
            (name, tags, processed_at, 4, None),
        )


@pytest.fixture
def replica_path(tmp_path):
    path = str(tmp_path / "library_replica.db")
    with closing(sqlite3.connect(path)) as conn, conn:
        ensure_replica_schema(conn)
    for row in ROWS:
        _add_replica_row(path, *row)
    return path


@pytest.fixture
def frame_db(tmp_path):
    path = str(tmp_path / "art_library_frame.db")
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.execute(
            "CREATE TABLE art_library (content_id TEXT PRIMARY KEY, created_at TIMESTAMP, "
            "last_displayed_at TIMESTAMP, on_tv INTEGER DEFAULT 0, is_favorite INTEGER DEFAULT 0, "
            "tags TEXT, category TEXT, source_file TEXT, deleted_at TIMESTAMP, "
            "width INTEGER, height INTEGER, name TEXT, crop_fp TEXT)"
        )
        conn.execute("PRAGMA user_version = 1")
    return path


@pytest.fixture
def tv():
    client = MagicMock(name="tv")
    client.health = FrameHealth()
    client.host = "frame.local"
    client.async_get_artmode_status = AsyncMock(return_value="on")
    client.async_select_content = AsyncMock(return_value=True)
    client.async_upload_image = AsyncMock(return_value="MY_NEW")
    client.async_delete_content = AsyncMock(side_effect=lambda ids, **kwargs: list(ids))
    client.async_reconcile_on_tv = AsyncMock(return_value=None)
    return client


@pytest.fixture
def library(tmp_path, replica_path):
    runtime = MagicMock(spec=LibraryRuntime)
    runtime.replica_path = replica_path
    runtime.cache = FrameCache(tmp_path / "cache")
    runtime.sync = MagicMock()
    runtime.client = MagicMock()
    runtime.client.download = AsyncMock(side_effect=SourceError("down"))
    runtime.saved_rotations = None
    return runtime


@pytest.fixture
async def frame(hass, tv, library, frame_db):
    entry = MockConfigEntry(domain=DOMAIN, data={"host": "frame.local"}, options={})
    entry.add_to_hass(hass)
    runtime = FrameRuntime(hass, entry, tv, library, frame_db, rng=random.Random(0))
    await runtime.async_load()
    entry.runtime_data = SamsungFrameRuntimeData(client=tv, frame=runtime)
    yield runtime
    await runtime.async_shutdown()


async def _set_playlist(frame, names, cursor):
    with closing(sqlite3.connect(frame.db_path)) as conn, conn:
        frame_store.save_playlist(conn, Playlist(list(names), cursor))
    await frame.async_load()


def _mark_uploaded(frame, name, content_id):
    with closing(sqlite3.connect(frame.db_path)) as conn, conn:
        conn.execute(
            "INSERT INTO art_library (content_id, created_at, on_tv, source_file, name) "
            "VALUES (?, '2026-01-01', 1, ?, ?)",
            (content_id, f"/media/frameart_cache/{name}", name),
        )


def _cache(library, name, data=b"jpeg"):
    library.cache.root.mkdir(parents=True, exist_ok=True)
    library.cache.path(name).write_bytes(data)


def _shown(frame):
    with closing(sqlite3.connect(frame.db_path)) as conn:
        return [row[0] for row in conn.execute("SELECT name FROM shown ORDER BY rowid")]


async def test_gated_tick_holds_cursor(hass, frame, tv):
    await _set_playlist(frame, ["a.jpg", "b.jpg", "c.jpg"], 0)
    _mark_uploaded(frame, "b.jpg", "MY_B")
    tv.async_get_artmode_status.return_value = "off"

    assert await frame.tick() == TICK_GATED
    await hass.async_block_till_done()

    assert frame.playlist() == Playlist(["a.jpg", "b.jpg", "c.jpg"], 0)
    assert _shown(frame) == []
    tv.async_select_content.assert_not_awaited()
    tv.async_upload_image.assert_not_awaited()


async def test_unknown_status_holds_the_cursor(hass, frame, tv):
    """3.3.0: no timer retry; a due rotation simply tries again at the next poll."""
    await _set_playlist(frame, ["a.jpg", "b.jpg"], 0)
    tv.async_get_artmode_status.return_value = None

    assert await frame.tick() == TICK_UNKNOWN

    assert frame.playlist().cursor == 0
    assert _shown(frame) == []
    tv.async_select_content.assert_not_awaited()


async def test_tick_selects_uploaded_without_upload(hass, frame, tv):
    await _set_playlist(frame, ["a.jpg", "b.jpg", "c.jpg"], 0)
    _mark_uploaded(frame, "b.jpg", "MY_B")

    assert await frame.tick() == TICK_DONE
    await hass.async_block_till_done()

    tv.async_select_content.assert_any_await("MY_B", "none")
    assert all(
        call.kwargs.get("select") is False for call in tv.async_upload_image.await_args_list
    )
    assert frame.playlist().cursor == 1
    assert _shown(frame) == ["b.jpg"]
    frame.library.sync.request_run.assert_called()


async def test_tick_uploads_from_cache_when_not_on_tv(hass, frame, tv, library):
    await _set_playlist(frame, ["a.jpg", "b.jpg"], 0)
    _cache(library, "b.jpg", b"B-BYTES")
    frame.fill_and_trim = AsyncMock()

    assert await frame.tick() == TICK_DONE

    tv.async_select_content.assert_not_awaited()
    tv.async_upload_image.assert_awaited_once()
    call = tv.async_upload_image.await_args
    assert call.args[0] == b"B-BYTES"
    assert call.kwargs["source_file"] == str(library.cache.path("b.jpg"))
    assert call.kwargs.get("select", True) is True
    assert frame.playlist().cursor == 1
    assert _shown(frame) == ["b.jpg"]


async def test_tick_fetches_into_cache_before_upload(hass, frame, tv, library):
    await _set_playlist(frame, ["a.jpg", "b.jpg"], 0)
    frame.fill_and_trim = AsyncMock()

    async def _download(kind, name, part, max_bytes=None):
        part.write_bytes(b"BBBB")
        return 4

    library.client.download = AsyncMock(side_effect=_download)

    assert await frame.tick() == TICK_DONE

    assert library.cache.path("b.jpg").read_bytes() == b"BBBB"
    assert tv.async_upload_image.await_args.args[0] == b"BBBB"
    assert frame.playlist().cursor == 1


async def test_tick_skips_unavailable_item(hass, frame, tv, library, caplog):
    await _set_playlist(frame, ["a.jpg", "b.jpg", "c.jpg"], 0)
    _cache(library, "c.jpg", b"C-BYTES")
    frame.fill_and_trim = AsyncMock()

    assert await frame.tick() == TICK_DONE

    library.client.download.assert_awaited()  # b was tried first
    assert tv.async_upload_image.await_args.args[0] == b"C-BYTES"
    assert frame.playlist().cursor == 2
    assert _shown(frame) == ["c.jpg"]
    assert sum("b.jpg" in record.getMessage() for record in caplog.records if record.levelname == "WARNING") == 1


async def test_tick_with_nothing_available_holds_cursor(hass, frame, tv, library):
    await _set_playlist(frame, ["a.jpg", "b.jpg", "c.jpg"], 0)
    frame.fill_and_trim = AsyncMock()

    assert await frame.tick() == TICK_DONE

    assert frame.playlist().cursor == 0
    assert _shown(frame) == []


async def test_rotation_excludes_holds_skips_and_cancellation(frame, tv, library):
    await _set_playlist(frame, ["a.jpg", "b.jpg"], 0)
    frame.fill_and_trim = AsyncMock()

    assert await frame.tick() == TICK_DONE  # No artwork could be fetched.
    tv.uploads_paused = True
    assert await frame.tick() == TICK_DONE  # No resident artwork.
    tv.uploads_paused = False
    _cache(library, "b.jpg", b"B")
    tv.async_get_artmode_status.return_value = "off"
    assert await frame.tick() == TICK_GATED
    tv.async_upload_image.assert_not_awaited()
    tv.async_get_artmode_status.return_value = "on"
    tv.async_upload_image.side_effect = asyncio.CancelledError
    with pytest.raises(asyncio.CancelledError):
        await frame.tick()
    assert tv.health.causes == set()

    tv.async_upload_image.side_effect = UploadTimeoutError
    assert await frame.show_now("b.jpg") is False
    assert tv.health.causes == set()
    assert await frame.show_now("b.jpg") is False
    assert tv.health.causes == {"rotation"}


async def test_rotation_excludes_single_item_and_previous_can_fail(frame, tv):
    await _set_playlist(frame, ["a.jpg"], 0)
    _mark_uploaded(frame, "a.jpg", "MY_A")
    frame.fill_and_trim = AsyncMock()
    tv.async_select_content.return_value = False

    for _ in range(2):
        await frame.previous()
    assert tv.health.causes == set()

    await _set_playlist(frame, ["a.jpg", "b.jpg"], 1)
    await frame.previous()
    assert tv.health.causes == set()
    await frame.previous()
    assert tv.health.causes == {"rotation"}
    assert tv.async_select_content.await_count == 4


async def test_oneoff_never_matches_library_item(hass, frame, tv, library):
    # A one-off upload (not from the frame cache) whose file is also called b.jpg.
    with closing(sqlite3.connect(frame.db_path)) as conn, conn:
        conn.execute(
            "INSERT INTO art_library (content_id, created_at, on_tv, source_file) "
            "VALUES ('MY_ONEOFF', '2026-01-01', 1, '/media/uploads/b.jpg')"
        )
    await _set_playlist(frame, ["a.jpg", "b.jpg"], 0)  # loading backfills names
    _cache(library, "b.jpg", b"B")
    frame.fill_and_trim = AsyncMock()

    with closing(sqlite3.connect(frame.db_path)) as conn:
        assert frame_store.uploaded_by_name(conn) == {"oneoff/MY_ONEOFF": "MY_ONEOFF"}
    assert await frame.tick() == TICK_DONE

    tv.async_select_content.assert_not_awaited()
    assert tv.async_upload_image.await_args.args[0] == b"B"
    assert frame.playlist().cursor == 1


async def test_shuffle_requests_fill(hass, frame):
    await _set_playlist(frame, ["a.jpg", "b.jpg", "c.jpg"], 0)
    frame.request_fill = MagicMock()

    await frame.shuffle()

    frame.request_fill.assert_called_once_with()


async def test_rule_change_requests_fill(hass, frame):
    frame.request_fill = MagicMock()

    assert await frame.set_rule("volcano") is not None
    frame.request_fill.assert_not_called()
    assert await frame.set_rule("nature") is None
    frame.request_fill.assert_called_once_with()


async def test_tv_drop_stops_skip_walk(hass, frame, tv, library):
    await _set_playlist(frame, ["a.jpg", "b.jpg", "c.jpg", "d.jpg"], 0)
    _mark_uploaded(frame, "b.jpg", "MY_B")
    _mark_uploaded(frame, "c.jpg", "MY_C")
    _cache(library, "d.jpg", b"D")
    tv.async_select_content.side_effect = ConnectionError("TV gone")
    frame.fill_and_trim = AsyncMock()

    assert await frame.tick() == TICK_DONE

    tv.async_select_content.assert_awaited_once_with("MY_B", "none")
    tv.async_upload_image.assert_not_awaited()
    assert frame.playlist().cursor == 0
    assert _shown(frame) == []


@pytest.mark.parametrize(
    "error",
    [
        WebSocketTimeoutException("timed out"),
        WebSocketConnectionClosedException("closed"),
        ConnectionFailure({"event": "ms.channel.timeOut"}),
    ],
    ids=["ws-timeout", "ws-closed", "channel-failure"],
)
async def test_websocket_timeout_stops_walk(hass, frame, tv, error):
    await _set_playlist(frame, ["a.jpg", "b.jpg", "c.jpg"], 0)
    _mark_uploaded(frame, "b.jpg", "MY_B")
    _mark_uploaded(frame, "c.jpg", "MY_C")
    tv.async_select_content.side_effect = error
    frame.fill_and_trim = AsyncMock()

    assert await frame.tick() == TICK_DONE

    tv.async_select_content.assert_awaited_once_with("MY_B", "none")
    assert frame.playlist().cursor == 0
    assert _shown(frame) == []


async def test_undecodable_image_is_skipped_not_frozen(hass, frame, tv, library, tmp_path):
    # The real client's upload: Pillow's error for a bad file is an OSError,
    # which must not be mistaken for a TV that stopped answering.
    real = await _client(hass, tmp_path)
    tv.async_upload_image = real.async_upload_image
    await _set_playlist(frame, ["a.jpg", "b.jpg", "c.jpg"], 0)
    _cache(library, "b.jpg", b"this is not an image")
    _cache(library, "c.jpg", _jpeg())
    frame.fill_and_trim = AsyncMock()
    state = _state(available=[])

    with patch.dict(sys.modules, {"samsungtvws": _fake_tv(state)}):
        assert await frame.tick() == TICK_DONE

    assert state["uploads"] == 1  # only c reached the TV
    assert state["selected"] == ["MY_NEW"]
    assert frame.playlist().cursor == 2
    assert _shown(frame) == ["c.jpg"]


async def test_cache_error_skips_item(hass, frame, tv, library, monkeypatch):
    await _set_playlist(frame, ["a.jpg", "b.jpg", "c.jpg"], 0)
    _mark_uploaded(frame, "c.jpg", "MY_C")
    real_has = library.cache.has

    def _has(name):
        if name == "b.jpg":
            raise PermissionError("cache disk unreadable")
        return real_has(name)

    monkeypatch.setattr(library.cache, "has", _has)
    frame.fill_and_trim = AsyncMock()

    assert await frame.tick() == TICK_DONE

    tv.async_select_content.assert_awaited_once_with("MY_C", "none")
    assert frame.playlist().cursor == 2
    assert _shown(frame) == ["c.jpg"]


async def test_skip_walk_capped_at_tv_window(hass, frame, tv, library):
    await _set_playlist(frame, ["a.jpg", "b.jpg", "c.jpg", "d.jpg", "e.jpg", "f.jpg"], 0)
    _cache(library, "f.jpg", b"F")  # 4 steps past b, beyond a TV window of 2
    frame.fill_and_trim = AsyncMock()
    frame.set_windows(WindowConfig(tv=2, ha=0, back=0))

    assert await frame.tick() == TICK_DONE

    tv.async_upload_image.assert_not_awaited()
    assert frame.playlist().cursor == 0
    assert _shown(frame) == []

    # With a window that reaches f, the same walk finds it.
    frame.set_windows(WindowConfig(tv=4, ha=0, back=0))
    assert await frame.tick() == TICK_DONE
    assert frame.playlist().cursor == 5
    assert _shown(frame) == ["f.jpg"]


async def test_empty_playlist_tick_is_noop(hass, frame, tv):
    assert frame.playlist() == Playlist([], -1)

    assert await frame.tick() == TICK_DONE
    await hass.async_block_till_done()

    tv.async_get_artmode_status.assert_not_awaited()
    tv.async_select_content.assert_not_awaited()
    tv.async_upload_image.assert_not_awaited()
    tv.async_delete_content.assert_not_awaited()


async def test_rule_no_match_keeps_playlist(hass, frame):
    await _set_playlist(frame, ["a.jpg", "b.jpg"], 1)

    error = await frame.set_rule("volcano")

    assert error == "No art matches 'volcano'. Rotation left unchanged."
    assert frame.playlist() == Playlist(["a.jpg", "b.jpg"], 1)
    assert await frame.set_rule("  ") == ERROR_EMPTY
    assert await frame.set_rule("-city") == "Group 1 needs at least one + tag or favorites."
    assert frame.playlist() == Playlist(["a.jpg", "b.jpg"], 1)
    assert frame.rule() == ""


async def test_rule_sets_membership_in_processed_order(hass, frame):
    assert await frame.set_rule("nature-city") is None

    assert frame.playlist() == Playlist(["a.jpg", "b.jpg"], 0)
    assert frame.rule() == "nature-city"
    frame.library.sync.request_run.assert_called()
    # Persisted: a fresh load sees the same state.
    await frame.async_load()
    assert frame.playlist() == Playlist(["a.jpg", "b.jpg"], 0)


async def test_rule_picture_exceptions_build_the_playlist(hass, frame):
    """3.4.0: +#id brings a picture in, -#id keeps one out, a stale ID is ignored."""
    rule = f"nature-city-#{picture_id('a.jpg')}, +#{picture_id('c.jpg').upper()}, -#ffffffff, +#eeeeeeee"
    assert await frame.set_rule(rule) is None

    assert frame.playlist().names == ["b.jpg", "c.jpg"]
    assert frame.rule() == rule


async def test_rule_only_picture_includes(hass, frame):
    assert await frame.set_rule(f"+#{picture_id('d.jpg')}, +#{picture_id('a.jpg')}") is None
    assert frame.playlist().names == ["a.jpg", "d.jpg"]


async def test_rule_excluding_every_match_is_no_match(hass, frame):
    rule = f"city, -#{picture_id('c.jpg')}, -#{picture_id('d.jpg')}"
    assert await frame.set_rule(rule) == f"No art matches '{rule}'. Rotation left unchanged."


async def test_a_refresh_in_flight_never_overwrites_a_newer_rule(hass, frame):
    """Astra review: a library refresh paused in its membership lookup for the
    old rule must not commit the old rule's playlist after set_rule finished."""
    assert await frame.set_rule("sky") is None
    assert frame.playlist().names == ["a.jpg"]
    original = frame._members
    paused, release = asyncio.Event(), asyncio.Event()

    async def members(rule):
        if rule == "sky" and not release.is_set():
            paused.set()
            await release.wait()
        return await original(rule)

    frame._members = members
    refresh = asyncio.ensure_future(frame.on_library_changed(ApplyResult(updated=["a.jpg"])))
    await asyncio.wait_for(paused.wait(), 5)
    switch = asyncio.ensure_future(frame.set_rule("city"))
    # Without serialisation the switch completes here, before the refresh resumes.
    await asyncio.wait({switch}, timeout=0.5)
    release.set()
    assert await asyncio.wait_for(switch, 5) is None
    await asyncio.wait_for(refresh, 5)
    assert frame.rule() == "city"
    assert sorted(frame.playlist().names) == ["c.jpg", "d.jpg"]
    with closing(sqlite3.connect(frame.db_path)) as conn:
        stored = frame_store.load_playlist(conn)
    assert sorted(stored.names) == ["c.jpg", "d.jpg"]


async def test_a_refresh_waiting_behind_set_rule_uses_the_new_rule(hass, frame):
    """The refresh reads the rule when it runs, not when it was asked for."""
    assert await frame.set_rule("sky") is None
    original = frame._members
    paused, release = asyncio.Event(), asyncio.Event()
    seen: list[str] = []

    async def members(rule):
        seen.append(rule)
        if rule == "city" and not release.is_set():
            paused.set()
            await release.wait()
        return await original(rule)

    frame._members = members
    switch = asyncio.ensure_future(frame.set_rule("city"))
    await asyncio.wait_for(paused.wait(), 5)
    refresh = asyncio.ensure_future(frame.on_library_changed(ApplyResult(updated=["c.jpg"])))
    await asyncio.wait({refresh}, timeout=0.2)
    release.set()
    assert await asyncio.wait_for(switch, 5) is None
    await asyncio.wait_for(refresh, 5)
    assert seen == ["city", "city"]
    assert sorted(frame.playlist().names) == ["c.jpg", "d.jpg"]


async def test_a_library_change_during_the_first_set_rule_is_not_lost(hass, frame, library):
    """Astra round 2: with no rule yet, a refresh used to return before taking
    the lock, so a picture added while the first set_rule held its membership
    snapshot was missed."""
    assert frame.rule() == ""
    original = frame._members
    paused, release = asyncio.Event(), asyncio.Event()

    async def members(rule):
        result = await original(rule)  # the snapshot, before the new picture
        if not release.is_set():
            paused.set()
            await release.wait()
        return result

    frame._members = members
    first = asyncio.ensure_future(frame.set_rule("sky"))
    await asyncio.wait_for(paused.wait(), 5)
    _add_replica_row(library.replica_path, "sky2.jpg", "sky", "2026-01-05")
    refresh = asyncio.ensure_future(frame.on_library_changed(ApplyResult(added=["sky2.jpg"])))
    await asyncio.wait({refresh}, timeout=0.2)
    release.set()
    assert await asyncio.wait_for(first, 5) is None
    await asyncio.wait_for(refresh, 5)
    assert sorted(frame.playlist().names) == ["a.jpg", "sky2.jpg"]


RULE_PATH_WRITES = {"save_playlist", "set_rule", "commit_rule", "save_seen"}


def _write_name(func, args) -> str:
    """The frame-DB write a _db call makes (3.4.0: through the generation guard)."""
    real = args[1] if func is frame_store.guarded_write else func
    return getattr(real, "__name__", repr(real))


async def test_rule_work_queued_at_unload_never_writes_after_it(hass, frame):
    """Astra round 2: a refresh holds the lock, a Switch waits behind it, and
    the frame unloads. Unload waits for the active work, and nothing writes
    the playlist or the rule once the runtime is closed."""
    assert await frame.set_rule("sky") is None
    original_members, original_db = frame._members, frame._db
    paused, release = asyncio.Event(), asyncio.Event()
    late: list[str] = []

    async def members(rule):
        if rule == "sky" and not release.is_set():
            paused.set()
            await release.wait()
        return await original_members(rule)

    async def db(func, *args):
        name = _write_name(func, args)
        if frame._closed and name in RULE_PATH_WRITES - {"save_seen"}:
            late.append(name)
        return await original_db(func, *args)

    frame._members, frame._db = members, db
    refresh = asyncio.ensure_future(frame.on_library_changed(ApplyResult(updated=["a.jpg"])))
    await asyncio.wait_for(paused.wait(), 5)
    switch = asyncio.ensure_future(frame.set_rule("city"))
    await asyncio.sleep(0)
    shutdown = asyncio.ensure_future(frame.async_shutdown())
    done, _ = await asyncio.wait({shutdown}, timeout=0.2)
    assert not done, "unload waits for the rule work in progress"
    release.set()
    await asyncio.wait_for(shutdown, 5)
    assert switch.done(), "the queued Switch was settled before unload returned"
    assert await switch is not None, "the queued Switch is refused, not applied"
    await asyncio.wait_for(refresh, 5)
    await hass.async_block_till_done()
    assert late == []
    assert frame.rule() == "sky"


async def test_a_write_still_running_after_a_timed_out_unload_is_the_last_one(hass, frame):
    """Astra round 3: the unload's drain times out while set_rule's own DB
    write is held. Once released, nothing else writes: not the playlist, not
    the pending-rule clean-up."""
    import threading

    from custom_components.frame_curator import frame_runtime

    assert await frame.set_rule("sky") is None
    original_db = frame._db
    held, release = asyncio.Event(), threading.Event()
    after_unload: list[str] = []
    unloaded = False

    async def db(func, *args):
        name = _write_name(func, args)
        if unloaded and name in RULE_PATH_WRITES:
            after_unload.append(name)
        # 3.4.0 round 4: the rule, playlist and clean-up are one commit.
        if func is frame_store.commit_rule and not release.is_set():
            held.set()
            await hass.async_add_executor_job(release.wait, 5)
        return await original_db(func, *args)

    frame._db = db
    switch = asyncio.ensure_future(frame.set_rule("city"))
    await asyncio.wait_for(held.wait(), 5)
    with patch.object(frame_runtime, "RULE_DRAIN_SECONDS", 0.2):
        await asyncio.wait_for(frame.async_shutdown(), 5)
    unloaded = True
    assert not switch.done(), "the held write is still running"
    release.set()
    await asyncio.wait_for(switch, 5)
    await hass.async_block_till_done()
    assert after_unload == []


def _stored(db_path) -> tuple[str, list[str]]:
    """(rule, playlist names) as SQLite holds them, through a fresh connection."""
    with closing(sqlite3.connect(db_path)) as conn:
        return frame_store.get_rule(conn), list(frame_store.load_playlist(conn).names)


async def test_cancelled_refresh_cannot_overwrite_switch(hass, frame, monkeypatch):
    from custom_components.frame_curator.database import sqlite_connection

    frame.request_fill = MagicMock()
    assert await frame.set_rule("sky") is None
    _add_replica_row(frame.library.replica_path, "sea.jpg", "sky", "2026-01-05")
    original_db = frame._db
    entered, finished, release = asyncio.Event(), asyncio.Event(), threading.Event()

    async def delay_refresh(func, *args):
        if func is not frame_store.commit_rule or args[1] is not None:
            return await original_db(func, *args)

        def job():
            try:
                hass.loop.call_soon_threadsafe(entered.set)
                assert release.wait(10)
                with sqlite_connection(frame.db_path) as conn:
                    return func(conn, *args)
            finally:
                # Even if its asyncio Future was cancelled, wait for SQLite.
                hass.loop.call_soon_threadsafe(finished.set)

        return await hass.async_add_executor_job(job)

    monkeypatch.setattr(frame, "_db", delay_refresh)
    refresh = asyncio.create_task(frame.on_library_changed(ApplyResult()))
    await asyncio.wait_for(entered.wait(), 5)
    refresh.cancel()
    switch = asyncio.create_task(frame.set_rule("city"))
    try:
        # Give the Switch the chance to commit ahead of the cancelled executor.
        await asyncio.wait({switch}, timeout=0.3)
    finally:
        release.set()
    with pytest.raises(asyncio.CancelledError):
        await refresh
    await asyncio.wait_for(finished.wait(), 5)
    assert await switch is None
    await hass.async_block_till_done()
    assert _stored(frame.db_path) == (frame.rule(), frame.playlist().names)
    assert frame.rule() == "city"
    assert set(frame.playlist().names) == {"c.jpg", "d.jpg"}


async def test_cancelled_switch_publishes_before_queued_refresh(hass, frame, monkeypatch):
    frame.request_fill = MagicMock()
    assert await frame.set_rule("sky") is None
    save = frame_store.save_playlist
    entered, release = asyncio.Event(), threading.Event()

    def delayed(conn, playlist):
        save(conn, playlist)
        hass.loop.call_soon_threadsafe(entered.set)
        assert release.wait(10)

    monkeypatch.setattr(frame_store, "save_playlist", delayed)
    switch = asyncio.create_task(frame.set_rule("city"))
    try:
        await asyncio.wait_for(entered.wait(), 5)
        switch.cancel()
        with pytest.raises(asyncio.CancelledError):
            await switch
        assert (frame.rule(), frame.playlist().names) == _stored(frame.db_path) == ("sky", ["a.jpg"])
        refresh = asyncio.create_task(frame.on_library_changed(ApplyResult()))
    finally:
        release.set()
    assert await refresh is None
    assert (frame.rule(), frame.playlist().names) == _stored(frame.db_path) == ("city", ["c.jpg", "d.jpg"])


async def test_busy_switch_keeps_committed_playlist_for_next_move(frame):
    frame.request_fill = MagicMock()
    assert await frame.set_rule("city") is None
    with closing(sqlite3.connect(frame.db_path)) as other:
        other.execute("BEGIN IMMEDIATE")
        error = await frame.set_rule("nature")
    assert error and "locked" in error
    assert (frame.rule(), frame.playlist()) == ("city", Playlist(["c.jpg", "d.jpg"], 0))
    await frame.move_to_end("c.jpg")
    assert frame.playlist() == Playlist(["d.jpg", "c.jpg"], 1)
    assert _stored(frame.db_path) == ("city", ["d.jpg", "c.jpg"])


@pytest.mark.parametrize("action,args", [
    ("next", ()), ("previous", ()), ("tick", ()), ("show_now", ("c.jpg",)),
    ("move", ("c.jpg", 1)), ("move_to_end", ("c.jpg",)), ("play_next", ("d.jpg",)),
    ("shuffle", ()), ("toggle_favorite", ("c.jpg",)),
])
async def test_failed_playlist_transaction_never_publishes(frame, action, args):
    frame.request_fill = MagicMock()
    assert await frame.set_rule("city") is None
    for name in ("c", "d"):
        _mark_uploaded(frame, f"{name}.jpg", name)
    before = frame.playlist()
    with closing(sqlite3.connect(frame.db_path)) as conn, conn:
        conn.execute("CREATE TRIGGER refuse BEFORE INSERT ON playlist "
                     "BEGIN SELECT RAISE(ABORT, 'write refused'); END")
    notified = []
    frame.async_add_listener(lambda: notified.append(frame.playlist()))
    with pytest.raises(sqlite3.IntegrityError, match="write refused"):
        await getattr(frame, action)(*args)
    assert frame.playlist() == before
    assert not notified
    with closing(sqlite3.connect(frame.db_path)) as conn:
        assert frame_store.load_playlist(conn) == before
        assert not frame_store.last_shown(conn)
        assert not frame_store.favorites(conn)


async def test_shown_time_is_display_acknowledgement_before_delayed_save(hass, frame, monkeypatch):
    from custom_components.frame_curator import frame_runtime

    await _set_playlist(frame, ["a.jpg", "b.jpg"], 0)
    for name in ("a", "b"):
        _mark_uploaded(frame, f"{name}.jpg", name)
    frame.request_fill = MagicMock()
    first, second = (datetime(2026, 1, day, tzinfo=UTC) for day in (1, 2))
    clock = MagicMock()
    clock.utcnow.return_value = first
    monkeypatch.setattr(frame_runtime, "dt_util", clock)
    save = frame_store.save_playlist
    entered, release = asyncio.Event(), threading.Event()

    def slow_save(conn, playlist):
        hass.loop.call_soon_threadsafe(entered.set)
        assert release.wait(10)
        save(conn, playlist)

    monkeypatch.setattr(frame_store, "save_playlist", slow_save)
    a = asyncio.create_task(frame.show_now("a.jpg"))
    try:
        await asyncio.wait_for(entered.wait(), 5)
        clock.utcnow.return_value = second
        b = asyncio.create_task(frame.show_now("b.jpg"))
    finally:
        release.set()
    assert await a and await b
    with closing(sqlite3.connect(frame.db_path)) as conn:
        assert conn.execute("SELECT name, shown_at FROM shown ORDER BY rowid").fetchall() == [
            ("a.jpg", first.isoformat()), ("b.jpg", second.isoformat())
        ]


@pytest.mark.parametrize("bad", ["invalid", "", None])
async def test_malformed_generation_refuses_claim_and_old_writer(frame, bad):
    assert await frame.set_rule("sky") is None
    with closing(sqlite3.connect(frame.db_path)) as conn, conn:
        conn.execute("UPDATE frame_state SET value = ? WHERE key = 'generation'", (bad,))
    with pytest.raises((TypeError, ValueError)):
        await frame.async_load()
    assert await frame.set_rule("city") is not None
    assert _stored(frame.db_path) == ("sky", ["a.jpg"])


async def test_a_retired_runtimes_late_write_never_overwrites_its_replacement(
    hass, frame, tv, library
):
    """Astra round 4: the old runtime's set_rule job is already in the
    executor when its unload times out. The replacement applies its own rule;
    the old job, released afterwards, must write nothing."""
    import threading

    from custom_components.frame_curator import frame_runtime

    assert await frame.set_rule("nature") is None
    real_db = frame._db
    entered, release = asyncio.Event(), threading.Event()
    loop = asyncio.get_running_loop()

    async def held_db(func, *args):
        # The old runtime's rule commit: held inside the executor job, after
        # every check on the event loop has passed.
        if getattr(func, "__name__", "") in {"commit_rule", "set_rule"}:
            def _job(conn_func=func):
                loop.call_soon_threadsafe(entered.set)
                release.wait(10)
                return conn_func

            await hass.async_add_executor_job(_job)
        return await real_db(func, *args)

    frame._db = held_db
    old_switch = asyncio.ensure_future(frame.set_rule("city"))
    await asyncio.wait_for(entered.wait(), 5)
    with patch.object(frame_runtime, "RULE_DRAIN_SECONDS", 0.2):
        await asyncio.wait_for(frame.async_shutdown(), 5)

    replacement = FrameRuntime(hass, frame.entry, tv, library, frame.db_path, rng=random.Random(1))
    await replacement.async_load()
    try:
        assert await replacement.set_rule("sky") is None
        assert _stored(frame.db_path) == ("sky", ["a.jpg"])
        release.set()
        result = await asyncio.wait_for(old_switch, 5)
        await hass.async_block_till_done()
        assert result == frame_runtime.ERROR_CLOSED, "the retired runtime's Switch reports that it was not applied"
        assert _stored(frame.db_path) == ("sky", ["a.jpg"]), "the replacement's rule and playlist intact"
    finally:
        release.set()
        await replacement.async_shutdown()


async def test_a_switch_cut_off_by_unload_is_all_or_nothing_and_says_so(hass, frame, monkeypatch):
    """Astra round 4: the save lock is held, set_rule starts, unload begins,
    the lock is released and unload drains. The rule and its playlist are
    either both stored (and None returned) or neither (and an error)."""
    assert await frame.set_rule("sky") is None
    assert _stored(frame.db_path) == ("sky", ["a.jpg"])
    lock = frame._save_lock
    acquire = lock.acquire
    switch_waiting = asyncio.Event()
    unload_waiting = asyncio.Event()

    async def observe_wait():
        (unload_waiting if frame._closed else switch_waiting).set()
        return await acquire()

    await acquire()
    monkeypatch.setattr(lock, "acquire", observe_wait)
    try:
        switch = asyncio.create_task(frame.set_rule("city"))
        await asyncio.wait_for(switch_waiting.wait(), 5)
        shutdown = asyncio.create_task(frame.async_shutdown())
        await asyncio.wait_for(unload_waiting.wait(), 5)
    finally:
        lock.release()
    await asyncio.wait_for(shutdown, 15)
    result = await asyncio.wait_for(switch, 5)
    # The unload began before the commit: nothing is stored, and Switch says so.
    from custom_components.frame_curator.frame_runtime import ERROR_CLOSED

    assert result == ERROR_CLOSED
    assert _stored(frame.db_path) == ("sky", ["a.jpg"])


async def test_a_retired_runtimes_other_writes_are_dropped_too(hass, frame, tv, library):
    """Playlist saves (including shuffle and cursor changes),
    the seen-time save, Auto Shuffle and favourites: nothing from a runtime a
    newer one replaced reaches the frame DB."""
    assert await frame.set_rule("nature") is None
    replacement = FrameRuntime(hass, frame.entry, tv, library, frame.db_path, rng=random.Random(1))
    await replacement.async_load()
    try:
        assert await replacement.set_rule("city") is None
        stored = _stored(frame.db_path)
        with closing(sqlite3.connect(frame.db_path)) as conn:
            seen_before = frame_store.load_seen(conn)
            shuffle_before = frame_store.get_auto_shuffle(conn)
            favourites_before = frame_store.favorites(conn)
        before = frame.playlist()
        with pytest.raises(frame_store.StaleGeneration):
            await frame.shuffle()
        with pytest.raises(frame_store.StaleGeneration):
            await frame.move_to_end(before.names[0])
        assert frame.playlist() == before
        frame._account = SeenTimeAccount("MY_RETIRED", 123.0)
        await frame._save_seen()
        with pytest.raises(frame_store.StaleGeneration):
            await frame.set_auto_shuffle(not shuffle_before)
        with pytest.raises(frame_store.StaleGeneration):
            await frame.toggle_favorite("a.jpg")
        assert _stored(frame.db_path) == stored
        with closing(sqlite3.connect(frame.db_path)) as conn:
            assert frame_store.load_seen(conn) == seen_before
            assert frame_store.get_auto_shuffle(conn) == shuffle_before
            assert frame_store.favorites(conn) == favourites_before
    finally:
        await replacement.async_shutdown()


def test_guarded_write_commits_only_for_the_current_generation(tmp_path):
    path = str(tmp_path / "frame.db")
    with closing(sqlite3.connect(path)) as conn, conn:
        frame_store.ensure_frame_schema(conn)
    with closing(sqlite3.connect(path)) as conn, conn:
        first = frame_store.claim_generation(conn)
    with closing(sqlite3.connect(path)) as conn, conn:
        second = frame_store.claim_generation(conn)
    assert second == first + 1
    with closing(sqlite3.connect(path)) as conn, conn:
        frame_store.commit_rule(conn, second, "sky", Playlist(["a.jpg"], 0), clear_pending=True)
    with closing(sqlite3.connect(path)) as conn, conn, pytest.raises(frame_store.StaleGeneration):
        frame_store.commit_rule(conn, first, "city", Playlist(["c.jpg"], 0), clear_pending=True)
    with closing(sqlite3.connect(path)) as conn, conn, pytest.raises(frame_store.StaleGeneration):
        frame_store.guarded_write(conn, first, frame_store.save_seen, "MY_X", 5.0)
    assert _stored(path) == ("sky", ["a.jpg"])
    with closing(sqlite3.connect(path)) as conn:
        assert frame_store.load_seen(conn) == (None, 0.0)


async def test_no_match_error_shortens_a_long_rule(hass, frame):
    """A several-kB rule must not reach the flash, warning box and notification whole."""
    rule = "volcano, " + ", ".join(f"-#{i:08x}" for i in range(200))
    assert len(rule) > 2000
    error = await frame.set_rule(rule)
    assert error is not None
    assert error.startswith("No art matches '" + rule[:100])
    assert error.endswith("…'. Rotation left unchanged.")
    shown = error[len("No art matches '") : -len("'. Rotation left unchanged.")]
    assert len(shown) == 120
    assert len(error) < 200
    assert frame.rule() != rule  # refused, as before


async def test_rule_favorites_uses_this_frames_favourites(hass, frame):
    assert await frame.toggle_favorite("c.jpg") is True

    assert await frame.set_rule("favorites, sky") is None

    assert frame.playlist().names == ["a.jpg", "c.jpg"]


def _seen(frame):
    with closing(sqlite3.connect(frame.db_path)) as conn:
        return frame_store.load_seen(conn)


async def test_next_records_shown_and_resets_seen_time(hass, frame, tv):
    await _set_playlist(frame, ["a.jpg", "b.jpg", "c.jpg"], 0)
    _mark_uploaded(frame, "b.jpg", "MY_B")
    frame.fill_and_trim = AsyncMock()

    await frame.next()
    await hass.async_block_till_done()

    assert frame.playlist().cursor == 1
    assert _shown(frame) == ["b.jpg"]
    assert (frame.account.content_id, frame.account.seen_seconds) == ("MY_B", 0)
    assert _seen(frame) == ("MY_B", 0.0)
    frame.fill_and_trim.assert_awaited()


async def test_tick_times_the_shown_picture_from_zero(hass, frame, tv):
    """Final review: tick() goes through _displayed like every other display."""
    await _set_playlist(frame, ["a.jpg", "b.jpg", "c.jpg"], 0)
    _mark_uploaded(frame, "b.jpg", "MY_B")
    frame.fill_and_trim = AsyncMock()
    frame.account.reset("MY_A")
    frame.account.seen_seconds = 500.0

    assert await frame.tick() == TICK_DONE
    await hass.async_block_till_done()

    assert (frame.account.content_id, frame.account.seen_seconds) == ("MY_B", 0)
    assert _seen(frame) == ("MY_B", 0.0)


async def test_next_is_gated_too(hass, frame, tv):
    await _set_playlist(frame, ["a.jpg", "b.jpg"], 0)
    tv.async_get_artmode_status.return_value = "off"

    await frame.next()

    assert frame.playlist().cursor == 0
    assert _shown(frame) == []


async def test_previous_uses_back_buffer(hass, frame, tv):
    await _set_playlist(frame, ["a.jpg", "b.jpg", "c.jpg"], 2)
    _mark_uploaded(frame, "a.jpg", "MY_A")
    _mark_uploaded(frame, "b.jpg", "MY_B")
    frame.fill_and_trim = AsyncMock()

    await frame.previous()
    await hass.async_block_till_done()

    tv.async_select_content.assert_awaited_once_with("MY_B", "none")
    tv.async_upload_image.assert_not_awaited()
    assert frame.playlist().cursor == 1
    assert _shown(frame) == []
    assert (frame.account.content_id, frame.account.seen_seconds) == ("MY_B", 0)


async def test_show_now_moves_cursor_to_playlist_item(hass, frame, tv, library):
    """Show now on a playlist item recentres the rotation on it."""
    await _set_playlist(frame, ["a.jpg", "b.jpg", "c.jpg", "d.jpg"], 0)
    _mark_uploaded(frame, "c.jpg", "MY_C")
    _mark_uploaded(frame, "d.jpg", "MY_D")
    frame.fill_and_trim = AsyncMock()

    assert await frame.show_now("c.jpg") is True
    await hass.async_block_till_done()

    tv.async_select_content.assert_awaited_once_with("MY_C", "none")
    assert frame.playlist() == Playlist(["a.jpg", "b.jpg", "c.jpg", "d.jpg"], 2)
    assert _shown(frame) == ["c.jpg"]
    assert (frame.account.content_id, frame.account.seen_seconds) == ("MY_C", 0)
    frame.fill_and_trim.assert_awaited()
    frame.library.sync.request_run.assert_called()

    # The next tick shows the item after it.
    assert await frame.tick() == TICK_DONE
    tv.async_select_content.assert_awaited_with("MY_D", "none")
    assert frame.playlist().cursor == 3
    assert _shown(frame) == ["c.jpg", "d.jpg"]


async def test_show_now_outside_playlist_keeps_cursor(hass, frame, tv, library):
    await _set_playlist(frame, ["a.jpg", "b.jpg"], 0)
    _cache(library, "d.jpg", b"D")
    frame.fill_and_trim = AsyncMock()

    assert await frame.show_now("d.jpg") is True
    await hass.async_block_till_done()

    assert tv.async_upload_image.await_args.args[0] == b"D"
    assert frame.playlist() == Playlist(["a.jpg", "b.jpg"], 0)
    assert _shown(frame) == []
    # A full interval for the item shown now (the upload's new content ID).
    assert (frame.account.content_id, frame.account.seen_seconds) == ("MY_NEW", 0)
    frame.fill_and_trim.assert_awaited()


async def test_show_now_gated_or_failed_keeps_seen_time(hass, frame, tv, library):
    await _set_playlist(frame, ["a.jpg", "b.jpg"], 0)
    frame.account.reset("MY_A")
    frame.account.seen_seconds = 120.0
    tv.async_get_artmode_status.return_value = "off"
    assert await frame.show_now("b.jpg") is False
    tv.async_get_artmode_status.return_value = "on"
    # b.jpg is neither on the TV nor cached, and the fetch fails.
    assert await frame.show_now("b.jpg") is False
    assert frame.playlist().cursor == 0
    assert (frame.account.content_id, frame.account.seen_seconds) == ("MY_A", 120.0)


async def test_fill_and_trim_follow_plan(hass, frame, tv, library):
    await _set_playlist(frame, ["a.jpg", "b.jpg", "c.jpg", "d.jpg"], 0)
    frame.set_windows(WindowConfig(tv=1, ha=0, back=0))
    _mark_uploaded(frame, "a.jpg", "MY_A")  # current: kept
    _mark_uploaded(frame, "x.jpg", "MY_X")  # one-off: trimmed
    _mark_uploaded(frame, "f.jpg", "MY_F")  # favourite: kept
    _mark_uploaded(frame, "c.jpg", "MY_C")  # already shown, outside window: trimmed
    await frame.toggle_favorite("f.jpg")
    _cache(library, "b.jpg", b"B")

    def upload(*args, **kwargs):
        _mark_uploaded(frame, "b.jpg", "MY_B")
        return "MY_B"

    tv.async_upload_image.side_effect = upload
    await frame.fill_and_trim()

    tv.async_reconcile_on_tv.assert_awaited_once()
    tv.async_upload_image.assert_awaited_once()
    call = tv.async_upload_image.await_args
    assert call.args[0] == b"B"
    assert call.kwargs["select"] is False
    assert call.kwargs["source_file"] == str(library.cache.path("b.jpg"))
    tv.async_delete_content.assert_awaited_once()
    assert tv.async_delete_content.await_args.args == (["MY_C", "MY_X"],)
    tv.async_select_content.assert_not_awaited()
    assert frame.playlist().cursor == 0


async def test_trim_keeps_fallback_when_cursor_moves_during_fill(frame, tv, library):
    await _set_playlist(frame, _SIX, 0)
    frame.set_windows(WindowConfig(tv=1, ha=0, back=0))
    _mark_uploaded(frame, "a.jpg", "MY_A")
    _mark_uploaded(frame, "c.jpg", "MY_C")
    _cache(library, "b.jpg", b"B")

    async def upload(*args, **kwargs):
        _mark_uploaded(frame, "b.jpg", "MY_B")
        await _set_playlist(frame, _SIX, 2)  # Now the window needs D.
        return "MY_B"

    tv.async_upload_image.side_effect = upload
    await frame.fill_and_trim()
    tv.async_delete_content.assert_not_awaited()


async def test_trim_batches_deletes(hass, frame, tv, library):
    """Trim deletes in batches of 20 and stops when the TV becomes unreachable."""
    await _set_playlist(frame, ["a.jpg"], 0)
    frame.set_windows(WindowConfig(tv=1, ha=0, back=0))
    _mark_uploaded(frame, "a.jpg", "MY_A")
    for i in range(45):
        _mark_uploaded(frame, f"x{i:02d}.jpg", f"MY_X{i:02d}")

    await frame.fill_and_trim()

    batches = [call.args[0] for call in tv.async_delete_content.await_args_list]
    assert [len(batch) for batch in batches] == [20, 20, 5]
    assert sorted(cid for batch in batches for cid in batch) == [
        f"MY_X{i:02d}" for i in range(45)
    ]

    # A TV-unreachable error stops the trim; a per-batch error does not.
    tv.async_delete_content.reset_mock()
    tv.async_delete_content.side_effect = [ValueError("one bad batch"), OSError("gone"), []]
    await frame.fill_and_trim()
    assert tv.async_delete_content.await_count == 2


async def test_fill_needs_art_mode(hass, frame, tv, library):
    await _set_playlist(frame, ["a.jpg", "b.jpg"], 0)
    _cache(library, "b.jpg", b"B")
    tv.async_get_artmode_status.return_value = "off"

    await frame.fill_and_trim()

    tv.async_upload_image.assert_not_awaited()
    tv.async_delete_content.assert_not_awaited()


async def test_library_change_appends_new_matches(hass, frame, replica_path):
    assert await frame.set_rule("nature") is None
    await _set_playlist(frame, ["b.jpg", "a.jpg", "d.jpg"], 1)
    frame.library.sync.request_run.reset_mock()
    _add_replica_row(replica_path, "e.jpg", "nature", "2026-02-01")
    _add_replica_row(replica_path, "c.jpg", "city, nature", "2026-01-03")

    await frame.on_library_changed(ApplyResult(added=["e.jpg"], updated=["c.jpg"]))

    assert frame.playlist() == Playlist(["b.jpg", "a.jpg", "d.jpg", "c.jpg", "e.jpg"], 1)
    frame.library.sync.request_run.assert_called()


async def test_library_change_without_rule_keeps_playlist(hass, frame):
    await _set_playlist(frame, ["a.jpg"], 0)

    await frame.on_library_changed(ApplyResult(added=["e.jpg"]))

    assert frame.playlist() == Playlist(["a.jpg"], 0)


async def test_readable_rule_is_none_before_load(hass, frame, tv, library):
    fresh = FrameRuntime(hass, frame.entry, tv, library, frame.db_path)
    assert fresh.readable_rule() is None


async def test_readable_rule_is_known_after_a_restart(hass, frame, tv, library, replica_path):
    _add_replica_row(replica_path, "deco.jpg", "art-deco", "2026-03-01")
    assert await frame.set_rule("art-deco") is None
    await frame.async_shutdown()

    second = FrameRuntime(hass, frame.entry, tv, library, frame.db_path)
    await second.async_load()
    try:
        assert second.rule() == "art-deco"
        assert second.readable_rule() == "art-deco"
    finally:
        await second.async_shutdown()


async def test_readable_rule_falls_back_when_replica_cannot_be_read(hass, frame, tv, library, tmp_path):
    assert await frame.set_rule("nature-city") is None
    await frame.async_shutdown()
    library.replica_path = str(tmp_path / "missing" / "replica.db")

    second = FrameRuntime(hass, frame.entry, tv, library, frame.db_path)
    await second.async_load()
    try:
        assert second.rule() == "nature-city"
        assert second.readable_rule() is None
    finally:
        await second.async_shutdown()


@pytest.mark.parametrize("refused_edit", [False, True], ids=["direct", "after-refused-rule"])
async def test_readable_rule_follows_a_library_change_that_matches_nothing(frame, tv, replica_path, refused_edit):
    # A fill from set_rule can also notify listeners. Keep the TV out of Art
    # Mode so this test observes only notifications from library changes.
    tv.async_get_artmode_status.return_value = "off"
    _add_replica_row(replica_path, "deco.jpg", "art, gilt", "2026-03-01")
    assert await frame.set_rule("art-deco+gilt") is None
    assert frame.readable_rule() == "art - deco + gilt"
    before = frame.playlist()
    heard = []
    frame.async_add_listener(lambda: heard.append(frame.readable_rule()))

    # The tag is now "art-deco", and no picture has "gilt".
    _add_replica_row(replica_path, "deco.jpg", "art-deco", "2026-03-01")
    if refused_edit:
        assert await frame.set_rule("does not exist") is not None
        assert frame.readable_rule() == "art-deco + gilt"
        assert heard == []
    assert await frame.on_library_changed(ApplyResult(updated=["deco.jpg"])) is None
    assert frame.playlist() == before
    assert frame.rule() == "art-deco+gilt"
    assert frame.readable_rule() == "art-deco + gilt"
    assert heard == ["art-deco + gilt"]

    assert await frame.on_library_changed(ApplyResult(updated=["deco.jpg"])) is None
    assert heard == ["art-deco + gilt"]


async def test_playlist_mutators_save_and_request_sync(hass, frame):
    await _set_playlist(frame, ["a.jpg", "b.jpg", "c.jpg", "d.jpg"], 0)

    await frame.play_next("d.jpg")
    assert frame.playlist() == Playlist(["a.jpg", "d.jpg", "b.jpg", "c.jpg"], 0)
    await frame.move_to_end("d.jpg")
    assert frame.playlist() == Playlist(["a.jpg", "b.jpg", "c.jpg", "d.jpg"], 0)
    await frame.move("c.jpg", 0)
    assert frame.playlist() == Playlist(["c.jpg", "a.jpg", "b.jpg", "d.jpg"], 1)
    await frame.shuffle()
    assert frame.playlist().names[0] == "a.jpg"
    assert frame.library.sync.request_run.call_count == 4
    with pytest.raises(ValueError):
        await frame.move("zzz.jpg", 0)

    saved = frame.playlist()
    await frame.async_load()
    assert frame.playlist() == saved


async def test_playlist_view_is_a_copy(hass, frame):
    await _set_playlist(frame, ["a.jpg"], 0)
    frame.playlist().names.append("b.jpg")
    assert frame.playlist().names == ["a.jpg"]


# -- frame entry setup and actions ---------------------------------------------


async def test_frame_setup_loads_playlist_before_registering(hass, tmp_path, library_loaded):
    entry = MockConfigEntry(domain=DOMAIN, data={"host": "frame.local", "token": "SAVED"})
    entry.add_to_hass(hass)
    db_path = tmp_path / "frame_curator" / f"art_library_{entry.entry_id}.db"
    db_path.parent.mkdir(parents=True)
    with closing(sqlite3.connect(db_path)) as conn, conn:
        frame_store.ensure_frame_schema(conn)
        frame_store.save_playlist(conn, Playlist(["a.jpg", "b.jpg"], 1))
    client = MagicMock()
    client.token = "SAVED"
    client.async_initialize_database = AsyncMock()
    client.async_connect_and_pair = AsyncMock()
    client.async_disconnect = AsyncMock()
    seen = []
    library_loaded.register_frame.side_effect = lambda entry_id, view: seen.append(
        (entry_id, view.playlist())
    )

    with (
        patch.object(hass.config, "path", side_effect=lambda *parts: str(tmp_path.joinpath(*parts))),
        patch(
            "custom_components.frame_curator.api.SamsungFrameClient",
            return_value=client,
        ),
        patch.object(hass.config_entries, "async_forward_entry_setups", AsyncMock()),
    ):
        assert await api_init.async_setup_entry(hass, entry)

    assert seen == [(entry.entry_id, Playlist(["a.jpg", "b.jpg"], 1))]
    assert entry.runtime_data.frame is not None
    library_loaded.sync.request_run.assert_called()

    with patch.object(hass.config_entries, "async_unload_platforms", AsyncMock(return_value=True)):
        assert await api_init.async_unload_entry(hass, entry)
    library_loaded.unregister_frame.assert_called_once_with(entry.entry_id)


@pytest.fixture
async def services(hass, frame):
    hass.http = MagicMock(async_register_static_paths=AsyncMock())
    assert await api_init.async_setup(hass, {})
    return frame


@pytest.fixture
def service_target(hass, services):
    other = MockConfigEntry(domain=DOMAIN, data={"host": "other-frame.local"})
    other.add_to_hass(hass)
    other.runtime_data = SamsungFrameRuntimeData(client=MagicMock())
    return er.async_get(hass).async_get_or_create(
        "media_player", DOMAIN, f"{services.entry.entry_id}_frame", config_entry=services.entry
    ).entity_id


async def test_art_diagnostics_action_calls_the_target_tv(hass, service_target, tv):
    tv.async_art_diagnostics = AsyncMock()

    await hass.services.async_call(DOMAIN, "art_diagnostics", {"entity_id": service_target}, blocking=True)

    tv.async_art_diagnostics.assert_awaited_once_with()


async def test_show_now_action_recentres_the_target_playlist(hass, services, service_target, tv):
    await _set_playlist(services, ["a.jpg", "b.jpg"], 0)
    _mark_uploaded(services, "b.jpg", "MY_B")
    services.fill_and_trim = AsyncMock()

    await hass.services.async_call(
        DOMAIN, "show_now", {"entity_id": service_target, "name": "b.jpg"}, blocking=True
    )

    tv.async_select_content.assert_awaited_once_with("MY_B", "none")
    assert services.playlist() == Playlist(["a.jpg", "b.jpg"], 1)


async def test_trim_tv_action_removes_uploads_outside_the_target_playlist(hass, services, service_target, tv):
    await _set_playlist(services, ["a.jpg"], 0)
    _mark_uploaded(services, "a.jpg", "MY_A")
    _mark_uploaded(services, "x.jpg", "MY_X")

    await hass.services.async_call(DOMAIN, "trim_tv", {"entity_id": service_target}, blocking=True)

    tv.async_delete_content.assert_awaited_once()
    assert tv.async_delete_content.await_args.args == (["MY_X"],)


async def test_playlist_shuffle_action_preserves_the_target_current_item(hass, services, service_target):
    await _set_playlist(services, ["a.jpg", "b.jpg", "c.jpg", "d.jpg"], 1)
    services.fill_and_trim = AsyncMock()

    await hass.services.async_call(DOMAIN, "playlist_shuffle", {"entity_id": service_target}, blocking=True)

    playlist = services.playlist()
    assert playlist.cursor == 0
    assert playlist.names[0] == "b.jpg"
    assert sorted(playlist.names) == ["a.jpg", "b.jpg", "c.jpg", "d.jpg"]
    assert _saved(services) == playlist


async def test_services_drive_the_frame(hass, services, tv, library):
    frame = services
    await _set_playlist(frame, ["a.jpg", "b.jpg", "c.jpg"], 0)
    frame.fill_and_trim = AsyncMock()
    _mark_uploaded(frame, "b.jpg", "MY_B")

    await hass.services.async_call(DOMAIN, "playlist_play_next", {"name": "c.jpg"}, blocking=True)
    assert frame.playlist().names == ["a.jpg", "c.jpg", "b.jpg"]
    await hass.services.async_call(
        DOMAIN, "playlist_move", {"name": "a.jpg", "index": 2}, blocking=True
    )
    assert frame.playlist() == Playlist(["c.jpg", "b.jpg", "a.jpg"], 2)
    await hass.services.async_call(DOMAIN, "playlist_move_to_end", {"name": "c.jpg"}, blocking=True)
    assert frame.playlist() == Playlist(["b.jpg", "a.jpg", "c.jpg"], 1)
    await hass.services.async_call(DOMAIN, "playlist_previous", {}, blocking=True)
    assert frame.playlist().cursor == 0
    tv.async_select_content.assert_awaited_with("MY_B", "none")

    response = await hass.services.async_call(
        DOMAIN, "set_rule", {"rule": "volcano"}, blocking=True, return_response=True
    )
    assert response == {
        "error": "No art matches 'volcano'. Rotation left unchanged.",
        "count": 3,
    }
    response = await hass.services.async_call(
        DOMAIN, "set_rule", {"rule": "nature"}, blocking=True, return_response=True
    )
    assert response == {"error": None, "count": 3}
    assert frame.playlist().names == ["b.jpg", "a.jpg", "d.jpg"]

    await hass.services.async_call(DOMAIN, "toggle_favorite", {"name": "c.jpg"}, blocking=True)
    with closing(sqlite3.connect(frame.db_path)) as conn:
        assert frame_store.favorites(conn) == {"c.jpg"}

    from homeassistant.exceptions import ServiceValidationError

    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(
            DOMAIN, "playlist_play_next", {"name": "zzz.jpg"}, blocking=True
        )
    for removed in ("rotate_art_now", "rotate_favorites", "cleanup_storage"):
        assert not hass.services.has_service(DOMAIN, removed)
    for added in ("playlist_next", "playlist_shuffle", "show_now", "trim_tv"):
        assert hass.services.has_service(DOMAIN, added)


async def test_move_to_the_place_of_a_photo_uses_the_order_at_the_save(hass, services):
    # The drop saw a, b, c, d. A change that is saved first takes b away, so
    # the number that was drawn on c now belongs to d.
    frame = services
    await _set_playlist(frame, ["a.jpg", "b.jpg", "c.jpg", "d.jpg"], 0)
    entered, release = asyncio.Event(), asyncio.Event()

    async def earlier_change():
        entered.set()
        await release.wait()
        await frame._change_playlist(lambda p: Playlist([n for n in p.names if n != "b.jpg"], 0))

    first = hass.async_create_task(frame._run_writer(earlier_change))
    await entered.wait()
    move = hass.async_create_task(hass.services.async_call(
        DOMAIN, "playlist_move", {"name": "a.jpg", "place_of": "c.jpg"}, blocking=True
    ))
    await asyncio.sleep(0)
    release.set()
    await asyncio.gather(first, move)

    assert frame.playlist() == Playlist(["c.jpg", "a.jpg", "d.jpg"], 1)
    assert _saved(frame) == frame.playlist()


@pytest.mark.parametrize("name,place_of", [("a.jpg", "gone.jpg"), ("gone.jpg", "a.jpg")])
async def test_move_to_the_place_of_a_photo_that_left_moves_nothing(hass, services, name, place_of):
    from homeassistant.exceptions import ServiceValidationError

    await _set_playlist(services, ["a.jpg", "b.jpg", "c.jpg"], 1)
    with pytest.raises(ServiceValidationError, match="'gone.jpg' is not in the playlist"):
        await hass.services.async_call(
            DOMAIN, "playlist_move", {"name": name, "place_of": place_of}, blocking=True
        )
    assert services.playlist() == Playlist(["a.jpg", "b.jpg", "c.jpg"], 1)
    assert _saved(services) == services.playlist()


@pytest.mark.parametrize("place", [{}, {"index": 0, "place_of": "b.jpg"}])
async def test_move_needs_exactly_one_place(hass, services, place):
    await _set_playlist(services, ["a.jpg", "b.jpg"], 0)
    with pytest.raises(vol.Invalid):
        await hass.services.async_call(DOMAIN, "playlist_move", {"name": "a.jpg", **place}, blocking=True)
    assert services.playlist().names == ["a.jpg", "b.jpg"]


async def test_favorite_service_sets_the_requested_state_and_follows_the_rule(hass, services):
    frame = services
    assert await frame.set_rule("favorites, sky") is None
    await frame.toggle_favorite("c.jpg")
    assert frame.playlist().names == ["a.jpg", "c.jpg"]

    for favorite, names in ((True, ["a.jpg", "c.jpg"]), (False, ["a.jpg"]), (False, ["a.jpg"])):
        await hass.services.async_call(
            DOMAIN, "toggle_favorite", {"name": "c.jpg", "favorite": favorite}, blocking=True
        )
        with closing(sqlite3.connect(frame.db_path)) as conn:
            assert frame_store.favorites(conn) == ({"c.jpg"} if favorite else set())
        assert frame.playlist().names == names

    await hass.services.async_call(DOMAIN, "toggle_favorite", {"name": "c.jpg"}, blocking=True)
    assert frame.playlist().names == ["a.jpg", "c.jpg"]


@pytest.mark.parametrize(("favorite", "expected"), [("on", True), ("true", True), ("off", False)])
async def test_favorite_service_accepts_boolean_words(hass, services, favorite, expected):
    if not expected:
        await services.toggle_favorite("c.jpg")
    await hass.services.async_call(
        DOMAIN, "toggle_favorite", {"name": "c.jpg", "favorite": favorite}, blocking=True
    )
    with closing(sqlite3.connect(services.db_path)) as conn:
        assert frame_store.favorites(conn) == ({"c.jpg"} if expected else set())


async def test_favorite_service_replaces_the_frames_previous_notification(hass, services):
    updates = []

    @callback
    def record(update_type, notifications):
        updates.append((update_type, notifications))

    unsubscribe = persistent_notification.async_register_callback(hass, record)
    try:
        for name in ("a.jpg", "b.jpg"):
            await hass.services.async_call(DOMAIN, "toggle_favorite", {"name": name}, blocking=True)
        await hass.async_block_till_done()
    finally:
        unsubscribe()
    assert [update for update, _ in updates] == [UpdateType.ADDED, UpdateType.UPDATED]
    assert list(updates[0][1]) == list(updates[1][1])
    assert next(iter(updates[1][1].values()))["message"] == "Added to favorites: b.jpg"


async def test_explicit_favorite_state_does_not_raise_a_notification(hass, services):
    updates = []

    @callback
    def record(update_type, notifications):
        updates.append((update_type, notifications))

    unsubscribe = persistent_notification.async_register_callback(hass, record)
    try:
        for favorite in (True, False):
            await hass.services.async_call(
                DOMAIN, "toggle_favorite", {"name": "a.jpg", "favorite": favorite}, blocking=True
            )
        await hass.async_block_till_done()
    finally:
        unsubscribe()
    assert updates == []


# -- the TV client -------------------------------------------------------------


class _FakeArt:
    token = "token"

    def __init__(self, state):
        self.state = state

    def get_artmode(self):
        return "on"

    def supported(self):
        return True

    def get_current(self):
        return {"content_id": self.state["current"]}

    def available(self):
        return [{"content_id": cid} for cid in self.state["available"]]

    def upload(self, _image, **_kwargs):
        self.state["uploads"] += 1
        self.state["available"].append("MY_NEW")
        return "MY_NEW"

    def select_image(self, content_id, category=None, show=True):
        self.state["selection_attempts"].append(content_id)
        if content_id in self.state.get("unselectable", ()):
            raise ResponseError("TV rejected selection")
        self.state["selected"].append(content_id)

    def change_matte(self, content_id, matte_id=None, portrait_matte=None):
        self.state["matte_attempts"].append(content_id)
        if error := self.state.get("matte_error"):
            raise error

    def delete_list(self, ids):
        self.state["deleted"].extend(ids)
        self.state["available"] = [c for c in self.state["available"] if c not in ids]

    def close(self):
        return None


def _fake_tv(state):
    class FakeTV:
        token = "token"

        def __init__(self, *_args, **_kwargs):
            self._art = _FakeArt(state)

        def art(self):
            return self._art

        def close(self):
            return None

    return SimpleNamespace(SamsungTVWS=FakeTV)


def _state(**kwargs):
    state = {
        "current": "MY_A",
        "available": [],
        "uploads": 0,
        "selected": [],
        "deleted": [],
        "selection_attempts": [],
        "matte_attempts": [],
    }
    state.update(kwargs)
    return state


async def _client(hass, tmp_path):
    client = SamsungFrameClient(hass, "1.2.3.4", token="token")
    client.set_db_path(str(tmp_path / "art_library_x.db"))
    client.set_local_db_path(str(tmp_path / "art_library.db"))
    await client.async_initialize_database()
    return client


def _rows(client):
    with closing(sqlite3.connect(client._db_path)) as conn:
        return {
            row[0]: (row[1], row[2])
            for row in conn.execute("SELECT content_id, on_tv, name FROM art_library")
        }


@pytest.mark.parametrize("matte_error", [None, ResponseError("TV rejected matte")], ids=["matte-ok", "matte-error"])
async def test_rotation_counts_each_walk_once_and_clears_on_fallback(hass, tmp_path, frame, library, matte_error):
    client = await _client(hass, tmp_path)
    client._tv_ready = True
    runtime = FrameRuntime(hass, frame.entry, client, library, client._db_path)
    runtime.fill_and_trim = AsyncMock()
    await _set_playlist(runtime, ["a.jpg", "b.jpg", "c.jpg"], 0)
    _mark_uploaded(runtime, "b.jpg", "MY_B")
    _mark_uploaded(runtime, "c.jpg", "MY_C")
    state = _state(available=["MY_B", "MY_C"], unselectable={"MY_B", "MY_C"})
    try:
        with patch.dict(sys.modules, {"samsungtvws": _fake_tv(state)}):
            assert await runtime.tick() == TICK_DONE
            assert state["selection_attempts"] == ["MY_B", "MY_C"]
            assert client.health.causes == set()
            await runtime.next()
            assert client.health.causes == {"rotation"}
            assert runtime.playlist().cursor == 0

            state["unselectable"].remove("MY_C")
            state["matte_error"] = matte_error
            await runtime.next()
            assert client.health.causes == set()
            assert runtime.playlist().cursor == (0 if matte_error else 2)
            client.health.rotation(False)
            assert client.health.causes == set()
        assert state["selection_attempts"] == ["MY_B", "MY_C"] * 3
        assert state["selected"] == ["MY_C"]
        assert state["uploads"] == 0
    finally:
        await runtime.async_shutdown()


@pytest.mark.parametrize("source", ["resident", "transfer"])
async def test_matte_error_after_display_preserves_rotation_recovery(hass, tmp_path, frame, library, source):
    client = await _client(hass, tmp_path)
    client._tv_ready = True
    runtime = FrameRuntime(hass, frame.entry, client, library, client._db_path)
    runtime.fill_and_trim = AsyncMock()
    await _set_playlist(runtime, ["a.jpg", "b.jpg"], 0)
    state = _state(matte_error=ResponseError("TV rejected matte"))
    if source == "resident":
        _mark_uploaded(runtime, "b.jpg", "MY_B")
        state["available"].append("MY_B")
        shown_id = "MY_B"
    else:
        _cache(library, "b.jpg", _jpeg())
        shown_id = "MY_NEW"

    client.health.rotation(False)
    client.health.rotation(False)
    assert client.health.causes == {"rotation"}
    try:
        with patch.dict(sys.modules, {"samsungtvws": _fake_tv(state)}):
            assert not await runtime.show_now("b.jpg")
        # A matte failure still leaves the old playlist and display history.
        assert runtime.playlist().cursor == 0
        assert _shown(runtime) == []
        assert state["selected"] == state["matte_attempts"] == [shown_id]
        assert state["selection_attempts"] == [shown_id]
        assert state["uploads"] == int(source == "transfer")
        assert client.health.causes == set()
        client.health.rotation(False)
        assert client.health.causes == set()
    finally:
        await runtime.async_shutdown()


async def test_rotation_skips_an_upload_missing_from_the_tv(hass, tmp_path, frame, library):
    client = await _client(hass, tmp_path)
    client._tv_ready = True
    runtime = FrameRuntime(hass, frame.entry, client, library, client._db_path)
    await _set_playlist(runtime, ["a.jpg", "b.jpg"], 0)
    _mark_uploaded(runtime, "b.jpg", "MY_B")
    state = _state(available=["MY_A"])
    try:
        with patch.dict(sys.modules, {"samsungtvws": _fake_tv(state)}):
            for _ in range(2):
                await runtime.tick()
        assert client.health.causes == set()
        assert state["selected"] == []
        assert state["uploads"] == 0
    finally:
        await runtime.async_shutdown()


async def test_fill_upload_tracking_shares_playlist_writer(hass, tmp_path, frame, library):
    client = await _client(hass, tmp_path)
    runtime = FrameRuntime(hass, frame.entry, client, library, client._db_path)
    await runtime.async_load()
    try:
        async with runtime._save_lock:
            tracking = asyncio.create_task(client.async_track_art("MY_FILL"))
            done, _ = await asyncio.wait({tracking}, timeout=0.2)
            assert not done, "upload tracking must wait for the playlist writer"
            assert "MY_FILL" not in _rows(client)
        await tracking
        assert _rows(client)["MY_FILL"][0] == 1
    finally:
        await runtime.async_shutdown()


@pytest.mark.parametrize("pause_at", ["tracking", "landing"])
async def test_ack_survives_tracking_paused_across_replacement(hass, tmp_path, frame, library, monkeypatch, pause_at):
    from custom_components.frame_curator import frame_runtime

    client = await _client(hass, tmp_path)
    old = FrameRuntime(hass, frame.entry, client, library, client._db_path)
    await _set_playlist(old, ["a.jpg", "b.jpg"], 1)
    for letter in ("a", "b"):
        _mark_uploaded(old, f"{letter}.jpg", letter.upper())
    client._tv_ready = True
    old.request_fill = MagicMock()
    first, second = (datetime(2026, 1, day, tzinfo=UTC) for day in (1, 2))
    clock = MagicMock()
    clock.utcnow.return_value = first
    monkeypatch.setattr(frame_runtime, "dt_util", clock)
    entered, release = asyncio.Event(), asyncio.Event()
    owner, method = (client, "async_track_art") if pause_at == "tracking" else (old, "_land_on")
    original = getattr(owner, method)

    async def delayed(*args, **kwargs):
        entered.set()
        await release.wait()
        return await original(*args, **kwargs)

    monkeypatch.setattr(owner, method, delayed)
    state = _state(available=["A", "B"])
    with patch.dict(sys.modules, {"samsungtvws": _fake_tv(state)}):
        a = asyncio.create_task(old.show_now("a.jpg"))
        try:
            await asyncio.wait_for(entered.wait(), 5)
            assert state["selected"] == ["A"]
            clock.utcnow.return_value = second
            await old.async_shutdown()
            new_client = await _client(hass, tmp_path)
            new_client._tv_ready = True
            new = FrameRuntime(hass, frame.entry, new_client, library, old.db_path)
            await new.async_load()
            new.request_fill = MagicMock()
            try:
                assert await new.show_now("b.jpg")
                release.set()
                assert await a
                assert state["selected"] == ["A", "B"]
                with closing(sqlite3.connect(old.db_path)) as conn:
                    assert conn.execute("SELECT name, shown_at FROM shown ORDER BY shown_at").fetchall() == [
                        ("a.jpg", first.isoformat()), ("b.jpg", second.isoformat())
                    ]
                    assert frame_store.load_playlist(conn) == new.playlist() == Playlist(["a.jpg", "b.jpg"], 1)
            finally:
                await new.async_shutdown()
        finally:
            release.set()
            await asyncio.gather(a, return_exceptions=True)


async def test_library_write_lock_does_not_block_frame_tracking(hass, tmp_path, frame, library):
    client = await _client(hass, tmp_path)
    runtime = FrameRuntime(hass, frame.entry, client, library, client._db_path)
    await runtime.async_load()
    await client.async_track_art("MY_A")
    try:
        with closing(sqlite3.connect(client._local_db_path)) as other:
            other.execute("BEGIN IMMEDIATE")
            with patch.dict(sys.modules, {"samsungtvws": _fake_tv(_state(available=["MY_B"]))}):
                async with asyncio.timeout(2):
                    await client.async_reconcile_on_tv()
                    assert _rows(client)["MY_A"][0] == 0
                    await client.async_track_art("MY_A")
                    assert _rows(client)["MY_A"][0] == 1
    finally:
        await runtime.async_shutdown()


@pytest.mark.parametrize("operation", ["on", "off"])
async def test_tracking_failure_reaches_caller(hass, tmp_path, caplog, operation):
    client = await _client(hass, tmp_path)
    await client.async_track_art("MY_A")
    with closing(sqlite3.connect(client._db_path)) as conn, conn:
        conn.execute("CREATE TRIGGER reject_tracking BEFORE UPDATE ON art_library "
                     "BEGIN SELECT RAISE(ABORT, 'tracking refused'); END")
    with patch.dict(sys.modules, {"samsungtvws": _fake_tv(_state(available=["MY_B"]))}):
        with pytest.raises(sqlite3.Error, match="tracking refused"):
            if operation == "on":
                await client.async_track_art("MY_A")
            else:
                await client.async_reconcile_on_tv()
    assert any(record.levelname == "WARNING" and "tracking refused" in record.message for record in caplog.records)


async def test_failed_landing_saves_seen(frame):
    await _set_playlist(frame, ["a.jpg", "b.jpg"], 0)
    _mark_uploaded(frame, "b.jpg", "MY_B")
    with closing(sqlite3.connect(frame.db_path)) as conn, conn:
        conn.execute("CREATE TRIGGER reject_cursor BEFORE INSERT ON playlist "
                     "BEGIN SELECT RAISE(ABORT, 'cursor refused'); END")
    with pytest.raises(sqlite3.Error, match="cursor refused"):
        await frame.tick()
    with closing(sqlite3.connect(frame.db_path)) as conn:
        assert frame_store.load_seen(conn) == ("MY_B", 0)
        assert frame_store.load_playlist(conn).cursor == 0


async def test_fresh_and_reused_upload_ack_before_tracking(hass, tmp_path, monkeypatch):
    client = await _client(hass, tmp_path)
    state = _state()
    order = []
    track = client.async_track_art

    async def tracking(cid, **kwargs):
        order.append(("track", cid))
        await track(cid, **kwargs)

    async def selected(cid):
        assert state["selected"][-1] == cid
        order.append(("ack", cid))

    monkeypatch.setattr(client, "async_track_art", tracking)
    with patch.dict(sys.modules, {"samsungtvws": _fake_tv(state)}):
        assert await client.async_upload_image(
            _jpeg(), source_file="/media/frameart_cache/sun.jpg", on_selected=selected
        ) == "MY_NEW"
        client.health.upload("failed")
        client.health.upload("failed")
        assert await client.async_upload_image(
            _jpeg(), source_file="/media/frameart_cache/sun.jpg", on_selected=selected
        ) == "MY_NEW"
    assert client.health.causes == {"upload"}
    assert state["uploads"] == 1
    assert order == [("ack", "MY_NEW"), ("track", "MY_NEW")] * 2


@pytest.mark.parametrize("service,method,data", [
    ("playlist_shuffle", "shuffle", {}), ("playlist_move", "move", {"name": "a", "index": 0}),
    ("playlist_play_next", "play_next", {"name": "a"}), ("playlist_move_to_end", "move_to_end", {"name": "a"}),
    ("toggle_favorite", "toggle_favorite", {"name": "a"}),
])
@pytest.mark.parametrize("error", [sqlite3.OperationalError, frame_store.StaleGeneration])
async def test_services_explain_write_errors(hass, services, service, method, data, error):
    from homeassistant.exceptions import HomeAssistantError

    with patch.object(services, method, AsyncMock(side_effect=error("write refused"))):
        with pytest.raises(HomeAssistantError, match="write refused"):
            await hass.services.async_call(DOMAIN, service, data, blocking=True)


async def test_database_has_frame_tables_and_track_sets_name(hass, tmp_path):
    client = await _client(hass, tmp_path)
    await client.async_track_art("MY_1", source_file="/media/frameart_cache/sun.jpg")

    await client.async_track_art("MY_2", source_file="https://render.local/sun.jpg")
    await client.async_track_art("MY_3", source_file="/media/uploads/sun.jpg")

    with closing(sqlite3.connect(client._db_path)) as conn:
        assert frame_store.load_playlist(conn) == Playlist([], -1)
        assert frame_store.uploaded_by_name(conn) == {
            "sun.jpg": "MY_1",
            "oneoff/MY_2": "MY_2",
            "oneoff/MY_3": "MY_3",
        }


async def test_upload_without_select_does_not_select(hass, tmp_path):
    client = await _client(hass, tmp_path)
    state = _state()
    with patch.dict(sys.modules, {"samsungtvws": _fake_tv(state)}):
        content_id = await client.async_upload_image(
            _jpeg(), source_file="/media/frameart_cache/sun.jpg", select=False
        )
        assert content_id == "MY_NEW"
        assert state["selected"] == []
        # The reuse path does not select either.
        assert (
            await client.async_upload_image(
                _jpeg(), source_file="/media/frameart_cache/sun.jpg", select=False
            )
            == "MY_NEW"
        )
    assert state["uploads"] == 1
    assert state["selected"] == []
    assert _rows(client)["MY_NEW"] == (1, "sun.jpg")


async def test_select_content(hass, tmp_path):
    client = await _client(hass, tmp_path)
    state = _state(available=["MY_B"])
    with patch.dict(sys.modules, {"samsungtvws": _fake_tv(state)}):
        assert await client.async_select_content("MY_B", "none") is True
        assert await client.async_select_content("MY_GONE", "none") is False
    assert state["selected"] == ["MY_B"]


async def test_delete_content_spares_current_and_updates_rows(hass, tmp_path):
    client = await _client(hass, tmp_path)
    for cid, name in (("MY_A", "a.jpg"), ("MY_B", "b.jpg"), ("MY_C", "c.jpg")):
        await client.async_track_art(cid, source_file=f"/media/frameart_cache/{name}")
    state = _state(current="MY_A", available=["MY_A", "MY_B", "MY_C"])

    with patch.dict(sys.modules, {"samsungtvws": _fake_tv(state)}):
        deleted = await client.async_delete_content(["MY_A", "MY_B"])

    assert deleted == ["MY_B"]
    assert state["deleted"] == ["MY_B"]
    rows = _rows(client)
    assert rows["MY_A"][0] == 1
    assert rows["MY_B"][0] == 0
    assert rows["MY_C"][0] == 1


@pytest.mark.parametrize("operation", ["fill", "trim"])
async def test_queued_window_work_rechecks_after_display(hass, frame, library, tmp_path, monkeypatch, operation):
    client = await _client(hass, tmp_path)
    runtime = FrameRuntime(hass, frame.entry, client, library, client._db_path)
    await _set_playlist(runtime, _SIX, 0)
    runtime.set_windows(WindowConfig(tv=1, ha=0, back=0))
    for letter in "ace" if operation == "fill" else "abce":
        _mark_uploaded(runtime, f"{letter}.jpg", f"MY_{letter.upper()}")
    _cache(library, "b.jpg", _jpeg())
    state = _state(available=list(_rows(client)))
    queued = asyncio.Event()
    acquire = client._art_lock.acquire

    async def signal_queue():
        if client._art_lock.locked():
            queued.set()
        return await acquire()

    monkeypatch.setattr(client._art_lock, "acquire", signal_queue)
    try:
        with patch.dict(sys.modules, {"samsungtvws": _fake_tv(state)}):
            async with client._art_lock:
                pending = asyncio.create_task(
                    runtime._fill() if operation == "fill" else runtime._trim(keep_playlist_uploads=False)
                )
                await asyncio.wait_for(queued.wait(), 3)
                if operation == "fill":
                    with patch.object(client, "async_upload_image", side_effect=UploadTimeoutError("lost ack")):
                        assert not await runtime.display("b.jpg")
                else:
                    await _set_playlist(runtime, _SIX, 2)
            await pending
        assert state["uploads"] == 0
        assert state["deleted"] == []
    finally:
        await runtime.async_shutdown()


async def test_queued_trim_stops_when_upload_pause_starts(hass, tmp_path):
    client = await _client(hass, tmp_path)
    state = _state(current="MY_A", available=["MY_A", "MY_C"])
    with patch.dict(sys.modules, {"samsungtvws": _fake_tv(state)}):
        async with client._art_lock:
            client._record_upload_timeout()
            pending = asyncio.create_task(client.async_delete_content(["MY_C"]))
            await asyncio.sleep(0)
            assert not pending.done()
            client._record_upload_timeout()
        assert await pending == []
    assert state["deleted"] == []


async def test_delete_content_fails_closed_without_current(hass, tmp_path):
    client = await _client(hass, tmp_path)
    await client.async_track_art("MY_B", source_file="/media/frameart_cache/b.jpg")
    state = _state(current=None, available=["MY_B"])

    with patch.dict(sys.modules, {"samsungtvws": _fake_tv(state)}):
        assert await client.async_delete_content(["MY_B"]) == []

    assert state["deleted"] == []
    assert _rows(client)["MY_B"][0] == 1


async def test_reconcile_clears_rows_missing_from_the_tv(hass, tmp_path):
    client = await _client(hass, tmp_path)
    for cid, name in (("MY_A", "a.jpg"), ("MY_B", "b.jpg")):
        await client.async_track_art(cid, source_file=f"/media/frameart_cache/{name}")
    state = _state(available=["MY_A", "SAM_1"])

    with patch.dict(sys.modules, {"samsungtvws": _fake_tv(state)}):
        await client.async_reconcile_on_tv()

    rows = _rows(client)
    assert rows["MY_A"][0] == 1
    assert rows["MY_B"][0] == 0


# -- Auto Shuffle (2.0.2) -----------------------------------------------------

from custom_components.frame_curator.playlist import (  # noqa: E402
    reshuffle_for_wrap,
)

_SIX = ["a.jpg", "b.jpg", "c.jpg", "d.jpg", "e.jpg", "f.jpg"]


async def _six_on_tv(frame, cursor):
    await _set_playlist(frame, _SIX, cursor)
    for name in _SIX:
        _mark_uploaded(frame, name, f"MY_{name[0].upper()}")
    frame.fill_and_trim = AsyncMock()


def _saved(frame):
    with closing(sqlite3.connect(frame.db_path)) as conn:
        return frame_store.load_playlist(conn)


async def test_auto_shuffle_persists_and_restores(hass, frame):
    assert frame.auto_shuffle() is False
    await frame.set_auto_shuffle(True)
    assert frame.auto_shuffle() is True
    frame._auto_shuffle = False
    await frame.async_load()
    assert frame.auto_shuffle() is True


async def test_wrap_with_auto_shuffle_reshuffles(hass, frame, tv):
    await _six_on_tv(frame, 5)
    await frame.set_auto_shuffle(True)
    frame._rng = random.Random(7)
    expected = reshuffle_for_wrap(Playlist(list(_SIX), 5), random.Random(7))

    assert await frame.tick() == TICK_DONE
    await hass.async_block_till_done()

    assert expected.names != _SIX and expected.names[0] != "f.jpg"
    assert frame.playlist() == Playlist(expected.names, 0)
    assert _saved(frame) == Playlist(expected.names, 0)
    first = expected.names[0]
    tv.async_select_content.assert_awaited_once_with(f"MY_{first[0].upper()}", "none")
    assert _shown(frame) == [first]


async def test_next_on_the_last_item_reshuffles_too(hass, frame, tv):
    await _six_on_tv(frame, 5)
    await frame.set_auto_shuffle(True)
    frame._rng = random.Random(3)
    expected = reshuffle_for_wrap(Playlist(list(_SIX), 5), random.Random(3))

    await frame.next()

    assert frame.playlist() == Playlist(expected.names, 0)
    first = expected.names[0]
    assert frame.account.content_id == f"MY_{first[0].upper()}"
    assert frame.account.seen_seconds == 0


async def test_wrap_without_auto_shuffle_keeps_order(hass, frame, tv):
    await _six_on_tv(frame, 5)

    assert await frame.tick() == TICK_DONE

    assert frame.playlist() == Playlist(_SIX, 0)
    tv.async_select_content.assert_awaited_once_with("MY_A", "none")


async def test_auto_shuffle_leaves_non_wrapping_steps_alone(hass, frame, tv):
    await _six_on_tv(frame, 2)
    await frame.set_auto_shuffle(True)

    assert await frame.tick() == TICK_DONE
    assert frame.playlist() == Playlist(_SIX, 3)
    await frame.next()
    assert frame.playlist() == Playlist(_SIX, 4)


async def test_previous_never_reshuffles(hass, frame, tv):
    await _six_on_tv(frame, 0)
    await frame.set_auto_shuffle(True)

    await frame.previous()  # wraps backwards to the last item

    assert frame.playlist() == Playlist(_SIX, 5)


async def test_failed_wrap_keeps_the_old_order(hass, frame, tv):
    await _set_playlist(frame, ["a.jpg", "b.jpg", "c.jpg"], 2)
    await frame.set_auto_shuffle(True)
    # Nothing is on the TV or cached and fetches fail: nothing can be shown.

    assert await frame.tick() == TICK_DONE

    assert frame.playlist() == Playlist(["a.jpg", "b.jpg", "c.jpg"], 2)
    assert _shown(frame) == []


async def test_wrap_reshuffle_keeps_new_order_when_the_skip_walk_lands_later(hass, frame, tv):
    """New position 0 cannot be shown: the walk shows position 1 of the new order."""
    await _set_playlist(frame, _SIX, 5)
    expected = reshuffle_for_wrap(Playlist(list(_SIX), 5), random.Random(7))
    missing = expected.names[0]
    for name in _SIX:
        if name != missing:  # not on the TV, not cached, and fetches fail
            _mark_uploaded(frame, name, f"MY_{name[0].upper()}")
    frame.fill_and_trim = AsyncMock()
    await frame.set_auto_shuffle(True)
    frame._rng = random.Random(7)

    assert await frame.tick() == TICK_DONE

    second = expected.names[1]
    assert frame.playlist() == Playlist(expected.names, 1)
    assert _saved(frame) == Playlist(expected.names, 1)
    assert _shown(frame) == [second]
    tv.async_select_content.assert_awaited_once_with(f"MY_{second[0].upper()}", "none")


# -- smart crop: the upload fingerprint (2.0.4) -----------------------------------

from custom_components.frame_curator import crop as crop_mod  # noqa: E402

NARROW_FOCUS = {"box": [0.3, 0.0, 0.7, 0.7], "source": "ai"}


def _replica_shape(replica_path, name, width, height, focus=None):
    with closing(sqlite3.connect(replica_path)) as conn, conn:
        conn.execute(
            "UPDATE replica SET width = ?, height = ?, focus = ? WHERE name = ?",
            (width, height, json.dumps(focus) if focus else None, name),
        )


def _upload_row(frame, name, content_id, crop_fp):
    with closing(sqlite3.connect(frame.db_path)) as conn, conn:
        conn.execute(
            "INSERT INTO art_library (content_id, created_at, on_tv, source_file, name, crop_fp) "
            "VALUES (?, '2026-01-01', 1, ?, ?, ?)",
            (content_id, f"/media/frameart_cache/{name}", name, crop_fp),
        )


def _expected(width, height, focus, mode="smart"):
    placement = crop_mod.place(width, height, focus, mode)
    return placement, crop_mod.fingerprint(placement, mode)


async def test_matching_crop_fingerprint_selects_without_upload(hass, frame, tv, library, replica_path):
    tv.resize_mode = "smart"
    await _set_playlist(frame, ["a.jpg", "b.jpg"], 0)
    _replica_shape(replica_path, "b.jpg", 3000, 2160, NARROW_FOCUS)
    _placement, fp = _expected(3000, 2160, NARROW_FOCUS)
    _upload_row(frame, "b.jpg", "MY_B", fp)
    frame.fill_and_trim = AsyncMock()

    assert await frame.tick() == TICK_DONE
    tv.async_select_content.assert_awaited_once_with("MY_B", "none")
    tv.async_upload_image.assert_not_awaited()


async def test_changed_focus_reuploads_with_the_new_crop(hass, frame, tv, library, replica_path):
    tv.resize_mode = "smart"
    await _set_playlist(frame, ["a.jpg", "b.jpg"], 0)
    _replica_shape(replica_path, "b.jpg", 3000, 2160, NARROW_FOCUS)
    _upload_row(frame, "b.jpg", "MY_OLD", "an-old-fingerprint")
    _cache(library, "b.jpg", b"B-BYTES")
    frame.fill_and_trim = AsyncMock()

    assert await frame.tick() == TICK_DONE
    tv.async_select_content.assert_not_awaited()
    placement, fp = _expected(3000, 2160, NARROW_FOCUS)
    call = tv.async_upload_image.await_args
    assert call.args[0] == b"B-BYTES"
    assert call.kwargs["placement"] == placement
    assert call.kwargs["crop_fp"] == fp
    assert frame.playlist().cursor == 1


async def test_a_2_1_x_kept_whole_artwork_is_uploaded_again_as_a_crop(
    hass, frame, tv, library, replica_path
):
    """2.1.3: an artwork 2.1.x Smart showed whole (blurred) is now cropped, so
    its TV copy (stamped with the old Smart decision) is uploaded once more."""
    tv.resize_mode = "smart"
    art = {"box": [0.1, 0.05, 0.9, 0.95], "source": "ai", "keep_whole": True}
    await _set_playlist(frame, ["a.jpg", "b.jpg"], 0)
    _replica_shape(replica_path, "b.jpg", 3000, 2160, art)
    old_fp = crop_mod.fingerprint(crop_mod.Placement("blur", None), "smart")  # 2.1.x Smart
    _upload_row(frame, "b.jpg", "MY_B_BLURRED", old_fp)
    _cache(library, "b.jpg", b"B")
    frame.fill_and_trim = AsyncMock()

    assert await frame.tick() == TICK_DONE
    tv.async_select_content.assert_not_awaited()
    call = tv.async_upload_image.await_args
    assert call.kwargs["placement"].kind == "crop"
    assert call.kwargs["crop_fp"] != old_fp


@pytest.mark.parametrize(
    ("size", "focus", "fresh"),
    [
        ((3840, 2160), None, True),
        ((None, None), None, True),
        # 2.1.3: no focus is Smart's centre crop, the pre-2.0.4 pixels.
        ((3000, 2160), None, True),
        # A box off centre moves the window: different pixels.
        ((3000, 2160), {"box": [0.0, 0.0, 1.0, 0.3], "source": "ai"}, False),
    ],
)
async def test_pre_2_0_4_uploads_count_as_current_only_when_the_crop_cannot_differ(
    hass, frame, tv, library, replica_path, size, focus, fresh
):
    tv.resize_mode = "smart"
    await _set_playlist(frame, ["a.jpg", "b.jpg"], 0)
    _replica_shape(replica_path, "b.jpg", *size, focus)
    _upload_row(frame, "b.jpg", "MY_LEGACY", None)
    _cache(library, "b.jpg", b"B")
    frame.fill_and_trim = AsyncMock()

    await frame.tick()
    if fresh:
        tv.async_select_content.assert_awaited_once_with("MY_LEGACY", "none")
        tv.async_upload_image.assert_not_awaited()
    else:
        tv.async_select_content.assert_not_awaited()
        tv.async_upload_image.assert_awaited_once()


async def test_trim_deletes_stale_crop_copies_but_not_the_one_on_screen(
    hass, frame, tv, library, replica_path
):
    tv.resize_mode = "smart"
    await _set_playlist(frame, ["a.jpg", "b.jpg", "c.jpg"], 0)
    for name in ("a.jpg", "b.jpg", "c.jpg"):
        _replica_shape(replica_path, name, 3000, 2160, NARROW_FOCUS)
    _placement, fp = _expected(3000, 2160, NARROW_FOCUS)
    _upload_row(frame, "a.jpg", "MY_A_STALE_SHOWING", "old")
    _upload_row(frame, "b.jpg", "MY_B_STALE", "old")
    _upload_row(frame, "b.jpg", "MY_B_FRESH", fp)
    _upload_row(frame, "c.jpg", "MY_C", fp)
    for name in ("a.jpg", "b.jpg", "c.jpg"):
        _cache(library, name, b"x")
    # The cursor item's newest copy is what the TV shows, stale or not.
    plan = await frame._plan()
    assert plan.upload == ["a.jpg"]  # the stale a.jpg needs a fresh copy
    assert plan.delete == ["MY_B_STALE"]  # the stale copy showing now stays


# -- review fixes: pre-2.0.4 uploads whose pixels would not change ------------------


@pytest.mark.parametrize(
    ("size", "mode", "fresh"),
    [
        ((3500, 2160), "smart", True),  # 8.8% trim, no focus: the old centre crop
        ((3500, 2160), "crop", True),
        ((3000, 2160), "fit", True),  # the old letterbox
        ((3000, 2160), "smart", True),  # 2.1.3: a centre crop at any trim
        ((3000, 2160), "blur", False),  # Fit Blurred: blurred sides, different pixels
    ],
)
async def test_legacy_upload_is_current_when_the_pixels_would_match(
    hass, frame, tv, library, replica_path, size, mode, fresh
):
    tv.resize_mode = mode
    await _set_playlist(frame, ["a.jpg", "b.jpg"], 0)
    _replica_shape(replica_path, "b.jpg", *size)
    _upload_row(frame, "b.jpg", "MY_LEGACY", None)
    current, stale = await frame._uploads()
    assert ("b.jpg" in current) is fresh
    assert (("b.jpg", "MY_LEGACY") in stale) is not fresh


async def test_live_mix_does_not_reupload_the_8_9_percent_images(hass, frame, tv, replica_path):
    """487 images at 3500x2160 (no focus yet) keep their pre-2.0.4 uploads."""
    tv.resize_mode = "smart"
    names = [f"t{i:03d}.jpg" for i in range(487)]
    with closing(sqlite3.connect(replica_path)) as conn, conn:
        conn.executemany(
            "INSERT INTO replica (name, tags, processed_at, width, height, revision) VALUES (?, '', '2026', 3500, 2160, 1)",
            [(name,) for name in names],
        )
        conn.execute("INSERT INTO replica (name, tags, processed_at, width, height, revision) VALUES ('blur.jpg', '', '2026', 3000, 2160, 1)")
    with closing(sqlite3.connect(frame.db_path)) as conn, conn:
        frame_store.ensure_frame_schema(conn)
        conn.executemany(
            "INSERT INTO art_library (content_id, created_at, on_tv, name) VALUES (?, '2026', 1, ?)",
            [(f"MY_{i}", name) for i, name in enumerate([*names, "blur.jpg"])],
        )
    current, stale = await frame._uploads()
    # The 22% trim matches the pre-2.0.4 centre crop, so no TV copy changes.
    assert len(current) == 488 and "blur.jpg" in current
    assert stale == []


async def test_legacy_current_upload_passes_accept_legacy(hass, frame, tv, library, replica_path):
    tv.resize_mode = "smart"
    _replica_shape(replica_path, "b.jpg", 3500, 2160)
    kwargs = await frame._upload_kwargs("b.jpg")
    assert kwargs["accept_legacy"] is True
    # Fit Blurred draws pixels no pre-2.0.4 upload had.
    tv.resize_mode = "blur"
    _replica_shape(replica_path, "b.jpg", 3000, 2160)
    assert (await frame._upload_kwargs("b.jpg"))["accept_legacy"] is False


async def test_uploads_read_the_replica_in_one_query_without_schema_work(hass, frame, tv, replica_path):
    """_uploaded() runs on every display and plan: no schema step, no per-row reads."""
    from custom_components.frame_curator import replica as replica_mod

    tv.resize_mode = "smart"
    for name in ("a.jpg", "b.jpg", "c.jpg"):
        _replica_shape(replica_path, name, 3000, 2160, NARROW_FOCUS)
        _upload_row(frame, name, f"MY_{name}", "old")
    with (
        patch.object(replica_mod, "ensure_replica_schema", side_effect=AssertionError("schema step per call")),
        patch.object(replica_mod, "row", side_effect=AssertionError("one query per row")),
    ):
        _current, stale = await frame._uploads()
    assert sorted(name for name, _ in stale) == ["a.jpg", "b.jpg", "c.jpg"]


def test_replica_rows_by_name_batches(tmp_path):
    from custom_components.frame_curator import replica as replica_mod

    with closing(sqlite3.connect(tmp_path / "r.db")) as conn:
        replica_mod.ensure_replica_schema(conn)
        conn.executemany(
            "INSERT INTO replica (name, revision) VALUES (?, 1)", [(f"n{i}",) for i in range(1200)]
        )
        rows = replica_mod.rows_by_name(conn, [f"n{i}" for i in range(0, 1200, 2)] + ["missing"])
    assert sorted(rows) == sorted(f"n{i}" for i in range(0, 1200, 2))
    assert rows["n10"]["name"] == "n10"


async def test_legacy_rows_are_stamped_so_a_later_mode_switch_marks_them_stale(
    hass, frame, tv, replica_path
):
    """A migrated Smart user's pre-2.0.4 centre crop is current, then stale in Fit."""
    tv.resize_mode = "smart"
    _replica_shape(replica_path, "b.jpg", 3500, 2160)  # 8.8% trim: the old centre crop
    _upload_row(frame, "b.jpg", "MY_LEGACY", None)

    current, stale = await frame._uploads()
    assert current == {"b.jpg": "MY_LEGACY"} and stale == []
    _placement, smart_fp = _expected(3500, 2160, None, "smart")

    def stored():
        with closing(sqlite3.connect(frame.db_path)) as conn:
            return conn.execute("SELECT crop_fp FROM art_library WHERE content_id = 'MY_LEGACY'").fetchone()[0]

    assert stored() == smart_fp, "stamped with today's fingerprint"
    await frame._uploads()  # idempotent
    assert stored() == smart_fp

    tv.resize_mode = "fit"
    current, stale = await frame._uploads()
    assert current == {} and stale == [("b.jpg", "MY_LEGACY")]
    assert stored() == smart_fp, "a stale row is not restamped"


@pytest.mark.parametrize("error", [UploadTimeoutError, UploadCircuitOpen])
@pytest.mark.parametrize("failed_name", ["b.jpg", "c.jpg"])
async def test_upload_failure_switches_walk_to_resident_art(
    frame, tv, library, error, failed_name
):
    await _set_playlist(frame, _SIX, 0)
    frame.set_windows(WindowConfig(tv=2, ha=0, back=0))
    if failed_name == "b.jpg":
        _cache(library, "b.jpg", b"B")
    _cache(library, "c.jpg", b"C")
    _cache(library, "d.jpg", b"D")
    _mark_uploaded(frame, "d.jpg", "MY_D")
    _mark_uploaded(frame, "f.jpg", "MY_F")
    tv.async_upload_image.side_effect = error("uploads unavailable")
    tv.async_select_content.side_effect = lambda cid, matte: cid == "MY_F"
    frame.fill_and_trim = AsyncMock()

    assert await frame.tick() == TICK_DONE

    expected = b"B" if failed_name == "b.jpg" else b"C"
    assert [call.args[0] for call in tv.async_upload_image.await_args_list] == [expected]
    assert [call.args[0] for call in tv.async_select_content.await_args_list] == ["MY_D", "MY_F"]
    assert frame.playlist().cursor == 5
    assert _shown(frame) == ["f.jpg"]


async def test_paused_tick_scans_whole_playlist_for_uploaded_art(hass, frame, tv, library):
    await _set_playlist(frame, ["a.jpg", "b.jpg", "c.jpg", "d.jpg", "e.jpg"], 0)
    _cache(library, "c.jpg", b"C")
    _mark_uploaded(frame, "e.jpg", "MY_E")
    tv.uploads_paused = True
    frame.set_windows(WindowConfig(tv=2, ha=0, back=0))
    frame.fill_and_trim = AsyncMock()

    assert await frame.tick() == TICK_DONE
    await hass.async_block_till_done()

    tv.async_upload_image.assert_not_awaited()
    tv.async_select_content.assert_awaited_once_with("MY_E", "none")
    assert frame.playlist().cursor == 4
    assert _shown(frame) == ["e.jpg"]


async def test_walk_stays_resident_after_pause_ends(frame, tv, library):
    await _set_playlist(frame, _SIX, 0)
    frame.set_windows(WindowConfig(tv=1, ha=0, back=0))
    _mark_uploaded(frame, "b.jpg", "MY_B")
    _mark_uploaded(frame, "f.jpg", "MY_F")
    _cache(library, "b.jpg", b"B")
    _cache(library, "c.jpg", b"C")
    tv.uploads_paused = True
    frame.fill_and_trim = AsyncMock()

    def select(content_id, matte):
        tv.uploads_paused = False
        return content_id == "MY_F"

    tv.async_select_content.side_effect = select

    assert await frame.tick() == TICK_DONE

    tv.async_upload_image.assert_not_awaited()
    assert [call.args[0] for call in tv.async_select_content.await_args_list] == ["MY_B", "MY_F"]
    assert _shown(frame) == ["f.jpg"]


@pytest.mark.parametrize("paused", [False, True])
@pytest.mark.parametrize("displayed_id", [None, "MY_A"])
async def test_resident_walk_does_not_reselect_current(frame, tv, library, paused, displayed_id):
    await _set_playlist(frame, ["a.jpg", "b.jpg"], 0)
    frame.account.reset(displayed_id)
    seen = 120 if displayed_id is not None else 0
    frame.account.seen_seconds = seen
    _mark_uploaded(frame, "a.jpg", "MY_A")
    _cache(library, "b.jpg", b"B")
    tv.uploads_paused = paused
    tv.async_upload_image.side_effect = UploadTimeoutError("upload hung")
    frame.fill_and_trim = AsyncMock()

    for _ in range(2):
        assert await frame.tick() == TICK_DONE

    tv.async_select_content.assert_not_awaited()
    assert frame.playlist().cursor == 0
    assert frame.account.seen_seconds == seen
    assert _shown(frame) == []


@pytest.mark.parametrize("paused", [False, True])
async def test_tick_returns_to_cursor_after_show_now_outside_playlist(frame, tv, library, paused):
    await _set_playlist(frame, ["a.jpg", "b.jpg"], 0)
    _mark_uploaded(frame, "a.jpg", "MY_A")
    _cache(library, "x.jpg")
    tv.async_upload_image.return_value = "MY_X"
    frame.fill_and_trim = AsyncMock()
    assert await frame.show_now("x.jpg") is True
    assert frame.playlist().cursor == 0
    assert frame.account.content_id == "MY_X"
    tv.async_upload_image.reset_mock()
    tv.uploads_paused = paused

    assert await frame.tick() == TICK_DONE
    assert await frame.tick() == TICK_DONE

    tv.async_select_content.assert_awaited_once_with("MY_A", "none")
    tv.async_upload_image.assert_not_awaited()
    assert frame.account.content_id == "MY_A"
    assert _shown(frame) == ["a.jpg"]


@pytest.mark.parametrize("paused", [False, True])
async def test_walk_skips_displayed_content_ahead_of_cursor(frame, tv, paused):
    await _set_playlist(frame, ["a.jpg", "b.jpg"], 0)
    _mark_uploaded(frame, "a.jpg", "MY_A")
    _mark_uploaded(frame, "b.jpg", "MY_B")
    frame.account.reset("MY_B")
    tv.uploads_paused = paused
    frame.fill_and_trim = AsyncMock()

    assert await frame.tick() == TICK_DONE

    tv.async_select_content.assert_awaited_once_with("MY_A", "none")
    assert frame.account.content_id == "MY_A"
    assert _shown(frame) == ["a.jpg"]


@pytest.mark.parametrize("paused", [False, True])
async def test_successive_ticks_keep_fallback_art_after_fill_and_trim(frame, tv, library, paused):
    await _set_playlist(frame, _SIX, 0)
    frame.set_windows(WindowConfig(tv=1, ha=0, back=0))
    _mark_uploaded(frame, "a.jpg", "MY_A")
    _mark_uploaded(frame, "c.jpg", "MY_C")
    _mark_uploaded(frame, "x.jpg", "MY_X")
    _cache(library, "b.jpg", b"B")
    _cache(library, "d.jpg", b"D")
    tv.uploads_paused = paused
    tv.async_upload_image.side_effect = UploadTimeoutError("upload hung")

    def delete(content_ids, **kwargs):
        with closing(sqlite3.connect(frame.db_path)) as conn, conn:
            conn.executemany(
                "UPDATE art_library SET on_tv=0 WHERE content_id=?", [(cid,) for cid in content_ids]
            )
        return content_ids

    tv.async_delete_content.side_effect = delete

    for cursor in (2, 0):
        assert await frame.tick() == TICK_DONE
        assert frame.playlist().cursor == cursor
        await frame._fill_task

    tv.async_delete_content.assert_awaited_once()
    assert tv.async_delete_content.await_args.args == (["MY_X"],)
    if paused:
        tv.async_upload_image.assert_not_awaited()
    else:
        assert [
            call.args[0] for call in tv.async_upload_image.await_args_list
            if call.kwargs.get("select") is False
        ] == [b"D", b"B"]
    assert _shown(frame) == ["c.jpg", "a.jpg"]


async def test_fallback_fill_does_not_retry_uncertain_upload(frame, tv, library):
    await _set_playlist(frame, _SIX, 0)
    frame.set_windows(WindowConfig(tv=1, ha=0))
    _mark_uploaded(frame, "a.jpg", "MY_A")
    _mark_uploaded(frame, "c.jpg", "MY_C")
    _cache(library, "b.jpg", b"B")
    tv.async_upload_image.side_effect = UploadTimeoutError("lost acknowledgement")

    assert await frame.tick() == TICK_DONE
    await frame._fill_task
    assert frame.account.content_id == "MY_C"
    assert [call.args[0] for call in tv.async_upload_image.await_args_list] == [b"B"]


async def test_fill_stops_if_circuit_opens_mid_run(hass, frame, tv, library):
    await _set_playlist(frame, ["a.jpg", "b.jpg", "c.jpg"], 0)
    frame.set_windows(WindowConfig(tv=2, ha=0, back=0))
    _mark_uploaded(frame, "a.jpg", "MY_A")
    _cache(library, "b.jpg", b"B")
    _cache(library, "c.jpg", b"C")
    tv.async_upload_image.side_effect = UploadCircuitOpen("paused")

    await frame.fill_and_trim()

    tv.async_upload_image.assert_awaited_once()
