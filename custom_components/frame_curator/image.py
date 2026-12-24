"""Image platform for Frame Curator."""
from __future__ import annotations

import logging
from io import BytesIO

from homeassistant.components.image import ImageEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.util import dt as dt_util
from PIL import Image, ImageOps

from .image_access import open_image
from .media_player import ensure_art_coordinator
from .runtime import SamsungFrameConfigEntry, frame_device_info
from .tv_entity import TvBackedEntity, tv_ready

_LOGGER = logging.getLogger(__name__)

PREVIEW_EDGE = 900
PREVIEW_QUALITY = 82

def _shrink_jpeg(data: bytes) -> bytes:
    """frameart-preview-patch: return a smaller JPEG copy of the artwork."""
    try:
        with open_image(BytesIO(data), render_size=(PREVIEW_EDGE, PREVIEW_EDGE)) as raw:
            image = ImageOps.exif_transpose(raw).convert("RGB")
            image.thumbnail((PREVIEW_EDGE, PREVIEW_EDGE), Image.LANCZOS)
            buffer = BytesIO()
            image.save(buffer, "JPEG", quality=PREVIEW_QUALITY, optimize=True)
            return buffer.getvalue()
    except Exception:  # noqa: BLE001
        return data


async def async_setup_entry(
    hass: HomeAssistant,
    entry: SamsungFrameConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the image platform."""
    client = entry.runtime_data.client
    async_add_entities([SamsungFrameArtImage(hass, entry, client)], True)

class SamsungFrameArtImage(TvBackedEntity, ImageEntity):
    """Representation of the currently displayed TV art."""

    _attr_has_entity_name = True
    _attr_translation_key = "art_preview"
    _attr_icon = "mdi:image-frame"

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry, client) -> None:
        """Initialize the image entity."""
        super().__init__(hass)
        self._entry = entry
        self._client = client
        self._attr_unique_id = f"{entry.entry_id}_art_preview"
        
        self._attr_device_info = frame_device_info(entry)
        self._last_image: bytes | None = None
        self._last_content_id: str | None = None
        self._preview_source: bytes | None = None
        self._preview_bytes: bytes | None = None

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self._coordinator = ensure_art_coordinator(self.hass, self._entry)
        self.async_on_remove(self._coordinator.async_add_listener(self._on_poll))
        self._note_poll()  # adding the entity writes the first state

    def _note_poll(self) -> bool:
        """True when the last poll shows a new picture.

        Only this changes ``image_last_updated``. Browsers load the picture
        again when it changes, so a fetch must not change it a second time.
        """
        data = self._coordinator.data or {}  # None before the first poll
        content_id = str(data.get("content_id") or "")
        if (
            not self._coordinator.last_update_success
            or not data.get("fresh")
            or not content_id
            or content_id == self._last_content_id
        ):
            return False
        self._last_content_id = content_id
        self._attr_image_last_updated = dt_util.utcnow()
        drop = getattr(self._client, "_drop_art_preview_cache", None)
        if callable(drop):
            drop()  # it can hold the old picture for some seconds
        return True

    @callback
    def _on_poll(self) -> None:
        if self._note_poll() and self.hass is not None and self.entity_id:
            self.async_write_ha_state()

    async def async_image(self) -> bytes | None:
        """Return bytes of image."""
        if not tv_ready(self._client):
            return None  # asleep since startup: no TV call
        _LOGGER.debug("Art Preview: fetching fresh image data")
        art_data = await self._client.async_get_current_art()
        
        content_id = art_data.get("content_id")
        image_bytes = art_data.get("image")
        
        if image_bytes:
            _LOGGER.debug("Art Preview: received %d bytes for ID %s", len(image_bytes), content_id)
        else:
            _LOGGER.debug("Art Preview: no image bytes received for ID %s", content_id)

        self._last_image = image_bytes
        # frameart-preview-patch: serve a smaller copy and cache the encode.
        if not image_bytes:
            return None
        if self._preview_source is not image_bytes:
            self._preview_bytes = await self.hass.async_add_executor_job(
                _shrink_jpeg, image_bytes
            )
            self._preview_source = image_bytes
        return self._preview_bytes or image_bytes
