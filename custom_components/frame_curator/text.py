"""Text platform: the frame's rotation rule."""

from __future__ import annotations

import logging

from homeassistant.components import persistent_notification
from homeassistant.components.text import TextEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .frame_runtime import FrameRuntime
from .runtime import SamsungFrameConfigEntry, frame_device_info

_LOGGER = logging.getLogger(__name__)


def rule_error_notification_id(entry_id: str) -> str:
    return f"frame_rule_error_{entry_id}"


async def async_setup_entry(
    hass: HomeAssistant,
    entry: SamsungFrameConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the text platform."""
    frame = entry.runtime_data.frame
    if frame is None:
        return
    async_add_entities([FrameRotationRuleText(entry, frame)])


class FrameRotationRuleText(TextEntity):
    """The rotation rule (``a+b-c, favorites``); the frame DB holds the value."""

    _attr_has_entity_name = True
    _attr_entity_category = EntityCategory.CONFIG
    _attr_translation_key = "rotation_rule"
    _attr_icon = "mdi:filter-variant"
    _attr_should_poll = False
    _attr_native_min = 0
    _attr_native_max = 255

    def __init__(self, entry: SamsungFrameConfigEntry, frame: FrameRuntime) -> None:
        self._entry = entry
        self._frame = frame
        self._attr_unique_id = f"{entry.entry_id}_rotation_rule"
        self._attr_device_info = frame_device_info(entry)

    @property
    def native_value(self) -> str:
        return self._frame.rule()

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        # The rule can also change through the set_rule action.
        self.async_on_remove(self._frame.async_add_listener(self._handle_change))

    @callback
    def _handle_change(self) -> None:
        self.async_write_ha_state()

    async def async_set_value(self, value: str) -> None:
        """Apply the rule; on error keep the old rule and say why."""
        note_id = rule_error_notification_id(self._entry.entry_id)
        error = await self._frame.set_rule(value)
        if error:
            persistent_notification.async_create(
                self.hass,
                error,
                title=f"{self._entry.title}: rotation rule not applied",
                notification_id=note_id,
            )
            self.async_write_ha_state()
            raise HomeAssistantError(error)
        persistent_notification.async_dismiss(self.hass, note_id)
        self.async_write_ha_state()
