"""Text platform: the frame's rotation rule."""

from __future__ import annotations

import logging

from homeassistant.components import persistent_notification
from homeassistant.components.text import TextEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN
from .frame_runtime import FrameRuntime
from .rules import shorten
from .runtime import SamsungFrameConfigEntry, frame_device_info

_LOGGER = logging.getLogger(__name__)

# HA caps a text entity's state at 255 characters; the frame's rule is not.
RULE_STATE_MAX = 255
ATTR_FULL_RULE = "full_rule"
ATTR_FULL_LENGTH = "full_length"
ATTR_READABLE_RULE = "readable_rule"


def shortened_rule(rule: str) -> str:
    """The rule as the entity state shows it: whole up to 255 characters, else cut with '…'."""
    return shorten(rule, RULE_STATE_MAX)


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
    """The rotation rule (``a+b-c, favorites``); the frame DB holds the value.

    3.4.0: the stored rule has no length limit. Past 255 characters the state
    is shortened and ``full_rule`` carries the whole rule; editing the entity
    is then refused, so a shortened rule never replaces the real one.
    """

    _attr_has_entity_name = True
    _attr_entity_category = EntityCategory.CONFIG
    _attr_translation_key = "rotation_rule"
    _attr_icon = "mdi:filter-variant"
    _attr_should_poll = False
    _attr_native_min = 0
    _attr_native_max = RULE_STATE_MAX
    # The full rule can be several kB; the recorder keeps only its length.
    _unrecorded_attributes = frozenset({ATTR_FULL_RULE, ATTR_READABLE_RULE})

    def __init__(self, entry: SamsungFrameConfigEntry, frame: FrameRuntime) -> None:
        self._entry = entry
        self._frame = frame
        self._attr_unique_id = f"{entry.entry_id}_rotation_rule"
        self._attr_device_info = frame_device_info(entry)

    @property
    def native_value(self) -> str:
        return shortened_rule(self._frame.rule())

    @property
    def extra_state_attributes(self) -> dict[str, object]:
        rule = self._frame.rule()
        return {
            ATTR_FULL_RULE: rule,
            ATTR_FULL_LENGTH: len(rule),
            ATTR_READABLE_RULE: self._frame.readable_rule(),
        }

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        # The rule can also change through the set_rule action.
        self.async_on_remove(self._frame.async_add_listener(self._handle_change))

    @callback
    def _handle_change(self) -> None:
        self.async_write_ha_state()

    async def async_set_value(self, value: str) -> None:
        """Apply the rule; on error keep the old rule and say why.

        Refused while the stored rule is longer than the state can show: the
        edit box only ever holds the shortened rule.
        """
        if len(self._frame.rule()) > RULE_STATE_MAX:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="rule_too_long_to_edit",
            )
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
