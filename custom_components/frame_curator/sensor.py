"""Sensors: the frame's art library and playlist, and the library sync status."""

from __future__ import annotations

import logging
import sqlite3
from datetime import timedelta
from typing import Any

from homeassistant.components.sensor import SensorEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import MATCH_ALL, EntityCategory
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity, DataUpdateCoordinator
from homeassistant.util import dt as dt_util

from . import frame_store, replica, roles
from . import playlist as pl
from .compat import create_entry_coordinator
from .const import DOMAIN, KIND_LIBRARY, LIBRARY_UNIQUE_ID
from .database import sqlite_connection
from .focus_backfill import SIGNAL_FOCUS_STATUS, FocusBackfill, FocusStatus
from .frame_runtime import FrameRuntime
from .index import signed_local_url
from .runtime import SamsungFrameConfigEntry, frame_device_info
from .sync import SIGNAL_SYNC_STATUS, SyncStatus
from .targets import entry_entity_id

_LOGGER = logging.getLogger(__name__)

LIBRARY_DEVICE_NAME = "Frame Curator library"
_PAGE_SIZE = 25
# The page refreshes every 15 seconds; its links need not outlive a few pages.
_GALLERY_SIGN_EXPIRY = timedelta(minutes=5)


def _gallery_rows(
    replica_path: str | None, frame_db_path: str | None
) -> tuple[list[dict], set[str]]:
    """Blocking: every replica row (by name) and the frame's favourites."""
    rows: list[dict] = []
    if replica_path is not None:
        with sqlite_connection(replica_path) as conn:
            replica.ensure_replica_schema(conn)
            rows = replica.all_rows(conn)
    favourites: set[str] = set()
    if frame_db_path is not None:
        with sqlite_connection(frame_db_path) as conn:
            try:
                favourites = frame_store.favorites(conn)
            except sqlite3.OperationalError:
                favourites = set()
    return rows, favourites


async def async_setup_entry(
    hass: HomeAssistant,
    entry: SamsungFrameConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the sensors for a library entry or a frame entry."""
    if roles.entry_kind(entry) == KIND_LIBRARY:
        entities: list[SensorEntity] = [LibrarySyncSensor(entry, entry.runtime_data)]
        if getattr(entry.runtime_data, "focus", None) is not None:
            entities.append(SmartCropSensor(entry, entry.runtime_data.focus))
        async_add_entities(entities)
        return

    frame = entry.runtime_data.frame

    async def _fetch_library():
        library = roles.library_runtime(hass)
        rows, favourites = await hass.async_add_executor_job(
            _gallery_rows,
            library.replica_path if library is not None else None,
            frame.db_path if frame is not None else None,
        )
        total = len(rows)

        page_entity_id = entry_entity_id(hass, entry, "number", "gallery_page")
        page_entity = hass.states.get(page_entity_id) if page_entity_id else None
        try:
            current_page = int(float(page_entity.state)) if page_entity else 1
        except (ValueError, TypeError):
            current_page = 1

        # Paginate to keep the live dashboard payload bounded. Rich tags and
        # signed thumbnail URLs can still exceed Recorder's 16 KB history
        # limit, so the entity excludes these attributes from history.
        listed = total
        total_pages = max(1, (listed + _PAGE_SIZE - 1) // _PAGE_SIZE)
        current_page = max(1, min(total_pages, current_page))
        start = (current_page - 1) * _PAGE_SIZE
        # The shape the TV-library gallery had; ids are library names now.
        page_items = [
            {
                "id": row["name"],
                "is_favorite": row["name"] in favourites,
                "category": "Gallery",
                "tags": row["tags"],
                "name": row["name"],
                "thumbnail": signed_local_url(
                    hass,
                    "thumb",
                    row["name"],
                    _GALLERY_SIGN_EXPIRY,
                    use_content_user=True,
                ),
            }
            for row in rows[start : start + _PAGE_SIZE]
        ]

        tag_counts: dict[str, int] = {}
        for row in rows:
            if row["name"] in favourites:
                for tag in (row["tags"] or "").split(","):
                    if tag := tag.strip().lower():
                        tag_counts[tag] = tag_counts.get(tag, 0) + 1
        top_tags = [
            tag for tag, _ in sorted(tag_counts.items(), key=lambda x: x[1], reverse=True)[:10]
        ]

        return {
            "items": page_items,
            "total_count": total,
            "filtered_count": listed,
            "total_pages": total_pages,
            "current_page": current_page,
            "top_tags": top_tags,
        }

    coordinator = create_entry_coordinator(
        hass,
        _LOGGER,
        entry,
        name="frame_curator_library",
        update_method=_fetch_library,
        update_interval=dt_util.dt.timedelta(seconds=15),
    )
    await coordinator.async_refresh()

    entities: list[SensorEntity] = [SamsungFrameLibrarySensor(coordinator, entry)]
    if frame is not None:
        entities.append(FramePlaylistSensor(entry, frame))
    async_add_entities(entities, True)


class SamsungFrameLibrarySensor(CoordinatorEntity, SensorEntity):
    """The library's size (replica rows) and a paged gallery view."""

    _unrecorded_attributes = frozenset({MATCH_ALL})
    _attr_has_entity_name = True
    _attr_name = "Art Library"
    _attr_icon = "mdi:image-multiple-outline"

    def __init__(self, coordinator: DataUpdateCoordinator, entry: ConfigEntry) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator)
        self._entry = entry
        self._attr_unique_id = f"{entry.entry_id}_art_library"
        self._attr_device_info = frame_device_info(entry)

    @property
    def native_value(self) -> int:
        """Return the number of items in the library replica."""
        return self.coordinator.data.get("total_count", 0) if self.coordinator.data else 0

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return paged items and metadata for the live dashboard."""
        if not self.coordinator.data:
            return {}
        return {
            "items": self.coordinator.data.get("items", []),
            "filtered_count": self.coordinator.data.get("filtered_count", 0),
            "total_pages": self.coordinator.data.get("total_pages", 1),
            "current_page": self.coordinator.data.get("current_page", 1),
            "top_tags": self.coordinator.data.get("top_tags", []),
            "last_synced": dt_util.now().isoformat(),
        }


class FramePlaylistSensor(SensorEntity):
    """The frame's playlist: length, cursor, current item and presence counts."""

    _attr_has_entity_name = True
    _attr_name = "Playlist"
    _attr_icon = "mdi:playlist-play"
    _attr_native_unit_of_measurement = "items"
    _attr_should_poll = False

    def __init__(self, entry: SamsungFrameConfigEntry, frame: FrameRuntime) -> None:
        self._frame = frame
        self._attr_unique_id = f"{entry.entry_id}_playlist"
        self._attr_device_info = frame_device_info(entry)
        self._on_tv = 0
        self._cached = 0

    @property
    def native_value(self) -> int:
        return len(self._frame.playlist().names)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        playlist = self._frame.playlist()
        return {
            "cursor": playlist.cursor,
            "current": pl.current(playlist),
            "rule": self._frame.rule(),
            "on_tv_count": self._on_tv,
            "cached_count": self._cached,
        }

    async def async_update(self) -> None:
        try:
            self._on_tv, self._cached = await self._frame.presence()
        except Exception as err:  # noqa: BLE001 - keep the last counts
            _LOGGER.debug("Playlist sensor: presence unknown: %s", err)

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.async_on_remove(self._frame.async_add_listener(self._refresh))
        # A sync run changes what is cached.
        self.async_on_remove(
            async_dispatcher_connect(self.hass, SIGNAL_SYNC_STATUS, self._on_sync)
        )

    @callback
    def _refresh(self) -> None:
        self.async_schedule_update_ha_state(True)

    @callback
    def _on_sync(self, _status: SyncStatus) -> None:
        self._refresh()


class SmartCropSensor(SensorEntity):
    """Smart-crop back-fill progress (primary only): images still without a focus."""

    _attr_has_entity_name = True
    _attr_name = "Smart Crop Back-fill"
    _attr_icon = "mdi:crop"
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_should_poll = False

    def __init__(self, entry: ConfigEntry, focus: FocusBackfill) -> None:
        self._attr_unique_id = f"{entry.entry_id}_smart_crop"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, LIBRARY_UNIQUE_ID)},
            name=LIBRARY_DEVICE_NAME,
        )
        self._status: FocusStatus = focus.status

    @property
    def native_value(self) -> str:
        return self._status.state

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {
            "focus_pending": self._status.pending,
            "focus_done": self._status.done,
            # The AI found no usable box: shown by the no-focus rule, not resent.
            "focus_skipped": self._status.skipped,
            "last_error": self._status.last_error,
        }

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.async_on_remove(
            async_dispatcher_connect(self.hass, SIGNAL_FOCUS_STATUS, self._on_status)
        )

    @callback
    def _on_status(self, status: FocusStatus) -> None:
        self._status = status
        self.async_write_ha_state()


class LibrarySyncSensor(SensorEntity):
    """The library sync's last result: ``ok`` or ``error``."""

    _attr_has_entity_name = True
    _attr_name = "Library Sync"
    _attr_icon = "mdi:sync"
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_should_poll = False

    def __init__(self, entry: ConfigEntry, runtime) -> None:
        self._attr_unique_id = f"{entry.entry_id}_library_sync"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, LIBRARY_UNIQUE_ID)},
            name=LIBRARY_DEVICE_NAME,
        )
        self._status: SyncStatus = runtime.sync.status

    @property
    def native_value(self) -> str | None:
        status = self._status
        if status.last_run is None and status.last_error is None:
            return None  # no run yet
        return "error" if status.last_error else "ok"

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        status = self._status
        return {
            "last_run": status.last_run.isoformat() if status.last_run else None,
            "items": status.items,
            "cached_bytes": status.cached_bytes,
            "pending": status.pending,
            "last_error": status.last_error,
        }

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.async_on_remove(
            async_dispatcher_connect(self.hass, SIGNAL_SYNC_STATUS, self._on_status)
        )

    @callback
    def _on_status(self, status: SyncStatus) -> None:
        self._status = status
        self.async_write_ha_state()
