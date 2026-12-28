"""Keep this box's replica and frame cache in step with the library source.

``LibrarySync`` runs on every box. The source is the primary's share API:
over the internet on a client, over loopback on the primary. One run:

1. fetch the changes since the replica's (epoch, revision) and apply them;
2. publish additions and tell every frame when the replica changed;
3. compute the needed set from every frame's cache window;
4. download missing files that fit the cache budget, in priority order;
5. evict cached images outside the budgeted window.

Failure rules:

* Any error in step 1 (``SourceError`` for 401, 5xx, timeout; a malformed
  change set) ends the run there: the replica, the frames and the cache are
  untouched and ``last_error`` is set.
* An error fetching one file in step 4 is recorded in ``last_error``. A
  per-file error (404, size/sha256 mismatch, local write error) lets the
  other files be fetched; a source failure (transport error, 401/403, 5xx)
  ends the downloads for this run. Eviction still runs. Needed files that
  do not fit the budget count as pending.
* With no frames at all the needed set is unknowable (frames not set up
  yet), so nothing is evicted.

Lifecycle: ``async_stop`` (on unload) cancels the timer and every running or
queued run and waits for them; afterwards no run starts.

``RevisionWatcher`` runs on the primary: it notices tag changes made by any
writer (including tools outside Home Assistant) by polling ``max_revision``.
"""

from __future__ import annotations

import asyncio
import logging
import os
import sqlite3
from collections.abc import Callable
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Protocol
from urllib.parse import quote

import aiohttp
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.util import dt as dt_util

from .async_settlement import async_settle
from .cache import FrameCache
from .const import DOMAIN
from .database import sqlite_connection
from .library_db import max_revision
from .playlist import Playlist
from .replica import (
    ApplyResult,
    apply_changes,
    ensure_replica_schema,
    replica_state,
)
from .share_client import DownloadTooLarge, ShareClient, SourceError
from .windows import WindowConfig, needed_set

_LOGGER = logging.getLogger(__name__)

SIGNAL_SYNC_STATUS = f"{DOMAIN}_sync_status"
DEFAULT_SYNC_INTERVAL = timedelta(minutes=15)
DEFAULT_WATCH_INTERVAL = timedelta(seconds=60)
_PART_SUFFIX = ".part"


@dataclass
class SyncStatus:
    """Outcome of the last sync run, for the status sensor."""

    last_run: datetime | None
    items: int
    cached_bytes: int
    pending: int
    last_error: str | None
    # None | "key_refused" | "source" | "file" | "cache" | "internal"
    error_code: str | None = None
    source_min_client: str | None = None  # lowest client version the source supports
    unreachable: bool = False  # the library request did not reach the primary


class FrameSyncView(Protocol):
    """What the sync needs from one frame."""

    def playlist(self) -> Playlist: ...

    def windows(self) -> WindowConfig: ...

    async def on_library_changed(self, result: ApplyResult) -> str | None: ...


# -- blocking helpers (executor) --------------------------------------------


def _read_state(path: str) -> tuple[str | None, int | None]:
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with sqlite_connection(path) as conn:
        ensure_replica_schema(conn)
        return replica_state(conn)


def _apply(
    path: str, change: dict, cache: FrameCache, retry: set[str],
) -> tuple[ApplyResult, set[str]]:
    with sqlite_connection(path, timeout=30) as conn:
        # Wait for the write lock before reading, not during a lock upgrade.
        conn.execute("BEGIN IMMEDIATE")
        # Do not publish the change before cache files have been checked.
        ensure_replica_schema(conn)
        result = apply_changes(conn, change)
        names = retry.union(result.added, result.updated)
        return result, _invalidate_cached_files(conn, cache, names)


def _invalidate_cached_files(conn: sqlite3.Connection, cache: FrameCache, names: set[str]) -> set[str]:
    files = _file_info(conn, list(names))
    return cache.invalidate_changed({name: (size, digest) for name, (size, digest, _) in files.items()})


def _retry_invalidations(path: str, cache: FrameCache, retry: set[str]) -> set[str]:
    with sqlite_connection(path) as conn:
        return _invalidate_cached_files(conn, cache, retry)


def _file_info(conn: sqlite3.Connection, names: list[str]) -> dict[str, tuple[int | None, str | None, int | None]]:
    info: dict[str, tuple[int | None, str | None, int | None]] = {}
    # Chunk to stay under SQLite's host-parameter limit.
    for start in range(0, len(names), 500):
        chunk = names[start : start + 500]
        marks = ", ".join("?" for _ in chunk)
        for name, size, sha256, revision in conn.execute(
            f"SELECT name, file_size, sha256, revision FROM replica WHERE name IN ({marks})",
            chunk,
        ):
            info[name] = (size, sha256, revision)
    return info


def _download_inputs(path: str, cache: FrameCache, needed: list[str]):
    cached = cache.sizes(needed)
    missing = [name for name in needed if name not in cached]
    if not missing:
        return cached, {}
    with sqlite_connection(path) as conn:
        return cached, _file_info(conn, missing)


def _item_count(path: str) -> int:
    with sqlite_connection(path) as conn:
        ensure_replica_schema(conn)
        return conn.execute("SELECT COUNT(*) FROM replica").fetchone()[0]


def _cached_bytes(cache: FrameCache) -> int:
    total = 0
    try:
        with os.scandir(cache.root) as entries:
            for entry in entries:
                if entry.name.endswith(_PART_SUFFIX):
                    continue
                if entry.is_file(follow_symlinks=False):
                    total += entry.stat(follow_symlinks=False).st_size
    except FileNotFoundError:
        return 0
    return total


def _source_down(err: SourceError) -> bool:
    """True when the source itself failed, so further downloads are pointless.

    Stops on a transport failure, 401/403 (key refused) and 5xx. A 404 or
    another 4xx is about one file. ``FrameCache`` also raises ``SourceError``
    with no status for a size/sha256 mismatch or an oversized body; those
    are about one file too. ``ShareClient`` raises its transport failures
    ``from`` the aiohttp/timeout error, so a status-less error counts as a
    transport failure only when it has a cause and is not file-specific.
    """
    if err.status is None:
        return not err.file_specific and err.__cause__ is not None
    return err.status in (401, 403) or err.status >= 500


_NOT_REACHED = frozenset({502, 504, 521, 522, 523, 524, 525, 526, 530})


def _unreachable(err: Exception) -> bool:
    """True when no library reply arrived, or a gateway answered instead."""
    if not isinstance(err, SourceError):
        return False
    if err.status is not None:
        return err.status in _NOT_REACHED
    return isinstance(err.__cause__, (aiohttp.ClientConnectionError, TimeoutError))


def _missing(cache: FrameCache, names: list[str]) -> list[str]:
    missing = []
    for name in names:
        try:
            present = cache.has(name)
        except ValueError:
            present = False
        if not present:
            missing.append(name)
    return missing


# -- the sync ----------------------------------------------------------------


class LibrarySync:
    """Run the library sync for one box; one run at a time."""

    def __init__(
        self,
        hass: HomeAssistant,
        replica_path: str,
        client: ShareClient,
        cache: FrameCache,
        frames: Callable[[], list[FrameSyncView]],
        *,
        validate_replica=None,
        defer_start=False,
    ) -> None:
        self.hass = hass
        self._replica = replica_path
        self._client = client
        self._cache = cache
        self._frames = frames
        self._validate_replica = validate_replica
        self._started = not defer_start
        self._lock = asyncio.Lock()
        self._queued = False
        self._stopped = False
        self._tasks: set[asyncio.Task] = set()
        self._unsub_timer: Callable[[], None] | None = None
        self._photos_listeners: list[Callable[[int], None]] = []
        self._photo_tags_listeners: list[Callable[[int, tuple[str | None, ...]], None]] = []
        # The ETag is only valid for the replica state it was served with.
        self._etag: str | None = None
        self._etag_state: tuple[str | None, int | None] | None = None
        self._status = SyncStatus(None, 0, 0, 0, None)
        # Name -> ((row revision, digest), largest budget the file exceeded).
        self._oversize: dict[str, tuple[tuple[int | None, str | None], int]] = {}
        self._failed_invalidations: set[str] = set()

    @property
    def status(self) -> SyncStatus:
        return self._status

    @callback
    def add_photos_listener(self, listener: Callable[[int], None]) -> Callable[[], None]:
        """Subscribe to counts of new photos in committed batches."""
        self._photos_listeners.append(listener)

        @callback
        def _unsub() -> None:
            if listener in self._photos_listeners:
                self._photos_listeners.remove(listener)

        return _unsub

    @callback
    def add_photo_tags_listener(self, listener: Callable[[int, tuple[str | None, ...]], None]) -> Callable[[], None]:
        """Subscribe to counts and tags of new photos in committed batches."""
        self._photo_tags_listeners.append(listener)

        @callback
        def _unsub() -> None:
            if listener in self._photo_tags_listeners:
                self._photo_tags_listeners.remove(listener)

        return _unsub

    @callback
    def _publish_photos_added(self, count: int, tags: tuple[str | None, ...]) -> None:
        for listener in tuple(self._photos_listeners):
            try:
                listener(count)
            except Exception:  # noqa: BLE001 - one listener must not stop the sync
                _LOGGER.exception("Library sync: a photos listener failed")
        for listener in tuple(self._photo_tags_listeners):
            try:
                listener(count, tags)
            except Exception:  # noqa: BLE001 - one listener must not stop the sync
                _LOGGER.exception("Library sync: a photo tags listener failed")

    async def async_attach_frame(self, frame: FrameSyncView, register: Callable[[], bool]) -> bool:
        """Reconcile against the current replica before exposing a cache window."""
        async with self._lock:
            if self._stopped:
                return False
            error = await frame.on_library_changed(ApplyResult())
            if error is not None:
                raise HomeAssistantError(error)
            return register()

    async def _job(self, func, *args):
        if self._validate_replica is not None:
            def validated():
                self._validate_replica()
                return func(*args)

            return await async_settle(asyncio.get_running_loop().run_in_executor(None, validated))
        return await self.hass.async_add_executor_job(func, *args)

    async def run(self) -> SyncStatus:
        """Run one sync now (after any run in progress) and return its status.

        After ``async_stop`` this returns the last status without running.
        A caller's task is tracked while it runs, so ``async_stop`` cancels it.
        """
        if self._stopped or not self._started:
            return self._status
        task = asyncio.current_task()
        if task is not None:
            self._tasks.add(task)
        try:
            async with self._lock:
                return await self._run_locked()
        finally:
            if task is not None:
                self._tasks.discard(task)

    @callback
    def request_active_run(self) -> None:
        """Signal an active sync without starting a disabled sync."""
        if self._unsub_timer is not None:
            self.request_run()

    @callback
    def request_run(self) -> None:
        """Ask for a run; requests made while one waits are coalesced.

        A no-op after ``async_stop``.
        """
        if self._stopped or not self._started or self._queued:
            return
        self._queued = True
        task = self.hass.async_create_background_task(
            self._run_requested(), f"{DOMAIN} library sync"
        )
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _run_requested(self) -> None:
        took_lock = False
        try:
            async with self._lock:
                # From here on a new request queues a follow-up run.
                took_lock = True
                self._queued = False
                await self._run_locked()
        finally:
            # Cancelled while still waiting for the lock: this request is
            # gone, so later requests must not be coalesced into it.
            if not took_lock:
                self._queued = False

    @callback
    def async_start(
        self, interval: timedelta = DEFAULT_SYNC_INTERVAL
    ) -> Callable[[], None]:
        """Run once now and then every ``interval``; return the unsubscribe.

        The unsubscribe stops only the timer; ``async_stop`` also stops runs.
        """

        @callback
        def _tick(_now: datetime) -> None:
            self.request_run()

        cancel = async_track_time_interval(
            self.hass, _tick, interval, name=f"{DOMAIN} library sync"
        )

        @callback
        def _unsub() -> None:
            if self._unsub_timer is _unsub:
                self._unsub_timer = None
                cancel()

        self._unsub_timer = _unsub
        self._started = True
        self.request_run()
        return _unsub

    async def async_stop(self) -> None:
        """Stop the timer, cancel running and queued runs, and wait for them.

        Afterwards ``request_run`` does nothing and ``run`` returns at once.
        """
        self._stopped = True
        if self._unsub_timer is not None:
            self._unsub_timer()
        current = asyncio.current_task()
        tasks = [task for task in self._tasks if task is not current]
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    async def _run_locked(self) -> SyncStatus:
        try:
            status = await self._run_steps()
        except Exception as err:  # noqa: BLE001 - a run must always report
            _LOGGER.exception("Library sync failed")
            status = SyncStatus(
                dt_util.utcnow(), self._status.items, self._status.cached_bytes,
                self._status.pending, f"sync failed: {type(err).__name__}",
                error_code="internal",
                source_min_client=getattr(self._client, "min_client_version", None),
            )
        if self._failed_invalidations:
            name = min(self._failed_invalidations)
            others = len(self._failed_invalidations) - 1
            files = f"{name} and {others} more" if others else name
            cache_error = f"Cannot clear stale artwork {files} in frame cache {self._cache.root}"
            status.last_error = f"{cache_error}. {status.last_error}" if status.last_error else cache_error
            status.error_code = status.error_code or "cache"
        self._status = status
        if not self._stopped:
            async_dispatcher_send(self.hass, SIGNAL_SYNC_STATUS, status)
        return status

    async def _run_steps(self) -> SyncStatus:
        # Step 1: changes since the replica state.
        state = await self._job(_read_state, self._replica)
        if self._status.last_run is None:
            self._status.items = await self._job(_item_count, self._replica)
        etag = self._etag if self._etag_state == state else None
        epoch, revision = state
        try:
            change = await self._client.fetch_changes(revision, epoch, etag)
            result = None
            if change is not None:
                new_etag = change.pop("etag", None)
                result, self._failed_invalidations = await self._job(
                    _apply, self._replica, change, self._cache, self._failed_invalidations,
                )
                if change["epoch"] != epoch:
                    self._oversize.clear()
                else:
                    for name in result.added + result.updated + result.removed:
                        self._oversize.pop(name, None)
                self._etag = new_etag
                self._etag_state = (change["epoch"], change["revision"])
                # A first import, a rebuilt replica and a new epoch have no
                # baseline to call anything new against.
                if epoch is not None and revision is not None and epoch == change["epoch"] and result.added:
                    # ApplyResult.added holds distinct names from the committed batch.
                    by_name = {row["name"]: row.get("tags") for row in change.get("rows") or []}
                    tags = tuple(by_name.get(name) for name in result.added)
                    self._publish_photos_added(len(result.added), tags)
            elif self._failed_invalidations:
                self._failed_invalidations = await self._job(
                    _retry_invalidations, self._replica, self._cache, self._failed_invalidations,
                )
        except (SourceError, ValueError, KeyError, TypeError) as err:
            _LOGGER.warning("Library sync: source not applied: %s", err)
            refused = isinstance(err, SourceError) and err.status == 401
            return await self._summary(
                self._needed(), str(err), "key_refused" if refused else "source", unreachable=_unreachable(err),
            )

        # Step 2: tell the frames.
        if result is not None and (result.added or result.updated or result.removed):
            for frame in self._frames():
                try:
                    await frame.on_library_changed(result)
                except Exception:  # noqa: BLE001 - one frame must not stop the sync
                    _LOGGER.exception("Library sync: a frame failed to apply changes")

        # Step 3: needed set, after the frames recomputed their playlists.
        frames = self._frames()
        needed = self._needed(frames)

        # Step 4: check the remaining budget in priority order before fetching.
        cached, info = await self._job(_download_inputs, self._replica, self._cache, needed)
        remaining = self._cache.cap_bytes
        keep = []
        last_error = None
        error_code = None
        source_down = False
        for name in needed:
            if name in cached:
                if cached[name] <= remaining:
                    keep.append(name)
                    remaining -= cached[name]
                continue
            if source_down or name not in info:
                continue
            size, sha256, row_revision = info[name]
            if (size is None and not remaining) or (size is not None and size > remaining):
                continue
            identity = (row_revision, sha256)
            overflow = self._oversize.get(name)
            if size is None and overflow and overflow[0] == identity and remaining <= overflow[1]:
                continue
            try:
                written = await self._cache.fetch(
                    self._client, name, size, sha256, max_bytes=remaining,
                )
            except SourceError as err:
                if size is None and isinstance(err, DownloadTooLarge):
                    self._oversize[name] = (identity, remaining)
                    last_error = f"{name} does not fit the cache cap"
                else:
                    last_error = str(err)
                _LOGGER.warning("Library sync: cannot fetch %s: %s", name, last_error)
                source_down = _source_down(err)
                if err.status == 401:
                    error_code = "key_refused"
                else:
                    error_code = error_code or "file"
            except (OSError, ValueError) as err:
                _LOGGER.warning("Library sync: cannot fetch %s: %s", name, err)
                last_error = str(err)
                error_code = error_code or "file"
            else:
                self._oversize.pop(name, None)
                keep.append(name)
                remaining -= written

        # Step 5: evict everything outside the budgeted window.
        if frames:
            await self._job(self._cache.evict, keep)
        return await self._summary(needed, last_error, error_code)

    def _needed(self, frames: list[FrameSyncView] | None = None) -> list[str]:
        if frames is None:
            frames = self._frames()
        return needed_set([(frame.playlist(), frame.windows()) for frame in frames])

    async def _summary(
        self, needed: list[str], last_error: str | None, error_code: str | None, *, unreachable: bool = False,
    ) -> SyncStatus:
        items = await self._job(_item_count, self._replica)
        cached = await self._job(_cached_bytes, self._cache)
        pending = len(await self._job(_missing, self._cache, needed))
        return SyncStatus(
            last_run=dt_util.utcnow(),
            items=items,
            cached_bytes=cached,
            pending=pending,
            last_error=last_error,
            error_code=error_code,
            source_min_client=getattr(self._client, "min_client_version", None),
            unreachable=unreachable,
        )


# -- the primary's revision watcher -----------------------------------------


def _read_max_revision(path: str) -> int | None:
    uri = f"file:{quote(os.path.abspath(path))}?mode=ro"
    try:
        with closing(sqlite3.connect(uri, uri=True)) as conn:
            return max_revision(conn)
    except (sqlite3.Error, TypeError, ValueError) as err:
        _LOGGER.debug("Revision watcher: cannot read %s: %s", path, err)
        return None


class RevisionWatcher:
    """Call ``on_change`` when the library's max revision moves."""

    def __init__(
        self,
        hass: HomeAssistant,
        db_path: str,
        on_change: Callable[[], None],
        interval: timedelta = DEFAULT_WATCH_INTERVAL,
    ) -> None:
        self.hass = hass
        self._path = db_path
        self._on_change = on_change
        self._interval = interval
        self._last: int | None = None
        self._polling = False

    @callback
    def async_start(self) -> Callable[[], None]:
        """Read the baseline now and poll every interval; return the unsubscribe."""
        stopped = False

        @callback
        def _tick(_now: datetime | None = None) -> None:
            if stopped or self._polling:
                return
            self._polling = True
            self.hass.async_create_background_task(
                self._poll(lambda: not stopped), f"{DOMAIN} revision watcher"
            )

        cancel = async_track_time_interval(
            self.hass, _tick, self._interval, name=f"{DOMAIN} revision watcher"
        )
        _tick()

        @callback
        def _unsub() -> None:
            nonlocal stopped
            stopped = True
            cancel()

        return _unsub

    async def _poll(self, active: Callable[[], bool]) -> None:
        try:
            value = await self.hass.async_add_executor_job(
                _read_max_revision, self._path
            )
        finally:
            self._polling = False
        if value is None:
            return
        changed = self._last is not None and value != self._last
        self._last = value
        if changed and active():
            self._on_change()
