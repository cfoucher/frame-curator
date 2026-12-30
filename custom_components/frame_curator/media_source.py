"""Media Source provider: browse the art library in the HA Media panel.

The library is the local replica, the same on every box. Each item's
identifier is its library name; "playing" it on a frame's
``media_player`` entity is Show now on that frame (see
``media_player.async_play_media``). Thumbnails come from the local
thumbnail view (``index.LocalThumbView``).
"""
from __future__ import annotations

import sqlite3
from datetime import timedelta

from homeassistant.components.media_player import BrowseError
from homeassistant.components.media_source import (
    BrowseMediaSource,
    MediaSource,
    MediaSourceItem,
    PlayMedia,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError

from . import replica, roles
from .const import DOMAIN
from .database import sqlite_connection, sqlite_readonly
from .enrolled_frames import frame_storage_for
from .index import content_type_for, signed_local_url
from .primary_writer import enrolled_writes_required

_MEDIA_CLASS_DIRECTORY = "directory"
_MEDIA_CLASS_IMAGE = "image"
_MEDIA_TYPE_IMAGE = "image"
_THUMB_MIME = "image/jpeg"
# Media panel links are short-lived and signed for the content user, as before.
_BROWSE_SIGN_EXPIRY = timedelta(minutes=5)


async def async_get_media_source(hass: HomeAssistant) -> ArtLibraryMediaSource:
    """Set up the Frame Curator art library media source."""
    return ArtLibraryMediaSource(hass)


def _browse_thumb(hass: HomeAssistant, name: str) -> str:
    return signed_local_url(
        hass, "thumb", name, _BROWSE_SIGN_EXPIRY, use_content_user=True
    )


def _media_type(name: str) -> str:
    """The item's MIME type; the Media panel filters on an ``image`` prefix."""
    mime = content_type_for(name)
    return mime if mime.startswith("image/") else _MEDIA_TYPE_IMAGE


def _replica_names(path: str, storage=None) -> list[str]:
    if storage is not None:
        storage.validate_replica()
        with sqlite_readonly(path) as conn:
            return [row["name"] for row in replica.all_rows(conn)]
    with sqlite_connection(path) as conn:
        replica.ensure_replica_schema(conn)
        return [row["name"] for row in replica.all_rows(conn)]


class ArtLibraryMediaSource(MediaSource):
    """Expose the library replica as a browsable media source."""

    name = "Frame Curator Photos"

    def __init__(self, hass: HomeAssistant) -> None:
        super().__init__(DOMAIN)
        self.hass = hass

    async def async_resolve_media(self, item: MediaSourceItem) -> PlayMedia:
        """Resolve an item to a viewable image URL (the Media panel preview)."""
        name = item.identifier or ""
        return PlayMedia(_browse_thumb(self.hass, name), _THUMB_MIME)

    async def async_browse_media(self, item: MediaSourceItem) -> BrowseMediaSource:
        """Return the (single-level) list of library images."""
        library = roles.library_runtime(self.hass)
        storage = frame_storage_for(library)
        if enrolled_writes_required(self.hass) and (
            storage is None or library.retiring or self.hass.is_stopping
        ):
            raise BrowseError("Media Source browse is disabled during Primary writer enrollment")
        names = []
        if library is not None:
            try:
                names = await self.hass.async_add_executor_job(
                    _replica_names, library.replica_path, storage,
                )
            except (OSError, sqlite3.Error, ServiceValidationError) as err:
                raise BrowseError("Frame replica is unavailable") from err
        children = [
            BrowseMediaSource(
                domain=DOMAIN,
                identifier=name,
                media_class=_MEDIA_CLASS_IMAGE,
                media_content_type=_media_type(name),
                title=name,
                can_play=True,
                can_expand=False,
                thumbnail=_browse_thumb(self.hass, name),
            )
            for name in names
        ]

        return BrowseMediaSource(
            domain=DOMAIN,
            identifier=None,
            media_class=_MEDIA_CLASS_DIRECTORY,
            media_content_type=_MEDIA_TYPE_IMAGE,
            title="Frame Curator Photos Library",
            can_play=False,
            can_expand=True,
            children=children,
            children_media_class=_MEDIA_CLASS_IMAGE,
        )
