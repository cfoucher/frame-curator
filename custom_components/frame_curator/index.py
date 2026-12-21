"""The card index and the local thumbnail and image views.

The card reads one index per frame over the websocket command
``frame_curator/index``. It is built from the replica (the
library part, the same on every frame) and the frame's runtime and DB (the
frame part), with signed URLs to this box's own views:

* ``LocalThumbView`` serves the frame cache's thumbnail, fetching it from the
  library source on a miss (``FrameCache.thumb``).
* ``LocalImageView`` serves the full image from the frame cache, or streams it
  from the library source without writing it to the cache.

Built indexes are cached per frame and dropped on every frame listener call
(playlist, rule, favourite and upload changes) and every sync result.
"""

from __future__ import annotations

import asyncio
import logging
import mimetypes
import os
import sqlite3
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import timedelta
from http import HTTPStatus
from pathlib import Path
from typing import TYPE_CHECKING, Any, BinaryIO
from urllib.parse import quote

import aiohttp
import voluptuous as vol
from aiohttp import hdrs, web
from homeassistant.components import websocket_api
from homeassistant.components.http import HomeAssistantView
from homeassistant.components.http.auth import async_sign_path
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.util import dt as dt_util

from . import crop as crop_mod
from . import frame_store, replica, roles, saved_rotations
from .cache import check_name
from .const import CONF_DUID, DOMAIN
from .database import sqlite_connection, sqlite_readonly
from .enrolled_frames import frame_storage_for
from .file_access import image_content_type, is_library_image
from .library_guard import async_run_library_job
from .primary_writer import enrolled_writes_required
from .rules import normalize_tag, picture_id
from .share_client import CHUNK_SIZE, SourceError
from .sync import SIGNAL_SYNC_STATUS
from .targets import loaded_frame_target, loaded_frame_targets
from .verified_artwork import _bounded_tag_text

if TYPE_CHECKING:
    from .frame_runtime import FrameRuntime
    from .prepared_artwork import GalleryMember, GuardedPreparedArtwork

_LOGGER = logging.getLogger(__name__)

LOCAL_PATH = "/api/frame_curator/local"
SIGN_EXPIRY = timedelta(hours=12)
# A token's signed URLs are handed out for at most half the URL lifetime, so
# every URL a card receives stays valid for at least six hours.
_SIGNED_REUSE_SECONDS = SIGN_EXPIRY.total_seconds() / 2
# Refresh tokens whose signed URLs are kept (the oldest set is dropped).
_SIGNED_TOKENS = 8
# Signed names no longer in the library tolerated before a prune.
_SIGNED_SLACK = 256
INDEX_KEY = "card_index"
_THUMB_CONTENT_TYPE = "image/jpeg"
_FALLBACK_MIME = "application/octet-stream"
_CACHE_CONTROL = "private, max-age=3600"

# Thumbnail requests that may fetch or read at once. Taken on the event loop
# before any executor or network work, so waiters hold no worker thread.
_THUMB_SEMAPHORE = asyncio.Semaphore(4)


# -- signed URLs --------------------------------------------------------------


def local_path(kind: str, name: str) -> str:
    """The unsigned path of a local view for ``name`` (``thumb`` or ``image``)."""
    return f"{LOCAL_PATH}/{kind}/{quote(name, safe='')}"


@callback
def signed_local_url(
    hass: HomeAssistant,
    kind: str,
    name: str,
    expiration: timedelta = SIGN_EXPIRY,
    *,
    refresh_token_id: str | None = None,
    use_content_user: bool = False,
) -> str:
    """A signed URL of a local view; signed paths pass ``requires_auth``.

    ``async_sign_path`` returns the decoded path, so a name with a space,
    ``#`` or ``?`` would break the URL; the quoted path is put back. The
    signature covers the decoded path, which is what the request presents.
    """
    path = local_path(kind, name)
    signed = async_sign_path(
        hass,
        path,
        expiration,
        refresh_token_id=refresh_token_id,
        use_content_user=use_content_user,
    )
    # The decoded path may itself hold "?"; the query (authSig only) is last.
    return f"{path}?{signed.rpartition('?')[2]}"


def content_type_for(name: str) -> str:
    """The MIME type a library file name implies.

    Library formats map explicitly (2.1.2; ``mimetypes`` tables differ between
    Python versions); other names fall back to ``mimetypes``.
    """
    if is_library_image(name):
        return image_content_type(name)
    return mimetypes.guess_type(name)[0] or _FALLBACK_MIME


# -- the index ----------------------------------------------------------------


def split_tags(raw: str | None) -> list[str]:
    """Normalised tags of a comma string, in order, without duplicates."""
    tags: list[str] = []
    for part in (raw or "").split(","):
        tag = normalize_tag(part)
        if tag and tag not in tags:
            tags.append(tag)
    return tags


def _title(name: str) -> str:
    return os.path.splitext(name)[0] or name


@dataclass
class _Built:
    """One frame's index without URLs (they are added per caller)."""

    frame: FrameRuntime
    generated: str
    frame_part: dict[str, Any]
    items: list[dict[str, Any]]
    tags: list[dict[str, Any]]


@dataclass
class _GalleryRows:
    """Replica identity metadata captured from the same snapshot as the items."""

    tag: str
    epoch: str | None = None
    members: list[GalleryMember] = field(default_factory=list)


@dataclass
class _SignedUrls:
    """One refresh token's signed URLs by name: (thumb, full)."""

    signed_at: float
    urls: dict[str, tuple[str, str]] = field(default_factory=dict)


def _frame_rows(db_path: str, storage=None, *, read_only: bool = False) -> tuple[set[str], dict[str, str], dict[str, str]]:
    """Blocking: the frame's favourites, its uploads still on the TV, and when
    each item was last shown on it."""
    if storage is not None:
        storage.validate_frame(db_path)
    connect = sqlite_readonly if storage is not None or read_only else sqlite_connection
    with connect(db_path) as conn:
        try:
            favourites = frame_store.favorites(conn)
        except sqlite3.OperationalError:
            favourites = set()
        try:
            uploaded = frame_store.uploaded_by_name(conn)
        except sqlite3.OperationalError:
            uploaded = {}
        try:
            shown = frame_store.last_shown(conn)
        except sqlite3.OperationalError:
            shown = {}
    return favourites, uploaded, shown


def _crop_fields(row: dict, mode: str) -> dict[str, Any]:
    """The frame's crop decision for the card (2.0.4), or None for an unknown size."""
    focus = crop_mod.parse_focus(row.get("focus"))
    width, height = row.get("width"), row.get("height")
    decision = None
    if isinstance(width, int) and isinstance(height, int) and width > 0 and height > 0:
        decision = crop_mod.as_payload(crop_mod.place(width, height, focus, mode))
    return {
        "crop": decision,
        "focus_source": focus.get("source") if focus else None,
        "focus_box": focus.get("box") if focus else None,
        "keep_whole": bool(focus and focus.get("keep_whole")),
    }


def build_index_data(
    replica_path: str,
    frame_db_path: str,
    cache_names: Callable[[], set[str]],
    mode: str = crop_mod.MODE_SMART,
    storage=None,
    gallery: _GalleryRows | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[str], list[str], dict[str, str]]:
    """Blocking: (items, tag summary, favourites, on-TV names, on-TV name -> content id).

    Items carry no URLs; they are signed per caller. ``cached`` comes from
    one listing of the cache directory. ``crop`` is the decision for this
    frame's fit ``mode``.
    """
    if storage is not None:
        storage.validate_replica()
    connect = sqlite_readonly if storage is not None or gallery is not None else sqlite_connection
    with connect(replica_path) as conn:
        if gallery is not None:
            conn.execute("BEGIN")
            gallery.epoch, _ = replica.replica_state(conn)
        elif storage is None:
            replica.ensure_replica_schema(conn)
        rows = replica.all_rows(conn)
    favourites, uploaded, shown = _frame_rows(frame_db_path, storage, read_only=gallery is not None)
    try:
        cached = cache_names()
    except OSError as err:
        _LOGGER.warning("Card index: cannot list the frame cache: %s", err)
        cached = set()

    counts: dict[str, int] = {}
    items: list[dict[str, Any]] = []
    for row in rows:
        name = row["name"]
        tags = split_tags(row["tags"])
        if gallery is not None and gallery.tag in tags:
            gallery.members.append((name, row["revision"], row["sha256"], row["file_size"]))
        for tag in tags:
            counts[tag] = counts.get(tag, 0) + 1
        items.append(
            {
                "id": name,
                # 3.4.0: the picture ID (no '#') that +#id / -#id rule terms use.
                "pid": picture_id(name),
                "title": _title(name),
                "tags": tags,
                "processed_at": row["processed_at"],
                # 2.1.0, optional for older cards: last shown on this frame.
                "last_shown": shown.get(name),
                "cached": name in cached,
                "description": row["description"] or "",
                "width": row["width"],
                "height": row["height"],
                **_crop_fields(row, mode),
            }
        )
    summary = [
        {"tag": tag, "count": count}
        for tag, count in sorted(counts.items(), key=lambda item: (-item[1], item[0]))
    ]
    on_tv = sorted(name for name in uploaded if not name.startswith(frame_store.ONEOFF_PREFIX))
    # 2.1.0: name -> content_id on the TV, so the card can name the art on
    # screen (the media player's content_id attribute).
    on_tv_ids = {name: uploaded[name] for name in on_tv}
    return items, summary, sorted(favourites), on_tv, on_tv_ids


class CardIndex:
    """Per-frame index cache with invalidation, and per-token signed URLs.

    Indexes are cheap to rebuild (one executor pass) and are dropped on every
    frame event and sync result. Signatures are the expensive part (two JWS
    per item, on the loop), so they live apart from the indexes: kept per
    refresh token for up to six hours, made only for names that token has
    not been given yet.
    """

    def __init__(self, hass: HomeAssistant) -> None:
        self.hass = hass
        self._built: dict[str, _Built] = {}
        self._locks: dict[str, asyncio.Lock] = {}
        # Bumped by every invalidation; a build started before one is not kept.
        self._generation = 0
        # Frame entry id -> (runtime it listens to, unsubscribe).
        self._listening: dict[str, tuple[FrameRuntime, Callable[[], None]]] = {}
        # Refresh token id -> its signed URLs; survives index rebuilds.
        self._signed: dict[str | None, _SignedUrls] = {}

    @callback
    def invalidate(self, entry_id: str | None = None) -> None:
        """Drop one frame's index, or every index when ``entry_id`` is None."""
        self._generation += 1
        if entry_id is None:
            self._built.clear()
        else:
            self._built.pop(entry_id, None)

    @callback
    def async_shutdown(self) -> None:
        for _frame, unsub in self._listening.values():
            unsub()
        self._listening.clear()
        self._built.clear()
        self._signed.clear()

    @callback
    def _listen(self, entry_id: str, frame: FrameRuntime) -> None:
        current = self._listening.get(entry_id)
        if current is not None and current[0] is frame:
            return
        if current is not None:
            current[1]()
        # Every frame's index: a fill on one frame changes the shared cache,
        # so the other frames' ``cached`` flags move too.
        unsub = frame.async_add_listener(self.invalidate)
        self._listening[entry_id] = (frame, unsub)

    async def _base(self, entry_id: str, frame: FrameRuntime) -> _Built:
        # Every loaded frame, not only this one: any frame's fill changes
        # this frame's ``cached`` flags.
        self._listen(entry_id, frame)
        for target in loaded_frame_targets(self.hass):
            if target.runtime.frame is not None:
                self._listen(target.entry.entry_id, target.runtime.frame)
        lock = self._locks.setdefault(entry_id, asyncio.Lock())
        async with lock:
            built = self._built.get(entry_id)
            if built is not None and built.frame is frame:
                return built
            generation = self._generation
            built = await self._build(entry_id, frame)
            if generation == self._generation:
                self._built[entry_id] = built
            return built

    async def _build(self, entry_id: str, frame: FrameRuntime, gallery: _GalleryRows | None = None) -> _Built:
        playlist = frame.playlist()
        rule = frame.rule()
        library = frame.library
        mode = getattr(frame, "_fit_mode", lambda: crop_mod.MODE_SMART)()
        if mode not in crop_mod.MODES:
            mode = crop_mod.MODE_SMART
        args = (library.replica_path, frame.db_path, library.cache.names, mode, frame_storage_for(library))
        if gallery is None:
            data = await self.hass.async_add_executor_job(build_index_data, *args)
        else:
            # Keep the prepared lease until the replica worker settles, even on cancellation.
            data = await async_run_library_job(self.hass, build_index_data, *args, gallery)
        items, tags, favourites, on_tv, on_tv_ids = data
        return _Built(
            frame=frame,
            generated=dt_util.utcnow().isoformat(),
            frame_part={
                "entry_id": entry_id,
                "rule": rule,
                "cursor": playlist.cursor,
                "playlist": list(playlist.names),
                "favorites": favourites,
                "on_tv": on_tv,
                "on_tv_ids": on_tv_ids,
                # 2.0.4: the frame's Image fit, and whether this box can
                # edit crops (the library primary; clients are read-only).
                "fit": mode,
                "crop_edit": getattr(library, "primary", None) is not None,
                # 3.5.0: the saved rotation this frame is on, or None.
                "saved": frame.saved_link(),
            },
            items=items,
            tags=tags,
        )

    async def async_get(
        self, entry_id: str, frame: FrameRuntime, refresh_token_id: str | None
    ) -> dict[str, Any]:
        """The signed index for one frame, for the caller's refresh token."""
        built = await self._base(entry_id, frame)
        return self._signed_index(built, refresh_token_id)

    async def _async_get_bound(
        self, entry_id: str, frame: FrameRuntime, refresh_token_id: str | None,
        gallery: dict[str, str], guard: GuardedPreparedArtwork,
    ) -> dict[str, Any] | None:
        """Read an uncached index and sign it only if its complete membership agrees."""
        self._listen(entry_id, frame)
        generation = self._generation
        replica_path = frame.library.replica_path
        rows = _GalleryRows(gallery["tag"])
        try:
            built = await self._build(entry_id, frame, rows)
        except (OSError, ValueError, sqlite3.Error, ServiceValidationError):
            return None
        if (
            self._generation != generation or _frame(self.hass, entry_id) is not frame
            or frame.library.replica_path != replica_path
            or guard._binding_for_members(entry_id, rows.tag, rows.epoch, tuple(rows.members)) != gallery["binding"]
        ):
            return None
        return {**self._signed_index(built, refresh_token_id), "gallery": gallery}

    @callback
    def _signed_index(self, built: _Built, refresh_token_id: str | None) -> dict[str, Any]:
        urls = self._urls(refresh_token_id, [item["id"] for item in built.items])
        return {
            "generated": built.generated,
            "frame": built.frame_part,
            "items": [
                {**item, "thumb": urls[item["id"]][0], "full": urls[item["id"]][1]}
                for item in built.items
            ],
            "tags": built.tags,
        }

    @callback
    def _urls(
        self, refresh_token_id: str | None, names: list[str]
    ) -> dict[str, tuple[str, str]]:
        """The token's signed URLs, signing only the names it has not been given."""
        # Wall clock, not monotonic: monotonic stalls across a host suspend,
        # which would keep reusing URLs past their signed expiry.
        now = time.time()
        signed = self._signed.get(refresh_token_id)
        if signed is None or now - signed.signed_at >= _SIGNED_REUSE_SECONDS:
            self._signed.pop(refresh_token_id, None)
            if len(self._signed) >= _SIGNED_TOKENS:
                oldest = min(self._signed, key=lambda key: self._signed[key].signed_at)
                self._signed.pop(oldest)
            signed = self._signed[refresh_token_id] = _SignedUrls(signed_at=now)
        urls = signed.urls
        hass = self.hass
        for name in names:
            if name not in urls:
                urls[name] = (
                    signed_local_url(hass, "thumb", name, refresh_token_id=refresh_token_id),
                    signed_local_url(hass, "image", name, refresh_token_id=refresh_token_id),
                )
        if len(urls) > len(names) + _SIGNED_SLACK:
            # Names left the library: keep only the current ones.
            signed.urls = urls = {name: urls[name] for name in names}
        return urls


def card_index(hass: HomeAssistant) -> CardIndex:
    """The domain's card index cache (created by ``async_setup_index``)."""
    data = hass.data.setdefault(DOMAIN, {})
    index = data.get(INDEX_KEY)
    if index is None:
        index = data[INDEX_KEY] = CardIndex(hass)
    return index


def _frame(hass: HomeAssistant, entry_id: str) -> FrameRuntime | None:
    target = loaded_frame_target(hass, entry_id)
    if target is None:
        return None
    return target.runtime.frame


def _media_player_entity(hass: HomeAssistant, entry) -> str | None:
    unique_id = entry.data.get(CONF_DUID) or entry.entry_id
    return er.async_get(hass).async_get_entity_id("media_player", DOMAIN, unique_id)


@websocket_api.websocket_command({
    vol.Required("type"): f"{DOMAIN}/index",
    vol.Required("entry_id"): str,
    vol.Optional("gallery"): {
        vol.Required("tag"): str,
        vol.Required("binding"): vol.Match(r"[0-9a-f]{64}\Z"),
    },
})
@websocket_api.async_response
async def websocket_index(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict
) -> None:
    """Return one frame's card index."""
    entry_id = msg["entry_id"]
    frame = _frame(hass, entry_id)
    if frame is None:
        connection.send_error(msg["id"], "not_found", "No loaded frame with that entry_id")
        return
    index = card_index(hass)
    if (gallery := msg.get("gallery")) is None:
        result = await index.async_get(entry_id, frame, connection.refresh_token_id)
        connection.send_result(msg["id"], result)
        return
    tag = gallery["tag"]
    cap = getattr(frame.library, "verified_artwork", None)
    prepared = cap._prepared if cap is not None else None
    if prepared is not None and _bounded_tag_text(tag) and tag and tag == normalize_tag(tag) and "\x00" not in tag:
        async with prepared.async_read_guard() as guard:
            if guard is not None:
                result = await index._async_get_bound(entry_id, frame, connection.refresh_token_id, gallery, guard)
                if result is not None and guard.still_trusted():
                    connection.send_result(msg["id"], result)
                    return
    connection.send_error(msg["id"], "gallery_unavailable", "The approved gallery is unavailable or changed")


@websocket_api.websocket_command({vol.Required("type"): f"{DOMAIN}/frames"})
@callback
def websocket_frames(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict
) -> None:
    """List the loaded frames, so the card can resolve ``frame:`` to an entry."""
    connection.send_result(
        msg["id"],
        [
            {
                "entry_id": target.entry.entry_id,
                "title": target.entry.title,
                "media_player": _media_player_entity(hass, target.entry),
            }
            for target in loaded_frame_targets(hass)
            if target.runtime.frame is not None
        ],
    )


@callback
def async_setup_index(hass: HomeAssistant) -> None:
    """Register the index commands and the local views once per domain."""
    index = card_index(hass)
    websocket_api.async_register_command(hass, websocket_index)
    websocket_api.async_register_command(hass, websocket_frames)
    # 3.4.0: the library's saved rotations.
    saved_rotations.async_register_commands(hass)
    hass.http.register_view(LocalThumbView(hass))
    hass.http.register_view(LocalImageView(hass))

    @callback
    def _on_sync(_status) -> None:
        index.invalidate()

    async_dispatcher_connect(hass, SIGNAL_SYNC_STATUS, _on_sync)


# -- local views --------------------------------------------------------------


def _source_failure(err: SourceError) -> web.Response:
    if err.status == HTTPStatus.NOT_FOUND:
        return web.Response(status=HTTPStatus.NOT_FOUND)
    return web.Response(status=HTTPStatus.BAD_GATEWAY)


def _valid(name: str) -> bool:
    try:
        check_name(name)
    except ValueError:
        return False
    return True


class LocalThumbView(HomeAssistantView):
    """A library thumbnail from the frame cache, fetched on a miss."""

    url = LOCAL_PATH + "/thumb/{name}"
    name = "api:frame_curator:local_thumb"
    requires_auth = True

    def __init__(self, hass: HomeAssistant) -> None:
        self.hass = hass

    async def get(self, request: web.Request, name: str) -> web.StreamResponse:
        if not _valid(name):
            return web.Response(status=HTTPStatus.NOT_FOUND)
        library = roles.library_runtime(self.hass)
        if library is None or library.client is None:
            return web.Response(status=HTTPStatus.SERVICE_UNAVAILABLE)
        if enrolled_writes_required(self.hass) and frame_storage_for(library) is None:
            return web.Response(status=HTTPStatus.SERVICE_UNAVAILABLE)
        async with _THUMB_SEMAPHORE:
            if enrolled_writes_required(self.hass):
                # Recheck after waiting: the legacy cache touches and evicts
                # files. Enrolled requests only stream an existing Share thumb.
                if (
                    roles.library_runtime(self.hass) is not library
                    or frame_storage_for(library) is None
                    or library.retiring or self.hass.is_stopping
                ):
                    return web.Response(status=HTTPStatus.SERVICE_UNAVAILABLE)
                return await LocalImageView._from_source(
                    request, name, library.client, kind="thumb", published_only=True,
                )
            for _attempt in range(2):
                if enrolled_writes_required(self.hass):
                    return web.Response(status=HTTPStatus.SERVICE_UNAVAILABLE)
                try:
                    path = await library.cache.thumb(library.client, name)
                except SourceError as err:
                    return _source_failure(err)
                try:
                    body = await self.hass.async_add_executor_job(path.read_bytes)
                except FileNotFoundError:
                    # Evicted between the lookup and the read: fetch again.
                    continue
                return web.Response(
                    body=body,
                    content_type=_THUMB_CONTENT_TYPE,
                    headers={hdrs.CACHE_CONTROL: _CACHE_CONTROL},
                )
        return web.Response(status=HTTPStatus.SERVICE_UNAVAILABLE)


def _open_cached(path: Path) -> tuple[BinaryIO, int] | None:
    """Blocking: open a cached file and return it with its size, or None."""
    try:
        handle = open(path, "rb")  # noqa: SIM115 - closed by the caller
    except FileNotFoundError:
        return None
    try:
        size = os.fstat(handle.fileno()).st_size
    except OSError:
        handle.close()
        raise
    return handle, size


class LocalImageView(HomeAssistantView):
    """A full library image: from the frame cache, else streamed from the source."""

    url = LOCAL_PATH + "/image/{name}"
    name = "api:frame_curator:local_image"
    requires_auth = True

    def __init__(self, hass: HomeAssistant) -> None:
        self.hass = hass

    async def get(self, request: web.Request, name: str) -> web.StreamResponse:
        if not _valid(name):
            return web.Response(status=HTTPStatus.NOT_FOUND)
        library = roles.library_runtime(self.hass)
        if library is None or getattr(library, "retiring", False) is True:
            return web.Response(status=HTTPStatus.SERVICE_UNAVAILABLE)
        # Opened once: an eviction after this point cannot cut the response.
        def _open():
            storage = frame_storage_for(library)
            if storage is not None:
                storage.validate_cache(name)
            return _open_cached(library.cache.path(name))

        try:
            opened = await self.hass.async_add_executor_job(_open)
        except ServiceValidationError:
            return web.Response(status=HTTPStatus.SERVICE_UNAVAILABLE)
        if opened is not None:
            return await self._from_file(request, name, *opened)
        if library.client is None:
            return web.Response(status=HTTPStatus.SERVICE_UNAVAILABLE)
        return await self._from_source(request, name, library.client)

    async def _from_file(
        self, request: web.Request, name: str, handle: BinaryIO, size: int
    ) -> web.StreamResponse:
        try:
            response = web.StreamResponse(headers={hdrs.CACHE_CONTROL: _CACHE_CONTROL})
            response.content_type = content_type_for(name)
            response.content_length = size
            await response.prepare(request)
            while chunk := await self.hass.async_add_executor_job(handle.read, CHUNK_SIZE):
                await response.write(chunk)
            await response.write_eof()
            return response
        finally:
            await self.hass.async_add_executor_job(handle.close)

    @staticmethod
    async def _from_source(
        request: web.Request, name: str, client, *, kind="image", published_only=False,
    ) -> web.StreamResponse:
        response: web.StreamResponse | None = None
        try:
            stream = client.stream(kind, name, published_only=True) if published_only else client.stream(kind, name)
            async with stream as source:
                response = web.StreamResponse(headers={hdrs.CACHE_CONTROL: _CACHE_CONTROL})
                content_type = source.headers.get(hdrs.CONTENT_TYPE, "").split(";")[0].strip()
                response.content_type = content_type or (
                    _THUMB_CONTENT_TYPE if kind == "thumb" else content_type_for(name)
                )
                length = source.headers.get(hdrs.CONTENT_LENGTH)
                if length is not None and length.isdigit():
                    response.content_length = int(length)
                await response.prepare(request)
                async for chunk in source.content.iter_chunked(CHUNK_SIZE):
                    await response.write(chunk)
            await response.write_eof()
            return response
        except SourceError as err:
            # Only opening raises it, before any header was sent.
            _LOGGER.debug("Local image %s: library source failed: %s", name, err)
            return _source_failure(err)
        except (aiohttp.ClientError, TimeoutError) as err:
            if response is None or not response.prepared:
                return web.Response(status=HTTPStatus.BAD_GATEWAY)
            # Headers are sent: the only signal left is a broken connection.
            _LOGGER.debug("Local image %s: stream ended early: %r", name, err)
            raise
