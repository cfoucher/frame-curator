"""Number platform for Frame Curator."""
import logging

from homeassistant.components.number import NumberEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import (
    CONF_DUID,
    CONF_ENABLE_ART_SETTINGS,
    CONF_HA_WINDOW,
    CONF_SLIDESHOW_INTERVAL,
    CONF_TV_WINDOW,
    DEFAULT_ENABLE_ART_SETTINGS,
    DEFAULT_HA_WINDOW,
    DEFAULT_SLIDESHOW_INTERVAL,
    DEFAULT_TV_WINDOW,
    DOMAIN,
    MAX_HA_WINDOW,
    MAX_TV_WINDOW,
)
from .frame_runtime import windows_from_options
from .runtime import SamsungFrameConfigEntry, frame_device_info
from .tv_entity import TvBackedEntity

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: SamsungFrameConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the number platform."""
    _LOGGER.debug("Setting up number platform for entry: %s", entry.entry_id)
    client = entry.runtime_data.client
    entities = [
        SamsungFrameSlideshowInterval(entry),
        SamsungFrameGalleryPage(entry),
        FrameWindowNumber(entry, CONF_TV_WINDOW, "TV Window", MAX_TV_WINDOW, DEFAULT_TV_WINDOW),
        FrameWindowNumber(entry, CONF_HA_WINDOW, "HA Window", MAX_HA_WINDOW, DEFAULT_HA_WINDOW),
    ]
    if entry.options.get(CONF_ENABLE_ART_SETTINGS, DEFAULT_ENABLE_ART_SETTINGS):
        entities += [
            SamsungFrameBrightness(entry, client),
            SamsungFrameColorTemperature(entry, client),
            SamsungFrameMotionSensitivity(entry, client),
        ]
    async_add_entities(entities, True)


class SamsungFrameSlideshowInterval(NumberEntity):
    """Number entity to control slideshow interval (minutes)."""

    _attr_has_entity_name = True
    _attr_entity_category = EntityCategory.CONFIG
    _attr_name = "Slideshow Interval"
    _attr_native_min_value = 0
    _attr_native_max_value = 1440  # 24 hours
    _attr_native_step = 1
    _attr_native_unit_of_measurement = "min"
    _attr_icon = "mdi:timer-refresh"

    def __init__(self, entry: ConfigEntry) -> None:
        """Initialize the number entity."""
        self._entry = entry
        # Unique ID based on entry ID
        self._attr_unique_id = f"{entry.entry_id}_slideshow_interval"
        # Use duid for device identifiers to ensure all platforms group together
        device_id = entry.data.get(CONF_DUID) or entry.entry_id
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, device_id)},
            name=entry.title,
            manufacturer="Samsung",
            model="The Frame",
        )

    @property
    def native_value(self) -> float:
        """Return the current value (preconfigured default when unset)."""
        return self._entry.options.get(CONF_SLIDESHOW_INTERVAL, DEFAULT_SLIDESHOW_INTERVAL)

    async def async_set_native_value(self, value: float) -> None:
        """Update the current value."""
        new_data = {**self._entry.options}
        new_data[CONF_SLIDESHOW_INTERVAL] = int(value)
        
        # This will trigger the update listener in __init__.py
        self.hass.config_entries.async_update_entry(
            self._entry, options=new_data
        )
        self.async_write_ha_state()


class SamsungFrameGalleryPage(NumberEntity):
    """Number entity to control gallery page (ephemeral state)."""

    _attr_has_entity_name = True
    _attr_entity_category = EntityCategory.CONFIG
    _attr_name = "Gallery Page"
    _attr_native_min_value = 1
    _attr_native_max_value = 1000
    _attr_native_step = 1
    _attr_icon = "mdi:book-open-page-variant"
    _attr_mode = "box"

    def __init__(self, entry: ConfigEntry) -> None:
        """Initialize the number entity."""
        self._entry = entry
        # Unique ID based on entry ID
        self._attr_unique_id = f"{entry.entry_id}_gallery_page"
        # Use duid for device identifiers
        device_id = entry.data.get(CONF_DUID) or entry.entry_id
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, device_id)},
            name=entry.title,
            manufacturer="Samsung",
            model="The Frame",
        )
        # Store state in memory only, defaulting to 1
        self._current_page = 1.0

    @property
    def native_value(self) -> float:
        """Return the current value."""
        return self._current_page

    async def async_set_native_value(self, value: float) -> None:
        """Update the current value."""
        self._current_page = value
        self.async_write_ha_state()


class FrameWindowNumber(NumberEntity):
    """A prefetch window size (items ahead of the cursor), kept in the frame options.

    A change applies in place: the frame runtime gets the new sizes and asks
    for a sync and a fill; the options listener does not reload the entry.
    """

    _attr_has_entity_name = True
    _attr_entity_category = EntityCategory.CONFIG
    _attr_icon = "mdi:image-multiple-outline"
    _attr_native_min_value = 0
    _attr_native_step = 1
    _attr_mode = "box"

    def __init__(
        self, entry: SamsungFrameConfigEntry, key: str, name: str, maximum: int, default: int
    ) -> None:
        self._entry = entry
        self._key = key
        self._default = default
        self._attr_name = name
        self._attr_native_max_value = maximum
        self._attr_unique_id = f"{entry.entry_id}_{key}"
        self._attr_device_info = frame_device_info(entry)

    @property
    def native_value(self) -> float:
        try:
            return int(self._entry.options.get(self._key, self._default))
        except (TypeError, ValueError):
            return self._default

    async def async_set_native_value(self, value: float) -> None:
        options = {**self._entry.options, self._key: int(value)}
        self.hass.config_entries.async_update_entry(self._entry, options=options)
        runtime = self._entry.runtime_data
        if runtime is not None and runtime.frame is not None:
            runtime.frame.apply_windows(windows_from_options(options))
        self.async_write_ha_state()


class _SamsungFrameArtSetting(TvBackedEntity, NumberEntity):
    """Base for Art-Mode display settings read from / written to the TV.

    These don't poll (to avoid extra TV connections); the value is read once
    when the TV first answers and updated optimistically on change. Changes
    made with the TV remote won't be reflected until HA restarts.
    """

    _attr_has_entity_name = True
    _attr_should_poll = False
    _attr_native_step = 1

    def __init__(self, entry: ConfigEntry, client, suffix: str) -> None:
        self._entry = entry
        self._client = client
        self._value: float | None = None
        self._attr_unique_id = f"{entry.entry_id}_{suffix}"
        device_id = entry.data.get(CONF_DUID) or entry.entry_id
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, device_id)},
            name=entry.title,
            manufacturer="Samsung",
            model="The Frame",
        )

    @property
    def native_value(self) -> float | None:
        return self._value


class SamsungFrameBrightness(_SamsungFrameArtSetting):
    """Art Mode brightness (0-10)."""

    _attr_name = "Art Mode Brightness"
    _attr_icon = "mdi:brightness-6"
    _attr_native_min_value = 0
    _attr_native_max_value = 10

    def __init__(self, entry: ConfigEntry, client) -> None:
        super().__init__(entry, client, "art_brightness")

    async def async_read_tv(self) -> None:
        self._value = await self._client.async_get_brightness()

    async def async_set_native_value(self, value: float) -> None:
        await self._client.async_set_brightness(int(value))
        self._value = int(value)
        self.async_write_ha_state()


class SamsungFrameColorTemperature(_SamsungFrameArtSetting):
    """Art Mode color temperature (-5..5)."""

    _attr_name = "Art Mode Color Temperature"
    _attr_icon = "mdi:thermometer"
    _attr_native_min_value = -5
    _attr_native_max_value = 5

    def __init__(self, entry: ConfigEntry, client) -> None:
        super().__init__(entry, client, "art_color_temp")

    async def async_read_tv(self) -> None:
        self._value = await self._client.async_get_color_temperature()

    async def async_set_native_value(self, value: float) -> None:
        await self._client.async_set_color_temperature(int(value))
        self._value = int(value)
        self.async_write_ha_state()


class SamsungFrameMotionSensitivity(_SamsungFrameArtSetting):
    """Art Mode motion-sensor sensitivity (1-3)."""

    _attr_entity_category = EntityCategory.CONFIG
    _attr_name = "Motion Sensitivity"
    _attr_icon = "mdi:motion-sensor"
    _attr_native_min_value = 1
    _attr_native_max_value = 3

    def __init__(self, entry: ConfigEntry, client) -> None:
        super().__init__(entry, client, "motion_sensitivity")

    async def async_read_tv(self) -> None:
        val = await self._client.async_get_artmode_setting("motion_sensitivity")
        try:
            self._value = int(val) if val is not None else None
        except (ValueError, TypeError):
            self._value = None

    async def async_set_native_value(self, value: float) -> None:
        await self._client.async_set_motion_sensitivity(int(value))
        self._value = int(value)
        self.async_write_ha_state()
