"""Version 3 -> 4: one frame entry becomes a library entry plus a frame.

The fixture mirrors the live box: ~50 library rows, 45 of them tagged
``current rotation`` (mixed case), ``processed_at`` out of insertion order,
one ``local_art`` favourite and one legacy content-ID favourite.
"""

from __future__ import annotations

import asyncio
import sqlite3
import threading
from contextlib import closing
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from homeassistant.config_entries import ConfigEntryState
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import issue_registry as ir
from homeassistant.setup import async_setup_component

from custom_components.frame_curator import async_migrate_entry, frame_store, migration
from custom_components.frame_curator.const import (
    CONF_CLIENT_KEYS,
    CONF_INTERNAL_KEY,
    CONF_KIND,
    CONF_ROLE,
    DB_DIR,
    DB_FILE,
    DOMAIN,
    KIND_FRAME,
    KIND_LIBRARY,
    ROLE_PRIMARY,
)
from custom_components.frame_curator.library_db import ensure_library_schema
from custom_components.frame_curator.library_guard import curator_lock
from custom_components.frame_curator.migration import (
    CONF_MIGRATE_FRAME_DATA,
    CONF_PENDING_LIBRARY,
    MigrationReport,
    async_migrate_frame_data,
    migrate_frame_data,
)
from custom_components.frame_curator.playlist import Playlist
from custom_components.frame_curator.roles import library_entry
from custom_components.frame_curator.rules import picture_id
from custom_components.frame_curator.share_auth import keys_from_options, verify
from tests.ha_helpers import MockConfigEntry

PKG = "custom_components.frame_curator"
LOOPBACK = "http://127.0.0.1:8123/api/frame_curator/share/library"

ROWS = 50
MARKED = 45
LOCAL_FAVOURITE = "art_46.jpg"
LEGACY_FAVOURITE = "art_10.jpg"
CURRENT = "art_20.jpg"

V3_OPTIONS = {
    "library_dir": "LIBDIR",  # replaced with the tmp path
    "inbox_dir": "INBOXDIR",
    "ai_provider": "gemini",
    "gemini_api_key": "GEMINI-SECRET",
    "gemini_model": "gemini-x",
    "slideshow_enabled": True,
    "slideshow_interval": 120,
    "matte_style": "none",
    "mac_address": "aa:bb:cc:dd:ee:ff",
    "slideshow_source_type": "Tags",
    "slideshow_filter": "landscape",
    "favorites_filter_enabled": False,
    "cleanup_max_items": 50,
    "cleanup_dry_run": True,
}
LIBRARY_KEYS = ("library_dir", "inbox_dir", "ai_provider", "gemini_api_key", "gemini_model")
REMOVED_KEYS = (
    "slideshow_source_type",
    "slideshow_filter",
    "favorites_filter_enabled",
    "cleanup_max_items",
    "cleanup_dry_run",
)


def _tags(idx: int) -> str:
    if idx >= MARKED:
        return "landscape"
    return ("Current Rotation,landscape,sel", "landscape, current rotation, sel, sea", "CURRENT ROTATION, sel")[
        idx % 3
    ]


def _processed_at(idx: int) -> str:
    # 7 and 50 are coprime: every row gets its own minute, out of insertion order.
    return f"2026-01-01T00:{(idx * 7) % ROWS:02d}:00"


def expected_markers() -> list[str]:
    marked = sorted(range(MARKED), key=_processed_at)
    return [f"art_{idx:02d}.jpg" for idx in marked]


def build_fixture(config_dir: Path, entry_id: str, *, with_markers: bool = True) -> tuple[str, str, str]:
    """Create the shared library DB and the frame DB; return (library_db, frame_db, library_dir)."""
    db_dir = config_dir / DB_DIR
    db_dir.mkdir(parents=True, exist_ok=True)
    library_dir = config_dir / "media" / "FrameArt" / "library"
    library_dir.mkdir(parents=True, exist_ok=True)
    library_db = db_dir / DB_FILE
    with closing(sqlite3.connect(library_db)) as conn, conn:
        conn.execute(
            "CREATE TABLE local_art (file_path TEXT PRIMARY KEY, tags TEXT, description TEXT, "
            "processed_at TIMESTAMP, width INTEGER, height INTEGER, file_size INTEGER, "
            "is_favorite INTEGER DEFAULT 0)"
        )
        for idx in range(ROWS):
            tags = _tags(idx) if with_markers else "sel"
            processed_at = _processed_at(idx)
            conn.execute(
                "INSERT INTO local_art (file_path, tags, description, processed_at, width, height, "
                "file_size, is_favorite) VALUES (?, ?, ?, ?, 3840, 2160, 1000, ?)",
                (
                    f"{library_dir}/art_{idx:02d}.jpg",
                    tags,
                    f"art {idx}",
                    processed_at,
                    1 if f"art_{idx:02d}.jpg" == LOCAL_FAVOURITE else 0,
                ),
            )
        ensure_library_schema(conn)
    frame_db = db_dir / f"art_library_{entry_id}.db"
    with closing(sqlite3.connect(frame_db)) as conn, conn:
        conn.execute(
            "CREATE TABLE art_library (content_id TEXT PRIMARY KEY, created_at TIMESTAMP, "
            "last_displayed_at TIMESTAMP, on_tv INTEGER DEFAULT 0, is_favorite INTEGER DEFAULT 0, "
            "tags TEXT, category TEXT, source_file TEXT, deleted_at TIMESTAMP, width INTEGER, "
            "height INTEGER)"
        )
        conn.executemany(
            "INSERT INTO art_library (content_id, created_at, on_tv, is_favorite, source_file) "
            "VALUES (?, '2026-01-01', ?, ?, ?)",
            [
                ("MY-F1", 1, 1, f"{library_dir}/{LEGACY_FAVOURITE}"),
                ("MY-CUR", 1, 0, f"{library_dir}/{CURRENT}"),
                ("MY-MANUAL", 1, 1, None),  # a favourite with no name: not copied
            ],
        )
    return str(library_db), str(frame_db), str(library_dir)


def _library_tags(library_db: str) -> dict[str, str]:
    with closing(sqlite3.connect(library_db)) as conn:
        return dict(conn.execute("SELECT name, tags FROM local_art"))


def _frame(frame_db: str):
    with closing(sqlite3.connect(frame_db)) as conn:
        return (
            frame_store.load_playlist(conn),
            frame_store.get_rule(conn),
            frame_store.favorites(conn),
            dict(conn.execute("SELECT key, value FROM frame_state")),
        )


async def test_two_legacy_frames_copy_the_same_rotation(hass, tmp_path):
    library_db, first_db, library = build_fixture(tmp_path, "E1")
    second_db = str(Path(first_db).with_name("art_library_E2.db"))
    Path(second_db).write_bytes(Path(first_db).read_bytes())
    first, second = _migrated_frame(hass, "E1"), _migrated_frame(hass, "E2")

    for entry, db in ((first, first_db), (second, second_db)):
        await async_migrate_frame_data(hass, entry, frame_db=db, library_db=library_db, name_dirs=[library])

    assert _frame(first_db)[0].names == _frame(second_db)[0].names == expected_markers()


async def test_legacy_migration_waits_for_curator(hass, tmp_path, monkeypatch):
    library_db, frame_db, library = build_fixture(tmp_path, "E1")
    entered = threading.Event()
    real_migrate = migration.migrate_frame_data

    def mark_migration(*args, **kwargs):
        entered.set()
        return real_migrate(*args, **kwargs)

    monkeypatch.setattr(migration, "migrate_frame_data", mark_migration)
    lock = curator_lock(hass)
    async with lock:
        task = asyncio.create_task(async_migrate_frame_data(
            hass, _migrated_frame(hass), frame_db=frame_db, library_db=library_db, name_dirs=[library],
        ))
        # Give an unguarded executor call a chance to start before release.
        started = await asyncio.to_thread(entered.wait, 0.1)
    await task
    assert not started
    assert _frame(frame_db)[0].names == expected_markers()


# -- the blocking data function ---------------------------------------------


def test_playlist_built_from_markers(tmp_path):
    library_db, frame_db, library_dir = build_fixture(tmp_path, "E1")
    before = _library_tags(library_db)

    result = migrate_frame_data(
        frame_db, library_db, rule=None, current_content_id="MY-CUR", name_dirs=[library_dir]
    )

    assert result.done
    assert result.report == MigrationReport(playlist=MARKED, rule_count=None, stripped=MARKED)
    playlist, rule, favourites, state = _frame(frame_db)
    assert playlist.names == expected_markers()
    assert playlist.cursor == expected_markers().index(CURRENT)
    assert rule == ""
    assert favourites == {LOCAL_FAVOURITE, LEGACY_FAVOURITE}
    assert state["migrated_v4"] == "1"

    after = _library_tags(library_db)
    assert after["art_00.jpg"] == "landscape,sel"
    assert after["art_01.jpg"] == "landscape, sel, sea"
    assert after["art_02.jpg"] == "sel"
    assert not any("rotation" in tags.lower() for tags in after.values())
    # Unmarked rows are untouched.
    for idx in range(MARKED, ROWS):
        assert after[f"art_{idx:02d}.jpg"] == before[f"art_{idx:02d}.jpg"]


def test_cursor_starts_at_zero_when_current_not_marked(tmp_path):
    library_db, frame_db, library_dir = build_fixture(tmp_path, "E1")
    migrate_frame_data(frame_db, library_db, rule=None, current_content_id="UNKNOWN", name_dirs=[library_dir])
    assert _frame(frame_db)[0].cursor == 0


def test_strip_only_after_readback(tmp_path):
    library_db, frame_db, library_dir = build_fixture(tmp_path, "E1")
    before = _library_tags(library_db)

    with patch.object(migration, "_read_back", return_value=expected_markers()[:-1]):
        result = migrate_frame_data(
            frame_db, library_db, rule="landscape", current_content_id=None, name_dirs=[library_dir]
        )

    assert not result.done
    assert _library_tags(library_db) == before
    _playlist, rule, favourites, state = _frame(frame_db)
    assert "migrated_v4" not in state
    assert rule == ""
    assert favourites == set()


def test_matching_rule_is_stored_without_issue(tmp_path):
    library_db, frame_db, library_dir = build_fixture(tmp_path, "E1")
    result = migrate_frame_data(frame_db, library_db, rule="sel", current_content_id=None, name_dirs=[library_dir])
    assert result.report.rule_count == MARKED
    assert not result.rule_differs
    _playlist, rule, _fav, state = _frame(frame_db)
    assert rule == "sel"
    assert "pending_rule" not in state


def test_rule_selection_honours_picture_exceptions():
    """3.4.0: the migration's matcher applies +#id / -#id like the playlist does."""
    rows = [("a.jpg", "sea", 0), ("b.jpg", "sea", 0), ("c.jpg", "hill", 0)]
    rule = f"sea-#{picture_id('a.jpg')}, +#{picture_id('c.jpg')}"
    assert migration._rule_selection(rule, rows, set()) == ["b.jpg", "c.jpg"]
    assert migration._rule_selection(f"-#{picture_id('a.jpg')}", rows, set()) is None


def test_rerun_after_strip_keeps_playlist(tmp_path):
    """A run interrupted after the strip must not empty the playlist."""
    library_db, frame_db, library_dir = build_fixture(tmp_path, "E1")
    migrate_frame_data(frame_db, library_db, rule=None, current_content_id=None, name_dirs=[library_dir])
    with closing(sqlite3.connect(frame_db)) as conn, conn:
        conn.execute("DELETE FROM frame_state WHERE key = 'migrated_v4'")

    result = migrate_frame_data(frame_db, library_db, rule=None, current_content_id=None, name_dirs=[library_dir])

    assert result.done
    assert result.report == MigrationReport(playlist=MARKED, rule_count=None, stripped=0)
    assert _frame(frame_db)[0].names == expected_markers()


# -- the async wrapper: rule helper, repair issues, once only ----------------


def _migrated_frame(hass, entry_id="E1", title="Living Room Frame") -> MockConfigEntry:
    entry = MockConfigEntry(
        domain=DOMAIN,
        version=4,
        entry_id=entry_id,
        title=title,
        data={"host": "1.2.3.4", CONF_KIND: KIND_FRAME, CONF_MIGRATE_FRAME_DATA: True},
    )
    entry.add_to_hass(hass)
    return entry


async def test_rule_mismatch_raises_repair(hass, tmp_path):
    library_db, frame_db, library_dir = build_fixture(tmp_path, "E1")
    entry = _migrated_frame(hass)
    hass.states.async_set("input_text.frame_art_rule", "landscape")

    report = await async_migrate_frame_data(
        hass, entry, frame_db=frame_db, library_db=library_db, name_dirs=[library_dir]
    )

    assert report == MigrationReport(playlist=MARKED, rule_count=35, stripped=MARKED)
    issue = ir.async_get(hass).async_get_issue(DOMAIN, f"rule_differs_{entry.entry_id}")
    assert issue is not None
    assert issue.is_fixable
    assert issue.translation_placeholders["playlist_count"] == "45"
    assert issue.translation_placeholders["rule_count"] == "35"
    # The playlist is kept, and the rule is not applied (nor re-applied by a sync).
    playlist, rule, _fav, state = _frame(frame_db)
    assert playlist.names == expected_markers()
    assert rule == ""
    assert state["pending_rule"] == "landscape"
    assert CONF_MIGRATE_FRAME_DATA not in entry.data


async def test_readback_mismatch_raises_incomplete_issue(hass, tmp_path):
    library_db, frame_db, library_dir = build_fixture(tmp_path, "E1")
    entry = _migrated_frame(hass)
    with patch.object(migration, "_read_back", return_value=[]):
        await async_migrate_frame_data(hass, entry, frame_db=frame_db, library_db=library_db)
    assert ir.async_get(hass).async_get_issue(DOMAIN, f"migration_incomplete_{entry.entry_id}")
    # Retried at the next start.
    assert entry.data[CONF_MIGRATE_FRAME_DATA] is True


async def test_frame_data_migration_runs_once(hass, tmp_path):
    library_db, frame_db, library_dir = build_fixture(tmp_path, "E1")
    entry = _migrated_frame(hass)
    first = await async_migrate_frame_data(
        hass, entry, frame_db=frame_db, library_db=library_db, name_dirs=[library_dir]
    )
    assert first.playlist == MARKED

    # Something marks a row again later: a second setup must not touch it.
    with closing(sqlite3.connect(library_db)) as conn, conn:
        conn.execute("UPDATE local_art SET tags = 'current rotation' WHERE name = 'art_49.jpg'")
    assert await async_migrate_frame_data(hass, entry, frame_db=frame_db, library_db=library_db) is None
    # Even with the entry flag back, the frame_state flag holds.
    hass.config_entries.async_update_entry(entry, data={**entry.data, CONF_MIGRATE_FRAME_DATA: True})
    await async_migrate_frame_data(hass, entry, frame_db=frame_db, library_db=library_db)
    assert _library_tags(library_db)["art_49.jpg"] == "current rotation"
    assert _frame(frame_db)[0].names == expected_markers()


# -- config entries -----------------------------------------------------------


def _v3_entry(options: dict | None = None, entry_id: str = "E1", title="Living Room Frame") -> MockConfigEntry:
    return MockConfigEntry(
        domain=DOMAIN,
        version=3,
        entry_id=entry_id,
        title=title,
        data={"host": "1.2.3.4", "token": "TOKEN"},
        options=dict(options if options is not None else V3_OPTIONS),
    )


async def test_moved_options_removed_from_frame(hass):
    entry = _v3_entry()
    entry.add_to_hass(hass)

    assert await async_migrate_entry(hass, entry)

    assert entry.version == 4
    assert entry.data[CONF_KIND] == KIND_FRAME
    assert entry.data[CONF_MIGRATE_FRAME_DATA] is True
    assert entry.data[CONF_PENDING_LIBRARY] == {key: V3_OPTIONS[key] for key in LIBRARY_KEYS}
    for key in (*LIBRARY_KEYS, *REMOVED_KEYS):
        assert key not in entry.options, key
    for key in ("slideshow_enabled", "slideshow_interval", "matte_style", "mac_address"):
        assert entry.options[key] == V3_OPTIONS[key]


async def test_second_v3_entry_reuses_library(hass):
    first = _v3_entry()
    second = _v3_entry(
        {**V3_OPTIONS, "library_dir": "/media/other"}, entry_id="E2", title="Bedroom Frame"
    )
    first.add_to_hass(hass)
    second.add_to_hass(hass)

    assert await async_migrate_entry(hass, first)
    assert await async_migrate_entry(hass, second)

    assert CONF_PENDING_LIBRARY in first.data
    assert CONF_PENDING_LIBRARY not in second.data
    assert second.data[CONF_KIND] == KIND_FRAME
    assert second.options["library_dir"] == "/media/other"
    for key in REMOVED_KEYS:
        assert key not in second.options

    # One library entry, created from the first frame's stash. (Setting the
    # new entry up is covered by the whole-path tests below.)
    with patch.object(hass.config_entries, "async_setup", AsyncMock(return_value=True)):
        await migration.async_ensure_library(hass, first)
        await migration.async_ensure_library(hass, second)
        await hass.async_block_till_done()
    libraries = [e for e in hass.config_entries.async_entries(DOMAIN) if e.data.get(CONF_KIND) == KIND_LIBRARY]
    assert len(libraries) == 1
    assert libraries[0].options["library_dir"] == V3_OPTIONS["library_dir"]
    assert CONF_PENDING_LIBRARY not in first.data


async def test_existing_library_gets_no_stash(hass):
    library = MockConfigEntry(
        domain=DOMAIN, version=4, unique_id="library", data={CONF_KIND: KIND_LIBRARY, CONF_ROLE: ROLE_PRIMARY}
    )
    library.add_to_hass(hass)
    entry = _v3_entry()
    entry.add_to_hass(hass)
    assert await async_migrate_entry(hass, entry)
    assert CONF_PENDING_LIBRARY not in entry.data


# -- the whole path through Home Assistant -------------------------------------


@pytest.fixture
async def live_box(hass, tmp_path, aioclient_mock):
    """A v3 install: config dir, DBs, rule helper, superseded registry entries."""
    assert await async_setup_component(hass, "http", {})
    hass.config.api = None
    config_dir = tmp_path / "config"
    config_dir.mkdir()
    hass.config.config_dir = str(config_dir)
    aioclient_mock.get(LOOPBACK, status=304)

    entry = _v3_entry()
    library_db, frame_db, library_dir = build_fixture(config_dir, entry.entry_id)
    entry = _v3_entry(
        {**V3_OPTIONS, "library_dir": library_dir, "inbox_dir": str(config_dir / "media" / "inbox")}
    )
    entry.add_to_hass(hass)
    hass.states.async_set("input_text.frame_art_rule", "landscape")

    registry = er.async_get(hass)
    for platform, suffix in (
        ("text", "slideshow_filter"),
        ("select", "slideshow_source"),
        ("switch", "favorites_filter"),
    ):
        registry.async_get_or_create(platform, DOMAIN, f"{entry.entry_id}_{suffix}", config_entry=entry)

    client = MagicMock()
    client.host = "1.2.3.4"
    client.token = "TOKEN"
    client.async_initialize_database = AsyncMock()
    client.async_connect_and_pair = AsyncMock()
    client.async_get_state = AsyncMock(return_value={"status": "on", "content_id": "MY-CUR"})
    client.async_disconnect = AsyncMock()

    cache = tmp_path / "frameart_cache"
    with (
        patch(f"{PKG}.api.SamsungFrameClient", return_value=client),
        patch(f"{PKG}.library_runtime.CACHE_DIR", cache),
        patch(f"{PKG}.CACHE_DIR", cache),
        patch(f"{PKG}.library_runtime.async_backfill", AsyncMock()),
        patch.object(hass.config_entries, "async_forward_entry_setups", AsyncMock()),
    ):
        yield entry, library_db, frame_db
        await hass.config_entries.async_unload(entry.entry_id)
        library = library_entry(hass)
        if library is not None:
            await hass.config_entries.async_unload(library.entry_id)
        await hass.async_block_till_done()


@pytest.mark.no_library
async def test_v3_entry_splits_into_library_and_frame(hass, live_box):
    entry, library_db, frame_db = live_box

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    library = library_entry(hass)
    assert library is not None
    assert library.state is ConfigEntryState.LOADED
    assert library.version == 4
    assert library.unique_id == "library"
    assert library.data[CONF_KIND] == KIND_LIBRARY
    assert library.data[CONF_ROLE] == ROLE_PRIMARY
    for key in LIBRARY_KEYS:
        assert library.options[key] == entry_options_before(key, library_db)
    keys = keys_from_options(library.options)
    assert library.options[CONF_CLIENT_KEYS]
    assert verify(f"Bearer {library.data[CONF_INTERNAL_KEY]}", keys) is not None

    assert entry.state is ConfigEntryState.LOADED
    assert entry.version == 4
    assert entry.data[CONF_KIND] == KIND_FRAME
    assert CONF_PENDING_LIBRARY not in entry.data
    assert CONF_MIGRATE_FRAME_DATA not in entry.data
    for key in (*LIBRARY_KEYS, *REMOVED_KEYS):
        assert key not in entry.options

    frame = entry.runtime_data.frame
    assert frame.playlist().names == expected_markers()
    assert frame.playlist().cursor == expected_markers().index(CURRENT)
    assert frame.rule() == ""
    assert not any("rotation" in tags.lower() for tags in _library_tags(library_db).values())
    assert ir.async_get(hass).async_get_issue(DOMAIN, f"rule_differs_{entry.entry_id}")
    assert _frame(frame_db)[2] == {LOCAL_FAVOURITE, LEGACY_FAVOURITE}


def entry_options_before(key: str, library_db: str) -> str:
    if key == "library_dir":
        return str(Path(library_db).parent.parent / "media" / "FrameArt" / "library")
    if key == "inbox_dir":
        return str(Path(library_db).parent.parent / "media" / "inbox")
    return V3_OPTIONS[key]


@pytest.mark.no_library
async def test_removed_entities_deleted_from_registry(hass, live_box):
    entry, _library_db, _frame_db = live_box
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    registry = er.async_get(hass)
    for platform, suffix in (
        ("text", "slideshow_filter"),
        ("select", "slideshow_source"),
        ("switch", "favorites_filter"),
    ):
        assert registry.async_get_entity_id(platform, DOMAIN, f"{entry.entry_id}_{suffix}") is None


async def _fix_flow(hass, issue_id: str):
    from homeassistant.components.repairs import repairs_flow_manager

    assert await async_setup_component(hass, "repairs", {})
    manager = repairs_flow_manager(hass)
    result = await manager.async_init(DOMAIN, data={"issue_id": issue_id})
    assert result["type"] == "form"
    return manager, result


@pytest.mark.no_library
async def test_rule_differs_fix_flow_applies_rule(hass, live_box):
    entry, _library_db, frame_db = live_box
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    issue_id = f"rule_differs_{entry.entry_id}"
    frame = entry.runtime_data.frame

    # The real set_rule runs; only the replica lookup is stubbed.
    members = AsyncMock(return_value=(expected_markers()[:35], None))
    with patch.object(frame, "_members", members):
        manager, result = await _fix_flow(hass, issue_id)
        result = await manager.async_configure(result["flow_id"], {})
    assert result["type"] == "create_entry"
    members.assert_awaited_once_with("landscape")
    _playlist, rule, _fav, state = _frame(frame_db)
    assert rule == "landscape"
    assert "pending_rule" not in state
    assert ir.async_get(hass).async_get_issue(DOMAIN, issue_id) is None


@pytest.mark.no_library
async def test_set_rule_clears_pending_and_repair(hass, live_box):
    entry, _library_db, frame_db = live_box
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    issue_id = f"rule_differs_{entry.entry_id}"
    frame = entry.runtime_data.frame
    assert _frame(frame_db)[3]["pending_rule"] == "landscape"

    # A failed rule leaves the pending rule and the issue alone.
    with patch.object(frame, "_members", AsyncMock(return_value=([], "No art matches"))):
        assert await frame.set_rule("nothing") == "No art matches"
    assert _frame(frame_db)[3]["pending_rule"] == "landscape"
    assert ir.async_get(hass).async_get_issue(DOMAIN, issue_id) is not None

    # The user's own rule supersedes the migrated one.
    with patch.object(frame, "_members", AsyncMock(return_value=(expected_markers()[:10], None))):
        assert await frame.set_rule("sel") is None
    _playlist, rule, _fav, state = _frame(frame_db)
    assert rule == "sel"
    assert "pending_rule" not in state
    assert ir.async_get(hass).async_get_issue(DOMAIN, issue_id) is None


@pytest.mark.no_library
async def test_repair_flow_aborts_without_pending_rule(hass, live_box):
    entry, _library_db, frame_db = live_box
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    issue_id = f"rule_differs_{entry.entry_id}"
    frame = entry.runtime_data.frame

    manager, result = await _fix_flow(hass, issue_id)
    # The pending rule disappears while the form is open.
    with closing(sqlite3.connect(frame_db)) as conn, conn:
        conn.execute("DELETE FROM frame_state WHERE key = 'pending_rule'")
    with patch.object(frame, "set_rule", AsyncMock(return_value=None)) as set_rule:
        result = await manager.async_configure(result["flow_id"], {})
    assert result["type"] == "abort"
    assert result["reason"] == "no_pending_rule"
    set_rule.assert_not_awaited()
    assert ir.async_get(hass).async_get_issue(DOMAIN, issue_id) is None


async def test_missing_rule_helper_logs_and_completes(hass, tmp_path, caplog):
    library_db, frame_db, library_dir = build_fixture(tmp_path, "E1")
    entry = _migrated_frame(hass)

    with caplog.at_level("INFO"):
        report = await async_migrate_frame_data(
            hass, entry, frame_db=frame_db, library_db=library_db, name_dirs=[library_dir]
        )

    assert report == MigrationReport(playlist=MARKED, rule_count=None, stripped=MARKED)
    assert any(
        r.levelname == "INFO" and "input_text.frame_art_rule does not exist" in r.getMessage()
        for r in caplog.records
    )
    assert _frame(frame_db)[3]["migrated_v4"] == "1"
    assert CONF_MIGRATE_FRAME_DATA not in entry.data


async def test_unavailable_rule_helper_retries_next_start(hass, tmp_path, caplog):
    library_db, frame_db, library_dir = build_fixture(tmp_path, "E1")
    entry = _migrated_frame(hass)
    hass.states.async_set("input_text.frame_art_rule", "unavailable")

    with caplog.at_level("WARNING"):
        first = await async_migrate_frame_data(
            hass, entry, frame_db=frame_db, library_db=library_db, name_dirs=[library_dir]
        )

    assert first == MigrationReport(playlist=MARKED, rule_count=None, stripped=MARKED)
    assert any(
        r.levelname == "WARNING" and "input_text.frame_art_rule is unavailable" in r.getMessage()
        for r in caplog.records
    )
    playlist, rule, favourites, state = _frame(frame_db)
    assert "migrated_v4" not in state
    assert rule == ""
    assert entry.data[CONF_MIGRATE_FRAME_DATA] is True
    tags_after_first = _library_tags(library_db)

    # Next start: the helper has loaded.
    hass.states.async_set("input_text.frame_art_rule", "landscape")
    second = await async_migrate_frame_data(
        hass, entry, frame_db=frame_db, library_db=library_db, name_dirs=[library_dir]
    )

    assert second == MigrationReport(playlist=MARKED, rule_count=35, stripped=0)
    playlist2, rule2, favourites2, state2 = _frame(frame_db)
    assert playlist2 == playlist
    assert favourites2 == favourites == {LOCAL_FAVOURITE, LEGACY_FAVOURITE}
    assert state2["pending_rule"] == "landscape"
    assert state2["migrated_v4"] == "1"
    assert _library_tags(library_db) == tags_after_first
    assert ir.async_get(hass).async_get_issue(DOMAIN, f"rule_differs_{entry.entry_id}")
    assert CONF_MIGRATE_FRAME_DATA not in entry.data


def test_retry_keeps_user_playlist_and_retags(tmp_path):
    library_db, frame_db, library_dir = build_fixture(tmp_path, "E1")
    first = migrate_frame_data(
        frame_db, library_db, rule=None, current_content_id=None, name_dirs=[library_dir], complete=False
    )
    assert first.rule_deferred
    assert _frame(frame_db)[3]["selection_migrated"] == "1"

    # Between starts: the user edits the playlist and tags a row by hand.
    markers = expected_markers()
    edited = [markers[0], markers[1], markers[2]]
    with closing(sqlite3.connect(frame_db)) as conn, conn:
        frame_store.save_playlist(conn, Playlist(edited, 1))
    retagged = markers[0]
    with closing(sqlite3.connect(library_db)) as conn, conn:
        conn.execute(
            "UPDATE local_art SET tags = tags || ',current rotation' WHERE name = ?", (retagged,)
        )
    tags_before = _library_tags(library_db)
    favourites_before = _frame(frame_db)[2]

    second = migrate_frame_data(
        frame_db, library_db, rule="landscape", current_content_id=None, name_dirs=[library_dir]
    )

    assert second.done
    assert second.report.stripped == 0
    playlist, _rule, favourites, state = _frame(frame_db)
    assert playlist == Playlist(edited, 1)
    assert _library_tags(library_db) == tags_before
    assert "current rotation" in _library_tags(library_db)[retagged]
    assert favourites == favourites_before
    assert state["migrated_v4"] == "1"


async def test_retry_does_not_override_user_rule(hass, tmp_path):
    library_db, frame_db, library_dir = build_fixture(tmp_path, "E1")
    entry = _migrated_frame(hass)
    hass.states.async_set("input_text.frame_art_rule", "unavailable")
    await async_migrate_frame_data(hass, entry, frame_db=frame_db, library_db=library_db, name_dirs=[library_dir])
    assert entry.data[CONF_MIGRATE_FRAME_DATA] is True

    # Between starts: the user sets a rule of their own; a stale repair exists.
    with closing(sqlite3.connect(frame_db)) as conn, conn:
        frame_store.set_rule(conn, "userrule")
    issue_id = f"rule_differs_{entry.entry_id}"
    ir.async_create_issue(
        hass, DOMAIN, issue_id, is_fixable=True, severity=ir.IssueSeverity.WARNING,
        translation_key="rule_differs", data={"entry_id": entry.entry_id},
    )
    hass.states.async_set("input_text.frame_art_rule", "landscape")

    await async_migrate_frame_data(hass, entry, frame_db=frame_db, library_db=library_db, name_dirs=[library_dir])

    _playlist, rule, _fav, state = _frame(frame_db)
    assert rule == "userrule"
    assert "pending_rule" not in state
    assert state["migrated_v4"] == "1"
    assert ir.async_get(hass).async_get_issue(DOMAIN, issue_id) is None
    assert CONF_MIGRATE_FRAME_DATA not in entry.data


async def test_rule_copy_gives_up_after_five_attempts(hass, tmp_path, caplog):
    library_db, frame_db, library_dir = build_fixture(tmp_path, "E1")
    entry = _migrated_frame(hass)
    hass.states.async_set("input_text.frame_art_rule", "unknown")

    for attempt in range(1, 5):
        await async_migrate_frame_data(
            hass, entry, frame_db=frame_db, library_db=library_db, name_dirs=[library_dir]
        )
        state = _frame(frame_db)[3]
        assert state["rule_copy_attempts"] == str(attempt)
        assert "migrated_v4" not in state
        assert entry.data[CONF_MIGRATE_FRAME_DATA] is True

    with caplog.at_level("WARNING"):
        await async_migrate_frame_data(
            hass, entry, frame_db=frame_db, library_db=library_db, name_dirs=[library_dir]
        )

    state = _frame(frame_db)[3]
    assert state["rule_copy_attempts"] == "5"
    assert state["migrated_v4"] == "1"
    assert CONF_MIGRATE_FRAME_DATA not in entry.data
    assert any("legacy rule could not be copied" in r.getMessage() for r in caplog.records)
    # A sixth start does nothing at all.
    assert await async_migrate_frame_data(hass, entry, frame_db=frame_db, library_db=library_db) is None
    assert _frame(frame_db)[0].names == expected_markers()


def test_invalid_rule_and_empty_playlist_warn(tmp_path, caplog):
    library_db, frame_db, library_dir = build_fixture(tmp_path, "E1", with_markers=False)

    with caplog.at_level("WARNING"):
        result = migrate_frame_data(
            frame_db, library_db, rule="-sel", current_content_id=None, name_dirs=[library_dir]
        )

    assert result.done
    assert result.report == MigrationReport(playlist=0, rule_count=None, stripped=0)
    messages = [r.getMessage() for r in caplog.records if r.levelname == "WARNING"]
    assert any("not a usable rule" in m for m in messages)
    assert any("empty playlist" in m for m in messages)


@pytest.mark.no_library
async def test_rule_differs_fix_flow_reports_rule_error(hass, live_box):
    entry, _library_db, frame_db = live_box
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    issue_id = f"rule_differs_{entry.entry_id}"
    frame = entry.runtime_data.frame

    with patch.object(frame, "set_rule", AsyncMock(return_value="No art matches")):
        manager, result = await _fix_flow(hass, issue_id)
        result = await manager.async_configure(result["flow_id"], {})
    assert result["type"] == "abort"
    assert result["reason"] == "rule_not_applied"
    # Nothing lost: the rule still waits and the issue stays.
    assert _frame(frame_db)[3]["pending_rule"] == "landscape"
    assert ir.async_get(hass).async_get_issue(DOMAIN, issue_id) is not None
