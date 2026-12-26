"""Sensors: the frame's playlist; the library's sync status and image count."""

from __future__ import annotations

import logging
from datetime import datetime, timedelta
from typing import Any

from homeassistant.components.sensor import SensorEntity, SensorStateClass
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.util import dt as dt_util

from . import frame_runtime, roles
from . import playlist as pl
from .const import DOMAIN, KIND_LIBRARY, LIBRARY_UNIQUE_ID
from .focus_backfill import SIGNAL_FOCUS_STATUS, FocusBackfill, FocusStatus
from .frame_runtime import FrameRuntime
from .runtime import SamsungFrameConfigEntry, frame_device_info
from .sync import SIGNAL_SYNC_STATUS, SyncStatus

_LOGGER = logging.getLogger(__name__)

LIBRARY_DEVICE_NAME = "Frame Curator library"

# 3.3.1: an Art Mode poll writes the Playlist sensor's state at most this often.
POLL_WRITE_SECONDS = 60.0

# next_rotation_at keeps its published value until the new one differs this much.
NEXT_ROTATION_HOLD_SECONDS = 2.0

ATTR_NEXT_PHOTO_TEXT = "next_photo_text"


def _utcnow() -> datetime:
    """The wall clock (tests replace it)."""
    return dt_util.utcnow()


def next_photo_text(at: datetime | None, now: datetime) -> str | None:
    """The time until the next picture as a dashboard label, or None.

    None also when the change is more than 5 minutes late: it failed.
    """
    if at is None or (left := (at - now).total_seconds()) < -300:
        return None
    if left < 60:
        return "Changing soon"
    hours, minutes = divmod(int(left // 60), 60)
    parts = [f"{hours} h"] if hours else []
    if minutes:
        parts.append(f"{minutes} min")
    return f"Next photo in {' '.join(parts)}"


async def async_setup_entry(
    hass: HomeAssistant,
    entry: SamsungFrameConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the sensors for a library entry or a frame entry."""
    if roles.entry_kind(entry) == KIND_LIBRARY:
        entities: list[SensorEntity] = [
            LibrarySyncSensor(entry, entry.runtime_data),
            LibraryImagesSensor(entry, entry.runtime_data),
        ]
        if getattr(entry.runtime_data, "focus", None) is not None:
            entities.append(SmartCropSensor(entry, entry.runtime_data.focus))
        async_add_entities(entities)
        return

    frame = entry.runtime_data.frame
    if frame is not None:
        async_add_entities([FramePlaylistSensor(entry, frame)], True)


def _library_device_info() -> DeviceInfo:
    return DeviceInfo(
        identifiers={(DOMAIN, LIBRARY_UNIQUE_ID)},
        name=LIBRARY_DEVICE_NAME,
    )


class FramePlaylistSensor(SensorEntity):
    """The frame's playlist: length, cursor, current item and presence counts."""

    _attr_has_entity_name = True
    _attr_translation_key = "playlist"
    _attr_icon = "mdi:playlist-play"
    _attr_native_unit_of_measurement = "items"
    _attr_should_poll = False
    # 3.3.0: these change at every 30 s poll; keep them out of the recorder.
    _unrecorded_attributes = frozenset(
        {"seen_minutes", "rotates_in_minutes", "next_rotation_at", ATTR_NEXT_PHOTO_TEXT}
    )

    def __init__(self, entry: SamsungFrameConfigEntry, frame: FrameRuntime) -> None:
        self._frame = frame
        self._attr_unique_id = f"{entry.entry_id}_playlist"
        self._attr_device_info = frame_device_info(entry)
        self._on_tv = 0
        self._cached = 0
        self._written_key: tuple | None = None
        self._written_at: float | None = None
        self._next_rotation: datetime | None = None

    @property
    def native_value(self) -> int:
        return len(self._frame.playlist().names)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        playlist = self._frame.playlist()
        # 3.3.0: why a picture is still up. rotates_in_minutes is an estimate
        # (None while Rotation is off): the seen time still missing, or what
        # remains of the 5-minute Art Mode session minimum, whichever is longer.
        seen_minutes, rotates_in = self._frame.seen_status()
        saved = self._frame.saved_link()
        next_rotation = self._next_rotation_at()
        return {
            "cursor": playlist.cursor,
            "current": pl.current(playlist),
            "rule": self._frame.rule(),
            # 3.5.0: the saved rotation this frame is on, for the card.
            "saved_rotation": saved["name"] if saved else None,
            "saved_rotation_edited": bool(saved and saved["edited"]),
            "on_tv_count": self._on_tv,
            "cached_count": self._cached,
            "seen_minutes": seen_minutes,
            "rotates_in_minutes": rotates_in,
            "next_rotation_at": next_rotation.isoformat() if next_rotation else None,
            # Not in the write key: it is as old as the last write, so polls
            # save nothing more because of it.
            ATTR_NEXT_PHOTO_TEXT: next_photo_text(next_rotation, _utcnow()),
        }

    def _next_rotation_at(self) -> datetime | None:
        """When the picture on screen is due (UTC, whole seconds).

        The due time is monotonic, so the same time reads a little different on
        the wall clock at each poll. The published value is held until it is
        off by NEXT_ROTATION_HOLD_SECONDS: rounding alone can flip.
        """
        due = self._frame.rotation_due_at()
        if due is None:
            self._next_rotation = None
            return None
        at = _utcnow() + timedelta(seconds=due - frame_runtime._monotonic())
        held = self._next_rotation
        if held is None or abs((at - held).total_seconds()) >= NEXT_ROTATION_HOLD_SECONDS:
            self._next_rotation = (at + timedelta(seconds=0.5)).replace(microsecond=0)
        return self._next_rotation

    async def async_update(self) -> None:
        try:
            self._on_tv, self._cached = await self._frame.presence()
        except Exception as err:  # noqa: BLE001 - keep the last counts
            _LOGGER.debug("Playlist sensor: presence unknown: %s", err)

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.async_on_remove(self._frame.async_add_listener(self._refresh))
        # Every Art Mode poll changes the seen time: write the state (throttled,
        # see _on_poll), no update.
        self.async_on_remove(self._frame.async_add_poll_listener(self._on_poll))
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

    def _write_key(self) -> tuple:
        """Everything the state shows except the seen time itself."""
        playlist = self._frame.playlist()
        _seen, rotates_in = self._frame.seen_status()
        return (
            len(playlist.names),
            playlist.cursor,
            pl.current(playlist),
            self._frame.rule(),
            self._frame.saved_link(),
            self._on_tv,
            self._cached,
            self._frame.account.content_id,  # the picture on screen
            rotates_in is None,  # Rotation on or off
            self._next_rotation_at(),
        )

    def _mark_written(self) -> None:
        self._written_key = self._write_key()
        self._written_at = frame_runtime._monotonic()

    # Every write path (a poll, a refresh, a sync) restarts the minute.
    @callback
    def async_write_ha_state(self) -> None:
        super().async_write_ha_state()
        self._mark_written()

    async def async_update_ha_state(self, force_refresh: bool = False) -> None:
        await super().async_update_ha_state(force_refresh)
        if self.hass is not None and self.entity_id:
            self._mark_written()

    @callback
    def _on_poll(self) -> None:
        # 3.3.1: every Art Mode poll changes the seen time. Writing it each
        # 30 s adds a recorder state row each time, so a poll writes at most
        # once a minute, and at once when anything else changed.
        if self.hass is None or not self.entity_id:
            return
        if (
            self._written_at is not None
            and self._write_key() == self._written_key
            and frame_runtime._monotonic() - self._written_at < POLL_WRITE_SECONDS
        ):
            return
        self.async_write_ha_state()


class SmartCropSensor(SensorEntity):
    """Smart-crop back-fill progress (primary only): images still without a focus."""

    _attr_has_entity_name = True
    _attr_translation_key = "smart_crop"
    _attr_icon = "mdi:crop"
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    # Disabled for new installs (3.1.1); the back-fill itself still runs.
    _attr_entity_registry_enabled_default = False
    _attr_should_poll = False

    def __init__(self, entry: ConfigEntry, focus: FocusBackfill) -> None:
        self._attr_unique_id = f"{entry.entry_id}_smart_crop"
        self._attr_device_info = _library_device_info()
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
    _attr_translation_key = "library_sync"
    _attr_icon = "mdi:sync"
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_should_poll = False

    def __init__(self, entry: ConfigEntry, runtime) -> None:
        self._attr_unique_id = f"{entry.entry_id}_library_sync"
        self._attr_device_info = _library_device_info()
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
            "error_code": status.error_code,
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


class LibraryImagesSensor(SensorEntity):
    """The number of images in the library: Library Sync's ``items`` count."""

    _attr_has_entity_name = True
    _attr_translation_key = "images"
    _attr_icon = "mdi:image-multiple"
    _attr_native_unit_of_measurement = "images"
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_should_poll = False

    def __init__(self, entry: ConfigEntry, runtime) -> None:
        self._attr_unique_id = f"{entry.entry_id}_images"
        self._attr_device_info = _library_device_info()
        self._status: SyncStatus = runtime.sync.status

    @property
    def native_value(self) -> int | None:
        status = self._status
        if status.last_run is None and status.last_error is None:
            return None  # no sync run yet: no count
        return status.items

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.async_on_remove(
            async_dispatcher_connect(self.hass, SIGNAL_SYNC_STATUS, self._on_status)
        )

    @callback
    def _on_status(self, status: SyncStatus) -> None:
        self._status = status
        self.async_write_ha_state()
