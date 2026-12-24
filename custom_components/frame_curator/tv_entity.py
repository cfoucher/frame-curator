"""Entities whose state comes from the TV (2.1.0).

The frame entry sets up while the TV is asleep. These entities are
unavailable until the TV answers the startup handshake and read their TV
settings then (not when added, so platform setup never waits on the TV) and
when the TV or Art Mode comes back (``TvSettingsReread``). Entities backed by
the frame database or the options do not use this.
"""

from __future__ import annotations

import logging
from time import monotonic

from homeassistant.core import callback

_LOGGER = logging.getLogger(__name__)

# At most one round of settings reads per this time, however often the TV flaps.
SETTINGS_REREAD_SECONDS = 120
# A setting without an answer is dropped after this many reads per return.
SETTINGS_REREAD_TRIES = 3


def tv_ready(client) -> bool:
    """False until the TV answered; clients without the flag count as ready."""
    return bool(getattr(client, "tv_ready", True))


class TvBackedEntity:
    """Mixin (put it first in the bases): availability follows the TV."""

    _client = None

    @property
    def available(self) -> bool:
        return tv_ready(self._client) and super().available

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        add = getattr(self._client, "add_connection_listener", None)
        if callable(add):
            remove = add(self._on_tv_connected)
            if callable(remove):
                self.async_on_remove(remove)
        if tv_ready(self._client):
            await self._async_read_tv_safely()

    async def async_read_tv(self) -> None:
        """Read this entity's value from the TV; override."""

    async def _async_read_tv_safely(self) -> None:
        try:
            await self.async_read_tv()
        except Exception as err:  # noqa: BLE001 - a missed read keeps the last value
            _LOGGER.debug("%s: TV read failed: %r", self.entity_id, err)

    @callback
    def _on_tv_connected(self) -> None:
        if self.hass is None:
            return
        self.hass.async_create_task(self._async_tv_connected())

    async def _async_tv_connected(self) -> None:
        await self._async_read_tv_safely()
        if self.entity_id:
            self.async_write_ha_state()


class TvSettingEntity(TvBackedEntity):
    """A setting stored on the TV. ``async_read_setting``: its value, None without an answer."""

    _tv_value = None
    read_missed = False  # no answer for a setting that the TV did answer before

    async def async_added_to_hass(self) -> None:
        settings = self._entry.runtime_data.tv_settings.entities
        settings.append(self)
        self.async_on_remove(lambda: settings.remove(self))
        await super().async_added_to_hass()

    async def async_read_tv(self) -> None:
        before = self._tv_value
        self.read_missed = before is not None
        value = await self.async_read_setting()
        if value is None:
            return
        self.read_missed = False
        if self._tv_value == before:  # else set in Home Assistant during the read, so newer
            self._tv_value = value


class TvSettingsReread:
    """Read the settings again, one by one, when a poll finds Art Mode back on."""

    def __init__(self) -> None:
        self.entities: list[TvSettingEntity] = []
        self._due: dict[TvSettingEntity, int] = {}  # reads left
        self._next = 0.0
        self._task = None

    @callback
    def observe(self, hass, entry, art_on: bool | None) -> None:
        """Take one poll: False is off or unreachable, None is no clear answer."""
        self._art_on = art_on is True
        if art_on is False:
            self._due = dict.fromkeys(self.entities, SETTINGS_REREAD_TRIES)
        elif art_on and self._due and monotonic() >= self._next and (self._task is None or self._task.done()):
            self._next = monotonic() + SETTINGS_REREAD_SECONDS
            self._task = entry.async_create_background_task(hass, self._async_read(), "frame settings reread")

    async def _async_read(self) -> None:
        due = self._due  # replaced when Art Mode goes off: a read from before does not count then
        for entity in [entity for entity in self.entities if entity in due]:
            if not self._art_on:
                return
            due[entity] -= 1
            await entity._async_tv_connected()
            if not entity.read_missed or not due[entity]:
                del due[entity]
