"""Library entry setup and unload: replica, cache, sync and the primary's duties."""

from __future__ import annotations

import asyncio
import os
import sqlite3
from contextlib import closing
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import CoreState
from homeassistant.exceptions import ConfigEntryNotReady, ServiceValidationError
from homeassistant.helpers import issue_registry as ir
from homeassistant.setup import async_setup_component

from custom_components.frame_curator import database, replica
from custom_components.frame_curator import library_runtime as runtime_module
from custom_components.frame_curator.const import (
    CONF_CLIENT_KEYS,
    CONF_INTERNAL_KEY,
    CONF_KIND,
    CONF_ROLE,
    CONF_SOURCE_KEY,
    CONF_SOURCE_URL,
    DOMAIN,
    KIND_FRAME,
    KIND_LIBRARY,
    LEGACY_DOMAIN,
    ROLE_CLIENT,
    ROLE_PRIMARY,
)
from custom_components.frame_curator.enrolled_frames import FrameStorage
from custom_components.frame_curator.library_runtime import (
    LibraryRuntime,
    PrimaryState,
)
from custom_components.frame_curator.primary_writer import ENROLLMENT_OPTION
from custom_components.frame_curator.roles import (
    LIBRARY_RUNTIME_KEY,
    entry_kind,
    frame_entries,
    library_entry,
    library_runtime,
)
from custom_components.frame_curator.share_api import (
    ShareContext,
    get_share_context,
)
from custom_components.frame_curator.share_auth import (
    keys_from_options,
    keys_to_options,
    new_key,
)
from custom_components.frame_curator.share_client import SourceError
from tests.ha_helpers import MockConfigEntry
from tests.test_sync import _change, _row, _seed_replica

pytestmark = pytest.mark.no_library

SHARE = "/api/frame_curator/share/library"
LOOPBACK = "http://127.0.0.1:8123"


@pytest.fixture
def cache_root(tmp_path):
    root = tmp_path / "frameart_cache"
    root.mkdir()
    (root / "stale.jpg.123.part").write_bytes(b"partial")
    with patch(
        "custom_components.frame_curator.library_runtime.CACHE_DIR", root
    ):
        yield root


@pytest.fixture
async def http(hass, tmp_path):
    assert await async_setup_component(hass, "http", {})
    hass.config.api = None
    # The default testing config dir is shared by every test run; databases
    # left there by other tests would hide what library setup creates.
    config_dir = tmp_path / "config"
    config_dir.mkdir()
    hass.config.config_dir = str(config_dir)
    return hass


def _primary(tmp_path):
    secret, internal = new_key("This Home Assistant", internal=True)
    entry = MockConfigEntry(
        domain=DOMAIN,
        version=4,
        unique_id="library",
        data={CONF_KIND: KIND_LIBRARY, CONF_ROLE: ROLE_PRIMARY, CONF_INTERNAL_KEY: secret},
        options={
            "library_dir": str(tmp_path / "FrameArt" / "library"),
            "inbox_dir": str(tmp_path / "FrameArt" / "inbox"),
            CONF_CLIENT_KEYS: keys_to_options([internal]),
        },
    )
    return entry, secret, internal


def _client_entry():
    return MockConfigEntry(
        domain=DOMAIN,
        version=4,
        unique_id="library",
        data={CONF_KIND: KIND_LIBRARY, CONF_ROLE: ROLE_CLIENT},
        options={
            CONF_SOURCE_URL: "https://primary.example",
            CONF_SOURCE_KEY: "CLIENT-SECRET",
            "cache_cap_gb": 2,
            "sync_interval_min": 30,
        },
    )


async def test_roles_helpers(hass):
    library = _client_entry()
    library.add_to_hass(hass)
    legacy = MockConfigEntry(domain=DOMAIN, data={"host": "h"})
    legacy.add_to_hass(hass)
    frame = MockConfigEntry(domain=DOMAIN, data={CONF_KIND: KIND_FRAME, "host": "i"})
    frame.add_to_hass(hass)
    assert library_entry(hass) is library
    assert entry_kind(legacy) == KIND_FRAME
    assert entry_kind(library) == KIND_LIBRARY
    assert frame_entries(hass) == [legacy, frame]
    assert library_runtime(hass) is None


@pytest.mark.parametrize("option", ["library_dir", "inbox_dir"])
@pytest.mark.parametrize("folder", ["420", "960", ""])
async def test_no_preview_cache_in_a_folder_with_originals(
    http, hass, tmp_path, cache_root, aioclient_mock, option, folder,
):
    aioclient_mock.get(LOOPBACK + SHARE, status=304)
    originals = cache_root / "thumbs" / folder
    originals.mkdir(parents=True)
    kept = [originals / "a.jpg.avif", originals / "b.jpg.1.part"]
    for path in kept:
        path.write_bytes(b"original")
    entry, _secret, _internal = _primary(tmp_path)
    entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(entry, options={**entry.options, option: str(originals)})

    assert await hass.config_entries.async_setup(entry.entry_id)
    cache = entry.runtime_data.cache
    with pytest.raises(SourceError):
        await cache.thumb(entry.runtime_data.client, "a.jpg", int(folder or 420))
    cache.invalidate_changed({"a.jpg": (1, None)})
    cache.sweep_parts()
    assert [path.read_bytes() for path in kept] == [b"original", b"original"]


async def test_no_preview_cache_when_setup_creates_the_library_there(http, hass, tmp_path, cache_root, aioclient_mock):
    aioclient_mock.get(LOOPBACK + SHARE, status=304)
    entry, _secret, _internal = _primary(tmp_path)
    options = {**entry.options, "library_dir": str(cache_root / "thumbs" / "420")}
    entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(entry, options=options)

    assert await hass.config_entries.async_setup(entry.entry_id)
    with pytest.raises(SourceError):
        await entry.runtime_data.cache.thumb(entry.runtime_data.client, "a.jpg")


async def test_primary_setup_and_unload(http, hass, tmp_path, cache_root, aioclient_mock):
    aioclient_mock.get(LOOPBACK + SHARE, status=304)
    entry, secret, internal = _primary(tmp_path)
    entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED

    runtime = entry.runtime_data
    assert isinstance(runtime, LibraryRuntime)
    # The first sync is a background task that async_block_till_done() does
    # not wait for: wait for the sync's own task(s) only (the primary's
    # back-fill tasks may run on, so not for every background task).
    await asyncio.gather(*list(runtime.sync._tasks))
    assert library_runtime(hass) is runtime
    assert runtime.role == ROLE_PRIMARY
    assert runtime.replica_path == hass.config.path("frame_curator", "library_replica.db")
    assert os.path.exists(runtime.replica_path)
    assert runtime.cache.root == cache_root
    assert not (cache_root / "stale.jpg.123.part").exists()

    primary = runtime.primary
    assert isinstance(primary, PrimaryState)
    assert primary.db_path == hass.config.path("frame_curator", "art_library.db")
    assert primary.library_dir == str(tmp_path / "FrameArt" / "library")
    assert os.path.normpath(primary.thumbs_dir) == str(tmp_path / "FrameArt" / ".thumbs")
    assert os.path.normpath(primary.export_dir) == str(tmp_path / "FrameArt" / ".export")
    assert [key.key_id for key in primary.keys] == [internal.key_id]
    assert primary.watcher is not None
    assert primary.exporter is not None

    # One library change reaches both the loopback sync and the export.
    with (
        patch.object(runtime.sync, "request_run") as request_run,
        patch.object(primary.exporter, "async_request") as export_request,
    ):
        primary.watcher._on_change()
    request_run.assert_called_once_with()
    export_request.assert_called_once_with()

    context = get_share_context(hass)
    assert isinstance(context, ShareContext)
    assert context.db_path == primary.db_path
    assert context.library_dir == primary.library_dir
    assert context.thumbs_dir == primary.thumbs_dir
    assert context.keys == primary.keys
    assert context.last_seen is not None

    # The sync reads its own share API over loopback with the internal key.
    assert aioclient_mock.call_count >= 1
    method, url, _data, headers = aioclient_mock.mock_calls[0]
    assert str(url).startswith(LOOPBACK + SHARE)
    assert headers["Authorization"] == f"Bearer {secret}"

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    assert get_share_context(hass) is None
    assert library_runtime(hass) is None


async def test_library_setup_deletes_old_domain_issues(http, hass, tmp_path, cache_root, aioclient_mock):
    """3.0: repairs left by the 2.x integration go when the new library loads."""
    aioclient_mock.get(LOOPBACK + SHARE, status=304)
    ir.async_create_issue(
        hass, LEGACY_DOMAIN, "export_failed", is_fixable=False, severity=ir.IssueSeverity.WARNING,
        translation_key="export_failed",
    )
    entry, _secret, _internal = _primary(tmp_path)
    entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert ir.async_get(hass).async_get_issue(LEGACY_DOMAIN, "export_failed") is None
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


@pytest.fixture
async def overlapping_primary(
    http, hass, tmp_path, cache_root, aioclient_mock,
):
    aioclient_mock.get(LOOPBACK + SHARE, status=304)
    entry, _, _ = _primary(tmp_path / "config")
    entry.add_to_hass(hass)
    original_options = dict(entry.options)
    nested_inbox = os.path.join(original_options["library_dir"], "inbox")
    hass.config_entries.async_update_entry(entry, options={**original_options, "inbox_dir": nested_inbox})

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    registry = ir.async_get(hass)
    issue = registry.async_get_issue(DOMAIN, "overlapping_folders")
    assert issue is not None
    assert issue.config_entry_id == entry.entry_id
    assert issue.translation_key == "overlapping_folders"
    return entry, original_options, registry


async def test_primary_repairs_overlapping_folders_after_options_change(hass, overlapping_primary):
    entry, original_options, registry = overlapping_primary
    hass.config_entries.async_update_entry(entry, options=original_options)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED
    assert entry.runtime_data.primary.inbox_dir == original_options["inbox_dir"]
    assert registry.async_get_issue(DOMAIN, "overlapping_folders") is None


@pytest.mark.parametrize("change", ["unload", "remove", "client"])
async def test_overlap_repair_clears_when_primary_stops(hass, overlapping_primary, aioclient_mock, change):
    entry, _, registry = overlapping_primary
    if change == "unload":
        assert await hass.config_entries.async_unload(entry.entry_id)
    elif change == "remove":
        assert (await hass.config_entries.async_remove(entry.entry_id))["require_restart"] is False
    else:
        client = _client_entry()
        aioclient_mock.get(client.options[CONF_SOURCE_URL] + SHARE, status=304)
        hass.config_entries.async_update_entry(entry, data=dict(client.data), options=dict(client.options))
    await hass.async_block_till_done()

    if change == "client":
        assert entry.state is ConfigEntryState.LOADED
        assert entry.runtime_data.role == ROLE_CLIENT
    assert registry.async_get_issue(DOMAIN, "overlapping_folders") is None


async def test_overlap_repair_survives_primary_setup_retry(http, hass, tmp_path, cache_root):
    config_dir = tmp_path / "config"
    entry, _, _ = _primary(config_dir)
    entry.add_to_hass(hass)
    nested_inbox = os.path.join(entry.options["library_dir"], "inbox")
    hass.config_entries.async_update_entry(entry, options={**entry.options, "inbox_dir": nested_inbox})
    # SQLite cannot create the library database where a directory exists.
    (config_dir / "frame_curator" / "art_library.db").mkdir(parents=True)

    assert not await hass.config_entries.async_setup(entry.entry_id)

    assert entry.state is ConfigEntryState.SETUP_RETRY
    assert "Library database initialization failed" in entry.reason
    assert ir.async_get(hass).async_get_issue(DOMAIN, "overlapping_folders") is not None


async def test_primary_folder_check_error_clears_old_repair(
    http, hass, tmp_path, cache_root, aioclient_mock,
):
    aioclient_mock.get(LOOPBACK + SHARE, status=304)
    entry, _, _ = _primary(tmp_path / "config")
    entry.add_to_hass(hass)
    ir.async_create_issue(
        hass, DOMAIN, "overlapping_folders", config_entry_id=entry.entry_id,
        is_fixable=False, severity=ir.IssueSeverity.WARNING, translation_key="overlapping_folders",
    )

    with patch(
        "custom_components.frame_curator.library_runtime.library_folders_overlap",
        side_effect=PermissionError("paths unavailable"),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED
    assert ir.async_get(hass).async_get_issue(DOMAIN, "overlapping_folders") is None


async def test_primary_without_frames_creates_db_and_serves(
    http, hass, tmp_path, cache_root, aioclient_mock, hass_client_no_auth
):
    """A primary with no TVs of its own still serves its (empty) library."""
    aioclient_mock.get(LOOPBACK + SHARE, status=304)
    db_path = hass.config.path("frame_curator", "art_library.db")
    assert not os.path.exists(db_path)
    entry, secret, _ = _primary(tmp_path)
    entry.add_to_hass(hass)
    assert frame_entries(hass) == []

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    with closing(sqlite3.connect(db_path)) as conn:
        tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        columns = {row[1] for row in conn.execute("PRAGMA table_info(local_art)")}
    assert {"local_art", "library_meta", "local_art_deleted"} <= tables
    assert {"file_path", "tags", "is_favorite", "name", "sha256", "revision"} <= columns

    client = await hass_client_no_auth()
    resp = await client.get(SHARE, headers={"Authorization": f"Bearer {secret}"})
    assert resp.status == 200
    body = await resp.json()
    assert body["full"] is True
    assert body["rows"] == []
    assert body["deleted"] == []

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_primary_starts_backfill_and_unload_cancels_it(
    http, hass, tmp_path, cache_root, aioclient_mock
):
    import asyncio

    aioclient_mock.get(LOOPBACK + SHARE, status=304)
    entry, _, _ = _primary(tmp_path)
    entry.add_to_hass(hass)
    started = asyncio.Event()
    cancelled = asyncio.Event()
    seen = []

    async def fake_backfill(_hass, primary):
        seen.append(primary)
        started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            cancelled.set()
            raise

    with patch(
        "custom_components.frame_curator.library_runtime.async_backfill",
        fake_backfill,
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await asyncio.wait_for(started.wait(), 5)
    assert seen == [entry.runtime_data.primary]

    assert await hass.config_entries.async_unload(entry.entry_id)
    await asyncio.wait_for(cancelled.wait(), 5)


async def test_key_change_updates_share_context_without_reload(
    http, hass, tmp_path, cache_root, aioclient_mock
):
    aioclient_mock.get(LOOPBACK + SHARE, status=304)
    entry, _, internal = _primary(tmp_path)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    runtime = entry.runtime_data

    _, parents = new_key("Parents")
    hass.config_entries.async_update_entry(
        entry,
        options={**entry.options, CONF_CLIENT_KEYS: keys_to_options([internal, parents])},
    )
    await hass.async_block_till_done()
    assert entry.runtime_data is runtime
    assert [key.key_id for key in get_share_context(hass).keys] == [
        internal.key_id,
        parents.key_id,
    ]
    assert [key.key_id for key in runtime.primary.keys] == [internal.key_id, parents.key_id]

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_client_setup_uses_configured_source(http, hass, cache_root, aioclient_mock):
    aioclient_mock.get("https://primary.example" + SHARE, status=304)
    entry = _client_entry()
    entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(entry.entry_id)
    # The first sync runs as a background task next to the TV scan-offer:
    # wait for both, or the sync may not have made its request yet.
    await hass.async_block_till_done(wait_background_tasks=True)
    runtime = entry.runtime_data
    assert runtime.role == ROLE_CLIENT
    assert runtime.primary is None
    assert runtime.cache.cap_bytes == 2 * 1024**3
    assert get_share_context(hass) is None
    _method, url, _data, headers = aioclient_mock.mock_calls[0]
    assert str(url).startswith("https://primary.example" + SHARE)
    assert headers["Authorization"] == "Bearer CLIENT-SECRET"

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    assert library_runtime(hass) is None


async def test_unwritable_cache_posts_repair_and_reload_clears_it(
    http, hass, tmp_path, aioclient_mock,
):
    aioclient_mock.get("https://primary.example" + SHARE, status=304)
    entry = _client_entry()
    entry.add_to_hass(hass)
    cache_path = tmp_path / "cache"
    cache_path.touch()
    issues = ir.async_get(hass)

    with patch("custom_components.frame_curator.library_runtime.CACHE_DIR", cache_path):
        assert await hass.config_entries.async_setup(entry.entry_id)
        assert issues.async_get_issue(DOMAIN, "cache_not_writable") is not None
        cache_path.unlink()
        assert await hass.config_entries.async_reload(entry.entry_id)
        assert cache_path.is_dir()
        assert issues.async_get_issue(DOMAIN, "cache_not_writable") is None
        assert await hass.config_entries.async_unload(entry.entry_id)


async def test_library_unload_clears_cache_repair(http, hass, tmp_path, aioclient_mock):
    aioclient_mock.get("https://primary.example" + SHARE, status=304)
    entry = _client_entry()
    entry.add_to_hass(hass)
    cache_path = tmp_path / "cache"
    cache_path.touch()
    issues = ir.async_get(hass)

    with patch("custom_components.frame_curator.library_runtime.CACHE_DIR", cache_path):
        assert await hass.config_entries.async_setup(entry.entry_id)
        assert issues.async_get_issue(DOMAIN, "cache_not_writable") is not None
        assert await hass.config_entries.async_unload(entry.entry_id)
    assert issues.async_get_issue(DOMAIN, "cache_not_writable") is None


async def test_cache_repair_survives_library_setup_retry(http, hass, tmp_path, aioclient_mock):
    aioclient_mock.get("https://primary.example" + SHARE, status=304)
    entry = _client_entry()
    entry.add_to_hass(hass)
    cache_path = tmp_path / "cache"
    cache_path.touch()

    with (
        patch("custom_components.frame_curator.library_runtime.CACHE_DIR", cache_path),
        patch.object(
            hass.config_entries, "async_forward_entry_setups",
            AsyncMock(side_effect=ConfigEntryNotReady("Library platform is not ready")),
        ),
    ):
        assert not await hass.config_entries.async_setup(entry.entry_id)

    assert entry.state is ConfigEntryState.SETUP_RETRY
    assert ir.async_get(hass).async_get_issue(DOMAIN, "cache_not_writable") is not None


async def test_removing_unloaded_library_clears_cache_repair(hass):
    entry = _client_entry()
    entry.add_to_hass(hass)
    # A cache admission error can leave a Repair when no runtime was set up.
    ir.async_create_issue(
        hass, DOMAIN, "cache_not_writable", is_fixable=False, severity=ir.IssueSeverity.WARNING,
        translation_key="cache_not_writable",
    )

    await hass.config_entries.async_remove(entry.entry_id)

    assert ir.async_get(hass).async_get_issue(DOMAIN, "cache_not_writable") is None


async def test_frame_registry_feeds_the_sync(http, hass, cache_root, aioclient_mock):
    aioclient_mock.get("https://primary.example" + SHARE, status=304)
    entry = _client_entry()
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    runtime = entry.runtime_data

    view = MagicMock()
    runtime.register_frame("frame-1", view)
    assert runtime.sync._frames() == [view]
    runtime.unregister_frame("frame-1")
    runtime.unregister_frame("frame-1")
    assert runtime.sync._frames() == []

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_library_setup_reloads_loaded_frames(http, hass, cache_root, aioclient_mock):
    aioclient_mock.get("https://primary.example" + SHARE, status=304)
    loaded = MockConfigEntry(domain=DOMAIN, version=4, data={CONF_KIND: KIND_FRAME, "host": "a"})
    loaded.add_to_hass(hass)
    loaded.mock_state(hass, ConfigEntryState.LOADED)
    waiting = MockConfigEntry(domain=DOMAIN, version=4, data={CONF_KIND: KIND_FRAME, "host": "b"})
    waiting.add_to_hass(hass)
    waiting.mock_state(hass, ConfigEntryState.SETUP_RETRY)

    entry = _client_entry()
    entry.add_to_hass(hass)
    with patch.object(hass.config_entries, "async_schedule_reload") as reload:
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    reloaded = [call.args[0] for call in reload.call_args_list]
    assert sorted(reloaded) == sorted([loaded.entry_id, waiting.entry_id])

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    # The stand-in frames have no runtime to unload at teardown.
    loaded.mock_state(hass, ConfigEntryState.NOT_LOADED)
    waiting.mock_state(hass, ConfigEntryState.NOT_LOADED)


async def test_library_setup_does_not_reload_attached_frames(
    http, hass, cache_root, aioclient_mock
):
    """A frame that attached to the new runtime during setup is not reloaded;
    a library reload reloads each detached frame exactly once."""
    aioclient_mock.get("https://primary.example" + SHARE, status=304)
    attached = MockConfigEntry(domain=DOMAIN, version=4, data={CONF_KIND: KIND_FRAME, "host": "a"})
    attached.add_to_hass(hass)
    attached.mock_state(hass, ConfigEntryState.LOADED)
    attached.runtime_data = SimpleNamespace(frame=SimpleNamespace(library=None))
    entry = _client_entry()
    entry.add_to_hass(hass)
    real_forward = hass.config_entries.async_forward_entry_setups

    async def forward_and_attach(config_entry, platforms):
        # Boot order: the frame sets up (and attaches) while the library awaits.
        if attached.runtime_data.frame.library is None:
            attached.runtime_data.frame.library = config_entry.runtime_data
        return await real_forward(config_entry, platforms)

    with (
        patch.object(hass.config_entries, "async_forward_entry_setups", forward_and_attach),
        patch.object(hass.config_entries, "async_schedule_reload") as reload,
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        assert reload.call_args_list == []

        # A library reload: the frame holds the old runtime and is reloaded once.
        assert await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()
    assert [call.args[0] for call in reload.call_args_list] == [attached.entry_id]

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    attached.mock_state(hass, ConfigEntryState.NOT_LOADED)


async def test_library_unload_reloads_loaded_frames(http, hass, cache_root, aioclient_mock):
    aioclient_mock.get("https://primary.example" + SHARE, status=304)
    entry = _client_entry()
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.runtime_data.client is not None
    loaded = MockConfigEntry(domain=DOMAIN, version=4, data={CONF_KIND: KIND_FRAME, "host": "a"})
    loaded.add_to_hass(hass)
    loaded.mock_state(hass, ConfigEntryState.LOADED)
    idle = MockConfigEntry(domain=DOMAIN, version=4, data={CONF_KIND: KIND_FRAME, "host": "b"})
    idle.add_to_hass(hass)

    with patch.object(hass.config_entries, "async_schedule_reload") as reload:
        assert await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()

    assert [call.args[0] for call in reload.call_args_list] == [loaded.entry_id]
    loaded.mock_state(hass, ConfigEntryState.NOT_LOADED)


async def test_share_view_touches_last_seen(http, hass, tmp_path, hass_client_no_auth):
    from custom_components.frame_curator.share_api import (
        SHARE_CONTEXT_KEY,
        register_share_views,
    )

    register_share_views(hass)
    secret, key = new_key("Parents")
    last_seen = MagicMock()
    hass.data.setdefault(DOMAIN, {})[SHARE_CONTEXT_KEY] = ShareContext(
        db_path=str(tmp_path / "missing.db"),
        library_dir=str(tmp_path),
        thumbs_dir=str(tmp_path),
        keys=[key],
        last_seen=last_seen,
    )
    client = await hass_client_no_auth()
    await client.get(SHARE, headers={"Authorization": "Bearer nope"})
    last_seen.touch.assert_not_called()
    await client.get(SHARE, headers={"Authorization": f"Bearer {secret}"})
    last_seen.touch.assert_called_once_with(key.key_id)


async def test_migrate_v3_frame_gets_kind(hass):
    from custom_components.frame_curator import async_migrate_entry

    entry = MockConfigEntry(domain=DOMAIN, version=3, data={"host": "h"}, options={"a": 1})
    entry.add_to_hass(hass)
    assert await async_migrate_entry(hass, entry)
    assert entry.version == 4
    # The library split itself is covered in test_migration_v4.py.
    assert entry.data[CONF_KIND] == KIND_FRAME
    assert entry.data["host"] == "h"
    # 4.2 (2.0.4): the old default fit (crop) becomes smart.
    assert entry.options == {"a": 1, "resize_mode": "smart"}


def test_keys_roundtrip():
    _, key = new_key("x")
    assert keys_from_options({CONF_CLIENT_KEYS: keys_to_options([key])}) == [key]


async def test_runtime_keys_namespace(hass):
    # A frame registry entry is per runtime, never shared between runtimes.
    one = LibraryRuntime(ROLE_CLIENT, "r", SimpleNamespace(), SimpleNamespace(), None)
    two = LibraryRuntime(ROLE_CLIENT, "r", SimpleNamespace(), SimpleNamespace(), None)
    one.register_frame("a", object())
    assert two.frames == {}


# -- smart-crop back-fill (2.0.4) ------------------------------------------------


async def _setup_with_fake_focus(hass, entry):
    import asyncio

    runs = []
    started = asyncio.Event()
    cancelled = asyncio.Event()

    async def fake_run(self):
        runs.append(self)
        started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            cancelled.set()
            raise

    with (
        patch("custom_components.frame_curator.library_runtime.async_backfill", AsyncMock()),
        patch("custom_components.frame_curator.focus_backfill.FocusBackfill.run", fake_run),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    return runs, started, cancelled


async def test_primary_runs_the_focus_backfill_and_shows_its_sensor(
    http, hass, tmp_path, cache_root, aioclient_mock
):
    import asyncio

    from homeassistant.helpers import entity_registry as er

    aioclient_mock.get(LOOPBACK + SHARE, status=304)
    entry, _, _ = _primary(tmp_path)
    entry.add_to_hass(hass)
    # Disabled by default for new installs (3.1.1): an existing, enabled
    # registry entry (an upgrade, or a user who enabled it) stays enabled.
    er.async_get(hass).async_get_or_create(
        "sensor", DOMAIN, f"{entry.entry_id}_smart_crop", config_entry=entry
    )
    runs, started, cancelled = await _setup_with_fake_focus(hass, entry)
    await asyncio.wait_for(started.wait(), 5)
    assert runs == [entry.runtime_data.focus]
    entity_id = er.async_get(hass).async_get_entity_id("sensor", DOMAIN, f"{entry.entry_id}_smart_crop")
    assert entity_id is not None
    state = hass.states.get(entity_id)
    assert set(state.attributes) >= {"focus_pending", "focus_done", "focus_skipped", "last_error"}
    # Window items first: the job asks the frames for their needed set.
    assert entry.runtime_data.focus._priority() == []
    assert await hass.config_entries.async_unload(entry.entry_id)
    await asyncio.wait_for(cancelled.wait(), 5)


async def test_focus_backfill_option_off_does_not_run(http, hass, tmp_path, cache_root, aioclient_mock):
    aioclient_mock.get(LOOPBACK + SHARE, status=304)
    entry, _, _ = _primary(tmp_path)
    entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(entry, options={**entry.options, "focus_backfill": False})
    runs, _started, _cancelled = await _setup_with_fake_focus(hass, entry)
    assert runs == []
    assert entry.runtime_data.focus.status.state == "disabled"
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_focus_option_change_waits_for_metadata_start(
    http, hass, tmp_path, cache_root, aioclient_mock,
):
    aioclient_mock.get(LOOPBACK + SHARE, status=304)
    entry, _, _ = _primary(tmp_path)
    entry.add_to_hass(hass)
    metadata_start = MagicMock(return_value=lambda: None)
    focus_run = AsyncMock()
    with (
        patch("custom_components.frame_curator.library_runtime.async_at_started", metadata_start),
        patch("custom_components.frame_curator.library_runtime.async_backfill", AsyncMock()),
        patch("custom_components.frame_curator.focus_backfill.FocusBackfill.run", focus_run),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        try:
            hass.config_entries.async_update_entry(
                entry, options={**entry.options, "focus_backfill": True},
            )
            await hass.async_block_till_done()
            assert entry.runtime_data.focus_task is None

            await metadata_start.call_args.args[1](hass)
            await entry.runtime_data.focus_task
            focus_run.assert_awaited_once()
        finally:
            assert await hass.config_entries.async_unload(entry.entry_id)


async def test_client_never_runs_the_focus_backfill(http, hass, cache_root, aioclient_mock):
    from homeassistant.helpers import entity_registry as er

    aioclient_mock.get("https://primary.example" + SHARE, status=304)
    entry = _client_entry()
    entry.add_to_hass(hass)
    runs, _started, _cancelled = await _setup_with_fake_focus(hass, entry)
    assert runs == []
    assert entry.runtime_data.focus is None
    assert er.async_get(hass).async_get_entity_id("sensor", DOMAIN, f"{entry.entry_id}_smart_crop") is None
    assert await hass.config_entries.async_unload(entry.entry_id)


async def _tag_replica(hass, tmp_path, role, *, enrolled=False):
    entry = _primary(tmp_path)[0] if role == ROLE_PRIMARY else _client_entry()
    entry.add_to_hass(hass)
    if enrolled:
        hass.config_entries.async_update_entry(entry, options={**entry.options, ENROLLMENT_OPTION: {}})
    path = str(tmp_path / "tag_replica.db")
    await hass.async_add_executor_job(
        _seed_replica, path, _change("E", 2, [_row("a.jpg", 1, "holiday,Blue"), _row("b.jpg", 2, "city-museum")], full=True),
    )
    runtime = SimpleNamespace(replica_path=path, frame_storage=None, retiring=False)
    hass.data.setdefault(DOMAIN, {})[LIBRARY_RUNTIME_KEY] = runtime
    return runtime


@pytest.mark.parametrize("role", [ROLE_PRIMARY, ROLE_CLIENT])
async def test_library_tags_of_this_home(hass, tmp_path, role):
    await _tag_replica(hass, tmp_path, role)
    assert await runtime_module.async_library_tags(hass) == ["blue", "city-museum", "holiday"]


async def test_library_tags_reads_without_writing(hass, tmp_path, monkeypatch):
    runtime = await _tag_replica(hass, tmp_path, ROLE_PRIMARY, enrolled=True)
    steps = []
    runtime.frame_storage = MagicMock(spec=FrameStorage)
    runtime.frame_storage.validate_replica.side_effect = lambda: steps.append("validate")
    connect = database.sqlite_connection

    def open_record(*args, **kwargs):
        steps.append("open")
        return connect(*args, **kwargs)

    opened = MagicMock(side_effect=open_record)
    schema = MagicMock(wraps=replica.ensure_replica_schema)
    monkeypatch.setattr(database, "sqlite_connection", opened)
    monkeypatch.setattr(replica, "ensure_replica_schema", schema)
    monkeypatch.setattr(runtime_module, "ensure_replica_schema", schema)

    assert await runtime_module.async_library_tags(hass) == ["blue", "city-museum", "holiday"]
    assert steps == ["validate", "open"]
    call, = opened.call_args_list
    assert call.args[0].endswith("?mode=ro")
    assert call.kwargs == {"uri": True}
    schema.assert_not_called()


@pytest.mark.parametrize(("role", "enrolled", "state"), [
    (ROLE_PRIMARY, True, "writer-only"),
    (ROLE_PRIMARY, True, "retiring"),
    (ROLE_PRIMARY, True, "stopping"),
    (ROLE_PRIMARY, False, "retiring"),
    (ROLE_PRIMARY, False, "stopping"),
    (ROLE_CLIENT, False, "retiring"),
    (ROLE_CLIENT, False, "stopping"),
])
async def test_library_tags_skip_database_when_runtime_unavailable(hass, tmp_path, monkeypatch, role, enrolled, state):
    runtime = await _tag_replica(hass, tmp_path, role, enrolled=enrolled)
    if enrolled and state != "writer-only":
        runtime.frame_storage = MagicMock(spec=FrameStorage)
    runtime.retiring = state == "retiring"
    previous = hass.state
    if state == "stopping":
        hass.set_state(CoreState.stopping)
    opened = MagicMock(wraps=database.sqlite_connection)
    connects = MagicMock(wraps=sqlite3.connect)
    jobs = MagicMock(wraps=hass.async_add_executor_job)
    monkeypatch.setattr(database, "sqlite_connection", opened)
    monkeypatch.setattr(sqlite3, "connect", connects)
    monkeypatch.setattr(hass, "async_add_executor_job", jobs)
    try:
        assert await runtime_module.async_library_tags(hass) is None
        opened.assert_not_called()
        connects.assert_not_called()
        jobs.assert_not_called()
    finally:
        if state == "stopping":
            hass.set_state(previous)


@pytest.mark.parametrize("error", [OSError, sqlite3.Error, ServiceValidationError])
async def test_library_tags_without_a_runtime_or_with_a_failing_read_is_none(hass, tmp_path, monkeypatch, error):
    assert await runtime_module.async_library_tags(hass) is None
    await _tag_replica(hass, tmp_path, ROLE_CLIENT)
    opened = MagicMock(side_effect=error("read failed"))
    monkeypatch.setattr(database, "sqlite_connection", opened)

    assert await runtime_module.async_library_tags(hass) is None
    opened.assert_called_once()
