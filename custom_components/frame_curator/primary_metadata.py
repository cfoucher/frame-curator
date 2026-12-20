"""Conditional local commits for enrolled metadata producers."""

import os
import sqlite3
from dataclasses import dataclass
from pathlib import Path

from . import inbox_coordination as gate
from . import library_db
from .database import sqlite_connection
from .file_access import is_library_image, open_regular_local_file, same_file_version


class MediaChanged(OSError):
    """The registered image changed during a read."""


@dataclass(frozen=True)
class MediaRow:
    """The exact registered row and file that a prepared result describes."""

    epoch: str
    row: sqlite3.Row
    path: Path
    version: os.stat_result
    mount_id: int

    @property
    def name(self) -> str:
        return self.path.name

    def matches_file(self) -> bool:
        try:
            return same_file_version(self.version, _file_version(self.path, self.mount_id))
        except (OSError, ValueError, gate.CoordinationBlocked):
            return False

    @property
    def file_key(self) -> tuple[int, ...]:
        return (
            self.version.st_dev, self.version.st_ino, self.version.st_size,
            self.version.st_mtime_ns, self.version.st_ctime_ns,
        )


def metadata_connection(db_path, mode="ro"):
    return sqlite_connection(f"{Path(db_path).as_uri()}?mode={mode}", uri=True)


def _row(conn, name):
    conn.row_factory = sqlite3.Row
    return conn.execute("SELECT rowid, * FROM local_art WHERE name = ?", (name,)).fetchone()


def open_media_file(path, mount_id):
    file = open_regular_local_file(path)
    try:
        if int(gate._mount_id(file.fileno())) != mount_id:
            raise OSError("The image is not on the pinned library mount")
    except BaseException:
        file.close()
        raise
    return file


def _file_version(path, mount_id):
    with open_media_file(path, mount_id) as file:
        return os.fstat(file.fileno())


def read_media_row(primary, name) -> MediaRow | None:
    """Take a read-only snapshot without initializing the enrolled database."""
    if not name or name != Path(name).name or not is_library_image(name):
        return None
    path = Path(primary.library_dir) / name
    mount_id = primary.writer.storage._pins["library"][0]
    with metadata_connection(primary.db_path) as conn:
        conn.execute("BEGIN")
        registered = conn.execute("SELECT file_path FROM local_art WHERE name = ?", (name,)).fetchone()
        if not registered or registered[0] != str(path):
            return None
        try:
            version = _file_version(path, mount_id)
        except (OSError, ValueError, gate.CoordinationBlocked):
            return None
        row = _row(conn, name)
        if row is None or row["file_path"] != str(path):
            return None
        epoch = library_db.current_epoch(conn)
        media = MediaRow(epoch, row, path, version, mount_id)
        if not media.matches_file():
            raise MediaChanged("The registered image changed during its row read")
    return media


def media_row_matches(conn, media):
    return (
        _row(conn, media.name) == media.row
        and library_db.current_epoch(conn) == media.epoch
        and media.matches_file()
    )


def _write_row(db_path, media, change, args):
    with metadata_connection(db_path, "rw") as conn:
        conn.execute("BEGIN IMMEDIATE")
        if not media_row_matches(conn, media) or not change(conn, media, *args):
            return None
        return _row(conn, media.name)


def _confirm_row(db_path, media, expected):
    with metadata_connection(db_path) as conn:
        conn.execute("BEGIN")
        return (
            _row(conn, media.name) == expected
            and library_db.current_epoch(conn) == media.epoch
            and media.matches_file()
        )


async def async_commit_row(primary, media, change, *args, current=None):
    """Commit a prepared change if its configuration, row and file still match."""
    committed = None

    async def work(scope):
        nonlocal committed
        if current is None or current():
            committed = await scope.async_run_job(_write_row, primary.db_path, media, change, args)

    async def verify(scope):
        return committed is None or await scope.async_run_job(_confirm_row, primary.db_path, media, committed)

    await primary.writer.async_commit(work, verify)
    return committed is not None
