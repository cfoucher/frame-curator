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

import asyncio
import json
import logging
import os
import shutil
import uuid
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any

import voluptuous as vol
from homeassistant.components import websocket_api
from homeassistant.core import CoreState, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError, Unauthorized
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from . import roles
from .async_settlement import async_settle
from .const import DOMAIN
from .stored_format import old_format_message

if TYPE_CHECKING:
    from .targets import FrameActionTarget

_LOGGER = logging.getLogger(__name__)

STORAGE_VERSION = 2
NAME_MAX = 40

ERR_NAME_INVALID = "name_invalid"
ERR_NAME_EXISTS = "name_exists"
ERR_NOT_FOUND = "not_found"
ERR_NOT_LOADED = "not_loaded"
ERR_NOT_LINKED = "not_linked"
ERR_WRITE_FAILED = "write_failed"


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


def _v1_id(name: str) -> str:
    """The id a rotation without one gets: the same name always gives the same id."""
    return uuid.uuid5(uuid.NAMESPACE_URL, "frame_curator/saved_rotation/" + _key(name)).hex


class _CheckedStore(Store[dict[str, Any]]):
    """A Store whose ``async_save`` says whether the file was really written.

    HA's ``Store.async_save`` catches a ``WriteError`` or ``SerializationError``
    from its writer and only logs "Error writing config" (2024.7 and 2026.8
    alike), and defers the write while Home Assistant stops. The writer,
    ``_async_write_data`` (its arguments differ between those versions), is
    wrapped to record success, so anything else counts as not written.
    """

    _written = False

    async def _async_migrate_func(
        self, old_major_version: int, old_minor_version: int, old_data: Any
    ) -> Any:
        """Refuse older Store envelopes before Home Assistant can write them."""
        if (old_major_version, old_minor_version) < (self.version, self.minor_version):
            raise HomeAssistantError(
                old_format_message("The saved rotations file", f"{old_major_version}.{old_minor_version}")
            )
        return old_data

    async def _async_write_data(self, *args: Any, **kwargs: Any) -> None:
        await super()._async_write_data(*args, **kwargs)
        self._written = True

    async def async_save_checked(self, data: dict[str, Any]) -> None:
        """Write ``data``; raise SavedRotationError(write_failed) unless it is on disk.

        While Home Assistant stops, the change is refused before the Store
        sees it: ``async_save`` would keep the data for its final-write
        callback, which would write a change already reported as refused.
        """
        if self.hass.is_stopping or self.hass.state is CoreState.stopped:
            raise _write_failed()
        self._written = False
        try:
            await self.async_save(data)
        except Exception as err:  # noqa: BLE001 - any writer failure is a failed write
            _LOGGER.error("Saved rotations: cannot write %s: %s", self.key, err)
            self._drop_pending()
            raise _write_failed() from err
        if not self._written:
            self._drop_pending()
            raise _write_failed()

    def _drop_pending(self) -> None:
        """Never leave an unconfirmed list queued for a later (final) write."""
        self._data = None
        for cleanup in ("_async_cleanup_final_write_listener", "_async_cleanup_delay_listener"):
            method = getattr(self, cleanup, None)
            if callable(method):
                method()


def _write_failed() -> SavedRotationError:
    return SavedRotationError(
        ERR_WRITE_FAILED,
        "The saved rotations could not be written to Home Assistant's storage; nothing was changed",
    )


def _read_items(data: Any) -> tuple[dict[str, dict[str, str]], bool, bool]:
    """The readable entries of stored data, whether anything was dropped, and
    whether an entry was given a new id."""
    if data is None:
        return {}, False, False  # nothing stored yet
    # The one shape this module writes: {"rotations": [...]}. Anything else
    # (another key, a missing key, extra keys, other types) is damage, so the
    # first change backs the file up before replacing it.
    if not isinstance(data, dict) or set(data) != {"rotations"}:
        rotations = data.get("rotations") if isinstance(data, dict) else None
        if not isinstance(rotations, list):
            return {}, True, False
        items, _dropped, repaired = _read_items({"rotations": rotations})
        return items, True, repaired
    rotations = data["rotations"]
    if not isinstance(rotations, list):
        return {}, True, False
    # Ids already stored are what frames link to, so every explicit id in the
    # file is reserved before any is handed out, including those of rows
    # dropped below: no row ever takes an id another row has (and with it
    # that row's frame links).
    reserved = {
        item["id"]
        for item in rotations
        if isinstance(item, dict) and isinstance(item.get("id"), str) and item["id"]
    }
    readable: list[tuple[str, str, str | None]] = []  # (name, rule, explicit id)
    keys: set[str] = set()
    dropped = False
    for item in rotations:
        name = item.get("name") if isinstance(item, dict) else None
        rule = item.get("rule") if isinstance(item, dict) else None
        if not isinstance(name, str) or not isinstance(rule, str):
            dropped = True
            continue
        try:
            name = clean_name(name)
        except SavedRotationError:
            dropped = True
            continue
        if _key(name) in keys:
            dropped = True
            continue
        keys.add(_key(name))
        item_id = item.get("id")
        readable.append((name, rule, item_id if isinstance(item_id, str) and item_id else None))

    # The first readable row with an id keeps it. Any other row (a duplicate
    # id, or no id) is given one, derived from its name so it is the same on
    # every load, and the file counts as repaired: the next change backs it up
    # before it writes the new ids.
    repaired = False
    taken: set[str] = set()
    items: dict[str, dict[str, str]] = {}
    for name, rule, explicit in readable:
        if explicit is not None and explicit not in taken:
            item_id = explicit
        else:
            item_id = _v1_id(name)
            counter = 0
            while item_id in taken or item_id in reserved:
                counter += 1
                item_id = _v1_id(f"{name}#{counter}")
            repaired = True
            _LOGGER.warning(
                "Saved rotations: %r had %s; it now has its own",
                name,
                "no id" if explicit is None else "an id another entry has",
            )
        taken.add(item_id)
        items[_key(name)] = {"id": item_id, "name": name, "rule": rule}
    return items, dropped, repaired


class SavedRotations:
    """This Home Assistant's saved rotations, kept in memory and in a Store.

    Names are unique case-insensitively; the list is returned sorted that
    way. Rules are stored byte-for-byte, without a length limit.

    Changes run one at a time and are acknowledged only once the Store wrote
    them; memory holds the last list that is on disk. A damaged file never
    stops the library: it starts empty (or with what is readable), and the
    file is left as it is until the first change, which copies it to
    ``<key>.corrupt-<timestamp>`` first.
    """

    def __init__(self, hass: HomeAssistant, *, validate_storage=None) -> None:
        self._hass = hass
        self._store = _CheckedStore(
            hass, STORAGE_VERSION, STORAGE_KEY, atomic_writes=validate_storage is not None,
        )
        self._items: dict[str, dict[str, str]] = {}
        self._lock = asyncio.Lock()
        # Held by a save or update from the store write until its frames have
        # followed, so a second change of the same rotation cannot follow first
        # and leave a frame on the older rule.
        self.follow_lock = asyncio.Lock()
        self._admitted_followers: tuple[FrameActionTarget, ...] = ()
        self._damaged = False
        self._raw: Any = None
        self._listeners: list[Callable[[], None]] = []
        self._validate_storage = validate_storage
        self._closed = False

    async def _async_load_enrolled(self):
        def read():
            self._validate_storage()
            try:
                with open(self._store.path, encoding="utf-8") as handle:
                    return json.load(handle)
            except FileNotFoundError:
                return None

        envelope = await self._hass.async_add_executor_job(read)
        if envelope is None:
            return None
        version = envelope["version"]
        if envelope["key"] != STORAGE_KEY or not isinstance(version, int) or version > STORAGE_VERSION:
            raise ValueError("Unsupported saved rotations file")
        minor_version = envelope.get("minor_version", 1)
        if (version, minor_version) < (STORAGE_VERSION, self._store.minor_version):
            raise HomeAssistantError(
                old_format_message(
                    "The saved rotations file",
                    f"{version}.{minor_version}",
                    after_start="save one change to your saved rotations to rewrite the file",
                )
            )
        return envelope["data"]

    async def async_load(self) -> None:
        try:
            # HA Store may rename corrupt files or persist a migration during
            # load. For enrolled startup keep the read strictly read-only.
            data = await (
                self._async_load_enrolled() if self._validate_storage else self._store.async_load()
            )
        except Exception as err:  # noqa: BLE001 - never block the library
            _LOGGER.warning(
                "Saved rotations: cannot read %s (%s); starting with an empty list. "
                "The file is kept until the next change, which backs it up first",
                self._store.key,
                err,
            )
            self._items, self._damaged, self._raw = {}, True, None
            return
        self._items, dropped, repaired = _read_items(data)
        self._damaged = dropped or repaired  # either way, back up before the next write
        self._raw = data
        if dropped:
            _LOGGER.warning(
                "Saved rotations: skipped unreadable or unexpected data in %s; it "
                "will be dropped on the next change to the list, which first backs "
                "the file up as %s.corrupt-<time>",
                self._store.key,
                self._store.key,
            )
        if repaired:
            _LOGGER.warning(
                "Saved rotations: gave entries with a missing or duplicate id new "
                "ids in %s; the entries are kept, and the next change to the list "
                "writes the new ids, after it backs the file up as "
                "%s.corrupt-<time>",
                self._store.key,
                self._store.key,
            )

    def list(self) -> list[dict[str, str]]:
        return _sorted(self._items)

    def get(self, saved_id: str) -> dict[str, str] | None:
        """The saved rotation with this id, or None."""
        for item in self._items.values():
            if item["id"] == saved_id:
                return dict(item)
        return None

    def match(self, rule: str, prefer: str | None) -> str | None:
        """The id of a saved rotation whose rule is exactly ``rule``.

        ``prefer`` (an id) wins when it matches; otherwise the first in sorted
        order; None when no saved rotation has this rule.
        """
        matches = [item["id"] for item in _sorted(self._items) if item["rule"] == rule]
        if prefer is not None and prefer in matches:
            return prefer
        return matches[0] if matches else None

    @callback
    def async_add_listener(self, listener: Callable[[], None]) -> Callable[[], None]:
        """Call ``listener`` after every change that is on disk; returns the remover."""
        self._listeners.append(listener)

        @callback
        def _remove() -> None:
            if listener in self._listeners:
                self._listeners.remove(listener)

        return _remove

    async def async_save(self, name: str, rule: str, overwrite: bool = False) -> list[dict[str, str]]:
        return (await self.async_save_item(name, rule, overwrite))[0]

    async def async_save_item(
        self,
        name: str,
        rule: str,
        overwrite: bool = False,
        before_commit: Callable[[], None] | None = None,
    ) -> tuple[list[dict[str, str]], str, str | None]:
        """Save; returns the list, the item's id and the old rule (None: a new item).

        ``before_commit`` runs under the lock right before the write and may
        raise to refuse the change.
        """
        name = clean_name(name)
        async with self._lock:
            key = _key(name)
            if key in self._items and not overwrite:
                raise SavedRotationError(ERR_NAME_EXISTS, f"A saved rotation is already called {name!r}")
            if before_commit is not None:
                before_commit()
            items = dict(self._items)
            existing = self._items.get(key)
            item_id = existing["id"] if existing else uuid.uuid4().hex
            items[key] = {"id": item_id, "name": name, "rule": rule}
            result = await self._async_commit(items)
            return result, item_id, (existing["rule"] if existing else None)

    async def async_rename(self, name: str, new_name: str) -> list[dict[str, str]]:
        async with self._lock:
            old_key = _key(name.strip())
            if old_key not in self._items:
                raise SavedRotationError(ERR_NOT_FOUND, f"No saved rotation is called {name!r}")
            return await self._async_rename_key(old_key, new_name)

    async def async_rename_id(self, saved_id: str, new_name: str) -> list[dict[str, str]]:
        """Rename the rotation with this id, whatever it is called now."""
        async with self._lock:
            return await self._async_rename_key(self._key_of(saved_id), new_name)

    async def _async_rename_key(self, old_key: str, new_name: str) -> list[dict[str, str]]:
        """Rename a resolved rotation while holding the store lock."""
        new_name = clean_name(new_name)
        new_key = _key(new_name)
        if new_key != old_key and new_key in self._items:
            raise SavedRotationError(
                ERR_NAME_EXISTS, f"A saved rotation is already called {new_name!r}"
            )
        items = dict(self._items)
        item = items.pop(old_key)
        items[new_key] = {**item, "name": new_name}
        return await self._async_commit(items)

    async def async_set_rule(self, saved_id: str, rule: str) -> tuple[list[dict[str, str]], str]:
        """Replace one rotation's rule; returns the list and the old rule."""
        result, old_rule, _rule = await self.async_update_rule(saved_id, lambda: rule)
        return result, old_rule

    async def async_update_rule(
        self, saved_id: str, read_rule: Callable[[], str]
    ) -> tuple[list[dict[str, str]], str, str]:
        """Replace one rotation's rule with ``read_rule()``, read under the lock.

        ``read_rule`` may raise SavedRotationError to refuse the change. Returns
        the list, the old rule and the rule written.
        """
        async with self._lock:
            key = self._key_of(saved_id)
            item = self._items[key]
            rule = read_rule()
            items = dict(self._items)
            items[key] = {**item, "rule": rule}
            return await self._async_commit(items), item["rule"], rule

    def _key_of(self, saved_id: str) -> str:
        key = next((key for key, item in self._items.items() if item["id"] == saved_id), None)
        if key is None:
            raise SavedRotationError(ERR_NOT_FOUND, f"No saved rotation has the id {saved_id!r}")
        return key

    async def async_delete(self, name: str) -> list[dict[str, str]]:
        async with self._lock:
            items = dict(self._items)
            if items.pop(_key(name.strip()), None) is None:
                raise SavedRotationError(ERR_NOT_FOUND, f"No saved rotation is called {name!r}")
            return await self._async_commit(items)

    async def async_delete_id(self, saved_id: str) -> list[dict[str, str]]:
        """Delete the rotation with this id (whatever it is called now)."""
        async with self._lock:
            items = dict(self._items)
            del items[self._key_of(saved_id)]
            return await self._async_commit(items)

    async def _async_commit(self, items: dict[str, dict[str, str]]) -> list[dict[str, str]]:
        """Write ``items``; only a confirmed write replaces the list in memory."""
        if self._closed:
            raise _write_failed()
        if self._validate_storage is not None:
            return await async_settle(asyncio.create_task(self._async_write_items(items)))
        return await self._async_write_items(items)

    async def async_stop(self) -> None:
        """Refuse new commits and drain a committed change and its follow."""
        self._closed = True
        async with self.follow_lock, self._lock:
            pass

    async def _async_write_items(self, items):
        if self._validate_storage is not None:
            try:
                await self._hass.async_add_executor_job(self._validate_storage)
            except HomeAssistantError as err:
                raise _write_failed() from err
        if self._damaged:
            await self._async_backup()
        result = _sorted(items)
        await self._store.async_save_checked({"rotations": result})
        self._items = items
        self._damaged = False
        self._raw = None
        for listener in list(self._listeners):
            try:
                listener()
            except Exception:  # noqa: BLE001 - a listener never undoes a written change
                _LOGGER.exception("Saved rotations: a change listener failed")
        return result

    async def _async_backup(self) -> None:
        """Copy the damaged file (or, if it has gone, what was read) aside."""
        path = self._store.path
        backup = f"{path}.corrupt-{dt_util.utcnow().strftime('%Y%m%dT%H%M%S%f')}"
        raw = self._raw

        def _copy() -> None:
            if self._validate_storage is not None:
                self._validate_storage()
                # An existing name must not be overwritten or followed.
                with open(backup, "xb") as destination:
                    if os.path.exists(path):
                        with open(path, "rb") as source:
                            shutil.copyfileobj(source, destination)
                    else:
                        destination.write(json.dumps({
                            "version": STORAGE_VERSION, "key": STORAGE_KEY, "data": raw,
                        }).encode())
                return
            if os.path.exists(path):
                shutil.copy2(path, backup)
                return
            os.makedirs(os.path.dirname(backup), exist_ok=True)
            with open(backup, "w", encoding="utf-8") as handle:
                json.dump({"version": STORAGE_VERSION, "key": STORAGE_KEY, "data": raw}, handle)

        try:
            await self._hass.async_add_executor_job(_copy)
        except (HomeAssistantError, OSError) as err:
            _LOGGER.error("Saved rotations: cannot back up the damaged %s: %s", self._store.key, err)
            raise _write_failed() from err
        _LOGGER.warning("Saved rotations: backed up the damaged %s to %s", self._store.key, backup)


def _sorted(items: dict[str, dict[str, str]]) -> list[dict[str, str]]:
    return [dict(items[key]) for key in sorted(items)]


# -- websocket ----------------------------------------------------------------


async def _run(hass, connection, msg: dict, action) -> None:
    runtime = roles.library_runtime(hass)
    saved = None if runtime is None else runtime.saved_rotations
    if saved is None or (saved._validate_storage is not None and runtime.retiring):
        connection.send_error(msg["id"], ERR_NOT_LOADED, "The library is not loaded")
        return
    try:
        result = await action(saved)
    except SavedRotationError as err:
        connection.send_error(msg["id"], err.code, str(err))
        return
    connection.send_result(msg["id"], result)


async def _to_completion(
    hass: HomeAssistant,
    saved: SavedRotations,
    operation: Callable[[SavedRotations], Awaitable[dict]],
) -> dict:
    """Run a save or update under ``follow_lock``, to the end even if the caller goes.

    Once the lock is held the store write, the origin's link and the follow
    run as one task of their own: a dashboard that disconnects (its handler
    is cancelled) cannot stop the follow halfway, which a retry could not
    repair (the store would already hold the new rule). The lock is released
    when that task ends, so a second change of the same rotation never
    follows first.
    """
    await saved.follow_lock.acquire()

    async def run() -> dict:
        try:
            if saved._validate_storage is not None:
                from .targets import loaded_frame_targets

                saved._admitted_followers = tuple(
                    target for target in loaded_frame_targets(hass)
                    if target.runtime.frame is not None
                    and target.runtime.frame.library.saved_rotations is saved
                )
            return await operation(saved)
        finally:
            saved._admitted_followers = ()
            saved.follow_lock.release()

    try:
        name = f"{DOMAIN} saved rotation change"
        task = (
            asyncio.create_task(run(), name=name) if saved._validate_storage is not None
            else hass.async_create_background_task(run(), name)
        )
    except BaseException:
        saved.follow_lock.release()
        raise
    try:
        # Not asyncio.shield: once its caller is cancelled, it logs whatever
        # the task raises, a refused change included.
        await asyncio.wait((task,))
    except asyncio.CancelledError:
        task.add_done_callback(_log_unexpected)
        raise
    return task.result()


def _log_unexpected(task: asyncio.Task) -> None:
    """Log what went wrong in a change whose caller is gone.

    A caller that is still there gets the exception, and its websocket
    handler logs it.

    A refused change (SavedRotationError, Unauthorized) is the caller's reply,
    not an error.
    """
    if task.cancelled():
        return
    err = task.exception()
    if err is not None and not isinstance(err, (SavedRotationError, Unauthorized)):
        _LOGGER.error("Saved rotations: a change failed: %s", err, exc_info=err)


def _origin(hass: HomeAssistant, user, entry_id: str | None):
    """The loaded frame a save or update came from (None if none); Unauthorized
    unless ``user`` may control it."""
    from .saved_links import may_control
    from .targets import loaded_frame_target

    target = loaded_frame_target(hass, entry_id) if entry_id is not None else None
    if target is not None and not may_control(hass, user, target.entry):
        raise Unauthorized()
    return target


@websocket_api.websocket_command({vol.Required("type"): f"{DOMAIN}/saved_rotations/list"})
@websocket_api.async_response
async def websocket_list(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict) -> None:
    """The saved rotations, ``[{id, name, rule}]`` sorted by name."""

    async def _list(saved: SavedRotations):
        return saved.list()

    await _run(hass, connection, msg, _list)


@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/saved_rotations/save",
        vol.Required("name"): str,
        vol.Required("rule"): str,
        vol.Optional("overwrite", default=False): bool,
        vol.Optional("entry_id"): str,
        vol.Optional("follow_origin"): bool,
    }
)
@websocket_api.async_response
async def websocket_save(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict) -> None:
    """Save a rule under a name; an existing name needs ``overwrite``.

    With ``entry_id`` (the frame it was saved from) that frame is linked to the
    result when its applied rule is exactly the saved rule. Overwriting a rule
    with a different one makes the unchanged frames on it follow. The editor
    can set ``follow_origin`` false to leave its own applied rule intact;
    otherwise that frame follows too if it went back to the old rule during the
    write. Replies ``{rotations, id, followed, failed}``.
    """
    from .saved_links import async_follow, async_settle_origin, may_control

    user = connection.user
    entry_id = msg.get("entry_id")
    follow_origin = msg.get("follow_origin", True)
    if not follow_origin and not entry_id:
        connection.send_error(msg["id"], websocket_api.ERR_INVALID_FORMAT, "follow_origin requires a frame entry_id")
        return
    # What the frame was when Save was pressed (refused early if the user may
    # not control it). Only a frame playing the saved rule then is linked (and
    # so is the origin of an overwrite), and only if its rule and link are
    # still these when its writer gets there. A frame that saved a builder
    # draft is left to the follow below like any other frame.
    pressed = _origin(hass, user, entry_id)
    origin = prior_link = None
    if pressed is not None and pressed.runtime.frame.rule() == msg["rule"]:
        origin = entry_id
        prior_link = pressed.runtime.frame.stored_link()

    async def _save(saved: SavedRotations) -> dict:
        def check_origin() -> None:
            # Under the store's lock, right before the write: the user's
            # permission on the live frame now (its entry may have reloaded
            # while this change waited). Both are looked up again after it.
            _origin(hass, user, entry_id)

        rotations, saved_id, old_rule = await saved.async_save_item(
            msg["name"], msg["rule"], msg["overwrite"], check_origin
        )
        followed: list[str] = []
        failed: list[dict] = []
        if origin is not None:
            origin_followed, problem = await async_settle_origin(
                hass, user, pressed.entry, saved_id, old_rule=old_rule, new_rule=msg["rule"],
                expect_link=prior_link, may_follow=follow_origin,
            )
            if origin_followed:
                followed.append(pressed.entry.title)
            if problem:
                failed.append(problem)
        if old_rule is not None and old_rule != msg["rule"]:
            skip = origin if follow_origin else entry_id
            others, more = await async_follow(
                hass, saved_id, old_rule, msg["rule"], skip, lambda t: may_control(hass, user, t.entry),
                admitted=saved._admitted_followers,
            )
            followed += others
            failed += more
        return {"rotations": rotations, "id": saved_id, "followed": followed, "failed": failed}

    await _run(hass, connection, msg, lambda saved: _to_completion(hass, saved, _save))


@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/saved_rotations/update",
        # Not "id": that key is the websocket message's own request id.
        vol.Required("saved_id"): str,
        vol.Required("entry_id"): str,
    }
)
@websocket_api.async_response
async def websocket_update(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict) -> None:
    """Make a saved rotation's rule the one this frame is playing.

    The frame must still be linked to it (``not_linked`` otherwise: an
    automation may have moved it to another rule since the button was shown).
    Every other loaded frame on it, unchanged, follows, and so does this one if
    it went back to the old rule during the write. Replies
    ``{rotations, id, followed, failed}``.
    """
    from .saved_links import async_follow, async_settle_origin, may_control

    user = connection.user
    saved_id = msg["saved_id"]
    entry_id = msg["entry_id"]
    _origin(hass, user, entry_id)  # refuse early; checked again once queued

    async def _update(saved: SavedRotations) -> dict:
        entry = None

        def read_rule() -> str:
            # Under the store's lock, right before the write: the live frame
            # (its entry may have reloaded while this change waited), its
            # permission, and its link. All are looked up again after it.
            nonlocal entry
            target = _origin(hass, user, entry_id)
            if target is None:
                raise SavedRotationError(ERR_NOT_LOADED, "That frame is not loaded")
            entry = target.entry
            frame = target.runtime.frame
            link = frame.saved_link()
            if link is None or link["id"] != saved_id:
                raise SavedRotationError(
                    ERR_NOT_LINKED,
                    "This frame is no longer on that saved rotation, so nothing was updated",
                )
            return frame.rule()

        rotations, old_rule, rule = await saved.async_update_rule(saved_id, read_rule)
        followed: list[str] = []
        failed: list[dict] = []
        origin_followed, problem = await async_settle_origin(
            hass, user, entry, saved_id, old_rule=old_rule, new_rule=rule,
            expect_link=saved_id, may_follow=True,
        )
        if origin_followed:
            followed.append(entry.title)
        if problem:
            failed.append(problem)
        if old_rule != rule:
            others, more = await async_follow(
                hass, saved_id, old_rule, rule, entry_id, lambda t: may_control(hass, user, t.entry),
                admitted=saved._admitted_followers,
            )
            followed += others
            failed += more
        return {"rotations": rotations, "id": saved_id, "followed": followed, "failed": failed}

    await _run(hass, connection, msg, lambda saved: _to_completion(hass, saved, _update))


@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/saved_rotations/rename",
        vol.Exclusive("saved_id", "rotation"): str,
        vol.Exclusive("name", "rotation"): str,
        vol.Required("new_name"): str,
    }
)
@websocket_api.async_response
async def websocket_rename(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict) -> None:
    """Rename a saved rotation by ``saved_id`` or by ``name``."""
    if "saved_id" in msg:
        await _run(hass, connection, msg, lambda saved: saved.async_rename_id(msg["saved_id"], msg["new_name"]))
    elif "name" in msg:
        await _run(hass, connection, msg, lambda saved: saved.async_rename(msg["name"], msg["new_name"]))
    else:
        connection.send_error(
            msg["id"], websocket_api.ERR_INVALID_FORMAT, "Give the saved rotation's saved_id or name"
        )


@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/saved_rotations/delete",
        # Exactly one: the card sends the id (a name may have moved on to
        # another rotation since the confirmation was shown).
        vol.Exclusive("saved_id", "rotation"): str,
        vol.Exclusive("name", "rotation"): str,
    }
)
@websocket_api.async_response
async def websocket_delete(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict) -> None:
    """Delete a saved rotation, by ``saved_id`` or by ``name``."""
    if "saved_id" in msg:
        await _run(hass, connection, msg, lambda saved: saved.async_delete_id(msg["saved_id"]))
    elif "name" in msg:
        await _run(hass, connection, msg, lambda saved: saved.async_delete(msg["name"]))
    else:
        connection.send_error(
            msg["id"], websocket_api.ERR_INVALID_FORMAT, "Give the saved rotation's saved_id or name"
        )


@callback
def async_register_commands(hass: HomeAssistant) -> None:
    for command in (
        websocket_list,
        websocket_save,
        websocket_update,
        websocket_rename,
        websocket_delete,
    ):
        websocket_api.async_register_command(hass, command)
