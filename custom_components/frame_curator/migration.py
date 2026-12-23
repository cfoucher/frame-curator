"""Config entry migration (versions 2 and 3 to 4) and the one-time frame data move.

Version 3 had one kind of entry: a TV, carrying library settings too. Version 4
splits that into one library entry (role primary) and frame entries.

* ``async_migrate_entry`` marks every old entry as a frame. The first one
  also hands its library settings (folders, AI) over in a stash,
  ``data["pending_library"]``, unless a library entry or another stash exists.
  A config entry cannot be created reliably while entries are migrating.
* ``async_ensure_library`` runs at that frame's setup: it starts an import
  flow that creates the library entry from the stash, then clears the stash.
* ``async_migrate_frame_data`` runs once per migrated frame, before the frame
  loads its playlist: the rows tagged ``current rotation`` become the
  frame's playlist, the old rule helper becomes the frame's rule, favourites
  are copied, and only after the playlist has been read back is the marker
  tag stripped from ``local_art``.
"""

from __future__ import annotations

import logging
import sqlite3
from collections.abc import Iterable
from dataclasses import dataclass, field

from homeassistant.config_entries import SOURCE_IMPORT, ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import issue_registry as ir

from . import frame_store, roles
from .const import (
    CONF_AI_MODEL,
    CONF_AI_PROVIDER,
    CONF_ANTHROPIC_API_KEY,
    CONF_ANTHROPIC_MODEL,
    CONF_GEMINI_API_KEY,
    CONF_GEMINI_MODEL,
    CONF_INBOX_DIR,
    CONF_KIND,
    CONF_LIBRARY_DIR,
    CONF_MATTE_COLOR,
    CONF_MATTE_ENABLED,
    CONF_MATTE_STYLE,
    CONF_OPENAI_API_KEY,
    CONF_OPENAI_MODEL,
    CONF_RESIZE_MODE,
    DEFAULT_LIBRARY_DIR,
    DEFAULT_MATTE_COLOR,
    DEFAULT_MATTE_STYLE,
    DOMAIN,
    KIND_FRAME,
    MATTE_STYLE_NONE,
    RESIZE_MODE_CROP,
    RESIZE_MODE_SMART,
)
from .database import sqlite_connection
from .library_db import (
    LEGACY_PLAYLIST_MARKER,
    LegacyPlaylistMarker,
    combine_tags,
    ensure_library_schema,
    has_playlist_marker,
    tag_suppression_sql,
)
from .playlist import Playlist
from .rules import known_tags, normalize_tag, parse_rule, picture_id, rule_matches, validate_rule

_LOGGER = logging.getLogger(__name__)

# Frame entry data: the library settings waiting to become the library entry.
CONF_PENDING_LIBRARY = "pending_library"
# Frame entry data: this frame still has to move its v3 data (see below).
CONF_MIGRATE_FRAME_DATA = "migrate_frame_data"

# The Home Assistant helper that held the rule before the frame owned it.
LEGACY_RULE_ENTITY = "input_text.frame_art_rule"
# ``frame_state`` keys.
STATE_MIGRATED = "migrated_v4"  # everything, including the rule step
STATE_SELECTION_MIGRATED = "selection_migrated"  # playlist, strip, favourites
STATE_PENDING_RULE = frame_store.STATE_PENDING_RULE
STATE_RULE_COPY_ATTEMPTS = "rule_copy_attempts"
# Starts with the rule helper unavailable before the rule copy is given up.
MAX_RULE_COPY_ATTEMPTS = 5

ISSUE_RULE_DIFFERS = "rule_differs"
ISSUE_MIGRATION_INCOMPLETE = "migration_incomplete"

# Library settings that move from the first frame to the library entry.
LIBRARY_OPTION_KEYS = (
    CONF_LIBRARY_DIR,
    CONF_INBOX_DIR,
    CONF_AI_PROVIDER,
    CONF_AI_MODEL,
    CONF_GEMINI_API_KEY,
    CONF_GEMINI_MODEL,
    CONF_OPENAI_API_KEY,
    CONF_OPENAI_MODEL,
    CONF_ANTHROPIC_API_KEY,
    CONF_ANTHROPIC_MODEL,
)

# The v2 folder option that v3 turned into ``library_dir``.
LEGACY_SOURCE_DIR = "slideshow_source_dir"

# Options of features the playlist superseded; dropped from every frame.
REMOVED_OPTION_KEYS = (
    "slideshow_source_type",
    "slideshow_filter",
    LEGACY_SOURCE_DIR,
    "favorites_filter_enabled",
    "cleanup_max_items",
    "cleanup_max_age_days",
    "cleanup_preserve_current",
    "cleanup_dry_run",
    "cleanup_only_integration_managed",
)


# -- config entries -----------------------------------------------------------


async def async_migrate_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Migrate an entry to version 4.2. Idempotent; refuses newer versions."""
    if entry.version > 4:
        return False
    if entry.version < 3:
        _migrate_to_v3(hass, entry)
    if entry.version == 3:
        _migrate_to_v4(hass, entry)
    if entry.version == 4 and entry.minor_version < 2:
        _migrate_to_v4_2(hass, entry)
    return True


def _migrate_to_v4_2(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """2.0.4: frames on Image fit 'crop' (the old default) move to 'smart'.

    Only this once: a user who picks Crop again afterwards keeps it.
    """
    options = dict(entry.options or {})
    if entry.data.get(CONF_KIND) == KIND_FRAME and options.get(
        CONF_RESIZE_MODE, RESIZE_MODE_CROP
    ) == RESIZE_MODE_CROP:
        options[CONF_RESIZE_MODE] = RESIZE_MODE_SMART
    hass.config_entries.async_update_entry(entry, options=options, minor_version=2)
    _LOGGER.info("Migrated config entry %s to version 4.2", entry.entry_id)


def _migrate_to_v3(hass: HomeAssistant, entry: ConfigEntry) -> None:
    new_options = dict(entry.options or {})

    # Legacy matte on/off switch -> matte style + color.
    if CONF_MATTE_ENABLED in new_options and CONF_MATTE_STYLE not in new_options:
        if new_options.get(CONF_MATTE_ENABLED):
            new_options[CONF_MATTE_STYLE] = DEFAULT_MATTE_STYLE
            new_options[CONF_MATTE_COLOR] = DEFAULT_MATTE_COLOR
        else:
            new_options[CONF_MATTE_STYLE] = MATTE_STYLE_NONE
    new_options.pop(CONF_MATTE_ENABLED, None)

    # Legacy slideshow_source_dir -> library_dir (only if customised).
    legacy_dir = new_options.pop(LEGACY_SOURCE_DIR, None)
    if legacy_dir and legacy_dir != DEFAULT_LIBRARY_DIR and not new_options.get(CONF_LIBRARY_DIR):
        new_options[CONF_LIBRARY_DIR] = legacy_dir

    hass.config_entries.async_update_entry(entry, options=new_options, version=3)
    _LOGGER.info("Migrated config entry %s to version 3", entry.entry_id)


def _library_pending(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """True when a library entry exists or another frame already carries the stash."""
    if roles.library_entry(hass) is not None:
        return True
    return any(
        CONF_PENDING_LIBRARY in other.data
        for other in hass.config_entries.async_entries(DOMAIN)
        if other.entry_id != entry.entry_id
    )


def _migrate_to_v4(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Mark the entry a frame; the first one hands its library settings over."""
    options = dict(entry.options or {})
    data = {**entry.data, CONF_KIND: KIND_FRAME, CONF_MIGRATE_FRAME_DATA: True}
    for key in REMOVED_OPTION_KEYS:
        options.pop(key, None)
    if not _library_pending(hass, entry):
        data[CONF_PENDING_LIBRARY] = {
            key: options.pop(key) for key in LIBRARY_OPTION_KEYS if key in options
        }
    hass.config_entries.async_update_entry(entry, data=data, options=options, version=4)
    _LOGGER.info(
        "Migrated config entry %s to version 4 (frame%s)",
        entry.entry_id,
        ", library settings stashed" if CONF_PENDING_LIBRARY in data else "",
    )


async def async_ensure_library(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Create the library entry from ``entry``'s stash; clear the stash once done.

    A failed import keeps the stash, so the next setup tries again.
    """
    stash = entry.data.get(CONF_PENDING_LIBRARY)
    if stash is None:
        return
    if roles.library_entry(hass) is None:
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": SOURCE_IMPORT}, data=dict(stash)
        )
        created = result["type"] is FlowResultType.CREATE_ENTRY
        if not created and result.get("reason") != "already_configured":
            _LOGGER.error("Could not create the library entry from %s: %s", entry.title, result)
            return
        _LOGGER.info("Created the library entry from %s's settings", entry.title)
    data = {key: value for key, value in entry.data.items() if key != CONF_PENDING_LIBRARY}
    hass.config_entries.async_update_entry(entry, data=data)


# -- frame data ---------------------------------------------------------------


@dataclass(frozen=True)
class MigrationReport:
    """What the frame data migration did."""

    playlist: int
    rule_count: int | None
    stripped: int


@dataclass
class FrameDataResult:
    """Outcome of ``migrate_frame_data`` (blocking part)."""

    done: bool
    report: MigrationReport
    markers: list[str] = field(default_factory=list)
    read_back: list[str] = field(default_factory=list)
    rule: str = ""
    rule_differs: bool = False
    favourites: int = 0
    unmapped_favourites: int = 0
    already: bool = False
    # Everything but the rule copy ran; the next start retries (no flag set).
    rule_deferred: bool = False
    # The frame already had its own rule; the legacy rule was not copied.
    rule_superseded: bool = False
    # The helper stayed unavailable for MAX_RULE_COPY_ATTEMPTS starts.
    rule_gave_up: bool = False


def _without_marker(tags: str) -> str:
    """``tags`` without the marker; other tags keep their text and order."""
    kept = [part for part in tags.split(",") if normalize_tag(part) != LEGACY_PLAYLIST_MARKER]
    return ",".join(kept).strip()


def _state(conn: sqlite3.Connection, key: str) -> str | None:
    row = conn.execute("SELECT value FROM frame_state WHERE key = ?", (key,)).fetchone()
    return row[0] if row else None


def _set_state(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute("INSERT OR REPLACE INTO frame_state (key, value) VALUES (?, ?)", (key, value))


def pending_rule(conn: sqlite3.Connection) -> str:
    """The migrated rule waiting for "apply the rule now" ('' when none)."""
    return _state(conn, STATE_PENDING_RULE) or ""


def clear_pending_rule(conn: sqlite3.Connection) -> None:
    conn.execute("DELETE FROM frame_state WHERE key = ?", (STATE_PENDING_RULE,))


def _read_back(frame_db: str) -> list[str]:
    """The playlist names as stored, through a fresh connection."""
    with sqlite_connection(frame_db) as conn:
        return list(frame_store.load_playlist(conn).names)


@dataclass
class _LibrarySelection:
    """Rule inputs and legacy markers, in processing order."""

    rows: list[tuple[str, str | None, int]] = field(default_factory=list)
    markers: list[str] = field(default_factory=list)
    nameless: int = 0
    archived: list[str] = field(default_factory=list)


def _library_selection(library_db: str) -> _LibrarySelection:
    selection = _LibrarySelection()
    with sqlite_connection(library_db) as conn:
        columns = {row[1] for row in conn.execute("PRAGMA table_info(local_art)")}
        if not columns:
            return selection
        if "legacy_playlist_marker" not in columns:
            ensure_library_schema(conn)
        for name, tags, favourite, specified, ai, legacy_marker, suppressed in conn.execute(
            "SELECT name, tags, is_favorite, specified_tags, ai_tags, legacy_playlist_marker, "
            f"{tag_suppression_sql(conn)} "
            "FROM local_art ORDER BY processed_at, name"
        ):
            if name is None:
                selection.nameless += int(legacy_marker != LegacyPlaylistMarker.NONE)
                continue
            if legacy_marker != LegacyPlaylistMarker.NONE:
                selection.markers.append(name)
            if legacy_marker == LegacyPlaylistMarker.COPIED_TAG and has_playlist_marker(ai):
                tags = combine_tags(specified, _without_marker(ai), suppressed)
            selection.rows.append((name, tags, favourite))
        if conn.execute("SELECT 1 FROM sqlite_master WHERE name='legacy_rotation_archive'").fetchone():
            selection.archived = [
                name for (name,) in conn.execute("SELECT name FROM legacy_rotation_archive ORDER BY position")
            ]
    return selection


def _legacy_favourites(conn: sqlite3.Connection) -> tuple[set[str], int]:
    """Names of the frame's old content-ID favourites, and how many had no name."""
    columns = {row[1] for row in conn.execute("PRAGMA table_info(art_library)")}
    if "is_favorite" not in columns or "name" not in columns:
        return set(), 0
    names: set[str] = set()
    unmapped = 0
    for (name,) in conn.execute("SELECT name FROM art_library WHERE is_favorite = 1"):
        if name:
            names.add(name)
        else:
            unmapped += 1
    return names, unmapped


def _rule_selection(
    rule: str, rows: list[tuple[str, str | None, int]], favourites: set[str]
) -> list[str] | None:
    """Names the rule selects, or None when the rule is unusable."""
    parsed = parse_rule(rule, known_tags(tags or "" for _name, tags, _fav in rows))
    if validate_rule(parsed):
        return None
    return [
        name
        for name, tags, _fav in rows
        if rule_matches(parsed, known_tags([tags or ""]), name in favourites, picture_id(name))
    ]


def migrate_frame_data(
    frame_db: str,
    library_db: str,
    *,
    rule: str | None,
    current_content_id: str | None,
    name_dirs: Iterable[str | None] | None = None,
    complete: bool = True,
) -> FrameDataResult:
    """Blocking: move one frame's v3 selection, favourites and rule.

    Two steps, each recorded in ``frame_state`` once done:

    * Selection (``selection_migrated``): playlist from the marker rows,
      read back, marker stripped, favourites copied. Runs once; later runs
      never touch the playlist, the tags or the favourites again, so edits
      made between starts are kept. The marker is stripped only after the
      playlist was written and read back unchanged.
    * Rule (``migrated_v4``): the legacy rule is copied unless the frame
      already has a rule of its own. ``complete=False`` means the helper
      could not be read: the rule step is retried at the next start, at most
      ``MAX_RULE_COPY_ATTEMPTS`` times.
    """
    roots = frame_store.name_roots(name_dirs) if name_dirs is not None else None
    with sqlite_connection(frame_db) as conn:
        # Also fills ``art_library.name`` from ``source_file``.
        frame_store.ensure_frame_schema(conn, roots)
        if _state(conn, STATE_MIGRATED):
            existing = frame_store.load_playlist(conn)
            return FrameDataResult(
                done=True, already=True, report=MigrationReport(len(existing.names), None, 0)
            )
        selection_done = bool(_state(conn, STATE_SELECTION_MIGRATED))
        current = None
        if current_content_id:
            row = conn.execute(
                "SELECT name FROM art_library WHERE content_id = ?", (current_content_id,)
            ).fetchone()
            current = row[0] if row else None
        legacy_favourites, unmapped = _legacy_favourites(conn)

    library = _library_selection(library_db)
    if selection_done:
        selection = FrameDataResult(done=True, report=MigrationReport(len(_read_back(frame_db)), None, 0))
    else:
        selection = _migrate_selection(frame_db, library_db, library, current, legacy_favourites)
        if not selection.done:
            return selection
    selection.unmapped_favourites = unmapped
    return _migrate_rule(frame_db, library.rows, rule, complete, selection)


def _migrate_selection(
    frame_db: str,
    library_db: str,
    library: _LibrarySelection,
    current: str | None,
    legacy_favourites: set[str],
) -> FrameDataResult:
    """Playlist, marker strip and favourites; sets ``selection_migrated``."""
    markers = library.markers
    if not markers and library.archived and not _read_back(frame_db):
        markers = library.archived
    if library.nameless:
        _LOGGER.warning(
            "Frame migration: %d marked row(s) have no library name (duplicate file "
            "names); their selection stays pending and they are not in the playlist",
            library.nameless,
        )
    favourites = {name for name, _tags, fav in library.rows if fav} | legacy_favourites

    # 1-2. The playlist, from the marker rows; then read it back.
    if markers:
        cursor = markers.index(current) if current in markers else 0
        with sqlite_connection(frame_db) as conn:
            frame_store.save_playlist(conn, Playlist(list(markers), cursor))
        read_back = _read_back(frame_db)
        if read_back != markers:
            _LOGGER.error(
                "Frame migration: the playlist read back %d names instead of the %d "
                "marked rows; the legacy selection remains pending",
                len(read_back),
                len(markers),
            )
            return FrameDataResult(
                done=False,
                report=MigrationReport(len(read_back), None, 0),
                markers=markers,
                read_back=read_back,
            )
        playlist = markers
    else:
        # Nothing marked (or stripped by an earlier, interrupted run): keep
        # whatever playlist the frame already has.
        playlist = _read_back(frame_db)
        read_back = playlist
        if not playlist:
            _LOGGER.warning(
                "Frame migration: no library row is tagged %r and the frame has no "
                "playlist; the frame starts with an empty playlist until a rule is set",
                LEGACY_PLAYLIST_MARKER,
            )

    # 3. Consume pending membership only after reading back the playlist.
    stripped = 0
    marked = set(library.markers)
    if marked:
        with sqlite_connection(library_db) as conn:
            ensure_library_schema(conn)
            # Commit the archive together with the marker removal, so other
            # frames can still copy the original rotation after a restart.
            conn.execute(
                "CREATE TABLE IF NOT EXISTS legacy_rotation_archive (position INTEGER PRIMARY KEY, name TEXT NOT NULL)"
            )
            conn.executemany(
                "INSERT OR IGNORE INTO legacy_rotation_archive (position, name) VALUES (?, ?)",
                enumerate(library.markers),
            )
            for name, specified, ai, legacy_marker, suppressed in conn.execute(
                "SELECT name, specified_tags, ai_tags, legacy_playlist_marker, suppressed_tags FROM local_art "
                "WHERE legacy_playlist_marker <> 0 AND name IS NOT NULL"
            ).fetchall():
                if name not in marked:
                    continue
                if legacy_marker == LegacyPlaylistMarker.COPIED_TAG and has_playlist_marker(ai):
                    ai = _without_marker(ai)
                    stripped += conn.execute(
                        "UPDATE local_art SET tags = ?, ai_tags = ?, legacy_playlist_marker = 0 "
                        "WHERE name = ?",
                        (combine_tags(specified, ai, suppressed), ai, name),
                    ).rowcount
                else:
                    conn.execute("UPDATE local_art SET legacy_playlist_marker = 0 WHERE name = ?", (name,))

    # 4. Favourites; the selection flag goes in the same transaction.
    with sqlite_connection(frame_db) as conn:
        conn.executemany(
            "INSERT OR IGNORE INTO frame_favorite (name) VALUES (?)",
            [(name,) for name in sorted(favourites)],
        )
        _set_state(conn, STATE_SELECTION_MIGRATED, "1")

    return FrameDataResult(
        done=True,
        report=MigrationReport(len(playlist), None, stripped),
        markers=library.markers,
        read_back=read_back,
        favourites=len(favourites),
    )


def _migrate_rule(
    frame_db: str,
    rows: list[tuple[str, str | None, int]],
    rule: str | None,
    complete: bool,
    selection: FrameDataResult,
) -> FrameDataResult:
    """Copy the legacy rule unless the frame has its own; sets ``migrated_v4``.

    Stored as the frame's rule only when it selects exactly the playlist: a
    stored rule is re-applied on every library change, which would replace
    the migrated selection before the user decided. Otherwise it waits as
    ``pending_rule`` behind the ``rule_differs`` repair.
    """
    result = selection
    with sqlite_connection(frame_db) as conn:
        if frame_store.get_rule(conn):
            # A rule set since the selection step (or before) wins.
            conn.execute("DELETE FROM frame_state WHERE key = ?", (STATE_PENDING_RULE,))
            _set_state(conn, STATE_MIGRATED, "1")
            result.rule_superseded = True
            return result
        if not complete:
            attempts = int(_state(conn, STATE_RULE_COPY_ATTEMPTS) or 0) + 1
            _set_state(conn, STATE_RULE_COPY_ATTEMPTS, str(attempts))
            if attempts < MAX_RULE_COPY_ATTEMPTS:
                result.done = False
                result.rule_deferred = True
                return result
            _LOGGER.warning(
                "Frame migration: %s was still unavailable after %d starts; the legacy "
                "rule could not be copied. Set the frame's rule by hand.",
                LEGACY_RULE_ENTITY,
                attempts,
            )
            _set_state(conn, STATE_MIGRATED, "1")
            result.rule_gave_up = True
            return result
        playlist = list(frame_store.load_playlist(conn).names)
        frame_favourites = frame_store.favorites(conn)

    rule = (rule or "").strip()
    rule_count: int | None = None
    differs = False
    if rule:
        selected = _rule_selection(rule, rows, frame_favourites)
        rule_count = None if selected is None else len(selected)
        differs = selected is not None and set(selected) != set(playlist)
        if selected is None:
            _LOGGER.warning(
                "Frame migration: the rule %r from %s is not a usable rule; it is "
                "stored but cannot be applied until it is corrected",
                rule,
                LEGACY_RULE_ENTITY,
            )
    with sqlite_connection(frame_db) as conn:
        if rule and differs:
            _set_state(conn, STATE_PENDING_RULE, rule)
        elif rule:
            frame_store.set_rule(conn, rule)
        _set_state(conn, STATE_MIGRATED, "1")

    result.report = MigrationReport(len(playlist), rule_count, result.report.stripped)
    result.rule = rule
    result.rule_differs = differs
    return result


def _issue_id(kind: str, entry: ConfigEntry) -> str:
    return f"{kind}_{entry.entry_id}"


async def async_migrate_frame_data(
    hass: HomeAssistant,
    frame_entry: ConfigEntry,
    *,
    frame_db: str,
    library_db: str,
    current_content_id: str | None = None,
    name_dirs: Iterable[str | None] | None = None,
) -> MigrationReport | None:
    """Move a migrated frame's v3 data once; None when there is nothing to do.

    A SQLite or file failure leaves the marker tag in place, raises the
    ``migration_incomplete`` repair issue and is retried at the next start.
    An unavailable rule helper retries only the rule step, a bounded number
    of times (see ``migrate_frame_data``).
    """
    if not frame_entry.data.get(CONF_MIGRATE_FRAME_DATA):
        return None
    from .library_guard import async_run_library_job, curator_lock
    from .primary_writer import refuse_uncovered_write

    refuse_uncovered_write(hass, "Frame migration")
    state = hass.states.get(LEGACY_RULE_ENTITY)
    rule: str | None = None
    complete = True
    if state is None:
        _LOGGER.info(
            "Frame %s: %s does not exist; no rule to copy", frame_entry.title, LEGACY_RULE_ENTITY
        )
    elif state.state in ("unknown", "unavailable"):
        # Not loaded yet, or broken: copy the rule at the next start instead.
        _LOGGER.warning(
            "Frame %s: %s is %s; the rule is copied at the next start",
            frame_entry.title,
            LEGACY_RULE_ENTITY,
            state.state,
        )
        complete = False
    else:
        rule = state.state
    try:
        async with curator_lock(hass):
            refuse_uncovered_write(hass, "Frame migration")
            result = await async_run_library_job(
                hass, lambda: migrate_frame_data(
                    frame_db,
                    library_db,
                    rule=rule,
                    current_content_id=current_content_id,
                    name_dirs=list(name_dirs) if name_dirs is not None else None,
                    complete=complete,
                )
            )
    except (sqlite3.Error, OSError) as err:
        _LOGGER.exception("Frame %s: data migration failed", frame_entry.title)
        _incomplete_issue(hass, frame_entry, 0, 0, str(err))
        return None

    if result.rule_deferred:
        # The entry keeps its migrate flag; nothing else is pending.
        ir.async_delete_issue(hass, DOMAIN, _issue_id(ISSUE_MIGRATION_INCOMPLETE, frame_entry))
        _LOGGER.info("Frame %s: migrated v3 data except the rule: %s", frame_entry.title, result.report)
        return result.report
    if not result.done:
        _incomplete_issue(
            hass, frame_entry, len(result.markers), len(result.read_back), "read-back mismatch"
        )
        return result.report

    ir.async_delete_issue(hass, DOMAIN, _issue_id(ISSUE_MIGRATION_INCOMPLETE, frame_entry))
    if result.rule_superseded:
        _LOGGER.info(
            "Frame %s: the frame already has its own rule; %s was not copied",
            frame_entry.title,
            LEGACY_RULE_ENTITY,
        )
        ir.async_delete_issue(hass, DOMAIN, _issue_id(ISSUE_RULE_DIFFERS, frame_entry))
    if result.rule_differs:
        ir.async_create_issue(
            hass,
            DOMAIN,
            _issue_id(ISSUE_RULE_DIFFERS, frame_entry),
            is_fixable=True,
            is_persistent=True,
            severity=ir.IssueSeverity.WARNING,
            translation_key=ISSUE_RULE_DIFFERS,
            translation_placeholders={
                "frame": frame_entry.title,
                "rule": result.rule,
                "playlist_count": str(result.report.playlist),
                "rule_count": str(result.report.rule_count),
            },
            data={"entry_id": frame_entry.entry_id},
        )
    if result.unmapped_favourites:
        _LOGGER.info(
            "Frame %s: %d old favourite(s) had no library name and were not copied",
            frame_entry.title,
            result.unmapped_favourites,
        )
    data = {key: value for key, value in frame_entry.data.items() if key != CONF_MIGRATE_FRAME_DATA}
    hass.config_entries.async_update_entry(frame_entry, data=data)
    if not result.already:
        _LOGGER.info("Frame %s: migrated v3 data: %s", frame_entry.title, result.report)
    return result.report


def _incomplete_issue(
    hass: HomeAssistant, entry: ConfigEntry, expected: int, got: int, reason: str
) -> None:
    ir.async_create_issue(
        hass,
        DOMAIN,
        _issue_id(ISSUE_MIGRATION_INCOMPLETE, entry),
        is_fixable=False,
        severity=ir.IssueSeverity.ERROR,
        translation_key=ISSUE_MIGRATION_INCOMPLETE,
        translation_placeholders={
            "frame": entry.title,
            "expected": str(expected),
            "got": str(got),
            "reason": reason,
        },
    )
