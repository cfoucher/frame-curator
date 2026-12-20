"""Prepare a manual crop outside admission and commit it to the exact row."""

import os
import stat
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from . import crop, library_db
from .database import sqlite_connection
from .file_access import same_file_version
from .primary_writer import WriterBlocked


@dataclass(frozen=True)
class _CropPlan:
    epoch: str
    row: tuple
    path: Path
    file_version: os.stat_result
    focus: dict | None
    changes_focus: bool


def _row(conn, name):
    return conn.execute(
        "SELECT rowid, file_path, revision, focus FROM local_art WHERE name = ?", (name,),
    ).fetchone()


def _uri(db_path: str, mode: str):
    return f"{Path(db_path).as_uri()}?mode={mode}"


def _plan(primary, name, action, window):
    if name in ("", ".", "..") or name != Path(name).name:
        raise WriterBlocked("Crop requires a registered library name")
    path = Path(primary.library_dir) / name
    with sqlite_connection(_uri(primary.db_path, "ro"), uri=True) as conn:
        row = _row(conn, name)
        if row is None or row[1] != str(path):
            raise WriterBlocked(f"Unknown library image: {name}")
        epoch = library_db.current_epoch(conn)
        existing = crop.parse_focus(row[3])
    try:
        version = path.stat(follow_symlinks=False)
        if not stat.S_ISREG(version.st_mode):
            raise WriterBlocked(f"Unavailable library image: {name}")
        if action == "reset":
            focus = crop.reset_focus(existing)
        else:
            focus = crop.manual_focus(
                existing, window=window, whole=action == "whole", at=datetime.now(UTC).isoformat(),
            )
    except (OSError, ValueError) as err:
        raise WriterBlocked(f"Cannot prepare crop for {name}: {err}") from err
    # A reset of invalid stored data still clears it. Only valid equal focus
    # and an already-empty value count as no-ops.
    changes_focus = row[3] is not None if focus is None else existing != focus
    return _CropPlan(epoch, row, path, version, focus, changes_focus)


def _same_file(plan):
    try:
        return same_file_version(plan.file_version, plan.path.stat(follow_symlinks=False))
    except OSError:
        return False


def _store(db_path, name, plan):
    with sqlite_connection(_uri(db_path, "rw"), uri=True) as conn:
        conn.execute("BEGIN IMMEDIATE")
        if (_row(conn, name) != plan.row or library_db.current_epoch(conn) != plan.epoch
                or not _same_file(plan)):
            return False
        if plan.changes_focus:
            library_db.set_focus(conn, name, plan.focus)
    return True


def _confirm(db_path, name, plan):
    with sqlite_connection(_uri(db_path, "ro"), uri=True) as conn:
        row = _row(conn, name)
        if (row is None or row[:2] != plan.row[:2] or library_db.current_epoch(conn) != plan.epoch
                or not _same_file(plan)):
            return False
        if not plan.changes_focus:
            return row == plan.row
        return type(row[2]) is int and row[2] > plan.row[2] and crop.parse_focus(row[3]) == plan.focus


async def async_set_enrolled_crop(hass, primary, writer, name, action, window):
    """Reject stale inputs and read back a committed crop before releasing."""
    plan = await hass.async_add_executor_job(_plan, primary, name, action, window)
    committed = False

    async def work(scope):
        nonlocal committed
        committed = await scope.async_run_job(_store, primary.db_path, name, plan)

    async def verify(scope):
        return not committed or await scope.async_run_job(_confirm, primary.db_path, name, plan)

    await writer.async_commit(work, verify)
    if not committed:
        raise WriterBlocked("The registered image changed before the crop commit")
    return plan.focus
