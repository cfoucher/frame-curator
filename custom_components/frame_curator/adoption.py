"""Adopt (copy) the 2.x databases into the 3.0 folder.

3.0.0 is a clean install under a new domain, but the data carries over. The
library step of the config flow copies the library databases; a frame's
first setup copies its old per-frame database. Copies only: the source
folder is never written, so it stays the rollback source.

Blocking; run in the executor. This module imports nothing from Home
Assistant or the package, so the dry runs (D1-D3 in the 3.0 design) can load
it on its own and point it at copies of the live databases.

Each copy:

1. copies the source file, and its ``-journal`` if one is left over, to a
   staging file next to the destination. Opening the source itself, even
   read-only, cannot replay a hot rollback journal without writing the
   source; the staging copy can;
2. copies the staging database into a temporary file with SQLite's backup
   API (this replays any hot journal on the staging copy);
3. checks ``PRAGMA integrity_check`` on the temporary file;
4. checks that every table has the same ``COUNT(*)`` in the staging copy (the
   source's committed state) and the temporary file;
5. removes any stray ``-journal`` next to the destination, moves the
   temporary file over it with ``os.replace`` (atomic; the destination is
   never deleted first) and fsyncs the directory so the new entry survives a
   power loss.

Any failure removes the staging and temporary files and raises
:class:`AdoptionError`; the destination is left as it was. A failure to
remove those files is logged, never raised over the real error.
"""

from __future__ import annotations

import glob
import logging
import os
import shutil
import sqlite3
from contextlib import closing
from dataclasses import dataclass

LIBRARY_FILES = ("art_library.db", "library_replica.db")
FRAME_DB_GLOB = "art_library_*.db"
DONT_ADOPT = "none"

_LOGGER = logging.getLogger(__name__)

_STAGE = ".adopt-stage"
_TMP = ".adopt-tmp"
_JOURNAL = "-journal"


class AdoptionError(Exception):
    """The old data could not be copied and verified; nothing was changed."""


def table_counts(path: str) -> dict[str, int]:
    """Row count per table (SQLite's internal tables excluded)."""
    with closing(sqlite3.connect(path)) as conn:
        tables = [
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
            )
        ]
        counts = {}
        for table in tables:
            quoted = table.replace('"', '""')
            counts[table] = conn.execute(f'SELECT COUNT(*) FROM "{quoted}"').fetchone()[0]
        return counts


def _remove(*paths: str) -> None:
    for path in paths:
        for candidate in (path, path + _JOURNAL):
            try:
                os.remove(candidate)
            except FileNotFoundError:
                pass


def _cleanup(*paths: str) -> None:
    """Best-effort removal for ``finally``: log, never raise over the real error."""
    for path in paths:
        try:
            _remove(path)
        except OSError as err:
            _LOGGER.warning("Adoption: could not remove %s: %s", path, err)


def _fsync_dir(directory: str) -> None:
    """Make a rename in ``directory`` durable (skipped where directories cannot be opened)."""
    try:
        fd = os.open(directory, os.O_RDONLY)
    except OSError:
        return  # Windows: a directory cannot be opened; NTFS journals the rename
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def copy_database(src: str, dst: str) -> dict[str, int]:
    """Copy ``src`` to ``dst`` and verify it; return the row counts.

    ``src`` is only read. Raises :class:`AdoptionError` on any failure, with
    no file left behind.
    """
    name = os.path.basename(src)
    if not os.path.isfile(src):
        raise AdoptionError(f"{name}: not found in {os.path.dirname(src)}")
    created_dir = not os.path.isdir(os.path.dirname(dst))
    stage, tmp = dst + _STAGE, dst + _TMP
    try:
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        _remove(stage, tmp)
        shutil.copyfile(src, stage)
        if os.path.exists(src + _JOURNAL):
            shutil.copyfile(src + _JOURNAL, stage + _JOURNAL)
        with closing(sqlite3.connect(stage)) as source, closing(sqlite3.connect(tmp)) as target:
            source.backup(target)
        with closing(sqlite3.connect(tmp)) as conn:
            check = conn.execute("PRAGMA integrity_check").fetchone()[0]
        if check != "ok":
            raise AdoptionError(f"{name}: integrity check failed ({check})")
        expected = table_counts(stage)
        copied = table_counts(tmp)
        if copied != expected:
            differ = sorted(t for t in set(expected) | set(copied) if expected.get(t) != copied.get(t))
            raise AdoptionError(f"{name}: row counts differ in {', '.join(differ)}")
        # A stray journal must not be replayed into the copy. The file itself
        # is replaced atomically, never deleted first.
        try:
            os.remove(dst + _JOURNAL)
        except FileNotFoundError:
            pass
        os.replace(tmp, dst)
        _fsync_dir(os.path.dirname(dst))
        return copied
    except AdoptionError:
        raise
    except (sqlite3.Error, OSError) as err:
        raise AdoptionError(f"{name}: {err}") from err
    finally:
        _cleanup(stage, tmp)
        if created_dir:
            try:
                if os.path.isdir(os.path.dirname(dst)) and not os.listdir(os.path.dirname(dst)):
                    os.rmdir(os.path.dirname(dst))
            except OSError as err:
                _LOGGER.warning("Adoption: could not remove %s: %s", os.path.dirname(dst), err)


def library_adoption_offered(src_dir: str, dst_dir: str) -> bool:
    """Offer adoption when the old library exists and the new one does not."""
    return os.path.isfile(os.path.join(src_dir, LIBRARY_FILES[0])) and not os.path.exists(
        os.path.join(dst_dir, LIBRARY_FILES[0])
    )


def adopt_library(src_dir: str, dst_dir: str) -> dict[str, dict[str, int]]:
    """Copy the library databases that exist in ``src_dir``; all or nothing."""
    if not os.path.isfile(os.path.join(src_dir, LIBRARY_FILES[0])):
        raise AdoptionError(f"{LIBRARY_FILES[0]}: not found in {src_dir}")
    done: dict[str, dict[str, int]] = {}
    try:
        for name in LIBRARY_FILES:
            src = os.path.join(src_dir, name)
            if os.path.isfile(src):
                done[name] = copy_database(src, os.path.join(dst_dir, name))
    except AdoptionError:
        _cleanup(*(os.path.join(dst_dir, name) for name in done))
        raise
    return done


@dataclass(frozen=True)
class LegacyFrameDb:
    """An old per-frame database, described by its contents."""

    path: str
    old_entry_id: str
    rule: str
    playlist: int
    last_shown: str | None

    @property
    def label(self) -> str:
        rule = f"rule '{self.rule}'" if self.rule else "no rule"
        shown = f"last shown {self.last_shown}" if self.last_shown else "never shown"
        return f"{self.old_entry_id[:8]}… — {rule}, {self.playlist} in playlist, {shown}"


def old_entry_id(path: str) -> str:
    """The 2.x entry ID in an old frame database's name, ``art_library_<id>.db``."""
    return os.path.basename(path)[len("art_library_") : -len(".db")]


def _describe(path: str) -> LegacyFrameDb:
    old_id = old_entry_id(path)
    rule, playlist, last_shown = "", 0, None
    try:
        # immutable: read the file as it is, take no locks, write nothing.
        with closing(sqlite3.connect(f"file:{path}?mode=ro&immutable=1", uri=True)) as conn:
            row = conn.execute("SELECT value FROM frame_state WHERE key = 'rule'").fetchone()
            rule = row[0] if row and row[0] else ""
            playlist = conn.execute("SELECT COUNT(*) FROM playlist").fetchone()[0]
            shown = conn.execute("SELECT MAX(shown_at) FROM shown").fetchone()[0]
            last_shown = str(shown)[:10] if shown else None
    except sqlite3.Error:
        rule = ""
    return LegacyFrameDb(path, old_id, rule, playlist, last_shown)


def scan_frame_dbs(src_dir: str) -> list[LegacyFrameDb]:
    """The old per-frame databases in ``src_dir``, read-only, sorted by name."""
    paths = sorted(glob.glob(os.path.join(glob.escape(src_dir), FRAME_DB_GLOB)))
    return [_describe(path) for path in paths if os.path.isfile(path)]
