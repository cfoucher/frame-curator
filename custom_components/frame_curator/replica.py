"""Local replica of the shared library, written only by the sync.

Every box (primary and client) keeps ``library_replica.db``. The sync applies
change sets served by the primary (see ``library_db.changes_since``); frames,
the card index and the media browser read only this replica.
"""

from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass, field

from homeassistant.exceptions import ConfigEntryError

from .library_db import ROW_FIELDS
from .stored_format import old_format_message

REPLICA_FILE = "library_replica.db"

_COLUMNS = ", ".join(ROW_FIELDS)
_PLACEHOLDERS = ", ".join("?" for _ in ROW_FIELDS)
_SAVEPOINT = "replica_apply"
_SHA256 = re.compile(r"[0-9a-fA-F]{64}")


@dataclass
class ApplyResult:
    """Names the change set added, changed or removed in the replica."""

    added: list[str] = field(default_factory=list)
    updated: list[str] = field(default_factory=list)
    removed: list[str] = field(default_factory=list)


def ensure_replica_schema(conn: sqlite3.Connection) -> None:
    """Create the replica tables or refuse an old shape before any writes."""
    columns = {row[1] for row in conn.execute("PRAGMA table_info(replica)")}
    if columns and not columns.issuperset(ROW_FIELDS):
        raise ConfigEntryError(old_format_message(f"The library copy {REPLICA_FILE}", "unknown"))
    conn.execute(
        "CREATE TABLE IF NOT EXISTS replica ("
        "name TEXT PRIMARY KEY, tags TEXT, description TEXT, "
        "processed_at TEXT, width INT, height INT, file_size INT, "
        "sha256 TEXT, focus TEXT, revision INT)"
    )
    conn.execute(
        "CREATE TABLE IF NOT EXISTS replica_meta (key TEXT PRIMARY KEY, value TEXT)"
    )


def replica_state(conn: sqlite3.Connection) -> tuple[str | None, int | None]:
    """Return the (epoch, revision) of the last applied change set."""
    meta = dict(
        conn.execute(
            "SELECT key, value FROM replica_meta WHERE key IN ('epoch', 'revision')"
        ).fetchall()
    )
    revision = meta.get("revision")
    return meta.get("epoch"), int(revision) if revision is not None else None


def _validated(change: dict) -> tuple[str, int, list[tuple], list[str], bool]:
    """Check the whole change set before anything is written."""
    epoch = change["epoch"]
    revision = change["revision"]
    if not isinstance(epoch, str):
        raise ValueError(f"change epoch must be a string, got {epoch!r}")
    if not isinstance(revision, int) or isinstance(revision, bool):
        raise ValueError(f"change revision must be an integer, got {revision!r}")
    values = []
    for item in change.get("rows") or []:
        if not isinstance(item, dict):
            raise ValueError(f"change row must be an object, got {item!r}")
        name = item["name"]
        if not isinstance(name, str) or not name:
            raise ValueError(f"change row has no usable name: {item!r}")
        size = item.get("file_size")
        if size is not None and (type(size) is not int or not 0 <= size < 2**63):
            raise ValueError("change row file_size must be a non-negative SQLite integer or null")
        digest = item.get("sha256")
        if digest is not None and (not isinstance(digest, str) or not _SHA256.fullmatch(digest)):
            raise ValueError("change row sha256 must be a 64-digit hexadecimal string or null")
        values.append(tuple(item.get(column) for column in ROW_FIELDS))
    deleted = list(change.get("deleted") or [])
    for name in deleted:
        if not isinstance(name, str) or not name:
            raise ValueError(f"deleted name must be a string, got {name!r}")
    return epoch, revision, values, deleted, bool(change.get("full"))


def apply_changes(conn: sqlite3.Connection, change: dict) -> ApplyResult:
    """Apply a decoded ``ChangeSet`` to the replica in one transaction.

    ``full`` replaces the table: rows absent from the payload are removed.
    The change's epoch and revision are stored with the rows. On any error
    nothing is written. A savepoint keeps this atomic whether or not the
    caller already has a transaction open; the outermost commit is the
    caller's (or the savepoint release when none is open).
    """
    epoch, revision, values, deleted, full = _validated(change)
    incoming = {value[0] for value in values}

    conn.execute(f"SAVEPOINT {_SAVEPOINT}")
    try:
        existing = {
            item[0]: tuple(item)
            for item in conn.execute(f"SELECT {_COLUMNS} FROM replica")
        }
        if full:
            gone = sorted(set(existing) - incoming)
        else:
            gone = sorted(set(deleted) & set(existing) - incoming)
        conn.executemany(
            "DELETE FROM replica WHERE name = ?", [(name,) for name in gone]
        )
        conn.executemany(
            f"INSERT OR REPLACE INTO replica ({_COLUMNS}) VALUES ({_PLACEHOLDERS})",
            values,
        )
        conn.executemany(
            "INSERT OR REPLACE INTO replica_meta (key, value) VALUES (?, ?)",
            (("epoch", epoch), ("revision", str(revision))),
        )
    except BaseException:
        conn.execute(f"ROLLBACK TO {_SAVEPOINT}")
        conn.execute(f"RELEASE {_SAVEPOINT}")
        raise
    conn.execute(f"RELEASE {_SAVEPOINT}")

    added: list[str] = []
    updated: list[str] = []
    for value in values:
        name = value[0]
        before = existing.get(name)
        if before is None:
            if name not in added:
                added.append(name)
        elif before != value and name not in updated:
            updated.append(name)
    return ApplyResult(added=sorted(added), updated=sorted(updated), removed=gone)


def _as_dict(item: tuple) -> dict:
    return dict(zip(ROW_FIELDS, item, strict=True))


def all_rows(conn: sqlite3.Connection) -> list[dict]:
    """Return every replica row, ordered by name."""
    return [
        _as_dict(item)
        for item in conn.execute(f"SELECT {_COLUMNS} FROM replica ORDER BY name")
    ]


def tag_strings(conn: sqlite3.Connection) -> list[str | None]:
    """Read just the tags column, including rows with no tags."""
    return [tags for (tags,) in conn.execute("SELECT tags FROM replica").fetchall()]


def count(conn: sqlite3.Connection) -> int:
    """Return the number of replica rows."""
    return conn.execute("SELECT COUNT(*) FROM replica").fetchone()[0]


def row(conn: sqlite3.Connection, name: str) -> dict | None:
    """Return one replica row, or None if the name is unknown."""
    item = conn.execute(
        f"SELECT {_COLUMNS} FROM replica WHERE name = ?", (name,)
    ).fetchone()
    return _as_dict(item) if item is not None else None


def names_by_processed_at(conn: sqlite3.Connection) -> list[str]:
    """Return names oldest first (ties by name): the playlist append order."""
    return [
        item[0]
        for item in conn.execute(
            "SELECT name FROM replica ORDER BY processed_at, name"
        )
    ]


def rows_by_name(conn: sqlite3.Connection, names) -> dict[str, dict]:
    """Replica rows for ``names`` (unknown names are absent), in batched queries."""
    wanted = list(dict.fromkeys(names))
    result: dict[str, dict] = {}
    for start in range(0, len(wanted), 500):
        chunk = wanted[start : start + 500]
        marks = ", ".join("?" for _ in chunk)
        for item in conn.execute(
            f"SELECT {_COLUMNS} FROM replica WHERE name IN ({marks})", chunk
        ):
            row = _as_dict(item)
            result[row["name"]] = row
    return result
