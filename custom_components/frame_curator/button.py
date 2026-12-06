"""Button platform: Next, Previous, Shuffle, Trim TV now and Reset TV connection."""

from __future__ import annotations

from collections.abc import Awaitable, Callable

from homeassistant.components.button import ButtonEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .frame_runtime import FrameRuntime
from .runtime import SamsungFrameConfigEntry, frame_device_info

# (unique ID suffix, name, icon, FrameRuntime method)
_BUTTONS = (
    ("next", "Next", "mdi:skip-next", "next"),
    ("previous", "Previous", "mdi:skip-previous", "previous"),
    ("shuffle", "Shuffle", "mdi:shuffle-variant", "shuffle"),
    ("trim_tv", "Trim TV Now", "mdi:content-cut", "trim_tv"),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: SamsungFrameConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the playlist buttons and the TV connection reset."""
    entities: list[ButtonEntity] = [FrameResetConnectionButton(entry)]
    frame = entry.runtime_data.frame
    if frame is not None:
        entities.extend(
            FramePlaylistButton(entry, frame, suffix, name, icon, method)
            for suffix, name, icon, method in _BUTTONS
        )
    async_add_entities(entities)


class FrameResetConnectionButton(ButtonEntity):
    """Abort stuck TV operations and free the Art lock without a reload."""

    _attr_has_entity_name = True
    _attr_entity_category = EntityCategory.CONFIG
    _attr_name = "Reset TV connection"
    _attr_icon = "mdi:lan-disconnect"

    def __init__(self, entry: SamsungFrameConfigEntry) -> None:
        self._entry = entry
        self._attr_unique_id = f"{entry.entry_id}_reset_tv_connection"
        self._attr_device_info = frame_device_info(entry)

    async def async_press(self) -> None:
        from .art_mode_on import abort_art_mode_on

        runtime = self._entry.runtime_data
        # 2.1.1: a running Art Mode on sequence stops too (its waits hold no
        # TV call for the reset to abort); every caller gets the reset error.
        abort_art_mode_on(runtime)
        await runtime.client.async_reset_connection()
        # A TV that slept through startup: try it now, not at the next back-off.
        kick = getattr(runtime, "kick_tv_connect", None)
        if callable(kick):
            kick()


class FramePlaylistButton(ButtonEntity):
    """One playlist action on the frame runtime."""

    _attr_has_entity_name = True

    def __init__(
        self,
        entry: SamsungFrameConfigEntry,
        frame: FrameRuntime,
        suffix: str,
        name: str,
        icon: str,
        method: str,
    ) -> None:
        self._frame = frame
        self._method = method
        self._attr_unique_id = f"{entry.entry_id}_{suffix}"
        self._attr_name = name
        self._attr_icon = icon
        self._attr_device_info = frame_device_info(entry)

    async def async_press(self) -> None:
        action: Callable[[], Awaitable[None]] = getattr(self._frame, self._method)
        await action()
