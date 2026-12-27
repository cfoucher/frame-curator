"""Event entity for new photos in the local library replica."""

from __future__ import annotations

from homeassistant.components.event import EventEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .sensor import _library_device_info
from .sync import LibrarySync

PHOTOS_ADDED = "photos_added"


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the library's event entity."""
    async_add_entities([PhotosAddedEvent(entry, entry.runtime_data.sync)])


class PhotosAddedEvent(EventEntity):
    """A count of photos added by one local sync batch."""

    _attr_has_entity_name = True
    _attr_translation_key = "photos_added"
    _attr_should_poll = False
    _attr_event_types = [PHOTOS_ADDED]

    def __init__(self, entry: ConfigEntry, sync: LibrarySync) -> None:
        self._attr_unique_id = f"{entry.entry_id}_{PHOTOS_ADDED}"
        self._attr_device_info = _library_device_info()
        self._sync = sync

    async def async_added_to_hass(self) -> None:
        """Listen for new batches after this entity is added."""
        await super().async_added_to_hass()
        self.async_on_remove(self._sync.add_photos_listener(self._on_photos_added))

    @callback
    def _on_photos_added(self, count: int) -> None:
        self._trigger_event(PHOTOS_ADDED, {"count": count})
        self.async_write_ha_state()
