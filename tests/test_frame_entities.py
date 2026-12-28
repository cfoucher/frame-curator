"""Frame entities: rotation rule, playlist buttons, windows, playlist and sync sensors."""

from __future__ import annotations

import random
import sqlite3
from contextlib import closing
from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from homeassistant.config_entries import ConfigEntryState
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.setup import async_setup_component

import custom_components.frame_curator as api_init
from custom_components.frame_curator import (
    button,
    frame_store,
    number,
    select,
    sensor,
    switch,
    text,
)
from custom_components.frame_curator.cache import FrameCache
from custom_components.frame_curator.const import (
    CONF_KIND,
    CONF_ROLE,
    DOMAIN,
    KIND_LIBRARY,
    ROLE_PRIMARY,
)
from custom_components.frame_curator.frame_runtime import FrameRuntime
from custom_components.frame_curator.library_runtime import LibraryRuntime
from custom_components.frame_curator.migration import pending_rule
from custom_components.frame_curator.playlist import Playlist
from custom_components.frame_curator.replica import ensure_replica_schema
from custom_components.frame_curator.runtime import SamsungFrameRuntimeData
from custom_components.frame_curator.sync import (
    SIGNAL_SYNC_STATUS,
    SyncStatus,
)
from custom_components.frame_curator.windows import WindowConfig
from tests.ha_helpers import MockConfigEntry, MockEntityPlatform

ROWS = [
    ("a.jpg", "nature, sky", "2026-01-01"),
    ("b.jpg", "nature", "2026-01-02"),
    ("c.jpg", "city", "2026-01-03"),
]
REMOVED_SUFFIXES = (
    "slideshow_filter",
    "slideshow_source",
    "favorites_filter",
    "interval_preset",
    "gallery_page",
)


@pytest.fixture
def replica_path(tmp_path):
    path = str(tmp_path / "library_replica.db")
    with closing(sqlite3.connect(path)) as conn, conn:
        ensure_replica_schema(conn)
        for name, tags, processed_at in ROWS:
            conn.execute(
                "INSERT INTO replica (name, tags, processed_at, file_size, revision) "
                "VALUES (?, ?, ?, 4, 1)",
                (name, tags, processed_at),
            )
    return path


@pytest.fixture
def frame_db(tmp_path):
    path = str(tmp_path / "art_library_frame.db")
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.execute(
            "CREATE TABLE art_library (content_id TEXT PRIMARY KEY, created_at TIMESTAMP, "
            "last_displayed_at TIMESTAMP, on_tv INTEGER DEFAULT 0, is_favorite INTEGER DEFAULT 0, "
            "tags TEXT, category TEXT, source_file TEXT, deleted_at TIMESTAMP, "
            "width INTEGER, height INTEGER)"
        )
    return path


@pytest.fixture
def library(tmp_path, replica_path):
    runtime = MagicMock(spec=LibraryRuntime)
    runtime.replica_path = replica_path
    runtime.cache = FrameCache(tmp_path / "cache")
    runtime.sync = MagicMock()
    runtime.client = MagicMock()
    runtime.saved_rotations = None
    return runtime


@pytest.fixture
async def frame(hass, library, frame_db):
    tv = MagicMock(name="tv")
    tv.async_get_artmode_status = AsyncMock(return_value="on")
    tv.async_get_library_data = AsyncMock(return_value={"items": []})
    entry = MockConfigEntry(domain=DOMAIN, data={"host": "frame.local"}, options={}, title="Living")
    entry.add_to_hass(hass)
    runtime = FrameRuntime(hass, entry, tv, library, frame_db, rng=random.Random(0))
    await runtime.async_load()
    # Fill and trim talk to the TV; these tests are about the entities.
    runtime.request_fill = MagicMock()
    entry.runtime_data = SamsungFrameRuntimeData(client=tv, frame=runtime)
    yield runtime
    await runtime.async_shutdown()


async def _entities(module, hass, entry):
    add = MagicMock()
    await module.async_setup_entry(hass, entry, add)
    return [entity for call in add.call_args_list for entity in call.args[0]]


def _by_suffix(entities, entry, suffix):
    matches = [e for e in entities if e.unique_id == f"{entry.entry_id}_{suffix}"]
    assert len(matches) == 1, [e.unique_id for e in entities]
    return matches[0]


async def test_rule_text_applies_and_reports_error(hass, frame):
    entry = frame.entry
    entity = _by_suffix(await _entities(text, hass, entry), entry, "rotation_rule")
    entity.hass = hass
    entity.platform = MockEntityPlatform(hass)  # resolves the translated name
    entity.entity_id = "text.living_rotation_rule"
    assert entity.native_max == 255
    assert entity.native_value == ""

    await entity.async_set_value("nature")
    assert entity.native_value == "nature"
    assert frame.playlist().names == ["a.jpg", "b.jpg"]
    with closing(sqlite3.connect(frame.db_path)) as conn:
        assert frame_store.get_rule(conn) == "nature"

    with pytest.raises(HomeAssistantError, match="No art matches"):
        await entity.async_set_value("nothingmatches")
    assert entity.native_value == "nature"
    assert frame.playlist().names == ["a.jpg", "b.jpg"]
    notes = hass.data["persistent_notification"]
    note_id = f"frame_rule_error_{entry.entry_id}"
    assert note_id in notes
    assert "No art matches" in notes[note_id]["message"]

    await entity.async_set_value("city")
    assert note_id not in hass.data["persistent_notification"]
    assert entity.native_value == "city"


@pytest.fixture
async def pending_rule_issue(hass, hass_storage, frame):
    with closing(sqlite3.connect(frame.db_path)) as conn, conn:
        conn.execute("INSERT INTO frame_state VALUES (?, ?)", ("pending_rule", "nature"))
    issue_id = f"rule_differs_{frame.entry.entry_id}"
    hass_storage[ir.STORAGE_KEY] = {
        "key": ir.STORAGE_KEY,
        "version": 1,
        "minor_version": 4,
        "data": {"issues": [{
            "breaks_in_ha_version": None,
            "config_entry_id": None,
            "config_subentry_id": None,
            "created": "2026-01-04T12:00:00+00:00",
            "data": {"entry_id": frame.entry.entry_id},
            "dismissed_version": None,
            "domain": DOMAIN,
            "is_fixable": True,
            "is_persistent": True,
            "issue_id": issue_id,
            "issue_domain": None,
            "learn_more_url": None,
            "severity": "warning",
            "translation_key": "rule_differs",
            "translation_placeholders": {
                "frame": frame.entry.title, "rule": "nature", "playlist_count": "1", "rule_count": "2",
            },
        }]},
    }
    await ir.async_load(hass)
    frame.entry.mock_state(hass, ConfigEntryState.LOADED)
    try:
        yield issue_id
    finally:
        frame.entry.mock_state(hass, ConfigEntryState.NOT_LOADED)


@pytest.mark.parametrize("outcome", ["applied", "no_pending_rule", "rule_not_applied"])
async def test_existing_pending_rule_repair(hass, frame, pending_rule_issue, outcome):
    from homeassistant.components.repairs import repairs_flow_manager

    assert await async_setup_component(hass, DOMAIN, {})
    assert await async_setup_component(hass, "repairs", {})
    registry = ir.async_get(hass)
    issue = registry.async_get_issue(DOMAIN, pending_rule_issue)
    assert issue.active and issue.is_persistent and issue.is_fixable
    manager = repairs_flow_manager(hass)
    form = await manager.async_init(DOMAIN, context={"issue_id": pending_rule_issue})
    assert form["type"] == "form"
    if outcome != "applied":
        with closing(sqlite3.connect(frame.db_path)) as conn, conn:
            if outcome == "no_pending_rule":
                conn.execute("DELETE FROM frame_state WHERE key = 'pending_rule'")
            else:
                conn.execute("UPDATE frame_state SET value = 'nothingmatches' WHERE key = 'pending_rule'")

    result = await manager.async_configure(form["flow_id"], {})

    issue = registry.async_get_issue(DOMAIN, pending_rule_issue)
    with closing(sqlite3.connect(frame.db_path)) as conn:
        if outcome == "applied":
            assert result["type"] == "create_entry"
            assert frame_store.get_rule(conn) == "nature"
            assert frame.playlist().names == ["a.jpg", "b.jpg"]
        else:
            assert result["type"] == "abort"
            assert result["reason"] == outcome
            assert not frame_store.get_rule(conn)
        if outcome == "rule_not_applied":
            assert pending_rule(conn) == "nothingmatches"
            assert issue is not None
        else:
            assert not pending_rule(conn)
            assert issue is None


async def test_user_rule_clears_existing_pending_rule_and_issue(hass, frame, pending_rule_issue):
    assert await frame.set_rule("city") is None
    with closing(sqlite3.connect(frame.db_path)) as conn:
        assert frame_store.get_rule(conn) == "city"
        assert not pending_rule(conn)
    assert ir.async_get(hass).async_get_issue(DOMAIN, pending_rule_issue) is None


async def test_buttons_call_runtime(hass, frame):
    entry = frame.entry
    entities = await _entities(button, hass, entry)
    calls = {}
    for suffix in ("next", "previous", "shuffle", "trim_tv"):
        mock = AsyncMock()
        setattr(frame, suffix, mock)
        calls[suffix] = mock
    for suffix, mock in calls.items():
        await _by_suffix(entities, entry, suffix).async_press()
        mock.assert_awaited_once_with()
    # The four playlist buttons plus Reset TV connection.
    assert len(entities) == 5
    _by_suffix(entities, entry, "reset_tv_connection")


async def test_window_numbers_persist(hass, frame, library):
    entry = frame.entry
    entities = await _entities(number, hass, entry)
    tv_window = _by_suffix(entities, entry, "tv_window")
    ha_window = _by_suffix(entities, entry, "ha_window")
    for entity in (tv_window, ha_window):
        entity.hass = hass
        entity.async_write_ha_state = MagicMock()
    assert (tv_window.native_min_value, tv_window.native_max_value) == (0, 50)
    assert (ha_window.native_min_value, ha_window.native_max_value) == (0, 100)
    assert tv_window.native_step == ha_window.native_step == 1
    assert tv_window.native_value == 15
    assert ha_window.native_value == 15

    frame.request_fill = MagicMock()
    await tv_window.async_set_native_value(20)
    await ha_window.async_set_native_value(40)

    assert entry.options["tv_window"] == 20
    assert entry.options["ha_window"] == 40
    assert tv_window.native_value == 20
    assert frame.windows() == WindowConfig(tv=20, ha=40)
    assert library.sync.request_run.call_count >= 2
    assert frame.request_fill.call_count >= 2


async def test_window_options_applied_without_reload(hass, frame, library):
    """The options update listener applies window keys in place."""
    entry = frame.entry
    frame.request_fill = MagicMock()
    hass.config_entries.async_update_entry(entry, options={"tv_window": 5, "ha_window": 7})
    with patch.object(hass.config_entries, "async_schedule_reload") as reload:
        await api_init.async_update_options(hass, entry)
    reload.assert_not_called()
    assert frame.windows() == WindowConfig(tv=5, ha=7)
    library.sync.request_run.assert_called()
    frame.request_fill.assert_called()


async def test_only_rotation_turning_on_starts_a_session(hass, frame):
    """3.3.0: an options write starts an Art Mode session only when Rotation turns on."""
    entry = frame.entry
    frame.request_fill = MagicMock()
    hass.config_entries.async_update_entry(
        entry, options={"slideshow_enabled": False, "slideshow_interval": 15}
    )
    with patch.object(frame.account, "start_session") as start:
        await api_init.async_update_options(hass, entry)
        hass.config_entries.async_update_entry(
            entry, options={**entry.options, "tv_window": 5, "ha_window": 7}
        )
        await api_init.async_update_options(hass, entry)
        hass.config_entries.async_update_entry(
            entry, options={**entry.options, "slideshow_interval": 30}
        )
        await api_init.async_update_options(hass, entry)
        start.assert_not_called()

        hass.config_entries.async_update_entry(
            entry, options={**entry.options, "slideshow_enabled": True}
        )
        await api_init.async_update_options(hass, entry)
        start.assert_called_once()

        # Further writes while it stays on start nothing new.
        hass.config_entries.async_update_entry(
            entry, options={**entry.options, "slideshow_interval": 45}
        )
        await api_init.async_update_options(hass, entry)
        start.assert_called_once()


async def test_removed_entities_absent(hass, frame):
    entry = frame.entry
    unique_ids = set()
    for module in (text, select, switch, number, button):
        unique_ids |= {e.unique_id for e in await _entities(module, hass, entry)}
    for suffix in REMOVED_SUFFIXES:
        assert f"{entry.entry_id}_{suffix}" not in unique_ids
    # Kept entities.
    for suffix in ("slideshow_enabled", "slideshow_interval", "matte_style"):
        assert f"{entry.entry_id}_{suffix}" in unique_ids


async def test_frame_setup_removes_superseded_registry_entries(
    hass, tmp_path, library_loaded
):
    entry = MockConfigEntry(domain=DOMAIN, data={"host": "frame.local"}, options={})
    entry.add_to_hass(hass)
    registry = er.async_get(hass)
    platforms = {"slideshow_filter": "text", "slideshow_source": "select", "favorites_filter": "switch"}
    for suffix, platform in platforms.items():
        registry.async_get_or_create(
            platform, DOMAIN, f"{entry.entry_id}_{suffix}", config_entry=entry
        )
    kept = registry.async_get_or_create(
        "switch", DOMAIN, f"{entry.entry_id}_slideshow_enabled", config_entry=entry
    )
    client = MagicMock()
    client.token = None
    client.async_initialize_database = AsyncMock()
    client.async_connect_and_pair = AsyncMock()
    client.async_disconnect = AsyncMock()

    with (
        patch.object(hass.config, "path", side_effect=lambda *parts: str(tmp_path.joinpath(*parts))),
        patch(
            "custom_components.frame_curator.api.SamsungFrameClient",
            return_value=client,
        ),
        patch.object(hass.config_entries, "async_forward_entry_setups", AsyncMock()),
    ):
        assert await api_init.async_setup_entry(hass, entry)
        # Idempotent: a second pass finds nothing to remove.
        api_init._remove_superseded_entities(hass, entry)

    for suffix, platform in platforms.items():
        assert registry.async_get_entity_id(platform, DOMAIN, f"{entry.entry_id}_{suffix}") is None
    # Kept (the 3.1 entity-ID migration may rename it, so look it up by unique ID).
    assert registry.async_get_entity_id("switch", DOMAIN, kept.unique_id) is not None
    assert "button" in api_init.PLATFORMS

    with patch.object(hass.config_entries, "async_unload_platforms", AsyncMock(return_value=True)):
        assert await api_init.async_unload_entry(hass, entry)


async def test_playlist_sensor_attributes(hass, frame, library):
    entry = frame.entry
    entities = await _entities(sensor, hass, entry)
    playlist_sensor = _by_suffix(entities, entry, "playlist")
    # The gallery sensor is gone (3.1.0): the playlist is the frame's only sensor.
    assert [e.unique_id for e in entities] == [f"{entry.entry_id}_playlist"]

    playlist_sensor.hass = hass
    playlist_sensor.entity_id = "sensor.living_playlist"
    writes = MagicMock()
    playlist_sensor.async_schedule_update_ha_state = writes
    await playlist_sensor.async_added_to_hass()

    with closing(sqlite3.connect(frame.db_path)) as conn, conn:
        frame_store.ensure_frame_schema(conn)
        frame_store.save_playlist(conn, Playlist(["a.jpg", "b.jpg", "c.jpg"], 1))
        conn.execute(
            "INSERT INTO art_library (content_id, on_tv, source_file, name) "
            "VALUES ('MY_A', 1, '/media/frameart_cache/a.jpg', 'a.jpg')"
        )
    await frame.async_load()
    (library.cache.root).mkdir(parents=True, exist_ok=True)
    (library.cache.root / "b.jpg").write_bytes(b"data")
    (library.cache.root / "c.jpg").write_bytes(b"data")
    await frame.set_rule("nature, city")

    # Every playlist change asks the sensor to refresh.
    writes.assert_called_with(True)
    await playlist_sensor.async_update()
    assert playlist_sensor.native_value == 3
    attrs = playlist_sensor.extra_state_attributes
    assert attrs["cursor"] == 1
    assert attrs["current"] == "b.jpg"
    assert attrs["rule"] == "nature, city"
    assert attrs["on_tv_count"] == 1
    assert attrs["cached_count"] == 2

    # The sync result refreshes it too (the cache changed).
    writes.reset_mock()
    async_dispatcher_send(hass, SIGNAL_SYNC_STATUS, SyncStatus(None, 0, 0, 0, None))
    await hass.async_block_till_done()
    writes.assert_called_with(True)

    playlist_sensor._call_on_remove_callbacks()
    writes.reset_mock()
    await frame.shuffle()
    writes.assert_not_called()


async def test_frame_without_runtime_adds_no_sensors(hass, library_loaded):
    """No frame runtime, no playlist sensor, and no library gallery in its place."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={"host": "frame.local"},
        unique_id="frame-no-runtime",
    )
    entry.add_to_hass(hass)
    entry.runtime_data = SamsungFrameRuntimeData(client=MagicMock())
    add_entities = MagicMock()

    await sensor.async_setup_entry(hass, entry, add_entities)

    add_entities.assert_not_called()


async def test_sync_sensor_reports_error(hass):
    entry = MockConfigEntry(
        domain=DOMAIN,
        version=4,
        unique_id="library",
        data={CONF_KIND: KIND_LIBRARY, CONF_ROLE: ROLE_PRIMARY},
    )
    entry.add_to_hass(hass)
    runtime = MagicMock(spec=LibraryRuntime)
    runtime.sync = MagicMock()
    runtime.sync.status = SyncStatus(None, 0, 0, 0, None)
    runtime.focus = None  # no smart-crop back-fill: sync and images sensors only
    entry.runtime_data = runtime

    entities = await _entities(sensor, hass, entry)
    assert sorted(e.unique_id for e in entities) == [
        f"{entry.entry_id}_images",
        f"{entry.entry_id}_library_sync",
    ]
    sync_sensor = _by_suffix(entities, entry, "library_sync")
    assert sync_sensor.device_info.identifiers == {(DOMAIN, "library")}
    assert sync_sensor.device_info.name == "Frame Curator library"

    sync_sensor.hass = hass
    sync_sensor.entity_id = "sensor.frame_curator_library_sync"
    sync_sensor.async_write_ha_state = MagicMock()
    await sync_sensor.async_added_to_hass()

    when = datetime(2026, 12, 1, 9, 30, tzinfo=UTC)
    async_dispatcher_send(hass, SIGNAL_SYNC_STATUS, SyncStatus(when, 12, 3456, 2, "source down"))
    await hass.async_block_till_done()
    sync_sensor.async_write_ha_state.assert_called()
    assert sync_sensor.native_value == "error"
    assert sync_sensor.entity_category == "diagnostic"
    attrs = sync_sensor.extra_state_attributes
    assert attrs == {
        "last_run": when.isoformat(),
        "items": 12,
        "cached_bytes": 3456,
        "pending": 2,
        "last_error": "source down",
        "error_code": None,
    }

    async_dispatcher_send(hass, SIGNAL_SYNC_STATUS, SyncStatus(when, 12, 3456, 0, None))
    await hass.async_block_till_done()
    assert sync_sensor.native_value == "ok"
    sync_sensor._call_on_remove_callbacks()


@pytest.mark.parametrize("code", ["key_refused", None])
async def test_sensor_shows_error_code(hass, code):
    runtime = MagicMock(spec=LibraryRuntime)
    runtime.sync = MagicMock()
    runtime.sync.status = SyncStatus(None, 0, 0, 0, "refused", error_code=code)

    entity = sensor.LibrarySyncSensor(MockConfigEntry(domain=DOMAIN), runtime)

    assert entity.extra_state_attributes["error_code"] == code


async def test_auto_shuffle_switch(hass, frame):
    entry = frame.entry
    entity = _by_suffix(await _entities(switch, hass, entry), entry, "auto_shuffle")
    entity.hass = hass
    entity.async_write_ha_state = MagicMock()
    assert entity.translation_key == "rotation_auto_shuffle"
    assert entity.is_on is False

    await entity.async_turn_on()
    assert entity.is_on is True
    assert frame.auto_shuffle() is True
    with closing(sqlite3.connect(frame.db_path)) as conn:
        assert frame_store.get_auto_shuffle(conn) is True

    await entity.async_turn_off()
    assert entity.is_on is False
    assert frame.auto_shuffle() is False
