"""Flat JSON export of the library, and restore from it.

The AI tags cost real money, so the primary keeps a plain copy of the
authoritative ``local_art`` rows next to the images: ``library.json`` (always
the latest) and one ``library-YYYYMMDD.json`` per day, the newest
``EXPORT_KEEP`` of them. ``restore_export`` rebuilds a library DB from such a
file and can replace the live table with it.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import shutil
import sqlite3
import time
from collections.abc import Callable
from contextlib import closing
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.event import async_call_later, async_track_time_change
from homeassistant.util import dt as dt_util

from .async_settlement import async_settle
from .const import BULK_DELETE_MAX_FRACTION, BULK_DELETE_MAX_ROWS, DOMAIN
from .file_access import LocalFileTooLargeError, read_limited_bytes
from .library_db import (
    EXPORT_ROW_FIELDS,
    LegacyPlaylistMarker,
    changes_since,
    end_rebuild,
    ensure_library_schema,
    ensure_tag_suppression_column,
    is_iso_timestamp,
    prepare_library_database,
    rotate_epoch,
)
from .library_guard import async_run_library_job

_LOGGER = logging.getLogger(__name__)

EXPORT_FORMAT = 2
EXPORT_FILE = "library.json"
EXPORT_KEEP = 30
MAX_RESTORE_SOURCE_BYTES = 64 * 1024 * 1024
EXPORT_DEBOUNCE_S = 30
EXPORT_DAILY = (3, 30)  # local hour, minute
RESTORE_CHECK_FILE = "restore-check.db"
_SQLITE_SIDECARS = ("-journal", "-wal", "-shm")
_CHECK_SIDECARS = (".part", *_SQLITE_SIDECARS, *(".part" + suffix for suffix in _SQLITE_SIDECARS))
PRE_RESTORE_SUFFIX = ".pre-restore"
SAMPLE_DIFF_MAX = 20
ISSUE_EXPORT_FAILED = "export_failed"
ISSUE_EXPORT_SHRANK = "export_shrank"
ISSUE_EXPORT_UNREADABLE = "export_unreadable"
# At start, export soon when library.json is missing or older than this.
EXPORT_STALE_AFTER_S = 24 * 3600

_DATED = re.compile(r"^library-\d{8}\.json$")
_SUSPECT = re.compile(r"^library-suspect-\d{14}\.json$")
# Compared by the restore diff. ``revision`` is reassigned by the triggers.
_DIFF_FIELDS = tuple(f for f in EXPORT_ROW_FIELDS if f not in ("name", "revision"))
_INSERT_FIELDS = tuple(f for f in EXPORT_ROW_FIELDS if f != "revision")


class ExportFormatError(ValueError):
    """The file is not a library export this version can read."""


class _LegacyExportFormatError(ExportFormatError):
    """A format 1 backup that must not be replaced as a missing dated copy."""


class ExportShrunk(Exception):
    """The library shrank too much; the export went to a side file."""

    def __init__(
        self, previous_rows: int, rows: int, previous_tagged: int, tagged: int, side_path: Path
    ) -> None:
        super().__init__(
            f"library shrank from {previous_rows} to {rows} rows "
            f"({previous_tagged} to {tagged} tagged); wrote {side_path.name}"
        )
        self.previous_rows = previous_rows
        self.rows = rows
        self.previous_tagged = previous_tagged
        self.tagged = tagged
        self.side_path = side_path


class ExportUnreadable(Exception):
    """The current ``library.json`` cannot be read; the export went to a side file."""

    def __init__(self, error: str, side_path: Path) -> None:
        super().__init__(
            f"the current {EXPORT_FILE} cannot be read ({error}); wrote {side_path.name}"
        )
        self.error = error
        self.side_path = side_path


def _write_atomic(path: Path, payload: bytes) -> None:
    part = path.with_name(f"{path.name}.part")
    with open(part, "w+b") as handle:
        handle.write(payload)
        handle.flush()
        os.fsync(handle.fileno())
        handle.seek(0)
        if handle.read() != payload:
            raise OSError(f"Export staging for {path.name} failed readback")
    os.replace(part, path)


def _snapshot(db_path: str | Path) -> dict[str, Any]:
    """Read epoch, revision and rows in one read transaction."""
    # mode=rw: a missing DB is an error, not a new empty file.
    uri = Path(db_path).resolve().as_uri() + "?mode=rw"
    with closing(sqlite3.connect(uri, uri=True, isolation_level=None)) as conn:
        return _snapshot_connection(conn)


def _snapshot_connection(conn: sqlite3.Connection) -> dict[str, Any]:
    with conn:
        conn.execute("BEGIN")
        try:
            change = changes_since(conn, None, None, for_export=True)
        finally:
            conn.execute("ROLLBACK")
    return {"epoch": change.epoch, "revision": change.revision, "rows": change.rows}


def _counts(rows: list[dict]) -> tuple[int, int]:
    """(rows, rows with tags)."""
    return len(rows), sum(1 for row in rows if row.get("tags"))


def _existing_counts(path: Path) -> tuple[int, int] | None:
    """Read today's earlier counts, or return None if unreadable except for format 1."""
    try:
        rows = read_export(path)["rows"]
    except _LegacyExportFormatError:
        raise
    except (OSError, ValueError):
        return None
    return _counts(rows)


def _baseline_counts(path: Path, *, display_name: str | None = None) -> tuple[int, int] | None:
    """Counts in the current ``library.json``; None only when there is none.

    A file that exists but cannot be read or parsed raises
    ``_BaselineUnreadable``: it may be the only good copy, so it is never
    treated as "no baseline" and overwritten.
    """
    try:
        rows = read_export(path, display_name=display_name)["rows"]
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as err:
        raise _BaselineUnreadable(str(err)) from err
    return _counts(rows)


class _BaselineUnreadable(Exception):
    """``library.json`` exists but cannot be read."""


def _shrank(before: int, after: int) -> bool:
    """True when the drop needs confirmation: the sync_library delete thresholds."""
    drop = before - after
    return drop > BULK_DELETE_MAX_ROWS or drop > before * BULK_DELETE_MAX_FRACTION


def _prune(export_dir: Path, pattern: re.Pattern[str]) -> None:
    """Prune only readable exports outside the retention window."""
    files = sorted(p for p in export_dir.iterdir() if pattern.match(p.name))
    for old in files[:-EXPORT_KEEP]:
        try:
            if not old.is_file():
                continue
            read_export(old)
        except (OSError, ValueError, RecursionError):
            continue
        try:
            old.unlink()
        except OSError as err:
            _LOGGER.warning("Export: cannot remove %s: %s", old.name, err)


def write_export(
    db_path: str, export_dir: Path, now: datetime, accept_shrink: bool = False
) -> Path:
    """Blocking: write ``library.json`` and today's dated copy; prune old copies.

    A mass loss in the DB must not overwrite the copy a restore would use. If
    the rows or the tagged rows dropped past the delete-guard thresholds
    against the current ``library.json``, the new state goes to a
    ``library-suspect-*.json`` side file instead and ``ExportShrunk`` is
    raised, unless ``accept_shrink``. Likewise, a ``library.json`` that exists
    but cannot be read is not overwritten: ``ExportUnreadable`` (side file),
    unless ``accept_shrink``. A dated copy is never replaced by one with
    fewer rows or fewer tagged rows if the counts are readable. A format 1
    dated copy stays in place. Otherwise the export replaces an unreadable
    dated copy from today.
    """
    export_dir = Path(export_dir)
    return _write_exports(export_dir, _snapshot(db_path), now, accept_shrink, create_dir=True)


def _write_exports(
    export_dir, snapshot, now, accept_shrink, *,
    baseline_counts=_baseline_counts, existing_counts=_existing_counts, write_atomic=_write_atomic,
    prune=_prune, create_dir=False, suspect_name=None, prepared_payload=None,
):
    """Apply the same shrink policy to both legacy and descriptor-bound output."""
    payload = _prepare_export(snapshot, now) if prepared_payload is None else prepared_payload
    if create_dir:
        export_dir.mkdir(parents=True, exist_ok=True)
    latest = export_dir / EXPORT_FILE
    rows, tagged = _counts(snapshot["rows"])

    try:
        previous = baseline_counts(latest)
    except _BaselineUnreadable as err:
        if not accept_shrink:
            side = export_dir / (suspect_name or now.strftime("library-suspect-%Y%m%d%H%M%S.json"))
            write_atomic(side, payload)
            if prune is not None:
                prune(export_dir, _SUSPECT)
            raise ExportUnreadable(str(err), side) from err
        previous = None
    if previous is not None and not accept_shrink and (
        _shrank(previous[0], rows) or _shrank(previous[1], tagged)
    ):
        side = export_dir / (suspect_name or now.strftime("library-suspect-%Y%m%d%H%M%S.json"))
        write_atomic(side, payload)
        if prune is not None:
            prune(export_dir, _SUSPECT)
        raise ExportShrunk(previous[0], rows, previous[1], tagged, side)

    dated = export_dir / now.strftime("library-%Y%m%d.json")
    write_atomic(latest, payload)
    try:
        kept = existing_counts(dated)
    except _LegacyExportFormatError as err:
        _LOGGER.warning("Export: kept %s: %s", dated.name, err)
    else:
        if kept is not None and (kept[0] > rows or kept[1] > tagged):
            _LOGGER.warning(
                "Export: kept %s (%d rows, %d tagged) rather than replace it with %d rows, %d tagged",
                dated.name,
                kept[0],
                kept[1],
                rows,
                tagged,
            )
        else:
            # Like 4.9.0, replace today's unreadable copy when no counts are available.
            write_atomic(dated, payload)
    if prune is not None:
        prune(export_dir, _DATED)
    return latest


def _prepare_export(snapshot, now):
    """Validate the exact payload against restore before touching either copy."""
    # Legacy processing times can be cleared in the backup without DB writes.
    rows = [
        row if is_iso_timestamp(row["processed_at"]) else {**row, "processed_at": None}
        for row in snapshot["rows"]
    ]
    document = {
        "format": EXPORT_FORMAT,
        "generated": now.isoformat(),
        "epoch": snapshot["epoch"],
        "revision": snapshot["revision"],
        "rows": rows,
    }
    try:
        payload = json.dumps(document, ensure_ascii=False, indent=1, allow_nan=False).encode("utf-8")
    except (TypeError, ValueError) as err:
        raise ExportFormatError(f"Cannot encode the library export: {err}") from err
    rows = _restore_rows(_validate_export(json.loads(payload), EXPORT_FILE))
    try:
        with closing(sqlite3.connect(":memory:")) as conn, conn:
            ensure_library_schema(conn)
            _fill(conn, rows, "")
    except sqlite3.Error as err:
        raise ExportFormatError(f"The library export cannot rebuild the restore database: {err}") from err
    return payload


def _valid_text(value: object, *, nullable: bool = False) -> bool:
    if value is None:
        return nullable
    if not isinstance(value, str):
        return False
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def _valid_tag_fields(row: dict) -> bool:
    if "tags" not in row or not all(
        _valid_text(row.get(field), nullable=True) for field in ("tags", "description")
    ):
        return False
    processed_at = row.get("processed_at")
    tagged_at = row.get("ai_tagged_at")
    marker = row.get("legacy_playlist_marker", 0)
    return (
        _valid_text(row.get("specified_tags"))
        and _valid_text(row.get("ai_tags"))
        and _valid_text(row.get("suppressed_tags", ""))
        and (processed_at is None or is_iso_timestamp(processed_at))
        and "ai_tagged_at" in row
        and (tagged_at is None or is_iso_timestamp(tagged_at))
        and type(marker) is int
        and marker in LegacyPlaylistMarker
    )


def read_export(source: Path, *, display_name: str | None = None) -> dict[str, Any]:
    """Blocking: load and check an export file."""
    with open(source, encoding="utf-8") as handle:
        return _validate_export(json.load(handle), display_name or source.name)


def read_restore_rows(source: Path, *, display_name: str | None = None) -> list[dict]:
    """Bound a restore source before parsing and prepare its library rows."""
    with source.open("rb") as handle:
        try:
            payload = read_limited_bytes(handle, MAX_RESTORE_SOURCE_BYTES)
        except LocalFileTooLargeError:
            raise ExportFormatError("Library restore source exceeds the 64 MiB limit") from None
    return _restore_rows(_validate_export(json.loads(payload.decode("utf-8")), display_name or source.name))


def _validate_export(document, filename):
    version = document.get("format") if isinstance(document, dict) else None
    if type(version) is int and version == 1:
        raise _LegacyExportFormatError(
            "This version cannot read format 1 library backups. "
            "Frame Curator 4.9.0 can restore this file. "
            "On an isolated, non-enrolled 4.9.0 Primary, run frame_curator.library_restore "
            "with source set to the backup path. This builds a check database. "
            "Check the result, then run the same action with replace_live: true to replace that Primary's library."
        )
    if type(version) is not int or version != EXPORT_FORMAT:
        raise ExportFormatError(f"{filename} is not a format 2 library export")
    rows = document.get("rows")
    if not isinstance(rows, list) or not all(
        isinstance(row, dict)
        and isinstance(row.get("name"), str)
        and row["name"] not in ("", ".", "..")
        and "/" not in row["name"]
        and "\\" not in row["name"]
        for row in rows
    ):
        raise ExportFormatError(f"{filename} has malformed rows")
    names = [row["name"] for row in rows]
    if len(set(names)) != len(names):
        raise ExportFormatError(f"{filename} names a file twice")
    for row in rows:
        if not _valid_tag_fields(row):
            raise ExportFormatError(f"{filename} has malformed tag fields for {row['name']!r}")
    return document


def sample_diff(export_rows: list[dict], target_rows: list[dict]) -> list[dict]:
    """Up to ``SAMPLE_DIFF_MAX`` differences between two row lists, by name."""
    target = {row["name"]: row for row in target_rows}
    exported = {row["name"]: row for row in export_rows}
    diff: list[dict] = []
    for name in sorted(exported.keys() | target.keys()):
        if len(diff) >= SAMPLE_DIFF_MAX:
            break
        ours, theirs = exported.get(name), target.get(name)
        if ours is None or theirs is None:
            diff.append(
                {
                    "name": name,
                    "field": "row",
                    "export": "present" if ours is not None else "missing",
                    "target": "present" if theirs is not None else "missing",
                }
            )
            continue
        for field_name in _DIFF_FIELDS:
            if ours.get(field_name) != theirs.get(field_name) and len(diff) < SAMPLE_DIFF_MAX:
                diff.append(
                    {
                        "name": name,
                        "field": field_name,
                        "export": ours.get(field_name),
                        "target": theirs.get(field_name),
                    }
                )
    return diff


def _fill(conn: sqlite3.Connection, rows: list[dict], library_dir: str) -> None:
    """Replace every ``local_art`` row; the caller owns the transaction."""
    if not conn.in_transaction:
        conn.execute("BEGIN IMMEDIATE")
    ensure_tag_suppression_column(conn)
    conn.execute("DELETE FROM local_art")
    columns = ("file_path", *_INSERT_FIELDS)
    sql = (
        f"INSERT INTO local_art ({', '.join(columns)}) "
        f"VALUES ({', '.join('?' for _ in columns)})"
    )
    base = library_dir.rstrip("/")
    for row in rows:
        conn.execute(
            sql,
            (f"{base}/{row['name']}", *(row.get(name) for name in _INSERT_FIELDS)),
        )


def _rotate_backup(backup: Path) -> None:
    """Move an earlier ``.pre-restore`` aside; never overwrite a backup."""
    if not backup.exists():
        return
    stamp = datetime.now().strftime("%Y%m%d%H%M%S")
    rotated = backup.with_name(f"{backup.name}-{stamp}")
    counter = 1
    while rotated.exists():
        rotated = backup.with_name(f"{backup.name}-{stamp}{counter:02d}")
        counter += 1
    os.rename(backup, rotated)
    _LOGGER.info("Library restore: kept the earlier backup as %s", rotated.name)


def _restore_rows(document: dict) -> list[dict]:
    rows = document["rows"]
    for row in rows:
        row.setdefault("legacy_playlist_marker", 0)
    for row in rows:
        row.setdefault("suppressed_tags", "")
    return rows


def _restore_result(rows, target_rows):
    return {"rows": len(rows), "target_rows": len(target_rows), "sample_diff": sample_diff(rows, target_rows)}


def _require_unused_check(target: Path, replace: bool) -> None:
    suffixes = _SQLITE_SIDECARS if replace else ("", *_CHECK_SIDECARS)
    for suffix in suffixes:
        path = target.with_name(target.name + suffix)
        if os.path.lexists(path):
            raise FileExistsError(f"Restore check output {path.name} already exists; choose a new .db name")


def _publish_new_check(building: Path, target: Path) -> None:
    # Exclusive creation also protects against a second restore that passes
    # preflight before this one publishes. Never open an existing check file.
    with building.open("rb") as source:
        descriptor = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o644)
        try:
            with os.fdopen(descriptor, "wb") as output:
                shutil.copyfileobj(source, output)
                output.flush()
                os.fsync(output.fileno())
        except BaseException:
            target.unlink(missing_ok=True)
            raise


def restore_export(
    source: Path,
    target: Path,
    library_dir: str,
    live_db: Path | None = None,
    replace_check: bool = False,
) -> dict[str, Any]:
    """Blocking: rebuild ``target`` from an export; optionally replace the live DB.

    ``target`` is rebuilt from scratch and must be unused unless explicitly
    allowed to replace the default check. With ``live_db``, the live DB is first copied to
    ``<live_db>.pre-restore``; then its ``local_art`` rows are replaced in one
    transaction (schema and triggers stay; the triggers give every row a new
    revision) and the epoch rotates so every replica resyncs fully.
    """
    source, target = Path(source), Path(target)
    if not replace_check:
        _require_unused_check(target, replace_check)
    rows = read_restore_rows(source)

    target.parent.mkdir(parents=True, exist_ok=True)
    if replace_check:
        # The reusable default owns these names. SQLite will not open them
        # during this restore, so discard remnants from earlier versions.
        for suffix in _CHECK_SIDECARS:
            sidecar = target.with_name(target.name + suffix)
            try:
                sidecar.unlink(missing_ok=True)
            except IsADirectoryError as err:
                raise OSError(f"Restore check sidecar is a directory: {sidecar}. Remove this directory and try again.") from err
    # Use a private staging directory so SQLite never opens a pre-existing
    # file or one of its sidecars while rebuilding the check.
    with TemporaryDirectory(prefix=".restore-", dir=target.parent) as staging:
        building = Path(staging) / "check.db"
        prepare_library_database(str(building))
        with closing(sqlite3.connect(building)) as conn, conn:
            _fill(conn, rows, library_dir)
        target_rows = _snapshot(building)["rows"]
        _require_unused_check(target, replace_check)
        if replace_check:
            os.replace(building, target)
        else:
            _publish_new_check(building, target)
    result = _restore_result(rows, target_rows)

    if live_db is not None:
        live_db = Path(live_db)
        backup = live_db.with_name(f"{live_db.name}{PRE_RESTORE_SUFFIX}")
        _rotate_backup(backup)
        with closing(sqlite3.connect(live_db)) as conn:
            with closing(sqlite3.connect(backup)) as copy:
                conn.backup(copy)
            with conn:
                _fill(conn, rows, library_dir)
                rotate_epoch(conn)
                end_rebuild(conn)
        _LOGGER.warning(
            "Library restore: replaced %d live rows from %s (backup %s)",
            len(rows),
            source,
            backup.name,
        )
    return result


def _export_stale(latest: Path, now: float) -> bool:
    """Blocking: True when ``latest`` is missing or older than a day."""
    try:
        return now - latest.stat().st_mtime > EXPORT_STALE_AFTER_S
    except FileNotFoundError:
        return True
    except OSError as err:
        # Mount trouble: the export attempt reports it as a repair.
        _LOGGER.debug("Library export: cannot stat %s: %s", latest, err)
        return True


class ExportScheduler:
    """Write the export 30 s after the last library change, and nightly."""

    def __init__(self, hass: HomeAssistant, primary: Any) -> None:
        self.hass = hass
        self._primary = primary
        self._pending: CALLBACK_TYPE | None = None
        self._stop_callback: CALLBACK_TYPE | None = None
        self._scheduled: set[asyncio.Task[None]] = set()
        self._lock = asyncio.Lock()
        self._stopped = True
        self._retiring = False

    @callback
    def async_start(self) -> Callable[[], None]:
        """Start the nightly export; return the stop callback."""
        self._stopped = False
        hour, minute = EXPORT_DAILY
        cancel_daily = async_track_time_change(
            self.hass, self._async_fire, hour=hour, minute=minute, second=0
        )
        # A fresh primary (or one whose export stopped) gets a baseline soon,
        # not at the next 03:30.
        baseline = None
        if getattr(self._primary, "writer", None) is not None:
            self.async_request()
        else:
            baseline = self.hass.async_create_task(
                self._async_request_if_stale(), f"{DOMAIN} export baseline check"
            )

        @callback
        def _stop() -> None:
            if self._stopped:
                return
            self._stopped = True
            cancel_daily()
            if baseline is not None:
                baseline.cancel()
            if self._pending is not None:
                self._pending()
                self._pending = None
            for task in self._scheduled:
                if not task.cancelling():
                    task.cancel()

        self._stop_callback = _stop
        return _stop

    async def async_stop(self) -> None:
        """Cancel future exports and settle any write before unload."""
        self._retiring = True
        if self._stop_callback is not None:
            self._stop_callback()

        async def drain():
            if self._scheduled:
                await asyncio.gather(*self._scheduled, return_exceptions=True)
            # Direct callers also hold the lock while their write settles.
            async with self._lock:
                pass

        await async_settle(asyncio.create_task(drain()))

    async def _async_request_if_stale(self) -> None:
        latest = Path(self._primary.export_dir) / EXPORT_FILE
        stale = await self.hass.async_add_executor_job(_export_stale, latest, time.time())
        if stale:
            _LOGGER.debug("Library export: %s missing or stale; exporting soon", latest)
            self.async_request()

    @callback
    def async_request(self) -> None:
        """Export after the debounce; a new request restarts the wait."""
        if self._stopped:
            return
        if self._pending is not None:
            self._pending()
        self._pending = async_call_later(self.hass, EXPORT_DEBOUNCE_S, self._async_fire)

    @callback
    def _async_fire(self, _now: datetime | None = None) -> None:
        self._pending = None
        if self._stopped:
            return
        task = self.hass.async_create_background_task(self._async_scheduled_export(), f"{DOMAIN} library export")
        self._scheduled.add(task)
        task.add_done_callback(self._scheduled.discard)

    async def _async_scheduled_export(self) -> None:
        try:
            await self.async_export()
        except HomeAssistantError as err:
            _LOGGER.warning("Scheduled library export did not complete: %s", err)

    async def async_export(self, accept_shrink: bool = False) -> Path | None:
        """Write the export now; return its path, or None when it was not written.

        A failure or a refused shrink is logged and raised as a repair issue;
        the next normal export clears both.
        """
        from .primary_writer import refuse_uncovered_write

        async with self._lock:
            if self._retiring:
                raise HomeAssistantError("The Library exporter has stopped")
            primary = self._primary
            try:
                if writer := getattr(primary, "writer", None):
                    from .primary_recovery import async_export_enrolled

                    path = await async_export_enrolled(writer, dt_util.now(), accept_shrink)
                else:
                    refuse_uncovered_write(self.hass, "Library export without active admission")
                    path = await async_run_library_job(
                        self.hass, write_export, primary.db_path, Path(primary.export_dir), dt_util.now(), accept_shrink,
                    )
            except ExportShrunk as err:
                _LOGGER.error("Library export refused: %s", err)
                ir.async_delete_issue(self.hass, DOMAIN, ISSUE_EXPORT_FAILED)
                ir.async_create_issue(
                    self.hass,
                    DOMAIN,
                    ISSUE_EXPORT_SHRANK,
                    is_fixable=False,
                    severity=ir.IssueSeverity.WARNING,
                    translation_key=ISSUE_EXPORT_SHRANK,
                    translation_placeholders={
                        "previous": str(err.previous_rows),
                        "current": str(err.rows),
                        "previous_tagged": str(err.previous_tagged),
                        "current_tagged": str(err.tagged),
                        "path": str(err.side_path),
                    },
                )
                return None
            except ExportUnreadable as err:
                _LOGGER.error("Library export refused: %s", err)
                ir.async_delete_issue(self.hass, DOMAIN, ISSUE_EXPORT_FAILED)
                ir.async_create_issue(
                    self.hass,
                    DOMAIN,
                    ISSUE_EXPORT_UNREADABLE,
                    is_fixable=False,
                    severity=ir.IssueSeverity.WARNING,
                    translation_key=ISSUE_EXPORT_UNREADABLE,
                    translation_placeholders={
                        "latest": str(Path(primary.export_dir) / EXPORT_FILE),
                        "error": err.error,
                        "path": str(err.side_path),
                    },
                )
                return None
            except (ExportFormatError, OSError, sqlite3.Error) as err:
                _LOGGER.error("Library export to %s failed: %s", primary.export_dir, err)
                ir.async_create_issue(
                    self.hass,
                    DOMAIN,
                    ISSUE_EXPORT_FAILED,
                    is_fixable=False,
                    severity=ir.IssueSeverity.WARNING,
                    translation_key=ISSUE_EXPORT_FAILED,
                    translation_placeholders={"path": str(primary.export_dir), "error": str(err)},
                )
                return None
            ir.async_delete_issue(self.hass, DOMAIN, ISSUE_EXPORT_FAILED)
            ir.async_delete_issue(self.hass, DOMAIN, ISSUE_EXPORT_SHRANK)
            ir.async_delete_issue(self.hass, DOMAIN, ISSUE_EXPORT_UNREADABLE)
            _LOGGER.debug("Library export written to %s", path)
            return path
