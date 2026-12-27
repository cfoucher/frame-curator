"""Async wrapper for samsungtvws client used by the integration.

This wrapper encapsulates connection, pairing (token), DUID retrieval,
and basic Art Mode controls in async methods compatible with Home Assistant.
"""

from __future__ import annotations

import asyncio
import logging
import os
import socket as _socket
import sqlite3
from collections.abc import Callable
from contextlib import contextmanager
from datetime import datetime
from math import ceil
from pathlib import Path
from time import monotonic, sleep
from typing import TYPE_CHECKING, Any

from homeassistant.core import callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from . import crop as crop_mod
from . import frame_store, io_abort, library_db
from .async_settlement import async_executor_job, async_settle, async_thread_job
from .cache import CACHE_DIR
from .cache import check_name as check_cache_name
from .const import CLIENT_NAME, DEFAULT_LIBRARY_DIR, DOMAIN
from .database import sqlite_connection, sqlite_readonly
from .file_access import (
    UnsafeLocalPathError,
    ensure_allowed_local_path,
    image_content_type,
    is_local_media_identifier,
    media_identifier,
    resolve_upload_source,
)
from .health import FrameHealth
from .image_access import UnsafeImageError
from .log_safety import artwork_source_for_log
from .preview_deadline import bound_preview_reads
from .primary_writer import PURGE_REFUSAL, UNLINK_REFUSAL, refuse_uncovered_write, validate_frame_write_path
from .rules import normalize_tag

if TYPE_CHECKING:
    from homeassistant.config_entries import ConfigEntry
    from homeassistant.core import HomeAssistant

# Suppress local HTTPS cert warnings from TV endpoints during pairing/info calls
try:  # pragma: no cover - best-effort suppression
    import urllib3  # type: ignore

    urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
except Exception:
    pass

_LOGGER = logging.getLogger(__name__)

# async_track_art: keep the stored crop fingerprint (a plain select re-tracks).
_KEEP: Any = object()

CONNECTION_ATTEMPT_TIMEOUT_SECONDS = 10
# The tokenless REST endpoint only has to answer, so it gets a shorter
# budget than a full authenticated websocket handshake.
REACHABILITY_PROBE_TIMEOUT_SECONDS = 5
# frameart-wake-patch: wait for a settled TV before the first websocket.
WAKE_WAIT_SECONDS = 45
WAKE_SETTLE_SECONDS = 5
WAKE_POLL_SECONDS = 5
ART_OPERATION_TIMEOUT_SECONDS = 15
# After a timed-out TV worker's connections are closed, how long its caller
# (and the Art lock) waits for the thread to return before abandoning it. An
# operation therefore holds the lock at most its timeout plus this.
ABORT_DRAIN_SECONDS = ART_OPERATION_TIMEOUT_SECONDS
# Upload fault mitigations: write D2D bytes in bounded chunks and give the
# write side a brief graceful close before tearing the socket down.
UPLOAD_CHUNK_BYTES = 64 * 1024
UPLOAD_CLOSE_GRACE_SECONDS = 0.05
# After repeated upload timeouts, pause uploads instead of hanging each cycle.
UPLOAD_BREAKER_THRESHOLD = 2
UPLOAD_BREAKER_BASE_SECONDS = 15 * 60
UPLOAD_BREAKER_MAX_SECONDS = 6 * 60 * 60
ART_PREVIEW_CACHE_SECONDS = 5
ART_LIBRARY_SCHEMA_VERSION = 1


def _local_art_path_for_media_id(conn, media_id: str) -> str | None:
    """Resolve an opaque local-art ID through the tracked database records."""
    if not is_local_media_identifier(media_id):
        return None
    rows = conn.execute("SELECT file_path FROM local_art").fetchall()
    return next(
        (file_path for (file_path,) in rows if media_identifier(file_path) == media_id),
        None,
    )


def _canonical_source_identity(hass: HomeAssistant, source: str) -> str:
    """Return a stable identity for harmless aliases of one artwork source."""
    import posixpath
    from urllib.parse import urlsplit, urlunsplit

    parsed = urlsplit(source)
    scheme = parsed.scheme.lower()
    if scheme in ("http", "https"):
        hostname = (parsed.hostname or "").lower()
        if ":" in hostname:
            hostname = f"[{hostname}]"
        port = parsed.port
        if port and not (
            (scheme == "http" and port == 80)
            or (scheme == "https" and port == 443)
        ):
            hostname = f"{hostname}:{port}"
        path = posixpath.normpath(parsed.path or "/")
        if parsed.path.endswith("/") and not path.endswith("/"):
            path += "/"
        return urlunsplit((scheme, hostname, path, parsed.query, ""))
    try:
        return str(resolve_upload_source(hass, source))
    except UnsafeLocalPathError:
        return os.path.realpath(os.path.expanduser(source))


class ArtworkDecodeError(ValueError):
    """An image could not be decoded or preprocessed (a local file problem)."""


class LocalArtConflictError(FileExistsError):
    """An import conflicts with a registered library path or name."""


def _store_local_art(
    conn, file_path, tags, description, width, height, file_size, focus,
    *, specified_tags, ai_succeeded, insert_only,
):
    """Store the import metadata in the caller's transaction."""
    now = datetime.now().isoformat()
    if ai_succeeded is None:
        tagged_at = library_db.legacy_ai_tagged_at(tags, description, None, now)
    else:
        tagged_at = now if ai_succeeded else None
    ai_tags = (tags or "") if ai_succeeded is not False else ""
    specified = ",".join(dict.fromkeys(
        tag for part in specified_tags.split(",") if (tag := normalize_tag(part))
    ))
    insert = "INSERT" if insert_only else "INSERT OR REPLACE"
    on_conflict = "ON CONFLICT DO NOTHING" if insert_only else ""
    cursor = conn.execute(
        f"""
        {insert} INTO local_art
        (file_path, tags, specified_tags, ai_tags, ai_tagged_at,
         description, processed_at, width, height, file_size, focus)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        {on_conflict}
        """,
        (
            file_path, library_db.combine_tags(specified, ai_tags), specified, ai_tags,
            tagged_at, description, now, width, height, file_size, crop_mod.dump_focus(focus),
        ),
    )
    if insert_only:
        if not cursor.rowcount:
            raise LocalArtConflictError("A library entry with this path or name already exists")
        # The AFTER INSERT trigger can leave name NULL on a basename
        # collision. The caller rolls back the row and its revision.
        row = conn.execute("SELECT name FROM local_art WHERE rowid=?", (cursor.lastrowid,)).fetchone()
        if row is None or not row[0]:
            raise LocalArtConflictError("The library name is already registered")


class AuthenticationRejectedError(Exception):
    """Raised when the TV explicitly rejects the persisted identity."""


class DeviceUnavailableError(ConnectionError):
    """Raised when startup validation cannot reach a usable TV endpoint."""

    # A status read got no data, but the TV did answer on the Art channel.
    tv_replied = False


class TvOperationAborted(TimeoutError):
    """A TV operation was stopped by a connection reset or an unload."""


class UploadTimeoutError(TimeoutError):
    """An upload attempt timed out; the TV may still hold the bytes."""


class UploadCircuitOpen(HomeAssistantError):
    """Uploads are paused after repeated timeouts."""


class _ChunkedSocket:
    """Socket proxy used for uploads: bounded writes and a graceful half-close."""

    def __init__(
        self,
        sock,
        *,
        chunk_size: int = UPLOAD_CHUNK_BYTES,
        close_grace: float = UPLOAD_CLOSE_GRACE_SECONDS,
    ) -> None:
        self._sock = sock
        self._chunk_size = max(1, int(chunk_size))
        self._close_grace = max(0.0, float(close_grace))
        self._closed = False

    def sendall(self, data, *args, **kwargs) -> None:
        view = memoryview(data)
        for start in range(0, len(view), self._chunk_size):
            self._sock.sendall(view[start : start + self._chunk_size], *args, **kwargs)

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            self._sock.shutdown(_socket.SHUT_WR)
        except OSError:
            pass
        if self._close_grace:
            sleep(self._close_grace)
        self._sock.close()

    def __getattr__(self, name: str):
        return getattr(self._sock, name)


def _wrap_upload_socket(art) -> None:
    """Make the art client's upload D2D sockets write in chunks."""
    open_d2d = getattr(art, "_open_d2d_socket", None)
    if not callable(open_d2d):
        return

    def _open_chunked(conn_info, _open=open_d2d):
        return _ChunkedSocket(_open(conn_info))

    art._open_d2d_socket = _open_chunked


# The card shows this text as is (2.1.0).
TV_ASLEEP_MESSAGE = "The TV is asleep or off the network"


class TvAsleepError(HomeAssistantError):
    """A TV action while the TV has not answered (asleep or off the network)."""

    def __init__(self, message: str = TV_ASLEEP_MESSAGE) -> None:
        super().__init__(message)


class TvResetError(HomeAssistantError):
    """A verified TV call stopped by Reset TV connection or an unload (2.1.1)."""


class _ActiveOp:
    """One in-flight TV worker: its connections and its caller's give-up signal."""

    def __init__(self, name: str) -> None:
        self.name = name
        self.abort = io_abort.IoAbort(name)
        self.giveup = asyncio.Event()
        self.started = monotonic()


def _discard_worker_result(worker: asyncio.Task) -> None:
    """Retrieve an aborted worker's outcome; its result is never used."""
    if not worker.cancelled():
        _LOGGER.debug("Aborted TV worker ended with: %r", worker.exception())


# Suffixes of third-party timeout types. ``samsungtvws`` raises
# ``WebSocketTimeoutException``, which is not a :class:`TimeoutError` subclass,
# and the library's exception types are not imported here — so they are matched
# structurally, as the ``UnauthorizedError`` check in
# :meth:`SamsungFrameClient.async_connect_and_pair` already is. Suffixes rather
# than a substring, so an unrelated name that merely contains "timeout" cannot
# be mistaken for one.
_TIMEOUT_TYPE_SUFFIXES = ("TimeoutError", "TimeoutException")
# Match the SDK types by name because samsungtvws is imported lazily.
_TRANSPORT_TYPE_NAMES = frozenset({"WebSocketException", "ConnectionFailure"})


def is_tv_transport_error(err: BaseException) -> bool:
    """Classify TV calls only: local file and decode errors can also be OSErrors."""
    return isinstance(err, OSError) or any(
        base.__name__ in _TRANSPORT_TYPE_NAMES for base in type(err).__mro__
    )


def _is_error_reply(err: BaseException) -> bool:
    """samsungtvws raises ResponseError for a reply, so the channel works."""
    return any(base.__name__ == "ResponseError" for base in type(err).__mro__)


def _is_command_transport_error(err: Exception) -> bool:
    """A deliberate reset does not represent a failed TV command."""
    return not isinstance(err, TvOperationAborted) and is_tv_transport_error(err)


def _is_timeout(err: BaseException | None) -> bool:
    """Whether ``err`` represents an operation that hung rather than failed.

    The distinction matters because a hang against a reachable TV is the
    on-screen approval dialog, while an error is a genuine failure. Checks the
    whole MRO so a library's own subclass of its timeout type still matches.
    """
    if err is None:
        return False
    if isinstance(err, TimeoutError):
        return True
    return any(
        base.__name__.endswith(_TIMEOUT_TYPE_SUFFIXES) for base in type(err).__mro__
    )


def _rest_power(info: Any) -> tuple[bool, bool | None]:
    """Return the permissive wake gate result and explicit power evidence."""
    device = info.get("device") if isinstance(info, dict) else None
    if not isinstance(device, dict) or not device:
        return False, None
    state = str(device.get("PowerState", "")).strip().lower()
    awake = True if state == "on" else False if state in ("off", "standby") else None
    return state in ("", "on"), awake


def _is_channel_timeout_response(err: BaseException) -> bool:
    """Return whether samsungtvws reported the channel-timeout event."""
    if type(err).__name__ != "ConnectionFailure" or not err.args:
        return False
    response = err.args[0]
    return isinstance(response, dict) and response.get("event") == "ms.channel.timeOut"


class PairingTimeoutError(AuthenticationRejectedError):
    """Backward-compatible name for the former setup authentication error."""


class SamsungFrameClient:
    """Thin async client facade for Samsung TV WS API."""

    def __init__(self, hass: HomeAssistant, host: str, token: str | None = None, token_file_path: str | None = None, port: int | None = None) -> None:
        self.hass = hass
        self.health = FrameHealth()
        self._host = host
        self._token = token
        self._connected = False
        self._duid: str | None = None
        self._client_name = CLIENT_NAME
        self._token_file_path = token_file_path
        self._port: int | None = port
        # The tokenless Art channel can use a different WS port than the
        # authenticated remote channel on newer Frame firmware.
        self._art_port: int | None = None
        # Serialize art channel operations to avoid contention (upload vs set_artmode, etc.)
        # A reset (button or unload) can free it from a stuck holder.
        self._art_lock = io_abort.RecoverableLock()
        # In-flight TV workers, so a reset or unload can abort their I/O.
        self._active_ops: set[_ActiveOp] = set()
        self._closing = False
        # DB path (set on demand by caller)
        self._db_path: str | None = None
        self._local_db_path: str | None = None
        self._local_db_read_only = False
        self._db_write_job = async_thread_job
        self._db_schema_lock = asyncio.Lock()
        self._ready_frame_schemas: set[str] = set()
        self._ready_local_schemas: set[str] = set()
        self._frame_generation: int | None = None
        # Loop-safe callback to persist a refreshed token (set by the integration)
        self._token_persister = None
        # Image preprocessing preference: "crop" (center-crop) or "fit" (letterbox)
        self._resize_mode = crop_mod.MODE_SMART
        # Directories whose uploads are library items (see frame_store.upload_name).
        self._name_dirs: list[str] = [str(CACHE_DIR), DEFAULT_LIBRARY_DIR]
        self._name_roots: tuple[str, ...] | None = None
        # The frame cache: since 2.0 every library upload comes from here.
        self._cache_dir: Path = CACHE_DIR
        # 2.1.0: the entry sets up without the TV. True once the startup
        # handshake has finished; listeners run then (entities, the frame).
        self._tv_ready = False
        self._art_handshake_failed = False
        self._poll_probe: asyncio.Task[None] | None = None
        self._connection_listeners: list = []
        # Upload circuit breaker: per client instance, resets on reload.
        self._upload_failures = 0
        self._upload_paused_until = 0.0

    @property
    def tv_ready(self) -> bool:
        """True once the TV has answered the startup handshake."""
        return self._tv_ready

    def add_connection_listener(self, callback):
        """Call ``callback()`` (in the event loop) when the handshake finishes.

        Returns a function that removes it.
        """
        self._connection_listeners.append(callback)

        def _remove() -> None:
            if callback in self._connection_listeners:
                self._connection_listeners.remove(callback)

        return _remove

    def _notify_connected(self) -> None:
        for listener in list(self._connection_listeners):
            try:
                listener()
            except Exception:  # noqa: BLE001 - one listener must not stop the rest
                _LOGGER.exception("TV connection listener failed")

    def set_cache_dir(self, directory: str | os.PathLike[str]) -> None:
        """Set the frame cache directory that previews read uploaded files from."""
        self._cache_dir = Path(directory)

    def set_name_dirs(self, dirs: list[str]) -> None:
        """Set the frame cache and legacy library directories (library-named uploads)."""
        self._name_dirs = [str(directory) for directory in dirs if directory]
        self._name_roots = None

    def _roots(self) -> tuple[str, ...]:
        """Blocking: the resolved name roots, computed once."""
        if self._name_roots is None:
            self._name_roots = frame_store.name_roots(self._name_dirs)
        return self._name_roots

    def set_db_path(self, path: str) -> None:
        self._db_path = path
        if self._local_db_path is None:
            self._local_db_path = path

    def set_local_db_path(self, path: str, *, read_only: bool = False) -> None:
        """Set the shared local-art metadata database path."""
        self._local_db_path = path
        self._local_db_read_only = read_only

    @property
    def local_db_path(self) -> str | None:
        """Return the local-art database selected for this client."""
        return self._local_db_path

    def set_frame_writer(self, submit, generation: int) -> None:
        """Use the loaded frame's serialized executor for client-side DB writes."""
        self._db_write_job = submit
        self._frame_generation = generation

    def set_resize_mode(self, mode: str) -> None:
        """Set image fit: 'smart' (subject-aware), 'crop' (centre) or 'fit' (black bars)."""
        mode = str(mode).lower()
        self._resize_mode = mode if mode in crop_mod.MODES else crop_mod.MODE_SMART

    @property
    def resize_mode(self) -> str:
        return self._resize_mode

    @property
    def uploads_paused(self) -> bool:
        """True while the upload circuit breaker is open."""
        return monotonic() < self._upload_paused_until

    @property
    def upload_cooldown_remaining(self) -> float:
        """Seconds until the next upload probe is allowed."""
        return max(0.0, self._upload_paused_until - monotonic())

    def _check_upload_breaker(self) -> None:
        remaining = self.upload_cooldown_remaining
        if remaining:
            raise UploadCircuitOpen(
                f"uploads paused after repeated timeouts ({remaining:.0f} s left)"
            )

    def _record_upload_timeout(self, *, report: bool = True) -> float:
        """Count one timeout; return the new pause length in seconds (0 = closed).

        ``report`` False: the breaker counts it, the TV's health does not.
        """
        self._upload_failures += 1
        if self._upload_failures < UPLOAD_BREAKER_THRESHOLD:
            if report:
                self.health.upload("timeout")
            return 0.0
        exponent = min(self._upload_failures - UPLOAD_BREAKER_THRESHOLD, 20)
        delay = min(
            UPLOAD_BREAKER_BASE_SECONDS * (2**exponent),
            UPLOAD_BREAKER_MAX_SECONDS,
        )
        self._upload_paused_until = monotonic() + delay
        if report:
            self.health.upload("paused")
        return delay

    def _reset_upload_breaker(self) -> None:
        self._upload_failures = 0
        self._upload_paused_until = 0.0

    def set_token_persister(self, persister) -> None:
        """Register a callback used to persist a refreshed token.

        The callback is invoked from worker threads, so it must be loop-safe
        (the integration schedules the config-entry update via
        ``loop.call_soon_threadsafe``).
        """
        self._token_persister = persister

    def _make_tv(
        self,
        port: int | None = None,
        timeout: float | None = None,
    ):
        """Create a sync SamsungTVWS parent with our stable remote identity.

        The remote-control channel ties authorization to the (name, token)
        pair. Connecting there without them — or under a different name — can
        make the TV treat us as a new device and show the approval dialog
        again. The separate Art App child is deliberately made tokenless by
        :meth:`_make_art`.
        """
        from samsungtvws import SamsungTVWS  # type: ignore

        kwargs = {
            "port": port or self._port or 8002,
            "name": self._client_name,
        }
        if self._token:
            kwargs["token"] = self._token
        if timeout is not None:
            kwargs["timeout"] = timeout
        abort = io_abort.current()
        if abort is not None:
            # A late worker of an aborted operation opens nothing new.
            abort.check()
            # Reach the websocket during open()'s startup loop too.
            io_abort.hook_sdk_connect()
            return abort.track(SamsungTVWS(self._host, **kwargs))
        return SamsungTVWS(self._host, **kwargs)

    def _make_art(self, tv, *, port: int | None = None):
        """Create the TV's separate, unauthenticated Art App connection.

        The remote-control websocket uses the persisted token to authenticate
        Home Assistant. Samsung's ``com.samsung.art-app`` channel is separate
        and does not use that token. Some newer Frame firmware stalls the Art
        handshake when the remote-control token is included, so remove both
        token sources before the child opens its socket.
        """
        art = tv.art()
        selected_port = port if port is not None else self._art_port
        if selected_port is not None:
            art.port = selected_port
        for attribute in ("token", "token_file"):
            try:
                if hasattr(art, attribute):
                    setattr(art, attribute, None)
            except Exception:  # noqa: BLE001
                _LOGGER.debug(
                    "Could not clear %s on Art client for host=%s",
                    attribute,
                    self._host,
                    exc_info=True,
                )
        abort = io_abort.current()
        if abort is not None:
            abort.check()
            abort.track(art)
            # Thumbnails arrive on a separate D2D socket; an abort closes it too.
            open_d2d = getattr(art, "_open_d2d_socket", None)
            if callable(open_d2d):
                def _open_tracked(conn_info, _open=open_d2d):
                    abort.check()
                    return abort.track(_open(conn_info))

                art._open_d2d_socket = _open_tracked
        return art

    @staticmethod
    async def _wait_worker(worker: asyncio.Task, giveup: asyncio.Event, timeout: float) -> bool:
        """Wait for ``worker`` up to ``timeout``; False on timeout or give-up."""
        if worker.done():
            return True
        if giveup.is_set():
            return False
        stop = asyncio.create_task(giveup.wait())
        try:
            # asyncio.wait never cancels the worker; wait_for only bounds it.
            await asyncio.wait_for(
                asyncio.wait({worker, stop}, return_when=asyncio.FIRST_COMPLETED),
                timeout,
            )
        except TimeoutError:
            pass
        finally:
            stop.cancel()
        return worker.done()

    async def _async_run_blocking_contained(self, fn, timeout: float, *, name: str | None = None):
        """Run sync TV I/O in a thread; it can never hold its caller forever.

        ``asyncio.to_thread`` cannot stop an in-flight socket call, and socket
        timeouts bound silence, not total time. On timeout (or cancellation, or
        a reset) the worker's connections are shut down (``io_abort``), which
        makes its blocked call return; the worker is then drained for at most
        ``ABORT_DRAIN_SECONDS`` so the next operation normally does not overlap
        it. A worker still running after that is abandoned with a warning: the
        caller raises, its lock is released, and the late result is discarded.
        """
        op = _ActiveOp(name or getattr(fn, "__qualname__", "TV operation"))
        if self._closing:
            raise TvOperationAborted(f"{op.name}: the TV connection is closed")
        if self._art_lock.stale():
            # A reset took the Art lock back from this caller: it may hold the
            # lock no longer, so it must not start TV I/O beside the new holder.
            raise TvOperationAborted(f"{op.name}: the TV connection was reset")
        self._active_ops.add(op)
        token = io_abort.CURRENT.set(op.abort)
        try:
            worker = asyncio.create_task(asyncio.to_thread(fn))
        finally:
            io_abort.CURRENT.reset(token)
        try:
            try:
                finished = await self._wait_worker(worker, op.giveup, timeout)
            except asyncio.CancelledError:
                await self._stop_worker(op, worker, "cancelled")
                raise
            if finished:
                return worker.result()
            reason = "reset" if op.giveup.is_set() else "timed out"
            await self._stop_worker(op, worker, reason)
            if reason == "reset":
                raise TvOperationAborted(f"{op.name} was aborted by a connection reset")
            raise TimeoutError(f"{op.name} timed out after {timeout} s")
        finally:
            self._active_ops.discard(op)

    async def _stop_worker(self, op: _ActiveOp, worker: asyncio.Task, reason: str) -> None:
        """Abort the worker's I/O, drain it briefly, then let the caller go."""
        op.abort.abort()
        if not worker.done():
            drain = 0.0 if op.giveup.is_set() else ABORT_DRAIN_SECONDS
            try:
                await asyncio.shield(self._wait_worker(worker, op.giveup, drain))
            except asyncio.CancelledError:
                pass
        if worker.done():
            _discard_worker_result(worker)
            _LOGGER.debug(
                "TV operation %s on %s %s after %.1f s; its I/O was aborted",
                op.name,
                self._host,
                reason,
                monotonic() - op.started,
            )
            return
        held_since = self._art_lock.held_since
        _LOGGER.warning(
            "TV operation %s on %s %s and did not stop within %.0f s after its "
            "connections were closed; releasing the Art lock after %.1f s (held "
            "for %.1f s). Its late result will be discarded",
            op.name,
            self._host,
            reason,
            ABORT_DRAIN_SECONDS,
            monotonic() - op.started,
            monotonic() - held_since if held_since is not None else 0.0,
        )
        worker.add_done_callback(_discard_worker_result)

    async def async_reset_connection(self, *, close: bool = False) -> bool:
        """Abort in-flight TV operations and free the Art lock, without a reload.

        Every running operation's connections are shut down and its caller is
        released at once. A holder that still has not let go of the Art lock
        after a short grace period is forced off it. ``close`` (unload) also
        refuses every later operation. Returns True when anything was aborted.
        """
        if close:
            self._closing = True
        probe = self._cancel_poll_probe()
        ops = list(self._active_ops)
        for op in ops:
            op.abort.abort()
            op.giveup.set()
        self._drop_art_preview_cache()
        stuck_since = self._art_lock.held_since
        forced = False
        if stuck_since is not None:
            # The current holder may start no further TV I/O, even one its
            # error handling would otherwise go on to after the aborted call.
            self._art_lock.revoke()
            for _ in range(20):
                if self._art_lock.held_since != stuck_since:
                    break
                await asyncio.sleep(0.05)
            if self._art_lock.held_since == stuck_since and self._art_lock.force_release():
                forced = True
                _LOGGER.warning(
                    "TV connection reset on %s: the Art lock was held for %.1f s; released",
                    self._host,
                    monotonic() - stuck_since,
                )
        if probe is not None:
            await asyncio.gather(probe, return_exceptions=True)
        _LOGGER.info(
            "TV connection reset on %s: %d operation(s) aborted%s",
            self._host,
            len(ops) + int(probe is not None),
            ", lock released" if forced else "",
        )
        return bool(ops) or probe is not None or forced

    def _capture_token(self, tv) -> None:
        """Capture a token the TV may have (re)issued on this connection and
        persist it, so authorization stays valid across reconnects instead of
        drifting and re-triggering the approval popup."""
        try:
            new = getattr(tv, "token", None)
        except Exception:  # noqa: BLE001
            new = None
        if new and new != self._token:
            _LOGGER.debug("Token refreshed for %s; persisting new token", self._host)
            self._token = new
            persister = self._token_persister
            if persister:
                try:
                    persister(new)
                except Exception:  # noqa: BLE001
                    _LOGGER.debug("Token persister failed", exc_info=True)

    def _close_art_connection(self, tv, art=None) -> None:
        """Persist the freshest token and close Art before its parent client."""
        token_source = tv
        if art is not None:
            try:
                if getattr(art, "token", None):
                    token_source = art
            except Exception:  # noqa: BLE001
                pass
        self._capture_token(token_source)

        closed_ids: set[int] = set()
        for client in (art, tv):
            if client is None:
                continue
            client_id = id(client)
            if client_id in closed_ids:
                continue
            closed_ids.add(client_id)
            closer = getattr(client, "close", None)
            if callable(closer):
                try:
                    closer()
                except Exception:  # noqa: BLE001
                    pass

    async def async_send_key(
        self, key: str, *, hold_seconds: float | None = None
    ) -> None:
        """Tap or hold a remote key over a properly identified connection."""
        def _send():
            tv = self._make_tv(timeout=ART_OPERATION_TIMEOUT_SECONDS)
            try:
                if hold_seconds is not None:
                    hold_fn = getattr(tv, "hold_key", None)
                    if not callable(hold_fn):
                        raise RuntimeError("TV client exposes no hold_key()")
                    hold_fn(key, hold_seconds)
                    return

                # samsungtvws exposes send_key() directly on SamsungTVWS; there
                # is no remote() accessor in the official library, so that
                # path always raised AttributeError and every key silently
                # went through the fallback. Prefer the direct method and keep
                # remote() only as a guarded path for forks that provide it.
                send_fn = getattr(tv, "send_key", None)
                if not callable(send_fn):
                    remote_fn = getattr(tv, "remote", None)
                    remote = remote_fn() if callable(remote_fn) else None
                    send_fn = getattr(remote, "send_key", None)
                if not callable(send_fn):
                    raise RuntimeError("TV client exposes no send_key()")
                send_fn(key)
            finally:
                self._close_art_connection(tv)

        aggregate_timeout = ART_OPERATION_TIMEOUT_SECONDS
        if hold_seconds is not None:
            # A hold has two network legs (Press and Release) around the sleep.
            aggregate_timeout = (
                2 * ART_OPERATION_TIMEOUT_SECONDS + hold_seconds
            )
        try:
            await self._async_run_blocking_contained(_send, aggregate_timeout)
        except Exception as err:
            if _is_command_transport_error(err):
                self.health.command("remote", False)
            raise
        self.health.command("remote", True)

    def _fire_art_changed(self, content_id) -> None:
        """Fire an HA event when the displayed artwork changes (automation hook)."""
        # frameart-preview-patch: a new artwork means a fresh preview.
        self._drop_art_preview_cache()
        try:
            self.hass.bus.async_fire(
                f"{DOMAIN}_art_changed",
                {"host": self._host, "content_id": content_id},
            )
        except Exception:  # noqa: BLE001
            _LOGGER.debug("Failed to fire art_changed event", exc_info=True)

    async def _async_art(self, fn_name: str, *args):
        """Call a method on the (sync) Art API in an executor thread.

        Brightness / color-temperature / motion / brightness-sensor settings
        live on the synchronous ``SamsungTVArt`` client (``tv.art()``) in the
        official samsungtvws package. We open a short-lived tokenless Art App
        connection, invoke the method off the event loop, persist any refreshed
        parent token, and close. Returns the result, or None on failure.
        """
        try:
            from samsungtvws import SamsungTVWS  # type: ignore  # noqa: F401
        except Exception:  # noqa: BLE001
            return None

        def _call():
            tv = self._make_tv(timeout=ART_OPERATION_TIMEOUT_SECONDS)
            art = None
            try:
                art = self._make_art(tv)
                fn = getattr(art, fn_name, None)
                if fn is None:
                    return False, None
                return True, fn(*args)
            finally:
                self._close_art_connection(tv, art)

        async with self._art_lock:
            try:
                called, result = await self._async_run_blocking_contained(
                    _call,
                    ART_OPERATION_TIMEOUT_SECONDS,
                    name=f"art {fn_name}",
                )
            except Exception as e:  # noqa: BLE001
                if _is_command_transport_error(e):
                    self.health.command("art", False)
                _LOGGER.debug("art %s failed: %r", fn_name, e)
                return None
            if called:
                self.health.command("art", True)
            return result

    @staticmethod
    def _coerce_int(val):
        if isinstance(val, dict):
            val = val.get("value")
        try:
            return int(val) if val is not None else None
        except (ValueError, TypeError):
            return None

    async def async_get_brightness(self) -> int | None:
        """Return Art Mode brightness (0-10) or None."""
        return self._coerce_int(await self._async_art("get_brightness"))

    async def async_set_brightness(self, value: int) -> bool:
        """Set Art Mode brightness (0-10); return whether the TV answered."""
        return await self._async_art("set_brightness", str(int(value))) is not None

    async def async_get_color_temperature(self) -> int | None:
        """Return Art Mode color temperature (-5..5) or None."""
        return self._coerce_int(await self._async_art("get_color_temperature"))

    async def async_set_color_temperature(self, value: int) -> bool:
        """Set Art Mode color temperature (-5..5); return whether the TV answered."""
        return await self._async_art("set_color_temperature", str(int(value))) is not None

    async def async_get_state(self) -> dict:
        """Fetch art-mode status AND current content id over a SINGLE connection.

        Used by the media_player coordinator so exposing the current artwork
        adds no extra connections beyond the existing status poll.
        """
        def _read() -> dict:
            tv = self._make_tv(timeout=10)
            art = None
            status = None
            content_id = None
            # An error or empty reply still proves that the channel works.
            replied = False
            last_error: Exception | None = None
            try:
                art = self._make_art(tv)
                try:
                    status = art.get_artmode()
                    replied = True
                except Exception as err:  # noqa: BLE001
                    if _is_timeout(err) or _is_timeout(err.__cause__):
                        # Silence used the Art read budget. Do not let the
                        # SDK start another request before the worker exits.
                        raise
                    replied = _is_error_reply(err)
                    last_error = err
                try:
                    cur = art.get_current()
                    replied = True
                    if isinstance(cur, dict):
                        content_id = cur.get("content_id") or cur.get("contentId")
                except Exception as err:  # noqa: BLE001
                    replied = replied or _is_error_reply(err)
                    last_error = err
                if status is None and content_id is None:
                    error = DeviceUnavailableError(
                        f"State refresh returned no data for {self._host}"
                    )
                    error.tv_replied = replied
                    raise error from last_error
            finally:
                self._close_art_connection(tv, art)
            return {
                "status": str(status).lower() if status is not None else None,
                "content_id": content_id,
            }

        async with self._art_lock:
            try:
                state = await self._async_run_blocking_contained(_read, 10)
            except Exception as err:  # noqa: BLE001
                self._connected = False
                if isinstance(err, DeviceUnavailableError):
                    if err.tv_replied:
                        self._cancel_poll_probe()
                        self.health.command("art", True)
                    raise
                raise DeviceUnavailableError(
                    f"State refresh failed for {self._host}: {err}"
                ) from err
            self._connected = True
            self._cancel_poll_probe()
            self.health.command("art", True)
            return state

    @callback
    def async_probe_lost_poll(self, entry: ConfigEntry, err: BaseException) -> None:
        """Check whether a repeatedly failing Art poll occurred while awake.

        A dead channel stops the poll from confirming that the TV is awake, and
        nothing else asks while it stays dead. Only an explicit REST
        ``PowerState=on`` lets the failure count; standby and no answer do not.
        """
        if getattr(err, "tv_replied", False):
            return
        cause = err.__cause__
        if cause is not None and not _is_command_transport_error(cause):
            return  # A deliberate reset, or not a TV transport failure.
        self._schedule_poll_probe(entry, count_art_failure=True)

    @callback
    def async_poll_before_connect(self, entry: ConfigEntry) -> None:
        """Keep wake evidence current while the startup handshake fails on Art.

        The connect loop's retries are further apart than the evidence lasts.
        The retries supply the failures; this poll sends no websocket request.
        """
        if self._art_handshake_failed:
            self._schedule_poll_probe(entry, count_art_failure=False)
        else:
            self.health.power(None)

    def _schedule_poll_probe(self, entry: ConfigEntry, *, count_art_failure: bool) -> None:
        if self._closing or (self._poll_probe is not None and not self._poll_probe.done()):
            return
        self._poll_probe = entry.async_create_background_task(
            self.hass, self._async_apply_poll_power(count_art_failure), f"frame poll power {entry.entry_id}",
            eager_start=False,
        )

    def _cancel_poll_probe(self) -> asyncio.Task[None] | None:
        """Discard pending power evidence after an Art reply or a reset."""
        probe = self._poll_probe
        if probe is None or probe.done():
            return None
        if not probe.cancelling():
            probe.cancel()
        return probe

    async def _async_apply_poll_power(self, count_art_failure: bool) -> None:
        awake = await self._async_poll_power()
        if self._poll_probe is not None and self._poll_probe.cancelling():
            return  # An Art reply or a reset superseded this question.
        self.health.power(awake)
        if count_art_failure and awake is True:
            self.health.command("art", False)

    async def _async_poll_power(self) -> bool | None:
        """Return REST power evidence without changing health."""
        try:
            from samsungtvws.async_rest import SamsungTVAsyncRest

            tv = SamsungTVAsyncRest(
                self._host, session=async_get_clientsession(self.hass), port=self._port or 8002,
                timeout=REACHABILITY_PROBE_TIMEOUT_SECONDS,
            )
            _, awake = _rest_power(await tv.rest_device_info())
            return awake
        except Exception as err:  # noqa: BLE001
            _LOGGER.debug("Client: poll power probe failed host=%s: %r", self._host, err)
            return None

    async def async_get_artmode_setting(self, setting: str):
        """Return an art-mode setting value (motion_sensitivity, motion_timer,
        brightness_sensor_setting) or None."""
        res = await self._async_art("get_artmode_settings", setting)
        if isinstance(res, dict):
            return res.get("value", res.get(setting))
        return res

    async def async_set_motion_sensitivity(self, value: int) -> bool:
        return await self._async_art("set_motion_sensitivity", str(int(value))) is not None

    async def async_set_motion_timer(self, value: str) -> bool:
        return await self._async_art("set_motion_timer", str(value)) is not None

    async def async_set_brightness_sensor(self, enabled: bool) -> bool:
        return await self._async_art("set_brightness_sensor_setting", "on" if enabled else "off") is not None

    @contextmanager
    def _get_db(self, *, write=False, frame_only=False, db_path=None):
        """Yield a library DB connection and always close it on exit."""
        # A client without a TV has only the library database, which is never a frame database.
        db_path = db_path or self._db_path or (None if frame_only else self._local_db_path)
        local_db_path = None if frame_only else self._local_db_path or db_path
        if self._local_db_read_only and write and not frame_only:
            refuse_uncovered_write(self.hass, "Legacy library write")
        if (write and frame_only) or self._local_db_read_only:
            validate_frame_write_path(self.hass, db_path)
        connect = sqlite_readonly if self._local_db_read_only and not write else sqlite_connection
        try:
            with connect(db_path) as conn:
                if local_db_path and local_db_path != db_path:
                    local_db = local_db_path
                    if self._local_db_read_only:
                        local_db = Path(local_db_path).as_uri() + "?mode=ro"
                    conn.execute(
                        "ATTACH DATABASE ? AS shared_local",
                        (local_db,),
                    )
                conn.row_factory = sqlite3.Row
                if write and self._frame_generation is not None:
                    frame_store.begin_owned_write(conn, self._frame_generation)
                yield conn
        except sqlite3.OperationalError as err:
            if str(err).startswith("no such table"):
                self._ready_frame_schemas.discard(db_path)
                self._ready_local_schemas.discard(db_path)
                self._ready_local_schemas.discard(local_db_path)
            raise

    async def _ensure_db(self, *, frame_only=False) -> None:
        """Check each needed schema once per path for this loaded client."""
        if not frame_only:
            refuse_uncovered_write(self.hass, "Legacy library schema initialization")
        async with self._db_schema_lock:
            frame_path = self._db_path
            local_path = None if frame_only else self._local_db_path or frame_path
            if not (frame_path or local_path):
                return
            cached_paths = self._ready_frame_schemas & {frame_path}
            if local_path is not None and local_path in self._ready_local_schemas:
                cached_paths.add(local_path)
            if cached_paths:
                missing = await asyncio.to_thread(
                    lambda: {path for path in cached_paths if not os.path.isfile(path)}
                )
                self._ready_frame_schemas.difference_update(missing)
                self._ready_local_schemas.difference_update(missing)
            if frame_path in self._ready_frame_schemas:
                frame_path = None
            if local_path in self._ready_local_schemas:
                local_path = None
            if not (frame_path or local_path):
                return

            # The executor may still write after cancellation. Keep the
            # lock through completion and publish only successful checks.
            await async_settle(asyncio.create_task(self._initialize_schemas(frame_path, local_path)))

    async def _initialize_schemas(self, frame_path: str | None, local_path: str | None) -> None:
        def _init_db():
            try:
                if local_path is not None and local_path != frame_path:
                    os.makedirs(os.path.dirname(local_path), exist_ok=True)
                    with sqlite_connection(local_path) as local_conn:
                        library_db.ensure_library_schema(local_conn)
                if frame_path is None:
                    return
                validate_frame_write_path(self.hass, frame_path)
                os.makedirs(os.path.dirname(frame_path), exist_ok=True)

                with self._get_db(write=True, frame_only=True, db_path=frame_path) as conn:
                    # Create table if not exists (current schema).
                    # NOTE: keep this column set in sync with every column the
                    # rest of api.py reads/writes (track, rotate, cleanup,
                    # favorites, preview). Older databases are upgraded by the
                    # ALTER migrations below.
                    conn.execute(
                        """
            CREATE TABLE IF NOT EXISTS art_library (
                content_id TEXT PRIMARY KEY,
                created_at TIMESTAMP,
                last_displayed_at TIMESTAMP,
                on_tv INTEGER DEFAULT 0,
                is_favorite INTEGER DEFAULT 0,
                tags TEXT,
                category TEXT,
                source_file TEXT,
                deleted_at TIMESTAMP,
                width INTEGER,
                height INTEGER
            )
        """)

                    if local_path == frame_path:
                        library_db.ensure_library_schema(conn)

                    # Migration: bring older art_library tables up to the full
                    # schema. Each ALTER is guarded so it only runs when missing,
                    # which makes this idempotent across versions (including DBs
                    # created by the legacy date_added/last_seen/source schema).
                    existing_cols = [row[1] for row in conn.execute("PRAGMA table_info(art_library)")]
                    _LOGGER.debug("DB Sync: art_library columns: %s", existing_cols)

                    if "created_at" not in existing_cols:
                        _LOGGER.info("DB Sync: adding 'created_at' column to art_library")
                        conn.execute("ALTER TABLE art_library ADD COLUMN created_at TIMESTAMP")
                    if "last_displayed_at" not in existing_cols:
                        _LOGGER.info("DB Sync: adding 'last_displayed_at' column to art_library")
                        conn.execute("ALTER TABLE art_library ADD COLUMN last_displayed_at TIMESTAMP")
                    if "on_tv" not in existing_cols:
                        _LOGGER.info("DB Sync: adding 'on_tv' column to art_library")
                        conn.execute("ALTER TABLE art_library ADD COLUMN on_tv INTEGER DEFAULT 0")
                    if "is_favorite" not in existing_cols:
                        _LOGGER.info("DB Sync: adding 'is_favorite' column to art_library")
                        conn.execute("ALTER TABLE art_library ADD COLUMN is_favorite INTEGER DEFAULT 0")
                    if "tags" not in existing_cols:
                        _LOGGER.info("DB Sync: adding 'tags' column to art_library")
                        conn.execute("ALTER TABLE art_library ADD COLUMN tags TEXT")
                    if "category" not in existing_cols:
                        _LOGGER.info("DB Sync: adding 'category' column to art_library")
                        conn.execute("ALTER TABLE art_library ADD COLUMN category TEXT")
                    if "deleted_at" not in existing_cols:
                        _LOGGER.info("DB Sync: adding 'deleted_at' column to art_library")
                        conn.execute("ALTER TABLE art_library ADD COLUMN deleted_at TIMESTAMP")
                    if "source_file" not in existing_cols:
                        _LOGGER.info("DB Sync: adding 'source_file' column to art_library")
                        conn.execute("ALTER TABLE art_library ADD COLUMN source_file TEXT")
                    if "width" not in existing_cols:
                        _LOGGER.info("DB Sync: adding 'width' column to art_library")
                        conn.execute("ALTER TABLE art_library ADD COLUMN width INTEGER")
                    if "height" not in existing_cols:
                        _LOGGER.info("DB Sync: adding 'height' column to art_library")
                        conn.execute("ALTER TABLE art_library ADD COLUMN height INTEGER")

                    # Preserve provenance and timestamps from the oldest schema.
                    # COALESCE keeps any newer value that was already populated.
                    if "date_added" in existing_cols:
                        conn.execute(
                            "UPDATE art_library SET created_at = "
                            "COALESCE(created_at, date_added)"
                        )
                    if "last_seen" in existing_cols:
                        conn.execute(
                            "UPDATE art_library SET last_displayed_at = "
                            "COALESCE(last_displayed_at, last_seen)"
                        )
                    if "source" in existing_cols:
                        conn.execute(
                            "UPDATE art_library SET source_file = "
                            "COALESCE(NULLIF(TRIM(source_file), ''), "
                            "NULLIF(TRIM(source), ''))"
                        )

                    # Existing source identities predate alias normalization.
                    # Run this data migration once; future writes are normalized
                    # by async_track_art/async_upload_image before persistence.
                    schema_version = conn.execute("PRAGMA user_version").fetchone()[0]
                    if schema_version < ART_LIBRARY_SCHEMA_VERSION:
                        source_rows = conn.execute(
                            "SELECT content_id, source_file FROM art_library "
                            "WHERE source_file IS NOT NULL "
                            "AND TRIM(source_file) != ''"
                        ).fetchall()
                        for content_id, source_file in source_rows:
                            canonical_source = _canonical_source_identity(
                                self.hass,
                                source_file,
                            )
                            if canonical_source != source_file:
                                conn.execute(
                                    "UPDATE art_library SET source_file = ? "
                                    "WHERE content_id = ?",
                                    (canonical_source, content_id),
                                )
                        conn.execute(
                            f"PRAGMA user_version = {ART_LIBRARY_SCHEMA_VERSION}"
                        )

                    # Playlist, favourites, history and art_library.name.
                    frame_store.ensure_frame_schema(conn, self._roots())
                    conn.commit()
            except Exception as e:
                _LOGGER.error("DB Init failed: %s", e)
                raise

        await self._db_write_job(_init_db)
        if frame_path is not None:
            self._ready_frame_schemas.add(frame_path)
        if local_path is not None:
            self._ready_local_schemas.add(local_path)

    async def async_initialize_database(self, *, frame_only=False) -> None:
        """Create or migrate the library database, raising on failure."""
        await self._ensure_db(frame_only=frame_only)



    async def async_track_art(
        self,
        content_id: str,
        tags: str | None = None,
        source_file: str | None = None,
        crop_fp: Any = _KEEP,
    ) -> None:
        """Track an upload in the local DB (tags, source file, crop fingerprint).

        `crop_fp` is written as given (None too) by the upload paths. When it
        is not passed (re-tracking a plain select), the stored one is kept.
        """
        if not self._db_path or not content_id:
            return
        if source_file:
            source_file = await asyncio.to_thread(
                _canonical_source_identity,
                self.hass,
                source_file,
            )
        
        await self._ensure_db(frame_only=True)
        keep = crop_fp is _KEEP

        def _track():
            from datetime import datetime
            try:
                with self._get_db(write=True, frame_only=True) as conn:
                    now_ts = datetime.now().isoformat()
                    # The library name matches uploads to playlist items;
                    # URLs and other one-offs get a name no item can have.
                    name = frame_store.upload_name(content_id, source_file, self._roots())
                    # Upsert: if exists, just update last_displayed, on_tv, tags, and source_file
                    conn.execute(
                        """
                        INSERT INTO art_library (content_id, created_at, last_displayed_at, on_tv, tags, source_file, name, crop_fp)
                        VALUES (?, ?, ?, 1, ?, ?, ?, ?)
                        ON CONFLICT(content_id) DO UPDATE SET
                            last_displayed_at = excluded.last_displayed_at,
                            on_tv = 1,
                            deleted_at = NULL,
                            tags = COALESCE(excluded.tags, art_library.tags),
                            source_file = COALESCE(excluded.source_file, art_library.source_file),
                            name = COALESCE(excluded.name, art_library.name),
                            crop_fp = CASE WHEN ? THEN art_library.crop_fp ELSE excluded.crop_fp END
                        """,
                        (content_id, now_ts, now_ts, tags, source_file, name, None if keep else crop_fp, keep),
                    )
                    conn.commit()
            except Exception as e:
                _LOGGER.warning("Failed to track art %s: %s", content_id, e)
                raise

        await self._db_write_job(_track)

    async def async_toggle_favorite(self, content_id: str) -> bool:
        """Toggle favorite status for an item by content_id or file_path."""
        if not self._db_path or not content_id:
            return False
        
        await self._ensure_db()

        def _toggle():
             with self._get_db(write=True) as conn:
                 # Check art_library first
                 curr = conn.execute("SELECT is_favorite FROM art_library WHERE content_id=?", (content_id,)).fetchone()
                 if curr:
                     new_val = 1 if not curr[0] else 0
                     conn.execute("UPDATE art_library SET is_favorite=? WHERE content_id=?", (new_val, content_id))
                     conn.commit()
                     return bool(new_val)
                 
                 # Local artwork is addressed only through its opaque media ID.
                 if tracked_path := _local_art_path_for_media_id(conn, content_id):
                     favorite_row = conn.execute(
                         "SELECT is_favorite FROM local_art WHERE file_path=?",
                         (tracked_path,),
                     ).fetchone()
                     if favorite_row:
                         is_favorite = favorite_row[0]
                         new_val = 1 if not is_favorite else 0
                         conn.execute(
                             "UPDATE local_art SET is_favorite=? WHERE file_path=?",
                             (new_val, tracked_path),
                         )
                         conn.commit()
                         return bool(new_val)
                 
                 # If not found, create entry in art_library as favorite (assuming TV ID)
                 # Only if it looks like a TV ID (MY_ or SAM_)
                 if content_id.startswith(("MY_", "SAM-", "SAM_")):
                     import datetime
                     now = datetime.datetime.now().isoformat()
                     conn.execute("INSERT INTO art_library (content_id, is_favorite, created_at, on_tv) VALUES (?, 1, ?, 0)", (content_id, now))
                     conn.commit()
                     return True
                     
                 return False

        return await self._db_write_job(_toggle)

    async def async_delete_art(self, media_id: str) -> bool:
        """Delete one tracked local item addressed by its opaque media ID."""
        refuse_uncovered_write(self.hass, "Direct artwork unlink", reason=UNLINK_REFUSAL)
        if not self._db_path or not media_id:
            return False

        await self._ensure_db()

        def _delete():

            try:
                with self._get_db(write=True) as conn:
                    # Hold SQLite write exclusion before unlinking the shared
                    # file, even when no owned frame transaction started it.
                    if not conn.in_transaction:
                        conn.execute("BEGIN IMMEDIATE")
                    rows = conn.execute("SELECT file_path FROM local_art").fetchall()
                    if is_local_media_identifier(media_id):
                        tracked_path = _local_art_path_for_media_id(conn, media_id)
                    else:
                        source_row = conn.execute(
                            "SELECT source_file FROM art_library WHERE content_id=?",
                            (media_id,),
                        ).fetchone()
                        tracked_paths = {row[0] for row in rows}
                        tracked_path = (
                            source_row[0]
                            if source_row and source_row[0] in tracked_paths
                            else None
                        )
                    if not tracked_path:
                        return False

                    path = ensure_allowed_local_path(self.hass, tracked_path)
                    if path.exists():
                        try:
                            path.unlink()
                        except OSError as err:
                            _LOGGER.warning(
                                "Failed to delete tracked local artwork for media_id=%s: %s",
                                media_id,
                                err,
                            )
                            return False

                    conn.execute("DELETE FROM local_art WHERE file_path=?", (tracked_path,))
                    conn.execute("DELETE FROM art_library WHERE source_file=?", (tracked_path,))
                    conn.commit()
                    return True
            except UnsafeLocalPathError:
                _LOGGER.warning("Rejected out-of-root deletion for media_id=%s", media_id)
                return False
            except Exception as e:
                _LOGGER.error("Delete failed for media_id=%s: %s", media_id, e)
                return False

        return await self._db_write_job(_delete)

    async def async_read_local_art(self, media_id: str) -> dict | None:
        """Read one tracked local artwork by its opaque media identifier."""
        if not self._db_path or not is_local_media_identifier(media_id):
            return None
        if not self._local_db_read_only:
            await self._ensure_db()

        def _get():

            try:
                connect = sqlite_readonly(self._local_db_path) if self._local_db_read_only else self._get_db()
                with connect as conn:
                    tracked_path = _local_art_path_for_media_id(conn, media_id)
                if tracked_path:
                    path = ensure_allowed_local_path(self.hass, tracked_path)
                    if not path.is_file():
                        return None
                    with path.open("rb") as file_handle:
                        return {
                            "data": file_handle.read(),
                            "path": str(path),
                            "content_type": image_content_type(path),
                        }
            except UnsafeLocalPathError:
                _LOGGER.warning("Rejected out-of-root tracked artwork for media_id=%s", media_id)
            except Exception as e:
                _LOGGER.warning("Local artwork fetch failed for media_id=%s: %s", media_id, e)
            return None

        return await asyncio.to_thread(_get)

    async def async_get_thumbnail(self, media_id: str) -> tuple[bytes, str] | None:
        """Get thumbnail bytes and MIME type for an opaque local media ID."""
        artwork = await self.async_read_local_art(media_id)
        if not artwork:
            return None
        return artwork["data"], artwork["content_type"]

    async def async_get_library_data(self) -> dict:
        """Get all library items for the dashboard card."""
        if not self._db_path:
             return {"items": []}
        
        await self._ensure_db()
        
        def _fetch():
            items = []
            try:
                with self._get_db() as conn:
                    # FETCH ONLY LOCAL ART (User Request)
                    # Check columns first
                    cols_local = [info[1] for info in conn.execute("PRAGMA table_info(local_art)").fetchall()]
                    has_fav = "is_favorite" in cols_local
                    
                    query = f"SELECT file_path, tags{(', is_favorite' if has_fav else '')} FROM local_art"
                    rows = conn.execute(query).fetchall()
                    
                    for r in rows:
                        try:
                            path = ensure_allowed_local_path(self.hass, r[0])
                        except UnsafeLocalPathError:
                            _LOGGER.warning("Skipping out-of-root tracked artwork")
                            continue
                        if not path.is_file():
                            continue
                        items.append({
                            "id": media_identifier(path),
                            "tags": r[1] or "",
                            "is_favorite": bool(r[2]) if has_fav else False,
                            "type": "local",
                            "name": path.name,
                            "content_type": image_content_type(path),
                        })
            except Exception as e:
                _LOGGER.error("Library fetch failed: %s", e)
            return {"items": items}
        
        return await asyncio.to_thread(_fetch)

    async def _async_select_image_id(
        self,
        content_ids: str | list[str],
        matte: str = "none",
        require_available: bool = False,
        select: bool = True,
        on_displayed: Callable[[], None] | None = None,
    ) -> str | None:
        """Select the first matching image ID (best effort).

        With ``select=False`` (only with ``require_available``) the first ID
        still on the TV is returned without being shown.
        """
        candidate_ids = (
            [content_ids] if isinstance(content_ids, str) else content_ids
        )
        displayed = False

        # Fallback logic similar to upload select
        def _do_select():
            nonlocal displayed
            tv = self._make_tv(timeout=30)
            art_client = None
            try:
                art_client = self._make_art(tv)
                if require_available:
                    available_ids: set[str] = set()
                    for item in art_client.available() or []:
                        if isinstance(item, dict):
                            available_id = (
                                item.get("id")
                                or item.get("content_id")
                                or item.get("contentId")
                            )
                        else:
                            available_id = str(item)
                        if available_id:
                            available_ids.add(str(available_id))
                    selected_content_id = next(
                        (item for item in candidate_ids if item in available_ids),
                        None,
                    )
                    if selected_content_id is None:
                        return None
                    if not select:
                        return selected_content_id
                else:
                    selected_content_id = candidate_ids[0] if candidate_ids else None
                    if selected_content_id is None:
                        return None

                # CRITICAL: For change_matte and 3.0.5, "none" is often the literal string expected,
                # but select_image prefers None to clear it.
                tv_matte = matte if matte else "none"
                try:
                    # For select_image, we use None for "none"
                    sel_matte = None if tv_matte == "none" else tv_matte
                    art_client.select_image(
                        selected_content_id,
                        show=True,
                        matte=sel_matte,
                    )
                except TypeError:
                    art_client.select_image(selected_content_id, show=True)
                    displayed = True
                    # Secondary fallback: use change_matte
                    if hasattr(art_client, "change_matte"):
                        # Do not overwrite portrait_matte_id. LS03D/LS03F
                        # reject that optional parameter for landscape art.
                        final_matte = "none" if tv_matte == "none" else tv_matte
                        art_client.change_matte(
                            selected_content_id,
                            matte_id=final_matte,
                        )
                else:
                    displayed = True
                return selected_content_id
            except Exception as e:
                _LOGGER.debug("Select failed: %s", e)
                if require_available:
                    raise
                return None
            finally:
                self._close_art_connection(tv, art_client)

        try:
            selected_content_id = await self._async_run_blocking_contained(_do_select, 30, name="select")
        except Exception as err:
            if displayed and on_displayed is not None and not isinstance(err, TvOperationAborted):
                on_displayed()
            if _is_command_transport_error(err):
                self.health.command("art", False)
            raise
        if displayed and on_displayed is not None:
            on_displayed()
        if require_available or selected_content_id:
            self.health.command("art", True)
        if selected_content_id:
            if select:
                self._fire_art_changed(selected_content_id)
            return str(selected_content_id)
        return None

    async def async_select_content(
        self,
        content_id: str,
        matte: str = "none",
        *,
        on_selected=None,
        on_failed: Callable[[], None] | None = None,
        on_displayed: Callable[[], None] | None = None,
    ) -> bool:
        """Show an image that is already on the TV; False when it is not there.

        Propagates transport errors when the TV cannot be reached, so callers
        can stop instead of trying further items.
        ``on_selected`` receives the acknowledged ID before upload tracking.
        ``on_failed`` distinguishes a failed TV operation from absent artwork.
        ``on_displayed`` observes a successful selection even if its matte fails.
        """
        try:
            async with self._art_lock:
                selected = await self._async_select_image_id(
                    [content_id], matte=matte, require_available=True, on_displayed=on_displayed
                )
        except Exception as err:  # noqa: BLE001
            if on_failed is not None and not isinstance(err, TvOperationAborted):
                on_failed()
            if is_tv_transport_error(err):
                raise
            _LOGGER.debug("Select %s failed on %s: %r", content_id, self._host, err)
            return False
        if not selected:
            return False
        if on_selected is not None:
            await on_selected(selected)
        await self.async_track_art(selected)
        return True

    def _read_tv_contents(self) -> tuple[str | None, list[str] | None]:
        """Blocking: (current content ID, available IDs); None where unreadable."""
        tv = self._make_tv(timeout=ART_OPERATION_TIMEOUT_SECONDS)
        art = None
        current_id = None
        available: list[str] | None = None
        try:
            art = self._make_art(tv)
            try:
                current = art.get_current()
                if isinstance(current, dict):
                    current_id = current.get("content_id") or current.get("contentId")
            except Exception:  # noqa: BLE001
                current_id = None
            try:
                ids = []
                for item in art.available() or []:
                    if isinstance(item, dict):
                        cid = item.get("id") or item.get("content_id") or item.get("contentId")
                    else:
                        cid = item
                    if cid:
                        ids.append(str(cid))
                available = list(dict.fromkeys(ids))
            except Exception:  # noqa: BLE001
                available = None
        finally:
            self._close_art_connection(tv, art)
        return (str(current_id) if current_id else None), available

    def _mark_off_tv(self, deleted: list[str], available: list[str] | None) -> None:
        """Blocking: clear ``on_tv`` for deleted IDs and for IDs gone from the TV."""
        from datetime import datetime

        try:
            with self._get_db(write=True, frame_only=True) as conn:
                now_iso = datetime.now().isoformat()
                conn.executemany(
                    "UPDATE art_library SET on_tv=0, deleted_at=? WHERE content_id=?",
                    [(now_iso, cid) for cid in deleted],
                )
                # An empty list is more likely a failed read than an empty TV.
                if available:
                    placeholders = ",".join("?" * len(available))
                    conn.execute(
                        "UPDATE art_library SET on_tv=0 WHERE on_tv=1 "
                        f"AND content_id NOT IN ({placeholders})",
                        available,
                    )
                conn.commit()
        except Exception as err:  # noqa: BLE001
            _LOGGER.warning("TV contents: DB update failed: %s", err)
            raise

    async def async_reconcile_on_tv(self) -> None:
        """Clear ``on_tv`` for tracked uploads that are no longer on the TV."""
        if not self._db_path:
            return
        async with self._art_lock:
            _current, available = await self._async_run_blocking_contained(
                self._read_tv_contents, ART_OPERATION_TIMEOUT_SECONDS
            )
        if available:
            await self._db_write_job(self._mark_off_tv, [], available)

    async def async_delete_content(
        self, content_ids: list[str], *, still_valid: Callable[[], bool] | None = None
    ) -> list[str]:
        """Delete uploads from the TV in one call; never the image shown now.

        When the current image cannot be read nothing is deleted. Returns the
        deleted IDs and updates their ``art_library`` rows.
        """
        if not content_ids:
            return []

        def _delete() -> tuple[list[str], list[str] | None]:
            current_id, available = self._read_tv_contents()
            if not current_id:
                _LOGGER.warning(
                    "Trim: current artwork unknown on %s; nothing deleted", self._host
                )
                return [], available
            ids = [cid for cid in dict.fromkeys(content_ids) if cid != current_id]
            if available is not None:
                ids = [cid for cid in ids if cid in available]
            if not ids:
                return [], available
            tv = self._make_tv(timeout=ART_OPERATION_TIMEOUT_SECONDS)
            art = None
            deleted: list[str] = []
            try:
                art = self._make_art(tv)
                try:
                    art.delete_list(ids)
                    deleted = list(ids)
                except Exception:  # noqa: BLE001
                    for cid in ids:
                        try:
                            art.delete(cid)
                            deleted.append(cid)
                        except Exception as err:  # noqa: BLE001
                            _LOGGER.debug("Trim: delete %s failed: %r", cid, err)
            finally:
                self._close_art_connection(tv, art)
            if available is not None:
                available = [cid for cid in available if cid not in deleted]
            return deleted, available

        async with self._art_lock:
            # An upload ahead of this trim may have opened the breaker.
            if self.uploads_paused or (still_valid is not None and not still_valid()):
                return []
            deleted, available = await self._async_run_blocking_contained(
                _delete, 2 * ART_OPERATION_TIMEOUT_SECONDS
            )
        if self._db_path:
            await self._db_write_job(self._mark_off_tv, deleted, available)
        return deleted

    @property
    def is_connected(self) -> bool:
        """Return True if connected to the TV."""
        return self._connected

    @property
    def host(self) -> str:
        return self._host

    @property
    def token(self) -> str | None:
        return self._token

    @property
    def duid(self) -> str | None:
        return self._duid

    async def async_connect_and_pair(self) -> None:
        """Validate the persisted TV identity without opening a pairing flow."""
        _LOGGER.debug(
            "Client: startup validation host=%s token_present=%s",
            self._host,
            bool(self._token),
        )
        self._connected = False
        self._duid = None

        if not self._token:
            raise AuthenticationRejectedError(
                f"No persisted authentication token for {self._host}"
            )

        # frameart-wake-patch: a Frame that is still booting accepts TCP
        # but stalls the authenticated handshake, and then asks for
        # approval. Wait for a settled TV before opening any socket.
        # Setup waits for REST PowerState on; a TV whose REST endpoint
        # stalls will keep retrying ConfigEntryNotReady by design (see
        # docs/local/release.md).
        await self._async_wait_for_awake_tv(self._port or 8002)

        # Whether the *authenticated* channel ever opened. It separates "the
        # TV never accepted us" from a later failure on an authenticated
        # connection, which is not a pairing problem and must not start reauth.
        remote_channel_opened = False
        in_art_stage = False
        art_transport_failed = False

        def _validate(port: int) -> dict:
            nonlocal remote_channel_opened, in_art_stage
            tv = None
            art = None
            try:
                tv = self._make_tv(
                    port=port,
                    timeout=CONNECTION_ATTEMPT_TIMEOUT_SECONDS,
                )
                # Authenticate on the remote-control channel. The Art App is a
                # distinct, unauthenticated channel and must not receive this
                # token on newer Frame firmware.
                tv.open()
                remote_channel_opened = True
                in_art_stage = True
                art_port = self._art_port or port
                art = self._make_art(tv, port=art_port)
                try:
                    art.open()
                except Exception as err:  # noqa: BLE001
                    is_art_timeout = _is_channel_timeout_response(err) or _is_timeout(
                        err
                    )
                    if not is_art_timeout or art_port not in (
                        8001,
                        8002,
                    ):
                        raise
                    closer = getattr(art, "close", None)
                    if callable(closer):
                        try:
                            closer()
                        except Exception:  # noqa: BLE001
                            pass
                    alternate_art_port = 8001 if art_port == 8002 else 8002
                    _LOGGER.debug(
                        "Client: Art channel timed out on port=%s; trying port=%s",
                        art_port,
                        alternate_art_port,
                    )
                    art = self._make_art(tv, port=alternate_art_port)
                    art.open()
                    art_port = alternate_art_port
                in_art_stage = False
                self._art_port = art_port
                info = tv.rest_device_info()
                device = info.get("device") if isinstance(info, dict) else None
                if not isinstance(device, dict) or not device:
                    raise DeviceUnavailableError(
                        f"Device information unavailable for {self._host}"
                    )
                return info
            finally:
                if tv is not None:
                    self._close_art_connection(tv, art)

        ports = [self._port] if self._port is not None else [8002, 8001]
        last_error: Exception | None = None
        for port in ports:
            in_art_stage = False
            try:
                info = await self._async_run_blocking_contained(
                    lambda selected_port=port: _validate(selected_port),
                    CONNECTION_ATTEMPT_TIMEOUT_SECONDS,
                )
            except Exception as err:  # noqa: BLE001
                if type(err).__name__ == "UnauthorizedError":
                    raise AuthenticationRejectedError(
                        f"Stored authentication was rejected by {self._host}"
                    ) from err
                if in_art_stage and _is_command_transport_error(err):
                    art_transport_failed = True
                last_error = err
                continue

            device = info["device"]
            self._duid = device.get("duid") or device.get("udn")
            self._port = port
            self._connected = True
            token_path = self._token_file_path
            if token_path:
                def _remove_pairing_file(path: str) -> None:
                    try:
                        os.remove(path)
                    except FileNotFoundError:
                        pass
                    except OSError:
                        _LOGGER.debug(
                            "Could not remove obsolete pairing token file for host=%s",
                            self._host,
                        )

                await asyncio.to_thread(_remove_pairing_file, token_path)
            _LOGGER.info(
                "Client: authenticated host=%s port=%s duid=%s",
                self._host,
                port,
                self._duid,
            )
            self._cancel_poll_probe()
            self._art_handshake_failed = False
            self._tv_ready = True
            self._notify_connected()
            return

        # An outage present at startup: the poll cannot see it before the TV is
        # ready. A remote channel that never opened (TV off) does not count.
        # The wake gate's REST evidence is still current: no new probe.
        if art_transport_failed:
            self._art_handshake_failed = True
            self.health.command("art", False)

        # A remote-control handshake that HUNG against a TV that is answering
        # its REST endpoint or Remote TCP port can be the "Allow this device?"
        # dialog waiting for someone in front of the panel. The TV is powered,
        # on the network and reachable, so retrying forever never fixes it and
        # never tells anybody why; only reauthentication surfaces it.
        #
        # Deliberately narrow: a handshake that FAILED rather than hung is
        # left as unavailable, because a reachable REST endpoint alone is not
        # evidence that the token is the problem.
        if (
            not remote_channel_opened
            and _is_timeout(last_error)
            and await self._async_device_is_reachable(port)
        ):
            raise PairingTimeoutError(
                f"{self._host} is reachable but did not accept the saved "
                f"authentication; approve this device on the TV"
            ) from last_error

        raise DeviceUnavailableError(
            f"Unable to validate saved authentication for {self._host}"
        ) from last_error

    # frameart-wake-patch: REST wake gate.
    async def _async_rest_ready(self, port: int) -> bool:
        """Keep the permissive wake gate separate from explicit power evidence."""

        def _probe() -> tuple[bool, bool | None]:
            tv = self._make_tv(port=port, timeout=REACHABILITY_PROBE_TIMEOUT_SECONDS)
            return _rest_power(tv.rest_device_info())

        try:
            ready, awake = await self._async_run_blocking_contained(
                _probe, REACHABILITY_PROBE_TIMEOUT_SECONDS
            )
        except Exception as err:  # noqa: BLE001
            _LOGGER.debug(
                "Client: REST wake probe failed host=%s: %r", self._host, err
            )
            ready, awake = False, None
        self.health.power(awake)
        return ready

    async def async_tv_awake(self) -> bool:
        """Probe the existing REST wake gate without a websocket or Art lock."""
        return await self._async_rest_ready(self._port or 8002)

    async def _async_wait_for_awake_tv(self, port: int) -> None:
        """Wait for a settled TV so the first websocket cannot prompt."""
        loop = asyncio.get_running_loop()
        deadline = loop.time() + WAKE_WAIT_SECONDS
        waited = False
        while loop.time() < deadline:
            if await self._async_rest_ready(port):
                await asyncio.sleep(WAKE_SETTLE_SECONDS)
                if await self._async_rest_ready(port):
                    if waited:
                        _LOGGER.info(
                            "Client: TV awake after waiting host=%s", self._host
                        )
                    return
            if not waited:
                _LOGGER.debug(
                    "Client: waiting for the TV to wake host=%s", self._host
                )
                waited = True
            await asyncio.sleep(WAKE_POLL_SECONDS)
        raise DeviceUnavailableError(
            f"{self._host} did not finish waking; skipped the handshake"
        )

    async def _async_device_is_reachable(self, port: int) -> bool:
        """Check REST, then the Remote transport without another pairing attempt.

        REST can stall independently of pairing (issue #49). An accepting TCP
        port is also evidence of reachability, but never proof of invalid
        credentials by itself: the caller must first observe a Remote timeout
        before authentication, not an Art or device-info failure.
        """

        def _probe() -> bool:
            tv = self._make_tv(timeout=REACHABILITY_PROBE_TIMEOUT_SECONDS)
            info = tv.rest_device_info()
            return isinstance(info, dict) and bool(info.get("device"))

        try:
            if await self._async_run_blocking_contained(
                _probe, REACHABILITY_PROBE_TIMEOUT_SECONDS
            ):
                return True
        except Exception as err:  # noqa: BLE001
            _LOGGER.debug(
                "Client: reachability probe failed host=%s: %r", self._host, err
            )

        # No TLS, HTTP, or WebSocket handshake: this cannot trigger an approval
        # prompt. Bound DNS/connect/cleanup together and always close the socket.
        try:
            async with asyncio.timeout(REACHABILITY_PROBE_TIMEOUT_SECONDS):
                _, writer = await asyncio.open_connection(self._host, port)
                try:
                    return True
                finally:
                    writer.close()
                    await writer.wait_closed()
        except (OSError, TimeoutError):
            return False

    async def async_disconnect(self) -> None:
        if self._connected:
            _LOGGER.debug("Disconnecting from Samsung Frame")
            await asyncio.sleep(0.05)
            self._connected = False

    async def async_get_artmode_status(self) -> str | None:
        """Return current Art Mode status as 'on'/'off'/None with best effort logging."""
        async with self._art_lock:
            return await self._async_get_artmode_status_locked(observe=True)

    async def _async_get_artmode_status_locked(self, *, observe: bool = False) -> str | None:
        """Read Art Mode status while the caller owns ``_art_lock``."""
        try:
            from samsungtvws import SamsungTVWS  # type: ignore  # noqa: F401
        except Exception as err:  # noqa: BLE001
            _LOGGER.debug("get_artmode: samsungtvws unavailable: %r", err)
            return None

        def _read_status() -> str | None:
            tv = None
            art = None
            try:
                tv = self._make_tv(timeout=10)
            except (ConnectionError, TimeoutError, OSError) as e:
                _LOGGER.debug("get_artmode: connection error on %s: %r", self._host, e)
                raise
            try:
                art = self._make_art(tv)
                status = art.get_artmode()
                return str(status).lower() if status is not None else None
            except (ConnectionError, TimeoutError, ValueError, OSError) as e:
                _LOGGER.debug("get_artmode: request error on %s: %r", self._host, e)
                raise
            finally:
                if tv is not None:
                    self._close_art_connection(tv, art)

        try:
            status = await self._async_run_blocking_contained(_read_status, 10)
        except Exception as err:
            if observe and _is_command_transport_error(err):
                self.health.command("art", False)
            status = None
        if status in ("on", "true", "1"):
            self.health.power(True)
        if observe and status is not None:
            self.health.command("art", True)
        _LOGGER.debug("get_artmode: status=%s on %s", status, self._host)
        return status

    # frameart-preview-patch: read the artwork id Home Assistant already knows.
    def _known_art_content_id(self) -> str | None:
        """Return the content id from this entry's media player, if any."""
        try:
            db_path = getattr(self, "_db_path", None)
            if not db_path:
                return None
            name = os.path.basename(str(db_path))
            if not name.startswith("art_library_"):
                return None
            entry_id = name[len("art_library_") :].rsplit(".", 1)[0]
            from homeassistant.helpers import entity_registry as er

            registry = er.async_get(self.hass)
            for entry in er.async_entries_for_config_entry(registry, entry_id):
                if entry.domain != "media_player":
                    continue
                state = self.hass.states.get(entry.entity_id)
                if state is None:
                    continue
                content_id = state.attributes.get("content_id")
                if content_id:
                    return str(content_id)
        except Exception as err:  # noqa: BLE001
            _LOGGER.debug("Art Preview: content id lookup failed: %r", err)
        return None

    # frameart-preview-patch: forget the preview when the art changes.
    def _drop_art_preview_cache(self) -> None:
        """Drop the cached preview so the next request reads the new art."""
        if hasattr(self, "_art_preview_cache"):
            del self._art_preview_cache
        self._art_preview_cache_time = 0.0

    def _local_preview_bytes(self, content_id: str) -> bytes | None:
        """Blocking: the uploaded file's bytes for ``content_id``, or None.

        Since 2.0 uploads come from the frame cache, so ``art_library.name``
        names a file in the cache directory. Legacy rows uploaded straight
        from the library are matched through ``local_art`` as before.
        """
        if not self._db_path or not content_id:
            return None
        candidates: list[Path] = []
        try:
            with self._get_db() as conn:
                columns = {
                    row[1] for row in conn.execute("PRAGMA table_info(art_library)")
                }
                if "name" in columns:
                    row = conn.execute(
                        "SELECT name FROM art_library WHERE content_id = ?",
                        (content_id,),
                    ).fetchone()
                    name = row[0] if row else None
                    if name and not name.startswith(frame_store.ONEOFF_PREFIX):
                        try:
                            candidates.append(self._cache_dir / check_cache_name(name))
                        except ValueError:
                            _LOGGER.debug("Art Preview: unsafe cache name %r", name)
                if "source_file" in columns:
                    try:
                        row = conn.execute(
                            """
                            SELECT art_library.source_file
                            FROM art_library
                            JOIN local_art
                              ON local_art.file_path = art_library.source_file
                            WHERE art_library.content_id = ?
                            """,
                            (content_id,),
                        ).fetchone()
                    except Exception as err:  # noqa: BLE001 - no local_art table
                        _LOGGER.debug("Art Preview: legacy lookup failed: %r", err)
                        row = None
                    if row and row[0]:
                        try:
                            candidates.append(ensure_allowed_local_path(self.hass, row[0]))
                        except Exception as err:  # noqa: BLE001
                            _LOGGER.debug("Art Preview: legacy path rejected: %r", err)
        except Exception as err:  # noqa: BLE001
            _LOGGER.debug("Art Preview: local lookup failed for %s: %r", content_id, err)
            return None
        for path in candidates:
            try:
                if path.is_file():
                    data = path.read_bytes()
                    if data:
                        _LOGGER.debug("Art Preview: using local file for %s", content_id)
                        return data
            except OSError as err:
                _LOGGER.debug("Art Preview: cannot read %s: %r", path.name, err)
        return None

    def _fresh_art_preview(self) -> dict | None:
        """The cached preview while it is new, or None.

        A request that began before the picture changed can write the old
        picture back, so a known picture must match. The cost: until the next
        poll sees a picture picked on the TV, requests do not share its fetch.
        """
        cached = getattr(self, "_art_preview_cache", None)
        if cached is None or monotonic() - self._art_preview_cache_time >= ART_PREVIEW_CACHE_SECONDS:
            return None
        known, content_id = self._known_art_content_id(), cached.get("content_id")
        return cached if not known or not content_id or content_id == known else None

    async def async_get_current_art(self) -> dict:
        """Fetch info and thumbnail of currently displayed artwork."""
        # Simple caching to avoid over-polling and connection timeouts
        if (fresh := self._fresh_art_preview()) is not None:
            return fresh

        # frameart-preview-patch: reuse the cached bytes while the media
        # player reports the same artwork, so a page load opens no TV socket.
        known = self._known_art_content_id()
        cached = getattr(self, "_art_preview_cache", None)
        if known and cached and cached.get("content_id") == known and cached.get("image"):
            self._art_preview_cache_time = monotonic()
            return cached

        # Fill uploads hold the art lock for minutes. When Home Assistant
        # already knows the content id and the file is local, answer from disk
        # without queueing behind them or opening a TV socket.
        if known:
            try:
                local = await self.hass.async_add_executor_job(
                    self._local_preview_bytes, known
                )
            except Exception as err:  # noqa: BLE001
                _LOGGER.debug("Art Preview: local read failed for %s: %r", known, err)
                local = None
            if local:
                self._art_preview_cache = {"content_id": known, "image": local}
                self._art_preview_cache_time = monotonic()
                return self._art_preview_cache

        results = {"content_id": None, "image": None}

        def _fetch():
            tv = None
            art_client = None
            try:
                tv = self._make_tv(timeout=ART_OPERATION_TIMEOUT_SECONDS)
                art_client = self._make_art(tv)
                bound_preview_reads(art_client, ART_OPERATION_TIMEOUT_SECONDS)

                # Select the correct thumbnail method based on discovery
                # Discovery showed 'get_thumbnail' is the correct one for this model/version
                
                curr = art_client.get_current()
                if curr:
                    results["content_id"] = curr.get("content_id") or curr.get("contentId")
                    _LOGGER.debug("Art Preview: current content_id is %s", results["content_id"])
                    
                    # Local file first (frame cache, then legacy library);
                    # the TV only when no local file exists.
                    if results["content_id"]:
                        local = self._local_preview_bytes(results["content_id"])
                        if local:
                            results["image"] = local
                            return

                    # 1. Try get_thumbnail
                    get_thumbnail_fn = getattr(art_client, "get_thumbnail", None)
                    if get_thumbnail_fn:
                        try:
                            _LOGGER.debug("Art Preview: calling get_thumbnail for %s", results["content_id"])
                            results["image"] = get_thumbnail_fn(results["content_id"])
                            if results["image"]:
                                _LOGGER.debug("Art Preview: get_thumbnail success for %s (%d bytes)", results["content_id"], len(results["image"]))
                                return
                            _LOGGER.debug("Art Preview: get_thumbnail returned empty for %s", results["content_id"])
                        except Exception as e:
                            _LOGGER.debug("Art Preview: get_thumbnail failed for %s: %r", results["content_id"], e)
                            if _is_timeout(e) or _is_timeout(e.__cause__):
                                return

                    # 2. Try get_preview as fallback
                    get_preview_fn = getattr(art_client, "get_preview", None)
                    if get_preview_fn:
                        try:
                            _LOGGER.debug("Art Preview: calling get_preview for %s", results["content_id"])
                            results["image"] = get_preview_fn(results["content_id"])
                            if results["image"]:
                                _LOGGER.debug("Art Preview: get_preview success for %s (%d bytes)", results["content_id"], len(results["image"]))
                                return
                            _LOGGER.debug("Art Preview: get_preview returned empty for %s", results["content_id"])
                        except Exception as e:
                            _LOGGER.debug("Art Preview: get_preview failed for %s: %r", results["content_id"], e)
                            if _is_timeout(e) or _is_timeout(e.__cause__):
                                return

                    # 3. Try get_photo as final fallback
                    get_photo_fn = getattr(art_client, "get_photo", None)
                    if get_photo_fn:
                        try:
                            _LOGGER.debug("Art Preview: calling get_photo for %s", results["content_id"])
                            results["image"] = get_photo_fn(results["content_id"])
                            if results["image"]:
                                _LOGGER.debug("Art Preview: get_photo success for %s (%d bytes)", results["content_id"], len(results["image"]))
                                return
                            _LOGGER.debug("Art Preview: get_photo returned empty for %s", results["content_id"])
                        except Exception as e:
                            _LOGGER.debug("Art Preview: get_photo failed for %s: %r", results["content_id"], e)
                else:
                    _LOGGER.debug("Art Preview: get_current returned None/Empty")

            except Exception as e:
                _LOGGER.debug("Error fetching current art: %r", e)
            finally:
                if tv:
                    self._close_art_connection(tv, art_client)

        async with self._art_lock:
            # Other dashboard requests may have completed this same fetch while
            # we waited. Cache failed downloads too, so they cannot flood the TV.
            if (fresh := self._fresh_art_preview()) is not None:
                return fresh
            try:
                await self._async_run_blocking_contained(
                    _fetch,
                    ART_OPERATION_TIMEOUT_SECONDS,
                    name="art preview",
                )
            except TimeoutError:
                _LOGGER.debug("Art Preview: fetch exceeded the operation timeout")
            except Exception as e:
                _LOGGER.debug("Art Preview: fetch thread error: %r", e)
            # A snapshot: an abandoned worker that finishes late writes only
            # into its own dict. The cache lifetime starts at completion,
            # including a slow failure.
            self._art_preview_cache = dict(results)
            self._art_preview_cache_time = monotonic()
        return self._art_preview_cache

    async def async_set_artmode(self, enabled: bool, *, verify: bool = False) -> None:
        """Enable or disable Art Mode using samsungtvws.

        By default a TV that does not answer or does not switch is only
        logged (the media player relies on this). ``verify=True`` (2.1.1, the
        Art Mode switch and the set_artmode action) raises instead:
        :class:`TvAsleepError` when the TV did not answer within the bound,
        a :class:`HomeAssistantError` when its final status is not the
        requested one or a reset stopped the call.
        """
        async with self._art_lock:
            await self._async_set_artmode_locked(enabled, verify=verify)

    async def _async_set_artmode_locked(self, enabled: bool, *, verify: bool = False) -> None:
        """Internal set_artmode assuming caller holds _art_lock."""
        # Early exit if already in desired state to avoid unnecessary requests
        try:
            current = await self._async_get_artmode_status_locked()
            if current is not None:
                if bool(enabled) and current in ("on", "true", "1"):
                    _LOGGER.debug("ArtMode: already on for %s; skipping", self._host)
                    self.health.command("art", True)
                    return
                if not bool(enabled) and current in ("off", "false", "0", "none"):
                    _LOGGER.debug("ArtMode: already off for %s; skipping", self._host)
                    self.health.command("art", True)
                    return
        except Exception:
            pass
        # Sync client in executor (official samsungtvws art() API).
        try:
            from samsungtvws import SamsungTVWS  # type: ignore  # noqa: F401
        except Exception as err:  # noqa: BLE001
            _LOGGER.warning("samsungtvws import failed, cannot set art mode: %s", err)
            await asyncio.sleep(0.01)
            if verify:
                raise HomeAssistantError(
                    f"Cannot set Art Mode: samsungtvws is not available ({err})"
                ) from err
            return

        def _make_client():
            _LOGGER.debug(
                "Creating identified client for host=%s token_present=%s",
                self._host,
                bool(self._token),
            )
            return self._make_tv(
                port=self._port,
                timeout=ART_OPERATION_TIMEOUT_SECONDS,
            )

        def _set():
            """Return final status, early error and final transport outcome."""
            tv_local = _make_client()
            art_client = None
            failure = None
            transport_ok = None
            _LOGGER.debug("ArtMode: sending set_artmode(%s) to %s", bool(enabled), self._host)
            import time
            last_status = None
            # Precompute selection candidate once to reduce available() calls
            selection_candidate = None
            try:
                art_client = self._make_art(tv_local)
                try:
                    current = art_client.get_current()
                except Exception:
                    current = None
                if isinstance(current, dict):
                    selection_candidate = current.get("content_id") or current.get("contentId")
                if not selection_candidate:
                    try:
                        avail = art_client.available() or []
                    except Exception:
                        avail = []
                    for item in avail:
                        image_id = None
                        if isinstance(item, dict):
                            image_id = item.get("id") or item.get("content_id") or item.get("contentId")
                        elif isinstance(item, str):
                            image_id = item
                        if not image_id:
                            continue
                        normalized = str(image_id)
                        normalized_dash = normalized.replace("_", "-")
                        if normalized_dash.upper().startswith("MY-"):
                            selection_candidate = image_id
                            break
                        if not selection_candidate and normalized_dash.upper().startswith("SAM-"):
                            selection_candidate = image_id
                try:
                    art_client.set_artmode(bool(enabled))
                    transport_ok = True
                except Exception as exc:  # noqa: BLE001
                    # Note: This often fires due to the TV's clientConnect handshake event
                    # being misinterpreted as a failure. Art Mode usually still activates.
                    _LOGGER.debug("ArtMode: set_artmode(%s) initial call on %s: %r", bool(enabled), self._host, exc)
                    if _is_command_transport_error(exc):
                        transport_ok = False

                # Verification + fallback loop (up to ~10s)
                for attempt in range(1, 3 + 1):
                    try:
                        status = art_client.get_artmode()
                        last_status = status
                        if status is not None:
                            transport_ok = True
                        _LOGGER.debug("ArtMode: attempt %s status=%s on %s", attempt, status, self._host)
                        if bool(enabled) and str(status).lower() in ("on", "true", "1"):
                            break
                        if not bool(enabled) and str(status).lower() in ("off", "false", "0", "none"):
                            break
                    except Exception as err:  # noqa: BLE001
                        if transport_ok is not True and _is_command_transport_error(err):
                            transport_ok = False
                        _LOGGER.debug("ArtMode: verification not available at attempt %s on %s", attempt, self._host)
                    # On enable, force-select an image to coax Art Mode ON (even if current exists)
                    if bool(enabled) and attempt in (1, 3):
                        try:
                            if selection_candidate:
                                _LOGGER.debug("ArtMode: selecting image %s on %s to force Art Mode on", selection_candidate, self._host)
                                art_client.select_image(selection_candidate, show=True)
                                transport_ok = True
                        except Exception as sel_err:
                            if transport_ok is not True and _is_command_transport_error(sel_err):
                                transport_ok = False
                            _LOGGER.debug("ArtMode: select image fallback failed on %s: %r", self._host, sel_err)
                    time.sleep(2)
                _LOGGER.debug("ArtMode: final status=%s on %s", last_status, self._host)
            except Exception as err:  # noqa: BLE001
                failure = err
                if _is_command_transport_error(err):
                    transport_ok = False
            finally:
                self._close_art_connection(tv_local, art_client)
            return last_status, failure, transport_ok

        state = "on" if enabled else "off"
        try:
            result = await self._async_run_blocking_contained(
                _set,
                ART_OPERATION_TIMEOUT_SECONDS,
            )
        except TvOperationAborted as err:
            if not verify:
                raise
            raise TvResetError(
                f"Art Mode {state} on {self._host} was stopped by a TV connection reset"
            ) from err
        except Exception as err:
            if _is_command_transport_error(err):
                self.health.command("art", False)
            if not verify or not isinstance(err, OSError):
                raise
            raise TvAsleepError from err
        status, failure, transport_ok = result if isinstance(result, tuple) else (None, None, None)
        reached = str(status).lower() if status is not None else None
        if reached in ("on", "true", "1"):
            self.health.power(True)
        if transport_ok is not None:
            self.health.command("art", transport_ok)
        if not verify:
            return
        wanted = ("on", "true", "1") if enabled else ("off", "false", "0", "none")
        if reached in wanted:
            return
        if reached is None:
            # The TV never reported a status: asleep, off the network, or the
            # Art channel did not answer within the bound.
            raise TvAsleepError from failure
        raise HomeAssistantError(
            f"Art Mode is still {reached} on {self._host}; the TV did not switch {state}"
        )

    async def async_preprocess_image(
        self, image_bytes: bytes, placement: crop_mod.Placement | None = None
    ) -> bytes:
        """Fit the image to 3840x2160 and return JPEG bytes.

        ``placement`` (from ``crop.place``, decided by the frame from the
        library's size and focus) wins; without it the fit mode decides from
        the pixels alone: 'smart' (no focus known: a centre crop), 'crop'
        (centre crop), 'fit' (black bars) or 'blur' (blurred sides). See
        ``crop.py``.
        """
        import io

        from PIL import ImageOps

        from .image_access import MAX_RENDER_IMAGE_PIXELS, display_dimensions, draft_jpeg, open_image

        mode = self._resize_mode

        def _process() -> bytes:
            with open_image(io.BytesIO(image_bytes)) as im:
                width, height = display_dimensions(im)
                swapped = im.size != (width, height)
                chosen = placement
                # Older rows can contain dimensions from the unrotated header.
                # Their crop or resize may stretch the transposed image.
                if swapped and chosen is not None:
                    crop_width, crop_height = width, height
                    if chosen.window is not None:
                        x0, y0, x1, y1 = chosen.window
                        crop_width *= x1 - x0
                        crop_height *= y1 - y0
                    if (chosen.kind == "resize" or chosen.window is not None) and not crop_mod._ratio_matches(crop_width, crop_height):
                        chosen = None
                chosen = chosen or crop_mod.place(width, height, None, mode)
                if im.width * im.height > MAX_RENDER_IMAGE_PIXELS:
                    target_w, target_h = crop_mod.TARGET_W, crop_mod.TARGET_H
                    if chosen.kind == "crop":
                        window = chosen.window or crop_mod.place(width, height, None, crop_mod.MODE_CROP).window
                        x0, y0, x1, y1 = window
                        target_w = ceil(target_w / max(x1 - x0, 1 / width))
                        target_h = ceil(target_h / max(y1 - y0, 1 / height))
                    draft_jpeg(im, (target_h, target_w) if swapped else (target_w, target_h))
                ImageOps.exif_transpose(im, in_place=True)
                return crop_mod.to_jpeg(crop_mod.render(im, chosen))

        return await asyncio.to_thread(_process)
    async def async_upload_image(
        self,
        image_bytes: bytes,
        matte: str = "none",
        source_file: str | None = None,
        tags: str | None = None,
        select: bool = True,
        placement: crop_mod.Placement | None = None,
        crop_fp: str | None = None,
        accept_legacy: bool = False,
        on_selected=None,
        still_valid: Callable[[], bool] | None = None,
        on_displayed: Callable[[], None] | None = None,
        require_awake: bool = False,
    ) -> str | None:
        """Upload an image, select it, and return the TV content ID.

        With ``select=False`` (prefetch) the image is uploaded or reused but
        the TV keeps showing what it shows now. ``on_selected`` runs only for
        an acknowledged selection, before tracking that upload.
        ``on_displayed`` observes a successful selection even if its matte fails.
        A queued prefetch can withdraw its request under the Art lock.
        ``require_awake`` is for a caller that does not check Art Mode first: a
        failure then counts against the TV only if REST says that it is on.
        """
        self._check_upload_breaker()
        if source_file:
            source_file = await asyncio.to_thread(
                _canonical_source_identity,
                self.hass,
                source_file,
            )

        async def _reuse_existing_upload() -> str | None:
            if not source_file or not self._db_path:
                return None

            await self._ensure_db(frame_only=True)

            def _find_existing_content_ids() -> list[str]:

                try:
                    with self._get_db(frame_only=True) as conn:
                        rows = conn.execute(
                            """
                            SELECT content_id
                            FROM art_library
                            WHERE source_file = ?
                              AND (crop_fp IS ? OR (? AND crop_fp IS NULL))
                            ORDER BY COALESCE(last_displayed_at, created_at) DESC
                            """,
                            (source_file, crop_fp, bool(accept_legacy)),
                        ).fetchall()
                    return [str(row[0]) for row in rows]
                except Exception as err:  # noqa: BLE001
                    _LOGGER.warning(
                        "Upload: existing source lookup failed for %r: %r",
                        artwork_source_for_log(source_file),
                        err,
                    )
                    raise

            existing_content_ids = await asyncio.to_thread(
                _find_existing_content_ids
            )
            if not existing_content_ids:
                return None

            selected_content_id = await self._async_select_image_id(
                existing_content_ids,
                matte=matte,
                require_available=True,
                select=select,
                on_displayed=on_displayed,
            )
            if selected_content_id:
                if select and on_selected is not None:
                    await on_selected(selected_content_id)
                await self.async_track_art(
                    selected_content_id,
                    tags=tags,
                    source_file=source_file,
                    crop_fp=crop_fp,
                )
                _LOGGER.info(
                    "Upload: reused existing content_id=%s for source=%r on host=%s",
                    selected_content_id,
                    artwork_source_for_log(source_file),
                    self._host,
                )
                return selected_content_id
            _LOGGER.debug(
                "Upload: tracked content IDs for source=%r are absent from "
                "target host=%s; uploading",
                artwork_source_for_log(source_file),
                self._host,
            )
            return None

        if source_file and self._db_path:
            async with self._art_lock:
                self._check_upload_breaker()
                if still_valid is not None and not still_valid():
                    return None
                existing_content_id = await _reuse_existing_upload()
            if existing_content_id:
                return existing_content_id

        try:
            processed = await self.async_preprocess_image(image_bytes, placement=placement)
        except UnsafeImageError as err:
            raise ArtworkDecodeError(str(err)) from err
        except Exception as err:  # noqa: BLE001 - local decode, never the TV
            # Pillow's UnidentifiedImageError is an OSError; callers must not
            # mistake a bad file for a TV that stopped answering.
            raise ArtworkDecodeError("cannot decode image: check the file and its format") from err
        _LOGGER.debug("Upload: processed image size=%s bytes for host=%s", len(processed), self._host)

        # Optional preflight removed to reduce chatter; rely on upload errors for feedback

        try:
            from samsungtvws import SamsungTVWS  # type: ignore  # noqa: F401
        except Exception as err:  # noqa: BLE001
            _LOGGER.warning("samsungtvws import failed, cannot upload image: %s", err)
            return

        def _make_client(timeout: float):
            # Force SSL websocket port 8002 for upload operations
            return self._make_tv(port=8002, timeout=timeout)

        def _upload_once():
            tv = _make_client(120)
            art_client = None
            try:
                _LOGGER.debug("Upload: starting art.upload on %s (matte=%s)", self._host, matte)
                # Pass matte to upload so it applies immediately if supported
                art_client = self._make_art(tv)
                _wrap_upload_socket(art_client)
                remote_filename = art_client.upload(processed, file_type="JPEG", matte=matte)
                _LOGGER.debug("Upload: art.upload returned filename=%s on %s", remote_filename, self._host)
                return remote_filename
            finally:
                self._close_art_connection(tv, art_client)

        displayed = False

        def _select_once(remote_filename: str) -> None:
            """Select an uploaded image without ever repeating the upload."""
            nonlocal displayed
            tv = _make_client(30)
            art_client = None
            try:
                # For change_matte and 3.0.5, "none" is the literal string
                # expected, while select_image prefers None to clear it.
                tv_matte = matte if matte else "none"
                art_client = self._make_art(tv)
                try:
                    sel_matte = None if tv_matte == "none" else tv_matte
                    art_client.select_image(remote_filename, show=True, matte=sel_matte)
                    displayed = True
                    _LOGGER.debug("Upload: select_image success on %s (matte=%s)", self._host, tv_matte)
                except TypeError:
                    # Fallback for older library versions without the matte keyword.
                    _LOGGER.debug("Upload: select_image does not support 'matte' keyword, falling back")
                    art_client.select_image(remote_filename, show=True)
                    displayed = True
                    if hasattr(art_client, "change_matte"):
                        final_matte = "none" if tv_matte == "none" else tv_matte
                        art_client.change_matte(
                            remote_filename,
                            matte_id=final_matte,
                        )
            finally:
                self._close_art_connection(tv, art_client)

        def _prime():
            tv = self._make_tv(timeout=ART_OPERATION_TIMEOUT_SECONDS)
            art = None
            try:
                art = self._make_art(tv)
                try:
                    art.supported()
                except Exception:
                    pass
                try:
                    art.get_artmode()
                except Exception:
                    pass
            finally:
                self._close_art_connection(tv, art)

        async def _counts() -> bool:
            """Whether a failure now says something about the TV."""
            if not require_awake:
                return True
            await self.async_tv_awake()
            return self.health.awake

        async with self._art_lock:
            self._check_upload_breaker()
            if still_valid is not None and not still_valid():
                return None
            # Another caller may have uploaded this source while preprocessing.
            existing_content_id = await _reuse_existing_upload()
            if existing_content_id:
                return existing_content_id

            # Retry a few times on transient art channel ConnectionFailure
            backoff_seconds = [0.75, 1.5, 2.5, 4.0]
            for attempt in range(1, 5 + 1):
                try:
                    await self._async_run_blocking_contained(
                        _prime, ART_OPERATION_TIMEOUT_SECONDS
                    )
                    await asyncio.sleep(0.3)
                except TvOperationAborted:
                    raise
                except Exception:
                    pass

                try:
                    res = await self._async_run_blocking_contained(
                        _upload_once,
                        120,
                    )
                except TvOperationAborted:
                    raise
                except Exception as err:  # noqa: BLE001
                    if self._art_lock.stale():
                        raise TvOperationAborted("Upload was aborted by a connection reset") from err
                    connection_failure = type(err).__name__ == "ConnectionFailure"
                    # samsungtvws wraps websocket receive timeouts in ConnectionFailure.
                    if _is_timeout(err) or (connection_failure and _is_timeout(err.__cause__)):
                        # The TV may have accepted the bytes before the timeout.
                        delay = self._record_upload_timeout(report=await _counts())
                        _LOGGER.warning(
                            "Upload timed out on host=%s (attempt %s); outcome unknown, "
                            "not retrying to avoid a duplicate%s",
                            self._host,
                            attempt,
                            f"; uploads paused for {delay:.0f} s" if delay else "",
                        )
                        raise UploadTimeoutError(str(err)) from err
                    if connection_failure and attempt < 5:
                        _LOGGER.debug("Upload ConnectionFailure on %s, retrying (attempt %s)", self._host, attempt)
                        await asyncio.sleep(backoff_seconds[attempt - 1])
                        continue
                    if await _counts():
                        self.health.upload("failed")
                    if _is_command_transport_error(err):
                        self.health.command("art", False)
                    raise
                break

            if res:
                self._reset_upload_breaker()
                self.health.upload("success")
                self.health.command("art", True)
                _LOGGER.info("Upload success on host=%s (attempt %s, content_id=%s)", self._host, attempt, res)
            elif await _counts():
                self.health.upload("failed")
            if res and not select:
                await self.async_track_art(
                    res, tags=tags, source_file=source_file, crop_fp=crop_fp
                )
                return str(res)
            if res:
                uploaded_content_id = str(res)
                try:
                    await self._async_run_blocking_contained(
                        lambda: _select_once(uploaded_content_id), 30
                    )
                except TvOperationAborted:
                    raise
                except Exception as err:  # noqa: BLE001
                    if displayed and on_displayed is not None:
                        on_displayed()
                    if _is_command_transport_error(err):
                        self.health.command("art", False)
                    if isinstance(err, TimeoutError):
                        _LOGGER.warning(
                            "Upload selection timed out on host=%s for content_id=%s; "
                            "not repeating the completed upload",
                            self._host,
                            res,
                        )
                    else:
                        _LOGGER.warning(
                            "Upload selection failed on host=%s for content_id=%s: %r; "
                            "not repeating the completed upload",
                            self._host,
                            res,
                            err,
                        )
                else:
                    if displayed and on_displayed is not None:
                        on_displayed()
                    self.health.command("art", True)
                    if on_selected is not None:
                        await on_selected(uploaded_content_id)
                finally:
                    await self.async_track_art(
                        res, tags=tags, source_file=source_file, crop_fp=crop_fp
                    )
                self._fire_art_changed(res)
            try:
                # Confirm selection by logging current content id
                diag_ok = await self._async_art_diagnostics_locked(max_ids=1)
                _LOGGER.debug("Upload post-check on %s: current=%s", self._host, diag_ok.get("current"))
            except TvOperationAborted:
                raise
            except Exception:
                pass
            return str(res) if res else None

    async def async_art_diagnostics(self, max_ids: int = 10) -> dict:
        """Collect Art Mode diagnostics via samsungtvws.

        Returns dict with supported, status, current id, available sample ids.
        """
        async with self._art_lock:
            return await self._async_art_diagnostics_locked(max_ids)

    async def _async_art_diagnostics_locked(self, max_ids: int = 10) -> dict:
        """Collect diagnostics while the caller owns ``_art_lock``."""
        try:
            from samsungtvws import SamsungTVWS  # type: ignore  # noqa: F401
        except Exception as err:  # noqa: BLE001
            _LOGGER.warning("Diagnostics: samsungtvws unavailable: %s", err)
            return {"error": str(err)}

        def _collect() -> dict:
            tv = self._make_tv(timeout=ART_OPERATION_TIMEOUT_SECONDS)
            art = None
            result: dict = {"host": self._host}
            try:
                try:
                    art = self._make_art(tv)
                except Exception as e:  # noqa: BLE001
                    result["connection_error"] = repr(e)
                    return result
                try:
                    result["supported"] = art.supported()
                except Exception as e:  # noqa: BLE001
                    result["supported_error"] = repr(e)
                try:
                    status = art.get_artmode()
                    result["status"] = status
                except Exception as e:  # noqa: BLE001
                    result["status_error"] = repr(e)
                try:
                    current = art.get_current()
                    result["current"] = current
                except Exception as e:  # noqa: BLE001
                    result["current_error"] = repr(e)
                try:
                    avail = art.available() or []
                    ids: list[str] = []
                    for item in avail:
                        image_id = None
                        if isinstance(item, dict):
                            image_id = item.get("id") or item.get("content_id") or item.get("contentId")
                        elif isinstance(item, str):
                            image_id = item
                        if image_id:
                            ids.append(image_id)
                        if len(ids) >= max_ids:
                            break
                    result["available_ids"] = ids
                except Exception as e:  # noqa: BLE001
                    result["available_error"] = repr(e)
                return result
            finally:
                self._close_art_connection(tv, art)

        data = await self._async_run_blocking_contained(
            _collect,
            ART_OPERATION_TIMEOUT_SECONDS,
        )
        _LOGGER.info("Diagnostics(Art): %s", data)
        return data

    async def async_add_local_art(
        self,
        file_path,
        tags,
        description,
        width,
        height,
        file_size,
        focus: dict | None = None,
        *,
        specified_tags: str = "",
        ai_succeeded: bool | None = None,
        insert_only: bool = False,
        from_library_sync: bool = False,
    ):
        """Add local art, with ``tags`` from the AI and separate specified tags.

        Legacy callers can omit ``ai_succeeded`` to infer success from their
        tags or description. Imports explicitly report whether analysis ran
        and reject a conflict with an existing row. ``from_library_sync``
        marks a file that may only be back after a purge.
        """
        await self._ensure_db()

        def _add():
            with self._get_db(write=True) as conn:
                _store_local_art(
                    conn, file_path, tags, description, width, height, file_size, focus,
                    specified_tags=specified_tags, ai_succeeded=ai_succeeded, insert_only=insert_only,
                )
                if from_library_sync:
                    library_db.note_rebuilt_row(conn)
        await self._db_write_job(_add)

    async def async_library_rebuild_pending(self) -> bool:
        """Whether a purged library is still being registered again."""
        await self._ensure_db()

        def _read():
            with self._get_db() as conn:
                return library_db.rebuild_pending(conn)

        return await async_executor_job(self.hass, _read)

    async def async_end_library_rebuild(self) -> None:
        """Count additions as new photos again."""
        await self._ensure_db()

        def _end():
            with self._get_db(write=True) as conn:
                library_db.end_rebuild(conn)

        await self._db_write_job(_end)

    async def async_get_untagged_local_art_paths(self) -> list[str]:
        """Return registered files the AI has not classified."""
        await self._ensure_db()

        def _read():
            with self._get_db() as conn:
                return [row["file_path"] for row in conn.execute(
                    "SELECT file_path FROM local_art WHERE ai_tagged_at IS NULL"
                )]
        return await self.hass.async_add_executor_job(_read)

    async def async_tag_local_art(
        self, path: str, tags: str, description: str, focus: dict | None = None
    ) -> bool:
        """Record AI results for a row the AI has not already classified.

        An AI focus is stored only where the row has none (a manual crop or
        an earlier focus is never replaced here). Specified tags and pending
        legacy playlist membership stay intact when the AI tags change.
        """
        await self._ensure_db()

        def _update():
            with self._get_db(write=True) as conn:
                if not conn.in_transaction:
                    conn.execute("BEGIN IMMEDIATE")
                return library_db.tag_local_art(conn, path, tags, description, focus)
        return await self._db_write_job(_update)

    async def async_get_local_art_paths(self) -> list[str]:
        """Return registered paths, or raise if a complete read is unavailable."""
        await self._ensure_db()
        def _get():
            with self._get_db() as conn:
                rows = conn.execute("SELECT file_path FROM local_art").fetchall()
                return [row["file_path"] for row in rows]
        return await async_executor_job(self.hass, _get)

    async def async_get_reserved_local_art_names(self) -> set[str]:
        """Read names reserved by registered rows, even when their files are missing."""
        await self._ensure_db()

        def _read():
            names = set()
            with self._get_db() as conn:
                for row in conn.execute("SELECT name, file_path FROM local_art"):
                    if row["file_path"]:
                        names.add(os.path.basename(row["file_path"]).casefold())
                    if row["name"]:
                        names.add(row["name"].casefold())
            return names

        return await async_executor_job(self.hass, _read)

    async def async_get_local_art_specified_tags(self, path: str) -> str | None:
        """Read only specified tags for an exact registered path, if it exists."""
        await self._ensure_db()

        def _read():
            with self._get_db() as conn:
                row = conn.execute("SELECT specified_tags FROM local_art WHERE file_path = ?", (path,)).fetchone()
                return row["specified_tags"] if row is not None else None

        return await async_executor_job(self.hass, _read)

    async def async_remove_local_art_by_path(self, path: str, confirm: Callable[[], bool] | None = None) -> bool | None:
        """Remove a local_art entry by file path (stale entry cleanup).

        ``confirm`` runs in the worker before the database opens. None means
        that it kept the entry and nothing was written.
        """
        def _remove():
            if confirm is not None and not confirm():
                return None
            with self._get_db(write=True) as conn:
                conn.execute("DELETE FROM local_art WHERE file_path = ?", (path,))
                conn.commit()
                return True

        try:
            await self._ensure_db()
            return await self._db_write_job(_remove)
        except Exception as err:
            _LOGGER.error("Failed to remove stale library entry '%s': %s", os.path.basename(path), err)
            raise

    async def async_remove_duplicate_local_art(self) -> int:
        """Remove duplicate local_art entries (keep newest per file_path). Returns count removed."""
        def _dedup():
            with self._get_db(write=True) as conn:
                # Keep the row with the highest rowid for each file_path
                cursor = conn.execute(
                    "DELETE FROM local_art WHERE rowid NOT IN "
                    "(SELECT MAX(rowid) FROM local_art GROUP BY file_path)"
                )
                removed = cursor.rowcount
                conn.commit()
                return removed

        try:
            await self._ensure_db()
            return await self._db_write_job(_dedup)
        except Exception as err:
            _LOGGER.error("Failed to remove duplicate library entries: %s", err)
            raise

    async def async_purge_database(self) -> None:
        """Wipe all library and local metadata while keeping connection tokens."""
        refuse_uncovered_write(self.hass, "Purge Database", reason=PURGE_REFUSAL)
        if not self._db_path:
            return

        def _purge():
            with self._get_db(write=True) as conn:
                conn.execute("DELETE FROM art_library")
                conn.execute("DELETE FROM local_art")
                library_db.start_rebuild(conn)  # what comes back is not new
                conn.commit()

        try:
            await self._ensure_db()
            await self._db_write_job(_purge)
        except Exception as err:
            _LOGGER.error("Failed to purge database: %s", err)
            raise HomeAssistantError(f"Failed to purge database: {err}") from err


