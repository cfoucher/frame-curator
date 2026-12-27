"""The library entry at runtime: replica, frame cache, sync and primary duties.

Both roles run the same sync against a share API. A client reads the
primary's public URL with its client key. The primary reads its own share
API over loopback with the internal key that the library entry created, so
its frames take exactly the client path.
"""

from __future__ import annotations

import asyncio
import dataclasses
import logging
import os
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import timedelta
from functools import partial

from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.const import EVENT_HOMEASSISTANT_STOP
from homeassistant.core import HassJob, HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryError, ConfigEntryNotReady, ServiceValidationError
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.dispatcher import async_dispatcher_connect, async_dispatcher_send
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.helpers.start import async_at_started
from homeassistant.loader import async_get_integration

from . import replica, roles
from .alert_sender import ALERT_SENDER_KEY
from .async_settlement import async_settle
from .cache import CACHE_DIR, FrameCache
from .const import (
    CONF_AI_MODEL,
    CONF_AI_PROVIDER,
    CONF_CACHE_CAP_GB,
    CONF_EXPORT_DIR,
    CONF_FOCUS_BACKFILL,
    CONF_GEMINI_API_KEY,
    CONF_GEMINI_MODEL,
    CONF_INBOX_COORDINATION_DIR,
    CONF_INBOX_DIR,
    CONF_INTERNAL_KEY,
    CONF_LIBRARY_DIR,
    CONF_ROLE,
    CONF_SOURCE_KEY,
    CONF_SOURCE_URL,
    CONF_SYNC_INTERVAL,
    CONF_THUMBS_DIR,
    DB_DIR,
    DB_FILE,
    DEFAULT_CACHE_CAP_GB,
    DEFAULT_FOCUS_BACKFILL,
    DEFAULT_INBOX_DIR,
    DEFAULT_LIBRARY_DIR,
    DEFAULT_LOOPBACK_PORT,
    DEFAULT_SYNC_INTERVAL_MIN,
    DEFAULT_THUMB_CAP_MB,
    DOMAIN,
    LEGACY_DOMAIN,
    ROLE_CLIENT,
    ROLE_PRIMARY,
)
from .database import sqlite_connection, sqlite_readonly
from .discovery import async_offer_tvs
from .enrolled_frames import FRAME_RUNTIME_OPTION, FrameStorage, frame_library_available, frame_storage_for
from .export import ExportScheduler
from .file_access import library_folders_overlap
from .focus_backfill import SIGNAL_FOCUS_STATUS, FocusBackfill
from .inbox_coordination import CONSUMER_HOLD, CoordinationBlocked, InboxCoordination
from .library_db import prepare_library_database
from .library_guard import curator_lock
from .primary_writer import ENROLLMENT_OPTION, PrimaryWriter, WriterStorage, require_startup_mode
from .replica import REPLICA_FILE, ensure_replica_schema
from .roles import LIBRARY_RUNTIME_KEY, frame_entries
from .rules import known_tags
from .saved_rotations import SavedRotations
from .share_api import SHARE_CONTEXT_KEY, ShareContext
from .share_auth import ClientKey, LastSeen, keys_from_options, verify
from .share_client import ShareClient
from .share_digest_cache import LibraryDigestCache
from .source_health import SourceHealth, async_clear_source_issues
from .sync import SIGNAL_SYNC_STATUS, FrameSyncView, LibrarySync, RevisionWatcher, SyncStatus
from .thumbs import PREVIEW_EDGES, async_backfill, previews_allowed
from .verified_artwork import SIGNAL_VERIFIED_ARTWORK_EXPORT_REQUIRED, VerifiedArtwork
from .windows import needed_set

_LOGGER = logging.getLogger(__name__)

_GIB = 1024**3
_MIB = 1024**2
_CACHE_ISSUE = "cache_not_writable"
HOLD_CHECK_INTERVAL = timedelta(minutes=15)

# The library entry's own sensors, problem sensor and photo additions event.
LIBRARY_PLATFORMS = ["sensor", "binary_sensor", "event"]
ISSUE_OVERLAPPING_FOLDERS = "overlapping_folders"


@dataclass
class PrimaryState:
    """What only the primary has: the authoritative DB, the mount, the keys."""

    db_path: str
    library_dir: str
    inbox_dir: str
    thumbs_dir: str
    export_dir: str
    keys: list[ClientKey]
    watcher: RevisionWatcher
    exporter: ExportScheduler | None = None
    inbox_coordination: InboxCoordination | None = None
    writer: PrimaryWriter | None = None
    digest_cache: LibraryDigestCache = field(default_factory=LibraryDigestCache, repr=False, compare=False)


@dataclass
class LibraryRuntime:
    """Resources owned by the loaded library entry."""

    role: str
    replica_path: str
    cache: FrameCache
    sync: LibrarySync
    primary: PrimaryState | None
    # The share API client the sync uses; frames fetch missing files with it.
    client: ShareClient | None = None
    # Frames that feed the sync's needed set, by frame entry id.
    frames: dict[str, FrameSyncView] = field(default_factory=dict)
    last_seen: LastSeen | None = None
    # The smart-crop back-fill (primary only) and its running task.
    focus: FocusBackfill | None = None
    focus_task: asyncio.Task | None = None
    backfill_task: asyncio.Task | None = None
    focus_settings: tuple = ()
    unsubs: list[Callable[[], None]] = field(default_factory=list)
    # Settings that need a reload when they change (see _snapshot).
    snapshot: tuple = ()
    # 3.4.0: this box's saved rotations, shared by its frames.
    saved_rotations: SavedRotations | None = None
    verified_artwork: VerifiedArtwork | None = None
    retiring: bool = False
    frame_storage: FrameStorage | None = None
    discovery_task: asyncio.Task | None = None
    stop_task: asyncio.Task | None = None
    stop_watcher: Callable[[], None] | None = None
    frame_setups: set[asyncio.Future[None]] = field(default_factory=set)

    def register_frame(self, entry_id: str, view: FrameSyncView) -> None:
        self.frames[entry_id] = view

    def unregister_frame(self, entry_id: str) -> None:
        self.frames.pop(entry_id, None)


def loopback_url(hass: HomeAssistant) -> str:
    """Return this Home Assistant's own base URL on 127.0.0.1."""
    api = hass.config.api
    if api is None:
        return f"http://127.0.0.1:{DEFAULT_LOOPBACK_PORT}"
    scheme = "https" if api.use_ssl else "http"
    return f"{scheme}://127.0.0.1:{api.port or DEFAULT_LOOPBACK_PORT}"


def primary_paths(options) -> tuple[str, str, str, str]:
    """Return (library_dir, inbox_dir, thumbs_dir, export_dir) from options.

    Thumbnails and the export default to siblings of the library directory.
    """
    library_dir = options.get(CONF_LIBRARY_DIR) or DEFAULT_LIBRARY_DIR
    inbox_dir = options.get(CONF_INBOX_DIR) or DEFAULT_INBOX_DIR
    parent = os.path.dirname(os.path.normpath(library_dir))
    thumbs_dir = options.get(CONF_THUMBS_DIR) or os.path.join(parent, ".thumbs")
    export_dir = options.get(CONF_EXPORT_DIR) or os.path.join(parent, ".export")
    return library_dir, inbox_dir, thumbs_dir, export_dir


def _snapshot(entry: ConfigEntry) -> tuple:
    """Everything whose change needs a reload. Client keys are not in it."""
    options = entry.options
    return (
        entry.data.get(CONF_ROLE),
        entry.data.get(CONF_INTERNAL_KEY),
        options.get(CONF_SOURCE_URL),
        options.get(CONF_SOURCE_KEY),
        options.get(CONF_CACHE_CAP_GB, DEFAULT_CACHE_CAP_GB),
        options.get(CONF_SYNC_INTERVAL, DEFAULT_SYNC_INTERVAL_MIN),
        primary_paths(options),
        (CONF_INBOX_COORDINATION_DIR in options, options.get(CONF_INBOX_COORDINATION_DIR)),
        (ENROLLMENT_OPTION in options, options.get(ENROLLMENT_OPTION)),
        options.get(FRAME_RUNTIME_OPTION, False),
    )


def _prepare_replica(path: str) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with sqlite_connection(path) as conn:
        ensure_replica_schema(conn)


def _make_dirs(paths: list[str]) -> None:
    for path in paths:
        try:
            os.makedirs(path, exist_ok=True)
        except OSError as err:
            _LOGGER.warning("Library: cannot create %s: %s", path, err)


async def _async_check_media_folders(
    hass: HomeAssistant, entry: ConfigEntry, library_dir: str, inbox_dir: str,
) -> None:
    """Report an old overlapping layout and clear the repair after a fix."""
    try:
        overlaps = await hass.async_add_executor_job(library_folders_overlap, library_dir, inbox_dir)
    except (OSError, RuntimeError, ValueError) as err:
        _LOGGER.warning("Could not check the Inbox and Library folders: %s", err)
        # An unavailable check does not confirm that the folders still overlap.
        overlaps = False
    if overlaps:
        ir.async_create_issue(
            hass, DOMAIN, ISSUE_OVERLAPPING_FOLDERS,
            config_entry_id=entry.entry_id,
            is_fixable=False,
            severity=ir.IssueSeverity.WARNING,
            translation_key=ISSUE_OVERLAPPING_FOLDERS,
        )
    else:
        ir.async_delete_issue(hass, DOMAIN, ISSUE_OVERLAPPING_FOLDERS)


async def _async_prepare_cache(hass: HomeAssistant, cache: FrameCache) -> bool:
    try:
        await async_settle(hass.async_add_executor_job(cache.prepare))
    except OSError as err:
        _LOGGER.warning("Library: cannot prepare the artwork cache: %s", err)
        ir.async_create_issue(
            hass, DOMAIN, _CACHE_ISSUE,
            is_fixable=False, severity=ir.IssueSeverity.WARNING,
            translation_key=_CACHE_ISSUE, translation_placeholders={"path": str(cache.root)},
        )
        return False
    async_delete_cache_issue(hass)
    return True


@callback
def async_delete_cache_issue(hass: HomeAssistant) -> None:
    """Remove the Repair for the single library's frame cache."""
    ir.async_delete_issue(hass, DOMAIN, _CACHE_ISSUE)


def _share_context(primary: PrimaryState, last_seen: LastSeen | None) -> ShareContext:
    return ShareContext(
        db_path=primary.db_path,
        library_dir=primary.library_dir,
        thumbs_dir=primary.thumbs_dir,
        keys=list(primary.keys),
        last_seen=last_seen,
        enrolled=primary.writer is not None,
        primary=primary if primary.writer is not None else None,
        inbox_dir=primary.inbox_dir,
    )


def _build_client(hass: HomeAssistant, entry: ConfigEntry, role: str) -> ShareClient:
    if role == ROLE_PRIMARY:
        secret = entry.data.get(CONF_INTERNAL_KEY)
        if not secret:
            raise ConfigEntryError("The library has no internal key; recreate it in the options")
        # Loopback only: Home Assistant's own certificate does not name 127.0.0.1.
        session = async_get_clientsession(hass, verify_ssl=False)
        return ShareClient(session, loopback_url(hass), secret, verify_ssl=False)
    url = entry.options.get(CONF_SOURCE_URL)
    key = entry.options.get(CONF_SOURCE_KEY)
    if not url or not key:
        raise ConfigEntryError("The library source URL or key is missing")
    return ShareClient(async_get_clientsession(hass), url, key)


@callback
def async_delete_legacy_issues(hass: HomeAssistant) -> None:
    """Delete repair issues left by the 2.x domain.

    Deleting a config entry clears only that entry's issues; domain-level
    ones (export, library, card resource) would stay forever.
    """
    registry = ir.async_get(hass)
    for domain, issue_id in list(registry.issues):
        if domain == LEGACY_DOMAIN:
            ir.async_delete_issue(hass, LEGACY_DOMAIN, issue_id)


def _start_hold_checks(hass: HomeAssistant, entry: ConfigEntry, primary: PrimaryState) -> Callable[[], None]:
    """Check a paused import now and about every 15 minutes. Return the stop function."""
    from .curator import ISSUE_IMPORT_HOLD, ContentCurator

    async def check(_now=None) -> None:
        # The issue can outlive the hold, or come from a private folder beside a ready gate.
        if (await hass.async_add_executor_job(primary.inbox_coordination.state_hint) != CONSUMER_HOLD
                and ir.async_get(hass).async_get_issue(DOMAIN, ISSUE_IMPORT_HOLD) is None):
            return
        try:
            await ContentCurator(hass, entry, None).async_check_import_hold()
        except CoordinationBlocked:
            pass  # Busy, or still held: the repair issue says why.
        except Exception:
            _LOGGER.exception("Import check failed")

    first = hass.async_create_background_task(check(), f"{DOMAIN} import hold check")
    cancel_timer = async_track_time_interval(hass, check, HOLD_CHECK_INTERVAL)
    return lambda: (first.cancel(), cancel_timer())


@callback
def _note_photos(hass: HomeAssistant, count: int, tags: tuple[str | None, ...]) -> None:
    """Hand the count and tags of new photos to the phone messages."""
    if sender := hass.data.get(DOMAIN, {}).get(ALERT_SENDER_KEY):
        sender.async_note_photos(count, tags)


def _replica_tags(path: str, storage: FrameStorage | None) -> list[str]:
    if storage is not None:
        storage.validate_replica()
    with sqlite_readonly(path) as conn:
        return sorted(known_tags(row["tags"] for row in replica.all_rows(conn)))


async def async_library_tags(hass: HomeAssistant) -> list[str] | None:
    """Read the tags from this home's Replica, when it is available."""
    try:
        runtime = roles.library_runtime(hass)
        if runtime is None or runtime.retiring or hass.is_stopping or not frame_library_available(hass):
            return None
        return await hass.async_add_executor_job(_replica_tags, runtime.replica_path, frame_storage_for(runtime))
    except Exception:  # noqa: BLE001 - the form must open without the list
        _LOGGER.debug("The library tags cannot be read", exc_info=True)
        return None


@callback
def _note_sync(hass: HomeAssistant, status: SyncStatus | None) -> None:
    """Hand this client's sync status to the phone messages."""
    if sender := hass.data.get(DOMAIN, {}).get(ALERT_SENDER_KEY):
        sender.async_note_sync(status)


async def async_setup_library(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up the library entry for either role."""
    role = entry.data.get(CONF_ROLE)
    if role not in (ROLE_PRIMARY, ROLE_CLIENT):
        raise ConfigEntryError(f"Unknown library role: {role!r}")
    if role == ROLE_CLIENT:
        ir.async_delete_issue(hass, DOMAIN, ISSUE_OVERLAPPING_FOLDERS)
    else:
        async_clear_source_issues(hass)  # the role may have changed
    options = entry.options
    enrolled = ENROLLMENT_OPTION in options
    if enrolled and role != ROLE_PRIMARY:
        raise ConfigEntryError("Primary writer enrollment requires a Primary entry")
    require_startup_mode(hass, enrolled)
    frame_enabled = options.get(FRAME_RUNTIME_OPTION, False)
    if type(frame_enabled) is not bool or (frame_enabled and not enrolled):
        raise ConfigEntryError("Enrolled Frame runtime requires Primary writer enrollment")
    if enrolled and hass.data[DOMAIN].setdefault(FRAME_RUNTIME_OPTION, frame_enabled) != frame_enabled:
        raise ConfigEntryError("Enrolled Frame runtime changes require an offline restart")
    storage = None
    frame_storage = None
    replica_path = hass.config.path(DB_DIR, REPLICA_FILE)
    if enrolled:
        library_dir, inbox_dir, thumbs_dir, export_dir = primary_paths(options)
        store_dir = hass.config.path(".storage")
        excluded = (thumbs_dir, CACHE_DIR, store_dir) if frame_enabled else (thumbs_dir, CACHE_DIR)
        try:
            storage = WriterStorage(
                options[ENROLLMENT_OPTION], options.get(CONF_INBOX_COORDINATION_DIR),
                library_dir, inbox_dir, hass.config.path(DB_DIR, DB_FILE),
                excluded=excluded, export_dir=export_dir,
            )
            await storage.async_probe(hass)
            if frame_enabled:
                frame_storage = FrameStorage(storage, replica_path, CACHE_DIR, store_dir, thumbs_dir)
                await hass.async_add_executor_job(frame_storage.probe)
        except ServiceValidationError as err:
            raise ConfigEntryNotReady(str(err)) from err
        if entry.options is not options or entry.data.get(CONF_ROLE) != role or hass.is_stopping:
            raise ConfigEntryNotReady("Primary enrollment changed during cold admission")
        storage.require_startup_storage(hass)

    cap_gb = options.get(CONF_CACHE_CAP_GB, DEFAULT_CACHE_CAP_GB)
    interval = timedelta(minutes=float(options.get(CONF_SYNC_INTERVAL, DEFAULT_SYNC_INTERVAL_MIN)))
    if frame_storage is not None:
        internal_key = verify(
            f"Bearer {entry.data.get(CONF_INTERNAL_KEY, '')}", keys_from_options(options),
        )
        if internal_key is None or not internal_key.internal:
            raise ConfigEntryError("Enrolled Frame sync requires a valid internal Share key")
    client = _build_client(hass, entry, role)
    cache = FrameCache(
        CACHE_DIR, int(float(cap_gb) * _GIB), DEFAULT_THUMB_CAP_MB * _MIB,
        validate_storage=frame_storage.validate_cache if frame_storage is not None else None,
    )
    if storage is None:
        async_delete_legacy_issues(hass)
        await hass.async_add_executor_job(_prepare_replica, replica_path)
        if role == ROLE_PRIMARY:
            originals = primary_paths(options)[:2]
            await hass.async_add_executor_job(_make_dirs, list(originals))
            # Eviction also lists the folder above the sizes ("").
            cache.previews = await hass.async_add_executor_job(
                previews_allowed, cache.thumb_dir, *originals, ("", *PREVIEW_EDGES),
            )
            if not cache.previews:
                _LOGGER.warning("Library: no previews, because %s holds the Library or the Inbox", cache.thumb_dir)
        await _async_prepare_cache(hass, cache)
    elif frame_storage is not None:
        def prepare_outputs():
            frame_storage.validate_replica()
            _prepare_replica(replica_path)

        try:
            await async_settle(asyncio.get_running_loop().run_in_executor(None, prepare_outputs))
            if not await _async_prepare_cache(hass, cache):
                raise ConfigEntryNotReady("Frame cache is not writable")
        except (OSError, sqlite3.Error, ServiceValidationError) as err:
            raise ConfigEntryNotReady(f"Frame output initialization failed: {err}") from err

    frames: dict[str, FrameSyncView] = {}
    sync = LibrarySync(
        hass, replica_path, client, cache, lambda: list(frames.values()),
        validate_replica=frame_storage.validate_replica if frame_storage is not None else None,
        # No run before the Photos added event listens: see _start.
        defer_start=True,
    )
    if role == ROLE_CLIENT:
        integration = await async_get_integration(hass, DOMAIN)
        health = SourceHealth(hass, own_version=str(integration.version))
        entry.async_on_unload(async_dispatcher_connect(hass, SIGNAL_SYNC_STATUS, health.observe))
        entry.async_on_unload(async_dispatcher_connect(hass, SIGNAL_SYNC_STATUS, partial(_note_sync, hass)))
        entry.async_on_unload(partial(_note_sync, hass, None))

    primary: PrimaryState | None = None
    last_seen: LastSeen | None = None
    if role == ROLE_PRIMARY:
        library_dir, inbox_dir, thumbs_dir, export_dir = primary_paths(options)
        db_path = hass.config.path(DB_DIR, DB_FILE)
        await _async_check_media_folders(hass, entry, library_dir, inbox_dir)
        if storage is None:
            try:
                await hass.async_add_executor_job(prepare_library_database, db_path)
            except sqlite3.Error as err:
                raise ConfigEntryNotReady(f"Library database initialization failed: {err}") from err
        exporter_ref: list[ExportScheduler] = []

        def _on_library_change() -> None:
            # One change signal, two consumers: the loopback sync and the export.
            sync.request_run()
            for exporter in exporter_ref:
                exporter.async_request()

        primary = PrimaryState(
            db_path=db_path,
            library_dir=library_dir,
            inbox_dir=inbox_dir,
            thumbs_dir=thumbs_dir,
            export_dir=export_dir,
            keys=keys_from_options(options),
            watcher=RevisionWatcher(hass, db_path, _on_library_change),
        )
        if CONF_INBOX_COORDINATION_DIR in options:
            primary.inbox_coordination = InboxCoordination(hass, options[CONF_INBOX_COORDINATION_DIR])
        if storage is None or storage.has_recovery_pin("export_dir"):
            primary.exporter = ExportScheduler(hass, primary)
            exporter_ref.append(primary.exporter)
        if storage is None:
            last_seen = LastSeen(hass)
            await last_seen.async_load()

    # One list per Home Assistant: it outlives removing the library entry.
    saved_rotations = None
    if storage is None or frame_storage is not None:
        saved_rotations = SavedRotations(
            hass, validate_storage=frame_storage.validate_store if frame_storage is not None else None,
        )
        await saved_rotations.async_load()
    if frame_storage is not None and (
        entry.options is not options or entry.data.get(CONF_ROLE) != role or hass.is_stopping
    ):
        raise ConfigEntryNotReady("Primary enrollment changed during Frame output initialization")

    runtime = LibraryRuntime(
        role=role,
        replica_path=replica_path,
        cache=cache,
        sync=sync,
        primary=primary,
        client=client,
        frames=frames,
        last_seen=last_seen,
        snapshot=_snapshot(entry),
        saved_rotations=saved_rotations,
        frame_storage=frame_storage,
    )
    runtime.unsubs.append(sync.add_photo_tags_listener(partial(_note_photos, hass)))
    # A saved-list change (save, update, rename, delete) may change the label
    # of any frame on this box: tell every attached frame so its sensor and
    # index are rewritten. Removed at unload with the other unsubscribes.
    if saved_rotations is not None:
        runtime.unsubs.append(saved_rotations.async_add_listener(lambda: _saved_changed(hass, runtime)))
    if primary is not None:
        if storage is not None:
            primary.writer = PrimaryWriter(hass, entry, runtime, storage)
        runtime.focus = _focus_backfill(hass, entry, primary, frames)
        runtime.unsubs.append(lambda: _stop_focus(runtime))
        runtime.verified_artwork = VerifiedArtwork(hass, entry, runtime, primary)
        if primary.writer is not None:
            async def _stop_owned(_event=None):
                await _async_stop_enrolled(hass, runtime)

            # HA cancels background tasks before it fires the stop event.
            runtime.unsubs.append(hass.async_add_shutdown_job(HassJob(_stop_owned)))
            runtime.unsubs.append(hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, _stop_owned))
        elif primary.inbox_coordination is not None:
            runtime.unsubs.append(hass.bus.async_listen_once(
                EVENT_HOMEASSISTANT_STOP, primary.inbox_coordination.async_shutdown,
            ))
        if primary.writer is None and primary.exporter is not None:
            runtime.unsubs.append(hass.async_add_shutdown_job(HassJob(primary.exporter.async_stop)))
    entry.runtime_data = runtime
    data = hass.data.setdefault(DOMAIN, {})
    def _publish() -> None:
        data[LIBRARY_RUNTIME_KEY] = runtime
        if primary is not None:
            # Before the first sync: the loopback request needs the share API.
            data[SHARE_CONTEXT_KEY] = _share_context(primary, last_seen)

    if frame_storage is None:
        _publish()

    def _start_metadata() -> None:
        backfill = hass.async_create_background_task(
            async_backfill(hass, primary), f"{DOMAIN} thumbnail backfill",
        )
        runtime.backfill_task = backfill
        runtime.unsubs.append(backfill.cancel)
        _restart_focus(hass, entry, runtime)

    async def _start(_hass: HomeAssistant) -> None:
        # Once Home Assistant runs: during boot the loopback port is not open
        # yet, and a failed first run would wait a whole interval.
        if entry.runtime_data is not runtime or runtime.retiring or hass.is_stopping:
            return
        runtime.unsubs.append(sync.async_start(interval))
        # Both roles pair their own TVs: offer the ones found on the network
        # (a TV heard before the library existed was not offered). Unload
        # cancels the scan.
        offer = hass.async_create_background_task(
            async_offer_tvs(hass), f"{DOMAIN} offer discovered TVs"
        )
        runtime.discovery_task = offer
        runtime.unsubs.append(offer.cancel)
        if primary is not None:
            unsubscribe = primary.watcher.async_start()
            if storage is None:
                runtime.unsubs.append(unsubscribe)
            else:
                runtime.stop_watcher = unsubscribe
        if primary is not None and storage is None:
            if primary.exporter is not None:
                runtime.unsubs.append(primary.exporter.async_start())
            if primary.inbox_coordination is not None:
                runtime.unsubs.append(_start_hold_checks(hass, entry, primary))
            _start_metadata()

    async def _start_enrolled(_hass: HomeAssistant) -> None:
        # A started HA can schedule this before the entry finishes setup.
        async with entry.setup_lock:
            if (entry.state is not ConfigEntryState.LOADED or entry.runtime_data is not runtime
                    or runtime.retiring or hass.is_stopping):
                return
            if primary.exporter is not None:
                runtime.unsubs.append(primary.exporter.async_start())
                runtime.unsubs.append(async_dispatcher_connect(
                    hass, SIGNAL_VERIFIED_ARTWORK_EXPORT_REQUIRED, _request_verified_export,
                ))
            _start_metadata()
            if frame_storage is not None:
                await _start(_hass)

    @callback
    def _request_verified_export(entry_id, generation) -> None:
        if (entry_id == entry.entry_id and generation[0] == storage.enrollment
                and entry.runtime_data is runtime and not runtime.retiring and not hass.is_stopping):
            primary.exporter.async_request()

    entry.async_on_unload(entry.add_update_listener(_async_library_updated))
    try:
        await hass.config_entries.async_forward_entry_setups(entry, LIBRARY_PLATFORMS)
    except BaseException:
        await _async_teardown(hass, entry, runtime)
        raise
    if frame_storage is not None:
        if runtime.retiring or hass.is_stopping:
            await _async_teardown(hass, entry, runtime)
            raise ConfigEntryNotReady("Frame runtime stopped during platform startup")
        _publish()
    # Registered after the platforms: a running Home Assistant starts the sync
    # at once. If the event platform failed, HA logged it and the sync still runs.
    runtime.unsubs.append(async_at_started(hass, _start if storage is None else _start_enrolled))

    # Frames set up before the library failed as not ready, and loaded frames
    # may hold an old runtime: set each of those up again once. A frame that
    # already attached to this runtime (it set up during the await above) is
    # left alone.
    if storage is None or frame_storage is not None:
        _reload_detached_frames(hass, runtime, include_retry=True)
    # HA also calls unload callbacks on setup failure. Keep both repairs on retry.
    if primary is not None:
        entry.async_on_unload(lambda: ir.async_delete_issue(hass, DOMAIN, ISSUE_OVERLAPPING_FOLDERS))
    entry.async_on_unload(lambda: async_delete_cache_issue(hass))
    return True


def _focus_backfill(
    hass: HomeAssistant,
    entry: ConfigEntry,
    primary: PrimaryState,
    frames: dict[str, FrameSyncView],
) -> FocusBackfill:
    """The primary's smart-crop back-fill, using the library's AI settings."""

    def _analyzer():
        from .curator import ContentCurator

        return ContentCurator(hass, entry, None)._build_analyzer()

    def _status(status) -> None:
        async_dispatcher_send(hass, SIGNAL_FOCUS_STATUS, status)

    def _window_names() -> list[str]:
        # The frames' TV and HA windows: these get their box before re-upload.
        return needed_set([(view.playlist(), view.windows()) for view in frames.values()])

    return FocusBackfill(
        hass, primary.db_path, _analyzer, on_status=_status, priority=_window_names,
        primary=primary if primary.writer is not None else None, settings=lambda: _focus_settings(entry),
    )


def _focus_settings(entry: ConfigEntry) -> tuple:
    """The options the back-fill depends on; a change restarts it."""
    options = entry.options
    return (
        options.get(CONF_FOCUS_BACKFILL, DEFAULT_FOCUS_BACKFILL),
        options.get(CONF_AI_PROVIDER),
        options.get(CONF_GEMINI_API_KEY),
        options.get(CONF_GEMINI_MODEL),
        options.get(CONF_AI_MODEL),
    )


def _stop_focus(runtime: LibraryRuntime) -> None:
    task, runtime.focus_task = runtime.focus_task, None
    if task is not None:
        task.cancel()


@callback
def _restart_focus(hass: HomeAssistant, entry: ConfigEntry, runtime: LibraryRuntime) -> None:
    """(Re)start the back-fill with the current options, or report it off."""
    focus = runtime.focus
    if focus is None or runtime.backfill_task is None or runtime.retiring:
        return
    _stop_focus(runtime)
    runtime.focus_settings = _focus_settings(entry)
    if not entry.options.get(CONF_FOCUS_BACKFILL, DEFAULT_FOCUS_BACKFILL):
        focus._publish(state="disabled", last_error=None)
        return
    runtime.focus_task = hass.async_create_background_task(
        focus.run(), f"{DOMAIN} smart crop back-fill"
    )


def _attached(frame: ConfigEntry, runtime: LibraryRuntime | None) -> bool:
    """True when a loaded frame's runtime uses ``runtime`` as its library."""
    frame_runtime = getattr(getattr(frame, "runtime_data", None), "frame", None)
    return runtime is not None and getattr(frame_runtime, "library", None) is runtime


@callback
def _saved_changed(hass: HomeAssistant, runtime: LibraryRuntime) -> None:
    """Tell every loaded frame attached to ``runtime`` that the saved list changed."""
    from .targets import loaded_frame_targets

    for target in loaded_frame_targets(hass):
        if _attached(target.entry, runtime) and target.runtime.frame is not None:
            target.runtime.frame.saved_changed()


@callback
def _reload_detached_frames(
    hass: HomeAssistant, runtime: LibraryRuntime | None, include_retry: bool
) -> None:
    for frame in frame_entries(hass):
        if frame.state is ConfigEntryState.SETUP_RETRY and include_retry:
            hass.config_entries.async_schedule_reload(frame.entry_id)
        elif frame.state is ConfigEntryState.LOADED and not _attached(frame, runtime):
            hass.config_entries.async_schedule_reload(frame.entry_id)


async def _async_teardown(hass: HomeAssistant, entry: ConfigEntry, runtime: LibraryRuntime) -> None:
    """Stop the sync and the primary's duties and drop the runtime."""
    runtime.retiring = True
    enrolled = runtime.primary is not None and runtime.primary.writer is not None
    try:
        if enrolled:
            await _async_stop_enrolled(hass, runtime)
        elif runtime.primary is not None:
            if runtime.primary.exporter is not None:
                await runtime.primary.exporter.async_stop()
            if runtime.primary.inbox_coordination is not None:
                await runtime.primary.inbox_coordination.async_shutdown()
        if runtime.verified_artwork is not None:
            # Let an admitted lease settle before dropping the runtime.
            async with curator_lock(hass):
                pass
    finally:
        while runtime.unsubs:
            runtime.unsubs.pop()()
        if not enrolled:
            await runtime.sync.async_stop()
        data = hass.data.get(DOMAIN, {})
        if data.get(LIBRARY_RUNTIME_KEY) is runtime:
            data.pop(LIBRARY_RUNTIME_KEY)
            if runtime.primary is not None:
                data.pop(SHARE_CONTEXT_KEY, None)
        entry.runtime_data = None


async def _async_stop_enrolled(hass, runtime):
    """Reject new work and settle this runtime even if HA skips entry unload."""
    runtime.retiring = True

    errors = []

    async def settle(*jobs, cancelled_ok=False):
        for result in await asyncio.gather(*jobs, return_exceptions=True):
            if isinstance(result, asyncio.CancelledError) and cancelled_ok:
                continue
            if isinstance(result, BaseException):
                errors.append(result)

    async def stop_metadata():
        tasks = tuple(task for task in (runtime.backfill_task, runtime.focus_task) if task is not None)
        for task in tasks:
            if not task.cancelling():
                task.cancel()
        await settle(*tasks, cancelled_ok=True)

    async def drain_writer_then_metadata():
        # Retirement blocks new writes. Do not cancel a backfill task while
        # it still owns an admitted write and must verify and publish ready.
        await settle(runtime.primary.writer.async_shutdown())
        await stop_metadata()

    async def drain_frames():
        if runtime.stop_watcher is not None:
            try:
                runtime.stop_watcher()
            except Exception as err:
                errors.append(err)
        if runtime.discovery_task is not None:
            runtime.discovery_task.cancel()
            await settle(runtime.discovery_task, cancelled_ok=True)
        await settle(runtime.sync.async_stop())
        if runtime.frame_storage is not None:
            await settle(runtime.saved_rotations.async_stop())
            # Retirement prevents new setup owners. Each owner includes rollback.
            await settle(*runtime.frame_setups, cancelled_ok=True)
            from . import _async_quiesce_frame

            attached = [
                entry.runtime_data for entry in frame_entries(hass) if _attached(entry, runtime)
            ]
            await settle(*(_async_quiesce_frame(frame) for frame in attached))

    async def stop():
        jobs = [drain_writer_then_metadata(), drain_frames()]
        if runtime.primary.exporter is not None:
            jobs.append(runtime.primary.exporter.async_stop())
        await settle(*jobs)
        await settle(runtime.cache.async_stop(), runtime.primary.digest_cache.async_close())
        if errors:
            primary, *secondary = errors
            for err in secondary:
                primary.add_note(f"Additional Library shutdown failure: {err!r}")
            raise primary

    if runtime.stop_task is None:
        runtime.stop_task = asyncio.create_task(stop())
    await async_settle(runtime.stop_task)


async def async_unload_library(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Stop the sync and the primary's duties and drop the runtime."""
    runtime: LibraryRuntime | None = entry.runtime_data
    if runtime is None:
        return True
    if not await hass.config_entries.async_unload_platforms(entry, LIBRARY_PLATFORMS):
        return False
    await _async_teardown(hass, entry, runtime)
    # Loaded frames hold this runtime: set them up again, so they wait (not
    # ready) until the library is back and then attach to the new runtime.
    # Decided once the entry's setup lock is free: when this unload is half
    # of a reload, the setup that follows reloads them instead, so each frame
    # is reloaded once per library reload.
    if not hass.is_stopping:
        hass.async_create_task(
            _async_reload_frames_after_unload(hass, entry),
            f"{DOMAIN} frame reloads after library unload",
        )
    return True


async def _async_reload_frames_after_unload(hass: HomeAssistant, entry: ConfigEntry) -> None:
    async with entry.setup_lock:
        pass
    if hass.is_stopping or entry.state is ConfigEntryState.LOADED:
        # Reloaded: the new setup already set the detached frames up again.
        return
    _reload_detached_frames(hass, None, include_retry=False)


async def _async_library_updated(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Apply key changes in place; reload for anything else."""
    runtime: LibraryRuntime | None = entry.runtime_data
    if runtime is None:
        return
    primary = runtime.primary
    data = hass.data.get(DOMAIN, {})
    if sender := data.get(ALERT_SENDER_KEY):
        sender.async_options_changed()  # the phones or the new-photo switch
    context = data.get(SHARE_CONTEXT_KEY)
    if _snapshot(entry) != runtime.snapshot:
        if runtime.frame_storage is not None:
            runtime.retiring = True
        if primary is not None and context is not None and context.enrolled and context.primary is primary:
            primary.digest_cache.revoke_authority()
            data.pop(SHARE_CONTEXT_KEY, None)
        hass.config_entries.async_schedule_reload(entry.entry_id)
        return
    if primary is None:
        return
    if runtime.focus is not None and _focus_settings(entry) != runtime.focus_settings:
        _restart_focus(hass, entry, runtime)
    keys = keys_from_options(entry.options)
    removed = {key.key_id for key in primary.keys} - {key.key_id for key in keys}
    primary.keys = keys
    if context is not None and context.keys != keys:
        # Revocation applies to the very next request.
        if context.enrolled:
            primary.digest_cache.revoke_authority()
        data[SHARE_CONTEXT_KEY] = dataclasses.replace(context, keys=list(keys))
    if runtime.last_seen is not None:
        for key_id in removed:
            runtime.last_seen.remove(key_id)
