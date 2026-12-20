"""Local problem sensors for Samsung Frame TVs."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from homeassistant.components.binary_sensor import BinarySensorDeviceClass, BinarySensorEntity
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity import EntityCategory
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.event import async_track_point_in_utc_time

from .runtime import SamsungFrameConfigEntry, frame_device_info


async def async_setup_entry(
    hass: HomeAssistant,
    entry: SamsungFrameConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Expose one problem sensor on the TV device."""
    async_add_entities([FrameProblemSensor(entry)])


class FrameProblemSensor(BinarySensorEntity):
    """Report the TV's active incident even while the TV sleeps."""

    _attr_device_class = BinarySensorDeviceClass.PROBLEM
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_has_entity_name = True
    _attr_should_poll = False
    _attr_translation_key = "tv_problem"

    def __init__(self, entry: SamsungFrameConfigEntry) -> None:
        self._attr_unique_id = f"{entry.entry_id}_tv_problem"
        self._attr_device_info = frame_device_info(entry)
        self._health = entry.runtime_data.client.health
        self._cancel_expiry = None

    @property
    def is_on(self) -> bool:
        return bool(self._health.snapshot()["causes"])

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return self._health.snapshot()

    async def async_added_to_hass(self) -> None:
        """Subscribe after HA adds the sensor and stop when HA removes it."""
        await super().async_added_to_hass()
        self.async_on_remove(self._health.subscribe(self._async_health_changed))
        self.async_on_remove(self._async_cancel_expiry)
        self._async_schedule_expiry()

    @callback
    def _async_cancel_expiry(self) -> None:
        if self._cancel_expiry is not None:
            self._cancel_expiry()
            self._cancel_expiry = None

    @callback
    def _async_schedule_expiry(self) -> None:
        self._async_cancel_expiry()
        if retry_at := self._health.snapshot()["retry_at"]:
            self._cancel_expiry = async_track_point_in_utc_time(
                self.hass, self._async_retry_expired, datetime.fromisoformat(retry_at)
            )

    @callback
    def _async_retry_expired(self, _now: datetime) -> None:
        self._cancel_expiry = None
        self._async_health_changed()

    @callback
    def _async_health_changed(self) -> None:
        self._async_schedule_expiry()
        self.async_write_ha_state()
