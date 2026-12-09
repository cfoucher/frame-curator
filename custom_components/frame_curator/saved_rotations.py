"""3.4.0: saved rotations, one store per Home Assistant, shared by its frames.

There is one library per Home Assistant, so each Home Assistant keeps one
list (primary or client), shared by every frame on that box and never synced
between boxes. It is stored per Home Assistant, not per library entry:
removing and re-adding the library entry keeps it.
The card reads and edits it over the ``frame_curator/saved_rotations/*``
websocket commands. **Switch to** is the card calling ``set_rule`` with the
saved rule, so nothing here touches a frame.
"""

from __future__ import annotations

import logging
from typing import Any

import voluptuous as vol
from homeassistant.components import websocket_api
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.storage import Store

from . import roles
from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)

STORAGE_VERSION = 1
NAME_MAX = 40

ERR_NAME_INVALID = "name_invalid"
ERR_NAME_EXISTS = "name_exists"
ERR_NOT_FOUND = "not_found"
ERR_NOT_LOADED = "not_loaded"


# One store per Home Assistant, deliberately without the library entry id.
STORAGE_KEY = f"{DOMAIN}.saved_rotations"


class SavedRotationError(Exception):
    """A refused change; ``code`` is the websocket error code."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def clean_name(name: str) -> str:
    """The trimmed name, or SavedRotationError when it is not 1-40 characters."""
    trimmed = name.strip()
    if not 1 <= len(trimmed) <= NAME_MAX:
        raise SavedRotationError(
            ERR_NAME_INVALID, f"A name must be 1 to {NAME_MAX} characters long"
        )
    return trimmed


def _key(name: str) -> str:
    return name.casefold()


class SavedRotations:
    """This Home Assistant's saved rotations, kept in memory and in a Store.

    Names are unique case-insensitively; the list is returned sorted that
    way. Rules are stored byte-for-byte, without a length limit.
    """

    def __init__(self, hass: HomeAssistant) -> None:
        self._store: Store[dict[str, Any]] = Store(hass, STORAGE_VERSION, STORAGE_KEY)
        self._items: dict[str, dict[str, str]] = {}

    async def async_load(self) -> None:
        data = await self._store.async_load()
        self._items = {}
        rotations = data.get("rotations") if isinstance(data, dict) else None
        for item in rotations if isinstance(rotations, list) else []:
            if not isinstance(item, dict):
                continue
            name, rule = item.get("name"), item.get("rule")
            if not isinstance(name, str) or not isinstance(rule, str):
                continue
            try:
                name = clean_name(name)
            except SavedRotationError:
                continue
            self._items.setdefault(_key(name), {"name": name, "rule": rule})
        if rotations is not None and len(self._items) != len(rotations):
            _LOGGER.warning(
                "Saved rotations: skipped unreadable entries in %s; they will be "
                "dropped on the next change to the list",
                self._store.key,
            )

    def list(self) -> list[dict[str, str]]:
        return [dict(self._items[key]) for key in sorted(self._items)]

    async def async_save(self, name: str, rule: str, overwrite: bool = False) -> list[dict[str, str]]:
        name = clean_name(name)
        key = _key(name)
        if key in self._items and not overwrite:
            raise SavedRotationError(ERR_NAME_EXISTS, f"A saved rotation is already called {name!r}")
        self._items[key] = {"name": name, "rule": rule}
        return await self._async_write()

    async def async_rename(self, name: str, new_name: str) -> list[dict[str, str]]:
        old_key = _key(name.strip())
        if old_key not in self._items:
            raise SavedRotationError(ERR_NOT_FOUND, f"No saved rotation is called {name!r}")
        new_name = clean_name(new_name)
        new_key = _key(new_name)
        if new_key != old_key and new_key in self._items:
            raise SavedRotationError(ERR_NAME_EXISTS, f"A saved rotation is already called {new_name!r}")
        item = self._items.pop(old_key)
        self._items[new_key] = {"name": new_name, "rule": item["rule"]}
        return await self._async_write()

    async def async_delete(self, name: str) -> list[dict[str, str]]:
        if self._items.pop(_key(name.strip()), None) is None:
            raise SavedRotationError(ERR_NOT_FOUND, f"No saved rotation is called {name!r}")
        return await self._async_write()

    async def _async_write(self) -> list[dict[str, str]]:
        # The list changes in memory first: a concurrent command sees it, and
        # the Store writes whatever is newest.
        result = self.list()
        await self._store.async_save({"rotations": result})
        return result


# -- websocket ----------------------------------------------------------------


async def _run(hass, connection, msg: dict, action) -> None:
    runtime = roles.library_runtime(hass)
    saved = None if runtime is None else runtime.saved_rotations
    if saved is None:
        connection.send_error(msg["id"], ERR_NOT_LOADED, "The library is not loaded")
        return
    try:
        result = await action(saved)
    except SavedRotationError as err:
        connection.send_error(msg["id"], err.code, str(err))
        return
    connection.send_result(msg["id"], result)


@websocket_api.websocket_command({vol.Required("type"): f"{DOMAIN}/saved_rotations/list"})
@websocket_api.async_response
async def websocket_list(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict) -> None:
    """The saved rotations, ``[{name, rule}]`` sorted by name."""

    async def _list(saved: SavedRotations):
        return saved.list()

    await _run(hass, connection, msg, _list)


@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/saved_rotations/save",
        vol.Required("name"): str,
        vol.Required("rule"): str,
        vol.Optional("overwrite", default=False): bool,
    }
)
@websocket_api.async_response
async def websocket_save(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict) -> None:
    """Save a rule under a name; an existing name needs ``overwrite``."""
    await _run(
        hass,
        connection,
        msg,
        lambda saved: saved.async_save(msg["name"], msg["rule"], msg["overwrite"]),
    )


@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/saved_rotations/rename",
        vol.Required("name"): str,
        vol.Required("new_name"): str,
    }
)
@websocket_api.async_response
async def websocket_rename(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict) -> None:
    """Rename a saved rotation."""
    await _run(hass, connection, msg, lambda saved: saved.async_rename(msg["name"], msg["new_name"]))


@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/saved_rotations/delete",
        vol.Required("name"): str,
    }
)
@websocket_api.async_response
async def websocket_delete(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict) -> None:
    """Delete a saved rotation."""
    await _run(hass, connection, msg, lambda saved: saved.async_delete(msg["name"]))


@callback
def async_register_commands(hass: HomeAssistant) -> None:
    for command in (websocket_list, websocket_save, websocket_rename, websocket_delete):
        websocket_api.async_register_command(hass, command)
