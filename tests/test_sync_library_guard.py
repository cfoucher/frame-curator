"""sync_library's stale-row pass refuses to act on an unreadable mount or a mass delete."""

from __future__ import annotations

import errno
import os
import sqlite3
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from homeassistant.helpers import issue_registry as ir

from custom_components.frame_curator import async_setup
from custom_components.frame_curator import curator as curator_module
from custom_components.frame_curator.api import SamsungFrameClient
from custom_components.frame_curator.const import DOMAIN
from custom_components.frame_curator.curator import ContentCurator
from custom_components.frame_curator.library_db import prepare_library_database


def _setup(hass, tmp_path, *, rows: int = 0, missing: int = 0, make_dir: bool = True):
    """A library of ``rows`` tracked files, ``missing`` of which are gone."""
    config = tmp_path / "config"
    config.mkdir()
    hass.config.config_dir = str(config)
    library = config / "FrameArt" / "library"
    if make_dir:
        library.mkdir(parents=True)
    paths = []
    for i in range(rows):
        path = library / f"img{i:03d}.jpg"
        if make_dir and i >= missing:
            path.write_bytes(b"x")
        paths.append(str(path))

    async def remove(_path, confirm=None):
        return True if confirm is None or confirm() else None

    entry = SimpleNamespace(options={"inbox_dir": str(config / "inbox"), "library_dir": str(library)})
    api = SimpleNamespace(
        async_remove_duplicate_local_art=AsyncMock(return_value=0),
        async_get_local_art_paths=AsyncMock(return_value=paths),
        async_remove_local_art_by_path=AsyncMock(side_effect=remove),
        async_add_local_art=AsyncMock(),
    )
    curator = ContentCurator(hass, entry, api)
    analyzer = SimpleNamespace(analyze_image=AsyncMock(return_value={"tags": []}))
    curator._build_analyzer = lambda: (analyzer, "key", None)
    return curator, api, library


def _issue(hass, issue_id):
    return ir.async_get(hass).async_get_issue(DOMAIN, issue_id)


@pytest.mark.parametrize("state", ["missing", "empty", "file", "no_images"])
async def test_guard_skips_unreadable_dir(hass, tmp_path, state):
    curator, api, library = _setup(hass, tmp_path, rows=5, make_dir=False)
    if state == "empty":
        library.mkdir(parents=True)
    elif state == "file":
        library.parent.mkdir(parents=True)
        library.write_bytes(b"not a directory")
    elif state == "no_images":
        library.mkdir(parents=True)
        (library / "notes.txt").write_text("x")

    result = await curator.async_sync_library()

    assert result["stale_removed"] == 0
    assert result["error"]
    api.async_remove_local_art_by_path.assert_not_awaited()
    api.async_remove_duplicate_local_art.assert_not_awaited()
    issue = _issue(hass, "library_unreadable")
    assert issue is not None
    assert issue.severity == ir.IssueSeverity.WARNING
    assert not issue.is_fixable
    assert issue.translation_placeholders["path"] == str(library)

    # The next run that can read the library clears the issue.
    if library.is_file():
        library.unlink()
    library.mkdir(parents=True, exist_ok=True)
    for i in range(5):
        (library / f"img{i:03d}.jpg").write_bytes(b"x")
    result = await curator.async_sync_library()
    assert "error" not in result
    assert _issue(hass, "library_unreadable") is None


@pytest.mark.parametrize(("rows", "missing"), [(100, 21), (40, 3)])
async def test_guard_blocks_bulk_delete(hass, tmp_path, rows, missing):
    curator, api, _library = _setup(hass, tmp_path, rows=rows, missing=missing)

    result = await curator.async_sync_library()

    api.async_remove_local_art_by_path.assert_not_awaited()
    assert result["stale_removed"] == 0
    assert result["stale_blocked"] == missing
    issue = _issue(hass, "bulk_delete_blocked")
    assert issue is not None
    assert issue.severity == ir.IssueSeverity.WARNING
    assert not issue.is_fixable
    assert issue.translation_placeholders["count"] == str(missing)
    assert issue.translation_placeholders["total"] == str(rows)


async def test_guard_allows_with_confirm(hass, tmp_path):
    curator, api, _library = _setup(hass, tmp_path, rows=100, missing=21)
    await curator.async_sync_library()
    assert _issue(hass, "bulk_delete_blocked") is not None

    result = await curator.async_sync_library(confirm_bulk_delete=True)

    assert result["stale_removed"] == 21
    assert "stale_blocked" not in result
    assert api.async_remove_local_art_by_path.await_count == 21
    assert _issue(hass, "bulk_delete_blocked") is None


async def test_guard_allows_small_delete(hass, tmp_path):
    curator, api, _library = _setup(hass, tmp_path, rows=100, missing=3)

    result = await curator.async_sync_library()

    assert result["stale_removed"] == 3
    removed = sorted(call.args[0] for call in api.async_remove_local_art_by_path.await_args_list)
    assert [Path(p).name for p in removed] == ["img000.jpg", "img001.jpg", "img002.jpg"]
    assert _issue(hass, "bulk_delete_blocked") is None


async def test_sync_keeps_entries_it_cannot_check(hass, tmp_path, monkeypatch):
    curator, api, library = _setup(hass, tmp_path, rows=100, missing=1)
    real_stat = os.stat

    def stat_with_read_errors(path, *args, **kwargs):
        if str(path) in (str(library / "img001.jpg"), str(library / "img002.jpg")):
            raise OSError(errno.EHOSTDOWN, "Host is down")
        return real_stat(path, *args, **kwargs)

    monkeypatch.setattr(os, "stat", stat_with_read_errors)

    result = await curator.async_sync_library()

    removed = [Path(call.args[0]).name for call in api.async_remove_local_art_by_path.await_args_list]
    assert removed == ["img000.jpg"]
    assert result["stale_removed"] == 1


async def test_sync_changes_nothing_when_the_share_drops_during_the_scan(hass, tmp_path):
    curator, api, library = _setup(hass, tmp_path, rows=100)
    dropped = library.with_name("dropped")

    async def paths_then_drop():
        # The first folder check has passed. An unmounted share leaves an empty folder.
        library.rename(dropped)
        library.mkdir()
        return [str(library / f"img{i:03d}.jpg") for i in range(10)]

    api.async_get_local_art_paths = paths_then_drop

    result = await curator.async_sync_library(confirm_bulk_delete=True)

    assert result["error"]
    assert result["stale_removed"] == 0
    api.async_remove_local_art_by_path.assert_not_awaited()
    assert _issue(hass, "library_unreadable") is not None


async def test_sync_keeps_the_entry_of_a_folder_with_a_photo_name(hass, tmp_path):
    curator, api, library = _setup(hass, tmp_path, rows=100, missing=1)
    (library / "img000.jpg").mkdir()

    result = await curator.async_sync_library()

    assert result["stale_removed"] == 0
    api.async_remove_local_art_by_path.assert_not_awaited()


@pytest.mark.parametrize("step", ["path", "listing"])
async def test_sync_reports_a_share_that_fails_late(hass, tmp_path, monkeypatch, step):
    curator, api, library = _setup(hass, tmp_path, rows=100, missing=1)
    remove = api.async_remove_local_art_by_path.side_effect

    def host_down(*_args):
        raise OSError(errno.EHOSTDOWN, "Host is down")

    async def remove_then_fail(path, *args):
        removed = await remove(path, *args)
        name = "ensure_allowed_local_path" if step == "path" else "library_image_files"
        monkeypatch.setattr(curator_module, name, host_down)
        return removed

    api.async_remove_local_art_by_path.side_effect = remove_then_fail

    result = await curator.async_sync_library()

    assert "Host is down" in result["error"]
    # The notification prints this text, but not the removed counts.
    assert "stopped early (1 stale and 0 duplicate entries removed)" in result["error"]
    assert (result["added"], result["stale_removed"]) == (0, 1)
    assert _issue(hass, "library_unreadable") is not None


async def test_path_query_failure_aborts_before_sync_writes(hass, tmp_path):
    curator, api, _library = _setup(hass, tmp_path, rows=5, missing=1)
    api.async_get_local_art_paths.side_effect = sqlite3.OperationalError("database unavailable")

    result = await curator.async_sync_library(confirm_bulk_delete=True)

    assert result["error"]
    assert result["added"] == result["stale_removed"] == result["duplicates_removed"] == 0
    api.async_remove_duplicate_local_art.assert_not_awaited()
    api.async_remove_local_art_by_path.assert_not_awaited()
    api.async_add_local_art.assert_not_awaited()


@pytest.mark.parametrize("cleanup", ["duplicate", "stale"])
async def test_sync_reports_failed_database_cleanup(hass, tmp_path, monkeypatch, caplog, cleanup):
    _, _, library = _setup(hass, tmp_path, rows=2, missing=1)
    db = tmp_path / "library.db"
    prepare_library_database(str(db))
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.executemany(
            "INSERT INTO local_art (file_path) VALUES (?)",
            [(str(library / "img000.jpg"),), (str(library / "img001.jpg"),)],
        )
        if cleanup == "stale":
            conn.execute(
                "CREATE TRIGGER reject_stale_cleanup BEFORE DELETE ON local_art "
                "BEGIN SELECT RAISE(ABORT, 'test write failure'); END"
            )

    client = SamsungFrameClient(hass, "frame.local")
    client.set_db_path(str(db))
    if cleanup == "duplicate":
        get_db = client._get_db

        def refuse_write(*, write=False, frame_only=False, db_path=None):
            if write and not frame_only:
                raise sqlite3.OperationalError("test write failure")
            return get_db(write=write, frame_only=frame_only, db_path=db_path)

        monkeypatch.setattr(client, "_get_db", refuse_write)
    entry = SimpleNamespace(options={"library_dir": str(library), "inbox_dir": str(tmp_path / "inbox")})

    result = await ContentCurator(hass, entry, client).async_sync_library(confirm_bulk_delete=True)

    assert cleanup in result.get("error", "").lower()
    assert "test write failure" in caplog.text
    assert result["stale_removed"] == result["duplicates_removed"] == 0
    with closing(sqlite3.connect(db)) as conn:
        assert conn.execute("SELECT COUNT(*) FROM local_art").fetchone() == (2,)


async def test_sync_library_action_passes_confirm(hass):
    hass.http = MagicMock(async_register_static_paths=AsyncMock())
    assert await async_setup(hass, {})
    target = SimpleNamespace(entry=object(), runtime=SimpleNamespace(client=object()))
    result = {"added": 0, "stale_removed": 21, "duplicates_removed": 0}
    with (
        patch("custom_components.frame_curator.async_resolve_action_targets",
              new_callable=AsyncMock, return_value=[target]),
        patch("custom_components.frame_curator.curator.ContentCurator") as curator,
        patch("homeassistant.components.persistent_notification.async_create"),
    ):
        curator.return_value.async_sync_library = AsyncMock(return_value=result)
        await hass.services.async_call(
            DOMAIN, "sync_library", {"confirm_bulk_delete": True}, blocking=True
        )
        curator.return_value.async_sync_library.assert_awaited_once_with(confirm_bulk_delete=True)
