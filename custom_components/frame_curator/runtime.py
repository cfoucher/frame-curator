"""Per-config-entry runtime state for Frame Curator."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.helpers.device_registry import DeviceInfo

from .const import CONF_DUID, DOMAIN

if TYPE_CHECKING:
    from homeassistant.helpers.update_coordinator import DataUpdateCoordinator

    from .api import SamsungFrameClient
    from .frame_runtime import FrameRuntime


@dataclass(slots=True)
class SamsungFrameRuntimeData:
    """Resources owned by one loaded Samsung Frame config entry."""

    client: SamsungFrameClient
    frame: FrameRuntime | None = None
    coordinator: DataUpdateCoordinator[dict[str, Any]] | None = None
    timer_unsub: Callable[[], None] | None = None
    slideshow_running: bool = False
    slideshow_retries: int = 0
    retry_unsub: Callable[[], None] | None = None
    # (interval, enabled) the slideshow timer was last started with; an
    # options write that leaves both alone keeps the running timer.
    timer_settings: tuple[Any, Any] | None = None
    # 2.1.0: stops the background TV connect loop (set by frame setup).
    stop_tv_connect: Callable[[], None] | None = None
    # 2.1.0: retry the TV now (Reset TV connection, set_artmode, the Art Mode
    # switch); a no-op once the TV has answered.
    kick_tv_connect: Callable[[], None] | None = None
    # 2.1.1: the running Art Mode on sequence (wake and retries), shared by
    # the Art Mode switch and set_artmode so only one runs per frame.
    art_on_task: asyncio.Task | None = None


type SamsungFrameConfigEntry = ConfigEntry[SamsungFrameRuntimeData]


def frame_device_info(entry: ConfigEntry) -> DeviceInfo:
    """The frame's device, shared by every platform (keyed by DUID when known)."""
    return DeviceInfo(
        identifiers={(DOMAIN, entry.data.get(CONF_DUID) or entry.entry_id)},
        name=entry.title,
        manufacturer="Samsung",
        model="The Frame",
    )
