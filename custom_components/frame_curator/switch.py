"""Switch platform for Frame Curator."""
import logging
from time import monotonic

from homeassistant.components.switch import SwitchEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity, DataUpdateCoordinator

from .const import (
    CONF_DUID,
    CONF_ENABLE_ART_SETTINGS,
    CONF_SLIDESHOW_ENABLED,
    DEFAULT_ENABLE_ART_SETTINGS,
    DOMAIN,
)
from .media_player import ensure_art_coordinator
from .runtime import SamsungFrameConfigEntry, frame_device_info
from .tv_entity import TvBackedEntity, tv_ready

_LOGGER = logging.getLogger(__name__)

# The Art Mode switch keeps its optimistic state this long unless a poll agrees.
OPTIMISTIC_SECONDS = 10


async def async_setup_entry(
    hass: HomeAssistant,
    entry: SamsungFrameConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the switch platform."""
    _LOGGER.debug("Setting up switch platform for entry: %s", entry.entry_id)
    client = entry.runtime_data.client
    entities: list[SwitchEntity] = [
        SamsungFrameSlideshowSwitch(entry),
        FrameArtModeSwitch(entry, client, ensure_art_coordinator(hass, entry)),
    ]
    frame = getattr(entry.runtime_data, "frame", None)
    if frame is not None:
        entities.append(FrameAutoShuffleSwitch(entry, frame))
    if entry.options.get(CONF_ENABLE_ART_SETTINGS, DEFAULT_ENABLE_ART_SETTINGS):
        entities.append(SamsungFrameBrightnessSensorSwitch(entry, client))
    async_add_entities(entities, True)


class SamsungFrameSlideshowSwitch(SwitchEntity):
    """Switch entity to enable/disable slideshow."""

    _attr_has_entity_name = True
    _attr_translation_key = "rotation"
    _attr_icon = "mdi:play-pause"

    def __init__(self, entry: ConfigEntry) -> None:
        """Initialize the switch entity."""
        self._entry = entry
        self._attr_unique_id = f"{entry.entry_id}_slideshow_enabled"
        # Use duid for device identifiers to ensure all platforms group together
        device_id = entry.data.get(CONF_DUID) or entry.entry_id
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, device_id)},
            name=entry.title,
            manufacturer="Samsung",
            model="The Frame",
        )

    @property
    def is_on(self) -> bool:
        """Return True if entity is on."""
        return self._entry.options.get(CONF_SLIDESHOW_ENABLED, False)

    async def async_turn_on(self, **kwargs) -> None:
        """Turn the entity on."""
        new_data = {**self._entry.options}
        new_data[CONF_SLIDESHOW_ENABLED] = True
        
        self.hass.config_entries.async_update_entry(
            self._entry, options=new_data
        )
        self.async_write_ha_state()

    async def async_turn_off(self, **kwargs) -> None:
        """Turn the entity off."""
        new_data = {**self._entry.options}
        new_data[CONF_SLIDESHOW_ENABLED] = False
        
        self.hass.config_entries.async_update_entry(
            self._entry, options=new_data
        )
        self.async_write_ha_state()


class FrameAutoShuffleSwitch(SwitchEntity):
    """Reshuffle the playlist each time it wraps to the start (stored in the frame DB)."""

    _attr_has_entity_name = True
    _attr_entity_category = EntityCategory.CONFIG
    _attr_translation_key = "rotation_auto_shuffle"
    _attr_icon = "mdi:shuffle"
    _attr_should_poll = False

    def __init__(self, entry: ConfigEntry, frame) -> None:
        self._frame = frame
        self._attr_unique_id = f"{entry.entry_id}_auto_shuffle"
        self._attr_device_info = frame_device_info(entry)

    @property
    def is_on(self) -> bool:
        return self._frame.auto_shuffle()

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.async_on_remove(self._frame.async_add_listener(self.async_write_ha_state))

    async def async_turn_on(self, **kwargs) -> None:
        await self._frame.set_auto_shuffle(True)
        self.async_write_ha_state()

    async def async_turn_off(self, **kwargs) -> None:
        await self._frame.set_auto_shuffle(False)
        self.async_write_ha_state()


class FrameArtModeSwitch(TvBackedEntity, CoordinatorEntity, SwitchEntity):
    """Art Mode on the TV (2.1.0), from the media player's Art Mode poll.

    On calls the set_artmode path (with the Wake-on-LAN and power-key
    options); off leaves Art Mode, which shows normal TV. The state is set
    optimistically after a successful call and the poll is refreshed, so the
    real state follows within one poll.
    """

    _attr_has_entity_name = True
    _attr_translation_key = "art_mode"
    _attr_icon = "mdi:image-frame"

    def __init__(self, entry: ConfigEntry, client, coordinator: DataUpdateCoordinator) -> None:
        super().__init__(coordinator)
        self._entry = entry
        self._client = client
        self._optimistic: bool | None = None
        self._optimistic_until = 0.0
        self._attr_unique_id = f"{entry.entry_id}_art_mode"
        self._attr_device_info = frame_device_info(entry)

    @property
    def available(self) -> bool:
        # 2.1.1: with a wake path configured, On can wake the TV, so the
        # switch stays available while the TV is asleep: since startup (no
        # handshake yet) or after it (the poll fails). 2.1.0 followed the
        # poll, so a TV that fell asleep later made the switch unavailable.
        from .art_mode_on import has_wake_path

        if has_wake_path(self._entry.options):
            return True
        return super().available

    def _reachable(self) -> bool:
        """The TV answered the handshake and the last poll."""
        return tv_ready(self._client) and self.coordinator.last_update_success

    def _poll_state(self) -> bool | None:
        status = (self.coordinator.data or {}).get("status")
        if status in ("on", "true", "1"):
            return True
        if status in ("off", "false", "0"):
            return False
        return None

    @property
    def is_on(self) -> bool | None:
        if self._optimistic is not None:
            return self._optimistic
        if not self._reachable():
            # Off (a toggle that can be pressed), not unknown and not the
            # failed poll's stale value.
            return False
        return self._poll_state()

    @callback
    def _handle_coordinator_update(self) -> None:
        # The optimistic value holds until a poll agrees or OPTIMISTIC_SECONDS
        # pass: the TV can report the old state for a poll or two (2.1.0).
        if self._optimistic is not None and (
            self._poll_state() == self._optimistic or monotonic() >= self._optimistic_until
        ):
            self._optimistic = None
        super()._handle_coordinator_update()

    async def _async_set(self, enabled: bool) -> None:
        # 2.1.1 wake and retries; 2.1.5 shared with the media player.
        from .art_mode_on import async_entity_set_art_mode

        await async_entity_set_art_mode(self.hass, self._entry, self._client, enabled)
        self._optimistic = enabled
        self._optimistic_until = monotonic() + OPTIMISTIC_SECONDS
        self.async_write_ha_state()
        await self.coordinator.async_request_refresh()

    async def async_turn_on(self, **kwargs) -> None:
        await self._async_set(True)

    async def async_turn_off(self, **kwargs) -> None:
        await self._async_set(False)


class SamsungFrameBrightnessSensorSwitch(TvBackedEntity, SwitchEntity):
    """Auto-brightness (Art Mode light sensor). Backed by the TV, read once."""

    _attr_has_entity_name = True
    _attr_entity_category = EntityCategory.CONFIG
    _attr_translation_key = "art_mode_auto_brightness"
    _attr_icon = "mdi:brightness-auto"
    _attr_should_poll = False

    def __init__(self, entry: ConfigEntry, client) -> None:
        self._entry = entry
        self._client = client
        self._is_on: bool | None = None
        self._attr_unique_id = f"{entry.entry_id}_brightness_sensor"
        device_id = entry.data.get(CONF_DUID) or entry.entry_id
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, device_id)},
            name=entry.title,
            manufacturer="Samsung",
            model="The Frame",
        )

    @property
    def is_on(self) -> bool | None:
        return self._is_on

    async def async_read_tv(self) -> None:
        val = await self._client.async_get_artmode_setting("brightness_sensor_setting")
        self._is_on = str(val).lower() in ("on", "1", "true") if val is not None else None

    async def _async_set(self, enabled: bool) -> None:
        if not await self._client.async_set_brightness_sensor(enabled):
            raise HomeAssistantError("The TV did not confirm the auto-brightness change")
        self._is_on = enabled
        self.async_write_ha_state()

    async def async_turn_on(self, **kwargs) -> None:
        await self._async_set(True)

    async def async_turn_off(self, **kwargs) -> None:
        await self._async_set(False)
