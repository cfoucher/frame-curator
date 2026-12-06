"""Which config entry is the library and which are frames.

One domain carries two entry kinds: the single library entry (role primary
or client) and one frame entry per TV. ``entry.data["kind"]`` says which.
Entries without a kind are frames from before the library existed; only the
migration should still see those.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant

from .const import CONF_KIND, DOMAIN, KIND_FRAME, KIND_LIBRARY

if TYPE_CHECKING:
    from .library_runtime import LibraryRuntime

LIBRARY_RUNTIME_KEY = "library_runtime"


def entry_kind(entry: ConfigEntry) -> str:
    """Return ``"library"`` or ``"frame"`` for an entry of this domain."""
    return KIND_LIBRARY if entry.data.get(CONF_KIND) == KIND_LIBRARY else KIND_FRAME


def library_entry(hass: HomeAssistant) -> ConfigEntry | None:
    """Return the library entry, loaded or not, or None when there is none."""
    return next(
        (
            entry
            for entry in hass.config_entries.async_entries(DOMAIN)
            if entry_kind(entry) == KIND_LIBRARY
        ),
        None,
    )


def frame_entries(hass: HomeAssistant) -> list[ConfigEntry]:
    """Return every frame entry, loaded or not."""
    return [
        entry
        for entry in hass.config_entries.async_entries(DOMAIN)
        if entry_kind(entry) == KIND_FRAME
    ]


def library_runtime(hass: HomeAssistant) -> LibraryRuntime | None:
    """Return the loaded library runtime, or None while the library is not loaded."""
    return hass.data.get(DOMAIN, {}).get(LIBRARY_RUNTIME_KEY)
