"""Per-config-entry runtime state for Frame Curator."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.helpers.device_registry import DeviceInfo

from .const import CONF_DUID, DOMAIN
from .tv_entity import TvSettingsReread

if TYPE_CHECKING:
    from homeassistant.helpers.update_coordinator import DataUpdateCoordinator

    from .api import SamsungFrameClient
    from .frame_runtime import FrameRuntime


@dataclass(slots=True)
class SamsungFrameRuntimeData:
    """Resources owned by one loaded Samsung Frame config entry."""

    client: SamsungFrameClient
    frame: FrameRuntime | None = None
    # The Art Mode poll supplies seen time for rotation.
    coordinator: DataUpdateCoordinator[dict[str, Any]] | None = None
    stop_tv_connect: Callable[[], asyncio.Task | None] | None = None
    # Retry the TV now; no-op once the TV has answered.
    kick_tv_connect: Callable[[], None] | None = None
    # One shared Art Mode On task per frame, including wake and retries.
    # Both the Art Mode switch and set_artmode join it.
    art_on_task: asyncio.Task | None = None
    stop_task: asyncio.Task | None = None
    # Reads the TV's settings again when the TV or Art Mode comes back.
    tv_settings: TvSettingsReread = field(default_factory=TvSettingsReread)


type SamsungFrameConfigEntry = ConfigEntry[SamsungFrameRuntimeData]


def frame_device_info(entry: ConfigEntry) -> DeviceInfo:
    """The frame's device, shared by every platform (keyed by DUID when known)."""
    return DeviceInfo(
        identifiers={(DOMAIN, entry.data.get(CONF_DUID) or entry.entry_id)},
        name=entry.title,
        manufacturer="Samsung",
        model="The Frame",
    )
