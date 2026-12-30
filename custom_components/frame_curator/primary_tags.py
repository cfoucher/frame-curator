"""Photo tag edits against the authoritative Library."""

import sqlite3

from homeassistant.exceptions import ServiceValidationError

from . import library_db, roles
from .ai import normalize_analysis_tags
from .api import _local_art_path_for_media_id
from .file_access import is_local_media_identifier
from .inbox_coordination import require_local_fence
from .library_db import metadata_connection
from .library_guard import async_run_library_job, curator_lock
from .primary_metadata import _confirm_row, media_row_matches, read_media_row
from .primary_writer import WriterBlocked, refuse_uncovered_write


def _find_row(conn, name, content_id):
    conn.row_factory = sqlite3.Row
    if name is not None:
        return conn.execute("SELECT rowid, * FROM local_art WHERE name=?", (name,)).fetchone()
    if path := _local_art_path_for_media_id(conn, content_id):
        return conn.execute("SELECT rowid, * FROM local_art WHERE file_path=? AND name IS NOT NULL", (path,)).fetchone()
    return None


def _read(db_path, name, content_id):
    with metadata_connection(db_path) as conn:
        conn.execute("BEGIN")
        return _find_row(conn, name, content_id)


def _update(db_path, name, content_id, add, remove, expected=None):
    with metadata_connection(db_path, "rw") as conn:
        conn.execute("BEGIN IMMEDIATE")
        if expected is not None and not media_row_matches(conn, expected):
            return None, False
        row = _find_row(conn, name, content_id)
        if row is None:
            return None, False
        changed = library_db.update_specified_tags(conn, row, add, remove)
        return (_find_row(conn, row["name"], None) if changed else row), changed


async def async_update_tags(hass, runtime, *, name=None, content_id=None, add, remove):
    """Read or edit one tracked photo without a Frame or a replica write."""
    if (name is None) == (content_id is None):
        raise ServiceValidationError(translation_domain="frame_curator", translation_key="tag_photo_selector")
    if name is not None and (name in ("", ".", "..") or any(char in name for char in "/\\\0")):
        raise ServiceValidationError(translation_domain="frame_curator", translation_key="tag_photo_name")
    if content_id is not None and not is_local_media_identifier(content_id):
        raise ServiceValidationError(translation_domain="frame_curator", translation_key="tag_photo_id")
    try:
        add = normalize_analysis_tags(add)
        remove = normalize_analysis_tags(remove)
    except ValueError as err:
        raise ServiceValidationError(translation_domain="frame_curator", translation_key="tag_photo_tags") from err

    primary = runtime.primary
    writer = getattr(primary, "writer", None)
    db_path = primary.db_path

    def require_current():
        if roles.library_runtime(hass) is not runtime or runtime.primary is not primary or runtime.retiring or hass.is_stopping:
            raise WriterBlocked("The library primary changed before the tag edit")

    require_current()
    changed = False
    if writer is None:
        refuse_uncovered_write(hass, "Edit photo tags without active admission")
        async with curator_lock(hass):
            refuse_uncovered_write(hass, "Edit photo tags without active admission")
            require_local_fence(hass)
            require_current()
            if add or remove:
                row, changed = await async_run_library_job(hass, _update, db_path, name, content_id, add, remove)
            else:
                row = await async_run_library_job(hass, _read, db_path, name, content_id)
    else:
        # As with other metadata producers, prepare from a read-only
        # snapshot and resolve the current row again inside admission.
        writer._require_current()
        row = await async_run_library_job(hass, _read, db_path, name, content_id)
        writer._require_current()
        if row is not None and library_db.specified_tag_changes(row, add, remove) is not None:
            media = await async_run_library_job(hass, read_media_row, primary, row["name"])
            if media is None or media.row != row:
                raise WriterBlocked("The registered image changed before the tag edit")

            async def work(scope):
                nonlocal row, changed
                row, changed = await scope.async_run_job(_update, db_path, name, content_id, add, remove, media)

            async def verify(scope):
                return not changed or await scope.async_run_job(_confirm_row, db_path, media, row)

            await writer.async_commit(work, verify)
            if row is None:
                raise WriterBlocked("The registered image changed before the tag edit")

    if row is None:
        raise ServiceValidationError(
            f"Unknown library image: {name or content_id}",
            translation_domain="frame_curator", translation_key="tag_photo_unknown",
            translation_placeholders={"photo": name or content_id},
        )
    if changed:
        if exporter := getattr(primary, "exporter", None):
            exporter.async_request()
        runtime.sync.request_run()
    return {
        "name": row["name"],
        **{key: row[key].split(",") if row[key] else [] for key in ("tags", "specified_tags", "ai_tags")},
    }
