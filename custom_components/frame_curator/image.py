"""Image platform for Frame Curator."""
from __future__ import annotations

import logging
from io import BytesIO

from homeassistant.components.image import ImageEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.util import dt as dt_util
from PIL import Image, ImageOps

from .const import CONF_DUID, DOMAIN
from .image_access import open_image
from .runtime import SamsungFrameConfigEntry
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
        
        device_id = entry.data.get(CONF_DUID) or entry.entry_id
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, device_id)},
            name=entry.title,
            manufacturer="Samsung",
            model="The Frame",
        )
        self._last_image: bytes | None = None
        self._last_content_id: str | None = None
        self._preview_source: bytes | None = None
        self._preview_bytes: bytes | None = None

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

        if content_id != self._last_content_id:
            _LOGGER.debug("Art Preview: content_id changed from %s to %s", self._last_content_id, content_id)
            self._last_content_id = content_id
            self._attr_image_last_updated = dt_util.utcnow()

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
