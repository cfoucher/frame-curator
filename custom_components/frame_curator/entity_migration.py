"""3.1.0 upgrade steps for existing entries, each run at most once.

* Frame entity IDs follow the 3.1 names. Only the object-ID suffix HA
  generated from the old name is replaced; the prefix (device name, and any
  area name HA put in front of it) is kept. An ID that does not end with the
  old suffix was customised and is left alone. A target ID already in use is
  skipped with a warning. The registry entries of the entities 3.1 removed are
  deleted. A flag in the entry data makes the whole step run once.
* The stored adoption source paths are dropped once adoption is done.
"""

from __future__ import annotations

import logging

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_registry as er

from . import adoption
from .const import (
    CONF_ADOPT_FRAME_DB,
    CONF_ADOPTED,
    CONF_ADOPTED_FRAME_ID,
    CONF_ADOPTED_FROM,
    CONF_ENTITY_IDS_V31,
    DOMAIN,
)

_LOGGER = logging.getLogger(__name__)

# (domain, unique-ID suffix, old object-ID suffix, new object-ID suffix)
RENAMES: tuple[tuple[str, str, str, str], ...] = (
    ("switch", "slideshow_enabled", "slideshow_enabled", "rotation"),
    ("switch", "auto_shuffle", "auto_shuffle", "rotation_auto_shuffle"),
    ("switch", "brightness_sensor", "auto_brightness", "art_mode_auto_brightness"),
    ("number", "slideshow_interval", "slideshow_interval", "rotation_interval"),
    ("number", "tv_window", "tv_window", "cache_on_tv"),
    ("number", "ha_window", "ha_window", "cache_in_ha"),
)

# (domain, unique-ID suffix) of the entities 3.1 removed.
REMOVED: tuple[tuple[str, str], ...] = (
    ("select", "interval_preset"),
    ("number", "gallery_page"),
    ("sensor", "art_library"),
)


def _new_entity_id(entity_id: str, old: str, new: str) -> str | None:
    """``entity_id`` with the ``old`` object-ID suffix replaced, or None if customised."""
    domain, object_id = entity_id.split(".", 1)
    if object_id == old:
        return f"{domain}.{new}"
    if object_id.endswith(f"_{old}"):
        return f"{domain}.{object_id[: -len(old)]}{new}"
    return None


async def async_migrate_entity_ids(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Rename a frame's entity IDs to the 3.1 names and drop removed entities, once."""
    if entry.data.get(CONF_ENTITY_IDS_V31):
        return
    registry = er.async_get(hass)
    for domain, uid_suffix, old, new in RENAMES:
        entity_id = registry.async_get_entity_id(domain, DOMAIN, f"{entry.entry_id}_{uid_suffix}")
        if entity_id is None:
            continue
        target = _new_entity_id(entity_id, old, new)
        if target is None:
            _LOGGER.debug("Keeping customised entity ID %s", entity_id)
            continue
        if registry.async_is_registered(target) or hass.states.get(target) is not None:
            _LOGGER.warning("Not renaming %s: %s is already in use", entity_id, target)
            continue
        try:
            registry.async_update_entity(entity_id, new_entity_id=target)
        except ValueError as err:
            _LOGGER.warning("Not renaming %s to %s: %s", entity_id, target, err)
            continue
        _LOGGER.info("Renamed %s to %s", entity_id, target)
    for domain, uid_suffix in REMOVED:
        entity_id = registry.async_get_entity_id(domain, DOMAIN, f"{entry.entry_id}_{uid_suffix}")
        if entity_id is not None:
            _LOGGER.info("Removing entity %s (removed in 3.1)", entity_id)
            registry.async_remove(entity_id)
    hass.config_entries.async_update_entry(entry, data={**entry.data, CONF_ENTITY_IDS_V31: True})


@callback
def clear_adoption_paths(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Drop the stored adoption source paths once adoption is done.

    A library entry only stores ``adopted_from`` after its copy succeeded in
    the config flow. A frame entry keeps ``adopt_frame_db`` until its first
    setup has copied it (or found its own database already there); that sets
    ``adopted``. The old entry ID replaces the frame's path, so the config
    flow still treats that database as taken. ``adopted`` and
    ``adopted_rows`` stay.
    """
    data = dict(entry.data)
    if CONF_ADOPTED_FROM in data:
        del data[CONF_ADOPTED_FROM]
    src = data.get(CONF_ADOPT_FRAME_DB)
    if src and data.get(CONF_ADOPTED):
        del data[CONF_ADOPT_FRAME_DB]
        data[CONF_ADOPTED_FRAME_ID] = adoption.old_entry_id(src)
    if data != entry.data:
        hass.config_entries.async_update_entry(entry, data=data)
