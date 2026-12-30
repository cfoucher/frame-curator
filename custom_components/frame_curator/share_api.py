"""Share API served by the library primary.

Clients (and the primary itself over loopback) read the library table, the
full images and the thumbnails through these views. Home Assistant's own
authentication is deliberately not used: every request must carry a client
key (``Authorization: Bearer <key>``) checked against the share context. A
Home Assistant access token is just an unknown key here.

Names from the URL are validated against ``local_art.name`` before any file
access, and the resulting path must stay under its base directory.
"""

from __future__ import annotations

import asyncio
import dataclasses
import logging
import os
import sqlite3
import weakref
from contextlib import AsyncExitStack, closing
from dataclasses import dataclass
from http import HTTPStatus
from pathlib import Path
from time import monotonic
from typing import TYPE_CHECKING

from aiohttp import hdrs, web
from homeassistant.components.http import HomeAssistantView
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError

from .const import DOMAIN, MIN_CLIENT_HEADER, MIN_CLIENT_VERSION
from .file_access import LIBRARY_IMAGE_SUFFIXES, image_content_type
from .library_db import changes_since, library_schema, max_revision, published_epoch
from .library_guard import async_run_library_job
from .share_auth import ClientKey, LastSeen, verify
from .thumbs import (
    PREVIEW_CONTENT_TYPE,
    RENDER_CONCURRENCY,
    ensure_thumb,
    file_sha256,
    preview_edge,
    preview_path,
    previews_allowed,
    render_lock,
    store_sha256,
)

if TYPE_CHECKING:
    pass

_LOGGER = logging.getLogger(__name__)

SHARE_CONTEXT_KEY = "share_context"
_VIEWS_REGISTERED_KEY = "share_views_registered"
_REFUSED_KEY_LOG = "share_refused_key_log"
_REFUSED_KEY_LOG_INTERVAL = 60
_REFUSED_KEY_LOG_CAP = 256
URL_PREFIX = "/api/frame_curator/share"
# The thumb view waits this long for a render slot, then answers 503.
RENDER_WAIT_SECONDS = 10.0
RENDER_RETRY_AFTER = 5
# Marker from ``_file``: the file must be rendered before it can be served.
_NEEDS_RENDER = object()
_LOOP_SLOTS: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Semaphore] = (
    weakref.WeakKeyDictionary()
)


def _loop_render_slots() -> asyncio.Semaphore:
    """The running loop's view render slots, created on first use."""
    loop = asyncio.get_running_loop()
    slots = _LOOP_SLOTS.get(loop)
    if slots is None:
        slots = _LOOP_SLOTS[loop] = asyncio.Semaphore(RENDER_CONCURRENCY)
    return slots


@dataclass(frozen=True)
class ShareContext:
    """What a loaded library primary exposes through the share API."""

    db_path: str
    library_dir: str
    thumbs_dir: str
    keys: list[ClientKey]
    last_seen: LastSeen | None = None
    inbox_dir: str | None = None

def get_share_context(hass: HomeAssistant) -> ShareContext | None:
    """Return the share context, or None when this box is not a loaded primary."""
    return hass.data.get(DOMAIN, {}).get(SHARE_CONTEXT_KEY)


def register_share_views(hass: HomeAssistant) -> None:
    """Register the share views once per Home Assistant instance."""
    data = hass.data.setdefault(DOMAIN, {})
    if data.get(_VIEWS_REGISTERED_KEY):
        return
    hass.http.register_view(ShareLibraryView(hass))
    hass.http.register_view(ShareImageView(hass))
    hass.http.register_view(ShareThumbView(hass))
    data[_VIEWS_REGISTERED_KEY] = True


def _connect_ro(db_path: str) -> sqlite3.Connection:
    uri = Path(db_path).resolve().as_uri() + "?mode=ro"
    return sqlite3.connect(uri, uri=True)


def _etag_matches(header: str | None, etag: str) -> bool:
    """True when an ``If-None-Match`` header lists ``etag`` (or ``*``)."""
    if header is None:
        return False
    tags = {tag.strip() for tag in header.split(",")}
    return etag in tags or "*" in tags


def library_headers(etag: str | None) -> dict[str, str]:
    """The headers of a ``/library`` reply, 200 or 304."""
    headers = {MIN_CLIENT_HEADER: MIN_CLIENT_VERSION}
    if etag is not None:
        headers[hdrs.ETAG] = etag
    return headers


def _not_found() -> web.Response:
    return web.Response(status=HTTPStatus.NOT_FOUND)


def _unauthorized() -> web.Response:
    return web.Response(status=HTTPStatus.UNAUTHORIZED)


class _ShareView(HomeAssistantView):
    """Common gate: a loaded primary and a valid client key."""

    requires_auth = False

    def __init__(self, hass: HomeAssistant) -> None:
        self.hass = hass

    def _log_refused_key(self, remote: str) -> None:
        # Shared by all share routes. The cap also bounds logging and memory
        # when requests arrive from many different addresses.
        last_logged = self.hass.data[DOMAIN].setdefault(_REFUSED_KEY_LOG, {})
        now = monotonic()
        while last_logged:
            address = next(iter(last_logged))
            if last_logged[address] > now - _REFUSED_KEY_LOG_INTERVAL:
                break
            del last_logged[address]
        if remote not in last_logged and len(last_logged) < _REFUSED_KEY_LOG_CAP:
            last_logged[remote] = now
            _LOGGER.warning("Refused library share key from %s", remote)

    def _authorize(
        self, request: web.Request
    ) -> tuple[ShareContext | None, web.Response | None]:
        # Read per request so revocation applies to the very next request.
        context = get_share_context(self.hass)
        if context is None:
            return None, _not_found()
        # The header value is never logged.
        key = verify(request.headers.get(hdrs.AUTHORIZATION), context.keys)
        if key is None:
            self._log_refused_key(request.remote or "unknown address")
            return None, _unauthorized()
        if context.last_seen is not None:
            context.last_seen.touch(key.key_id)
        return context, None

class ShareLibraryView(_ShareView):
    """The library table as a change set."""

    url = f"{URL_PREFIX}/library"
    name = "api:frame_curator:share:library"

    async def get(self, request: web.Request) -> web.Response:
        context, denied = self._authorize(request)
        if denied is not None:
            return denied

        raw_since = request.query.get("since")
        since: int | None = None
        if raw_since is not None:
            try:
                since = int(raw_since)
            except ValueError:
                return web.Response(status=HTTPStatus.BAD_REQUEST)
        epoch = request.query.get("epoch")
        if_none_match = request.headers.get(hdrs.IF_NONE_MATCH)

        def _read() -> tuple[str, dict | None]:
            with closing(_connect_ro(context.db_path)) as conn:
                conn.execute("BEGIN")
                etag = f'"{published_epoch(conn)}-{max_revision(conn)}"'
                if _etag_matches(if_none_match, etag):
                    return etag, None
                change_set = changes_since(conn, since, epoch)
            etag = f'"{change_set.epoch}-{change_set.revision}"'
            return etag, dataclasses.asdict(change_set)

        def _reply(result):
            etag, body = result
            if body is None:
                return web.Response(status=HTTPStatus.NOT_MODIFIED, headers=library_headers(etag))
            return self.json(body, headers=library_headers(etag))

        try:
            return _reply(await self.hass.async_add_executor_job(_read))
        except (HomeAssistantError, OSError, ValueError, sqlite3.Error) as err:
            _LOGGER.warning("Share API: cannot read the library database: %s", err)
            return web.Response(status=HTTPStatus.SERVICE_UNAVAILABLE)

class _FixedETagFileResponse(web.FileResponse):
    """A FileResponse whose ETag is a known content hash, not mtime-size.

    With ``etag=None`` the response carries no ETag at all.

    It never serves a precompressed sibling (``<name>.gz``/``<name>.br``):
    aiohttp would pick one from ``Accept-Encoding`` without the containment
    check the view applied to the resolved file. The sibling lookup is told
    the client accepts no encoding (aiohttp 3.9 and 3.10+ hook names).
    """

    def __init__(self, path: Path, etag: str | None, content_type: str | None = None) -> None:
        super().__init__(path)
        self._fixed_etag = etag
        if content_type:
            # aiohttp keeps a Content-Type set before prepare().
            self.content_type = content_type

    def _get_file_path_stat_encoding(self, accept_encoding: str):  # noqa: ARG002
        return super()._get_file_path_stat_encoding("")  # type: ignore[misc]

    def _get_file_path_stat_and_gzip(self, check_for_gzipped_file: bool):  # noqa: ARG002
        return super()._get_file_path_stat_and_gzip(False)  # type: ignore[misc]

    @property
    def etag(self):  # type: ignore[override]
        return web.FileResponse.etag.fget(self)

    @etag.setter
    def etag(self, value) -> None:  # noqa: ARG002 - aiohttp sets mtime-size
        web.FileResponse.etag.fset(self, self._fixed_etag)


def _file_under(base_dir: str, name: str) -> Path | None:
    """Blocking: ``base_dir/name`` if it is an existing file directly inside."""
    base = Path(base_dir).resolve()
    try:
        path = (base / name).resolve()
    except (OSError, ValueError):
        return None
    if path.parent != base or not path.is_file():
        return None
    return path


class _ShareFileView(_ShareView):
    """Serve a library file by its validated name."""

    def _file(self, context: ShareContext, name: str, edge: int) -> Path | None:
        """Blocking: the file to serve, or None. ``edge`` is the preview size asked for."""
        raise NotImplementedError

    def _hash(
        self, context: ShareContext, name: str, path: Path, sha256: str | None
    ) -> str | None:
        """Blocking: the image's sha256 as far as this view needs it."""
        return sha256

    async def _render(self, context: ShareContext, name: str) -> web.Response | None:
        """Produce a file ``_file`` reported as ``_NEEDS_RENDER``.

        Returns a response to send instead (busy), or None to look again.
        """
        return None

    def _etag(self, sha256: str, edge: int) -> str:
        """The unquoted ETag for a file whose image hash is ``sha256``."""
        return sha256

    async def get(self, request: web.Request, name: str) -> web.StreamResponse:
        context, denied = self._authorize(request)
        if denied is not None:
            return denied

        if (
            not name
            or name != os.path.basename(name)
            or Path(name).suffix.lower() not in LIBRARY_IMAGE_SUFFIXES
        ):
            return _not_found()

        edge = preview_edge(request.query.get("width"))

        def _locate() -> tuple[Path, str | None] | object | None:
            with closing(_connect_ro(context.db_path)) as conn:
                schema = '"' + library_schema(conn).replace('"', '""') + '"'
                row = conn.execute(
                    f"SELECT sha256 FROM {schema}.local_art WHERE name = ?",
                    (name,),
                ).fetchone()
            if row is None:
                return None
            path = self._file(context, name, edge)
            if path is None or path is _NEEDS_RENDER:
                return path
            return path, self._hash(context, name, path, row[0])

        try:
            found = await self.hass.async_add_executor_job(_locate)
            if found is _NEEDS_RENDER:
                busy = await self._render(context, name)
                if busy is not None:
                    return busy
                found = await self.hass.async_add_executor_job(_locate)
        except sqlite3.Error as err:
            _LOGGER.warning("Share API: cannot read the library database: %s", err)
            return web.Response(status=HTTPStatus.SERVICE_UNAVAILABLE)
        if found is None or found is _NEEDS_RENDER:
            return _not_found()

        path, sha256 = found
        content_type = self._content_type(name)
        etag_value = self._etag(sha256, edge) if sha256 else None
        if etag_value is None:
            return _FixedETagFileResponse(path, None, content_type)
        etag = f'"{etag_value}"'
        if _etag_matches(request.headers.get(hdrs.IF_NONE_MATCH), etag):
            return web.Response(
                status=HTTPStatus.NOT_MODIFIED, headers={hdrs.ETAG: etag}
            )
        return _FixedETagFileResponse(path, etag_value, content_type)

    def _content_type(self, name: str) -> str:
        """The Content-Type served for ``name`` (aiohttp would guess it from
        the file name, which is wrong for an AVIF preview of a PNG)."""
        return image_content_type(name)


class ShareImageView(_ShareFileView):
    """The full original (any library format). Its ETag is the image's sha256."""

    url = f"{URL_PREFIX}/image/{{name}}"
    name = "api:frame_curator:share:image"

    def _file(self, context: ShareContext, name: str, edge: int) -> Path | None:
        return _file_under(context.library_dir, name)

    def _hash(
        self, context: ShareContext, name: str, path: Path, sha256: str | None
    ) -> str | None:
        """Compute and store a hash the backfill has not reached yet."""
        if sha256:
            return sha256
        try:
            sha256 = file_sha256(path)
        except OSError as err:
            _LOGGER.debug("Share API: cannot hash %s: %s", name, err)
            return None
        try:
            store_sha256(context.db_path, name, sha256)
        except sqlite3.Error as err:
            _LOGGER.warning("Share API: cannot store the hash of %s: %s", name, err)
        return sha256


class ShareThumbView(_ShareFileView):
    """A preview, rendered on first request when missing (``?width=960``: the large one).

    Its ETag is the image's sha256 plus the size, format and render version, so
    it never equals the image's ETag and changes when the render settings do.
    """

    url = f"{URL_PREFIX}/thumb/{{name}}"
    name = "api:frame_curator:share:thumb"

    def _file(self, context: ShareContext, name: str, edge: int) -> Path | object | None:
        if not previews_allowed(context.thumbs_dir, context.library_dir, context.inbox_dir):
            return None
        preview = preview_path(context.thumbs_dir, name, edge)
        path = _file_under(str(preview.parent), preview.name)
        if path is not None:
            return path
        # Render only from a source that is really inside the library.
        if _file_under(context.library_dir, name) is None:
            return None
        return _NEEDS_RENDER

    async def _render(self, context: ShareContext, name: str) -> web.Response | None:
        # Wait for a render slot on the event loop, not in an executor thread:
        # a thread blocked on the render semaphore would idle a shared worker.
        slots = _loop_render_slots()
        async with AsyncExitStack() as held:
            try:
                async with asyncio.timeout(RENDER_WAIT_SECONDS):
                    # The slot first: an import waits for this lock, but not for a slot.
                    await slots.acquire()
                    held.callback(slots.release)
                    # A second request for this photo finds both files made.
                    await held.enter_async_context(render_lock(context.thumbs_dir, name))
            except TimeoutError:
                return _render_busy()
            # Holds the lock until the worker ends, also when the request is cancelled.
            await async_run_library_job(
                self.hass, ensure_thumb,
                Path(context.library_dir), Path(context.thumbs_dir), name, context.inbox_dir,
            )
        return None

    def _etag(self, sha256: str, edge: int) -> str:
        return f"{sha256}-{edge}-avif-1"

    def _content_type(self, name: str) -> str:
        return PREVIEW_CONTENT_TYPE


def _render_busy():
    return web.Response(
        status=HTTPStatus.SERVICE_UNAVAILABLE,
        headers={hdrs.RETRY_AFTER: str(RENDER_RETRY_AFTER)},
    )
