"""Per-frame playlist state stored in the frame DB (``art_library_<entry>.db``).

Tables: ``playlist`` (dense positions), ``frame_state`` (``cursor``, ``rule``,
``auto_shuffle``, ``seen_content_id``, ``seen_seconds``, ``generation``),
``frame_favorite`` and ``shown``. ``art_library`` gains a ``name`` column so
uploads can be matched to library names (see ``upload_name``).
Callers own the connection and commit; ``save_playlist`` uses a savepoint so
the rewrite is atomic whether or not a transaction is already open.
"""

from __future__ import annotations

import math
import os
import sqlite3
from collections.abc import Iterable
from datetime import datetime
from pathlib import Path

from .cache import CACHE_DIR
from .playlist import Playlist

_SAVEPOINT = "frame_playlist_save"

# Name of an upload that is not a library item (a URL, a local one-off). The
# "/" means it can never equal a library name: library names are file
# basenames, and the frame cache rejects any name containing "/".
ONEOFF_PREFIX = "oneoff/"


def name_roots(dirs: Iterable[str | os.PathLike[str] | None]) -> tuple[str, ...]:
    """Blocking: the directories whose files are library items, as given and resolved.

    Pass the frame cache directory and any library directories that uploads
    were made from before the frame cache existed.
    """
    roots: list[str] = []
    for directory in dirs:
        if not directory:
            continue
        for form in (os.path.normpath(str(directory)), str(Path(directory).resolve())):
            if form not in roots:
                roots.append(form)
    return tuple(roots)


def upload_name(content_id: str, source_file: str | None, roots: Iterable[str]) -> str | None:
    """The ``art_library.name`` for an upload.

    A file directly under one of ``roots`` (the frame cache, a legacy library
    directory) keeps its basename, the library name. Anything else (a URL, a
    local one-off) gets ``oneoff/<content_id>``, which matches no library item
    and stays trimmable. No source file (a manual upload) means no name.
    """
    if not source_file or not source_file.strip():
        return None
    if "://" not in source_file:
        parent = os.path.dirname(os.path.normpath(source_file))
        if parent in roots:
            return os.path.basename(source_file)
    return f"{ONEOFF_PREFIX}{content_id}"


def ensure_frame_schema(
    conn: sqlite3.Connection, roots: Iterable[str] | None = None
) -> None:
    """Create the frame tables and add ``art_library.name``. Idempotent.

    Rows without a name are named by ``upload_name`` with ``roots`` (default:
    the frame cache directory only).
    """
    roots = tuple(roots) if roots is not None else name_roots([CACHE_DIR])
    conn.execute(
        "CREATE TABLE IF NOT EXISTS playlist (position INT PRIMARY KEY, name TEXT UNIQUE)"
    )
    conn.execute("CREATE TABLE IF NOT EXISTS frame_state (key TEXT PRIMARY KEY, value TEXT)")
    conn.execute("CREATE TABLE IF NOT EXISTS frame_favorite (name TEXT PRIMARY KEY)")
    conn.execute("CREATE TABLE IF NOT EXISTS shown (name TEXT, shown_at TEXT)")

    columns = [row[1] for row in conn.execute("PRAGMA table_info(art_library)")]
    if not columns:
        return
    if "name" not in columns:
        conn.execute("ALTER TABLE art_library ADD COLUMN name TEXT")
    if "crop_fp" not in columns:
        # 2.0.4: which crop decision an upload was made with (crop.fingerprint).
        conn.execute("ALTER TABLE art_library ADD COLUMN crop_fp TEXT")
    missing = conn.execute(
        "SELECT content_id, source_file FROM art_library "
        "WHERE name IS NULL AND source_file IS NOT NULL AND source_file != ''"
    ).fetchall()
    conn.executemany(
        "UPDATE art_library SET name = ? WHERE content_id = ?",
        [
            (upload_name(content_id, source, roots), content_id)
            for content_id, source in missing
        ],
    )


def _state(conn: sqlite3.Connection, key: str) -> str | None:
    row = conn.execute("SELECT value FROM frame_state WHERE key = ?", (key,)).fetchone()
    return row[0] if row else None


def _set_state(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute(
        "INSERT OR REPLACE INTO frame_state (key, value) VALUES (?, ?)", (key, value)
    )


def load_playlist(conn: sqlite3.Connection) -> Playlist:
    """Read the playlist; a missing or out-of-range cursor resets to the start."""
    names = [row[0] for row in conn.execute("SELECT name FROM playlist ORDER BY position")]
    if not names:
        return Playlist([], -1)
    try:
        cursor = int(_state(conn, "cursor"))
    except (TypeError, ValueError):
        cursor = 0
    if not 0 <= cursor < len(names):
        cursor = 0
    return Playlist(names, cursor)


def save_playlist(conn: sqlite3.Connection, p: Playlist) -> None:
    """Rewrite the playlist densely (0..n-1) and its cursor in one transaction."""
    cursor = p.cursor if p.names else -1
    conn.execute(f"SAVEPOINT {_SAVEPOINT}")
    try:
        conn.execute("DELETE FROM playlist")
        conn.executemany(
            "INSERT INTO playlist (position, name) VALUES (?, ?)",
            list(enumerate(p.names)),
        )
        _set_state(conn, "cursor", str(cursor))
    except BaseException:
        conn.execute(f"ROLLBACK TO {_SAVEPOINT}")
        conn.execute(f"RELEASE {_SAVEPOINT}")
        raise
    conn.execute(f"RELEASE {_SAVEPOINT}")


# -- generation-checked writes (3.4.0) ------------------------------------------
# Each FrameRuntime start claims the next generation of its frame DB. Its
# writes commit only while that generation is still the DB's, checked inside
# the same BEGIN IMMEDIATE transaction as the writes, so a retired runtime's
# job that was already in the executor when its unload timed out cannot
# overwrite what its replacement stored.

GENERATION_KEY = "generation"


class StaleGeneration(Exception):
    """A newer runtime owns this frame DB; the write was not made."""


def _begin_immediate(conn: sqlite3.Connection) -> None:
    if conn.in_transaction:
        conn.commit()
    conn.execute("BEGIN IMMEDIATE")


def claim_generation(conn: sqlite3.Connection) -> int:
    """Take the next generation, atomically; return it. The caller commits."""
    _begin_immediate(conn)
    row = conn.execute("SELECT value FROM frame_state WHERE key = ?", (GENERATION_KEY,)).fetchone()
    current = int(row[0]) if row is not None else 0
    if row is not None and (current < 1 or str(current) != row[0]):
        raise ValueError("Invalid frame DB generation")
    _set_state(conn, GENERATION_KEY, str(current + 1))
    return current + 1


def begin_owned_write(conn: sqlite3.Connection, generation: int) -> None:
    """Open the write transaction; raise StaleGeneration (rolled back) when not ours."""
    _begin_immediate(conn)
    if _state(conn, GENERATION_KEY) != str(generation):
        conn.rollback()
        raise StaleGeneration(f"frame DB generation is not {generation}")


def guarded_write(conn: sqlite3.Connection, generation: int, func, *args):
    """``func(conn, *args)`` in one transaction, only while ``generation`` owns the DB."""
    begin_owned_write(conn, generation)
    return func(conn, *args)


# 3.5.0: commit_rule leaves the stored saved-rotation link alone.
KEEP_LINK = object()


def get_saved_id(conn: sqlite3.Connection) -> str:
    """The saved rotation this frame is linked to ('' when none)."""
    return _state(conn, "saved_id") or ""


def set_saved_id(conn: sqlite3.Connection, saved_id: str) -> None:
    """Store the saved-rotation link ('' clears it)."""
    _set_state(conn, "saved_id", saved_id)


def commit_rule(
    conn: sqlite3.Connection,
    generation: int,
    rule: str | None,
    playlist: Playlist,
    clear_pending: bool = False,
    saved_id=KEEP_LINK,
) -> None:
    """The rule (unless None), its saved-rotation link (unless KEEP_LINK), its
    playlist and the pending-rule clean-up, all or nothing."""
    begin_owned_write(conn, generation)
    if rule is not None:
        set_rule(conn, rule)
    if saved_id is not KEEP_LINK:
        set_saved_id(conn, saved_id)
    save_playlist(conn, playlist)
    if clear_pending:
        conn.execute("DELETE FROM frame_state WHERE key = ?", (STATE_PENDING_RULE,))


# migration.STATE_PENDING_RULE (migration imports this module).
STATE_PENDING_RULE = "pending_rule"


def get_rule(conn: sqlite3.Connection) -> str:
    """Return the frame's rotation rule ('' when unset)."""
    return _state(conn, "rule") or ""


def set_rule(conn: sqlite3.Connection, rule: str) -> None:
    """Store the frame's rotation rule."""
    _set_state(conn, "rule", rule)


def get_auto_shuffle(conn: sqlite3.Connection) -> bool:
    """Whether the playlist reshuffles each time it wraps (default off)."""
    return _state(conn, "auto_shuffle") == "1"


def set_auto_shuffle(conn: sqlite3.Connection, on: bool) -> None:
    """Store the frame's Auto Shuffle setting."""
    _set_state(conn, "auto_shuffle", "1" if on else "0")


def save_seen(conn: sqlite3.Connection, content_id: str | None, seconds: float) -> None:
    """Store the timed picture and its seen seconds (3.3.0)."""
    _set_state(conn, "seen_content_id", content_id or "")
    _set_state(conn, "seen_seconds", repr(float(seconds)))


def load_seen(conn: sqlite3.Connection) -> tuple[str | None, float]:
    """(timed picture or None, seen seconds); unset or unreadable values are (None, 0.0)."""
    content_id = _state(conn, "seen_content_id") or None
    try:
        seconds = float(_state(conn, "seen_seconds") or 0.0)
    except ValueError:
        seconds = 0.0
    if not math.isfinite(seconds) or seconds < 0:
        seconds = 0.0
    return content_id, seconds


def favorites(conn: sqlite3.Connection) -> set[str]:
    """Return this frame's favourite names."""
    return {row[0] for row in conn.execute("SELECT name FROM frame_favorite")}


def toggle_favorite(conn: sqlite3.Connection, name: str, favorite: bool | None = None) -> bool:
    """Set or toggle ``name``'s favourite flag and return the resulting state."""
    if favorite is not True:
        deleted = conn.execute("DELETE FROM frame_favorite WHERE name = ?", (name,)).rowcount
        if deleted or favorite is False:
            return False
    conn.execute(
        "INSERT INTO frame_favorite (name) VALUES (?) ON CONFLICT(name) DO NOTHING", (name,)
    )
    return True


def record_shown(conn: sqlite3.Connection, name: str, when: datetime) -> None:
    """Append a history row for ``name`` shown at ``when`` (ISO 8601)."""
    conn.execute(
        "INSERT INTO shown (name, shown_at) VALUES (?, ?)", (name, when.isoformat())
    )


def last_shown(conn: sqlite3.Connection) -> dict[str, str]:
    """name -> the latest ``shown_at`` on this frame (2.1.0: the card sorts by it)."""
    return {
        name: when
        for name, when in conn.execute(
            "SELECT name, MAX(shown_at) FROM shown WHERE name IS NOT NULL GROUP BY name"
        )
        if when
    }


def uploads(conn: sqlite3.Connection) -> list[tuple[str, str, str | None]]:
    """(name, content_id, crop_fp) of named uploads on the TV, oldest first."""
    return [
        (name, content_id, crop_fp)
        for name, content_id, crop_fp in conn.execute(
            "SELECT name, content_id, crop_fp FROM art_library "
            "WHERE on_tv = 1 AND name IS NOT NULL "
            "ORDER BY created_at, content_id"
        )
    ]


def stamp_crop_fp(conn: sqlite3.Connection, stamps: list[tuple[str, str]]) -> None:
    """Give pre-2.0.4 uploads (no fingerprint) one: [(crop_fp, content_id)].

    Only rows still without one are written, so it is idempotent.
    """
    conn.executemany(
        "UPDATE art_library SET crop_fp = ? WHERE content_id = ? AND crop_fp IS NULL",
        stamps,
    )


def uploaded_by_name(conn: sqlite3.Connection) -> dict[str, str]:
    """Map name -> content_id for the integration's uploads still on the TV.

    Only rows with a name (derived from ``source_file``) count; manual uploads
    have no source file and are never returned.
    """
    return {
        name: content_id
        for name, content_id in conn.execute(
            "SELECT name, content_id FROM art_library "
            "WHERE on_tv = 1 AND name IS NOT NULL "
            "ORDER BY created_at, content_id"
        )
    }
