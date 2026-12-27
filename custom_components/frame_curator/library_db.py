"""Authoritative library revisions for the shared ``local_art`` table.

SQLite triggers stamp every insert, update and delete of ``local_art`` with a
monotonically increasing ``revision`` taken from ``library_meta``. Deletes
leave a tombstone in ``local_art_deleted``. Because the bookkeeping lives in
the database, writers outside the integration (plain ``sqlite3`` scripts) are
tracked too. ``changes_since`` turns that into a change set for replicas.
"""

from __future__ import annotations

import logging
import os
import secrets
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime
from enum import IntEnum
from typing import TypeGuard

from .rules import known_tags, normalize_tag

_LOGGER = logging.getLogger(__name__)

# Tables that exist only in the shared library database. A per-frame copy
# would shadow them through an ATTACH (see database._prepare_entry_database).
SHARED_LIBRARY_TABLES = ("local_art", "library_meta", "local_art_deleted")

# The old selection flag in local_art.tags was not an AI tag.
LEGACY_PLAYLIST_MARKER = "current rotation"


class LegacyPlaylistMarker(IntEnum):
    """Pending selection membership and provenance of the copied marker text."""

    NONE = 0
    COPIED_TAG = 1
    REPLACED_TAG = 2


ROW_FIELDS = (
    "name",
    "tags",
    "description",
    "processed_at",
    "width",
    "height",
    "file_size",
    "sha256",
    # 2.0.4 smart crop: the AI subject box and/or a manual crop (crop.py).
    "focus",
    "revision",
)

# Local backups include tag origins and any pending legacy playlist marker.
# Shares and replicas use ROW_FIELDS only.
EXPORT_ROW_FIELDS = (*ROW_FIELDS, "specified_tags", "ai_tags", "ai_tagged_at", "legacy_playlist_marker", "suppressed_tags")

# Columns whose change is a library change. ``revision`` and ``name`` are
# deliberately absent so the trigger's own write cannot re-fire it, and
# ``is_favorite`` is no longer part of the shared library.
_TRACKED_COLUMNS = (
    "tags, description, processed_at, width, height, file_size, sha256, file_path, focus"
)

_NEXT = (
    "(SELECT CAST(value AS INTEGER) FROM library_meta "
    "WHERE key = 'next_revision')"
)
_BUMP = (
    "UPDATE library_meta SET value = CAST(CAST(value AS INTEGER) + 1 AS TEXT) "
    "WHERE key = 'next_revision';"
)


def _basename_sql(expr: str) -> str:
    """SQL for the part of ``expr`` after its last '/'."""
    return f"substr({expr}, length(rtrim({expr}, replace({expr}, '/', ''))) + 1)"


def _free_name_sql(path_expr: str, rowid_expr: str) -> str:
    """SQL yielding the basename, or NULL if another row already owns it."""
    base = _basename_sql(path_expr)
    return (
        f"CASE WHEN NOT EXISTS (SELECT 1 FROM local_art "
        f"WHERE name = {base} AND rowid != {rowid_expr}) THEN {base} END"
    )


def _basename(path: str) -> str:
    return path.rsplit("/", 1)[-1]


@dataclass
class ChangeSet:
    """Library rows changed since a revision, or the whole library."""

    epoch: str
    revision: int
    rows: list[dict] = field(default_factory=list)
    deleted: list[str] = field(default_factory=list)
    full: bool = False


def _columns(conn: sqlite3.Connection) -> list[str]:
    return [row[1] for row in conn.execute("PRAGMA table_info(local_art)")]


def combine_tags(specified: str, ai: str, suppressed: str = "") -> str:
    """Combine tags in source order, keeping the first spelling of each tag."""
    excluded = known_tags([suppressed])
    unique: dict[str, str] = {}
    for source in (specified, ai):
        for part in source.split(","):
            if (name := normalize_tag(part)) and name not in excluded:
                unique.setdefault(name, part)
    return ",".join(unique.values())


def specified_tag_changes(row: sqlite3.Row, add: list[str], remove: list[str]) -> tuple[str, str] | None:
    """Return changed specified and suppressed text, or None for a no-op."""
    specified = row["specified_tags"]
    old_suppression = row["suppressed_tags"] if "suppressed_tags" in row.keys() else ""
    removed = set(remove)
    parts = specified.split(",") if specified else []
    present = known_tags([specified])
    additions = set(add) - removed
    remaining = [part for part in parts if normalize_tag(part) not in removed]
    remaining.extend(tag for tag in add if tag in additions and tag not in present)
    suppressed = known_tags([old_suppression]) - additions
    suppressed.update(removed & (present | known_tags([row["ai_tags"], row["tags"]])))
    new = ",".join(remaining), ",".join(sorted(suppressed))
    return new if new != (specified, old_suppression) else None


def update_specified_tags(
    conn: sqlite3.Connection, row: sqlite3.Row, add: list[str], remove: list[str], *, preserve_revision=False,
) -> bool:
    """Edit a row in the caller's write transaction and let the revision trigger run."""
    if (changes := specified_tag_changes(row, add, remove)) is None:
        return False
    specified, suppressed = changes
    combined = combine_tags(specified, row["ai_tags"], suppressed)
    assignments = ["specified_tags=?"]
    values = [specified]
    if suppressed or "suppressed_tags" in row.keys():
        if "suppressed_tags" not in row.keys():
            ensure_tag_suppression_column(conn)
        assignments.append("suppressed_tags=?")
        values.append(suppressed)
    if not preserve_revision or combined != row["tags"]:
        assignments.append("tags=?")
        values.append(combined)
    conn.execute(f"UPDATE local_art SET {', '.join(assignments)} WHERE rowid=?", (*values, row["rowid"]))
    stored = conn.execute(
        f"SELECT specified_tags, tags, ai_tags, {tag_suppression_sql(conn)} FROM local_art WHERE rowid=?",
        (row["rowid"],),
    ).fetchone()
    if stored is None or tuple(stored) != (specified, combined, row["ai_tags"], suppressed):
        raise OSError("The Library did not confirm the tag edit")
    return True


def tag_suppression_sql(conn: sqlite3.Connection) -> str:
    """Select suppression from current and pre-suppression Library databases."""
    columns = conn.execute(f"PRAGMA {_q(conn)}table_info(local_art)")
    return "suppressed_tags" if any(row[1] == "suppressed_tags" for row in columns) else "''"


def ensure_tag_suppression_column(conn: sqlite3.Connection) -> None:
    """Allow older enrolled databases to upgrade under writer admission."""
    if tag_suppression_sql(conn) == "''":
        conn.execute(f"ALTER TABLE {_q(conn)}local_art ADD COLUMN suppressed_tags TEXT NOT NULL DEFAULT ''")


def is_iso_timestamp(value: object) -> TypeGuard[str]:
    """Check date and time text, including SQLite's space separator."""
    if not isinstance(value, str) or not any(separator in value for separator in ("T", "t", " ")):
        return False
    try:
        datetime.fromisoformat(value)
    except ValueError:
        return False
    return True


def legacy_ai_tagged_at(
    tags: str | None, description: str | None, processed_at: object, upgraded_at: str
) -> str | None:
    """Infer AI history for a row from before it was recorded separately."""
    if (description or "").strip() or any(
        (name := normalize_tag(part)) and name != LEGACY_PLAYLIST_MARKER
        for part in (tags or "").split(",")
    ):
        return processed_at if is_iso_timestamp(processed_at) else upgraded_at
    return None


def has_playlist_marker(tags: str | None) -> bool:
    """Check the spelling of the old selection flag in a legacy tag string."""
    return any(normalize_tag(part) == LEGACY_PLAYLIST_MARKER for part in (tags or "").split(","))


def ensure_library_schema(conn: sqlite3.Connection) -> None:
    """Create or migrate the shared library tables. Idempotent.

    ``local_art`` with every column, plus revision tracking. Frames (through
    the client's DB init) and the library primary both call this. The caller
    owns the transaction.
    """
    # SQLite does not start a transaction for DDL. Lock before checking the
    # schema so concurrent initializers cannot both attempt the same upgrade.
    if not conn.in_transaction:
        conn.execute("BEGIN IMMEDIATE")
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS local_art (
            file_path TEXT PRIMARY KEY,
            tags TEXT,
            description TEXT,
            processed_at TIMESTAMP,
            width INTEGER,
            height INTEGER,
            file_size INTEGER
        )
        """
    )
    columns = _columns(conn)
    if "is_favorite" not in columns:
        _LOGGER.info("DB Sync: adding 'is_favorite' column to local_art")
        conn.execute("ALTER TABLE local_art ADD COLUMN is_favorite INTEGER DEFAULT 0")
    if "legacy_playlist_marker" not in columns:
        # Record provenance only when it is known, before separating legacy tags.
        conn.execute("ALTER TABLE local_art ADD COLUMN legacy_playlist_marker INTEGER NOT NULL DEFAULT 0")
    if "ai_tagged_at" not in columns:
        _upgrade_tag_schema(conn)
    ensure_revision_schema(conn)
    ensure_tag_suppression_column(conn)


def _upgrade_tag_schema(conn: sqlite3.Connection) -> None:
    """Classify legacy rows without writing any revision-tracked columns."""
    conn.execute("ALTER TABLE local_art ADD COLUMN specified_tags TEXT NOT NULL DEFAULT ''")
    conn.execute("ALTER TABLE local_art ADD COLUMN ai_tags TEXT NOT NULL DEFAULT ''")
    conn.execute("ALTER TABLE local_art ADD COLUMN ai_tagged_at TIMESTAMP")
    upgraded_at = datetime.now().isoformat()
    rows = conn.execute("SELECT rowid, tags, description, processed_at FROM local_art")
    conn.executemany(
        "UPDATE local_art SET ai_tags = ?, ai_tagged_at = ?, legacy_playlist_marker = ? WHERE rowid = ?",
        (
            (tags or "", legacy_ai_tagged_at(tags, description, processed_at, upgraded_at),
             has_playlist_marker(tags), rowid)
            for rowid, tags, description, processed_at in rows
        ),
    )


def prepare_library_database(path: str) -> None:
    """Blocking: create or migrate the library DB file at ``path``."""
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    conn = sqlite3.connect(path)
    try:
        with conn:
            ensure_library_schema(conn)
    finally:
        conn.close()


def ensure_revision_schema(conn: sqlite3.Connection) -> None:
    """Add revision tracking to ``local_art``. Idempotent.

    The caller owns the transaction (commit happens in the caller).
    """
    # Triggers must never re-fire themselves; this is SQLite's default.
    conn.execute("PRAGMA recursive_triggers = OFF")

    cols = _columns(conn)
    for column, decl in (
        ("sha256", "TEXT"),
        ("revision", "INTEGER"),
        ("name", "TEXT"),
        ("focus", "TEXT"),
    ):
        if column not in cols:
            _LOGGER.info("DB Sync: adding '%s' column to local_art", column)
            conn.execute(f"ALTER TABLE local_art ADD COLUMN {column} {decl}")

    conn.execute(
        "CREATE TABLE IF NOT EXISTS local_art_deleted ("
        "name TEXT PRIMARY KEY, revision INTEGER)"
    )
    conn.execute(
        "CREATE TABLE IF NOT EXISTS library_meta ("
        "key TEXT PRIMARY KEY, value TEXT)"
    )
    conn.execute(
        "INSERT OR IGNORE INTO library_meta (key, value) "
        "VALUES ('next_revision', '1')"
    )
    conn.execute(
        "INSERT OR IGNORE INTO library_meta (key, value) VALUES ('epoch', ?)",
        (secrets.token_hex(16),),
    )

    _backfill(conn)

    # A trigger from before 2.0.4 does not watch `focus`: replace it.
    trigger = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type = 'trigger' AND name = 'local_art_rev_upd'"
    ).fetchone()
    if trigger and "focus" not in (trigger[0] or ""):
        conn.execute("DROP TRIGGER local_art_rev_upd")

    conn.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS local_art_name ON local_art(name)"
    )
    _create_triggers(conn)


def _backfill(conn: sqlite3.Connection) -> None:
    """Give existing rows a name and a revision in one migration step.

    Only rows that were never migrated (``revision IS NULL``) are named, so a
    duplicate left nameless is warned about once, not on every schema check.
    """
    taken = {
        row[0]
        for row in conn.execute(
            "SELECT name FROM local_art WHERE name IS NOT NULL"
        )
    }
    for rowid, file_path in conn.execute(
        "SELECT rowid, file_path FROM local_art "
        "WHERE name IS NULL AND revision IS NULL AND file_path IS NOT NULL "
        "ORDER BY rowid"
    ).fetchall():
        name = _basename(file_path)
        if not name:
            continue
        if name in taken:
            _LOGGER.warning(
                "DB Sync: local_art name '%s' already used; leaving %s "
                "without a name",
                name,
                file_path,
            )
            continue
        taken.add(name)
        conn.execute(
            "UPDATE local_art SET name = ? WHERE rowid = ?", (name, rowid)
        )

    missing = [
        row[0]
        for row in conn.execute(
            "SELECT rowid FROM local_art WHERE revision IS NULL ORDER BY rowid"
        )
    ]
    if not missing:
        return
    next_revision = int(
        conn.execute(
            "SELECT value FROM library_meta WHERE key = 'next_revision'"
        ).fetchone()[0]
    )
    for rowid in missing:
        conn.execute(
            "UPDATE local_art SET revision = ? WHERE rowid = ?",
            (next_revision, rowid),
        )
        next_revision += 1
    conn.execute(
        "UPDATE library_meta SET value = ? WHERE key = 'next_revision'",
        (str(next_revision),),
    )


def _create_triggers(conn: sqlite3.Connection) -> None:
    conn.execute(
        f"""
        CREATE TRIGGER IF NOT EXISTS local_art_rev_ins
        AFTER INSERT ON local_art
        BEGIN
            UPDATE local_art
               SET name = COALESCE(
                       NEW.name, {_free_name_sql("NEW.file_path", "NEW.rowid")}
                   ),
                   revision = {_NEXT}
             WHERE rowid = NEW.rowid;
            DELETE FROM local_art_deleted
             WHERE name = (SELECT name FROM local_art WHERE rowid = NEW.rowid);
            {_BUMP}
        END
        """
    )
    conn.execute(
        f"""
        CREATE TRIGGER IF NOT EXISTS local_art_rev_upd
        AFTER UPDATE OF {_TRACKED_COLUMNS} ON local_art
        BEGIN
            INSERT OR REPLACE INTO local_art_deleted (name, revision)
            SELECT OLD.name, {_NEXT}
             WHERE OLD.name IS NOT NULL
               AND NEW.file_path IS NOT OLD.file_path
               AND OLD.name IS NOT {_basename_sql("NEW.file_path")};
            UPDATE local_art
               SET name = CASE
                       WHEN NEW.file_path IS OLD.file_path THEN NEW.name
                       WHEN OLD.name IS {_basename_sql("NEW.file_path")}
                           THEN OLD.name
                       ELSE {_free_name_sql("NEW.file_path", "NEW.rowid")}
                   END,
                   revision = {_NEXT}
             WHERE rowid = NEW.rowid;
            DELETE FROM local_art_deleted
             WHERE name = (SELECT name FROM local_art WHERE rowid = NEW.rowid);
            {_BUMP}
        END
        """
    )
    conn.execute(
        f"""
        CREATE TRIGGER IF NOT EXISTS local_art_rev_del
        AFTER DELETE ON local_art
        BEGIN
            INSERT OR REPLACE INTO local_art_deleted (name, revision)
            SELECT OLD.name, {_NEXT} WHERE OLD.name IS NOT NULL;
            {_BUMP}
        END
        """
    )


def library_schema(conn: sqlite3.Connection) -> str:
    """Return the schema holding the authoritative library tables.

    The integration's normal connection opens a per-frame database and
    attaches the shared library as ``shared_local``. Unqualified names would
    resolve to ``main`` first, so readers qualify every table with the schema
    that actually holds ``local_art`` *and* ``library_meta``.
    """
    candidates = []
    for _seq, name, _file in conn.execute("PRAGMA database_list").fetchall():
        if name == "temp":
            continue
        quoted = name.replace('"', '""')
        tables = {
            row[0]
            for row in conn.execute(
                f'SELECT name FROM "{quoted}".sqlite_master '
                "WHERE type = 'table' AND name IN (?, ?, ?)",
                SHARED_LIBRARY_TABLES,
            )
        }
        if tables.issuperset(SHARED_LIBRARY_TABLES):
            candidates.append(name)
    if len(candidates) != 1:
        raise sqlite3.OperationalError(
            "expected exactly one database with the library revision tables, "
            f"found {candidates or 'none'}"
        )
    return candidates[0]


def _q(conn: sqlite3.Connection) -> str:
    return '"' + library_schema(conn).replace('"', '""') + '".'


def current_epoch(conn: sqlite3.Connection) -> str:
    """Return the library epoch; a new epoch invalidates replica revisions."""
    row = conn.execute(
        f"SELECT value FROM {_q(conn)}library_meta WHERE key = 'epoch'"
    ).fetchone()
    return row[0]


def max_revision(conn: sqlite3.Connection) -> int:
    """Return the newest revision assigned to a row or a tombstone (0 if none)."""
    row = conn.execute(
        f"SELECT value FROM {_q(conn)}library_meta WHERE key = 'next_revision'"
    ).fetchone()
    return int(row[0]) - 1


def rotate_epoch(conn: sqlite3.Connection) -> str:
    """Start a new epoch (after a restore) so every replica resyncs fully."""
    epoch = secrets.token_hex(16)
    conn.execute(
        f"INSERT OR REPLACE INTO {_q(conn)}library_meta (key, value) "
        "VALUES ('epoch', ?)",
        (epoch,),
    )
    return epoch


# -- a purged library that is registered again --------------------------------
#
# After a purge, Sync library registers the same files again. They are not new
# photos, and a replica calls nothing new in a sync that brings a new epoch. So
# while the mark is there, the epoch that replicas see carries a count that
# Sync library moves with each file it registers. The stored epoch stays as it
# is: the primary's own checks compare it.


def published_epoch(conn: sqlite3.Connection) -> str:
    """Return the epoch that replicas see."""
    epoch = current_epoch(conn)
    row = conn.execute(f"SELECT value FROM {_q(conn)}library_meta WHERE key = 'rebuild'").fetchone()
    return epoch if row is None else f"{epoch}.{row[0]}"


def start_rebuild(conn: sqlite3.Connection) -> None:
    """Note in a purge's transaction that the library is to be registered again."""
    rotate_epoch(conn)
    conn.execute(f"INSERT OR REPLACE INTO {_q(conn)}library_meta (key, value) VALUES ('rebuild', '0')")


def note_rebuilt_row(conn: sqlite3.Connection) -> None:
    """Note in its transaction that Sync library registered a file."""
    conn.execute(
        f"UPDATE {_q(conn)}library_meta SET value = CAST(CAST(value AS INTEGER) + 1 AS TEXT) "
        "WHERE key = 'rebuild'"
    )


def rebuild_pending(conn: sqlite3.Connection) -> bool:
    """Whether a purged library is still being registered again."""
    return conn.execute(f"SELECT 1 FROM {_q(conn)}library_meta WHERE key = 'rebuild'").fetchone() is not None


def end_rebuild(conn: sqlite3.Connection) -> None:
    """Additions count as new photos again."""
    conn.execute(f"DELETE FROM {_q(conn)}library_meta WHERE key = 'rebuild'")


def changes_since(
    conn: sqlite3.Connection,
    since: int | None,
    epoch: str | None,
    *,
    for_export: bool = False,
) -> ChangeSet:
    """Read changes or a full snapshot; include tag origins only for local exports."""
    schema = _q(conn)
    current = published_epoch(conn)
    revision = max_revision(conn)
    full = since is None or epoch != current or since > revision
    fields = EXPORT_ROW_FIELDS if for_export else ROW_FIELDS
    selected = (*fields[:-1], tag_suppression_sql(conn)) if for_export else fields
    select = (
        f"SELECT {', '.join(selected)} FROM {schema}local_art "
        "WHERE name IS NOT NULL"
    )
    if full:
        cursor = conn.execute(f"{select} ORDER BY revision, name")
        deleted: list[str] = []
    else:
        cursor = conn.execute(
            f"{select} AND revision > ? ORDER BY revision, name", (since,)
        )
        deleted = [
            row[0]
            for row in conn.execute(
                f"SELECT name FROM {schema}local_art_deleted "
                "WHERE revision > ? ORDER BY revision, name",
                (since,),
            )
        ]
    rows = [dict(zip(fields, row, strict=True)) for row in cursor]
    return ChangeSet(
        epoch=current, revision=revision, rows=rows, deleted=deleted, full=full
    )


# -- focus (2.0.4 smart crop) ---------------------------------------------------


def get_focus(conn: sqlite3.Connection, name: str) -> dict | None:
    """The validated focus of ``name``, or None (absent, unknown or invalid)."""
    from .crop import parse_focus

    row = conn.execute("SELECT focus FROM local_art WHERE name = ?", (name,)).fetchone()
    return parse_focus(row[0]) if row else None


def set_focus(conn: sqlite3.Connection, name: str, focus: dict | None) -> bool:
    """Store ``focus`` (or clear it). True when the row exists; the caller commits."""
    from .crop import dump_focus

    cursor = conn.execute(
        "UPDATE local_art SET focus = ? WHERE name = ?", (dump_focus(focus), name)
    )
    return cursor.rowcount > 0


def set_ai_focus(conn: sqlite3.Connection, name: str, focus: dict) -> bool:
    """Store an AI focus unless a manual choice exists (manual always wins)."""
    current = get_focus(conn, name)
    if current is not None and current.get("source") == "manual":
        return False
    if current == focus:
        return False
    return set_focus(conn, name, focus)


def tag_local_art(conn, path, tags, description, focus, *, provenance_only_when_unchanged=False):
    """Tag a row once while retaining specified tags, focus and playlist provenance."""
    from .crop import dump_focus

    row = conn.execute(
        f"SELECT specified_tags, tags, description, focus, {tag_suppression_sql(conn)} FROM local_art "
        "WHERE file_path = ? AND ai_tagged_at IS NULL", (path,),
    ).fetchone()
    if row is None:
        return False
    combined = combine_tags(row[0], tags, row[4])
    raw_focus = dump_focus(focus)
    assignments = "ai_tags=?, ai_tagged_at=?, legacy_playlist_marker=CASE WHEN legacy_playlist_marker <> 0 THEN ? ELSE 0 END"
    params = (tags, datetime.now().isoformat(), LegacyPlaylistMarker.REPLACED_TAG)
    if not (provenance_only_when_unchanged and combined == row[1] and description == row[2]
            and (row[3] is not None or raw_focus is None)):
        assignments += ", tags=?, description=?, focus=COALESCE(focus, ?)"
        params += (combined, description, raw_focus)
    cursor = conn.execute(
        f"UPDATE local_art SET {assignments} WHERE file_path=? AND ai_tagged_at IS NULL",
        (*params, path),
    )
    return cursor.rowcount > 0
