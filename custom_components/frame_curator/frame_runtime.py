"""The per-frame runtime: a playlist that plays on one TV.

Each frame advances an ordered playlist (``playlist.py``) stored in its own
DB, keeps the next items uploaded on the TV (``windows.plan_tv``), trims the
uploads it no longer needs, and reads image files from the local frame cache
(``cache.FrameCache``), never from the library mount.

* Rotation by seen time (3.3.0): the frame listens to the Art Mode poll and
  times the picture on screen with a ``seen_time.SeenTimeAccount``. Only
  fresh polls that show Art Mode on with that picture count. When Rotation
  is on and the picture has been seen for the Rotation interval (read from
  the options at every poll), and the Art Mode session is at least
  ``MIN_SESSION_SECONDS`` old, it advances once (a tick). A picture picked on
  the TV itself becomes the timed picture; a playlist item also moves the
  cursor to it. The account is saved in ``frame_state``.
* A tick, Next and Previous display one item. When Art Mode is not on the
  cursor holds and nothing is recorded as shown.
* Show now on a playlist item moves the cursor to it (the next tick shows
  the item after it); an item outside the playlist leaves the cursor alone.
  Next, Previous and Show now time the picture they showed from 0 s.
* Auto Shuffle (a per-frame switch, stored in ``frame_state``): a forward
  step (tick or Next) from the last item reshuffles the whole playlist and
  starts at its first item, which is never the item just shown. Previous
  and the one-time Shuffle are unchanged.
* Display selects the item by content ID when it is already on the TV, and
  otherwise uploads it from the cache, fetching the file first when needed.
  A tick or Next whose item cannot be shown skips forward to the next item
  that is on the TV or cached, at most the TV window's length. A timeout
  or pause on uploads limits the rest of that walk to art already on the
  TV anywhere in the playlist. A TV that stops answering ends the walk.
* After a display, fill and trim run in the background while Art Mode is
  on: missing window items are uploaded without being selected, then
  tracked uploads outside the window are trimmed. If fill is incomplete
  or uploads are paused, resident playlist items stay as fallbacks.
* Every playlist change asks the library sync for a run, so the cache
  window follows the cursor.
"""

from __future__ import annotations

import asyncio
import logging
import random
import sqlite3
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from functools import partial
from typing import TYPE_CHECKING, Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers import issue_registry as ir
from homeassistant.util import dt as dt_util

from . import crop as crop_mod
from . import frame_store, migration, replica
from . import playlist as pl
from .api import (
    ArtworkDecodeError,
    SamsungFrameClient,
    TvAsleepError,
    TvOperationAborted,
    UploadCircuitOpen,
    UploadTimeoutError,
)
from .api import is_tv_transport_error as _tv_gone
from .async_settlement import COORDINATED_WORK, async_settle, async_thread_job
from .const import (
    CONF_HA_WINDOW,
    CONF_SLIDESHOW_ENABLED,
    CONF_SLIDESHOW_INTERVAL,
    CONF_TV_WINDOW,
    DEFAULT_HA_WINDOW,
    DEFAULT_SLIDESHOW_INTERVAL,
    DEFAULT_TV_WINDOW,
    DOMAIN,
    resolve_matte,
)
from .database import sqlite_connection, sqlite_readonly
from .enrolled_frames import frame_storage_for
from .playlist import Playlist
from .rules import (
    ERROR_EMPTY,
    known_tags,
    normalize_tag,
    parse_rule,
    picture_id,
    rule_matches,
    shorten,
    validate_rule,
)
from .seen_time import MIN_SESSION_SECONDS, Poll, SeenTimeAccount
from .share_client import SourceError
from .windows import WindowConfig, plan_tv

if TYPE_CHECKING:
    from .library_runtime import LibraryRuntime
    from .replica import ApplyResult

_LOGGER = logging.getLogger(__name__)

# Outcomes of ``FrameRuntime.tick``.
TICK_DONE = "done"  # the tick ran (or had nothing to do)
TICK_GATED = "gated"  # the TV answered and is not in Art Mode
TICK_UNKNOWN = "unknown"  # the TV did not answer; the caller may retry

_ART_ON = ("on", "true", "1")
# Content IDs per TV delete call when trimming.
TRIM_BATCH = 20
ERROR_NO_MATCH = "No art matches {rule!r}. Rotation left unchanged."
# 3.4.0: rules can be several kB; the no-match message (card flash, warning
# box, persistent notification) quotes at most this many characters of it.
ERROR_RULE_CHARS = 120
ERROR_CLOSED = "The frame is unloading; the rule was not changed."
# How long an unload waits for rule work in progress (3.4.0).
RULE_DRAIN_SECONDS = 10
# The seen-time account is saved at most this often while it counts (and at
# once on every reset, and on unload).
SEEN_SAVE_SECONDS = 60


def _monotonic() -> float:
    """The seen-time clock (a seam: tests replace it, not ``time.monotonic``)."""
    return time.monotonic()


class _TvUnreachable(Exception):
    """Raised by ``display`` when a TV call failed because the TV is gone."""


class _UploadUnavailable(Exception):
    """An upload timed out or the upload breaker opened."""


@dataclass
class _DisplayAttempt:
    """The health outcome of a walk, independent of matte changes."""

    failed: bool = False
    displayed: bool = False


class _NoMatchingArt(str):
    """Keep the user-facing text and distinguish no matches from a failed refresh."""


def _tags(raw: str | None) -> set[str]:
    return {name for part in (raw or "").split(",") if (name := normalize_tag(part))}


def _log_pid_collisions(title: str, pids: dict[str, str], used: frozenset[str]) -> None:
    """Debug-log a rule's picture IDs that name more than one picture (they match all)."""
    by_pid: dict[str, list[str]] = {}
    for name, pid in pids.items():
        if pid in used:
            by_pid.setdefault(pid, []).append(name)
    for pid, names in by_pid.items():
        if len(names) > 1:
            _LOGGER.debug("Frame %s: picture ID #%s matches %d pictures: %s", title, pid, len(names), names)


def windows_from_options(options: Mapping[str, Any]) -> WindowConfig:
    """The frame's window sizes from its entry options (defaults when unset)."""

    def _size(key: str, default: int) -> int:
        try:
            return max(0, int(options.get(key, default)))
        except (TypeError, ValueError):
            return default

    return WindowConfig(
        tv=_size(CONF_TV_WINDOW, DEFAULT_TV_WINDOW),
        ha=_size(CONF_HA_WINDOW, DEFAULT_HA_WINDOW),
    )


class FrameRuntime:
    """Playlist, display, fill and trim for one frame (implements ``FrameSyncView``)."""

    def __init__(
        self,
        hass: HomeAssistant,
        entry: ConfigEntry,
        client,
        library: LibraryRuntime,
        db_path: str,
        *,
        rng: random.Random | None = None,
    ) -> None:
        self.hass = hass
        self.entry = entry
        self.client = client
        self.library = library
        self.db_path = db_path
        self._rng = rng or random.Random()
        self._playlist = Playlist([], -1)
        self._rule = ""
        # 3.5.0: the saved rotation this frame is on ('' = none).
        self._saved_id = ""
        self._auto_shuffle = False
        self._windows = WindowConfig()
        # Display operations (tick, next, previous, show now) one at a time.
        self._display_lock = asyncio.Lock()
        self._save_lock = asyncio.Lock()
        self._fill_lock = asyncio.Lock()
        self._fill_task: asyncio.Task | None = None
        self._fill_again = False
        self._skip_next_fill: set[str] = set()
        self._closed = False
        # Entities that follow the playlist, the rule and the TV uploads.
        self._listeners: list[Callable[[], None]] = []
        # 3.3.0: rotation by seen time (see ``attach_poll``).
        self._account = SeenTimeAccount()
        self._poll_listeners: list[Callable[[], None]] = []
        self._poll_unsub: CALLBACK_TYPE | None = None
        self._advance_task: asyncio.Task | None = None
        # Manual picks and debounced saves in flight; shutdown cancels them.
        self._tasks: set[asyncio.Task] = set()
        # A due advance failed and warned: retries log at debug until a
        # display succeeds or the account resets.
        self._advance_quiet = False
        self._display_log_level = logging.WARNING
        self._seen_saved_at: float | None = None
        # The (content ID, seconds) last written; unchanged values are not rewritten.
        self._seen_saved: tuple[str | None, float] | None = None
        self._rotation_on = self._rotation()[0]
        # The content ID of the last successful ``display`` (until _displayed).
        self._shown_cid: str | None = None
        # Successful displays so far, and the last one's content ID: a manual
        # pick of the picture we were just putting up is not one (see
        # _manual_pick).
        self._display_count = 0
        self._last_display_cid: str | None = None

    # -- listeners ------------------------------------------------------------

    @callback
    def async_add_listener(self, update: Callable[[], None]) -> CALLBACK_TYPE:
        """Call ``update`` after every playlist, rule or upload change."""
        self._listeners.append(update)

        @callback
        def _remove() -> None:
            if update in self._listeners:
                self._listeners.remove(update)

        return _remove

    @callback
    def _notify(self) -> None:
        for update in list(self._listeners):
            try:
                update()
            except Exception:  # noqa: BLE001 - one entity must not stop the others
                _LOGGER.exception("Frame %s: listener failed", self.entry.title)

    # -- FrameSyncView --------------------------------------------------------

    def playlist(self) -> Playlist:
        """A copy of the playlist; callers cannot change the runtime's state."""
        return Playlist(list(self._playlist.names), self._playlist.cursor)

    def windows(self) -> WindowConfig:
        return self._windows

    def set_windows(self, cfg: WindowConfig) -> None:
        self._windows = cfg

    def apply_windows(self, cfg: WindowConfig) -> bool:
        """Use new window sizes; the cache and the TV follow. False when unchanged."""
        if cfg == self._windows:
            return False
        self._windows = cfg
        self.request_sync()
        self.request_fill()
        return True

    def rule(self) -> str:
        return self._rule

    async def presence(self) -> tuple[int, int]:
        """(on the TV, in the cache) counts for the playlist's items."""
        names = list(self._playlist.names)
        uploaded = await self._uploaded()
        cache = self.library.cache

        def _cached() -> int:
            count = 0
            for name in names:
                try:
                    count += cache.has(name)
                except (ValueError, OSError):
                    continue
            return count

        cached = await self.hass.async_add_executor_job(_cached)
        return sum(1 for name in names if name in uploaded), cached

    async def on_library_changed(self, result: ApplyResult) -> str | None:
        """Recompute membership with the stored rule after a replica change.

        The rule is read under the writer lock: a first set_rule in progress
        (the stored rule still empty) is waited for, not skipped.
        An empty rule or one with no matches leaves the playlist unchanged.
        """
        error = await self._apply_rule(None, store=False)
        if error and error not in (ERROR_EMPTY, ERROR_CLOSED):
            _LOGGER.debug("Frame %s: library change left the playlist: %s", self.entry.title, error)
        if error == ERROR_EMPTY or isinstance(error, _NoMatchingArt):
            return None
        return error

    # -- persistence ----------------------------------------------------------

    async def _db(self, func, *args):
        def _run():
            storage = frame_storage_for(self.library)
            if storage is not None:
                storage.validate_frame(self.db_path)
            with sqlite_connection(self.db_path) as conn:
                return func(conn, *args)

        return await asyncio.to_thread(_run)

    async def _run_writer(self, operation, *args, allow_closed=False):
        """Serialize preparation, the executor commit and event-loop publication.

        A queued caller can cancel without starting. Once admitted, the task
        owns the lock through publication even if its caller stops waiting.
        """
        if (self._closed or getattr(self.library, "retiring", False) is True) and not allow_closed:
            raise frame_store.StaleGeneration(ERROR_CLOSED)
        await self._save_lock.acquire()

        async def run():
            if (self._closed or getattr(self.library, "retiring", False) is True) and not allow_closed:
                raise frame_store.StaleGeneration(ERROR_CLOSED)
            return await operation(*args)

        # Own the task and its SQL executor future: HA can independently
        # cancel HA-tracked jobs at shutdown, even when the caller shields one.
        task = asyncio.create_task(run(), name=f"frame write {self.entry.entry_id}")
        task.add_done_callback(self._writer_finished)
        if COORDINATED_WORK.get():
            return await async_settle(task)
        try:
            return await asyncio.shield(task)
        except asyncio.CancelledError:
            # The caller can no longer observe a failed write.
            task.add_done_callback(self._log_abandoned_write)
            raise

    def _writer_finished(self, _task: asyncio.Task) -> None:
        self._save_lock.release()

    def _log_abandoned_write(self, task: asyncio.Task) -> None:
        if not task.cancelled() and (err := task.exception()) is not None:
            _LOGGER.warning("Frame %s: write for cancelled caller failed: %s", self.entry.title, err)

    async def _guarded(self, func, *args):
        """A write that commits only while this runtime owns the frame DB.

        3.4.0: ``frame_store.guarded_write`` checks the generation this runtime
        claimed at load inside the write's own BEGIN IMMEDIATE transaction.
        Raises ``frame_store.StaleGeneration`` when a newer runtime took over.
        """
        return await self._db(frame_store.guarded_write, self._generation, func, *args)

    async def _load_frame(self) -> None:
        """Claim the next generation and publish its committed state under the writer."""

        def _load(conn: sqlite3.Connection):
            frame_store.ensure_frame_schema(conn)
            generation = frame_store.claim_generation(conn)
            return (
                generation,
                frame_store.load_playlist(conn),
                frame_store.get_rule(conn),
                frame_store.get_saved_id(conn),
                frame_store.get_auto_shuffle(conn),
                frame_store.load_seen(conn),
            )

        (
            self._generation,
            self._playlist,
            self._rule,
            self._saved_id,
            self._auto_shuffle,
            seen,
        ) = await self._db(_load)
        if isinstance(self.client, SamsungFrameClient):
            self.client.set_frame_writer(partial(self._run_writer, async_thread_job), self._generation)
        # The saved seen time resumes; the first poll starts a new session.
        self._account = SeenTimeAccount(*seen)
        self._seen_saved = seen

    async def async_load(self) -> None:
        """Create the frame tables, claim the DB's next generation, read the state."""
        await self._run_writer(self._load_frame)
        if frame_storage_for(self.library) is not None:
            return  # The admitted library owns replica initialization.

        def _replica_schema() -> None:
            # Once here, not on every crop lookup (the library creates it too).
            with sqlite_connection(self.library.replica_path) as conn:
                replica.ensure_replica_schema(conn)

        try:
            await self.hass.async_add_executor_job(_replica_schema)
        except (sqlite3.Error, OSError, TypeError) as err:
            _LOGGER.debug("Frame %s: replica schema check failed: %s", self.entry.title, err)

    def _read_replica(self):
        storage = frame_storage_for(self.library)
        if storage is not None:
            storage.validate_replica()
            return sqlite_readonly(self.library.replica_path)
        return sqlite_connection(self.library.replica_path)

    def auto_shuffle(self) -> bool:
        """Whether a wrapping forward step reshuffles the playlist first."""
        return self._auto_shuffle

    async def set_auto_shuffle(self, on: bool) -> None:
        """Store Auto Shuffle; the next wrap follows it."""
        async def save():
            await self._guarded(frame_store.set_auto_shuffle, bool(on))
            self._auto_shuffle = bool(on)
            self._notify()

        await self._run_writer(save)

    def request_sync(self) -> None:
        """Ask the library sync for a run, so the cache window follows."""
        if not self._closed:
            self.library.sync.request_run()

    async def _change_playlist(self, transform, *args, shown=None) -> None:
        """Under the writer: derive from current state and publish only after commit."""
        candidate = transform(self._playlist, *args)

        def save(conn):
            frame_store.save_playlist(conn, candidate)
            if shown is not None:
                frame_store.record_shown(conn, *shown)

        await self._guarded(save)
        self._playlist = candidate
        self._announce()

    def _announce(self) -> None:
        """The cache and TV windows follow a stored playlist; listeners hear of it."""
        self.request_sync()
        self.request_fill()
        self._notify()

    async def async_shutdown(self) -> None:
        """Stop the poll listener and background work, and save the seen time."""
        self._closed = True
        if self._poll_unsub is not None:
            self._poll_unsub()
        # Drain admitted writes; queued operations see _closed. A stuck
        # writer must not hold up unload, even for the final seen-time save.
        try:
            await asyncio.wait_for(self._save_lock.acquire(), RULE_DRAIN_SECONDS)
        except TimeoutError:
            drained = False
            _LOGGER.warning("Frame %s: writer still running at unload", self.entry.title)
        else:
            drained = True
            self._save_lock.release()
        for task in (self._fill_task, self._advance_task, *self._tasks):
            if task is not None and not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
        # The final save, after every pending pick or save is gone.
        try:
            if drained:
                await self._save_seen(final=True)
        except Exception as err:  # noqa: BLE001 - an unload must go on
            _LOGGER.warning("Frame %s: cannot save the seen time: %s", self.entry.title, err)

    # -- the TV ---------------------------------------------------------------

    def _tv_ready(self) -> bool:
        """False until the TV has answered the startup handshake (2.1.0).

        Clients without the attribute (older fakes) count as ready.
        """
        return bool(getattr(self.client, "tv_ready", True))

    def _uploads_paused(self) -> bool:
        """True when the TV client's upload breaker is open."""
        return getattr(self.client, "uploads_paused", False) is True

    async def _art_status(self) -> str | None:
        """'on', another known status, or None when the TV did not answer."""
        try:
            status = await self.client.async_get_artmode_status()
        except Exception as err:  # noqa: BLE001
            _LOGGER.debug("Frame %s: Art Mode status unknown: %s", self.entry.title, err)
            return None
        if status is None:
            return None
        return "on" if str(status).lower() in _ART_ON else str(status)

    def _matte(self) -> str:
        return resolve_matte(self.entry.options)

    def _fit_mode(self) -> str:
        mode = getattr(self.client, "resize_mode", None)
        return mode if mode in crop_mod.MODES else crop_mod.MODE_SMART

    async def _crops(self, names) -> dict[str, tuple[crop_mod.Placement, str, bool]]:
        """(placement, fingerprint, legacy-current) per name whose size the library knows.

        Names with an unknown size are absent: their upload is fitted from
        the pixels and carries no fingerprint.
        """
        wanted = [name for name in names if name]
        if not wanted:
            return {}
        mode = self._fit_mode()

        def _read():
            # The schema exists since async_load; this runs on every display.
            with self._read_replica() as conn:
                return list(replica.rows_by_name(conn, wanted).values())

        result: dict[str, tuple[crop_mod.Placement, str, bool]] = {}
        for row in await self.hass.async_add_executor_job(_read):
            if not row or not isinstance(row.get("width"), int) or not isinstance(row.get("height"), int):
                continue
            placement = crop_mod.place(
                row["width"], row["height"], crop_mod.parse_focus(row.get("focus")), mode
            )
            legacy = crop_mod.legacy_current(placement, mode, row["width"], row["height"])
            result[row["name"]] = (placement, crop_mod.fingerprint(placement, mode), legacy)
        return result

    async def _uploads(self) -> tuple[dict[str, str], list[tuple[str, str]]]:
        """(current uploads by name, stale (name, content ID) pairs).

        An upload is current when it was made with today's crop decision for
        its name. One from before 2.0.4 (no fingerprint) is current only when
        the decision could not have changed (see ``crop.legacy_current``).
        """
        rows = await self._db(frame_store.uploads)
        crops = await self._crops({name for name, _cid, _fp in rows})
        fresh: dict[str, str] = {}
        stale: list[tuple[str, str]] = []
        stamps: list[tuple[str, str]] = []
        for name, content_id, crop_fp in rows:
            _placement, wanted, legacy = crops.get(name, (None, None, True))
            if crop_fp == wanted or (crop_fp is None and legacy):
                fresh[name] = content_id
                if crop_fp is None and wanted is not None:
                    # Judged against today's fit mode: record that decision so
                    # a later mode switch makes this copy stale.
                    stamps.append((wanted, content_id))
            else:
                stale.append((name, content_id))
        if stamps:
            await self._run_writer(self._guarded, frame_store.stamp_crop_fp, stamps)
        return fresh, stale

    async def _uploaded(self) -> dict[str, str]:
        fresh, _stale = await self._uploads()
        return fresh

    async def _upload_kwargs(self, name: str) -> dict[str, Any]:
        """The crop for an upload of ``name`` (nothing when its size is unknown)."""
        placement, crop_fp, legacy = (await self._crops([name])).get(name, (None, None, True))
        if placement is None:
            return {}
        # A pre-2.0.4 copy with the same pixels may be reused (see _uploads).
        return {"placement": placement, "crop_fp": crop_fp, "accept_legacy": legacy}

    async def _cached_path(self, name: str, fetch: bool = True):
        """The cache path for ``name``, fetching it first when allowed; else None."""
        cache = self.library.cache
        try:
            present = await self.hass.async_add_executor_job(cache.has, name)
        except (ValueError, OSError) as err:
            # An unsafe name or a local disk error: this item is unavailable.
            _LOGGER.debug("Frame %s: cache check for %s failed: %s", self.entry.title, name, err)
            return None
        if present:
            return cache.path(name)
        if not fetch:
            return None

        def _row():
            with self._read_replica() as conn:
                if frame_storage_for(self.library) is None:
                    replica.ensure_replica_schema(conn)
                return replica.row(conn, name)

        item = await self.hass.async_add_executor_job(_row)
        if item is None:
            return None
        try:
            await cache.fetch(self.library.client, name, item["file_size"], item["sha256"])
        except (SourceError, OSError, ValueError) as err:
            _LOGGER.debug("Frame %s: cannot fetch %s: %s", self.entry.title, name, err)
            return None
        return cache.path(name)

    async def _read(self, path) -> bytes | None:
        try:
            return await self.hass.async_add_executor_job(path.read_bytes)
        except OSError as err:
            _LOGGER.debug("Frame %s: cannot read %s: %s", self.entry.title, path, err)
            return None

    async def display(self, name: str, *, fetch: bool = True, on_shown=None) -> bool:
        """Show ``name`` on the TV: select it when uploaded, else upload it.

        Returns False when this item cannot be shown (not cached, unreadable,
        undecodable). Raises ``_TvUnreachable`` only when a TV call failed
        because the TV cannot be reached, so callers stop instead of trying
        others.
        """
        try:
            return await self._display(name, fetch=fetch, on_shown=on_shown)
        except _UploadUnavailable:
            return False

    async def _display(
        self,
        name: str,
        *,
        fetch: bool,
        on_shown,
        resident_uploads: dict[str, str] | None = None,
        skip_displayed: bool = False,
        attempt: _DisplayAttempt | None = None,
    ) -> bool:
        """Try one item, with no upload when given a snapshot of resident art."""
        acknowledged = False
        display_reported = False

        def displayed() -> None:
            nonlocal display_reported
            if display_reported:
                return
            display_reported = True
            if attempt is not None:
                attempt.displayed = True
                attempt.failed = False
            self.client.health.rotation(True)

        async def selected(cid):
            nonlocal acknowledged
            when = dt_util.utcnow()
            acknowledged = True
            displayed()
            self._shown_now(cid)
            if on_shown is not None:
                await on_shown(name, when)

        # The TV client acknowledges before upload tracking. Older clients
        # report a successful display only through their return value.
        reports_selection = isinstance(self.client, SamsungFrameClient)
        options = {"on_selected": selected, "on_displayed": displayed} if reports_selection else {}
        matte = self._matte()
        uploaded_by_name = await self._uploaded() if resident_uploads is None else resident_uploads
        content_id = uploaded_by_name.get(name)

        def failed() -> None:
            if attempt is None or attempt.displayed:
                return
            current_id = self._account.content_id
            if current_id is not None and content_id == current_id:
                return
            if current_id is None and name == pl.current(self._playlist):
                return
            attempt.failed = True

        if content_id:
            if skip_displayed and content_id == self._account.content_id:
                return False
            select_options = {**options, "on_failed": failed} if reports_selection and attempt is not None else options
            try:
                if await self.client.async_select_content(content_id, matte, **select_options):
                    if not acknowledged:
                        await selected(content_id)
                    return True
                if not reports_selection:
                    failed()
            except frame_store.StaleGeneration:
                if acknowledged:
                    return True  # Only post-display upload tracking was refused.
                raise
            except sqlite3.Error:
                raise
            except Exception as err:  # noqa: BLE001
                if acknowledged:
                    raise
                if not reports_selection and not isinstance(err, TvOperationAborted):
                    failed()
                if _tv_gone(err):
                    raise _TvUnreachable(repr(err)) from err
                _LOGGER.debug("Frame %s: select %s failed: %s", self.entry.title, name, err)
        if resident_uploads is not None:
            return False
        if self._uploads_paused():
            _LOGGER.debug("Frame %s: upload of %s skipped, uploads are paused", self.entry.title, name)
            raise _UploadUnavailable
        path = await self._cached_path(name, fetch=fetch)
        if path is None:
            return False
        data = await self._read(path)
        if data is None:
            return False
        upload_started = False
        try:
            upload_options = await self._upload_kwargs(name)
            upload_started = True
            uploaded = await self.client.async_upload_image(data, matte=matte, source_file=str(path), **options, **upload_options)
        except frame_store.StaleGeneration:
            if acknowledged:
                return True
            raise
        except sqlite3.Error:
            raise
        except UploadCircuitOpen as err:
            if acknowledged:
                raise
            _LOGGER.debug("Frame %s: upload of %s paused: %s", self.entry.title, name, err)
            raise _UploadUnavailable from err
        except UploadTimeoutError as err:
            if acknowledged:
                raise
            failed()
            # The TV may have saved it. A fallback moves the cursor and
            # immediately schedules a fill that can include this same photo.
            self._skip_next_fill.add(name)
            _LOGGER.log(
                self._display_log_level,
                "Frame %s: upload of %s timed out: %s",
                self.entry.title,
                name,
                err,
            )
            raise _UploadUnavailable from err
        except Exception as err:  # noqa: BLE001
            # A bad image arrives as ArtworkDecodeError (a ValueError): skipped.
            if acknowledged:
                raise
            if upload_started and not isinstance(err, (ArtworkDecodeError, TvOperationAborted)):
                failed()
            if _tv_gone(err):
                raise _TvUnreachable(repr(err)) from err
            _LOGGER.log(
                self._display_log_level, "Frame %s: cannot show %s: %r", self.entry.title, name, err
            )
            return False
        if not uploaded:
            failed()
            return False
        # The client returns the new content ID; anything else is unknown.
        if not reports_selection:
            await selected(uploaded if isinstance(uploaded, str) else None)
        if not acknowledged:
            failed()
        return acknowledged

    async def _display_from(self, start: Playlist, before: Playlist) -> str | None:
        """Show the item at ``start``'s cursor, else the next available one.

        Normally the walk stays within the TV window after the first item.
        When uploads fail it scans the whole playlist for resident art only.
        A TV that cannot be reached ends the walk at once.
        """
        first = pl.current(start)
        if first is None:
            return None
        attempt = _DisplayAttempt() if len(start.names) > 1 else None
        finish = partial(self._finish_display, before=before, start=start)
        cursor_name = pl.current(before)

        def on_cursor_with_unknown_display(name: str) -> bool:
            # Without a content ID, assume the cursor item is still on screen.
            return self._account.content_id is None and name == cursor_name

        shown = None
        resident_only = False
        try:
            try:
                if self._uploads_paused():
                    raise _UploadUnavailable
                if await self._display(
                    first, fetch=True, on_shown=finish, skip_displayed=len(start.names) > 1, attempt=attempt
                ):
                    return first
                uploaded = await self._uploaded()
                for name in pl.ahead(start, self._windows.tv):
                    if self._uploads_paused():
                        raise _UploadUnavailable
                    if on_cursor_with_unknown_display(name):
                        continue
                    available = name in uploaded or await self._cached_path(name, fetch=False) is not None
                    if available and await self._display(
                        name, fetch=False, on_shown=finish, skip_displayed=True, attempt=attempt
                    ):
                        shown = name
                        break
                if shown is None and self._uploads_paused():
                    raise _UploadUnavailable
            except _UploadUnavailable:
                resident_only = True
                uploaded = await self._uploaded()
                for name in (first, *pl.ahead(start, len(start.names) - 1)):
                    if name not in uploaded or on_cursor_with_unknown_display(name):
                        continue
                    if await self._display(
                        name,
                        fetch=False,
                        on_shown=finish,
                        resident_uploads=uploaded,
                        skip_displayed=True,
                        attempt=attempt,
                    ):
                        shown = name
                        break
        except _TvUnreachable as err:
            # Automatic seen-time retries log this at debug after the first
            # warning of their episode (see _advance_seen).
            _LOGGER.log(
                self._display_log_level,
                "Frame %s: the TV stopped answering while showing art: %s",
                self.entry.title,
                err,
            )
            if attempt is not None and attempt.failed and not isinstance(err.__cause__, TvOperationAborted):
                self.client.health.rotation(False)
            return None
        if shown is not None and shown != first:
            # A success ends any quiet episode, so it always warns.
            _LOGGER.warning(
                "Frame %s: %s is not available; showing %s instead", self.entry.title, first, shown
            )
        elif shown is None:
            if attempt is not None and attempt.failed:
                self.client.health.rotation(False)
            if resident_only:
                _LOGGER.log(
                    self._display_log_level,
                    "Frame %s: no other playlist art on the TV could be shown",
                    self.entry.title,
                )
            else:
                _LOGGER.log(
                    self._display_log_level,
                    "Frame %s: %s is not available and none of the next %d items is on the TV or cached",
                    self.entry.title,
                    first,
                    self._windows.tv,
                )
        return shown

    async def _display_one(self, name: str, *, record: bool) -> bool:
        """Show one item for Previous and Show now, with no fallback."""
        attempt = _DisplayAttempt() if len(self._playlist.names) > 1 else None
        try:
            shown = await self._display(
                name, fetch=True, on_shown=partial(self._finish_display, record=record), attempt=attempt
            )
        except _UploadUnavailable:
            shown = False
        except _TvUnreachable as err:
            _LOGGER.warning("Frame %s: the TV stopped answering: %s", self.entry.title, err)
            if attempt is not None and attempt.failed and not isinstance(err.__cause__, TvOperationAborted):
                self.client.health.rotation(False)
            return False
        if not shown:
            if attempt is not None and attempt.failed:
                self.client.health.rotation(False)
            _LOGGER.warning("Frame %s: cannot show %s", self.entry.title, name)
        return shown

    async def _land_on(self, name: str, *, when=None, before=None, start=None) -> None:
        """Commit the acknowledged display against the latest playlist."""
        def land(current):
            # Keep an auto-shuffled wrap only if nobody reordered during display.
            if start is not None and current.names == before.names:
                current = start
            if name in current.names:
                return Playlist(current.names, current.names.index(name))
            return current

        shown = (name, when) if when is not None else None
        async def save():
            if not self._closed:
                try:
                    await self._change_playlist(land, shown=shown)
                    return
                except frame_store.StaleGeneration:
                    if shown is None:
                        raise
            if shown is not None:
                # An acknowledgement is a historical fact across reloads.
                # A retired runtime may only append it, never move the cursor.
                await self._db(frame_store.record_shown, *shown)

        await self._run_writer(save, allow_closed=shown is not None)

    async def _finish_display(self, name, when, *, record=True, before=None, start=None) -> None:
        """Handle the TV acknowledgement before client-side tracking can block."""
        try:
            if start is not None or not record or name in self._playlist.names:
                await self._land_on(name, when=when if record else None, before=before, start=start)
            else:
                self.request_fill()
        finally:
            await self._displayed(name)

    # -- display operations ---------------------------------------------------

    async def tick(self) -> str:
        """Advance and show the next item; see the module docstring for gating.

        Like every display, the item shown is timed from 0 s. (The seen-time
        rotation calls ``_tick_locked`` itself, under its own checks.)
        """
        async with self._display_lock:
            result, _shown = await self._tick_locked()
            return result

    async def _tick_locked(self) -> tuple[str, str | None]:
        """``tick`` under ``_display_lock``: (outcome, the name shown or None)."""
        if pl.current(self._playlist) is None:
            return TICK_DONE, None
        if not self._tv_ready():
            # Asleep since startup: hold like Art Mode off. A missed tick
            # does not advance the cursor; the playlist resumes where it was.
            return TICK_GATED, None
        # Read again here, not taken from the poll: the poll may be 30 s old
        # and a tick must never interrupt live TV.
        status = await self._art_status()
        if status is None:
            return TICK_UNKNOWN, None
        if status != "on":
            _LOGGER.debug("Frame %s: tick held, Art Mode is %s", self.entry.title, status)
            return TICK_GATED, None
        return TICK_DONE, await self._step_forward()

    async def _step_forward(self) -> str | None:
        """Show the next available item; returns its name, or None when none was shown."""
        before = self._playlist
        start = pl.advance(before)
        # Auto Shuffle: a step that wraps to the start plays a new order. The
        # skip walk in _display_from never reshuffles; only this step does.
        if self._auto_shuffle and pl.wraps(before):
            start = pl.reshuffle_for_wrap(before, self._rng)
        return await self._display_from(start, before)

    async def _gate(self, action: str) -> bool:
        """True when Art Mode is on; False (skipped) when it is off.

        Raises TvAsleepError when the TV has not answered at all (2.1.0).
        """
        if not self._tv_ready():
            raise TvAsleepError
        status = await self._art_status()
        if status is None:
            raise TvAsleepError
        if status != "on":
            _LOGGER.info(
                "Frame %s: %s skipped, Art Mode is %s", self.entry.title, action, status or "unknown"
            )
            return False
        return True

    async def next(self) -> None:
        """Show the next item now; counts as a tick and times it from 0 s."""
        async with self._display_lock:
            if pl.current(self._playlist) is None or not await self._gate("Next"):
                return
            await self._step_forward()

    async def previous(self) -> None:
        """Show the previous item now; not recorded as shown; timed from 0 s."""
        async with self._display_lock:
            if pl.current(self._playlist) is None or not await self._gate("Previous"):
                return
            target = pl.current(pl.back(self._playlist))
            await self._display_one(target, record=False)

    async def show_now(self, name: str) -> bool:
        """Show one item now and give it a full interval.

        A playlist item recentres the rotation: the cursor moves to it, it is
        recorded as shown, and the next tick shows the item after it. An item
        outside the playlist leaves the cursor alone. Either way a successful
        display times it from 0 s.
        """
        async with self._display_lock:
            if not await self._gate("Show now"):
                return False
            return await self._display_one(name, record=True)

    # -- rotation by seen time (3.3.0) -----------------------------------------

    @property
    def account(self) -> SeenTimeAccount:
        """The seen-time account of the picture on screen (read it, do not change it)."""
        return self._account

    def _rotation(self) -> tuple[bool, float]:
        """(Rotation on, interval in seconds) from the options, read every time.

        An interval of 0 or less, or one that is not a number, never advances.
        """
        options = self.entry.options
        enabled = bool(options.get(CONF_SLIDESHOW_ENABLED, False))
        try:
            seconds = float(options.get(CONF_SLIDESHOW_INTERVAL, DEFAULT_SLIDESHOW_INTERVAL)) * 60
        except (TypeError, ValueError):
            return False, 0.0
        if not seconds > 0:
            return False, seconds
        return enabled, seconds

    def _due(self, now: float) -> bool:
        enabled, interval = self._rotation()
        return self._account.due(now, interval, enabled)

    def seen_status(self) -> tuple[float, float | None]:
        """(seen minutes, estimated minutes until rotation or None when it never rotates)."""
        account = self._account
        seen = account.seen_seconds
        enabled, interval = self._rotation()
        if not enabled or pl.current(self._playlist) is None:
            # Never rotates: Rotation off, interval <= 0, or nothing to show.
            return round(seen / 60, 1), None
        now = _monotonic()
        start = account.session_start
        session_left = (
            MIN_SESSION_SECONDS if start is None else max(0.0, MIN_SESSION_SECONDS - (now - start))
        )
        left = max(interval - seen, session_left, 0.0)
        return round(seen / 60, 1), round(left / 60, 1)

    def rotation_due_at(self) -> float | None:
        """Monotonic time when the picture on screen is due, or None when it
        never rotates or no time is counted now."""
        enabled, interval = self._rotation()
        if not enabled or len(self._playlist.names) < 2:
            return None
        return self._account.due_at(interval)

    @callback
    def async_add_poll_listener(self, update: Callable[[], None]) -> CALLBACK_TYPE:
        """Call ``update`` after every Art Mode poll (the seen time changed)."""
        self._poll_listeners.append(update)

        @callback
        def _remove() -> None:
            if update in self._poll_listeners:
                self._poll_listeners.remove(update)

        return _remove

    @callback
    def attach_poll(self, coordinator) -> CALLBACK_TYPE:
        """Time the picture on screen from the Art Mode coordinator's polls.

        The listener never blocks the update: the advance, a manual pick and
        the saves run as tasks. Returns an idempotent remove callback.
        """
        remove = coordinator.async_add_listener(partial(self._on_poll, coordinator))

        @callback
        def _detach() -> None:
            nonlocal remove
            if remove is not None:
                remove()
                remove = None
            if self._poll_unsub is _detach:
                self._poll_unsub = None

        self._poll_unsub = _detach
        return _detach

    @callback
    def _on_poll(self, coordinator) -> None:
        if self._closed:
            return
        now = _monotonic()
        data = coordinator.data if isinstance(coordinator.data, Mapping) else {}
        status = data.get("status")
        art_on = None if status is None else str(status).lower() in _ART_ON
        content_id = data.get("content_id")
        updated = coordinator.last_update_success
        poll = Poll(
            at=now,
            # A failed update leaves the old data in place: never fresh. It
            # means the TV did not answer, which ends the Art Mode session; a
            # tolerated failure (``fresh: False``) is neutral for it.
            fresh=bool(updated and data.get("fresh", False)),
            art_on=art_on,
            content_id=str(content_id) if content_id else None,
            unreachable=not updated,
        )
        had = self._account.content_id
        observation = self._account.observe(poll)
        if observation.manual_pick is not None:
            # The account reset: a failing advance for it warns afresh.
            self._advance_quiet = False
            self._spawn(
                self._manual_pick(
                    observation.manual_pick, adopt=had is None, displays=self._display_count,
                    when=dt_util.utcnow(),
                ),
                f"frame manual pick {self.entry.entry_id}",
            )
        elif self._seen_saved_at is None or now - self._seen_saved_at >= SEEN_SAVE_SECONDS:
            self._seen_saved_at = now
            self._spawn(self._save_seen_logged(), f"frame seen save {self.entry.entry_id}")
        if (
            pl.current(self._playlist) is not None
            and self._due(now)
            and (self._advance_task is None or self._advance_task.done())
        ):
            self._advance_task = self.hass.async_create_task(
                self._advance_seen(), f"frame seen advance {self.entry.entry_id}"
            )
        self._notify_poll()

    @callback
    def rotation_options_changed(self) -> None:
        """Rotation switched on counts as an Art Mode session start. The
        listeners show a changed interval or Rotation at once."""
        enabled = self._rotation()[0]
        if enabled and not self._rotation_on:
            self._account.start_session(_monotonic())
        self._rotation_on = enabled
        self._notify_poll()

    async def _advance_seen(self) -> None:
        """The picture used its turn: show the next one (a tick).

        A display that fails keeps the account, so the next poll retries. Each
        due episode warns once: retries log the display failures at debug
        until a display succeeds or the account resets (a pick, Next, ...).
        """
        async with self._display_lock:
            # Checked again: Next, a manual pick or an options change may have
            # come first while this waited.
            if self._closed or not self._due(_monotonic()):
                return
            if self._advance_quiet:
                self._display_log_level = logging.DEBUG
            try:
                result, shown = await self._tick_locked()
            finally:
                self._display_log_level = logging.WARNING
            if shown is None:
                if result == TICK_DONE:
                    # A display was tried and failed: quiet until the episode ends.
                    self._advance_quiet = True
                _LOGGER.debug("Frame %s: rotation due, nothing shown (%s)", self.entry.title, result)

    @callback
    def _shown_now(self, content_id: str | None) -> None:
        """A display just succeeded: time ``content_id`` from 0 s at once.

        Called by ``display`` before any DB write (cursor, history), so a poll
        that lands meanwhile and shows the new picture is not a manual pick.
        """
        self._shown_cid = content_id
        self._display_count += 1
        self._last_display_cid = content_id
        if content_id:
            self._account.expect(content_id, _monotonic())

    async def _displayed(self, name: str) -> None:
        """The frame showed ``name`` (and wrote its DB state): save the account at once."""
        self._advance_quiet = False
        content_id = self._shown_cid
        self._shown_cid = None
        if not content_id:
            content_id = (await self._uploaded()).get(name)
            if content_id:
                self._account.expect(content_id, _monotonic())
            else:
                # Unknown: the next poll's picture is adopted (see _manual_pick).
                self._account.reset(None)
        await self._save_seen_logged()
        self._notify_poll()

    async def _manual_pick(self, content_id: str, *, adopt: bool, displays: int, when) -> None:
        """The TV shows ``content_id``, which the frame did not put there.

        A playlist item moves the cursor to it, is recorded as shown and gets
        the fill (``_land_on``). Anything else leaves the cursor. With
        ``adopt`` (the account timed nothing yet, e.g. a first start), the
        playlist's current item is taken as is: no cursor move, nothing
        recorded. ``displays`` is ``_display_count`` when the poll arrived: a
        display of this same picture since then means the frame put it there.
        """
        if self._closed:
            return
        uploaded = await self._uploaded()
        name = next((n for n, cid in uploaded.items() if cid == content_id), None)
        async with self._display_lock:
            if self._closed or self._account.content_id != content_id:
                return  # superseded meanwhile
            if self._display_count != displays and self._last_display_cid == content_id:
                return  # the TV was still switching to our own display
            if adopt and name is not None and name == pl.current(self._playlist):
                _LOGGER.debug("Frame %s: timing the current item %s", self.entry.title, name)
            elif name is not None and name in self._playlist.names:
                _LOGGER.info("Frame %s: %s was picked on the TV", self.entry.title, name)
                # Saving the cursor also requests the fill.
                await self._land_on(name, when=when)
            else:
                _LOGGER.info(
                    "Frame %s: the TV shows %s, which is not in the playlist",
                    self.entry.title,
                    content_id,
                )
        await self._save_seen_logged()

    @callback
    def _spawn(self, coro, name: str) -> None:
        """Run ``coro`` as a task that ``async_shutdown`` cancels."""
        task = self.hass.async_create_task(coro, name)
        if task.done():
            return
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    @callback
    def _notify_poll(self) -> None:
        for update in list(self._poll_listeners):
            try:
                update()
            except Exception:  # noqa: BLE001 - one entity must not stop the rotation
                _LOGGER.exception("Frame %s: poll listener failed", self.entry.title)

    async def _save_seen(self, *, final=False) -> None:
        """Write the account when it changed; saves run in order, the last one wins."""
        async def save():
            self._seen_saved_at = _monotonic()
            value = (self._account.content_id, self._account.seen_seconds)
            if value == self._seen_saved:
                return
            await self._guarded(frame_store.save_seen, *value)
            self._seen_saved = value

        try:
            await self._run_writer(save, allow_closed=final)
        except frame_store.StaleGeneration:
            _LOGGER.debug("Frame %s: retired before saving seen time", self.entry.title)

    async def async_save_seen(self) -> None:
        """Save the seen time now (Home Assistant is stopping); never raises."""
        await self._save_seen_logged()

    async def _save_seen_logged(self) -> None:
        try:
            await self._save_seen()
        except Exception as err:  # noqa: BLE001 - the count goes on; the next save retries
            _LOGGER.warning("Frame %s: cannot save the seen time: %s", self.entry.title, err)

    # -- fill and trim --------------------------------------------------------

    def request_fill(self) -> None:
        """Run fill and trim in the background; requests during a run coalesce."""
        if self._closed or getattr(self.library, "retiring", False) is True:
            return
        if frame_storage_for(self.library) is not None and self.library.frames.get(self.entry.entry_id) is not self:
            return  # Initial reconciliation is still private to setup.
        if self._fill_task is not None and not self._fill_task.done():
            self._fill_again = True
            return
        self._fill_task = self.hass.async_create_background_task(
            self._fill_loop(), f"frame fill {self.entry.entry_id}"
        )

    async def _fill_loop(self) -> None:
        while True:
            self._fill_again = False
            try:
                await self.fill_and_trim()
            except Exception:  # noqa: BLE001 - background work must not raise
                _LOGGER.exception("Frame %s: fill and trim failed", self.entry.title)
            if not self._fill_again or self._closed:
                return

    async def fill_and_trim(self) -> None:
        """Upload missing window items, then delete tracked uploads outside it."""
        async with self._fill_lock:
            if pl.current(self._playlist) is None or not self._tv_ready():
                return
            if await self._art_status() != "on":
                return
            try:
                await self.client.async_reconcile_on_tv()
            except (sqlite3.Error, frame_store.StaleGeneration):
                raise
            except Exception as err:  # noqa: BLE001
                _LOGGER.debug("Frame %s: reconcile failed: %s", self.entry.title, err)
            try:
                filled = await self._fill()
                await self._trim(keep_playlist_uploads=not filled)
            finally:
                # The on-TV count changed.
                self._notify()

    async def _plan(self, *, keep_playlist_uploads: bool = False):
        uploaded, stale = await self._uploads()
        favourites = await self._db(frame_store.favorites)
        snapshot = self.playlist()
        current_id = uploaded.get(pl.current(snapshot) or "")
        if keep_playlist_uploads:
            # An out-of-window upload may be the only art the next tick can show.
            favourites.update(uploaded[name] for name in snapshot.names if name in uploaded)
        return plan_tv(snapshot, self._windows, uploaded, current_id, favourites, stale)

    async def _fill(self) -> bool:
        """Fill the TV window; return whether all its uploads succeeded."""
        skip, self._skip_next_fill = self._skip_next_fill, set()
        if self._uploads_paused():
            _LOGGER.debug("Frame %s: fill skipped, uploads are paused", self.entry.title)
            return False
        plan = await self._plan()
        matte = self._matte()
        filled = True
        for name in plan.upload:
            if self._closed or self._uploads_paused():
                return False
            if name in skip or name in self._skip_next_fill:
                filled = False
                continue
            path = await self._cached_path(name)
            if path is None:
                _LOGGER.debug("Frame %s: fill skips %s (not cached)", self.entry.title, name)
                filled = False
                continue
            data = await self._read(path)
            if data is None:
                filled = False
                continue
            try:
                uploaded = await self.client.async_upload_image(
                    data,
                    matte=matte,
                    source_file=str(path),
                    select=False,
                    still_valid=lambda name=name: not self._closed and name not in self._skip_next_fill,
                    **await self._upload_kwargs(name),
                )
                if not uploaded:
                    filled = False
            except (sqlite3.Error, frame_store.StaleGeneration):
                raise
            except UploadCircuitOpen as err:
                _LOGGER.info("Frame %s: fill paused: %s", self.entry.title, err)
                return False
            except Exception as err:  # noqa: BLE001
                if _tv_gone(err):
                    _LOGGER.info("Frame %s: fill stopped at %s: %r", self.entry.title, name, err)
                    return False
                # A bad image (ArtworkDecodeError) or another per-item failure.
                _LOGGER.warning("Frame %s: fill cannot upload %s: %r", self.entry.title, name, err)
                filled = False
        return filled

    async def _trim(self, *, keep_playlist_uploads: bool) -> None:
        if self._closed:
            return
        # Planned again: the cursor may have moved during the uploads.
        playlist, windows = self._playlist, self._windows

        def still_valid() -> bool:
            # A queued selection can finish on the TV before its cursor commits.
            return (
                not self._closed
                and not self._display_lock.locked()
                and self._playlist is playlist
                and self._windows == windows
            )

        keep_playlist_uploads = keep_playlist_uploads or self._uploads_paused()
        plan = await self._plan(keep_playlist_uploads=keep_playlist_uploads)
        if plan.upload and not keep_playlist_uploads:
            # The cursor may now point at a window we have not filled yet.
            keep_playlist_uploads = True
            plan = await self._plan(keep_playlist_uploads=True)
        if not plan.delete:
            return
        targets = list(plan.delete)
        deleted = 0
        # In batches: one huge delete call can time out on the TV and fail as a whole.
        for start in range(0, len(targets), TRIM_BATCH):
            if self._closed or (not keep_playlist_uploads and self._uploads_paused()):
                break
            batch = targets[start : start + TRIM_BATCH]
            try:
                deleted += len(await self.client.async_delete_content(batch, still_valid=still_valid) or ())
            except (sqlite3.Error, frame_store.StaleGeneration):
                raise
            except Exception as err:  # noqa: BLE001
                if _tv_gone(err):
                    _LOGGER.info("Frame %s: trim stopped: %r", self.entry.title, err)
                    break
                _LOGGER.warning("Frame %s: trim batch failed: %r", self.entry.title, err)
        _LOGGER.info("Frame %s: trimmed %d upload(s) from the TV", self.entry.title, deleted)

    async def trim_tv(self) -> None:
        """Run fill and trim now (the Trim TV action)."""
        if not self._tv_ready():
            raise TvAsleepError
        await self.fill_and_trim()

    # -- membership and order -------------------------------------------------

    async def _members(
        self, rule: str, *, favorite_update: tuple[str, bool | None] | None = None
    ) -> tuple[list[str], str | None]:
        """Names matching ``rule`` in processed order, or an error text."""

        def _read():
            with self._read_replica() as conn:
                if frame_storage_for(self.library) is None:
                    replica.ensure_replica_schema(conn)
                return replica.all_rows(conn), replica.names_by_processed_at(conn)

        rows, order = await self.hass.async_add_executor_job(_read)
        favourites = await self._db(frame_store.favorites)
        if favorite_update is not None:
            name, favorite = favorite_update
            if favorite is None:
                favourites.symmetric_difference_update({name})
            elif favorite:
                favourites.add(name)
            else:
                favourites.discard(name)
        parsed = parse_rule(rule, known_tags(item["tags"] for item in rows))
        error = validate_rule(parsed)
        if error:
            return [], error
        pids = {item["name"]: picture_id(item["name"]) for item in rows}
        if parsed.include_ids or parsed.exclude_ids:
            _log_pid_collisions(self.entry.title, pids, parsed.include_ids | parsed.exclude_ids)
        matching = {
            item["name"]
            for item in rows
            if rule_matches(
                parsed, _tags(item["tags"]), item["name"] in favourites, pids[item["name"]]
            )
        }
        if not matching:
            return [], _NoMatchingArt(ERROR_NO_MATCH.format(rule=shorten(rule, ERROR_RULE_CHARS)))
        return [name for name in order if name in matching], None

    LINK_AUTO = "auto"
    LINK_KEEP = "keep"

    def _resolve_link(self, rule: str, link: str) -> str:
        """The saved id a stored ``rule`` gets (see set_rule); '' for none."""
        saved = getattr(self.library, "saved_rotations", None)
        if link not in (self.LINK_AUTO, self.LINK_KEEP):
            return link
        if saved is None:
            return ""
        if link == self.LINK_KEEP and self._saved_id and saved.get(self._saved_id) is not None:
            return self._saved_id
        prefer = self._saved_id if link == self.LINK_AUTO else None
        return saved.match(rule, prefer) or ""

    def stored_link(self) -> str:
        """The stored saved-rotation id as it is ('' for none), even one that is gone."""
        return self._saved_id

    def saved_link(self) -> dict | None:
        """{id, name, edited} of the linked saved rotation; None when none or gone."""
        saved = getattr(self.library, "saved_rotations", None)
        item = saved.get(self._saved_id) if saved is not None and self._saved_id else None
        if item is None:
            return None
        return {"id": item["id"], "name": item["name"], "edited": self._rule != item["rule"]}

    LINK_DONE = "linked"
    LINK_CHANGED = "changed"
    LINK_RETIRED = "retired"

    async def set_saved_link(
        self,
        saved_id: str,
        *,
        expect_rule: str | None = None,
        expect_link: str | None = None,
    ) -> str:
        """Link the frame to a saved rotation ('' unlinks) without touching the rule.

        With ``expect_rule`` / ``expect_link`` the link is written only if, in
        the frame's writer, the rule (and the current link) are still those:
        a rule change queued meanwhile (an automation's) is never relabelled.
        Returns LINK_DONE, LINK_CHANGED (nothing written) or LINK_RETIRED (the
        frame has been unloaded).
        """

        async def write() -> str:
            if expect_rule is not None and self._rule != expect_rule:
                return self.LINK_CHANGED
            if expect_link is not None and self._saved_id != expect_link:
                return self.LINK_CHANGED
            await self._guarded(frame_store.set_saved_id, saved_id)
            self._saved_id = saved_id
            return self.LINK_DONE

        try:
            state = await self._run_writer(write)
        except frame_store.StaleGeneration:
            return self.LINK_RETIRED
        if state == self.LINK_DONE:
            self._notify()
        return state

    FOLLOW_SKIPPED = "skipped"
    FOLLOW_DONE = "followed"
    FOLLOW_FAILED = "failed"

    async def follow_saved(
        self, saved_id: str, old_rule: str, new_rule: str, *, permitted: bool = True
    ) -> tuple[str, str | None]:
        """Switch to ``new_rule`` if this frame is still on ``saved_id`` unchanged.

        The check (linked to ``saved_id`` and ``rule() == old_rule``) and the
        write run inside the frame's writer, so a rule change that lands in
        between cannot be overwritten. Returns ``(state, error)`` with state
        FOLLOW_SKIPPED (edited, other link, or unloading), FOLLOW_DONE or
        FOLLOW_FAILED (error text; the frame keeps its rule). A frame that
        would follow but is not ``permitted`` (the user may not control it)
        fails with "Not permitted".
        """

        async def follow() -> tuple[str, str | None]:
            if self._saved_id != saved_id or self._rule != old_rule:
                return self.FOLLOW_SKIPPED, None
            if not permitted:
                return self.FOLLOW_FAILED, "Not permitted"
            error = await self._commit_rule(new_rule, True, saved_id)
            if error:
                return self.FOLLOW_FAILED, error
            return self.FOLLOW_DONE, None

        try:
            return await self._run_writer(follow)
        except frame_store.StaleGeneration:
            if frame_storage_for(self.library) is not None and self._saved_id == saved_id and self._rule == old_rule:
                return self.FOLLOW_FAILED, "The frame was unloaded"
            return self.FOLLOW_SKIPPED, None
        except sqlite3.Error as err:
            return self.FOLLOW_FAILED, f"Cannot save the rotation rule: {err}"

    @callback
    def saved_changed(self) -> None:
        """The box's saved list changed: the label may have."""
        self._notify()

    async def _apply_rule(
        self, rule: str | None, *, store: bool, link: str = LINK_AUTO
    ) -> str | None:
        """Recompute the playlist from ``rule`` (``None``: the stored rule).

        The frame's shared writer reads the current rule and membership,
        commits the new playlist and publishes it before admitting another write.
        """
        try:
            return await self._run_writer(self._commit_rule, rule, store, link)
        except frame_store.StaleGeneration:
            return ERROR_CLOSED
        except sqlite3.Error as err:
            return f"Cannot save the rotation rule: {err}"

    async def _commit_rule(self, rule: str | None, store: bool, link: str = LINK_AUTO) -> str | None:
        if rule is None:
            rule = self._rule
            if not rule.strip():
                return ERROR_EMPTY
        members, error = await self._members(rule)
        if error:
            return error
        if self._closed:
            return ERROR_CLOSED
        playlist = pl.recompute(self._playlist, members)
        saved_id = self._resolve_link(rule, link) if store else frame_store.KEEP_LINK
        await self._db(
            frame_store.commit_rule,
            self._generation,
            rule if store else None,
            playlist,
            store,
            saved_id,
        )
        self._playlist = playlist
        if store:
            self._rule = rule
            self._saved_id = saved_id
            ir.async_delete_issue(
                self.hass, DOMAIN, f"{migration.ISSUE_RULE_DIFFERS}_{self.entry.entry_id}"
            )
        self._announce()
        return None

    async def set_rule(self, rule: str, link: str = LINK_AUTO) -> str | None:
        """Set the rotation rule; return the error text, or None when applied.

        ``link``: ``"auto"`` links to the saved rotation whose rule is exactly
        ``rule`` (the current link wins a tie), else none; ``"keep"`` keeps the
        current link (the card then shows "edited"); any other value is a saved
        id the caller has checked. A refused rule changes nothing.
        """
        return await self._apply_rule(rule, store=True, link=link)

    async def toggle_favorite(self, name: str, favorite: bool | None = None) -> bool:
        """Set or toggle a favourite; a rule using ``favorites`` follows at once."""
        async def apply():
            playlist = None
            if self._rule.strip():
                members, error = await self._members(self._rule, favorite_update=(name, favorite))
                if not error:
                    playlist = pl.recompute(self._playlist, members)
            if self._closed:
                raise frame_store.StaleGeneration(ERROR_CLOSED)

            def save(conn):
                state = frame_store.toggle_favorite(conn, name, favorite)
                if playlist is not None:
                    frame_store.save_playlist(conn, playlist)
                return state

            state = await self._guarded(save)
            if playlist is not None:
                self._playlist = playlist
                self._announce()
            else:
                self._notify()
            return state

        return await self._run_writer(apply)

    async def shuffle(self) -> None:
        await self._run_writer(self._change_playlist, pl.shuffle, self._rng)

    async def move(self, name: str, index: int) -> None:
        await self._run_writer(self._change_playlist, pl.move, name, index)

    async def move_to(self, name: str, place_of: str) -> None:
        # The place is looked up under the writer, in the order that is saved.
        await self._run_writer(self._change_playlist, pl.move_to, name, place_of)

    async def play_next(self, name: str) -> None:
        await self._run_writer(self._change_playlist, pl.play_next, name)

    async def move_to_end(self, name: str) -> None:
        await self._run_writer(self._change_playlist, pl.move_to_end, name)
