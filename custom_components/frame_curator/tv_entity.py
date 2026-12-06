"""Entities whose state comes from the TV (2.1.0).

The frame entry sets up while the TV is asleep. These entities are
unavailable until the TV answers the startup handshake, read their TV
settings then (not when added, so platform setup never waits on the TV), and
stay quiet otherwise. Entities backed by the frame database or the options
do not use this.
"""

from __future__ import annotations

import logging

from homeassistant.core import callback

_LOGGER = logging.getLogger(__name__)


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
