"""Select platform for Frame Curator."""
import logging

from homeassistant.components.select import SelectEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import (
    ART_MOTION_TIMER_OPTIONS,
    CONF_DUID,
    CONF_ENABLE_ART_SETTINGS,
    CONF_MATTE_COLOR,
    CONF_MATTE_ENABLED,
    CONF_MATTE_STYLE,
    CONF_SLIDESHOW_INTERVAL,
    DEFAULT_ENABLE_ART_SETTINGS,
    DEFAULT_MATTE_COLOR,
    DEFAULT_MATTE_STYLE,
    DEFAULT_SLIDESHOW_INTERVAL,
    DOMAIN,
    MATTE_COLORS,
    MATTE_STYLE_NONE,
    MATTE_STYLES,
    SLIDESHOW_INTERVAL_PRESETS,
)
from .runtime import SamsungFrameConfigEntry
from .tv_entity import TvBackedEntity

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: SamsungFrameConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the select platform."""
    _LOGGER.debug("Setting up select platform for entry: %s", entry.entry_id)
    client = entry.runtime_data.client
    entities = [
        SamsungFrameMatteStyleSelect(entry),
        SamsungFrameMatteColorSelect(entry),
        SamsungFrameSlideshowIntervalSelect(entry),
    ]
    if entry.options.get(CONF_ENABLE_ART_SETTINGS, DEFAULT_ENABLE_ART_SETTINGS):
        entities.append(SamsungFrameMotionTimerSelect(entry, client))
    async_add_entities(entities, True)


class SamsungFrameMatteStyleSelect(SelectEntity):
    """Select the matte (border) style. 'none' disables the matte."""

    _attr_has_entity_name = True
    _attr_entity_category = EntityCategory.CONFIG
    _attr_name = "Matte Style"
    _attr_icon = "mdi:image-frame"
    _attr_options = MATTE_STYLES

    def __init__(self, entry: ConfigEntry) -> None:
        """Initialize the select entity."""
        self._entry = entry
        self._attr_unique_id = f"{entry.entry_id}_matte_style"
        device_id = entry.data.get(CONF_DUID) or entry.entry_id
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, device_id)},
            name=entry.title,
            manufacturer="Samsung",
            model="The Frame",
        )

    @property
    def current_option(self) -> str | None:
        """Return the selected matte style."""
        style = self._entry.options.get(CONF_MATTE_STYLE)
        if style is None:
            # Legacy installs only had the matte_enabled on/off switch.
            if self._entry.options.get(CONF_MATTE_ENABLED):
                return DEFAULT_MATTE_STYLE
            return MATTE_STYLE_NONE
        return style if style in self._attr_options else MATTE_STYLE_NONE

    async def async_select_option(self, option: str) -> None:
        """Change the selected matte style."""
        new_data = {**self._entry.options}
        new_data[CONF_MATTE_STYLE] = option
        self.hass.config_entries.async_update_entry(self._entry, options=new_data)
        self.async_write_ha_state()


class SamsungFrameMatteColorSelect(SelectEntity):
    """Select the matte (border) color. Ignored when the style is 'none'."""

    _attr_has_entity_name = True
    _attr_entity_category = EntityCategory.CONFIG
    _attr_name = "Matte Color"
    _attr_icon = "mdi:palette"
    _attr_options = MATTE_COLORS

    def __init__(self, entry: ConfigEntry) -> None:
        """Initialize the select entity."""
        self._entry = entry
        self._attr_unique_id = f"{entry.entry_id}_matte_color"
        device_id = entry.data.get(CONF_DUID) or entry.entry_id
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, device_id)},
            name=entry.title,
            manufacturer="Samsung",
            model="The Frame",
        )

    @property
    def current_option(self) -> str | None:
        """Return the selected matte color."""
        return self._entry.options.get(CONF_MATTE_COLOR, DEFAULT_MATTE_COLOR)

    async def async_select_option(self, option: str) -> None:
        """Change the selected matte color."""
        new_data = {**self._entry.options}
        new_data[CONF_MATTE_COLOR] = option
        self.hass.config_entries.async_update_entry(self._entry, options=new_data)
        self.async_write_ha_state()


class SamsungFrameSlideshowIntervalSelect(SelectEntity):
    """Slideshow interval as friendly presets.

    A view over ``CONF_SLIDESHOW_INTERVAL`` (minutes): selecting a label
    writes the mapped minutes into the entry options, and the options update
    listener hot-reloads the slideshow timer.
    """

    _attr_has_entity_name = True
    _attr_entity_category = EntityCategory.CONFIG
    _attr_name = "Slideshow Interval"
    _attr_icon = "mdi:timer"
    _attr_options = list(SLIDESHOW_INTERVAL_PRESETS)

    def __init__(self, entry: ConfigEntry) -> None:
        """Initialize the select entity."""
        self._entry = entry
        self._attr_unique_id = f"{entry.entry_id}_interval_preset"
        device_id = entry.data.get(CONF_DUID) or entry.entry_id
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, device_id)},
            name=entry.title,
            manufacturer="Samsung",
            model="The Frame",
        )

    @property
    def current_option(self) -> str | None:
        """Map the saved minutes to a preset label.

        A saved value that is not a preset resolves to the closest preset
        not greater than the value, else the default, so this never returns
        an unknown option.
        """
        minutes = self._entry.options.get(
            CONF_SLIDESHOW_INTERVAL, DEFAULT_SLIDESHOW_INTERVAL
        )
        if minutes in SLIDESHOW_INTERVAL_PRESETS.values():
            return self._label_for(minutes)
        candidates = [
            value for value in SLIDESHOW_INTERVAL_PRESETS.values() if value <= minutes
        ]
        target = max(candidates) if candidates else DEFAULT_SLIDESHOW_INTERVAL
        return self._label_for(target)

    def _label_for(self, minutes: int) -> str:
        """Return the preset label for a preset value."""
        return next(
            label
            for label, value in SLIDESHOW_INTERVAL_PRESETS.items()
            if value == minutes
        )

    async def async_select_option(self, option: str) -> None:
        """Change the selected interval preset."""
        new_data = {**self._entry.options}
        new_data[CONF_SLIDESHOW_INTERVAL] = SLIDESHOW_INTERVAL_PRESETS[option]
        self.hass.config_entries.async_update_entry(self._entry, options=new_data)
        self.async_write_ha_state()


class SamsungFrameMotionTimerSelect(TvBackedEntity, SelectEntity):
    """Art Mode motion timer (auto-off after motion). Backed by the TV."""

    _attr_has_entity_name = True
    _attr_entity_category = EntityCategory.CONFIG
    _attr_name = "Motion Timer"
    _attr_icon = "mdi:timer-outline"
    _attr_options = ART_MOTION_TIMER_OPTIONS
    _attr_should_poll = False

    def __init__(self, entry: ConfigEntry, client) -> None:
        self._entry = entry
        self._client = client
        self._current: str | None = None
        self._attr_unique_id = f"{entry.entry_id}_motion_timer"
        device_id = entry.data.get(CONF_DUID) or entry.entry_id
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, device_id)},
            name=entry.title,
            manufacturer="Samsung",
            model="The Frame",
        )

    @property
    def current_option(self) -> str | None:
        return self._current

    async def async_read_tv(self) -> None:
        val = await self._client.async_get_artmode_setting("motion_timer")
        val = str(val) if val is not None else None
        self._current = val if val in self._attr_options else None

    async def async_select_option(self, option: str) -> None:
        await self._client.async_set_motion_timer(option)
        self._current = option
        self.async_write_ha_state()
