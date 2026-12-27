"""Binary sensor: whether the library has an open problem."""

from __future__ import annotations

from typing import Any

from homeassistant.components.binary_sensor import BinarySensorDeviceClass, BinarySensorEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import roles
from .alert_sender import ALERT_SENDER_KEY, SIGNAL_ALERTS_UPDATED
from .const import DOMAIN, KIND_LIBRARY
from .sensor import _library_device_info


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the problem sensor of a library entry."""
    if roles.entry_kind(entry) == KIND_LIBRARY:
        async_add_entities([LibraryProblemSensor(entry)])


class LibraryProblemSensor(BinarySensorEntity):
    """On while the problem messages know of an open problem."""

    _attr_has_entity_name = True
    _attr_translation_key = "problem"
    _attr_device_class = BinarySensorDeviceClass.PROBLEM
    _attr_should_poll = False

    def __init__(self, entry: ConfigEntry) -> None:
        self._attr_unique_id = f"{entry.entry_id}_problem"
        self._attr_device_info = _library_device_info()

    def _problems(self) -> list[dict]:
        sender = self.hass.data.get(DOMAIN, {}).get(ALERT_SENDER_KEY)
        return sender.problems() if sender else []

    @property
    def is_on(self) -> bool:
        return bool(self._problems())

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {"problems": self._problems()}

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.async_on_remove(
            async_dispatcher_connect(self.hass, SIGNAL_ALERTS_UPDATED, self.async_write_ha_state)
        )
