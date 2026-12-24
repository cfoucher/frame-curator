"""Previews and content hashes kept by the library primary.

Each library image gets two AVIF previews, ``420/<name>.avif`` and
``960/<name>.avif`` under the thumbs directory (the long edge in pixels), and
its sha256 in ``local_art.sha256`` so clients can verify their downloads. New
imports are indexed as they arrive, and the share view makes a missing preview
on request. A background pass (``async_backfill``) fills missing hashes. It
keeps no progress file: the database is its state, so a restart simply resumes
with what is still missing. An enrolled primary keeps one 420 px JPEG instead
(``thumbnail_storage``), and its pass makes the missing ones.
"""

from __future__ import annotations

import asyncio
import hashlib
import io
import logging
import os
import sqlite3
import threading
from contextlib import ExitStack, closing, nullcontext, suppress
from pathlib import Path
from typing import Any

from homeassistant.core import HomeAssistant

from .async_settlement import async_settle
from .cache import _NamedLock
from .const import DOMAIN
from .file_access import library_unreadable_reason, open_regular_local_file, same_file_version
from .image_access import UnsafeImageError, open_image
from .inbox_coordination import CoordinationBlocked
from .library_db import library_schema
from .library_guard import async_run_library_job, curator_lock
from .primary_metadata import async_commit_row, media_row_matches, metadata_connection, open_media_file, read_media_row
from .primary_writer import WriterBlocked, enrolled_writes_required
from .roles import LIBRARY_RUNTIME_KEY
from .thumbnail_storage import (
    directory_key,
    publish_thumbnail,
    read_thumbnail,
    thumbnail_directory,
)

_LOGGER = logging.getLogger(__name__)

# Preview sizes, largest first: the small one is scaled from the large one.
PREVIEW_EDGES = (960, 420)
PREVIEW_QUALITY = 66
PREVIEW_SPEED = 8
PREVIEW_CONTENT_TYPE = "image/avif"

THUMB_EDGE = 420
THUMB_QUALITY = 80
# Part of the enrolled thumbnail's ETag. Bump it whenever the edge or quality
# change so clients drop thumbnails rendered with the old settings.
THUMB_VERSION = 1

BACKFILL_CONCURRENCY = 2
# Process-wide cap on concurrent full-image decodes (view + backfill).
RENDER_CONCURRENCY = 2
_RENDER_SLOTS = threading.BoundedSemaphore(RENDER_CONCURRENCY)
# One render per photo at a time: both sizes come from the same decode, and a
# render of an earlier photo must not finish after the import that replaced it.
_RENDER_LOCKS: dict[tuple[str, str], list] = {}
# The backfill gives up after this many OSErrors in a row (mount gone).
MAX_CONSECUTIVE_OS_ERRORS = 10
_PROGRESS_EVERY = 100
_CHUNK = 1024 * 1024


def render_lock(thumbs_dir: str, name: str) -> _NamedLock:
    return _NamedLock(_RENDER_LOCKS, (thumbs_dir, name))


def thumb_etag(sha256: str) -> str:
    """The enrolled thumbnail's ETag value (unquoted); distinct from the image's."""
    return f"{sha256}-t{THUMB_VERSION}"


def file_sha256(path: Path) -> str:
    """Blocking: the file's sha256, read in 1 MiB chunks."""
    with open(path, "rb") as handle:
        return _file_sha256(handle)


def _file_sha256(handle):
    digest = hashlib.sha256()
    while chunk := handle.read(_CHUNK):
        digest.update(chunk)
    return digest.hexdigest()


def _render_jpeg(src, dest, edge, quality):
    from PIL import Image, ImageOps

    with _RENDER_SLOTS, open_image(src, render_size=(edge, edge)) as opened:
        image = ImageOps.exif_transpose(opened).convert("RGB")
        image.thumbnail((edge, edge), Image.LANCZOS)
        if isinstance(dest, Path):
            dest.parent.mkdir(parents=True, exist_ok=True)
        image.save(dest, "JPEG", quality=quality, optimize=True)


def preview_edge(width: str | None) -> int:
    """The preview size that answers a request's ``width`` parameter."""
    return 960 if width == "960" else 420


def preview_path(thumbs_dir: str | Path, name: str, edge: int) -> Path:
    return Path(thumbs_dir) / str(edge) / f"{name}.avif"


def previews_allowed(
    thumbs_dir: str | Path, library_dir: str | Path, inbox_dir: str | Path | None, folders=PREVIEW_EDGES,
) -> bool:
    """Blocking: False when a size folder is the library or the Inbox itself.

    There ``a.jpg``'s preview would have the path of another original named
    ``a.jpg.avif``.
    """
    for folder in folders:
        for originals in filter(None, (library_dir, inbox_dir)):
            try:
                if (Path(thumbs_dir) / str(folder)).samefile(originals):
                    return False
            except FileNotFoundError:
                continue
            except OSError:
                return False
    return True


def render_previews(src: Path, thumbs_dir: Path, name: str) -> bool:
    """Blocking: write both previews of ``src`` from one decode; False on failure.

    A file appears under its final name only when complete. The caller checks
    the folders (``previews_allowed``).
    """
    from PIL import Image, ImageOps

    # Per thread: two views may render at once. Without the photo's name, which
    # can already be as long as the filesystem allows.
    part = f".{os.getpid()}.{threading.get_ident()}.part"
    tmp = None
    try:
        # Decodes are memory- and CPU-heavy and run in HA's shared executor:
        # the share view and the imports together hold at most two slots.
        with _RENDER_SLOTS, open_image(src, render_size=(PREVIEW_EDGES[0], PREVIEW_EDGES[0])) as opened:
            image = ImageOps.exif_transpose(opened).convert("RGB")
            for edge in PREVIEW_EDGES:
                image.thumbnail((edge, edge), Image.LANCZOS)
                dest = preview_path(thumbs_dir, name, edge)
                dest.parent.mkdir(parents=True, exist_ok=True)
                tmp = dest.with_name(part)
                # Pillow copies the source's color profile into AVIF unless told
                # not to; some are far larger than the preview.
                image.save(
                    tmp, "AVIF", quality=PREVIEW_QUALITY, speed=PREVIEW_SPEED, max_threads=1, icc_profile=None,
                )
                os.replace(tmp, dest)
        return True
    except Exception as err:  # noqa: BLE001 - a bad image must never raise
        level = logging.WARNING if isinstance(err, UnsafeImageError) else logging.DEBUG
        _LOGGER.log(level, "Preview: cannot render %s: %s", Path(src).name, err)
        if tmp is not None:
            with suppress(OSError):
                tmp.unlink()
        return False


def preview_as_jpeg(data: bytes) -> bytes:
    """Blocking: a preview for a browser that does not accept AVIF."""
    from PIL import Image

    with Image.open(io.BytesIO(data)) as image, io.BytesIO() as out:
        image.convert("RGB").save(out, "JPEG", quality=THUMB_QUALITY, optimize=True)
        return out.getvalue()


def ensure_thumb(library_dir: Path, thumbs_dir: Path, name: str, inbox_dir: str | Path | None = None) -> bool:
    """Blocking: True when both previews of ``name`` exist, rendered if missing.

    False when the name is not a plain file name, the source image is missing
    or unreadable, or a size folder holds originals.
    """
    if not name or name != os.path.basename(name) or name in (".", ".."):
        return False
    if not previews_allowed(thumbs_dir, library_dir, inbox_dir):
        return False
    if all(preview_path(thumbs_dir, name, edge).is_file() for edge in PREVIEW_EDGES):
        return True
    src = Path(library_dir) / name
    if not src.is_file():
        _LOGGER.debug("Preview: source missing for %s", name)
        return False
    return render_previews(src, thumbs_dir, name)


def store_sha256(
    db_path: str, name: str, sha256: str, file_path: str | None = None
) -> None:
    """Blocking: record ``sha256`` on the row named ``name``.

    With ``file_path`` the row must also have that path, so a fresh import
    whose name was taken by another row never writes onto that other row.
    Rows whose hash is already this value are left alone, so the revision
    trigger fires only on a real change.
    """
    sql = "WHERE name = ? AND sha256 IS NOT ?"
    params: tuple = (sha256, name, sha256)
    if file_path is not None:
        sql += " AND file_path = ?"
        params += (file_path,)
    with closing(sqlite3.connect(db_path)) as conn, conn:
        schema = '"' + library_schema(conn).replace('"', '""') + '"'
        conn.execute(f"UPDATE {schema}.local_art SET sha256 = ? {sql}", params)


def index_file(db_path: str, library_dir: str, thumbs_dir: str, name: str,
               known_sha256: str | None = None, file_path: str | None = None,
               inbox_dir: str | None = None) -> str:
    """Blocking: hash (unless known) one library image and make its previews.

    With ``file_path`` the image was just imported: previews left by an earlier
    photo of that name are removed and made again, before the new hash tells
    clients about it. One that cannot be removed stays, with a warning.
    Raises OSError/sqlite3.Error when the image cannot be read or the hash
    cannot be stored; a preview that cannot be rendered is only logged.
    """
    if not name or name != os.path.basename(name) or name in (".", ".."):
        raise ValueError(f"not a plain file name: {name!r}")
    if file_path is not None and previews_allowed(thumbs_dir, library_dir, inbox_dir):
        try:
            for edge in PREVIEW_EDGES:
                preview_path(thumbs_dir, name, edge).unlink(missing_ok=True)
        except OSError as err:
            _LOGGER.warning("Preview: cannot remove the previous one of %s: %s", name, err)
        else:
            render_previews(Path(library_dir) / name, Path(thumbs_dir), name)
    sha256 = known_sha256
    if sha256 is None:
        sha256 = file_sha256(Path(library_dir) / name)
        store_sha256(db_path, name, sha256, file_path)
    if file_path is None:
        ensure_thumb(Path(library_dir), Path(thumbs_dir), name, inbox_dir)
    return sha256


def _primary_state(hass: HomeAssistant) -> Any | None:
    runtime = hass.data.get(DOMAIN, {}).get(LIBRARY_RUNTIME_KEY)
    primary = getattr(runtime, "primary", None)
    if primary is None:
        return None
    paths = (
        getattr(primary, "db_path", None),
        getattr(primary, "thumbs_dir", None),
    )
    if not all(isinstance(path, str) for path in paths):
        return None
    return primary


def _prepare_hash(media, source=None):
    with (nullcontext(source) if source is not None else open_media_file(media.path, media.mount_id)) as file:
        if not same_file_version(media.version, os.fstat(file.fileno())):
            return None
        digest = _file_sha256(file)
        if not same_file_version(media.version, os.fstat(file.fileno())):
            return None
    return digest if media.matches_file() else None


def verified_media_digest(media, source=None):
    """Prove the row's stored digest describes this exact source version."""
    expected = media.row["sha256"]
    if expected:
        try:
            if _prepare_hash(media, source) == expected:
                return expected
        except (OSError, ValueError, CoordinationBlocked):
            pass
    return None


def _store_enrolled_digest(conn, media, digest):
    return conn.execute(
        "UPDATE local_art SET sha256 = ? WHERE name = ? AND sha256 IS NULL",
        (digest, media.name),
    ).rowcount == 1


async def async_enrolled_digest(hass, primary, media, *, defer_if_busy=False):
    """Persist a missing digest for the same registered row and file version."""
    guard = curator_lock(hass)
    if media.row["sha256"] is not None or (defer_if_busy and not guard.available()):
        return None
    digest = await async_run_library_job(hass, _prepare_hash, media)
    # The availability check and async_commit's first lock acquisition do
    # not suspend. Skip optional work rather than queue behind a writer.
    if digest is not None and (not defer_if_busy or guard.available()):
        if await async_commit_row(primary, media, _store_enrolled_digest, digest):
            return digest
    return None


def _thumb_name(primary, media):
    # Use a private namespace distinct from legacy name-only cache entries.
    identity = (primary.writer.storage.enrollment, media.epoch, str(media.path), media.file_key)
    key = hashlib.sha256(repr(identity).encode("utf-8", errors="surrogateescape")).hexdigest()
    return f"fc-t{THUMB_VERSION}-{key}.jpg"


def _cached_thumb(primary, name):
    with thumbnail_directory(primary) as fd:
        try:
            data = read_thumbnail(fd, name)
        except FileNotFoundError:
            data = None
        return directory_key(fd), data


def read_enrolled_thumbnail(primary, media):
    return _cached_thumb(primary, _thumb_name(primary, media))[1]


def _prepare_thumb(media):
    with open_regular_local_file(media.path) as file, io.BytesIO() as thumb:
        if not same_file_version(media.version, os.fstat(file.fileno())):
            return None
        try:
            _render_jpeg(file, thumb, THUMB_EDGE, THUMB_QUALITY)
        except UnsafeImageError as err:
            _LOGGER.warning("Thumbnail: cannot render %s: %s", media.path.name, err)
            return None
        return thumb.getvalue() if media.matches_file() else None


def _store_thumb(primary, media, name, key, data):
    # No writes on unsafe, replaced or newly aliased storage.
    with metadata_connection(primary.db_path) as conn:
        conn.execute("BEGIN")
        if not media_row_matches(conn, media):
            return None
    with ExitStack() as stack:
        try:
            fd = stack.enter_context(thumbnail_directory(primary))
            if directory_key(fd) != key:
                return None
        except (OSError, ValueError, WriterBlocked):
            return None
        try:
            return read_thumbnail(fd, name)
        except FileNotFoundError:
            pass
        except (OSError, ValueError):
            return None
        publish_thumbnail(fd, name, data)
    return data


def _confirm_thumb(primary, media, name, key, data):
    with metadata_connection(primary.db_path) as conn:
        conn.execute("BEGIN")
        if not media_row_matches(conn, media):
            return False
    return _cached_thumb(primary, name) == (key, data)


async def async_enrolled_thumbnail(hass, primary, media, *, defer_if_busy=False):
    """Read a version-keyed thumbnail or publish an off-gate render."""
    name = _thumb_name(primary, media)
    key, data = await async_run_library_job(hass, _cached_thumb, primary, name)
    if data is not None:
        return data
    data = await async_run_library_job(hass, _prepare_thumb, media)
    if data is None:
        return None
    stored = None

    async def work(scope):
        nonlocal stored
        stored = await scope.async_run_job(_store_thumb, primary, media, name, key, data)

    async def verify(scope):
        return stored is None or await scope.async_run_job(_confirm_thumb, primary, media, name, key, stored)

    if defer_if_busy and not curator_lock(hass).available():
        return None
    await primary.writer.async_commit(work, verify)
    return stored


async def _index_enrolled(hass, primary, name, exact_path=None):
    media = await async_run_library_job(hass, read_media_row, primary, name)
    if media is None or (exact_path is not None and str(media.path) != exact_path):
        return
    if media.row["sha256"] is None:
        digest = await async_enrolled_digest(hass, primary, media)
        if digest is None:
            return
        fresh = await async_run_library_job(hass, read_media_row, primary, name)
        if (fresh is None or fresh.epoch != media.epoch or fresh.file_key != media.file_key
                or fresh.row["rowid"] != media.row["rowid"] or fresh.row["sha256"] != digest):
            return
        media = fresh
    await async_enrolled_thumbnail(hass, primary, media)


async def async_index_new_file(hass: HomeAssistant, file_path: str) -> None:
    """Hash and thumbnail a file just added to the library (primary only).

    Never raises: anything missed here is picked up by the image view or the
    next backfill.
    """
    primary = _primary_state(hass)
    if primary is None:
        return
    path = Path(file_path)
    try:
        if enrolled_writes_required(hass):
            if getattr(primary, "writer", None) is not None:
                await _index_enrolled(hass, primary, path.name, file_path)
            return
        async with render_lock(primary.thumbs_dir, path.name):
            await async_run_library_job(
                hass, index_file,
                primary.db_path,
                str(path.parent),
                primary.thumbs_dir,
                path.name,
                None,
                file_path,
                getattr(primary, "inbox_dir", None),
            )
    except Exception as err:  # noqa: BLE001
        _LOGGER.warning("Thumbnail: cannot index %s: %s", path.name, err)


def _pending_rows(db_path: str) -> list[tuple[str, None]]:
    """Blocking: (name, None) of rows lacking a hash."""
    with closing(sqlite3.connect(db_path)) as conn:
        schema = '"' + library_schema(conn).replace('"', '""') + '"'
        return conn.execute(
            f"SELECT name, sha256 FROM {schema}.local_art "
            "WHERE name IS NOT NULL AND sha256 IS NULL ORDER BY name"
        ).fetchall()


def _enrolled_names(db_path):
    with metadata_connection(db_path) as conn:
        return [(row[0], None) for row in conn.execute(
            "SELECT name FROM local_art WHERE name IS NOT NULL ORDER BY name"
        )]


async def async_backfill(hass: HomeAssistant, primary: Any) -> None:
    """One pass over rows without a hash (enrolled: also without a thumbnail).

    Nothing is attempted when the library folder cannot be read, so a mount
    outage at startup costs one warning. At most
    ``BACKFILL_CONCURRENCY`` executor jobs run at once. A failing row is
    logged and skipped, but ``MAX_CONSECUTIVE_OS_ERRORS`` OSErrors in a row
    end the pass. Cancelling stops the pass when the running jobs end.
    """
    enrolled = enrolled_writes_required(hass)
    if enrolled and getattr(primary, "writer", None) is None:
        return
    if enrolled:
        unreadable = await async_run_library_job(hass, library_unreadable_reason, hass, primary.library_dir)
    else:
        unreadable = await hass.async_add_executor_job(library_unreadable_reason, hass, primary.library_dir)
    if unreadable is not None:
        _LOGGER.warning(
            "Thumbnail backfill: skipped; library folder %s is unusable: %s",
            primary.library_dir,
            unreadable,
        )
        return
    try:
        if enrolled:
            pending = await async_run_library_job(hass, _enrolled_names, primary.db_path)
        else:
            pending = await hass.async_add_executor_job(_pending_rows, primary.db_path)
    except (OSError, sqlite3.Error) as err:
        _LOGGER.warning("Thumbnail backfill: skipped; cannot read the library: %s", err)
        return
    total = len(pending)
    if not total:
        return
    _LOGGER.info("Thumbnail backfill: %d images need a hash", total)

    semaphore = asyncio.Semaphore(BACKFILL_CONCURRENCY)
    done = 0
    failed = 0
    consecutive_os_errors = 0
    stopped = False

    async def _one(name: str, sha256: str | None) -> None:
        nonlocal done, failed, consecutive_os_errors, stopped
        try:
            if enrolled:
                await _index_enrolled(hass, primary, name)
            else:
                async with render_lock(primary.thumbs_dir, name):
                    await async_run_library_job(
                        hass, index_file, primary.db_path, primary.library_dir, primary.thumbs_dir, name, sha256,
                        None, getattr(primary, "inbox_dir", None),
                    )
        except (CoordinationBlocked, WriterBlocked):
            # Optional writes resume on a later request or backfill.
            failed += 1
        except FileNotFoundError:
            failed += 1
            consecutive_os_errors = 0
            _LOGGER.debug("Thumbnail backfill: %s no longer exists", name)
        except OSError as err:
            failed += 1
            consecutive_os_errors += 1
            _LOGGER.warning("Thumbnail backfill: %s failed: %s", name, err)
            if consecutive_os_errors >= MAX_CONSECUTIVE_OS_ERRORS and not stopped:
                stopped = True
                _LOGGER.warning(
                    "Thumbnail backfill: stopping after %d file errors in a row; "
                    "the library mount may be gone. It resumes on the next start",
                    consecutive_os_errors,
                )
        except Exception as err:  # noqa: BLE001 - one bad row must not stop the pass
            failed += 1
            _LOGGER.warning("Thumbnail backfill: %s failed: %s", name, err)
        else:
            consecutive_os_errors = 0
        finally:
            semaphore.release()
        done += 1
        if done % _PROGRESS_EVERY == 0:
            _LOGGER.info("Thumbnail backfill: %d/%d done", done, total)

    tasks: set[asyncio.Task] = set()
    try:
        for name, sha256 in pending:
            await semaphore.acquire()
            if stopped:
                semaphore.release()
                break
            task = asyncio.create_task(_one(name, sha256))
            tasks.add(task)
            task.add_done_callback(tasks.discard)
        if tasks:
            await asyncio.gather(*tasks)
    except asyncio.CancelledError:
        pending_tasks = tuple(tasks)
        for task in pending_tasks:
            task.cancel()
        if enrolled and pending_tasks:
            await async_settle(asyncio.gather(*pending_tasks, return_exceptions=True))
        raise
    if stopped:
        return
    _LOGGER.info(
        "Thumbnail backfill: finished, %d done, %d failed", total - failed, failed
    )
