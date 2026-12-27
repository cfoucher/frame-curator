"""3.4.0: saved rotations, one store per Home Assistant, shared by its frames.

The library entry (primary or client) is set up for real; the card talks to
it over the ``frame_curator/saved_rotations/*`` websocket commands.
"""

from __future__ import annotations

import asyncio
import re
import uuid
from contextlib import contextmanager
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from homeassistant.config_entries import ConfigEntryState
from homeassistant.setup import async_setup_component

from custom_components.frame_curator import saved_rotations
from custom_components.frame_curator.const import (
    CONF_CLIENT_KEYS,
    CONF_INTERNAL_KEY,
    CONF_KIND,
    CONF_ROLE,
    CONF_SOURCE_KEY,
    CONF_SOURCE_URL,
    DOMAIN,
    KIND_FRAME,
    KIND_LIBRARY,
    ROLE_CLIENT,
    ROLE_PRIMARY,
)
from custom_components.frame_curator.roles import library_runtime
from custom_components.frame_curator.share_auth import keys_to_options, new_key
from tests.ha_fixtures import set_entity_policy
from tests.ha_helpers import MockConfigEntry

pytestmark = pytest.mark.no_library

PKG = "custom_components.frame_curator"
SHARE = "/api/frame_curator/share/library"
LOOPBACK = "http://127.0.0.1:8123"
SOURCE = "https://primary.example"
STORE_KEY = f"{DOMAIN}.saved_rotations"
LONG_RULE = "sea, " + ", ".join(f"-#{index:08x}" for index in range(40))


@pytest.fixture
def cache_root(tmp_path):
    root = tmp_path / "frameart_cache"
    root.mkdir()
    with patch(f"{PKG}.library_runtime.CACHE_DIR", root):
        yield root


@pytest.fixture
async def http(hass, tmp_path, cache_root, aioclient_mock):
    assert await async_setup_component(hass, "http", {})
    hass.config.api = None
    config_dir = tmp_path / "config"
    config_dir.mkdir()
    hass.config.config_dir = str(config_dir)
    aioclient_mock.get(LOOPBACK + SHARE, status=304)
    aioclient_mock.get(SOURCE + SHARE, status=304)
    return hass


def _primary_entry(tmp_path) -> MockConfigEntry:
    secret, internal = new_key("This Home Assistant", internal=True)
    return MockConfigEntry(
        domain=DOMAIN,
        version=4,
        unique_id="library",
        data={CONF_KIND: KIND_LIBRARY, CONF_ROLE: ROLE_PRIMARY, CONF_INTERNAL_KEY: secret},
        options={
            "library_dir": str(tmp_path / "FrameArt" / "library"),
            "inbox_dir": str(tmp_path / "FrameArt" / "inbox"),
            CONF_CLIENT_KEYS: keys_to_options([internal]),
        },
    )


def _client_entry() -> MockConfigEntry:
    return MockConfigEntry(
        domain=DOMAIN,
        version=4,
        unique_id="library",
        data={CONF_KIND: KIND_LIBRARY, CONF_ROLE: ROLE_CLIENT},
        options={CONF_SOURCE_URL: SOURCE, CONF_SOURCE_KEY: "CLIENT-SECRET"},
    )


async def _setup(hass, entry: MockConfigEntry) -> MockConfigEntry:
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED
    return entry


async def _unload(hass, *entries: MockConfigEntry) -> None:
    for entry in entries:
        if entry.state is ConfigEntryState.LOADED:
            assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


@pytest.fixture
async def primary(http, hass, tmp_path):
    entry = await _setup(hass, _primary_entry(tmp_path))
    yield entry
    await _unload(hass, entry)


@pytest.fixture
async def client(http, hass):
    entry = await _setup(hass, _client_entry())
    yield entry
    await _unload(hass, entry)


def _noid(items):
    """The items without their ids (ids are random; most tests compare names and rules)."""
    return [{key: value for key, value in item.items() if key != "id"} for item in items]


def _stored(hass_storage) -> list[dict]:
    return _noid(hass_storage[STORE_KEY]["data"]["rotations"])


class _Ws:
    """A websocket client with numbered commands."""

    def __init__(self, ws) -> None:
        self._ws = ws
        self._id = 0

    async def call(self, command: str, **payload) -> dict:
        self._id += 1
        await self._ws.send_json({"id": self._id, "type": f"{DOMAIN}/saved_rotations/{command}", **payload})
        reply = await self._ws.receive_json()
        assert reply["id"] == self._id
        return reply

    async def full(self, command: str, **payload):
        """The reply's result exactly as sent (``save``/``update`` reply with an object)."""
        reply = await self.call(command, **payload)
        assert reply["success"], reply
        return reply["result"]

    async def raw(self, command: str, **payload):
        """The list in the reply, ids included (the object replies' ``rotations``)."""
        result = await self.full(command, **payload)
        return result["rotations"] if command in ("save", "update") else result

    async def ok(self, command: str, **payload):
        """The reply's result with the ids stripped; use ``raw`` to see them."""
        return _noid(await self.raw(command, **payload))

    async def error(self, command: str, **payload) -> str:
        reply = await self.call(command, **payload)
        assert not reply["success"], reply
        return reply["error"]["code"]


@pytest.fixture
async def ws(hass, hass_ws_client):
    return _Ws(await hass_ws_client(hass))


async def test_primary_round_trip_through_the_store_across_a_reload(hass, primary, ws, hass_storage):
    assert await ws.ok("list") == []
    await ws.ok("save", name="sea", rule="sea")
    result = await ws.ok("save", name="Beach and hills", rule=LONG_RULE)
    # Sorted case-insensitively.
    assert result == [{"name": "Beach and hills", "rule": LONG_RULE}, {"name": "sea", "rule": "sea"}]

    assert hass_storage[STORE_KEY]["version"] == 2

    assert await hass.config_entries.async_reload(primary.entry_id)
    await hass.async_block_till_done()
    assert primary.state is ConfigEntryState.LOADED
    # The reloaded runtime loaded the list from the store, the long rule byte-for-byte.
    assert library_runtime(hass) is primary.runtime_data
    assert await ws.ok("list") == result


async def test_client_library_works_without_the_primary(hass, client, ws, hass_storage):
    runtime = client.runtime_data
    assert runtime.role == ROLE_CLIENT
    assert runtime.primary is None

    await ws.ok("save", name="Parents", rule="family")
    await ws.ok("save", name="garden", rule="flowers, +#0123abcd")
    assert await ws.ok("rename", name="Parents", new_name="Family") == [
        {"name": "Family", "rule": "family"},
        {"name": "garden", "rule": "flowers, +#0123abcd"},
    ]
    assert await ws.ok("delete", name="garden") == [{"name": "Family", "rule": "family"}]
    assert await ws.ok("list") == [{"name": "Family", "rule": "family"}]
    assert _stored(hass_storage) == [{"name": "Family", "rule": "family"}]


async def test_name_rules(hass, client, ws):
    for bad in ("", "   ", "x" * 41, " " + "y" * 41 + " "):
        assert await ws.error("save", name=bad, rule="sea") == "name_invalid"
    # Trimmed, then 1-40 characters.
    assert await ws.ok("save", name="  " + "z" * 40 + "  ", rule="sea") == [{"name": "z" * 40, "rule": "sea"}]
    assert await ws.ok("save", name=" Sea ", rule="sea") == [
        {"name": "Sea", "rule": "sea"},
        {"name": "z" * 40, "rule": "sea"},
    ]

    # Unique case-insensitively; overwriting needs overwrite: true.
    assert await ws.error("save", name="SEA", rule="hill") == "name_exists"
    assert await ws.error("save", name="sea", rule="hill", overwrite=False) == "name_exists"
    assert await ws.ok("list") == [{"name": "Sea", "rule": "sea"}, {"name": "z" * 40, "rule": "sea"}]
    assert await ws.ok("save", name="SEA", rule="hill", overwrite=True) == [
        {"name": "SEA", "rule": "hill"},
        {"name": "z" * 40, "rule": "sea"},
    ]

    # Rename: the new name follows the same rules; a case-only rename is fine.
    assert await ws.error("rename", name="SEA", new_name=" ") == "name_invalid"
    assert await ws.error("rename", name="SEA", new_name="Z" * 40) == "name_exists"
    assert await ws.error("rename", name="nothing", new_name="other") == "not_found"
    assert await ws.ok("rename", name="sea", new_name="Sea") == [
        {"name": "Sea", "rule": "hill"},
        {"name": "z" * 40, "rule": "sea"},
    ]

    # Delete matches case-insensitively; an unknown name is not_found.
    assert await ws.error("delete", name="nothing") == "not_found"
    assert await ws.ok("delete", name="SEA") == [{"name": "z" * 40, "rule": "sea"}]

    # Wrong types are refused by the schema.
    assert await ws.error("save", name=5, rule="sea") == "invalid_format"
    assert await ws.error("save", name="ok", rule=None) == "invalid_format"


async def test_unloaded_library(hass, client, ws):
    await _unload(hass, client)
    assert library_runtime(hass) is None
    # Distinct from not_found, so the card can say "library not ready".
    assert await ws.error("list") == "not_loaded"
    assert await ws.error("save", name="x", rule="y") == "not_loaded"
    assert await ws.error("rename", name="x", new_name="y") == "not_loaded"
    assert await ws.error("delete", name="x") == "not_loaded"


def _tv(host: str) -> MagicMock:
    tv = MagicMock(name=f"tv {host}")
    tv.host = host
    tv.token = "SAVED"
    tv.tv_ready = False  # asleep: no TV reads during setup
    tv.async_initialize_database = AsyncMock()
    tv.async_connect_and_pair = AsyncMock()
    tv.async_disconnect = AsyncMock()
    tv.async_get_state = AsyncMock(return_value={"status": "off"})
    tv.async_get_artmode_status = AsyncMock(return_value="off")
    tv.async_get_library_data = AsyncMock(return_value={"items": []})
    return tv


async def test_two_frames_on_one_box_see_one_list(hass, client, ws, hass_ws_client):
    frames = []
    for host, title in (("living.local", "Living"), ("hall.local", "Hall")):
        entry = MockConfigEntry(
            domain=DOMAIN,
            version=4,
            title=title,
            data={CONF_KIND: KIND_FRAME, "host": host, "token": "SAVED"},
            options={},
        )
        with patch(f"{PKG}.api.SamsungFrameClient", return_value=_tv(host)):
            frames.append(await _setup(hass, entry))
        entry.runtime_data.frame.request_fill = MagicMock()

    try:
        # Both frames use the one library runtime, which holds the one list.
        for entry in frames:
            assert entry.runtime_data.frame.library is client.runtime_data

        await ws.ok("save", name="Shared", rule="sea")
        # A second card (another frame's dashboard) sees the same list.
        other = _Ws(await hass_ws_client(hass))
        assert await other.ok("list") == [{"name": "Shared", "rule": "sea"}]
        await other.ok("save", name="Second", rule="hill")
        assert await ws.ok("list") == [{"name": "Second", "rule": "hill"}, {"name": "Shared", "rule": "sea"}]
    finally:
        await _unload(hass, *frames)


async def test_corrupt_store_skips_unreadable_entries(hass, http, hass_storage, hass_ws_client, caplog):
    entry = _client_entry()
    hass_storage[STORE_KEY] = {
        "version": 1,
        "key": STORE_KEY,
        "data": {"rotations": [{"name": "ok", "rule": "sea"}, {"name": 3}, "junk", {"name": "", "rule": "x"}]},
    }
    await _setup(hass, entry)
    try:
        ws = _Ws(await hass_ws_client(hass))
        assert await ws.ok("list") == [{"name": "ok", "rule": "sea"}]
        assert "skipped unreadable or unexpected data" in caplog.text
        assert "dropped on the next change" in caplog.text
        assert "new ids" not in caplog.text, "no id was repaired"
    finally:
        await _unload(hass, entry)


@pytest.mark.parametrize(
    "rotations",
    [
        pytest.param([{"id": "a" * 32, "name": "Has", "rule": "x"}, {"name": "Other", "rule": "y"}], id="no-id"),
        pytest.param(
            [{"id": "a" * 32, "name": "Has", "rule": "x"}, {"id": "a" * 32, "name": "Other", "rule": "y"}],
            id="duplicate-id",
        ),
    ],
)
async def test_a_repaired_id_is_not_reported_as_a_dropped_entry(hass, http, hass_storage, caplog, rotations):
    hass_storage[STORE_KEY] = {"version": 2, "key": STORE_KEY, "data": {"rotations": rotations}}
    entry = await _setup(hass, _client_entry())
    try:
        saved = entry.runtime_data.saved_rotations
        assert _noid(saved.list()) == [{"name": "Has", "rule": "x"}, {"name": "Other", "rule": "y"}]
        assert "new ids" in caplog.text
        assert "dropped" not in caplog.text
        assert "skipped" not in caplog.text
        # The next change keeps the entry, as the warning says.
        await saved.async_save("Third", "z")
        assert [item["name"] for item in _stored(hass_storage)] == ["Has", "Other", "Third"]
    finally:
        await _unload(hass, entry)


async def test_an_unexpected_key_is_not_reported_as_a_dropped_entry(hass, http, hass_storage, caplog):
    rows = [{"id": "a" * 32, "name": "Has", "rule": "x"}]
    hass_storage[STORE_KEY] = {"version": 2, "key": STORE_KEY, "data": {"rotations": rows, "unexpected": 1}}
    entry = await _setup(hass, _client_entry())
    try:
        assert entry.runtime_data.saved_rotations.list() == rows
        assert "dropped on the next change" in caplog.text
        assert "entries" not in caplog.text, "every entry is kept"
        assert "new ids" not in caplog.text
    finally:
        await _unload(hass, entry)


@pytest.mark.parametrize("extra", [{}, {"unexpected": 1}], ids=["bad-row", "bad-row-and-key"])
async def test_dropped_entries_and_repaired_ids_are_both_reported(hass, http, hass_storage, caplog, extra):
    hass_storage[STORE_KEY] = {
        "version": 2,
        "key": STORE_KEY,
        "data": {"rotations": [{"name": "Idless", "rule": "x"}, "junk"], **extra},
    }
    entry = await _setup(hass, _client_entry())
    try:
        assert _noid(entry.runtime_data.saved_rotations.list()) == [{"name": "Idless", "rule": "x"}]
        assert "dropped on the next change" in caplog.text
        assert "new ids" in caplog.text
    finally:
        await _unload(hass, entry)


@pytest.mark.parametrize(
    ("first", "second"),
    [(ROLE_PRIMARY, ROLE_PRIMARY), (ROLE_CLIENT, ROLE_CLIENT), (ROLE_PRIMARY, ROLE_CLIENT)],
)
async def test_the_list_survives_removing_and_re_adding_the_library(
    hass, http, tmp_path, hass_storage, hass_ws_client, first, second
):
    """Removing an entry deletes no user data: one store per Home Assistant."""

    def _entry(role: str) -> MockConfigEntry:
        return _primary_entry(tmp_path) if role == ROLE_PRIMARY else _client_entry()

    old = await _setup(hass, _entry(first))
    ws = _Ws(await hass_ws_client(hass))
    saved = await ws.raw("save", name="Keep me", rule=LONG_RULE)
    assert await hass.config_entries.async_remove(old.entry_id)
    await hass.async_block_till_done()
    assert library_runtime(hass) is None
    assert hass_storage[STORE_KEY]["data"] == {"rotations": saved}

    new = await _setup(hass, _entry(second))
    try:
        assert new.entry_id != old.entry_id
        assert new.runtime_data.role == second
        assert await ws.raw("list") == saved
        assert await ws.ok("save", name="After", rule="hill") == [
            {"name": "After", "rule": "hill"},
            {"name": "Keep me", "rule": LONG_RULE},
        ]
    finally:
        await _unload(hass, new)


# -- Astra review: failed writes, concurrent changes, damaged files -----------


def _failing_writer(fail):
    """Replace HA's Store writer; ``fail()`` decides per call. HA's own
    _async_handle_write_data catches the WriteError and only logs it."""
    from homeassistant.helpers.storage import Store
    from homeassistant.util.file import WriteError

    real = Store._async_write_data

    async def _write(self, *args, **kwargs):
        if fail():
            raise WriteError("disk full")
        return await real(self, *args, **kwargs)

    return patch.object(Store, "_async_write_data", _write)


async def test_a_failed_write_is_an_error_and_keeps_the_saved_list(hass, client, ws, hass_storage, caplog):
    before = await ws.raw("save", name="Kept", rule="sea")
    with _failing_writer(lambda: True):
        assert await ws.error("save", name="New", rule="hill") == "write_failed"
        assert await ws.error("save", name="Kept", rule="hill", overwrite=True) == "write_failed"
        assert await ws.error("rename", name="Kept", new_name="Other") == "write_failed"
        assert await ws.error("delete", name="Kept") == "write_failed"
        # HA swallowed it: the proof is its own log line.
        assert "Error writing config" in caplog.text
        assert await ws.raw("list") == before
    assert hass_storage[STORE_KEY]["data"] == {"rotations": before}
    # The next write that works carries only confirmed changes.
    assert await ws.ok("save", name="New", rule="hill") == [
        {"name": "Kept", "rule": "sea"},
        {"name": "New", "rule": "hill"},
    ]
    assert hass_storage[STORE_KEY]["data"]["rotations"] == await ws.raw("list")


async def test_an_exception_from_the_writer_is_write_failed_too(hass, client, ws, hass_storage):
    from homeassistant.helpers.storage import Store

    with patch.object(Store, "_async_write_data", side_effect=OSError("read-only file system")):
        assert await ws.error("save", name="New", rule="hill") == "write_failed"
    assert await ws.ok("list") == []


async def test_changes_run_one_at_a_time_and_a_failed_one_leaves_no_trace(hass, client, hass_storage):
    import asyncio

    saved = client.runtime_data.saved_rotations
    lock = _signal_lock(saved, "_lock")
    writing = asyncio.Event()
    gate = asyncio.Event()
    calls: list[int] = []
    from homeassistant.helpers.storage import Store
    from homeassistant.util.file import WriteError

    real = Store._async_write_data

    async def _write(self, *args, **kwargs):
        calls.append(len(calls))
        if len(calls) == 1:
            writing.set()
            await gate.wait()
            raise WriteError("disk full")
        return await real(self, *args, **kwargs)

    with patch.object(Store, "_async_write_data", _write):
        first = asyncio.ensure_future(saved.async_save("A", "sea"))
        await asyncio.wait_for(writing.wait(), 5)
        second = asyncio.ensure_future(saved.async_save("B", "hill"))
        await asyncio.wait_for(lock.waiting.wait(), 5)
        assert len(calls) == 1, "the second change waits for the first write"
        gate.set()
        with pytest.raises(saved_rotations.SavedRotationError) as err:
            await first
        assert err.value.code == "write_failed"
        assert _noid(await second) == [{"name": "B", "rule": "hill"}]
    assert _noid(saved.list()) == [{"name": "B", "rule": "hill"}]
    assert _stored(hass_storage) == [{"name": "B", "rule": "hill"}]


@pytest.mark.parametrize("op", ["save", "rename", "delete"])
async def test_a_change_refused_while_home_assistant_stops_is_never_written(hass, client, hass_storage, op):
    """Astra round 2: HA's Store defers a save made while stopping to its
    final-write callback. A refused change must not reach the writer then."""
    from homeassistant.const import EVENT_HOMEASSISTANT_FINAL_WRITE
    from homeassistant.core import CoreState
    from homeassistant.helpers.storage import Store

    saved = client.runtime_data.saved_rotations
    await saved.async_save("Kept", "sea")
    written: list = []
    real = Store._async_write_data

    async def _record(self, *args, **kwargs):
        if self.key == STORE_KEY:
            written.append(args[-1]["data"])
        return await real(self, *args, **kwargs)

    with patch.object(Store, "_async_write_data", _record):
        hass.set_state(CoreState.stopping)
        try:
            change = {
                "save": lambda: saved.async_save("New", "hill"),
                "rename": lambda: saved.async_rename("Kept", "Other"),
                "delete": lambda: saved.async_delete("Kept"),
            }[op]
            with pytest.raises(saved_rotations.SavedRotationError) as err:
                await change()
            assert err.value.code == "write_failed"
            hass.set_state(CoreState.final_write)
            hass.bus.async_fire(EVENT_HOMEASSISTANT_FINAL_WRITE)
            await hass.async_block_till_done()
        finally:
            hass.set_state(CoreState.running)
    assert written == [], "nothing was handed to the writer"
    assert _noid(saved.list()) == [{"name": "Kept", "rule": "sea"}]
    assert _stored(hass_storage) == [{"name": "Kept", "rule": "sea"}]


DAMAGED = [
    pytest.param({"rotations": 2}, id="rotations-int"),
    pytest.param({"rotations": "sea"}, id="rotations-str"),
    pytest.param({"rotations": {"name": "x", "rule": "y"}}, id="rotations-dict"),
    pytest.param({"rotations": None}, id="rotations-null"),
    pytest.param([{"name": "x", "rule": "y"}], id="data-list"),
    pytest.param("junk", id="data-str"),
    pytest.param(7, id="data-int"),
    pytest.param({"saved_rotations": [{"name": "x", "rule": "y"}]}, id="wrong-key"),
    pytest.param({}, id="empty-dict"),
    pytest.param({"rotations": [], "extra": 1}, id="unexpected-key"),
]


@pytest.mark.parametrize(
    "data",
    [
        pytest.param({"saved_rotations": [{"name": "x", "rule": "y"}]}, id="wrong-key"),
        pytest.param({}, id="empty-dict"),
        pytest.param({"rotations": [], "extra": 1}, id="unexpected-key"),
        pytest.param({"rotations": 2}, id="rotations-int"),
    ],
)
async def test_every_damaged_shape_is_backed_up_before_the_first_save(
    hass, http, hass_storage, hass_ws_client, data
):
    import json
    from pathlib import Path

    hass_storage[STORE_KEY] = {"version": 1, "key": STORE_KEY, "data": data}
    entry = await _setup(hass, _client_entry())
    try:
        ws = _Ws(await hass_ws_client(hass))
        await ws.ok("save", name="Fresh", rule="sea")
        backups = list(Path(hass.config.path(".storage")).glob(f"{STORE_KEY}.corrupt-*"))
        assert len(backups) == 1
        assert json.loads(backups[0].read_text("utf-8"))["data"] == data
    finally:
        await _unload(hass, entry)


@pytest.mark.parametrize("data", DAMAGED)
async def test_damaged_data_never_blocks_the_library(hass, http, hass_storage, hass_ws_client, caplog, data):
    hass_storage[STORE_KEY] = {"version": 1, "key": STORE_KEY, "data": data}
    entry = await _setup(hass, _client_entry())  # LOADED, asserted
    try:
        ws = _Ws(await hass_ws_client(hass))
        assert await ws.ok("list") == []
        assert "Saved rotations" in caplog.text
        # Not overwritten while nobody saves.
        await hass.async_block_till_done()
        assert hass_storage[STORE_KEY]["data"] == data
    finally:
        await _unload(hass, entry)


async def test_the_first_save_backs_a_damaged_file_up_first(hass, http, hass_storage, hass_ws_client):
    import json
    from pathlib import Path

    damaged = {"rotations": 2, "note": "keep me"}
    hass_storage[STORE_KEY] = {"version": 1, "key": STORE_KEY, "data": damaged}
    entry = await _setup(hass, _client_entry())
    try:
        ws = _Ws(await hass_ws_client(hass))
        assert await ws.ok("save", name="Fresh", rule="sea") == [{"name": "Fresh", "rule": "sea"}]
        storage_dir = Path(hass.config.path(".storage"))
        backups = sorted(storage_dir.glob(f"{STORE_KEY}.corrupt-*"))
        assert len(backups) == 1, list(storage_dir.iterdir())
        assert json.loads(backups[0].read_text("utf-8"))["data"] == damaged
        assert _stored(hass_storage) == [{"name": "Fresh", "rule": "sea"}]
        # Only the first save backs up.
        await ws.ok("save", name="Second", rule="hill")
        assert len(sorted(storage_dir.glob(f"{STORE_KEY}.corrupt-*"))) == 1
    finally:
        await _unload(hass, entry)


async def test_first_save_backs_up_loaded_data_if_the_damaged_file_disappears(
    hass, http, hass_storage, hass_ws_client
):
    import json
    from pathlib import Path

    damaged = {"rotations": 2, "note": "keep me"}
    hass_storage[STORE_KEY] = {"version": 1, "key": STORE_KEY, "data": damaged}
    entry = await _setup(hass, _client_entry())
    try:
        store = Path(hass.config.path(".storage", STORE_KEY))
        store.unlink()
        ws = _Ws(await hass_ws_client(hass))

        assert await ws.ok("save", name="Fresh", rule="sea") == [{"name": "Fresh", "rule": "sea"}]

        (backup,) = store.parent.glob(f"{STORE_KEY}.corrupt-*")
        assert json.loads(backup.read_text("utf-8"))["data"] == damaged
        assert _stored(hass_storage) == [{"name": "Fresh", "rule": "sea"}]
    finally:
        await _unload(hass, entry)


async def test_partly_unreadable_entries_are_backed_up_before_they_are_dropped(
    hass, http, hass_storage, hass_ws_client
):
    from pathlib import Path

    hass_storage[STORE_KEY] = {
        "version": 1,
        "key": STORE_KEY,
        "data": {"rotations": [{"name": "ok", "rule": "sea"}, {"name": 3}]},
    }
    entry = await _setup(hass, _client_entry())
    try:
        ws = _Ws(await hass_ws_client(hass))
        await ws.ok("save", name="New", rule="hill")
        assert len(list(Path(hass.config.path(".storage")).glob(f"{STORE_KEY}.corrupt-*"))) == 1
    finally:
        await _unload(hass, entry)


async def test_a_load_error_never_blocks_the_library(hass, http, hass_storage, hass_ws_client, caplog):
    from homeassistant.exceptions import HomeAssistantError
    from homeassistant.helpers.storage import Store

    real = Store.async_load

    async def _load(self):
        if self.key == STORE_KEY:
            raise HomeAssistantError("unreadable")
        return await real(self)

    with patch.object(Store, "async_load", _load):
        entry = await _setup(hass, _client_entry())
    try:
        ws = _Ws(await hass_ws_client(hass))
        assert await ws.ok("list") == []
        assert "Saved rotations" in caplog.text
    finally:
        await _unload(hass, entry)


def test_store_key_has_no_entry_id():
    assert saved_rotations.STORAGE_KEY == f"{DOMAIN}.saved_rotations"


# -- 3.5.0: permanent ids -------------------------------------------------------


def _v1_id(name: str) -> str:
    return uuid.uuid5(uuid.NAMESPACE_URL, "frame_curator/saved_rotation/" + name.casefold()).hex


async def test_items_have_ids(hass, client, ws):
    saved = await ws.raw("save", name="Sea", rule="sea")
    assert len(saved) == 1
    item_id = saved[0]["id"]
    assert re.fullmatch(r"[0-9a-f]{32}", item_id)
    assert set(saved[0]) == {"id", "name", "rule"}

    renamed = await ws.raw("rename", name="Sea", new_name="Beach")
    assert renamed == [{"id": item_id, "name": "Beach", "rule": "sea"}]
    overwritten = await ws.raw("save", name="BEACH", rule="hill", overwrite=True)
    assert overwritten == [{"id": item_id, "name": "BEACH", "rule": "hill"}]

    other = await ws.raw("save", name="Other", rule="x")
    ids = {item["id"] for item in other}
    assert len(ids) == 2
    assert await ws.raw("list") == other


async def test_v1_store_gets_stable_ids_across_reload(hass, http, hass_storage, hass_ws_client):
    hass_storage[STORE_KEY] = {
        "version": 1,
        "key": STORE_KEY,
        "data": {"rotations": [{"name": "Xmas", "rule": "festive"}]},
    }
    entry = await _setup(hass, _client_entry())
    ws = _Ws(await hass_ws_client(hass))
    first = await ws.raw("list")
    assert first == [{"id": _v1_id("Xmas"), "name": "Xmas", "rule": "festive"}]
    await _unload(hass, entry)

    entry = await _setup(hass, _client_entry())
    try:
        assert await ws.raw("list") == first
    finally:
        await _unload(hass, entry)


async def test_an_entry_without_an_id_gets_the_deterministic_one(hass, http, hass_storage, hass_ws_client):
    hass_storage[STORE_KEY] = {
        "version": 2,
        "key": STORE_KEY,
        "data": {"rotations": [{"id": "a" * 32, "name": "Has", "rule": "x"}, {"name": "Lacks", "rule": "y"}]},
    }
    entry = await _setup(hass, _client_entry())
    try:
        ws = _Ws(await hass_ws_client(hass))
        assert await ws.raw("list") == [
            {"id": "a" * 32, "name": "Has", "rule": "x"},
            {"id": _v1_id("Lacks"), "name": "Lacks", "rule": "y"},
        ]
    finally:
        await _unload(hass, entry)


async def test_get_and_set_rule(hass, client, ws):
    saved = client.runtime_data.saved_rotations
    item = (await ws.raw("save", name="Sea", rule="sea"))[0]
    assert saved.get(item["id"]) == item
    assert saved.get("nope") is None

    result, old = await saved.async_set_rule(item["id"], "sea, hills")
    assert old == "sea"
    assert result == [{"id": item["id"], "name": "Sea", "rule": "sea, hills"}]
    assert saved.get(item["id"])["rule"] == "sea, hills"
    with pytest.raises(saved_rotations.SavedRotationError) as err:
        await saved.async_set_rule("nope", "x")
    assert err.value.code == "not_found"


async def test_match_is_byte_exact_and_prefers_current(hass, client, ws):
    saved = client.runtime_data.saved_rotations
    await ws.ok("save", name="b", rule="a")
    await ws.ok("save", name="A", rule="a")
    await ws.ok("save", name="c", rule="a ")
    by_name = {item["name"]: item["id"] for item in saved.list()}

    assert saved.match("a", None) == by_name["A"]  # first in sorted order
    assert saved.match("a", by_name["b"]) == by_name["b"]  # the preferred one wins
    assert saved.match("a", by_name["c"]) == by_name["A"]  # prefer does not match the rule
    assert saved.match("a ", by_name["b"]) == by_name["c"]
    assert saved.match("a ", None) == by_name["c"]
    assert saved.match("A", None) is None
    assert saved.match("a  ", None) is None
    assert saved.match("a", "unknown-id") == by_name["A"]


async def test_listener_called_after_commit_only(hass, client, ws):
    from homeassistant.helpers.storage import Store

    saved = client.runtime_data.saved_rotations
    calls: list[int] = []
    remove = saved.async_add_listener(lambda: calls.append(len(saved.list())))

    await ws.ok("save", name="A", rule="sea")
    assert calls == [1]
    item_id = saved.list()[0]["id"]
    await ws.ok("rename", name="A", new_name="B")
    await saved.async_set_rule(item_id, "hill")
    await ws.ok("delete", name="B")
    assert calls == [1, 1, 1, 0]

    with patch.object(Store, "async_save", side_effect=OSError("read-only")):
        assert await ws.error("save", name="X", rule="y") == "write_failed"
    assert calls == [1, 1, 1, 0], "a failed write calls no listener"

    remove()
    await ws.ok("save", name="C", rule="z")
    assert calls == [1, 1, 1, 0], "a removed listener is not called"


# -- 3.5.0: Save links the frame; Update fans out ------------------------------


def _fake_runtime(runtime):
    """No TV work, and every rule matches a picture except those starting "nothing"."""
    runtime.request_fill = lambda: None
    runtime.request_sync = lambda: None

    async def members(rule, *, toggle=None):
        return ([], "No pictures match") if rule.startswith("nothing") else (["a.jpg"], None)

    runtime._members = members
    return runtime


async def _reload_frame(hass, entry):
    """Reload a frame entry; returns its new (faked) runtime."""
    with patch(f"{PKG}.api.SamsungFrameClient", return_value=_tv(f"{entry.title.lower()}.local")):
        assert await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED
    return _fake_runtime(entry.runtime_data.frame)


async def _linked_pair(hass, client, ws, rule="festive", titles=("Living", "Hall")):
    """Loaded frames (by default Living, Hall), all on the saved rotation Xmas."""
    entries = []
    for title in titles:
        host = f"{title.lower()}.local"
        entry = MockConfigEntry(
            domain=DOMAIN,
            version=4,
            title=title,
            data={CONF_KIND: KIND_FRAME, "host": host, "token": "SAVED"},
            options={},
        )
        with patch(f"{PKG}.api.SamsungFrameClient", return_value=_tv(host)):
            await _setup(hass, entry)
        _fake_runtime(entry.runtime_data.frame)
        entries.append(entry)
    saved = await ws.full("save", name="Xmas", rule=rule)
    xmas = saved["id"]
    for entry in entries:
        assert await entry.runtime_data.frame.set_rule(rule, link=xmas) is None
    return entries, xmas


async def test_update_follows_unchanged_frames(hass, client, ws):
    (living, hall), xmas = await _linked_pair(hass, client, ws)
    try:
        a, b = living.runtime_data.frame, hall.runtime_data.frame
        assert await a.set_rule("festive, sea", link="keep") is None
        assert a.saved_link()["edited"] is True

        reply = await ws.full("update", saved_id=xmas, entry_id=living.entry_id)

        assert reply["id"] == xmas
        assert reply["followed"] == ["Hall"] and reply["failed"] == []
        assert _noid(reply["rotations"]) == [{"name": "Xmas", "rule": "festive, sea"}]
        assert client.runtime_data.saved_rotations.get(xmas)["rule"] == "festive, sea"
        assert b.rule() == "festive, sea"
        assert b.saved_link() == {"id": xmas, "name": "Xmas", "edited": False}
        assert a.saved_link() == {"id": xmas, "name": "Xmas", "edited": False}
    finally:
        await _unload(hass, living, hall)


async def test_update_leaves_edited_frames_alone(hass, client, ws):
    (living, hall), xmas = await _linked_pair(hass, client, ws)
    try:
        a, b = living.runtime_data.frame, hall.runtime_data.frame
        await a.set_rule("festive, sea", link="keep")
        await b.set_rule("festive, hill", link="keep")

        reply = await ws.full("update", saved_id=xmas, entry_id=living.entry_id)

        assert reply["followed"] == [] and reply["failed"] == []
        assert b.rule() == "festive, hill"
        assert b.saved_link() == {"id": xmas, "name": "Xmas", "edited": True}
    finally:
        await _unload(hass, living, hall)


async def test_update_reports_a_frame_that_did_not_follow(hass, client, ws):
    (living, hall), xmas = await _linked_pair(hass, client, ws)
    try:
        a, b = living.runtime_data.frame, hall.runtime_data.frame
        await a.set_rule("festive, sea", link="keep")

        async def hall_members(rule, *, toggle=None):
            return ([], "Hall has none") if rule == "festive, sea" else (["a.jpg"], None)

        b._members = hall_members

        reply = await ws.full("update", saved_id=xmas, entry_id=living.entry_id)

        assert reply["followed"] == []
        assert reply["failed"] == [{"title": "Hall", "error": "Hall has none"}]
        assert b.rule() == "festive"
        assert b.saved_link() == {"id": xmas, "name": "Xmas", "edited": True}
    finally:
        await _unload(hass, living, hall)


async def test_update_errors(hass, client, ws):
    (living, hall), xmas = await _linked_pair(hass, client, ws)
    try:
        assert await ws.error("update", saved_id="0" * 32, entry_id=living.entry_id) == "not_found"
        assert await ws.error("update", saved_id=xmas, entry_id="nope") == "not_loaded"
    finally:
        await _unload(hass, living, hall)


async def test_update_leaves_frames_on_other_rotations_alone(hass, client, ws):
    (living, hall), xmas = await _linked_pair(hass, client, ws)
    try:
        other = (await ws.full("save", name="Other", rule="festive"))["id"]
        b = hall.runtime_data.frame
        assert await b.set_rule("festive", link=other) is None
        await living.runtime_data.frame.set_rule("festive, sea", link="keep")

        reply = await ws.full("update", saved_id=xmas, entry_id=living.entry_id)

        assert reply["followed"] == []
        assert b.rule() == "festive" and b.saved_link()["name"] == "Other"
    finally:
        await _unload(hass, living, hall)


async def test_follow_saved_checks_link_and_rule_in_the_writer(hass, client, ws):
    import asyncio

    from custom_components.frame_curator import saved_links

    (living, hall), xmas = await _linked_pair(hass, client, ws)
    try:
        b = hall.runtime_data.frame
        assert await b.follow_saved(xmas, "stale", "x") == (b.FOLLOW_SKIPPED, None)
        assert await b.follow_saved("other-id", "festive", "x") == (b.FOLLOW_SKIPPED, None)
        assert b.rule() == "festive"

        # A rule change already queued in the writer lands first; the follow then skips.
        change = asyncio.ensure_future(b.set_rule("elsewhere", link="keep"))
        await asyncio.sleep(0)
        follow = asyncio.ensure_future(
            saved_links.async_follow(hass, xmas, "festive", "festive, sea", living.entry_id)
        )
        assert await change is None
        assert await follow == ([], [])
        assert b.rule() == "elsewhere"
        assert b.saved_link() == {"id": xmas, "name": "Xmas", "edited": True}
    finally:
        await _unload(hass, living, hall)


async def test_save_links_only_when_rule_matches_frame(hass, client, ws):
    (living, hall), xmas = await _linked_pair(hass, client, ws)
    try:
        a = living.runtime_data.frame
        reply = await ws.full("save", name="Same", rule="festive", entry_id=living.entry_id)
        assert reply["followed"] == [] and reply["failed"] == []
        assert a.saved_link()["id"] == reply["id"]

        # A draft rule the frame is not on: saved, the frame keeps its link.
        reply = await ws.full("save", name="Draft", rule="draft rule", entry_id=living.entry_id)
        assert a.saved_link()["name"] == "Same"
        assert reply["id"] in {item["id"] for item in reply["rotations"]}

        # Not a loaded frame, or no entry id: nothing is linked.
        await ws.full("save", name="Ghost", rule="festive", entry_id="nope")
        reply = await ws.full("save", name="Plain", rule="festive")
        assert a.saved_link()["name"] == "Same"
        assert reply["followed"] == [] and reply["failed"] == []
    finally:
        await _unload(hass, living, hall)


async def test_overwrite_save_acts_as_update(hass, client, ws):
    (living, hall), xmas = await _linked_pair(hass, client, ws)
    try:
        a, b = living.runtime_data.frame, hall.runtime_data.frame
        await a.set_rule("festive, sea", link="keep")

        reply = await ws.full(
            "save", name="xmas", rule="festive, sea", overwrite=True, entry_id=living.entry_id
        )

        assert reply["id"] == xmas, "an overwrite keeps the id"
        assert reply["followed"] == ["Hall"] and reply["failed"] == []
        assert b.rule() == "festive, sea"
        assert b.saved_link() == {"id": xmas, "name": "xmas", "edited": False}
        assert a.saved_link() == {"id": xmas, "name": "xmas", "edited": False}
    finally:
        await _unload(hass, living, hall)


async def test_overwrite_with_the_same_rule_follows_nobody(hass, client, ws):
    (living, hall), xmas = await _linked_pair(hass, client, ws)
    try:
        reply = await ws.full("save", name="Xmas", rule="festive", overwrite=True, entry_id=living.entry_id)
        assert reply["followed"] == [] and reply["failed"] == []
        assert living.runtime_data.frame.saved_link()["id"] == xmas
    finally:
        await _unload(hass, living, hall)


async def test_overwrite_from_a_builder_draft_makes_the_unchanged_origin_follow_too(hass, client, ws):
    # Both frames on Xmas, unchanged; on Living's builder the draft is edited
    # and saved over "Xmas" without applying it. That is an Update: every frame
    # on Xmas unchanged follows, Living included (it is not on the draft).
    (living, hall), xmas = await _linked_pair(hass, client, ws)
    try:
        a, b = living.runtime_data.frame, hall.runtime_data.frame

        reply = await ws.full(
            "save", name="Xmas", rule="festive, sea", overwrite=True, entry_id=living.entry_id
        )

        assert reply["id"] == xmas
        assert sorted(reply["followed"]) == ["Hall", "Living"] and reply["failed"] == []
        for frame in (a, b):
            assert frame.rule() == "festive, sea"
            assert frame.saved_link() == {"id": xmas, "name": "Xmas", "edited": False}
    finally:
        await _unload(hass, living, hall)


async def test_editor_overwrite_keeps_its_frame_rule_and_updates_other_followers(hass, client, ws):
    (living, hall), xmas = await _linked_pair(hass, client, ws)
    try:
        reply = await ws.full(
            "save",
            name="Xmas",
            rule="festive, sea",
            overwrite=True,
            entry_id=living.entry_id,
            follow_origin=False,
        )

        assert reply["id"] == xmas
        assert reply["followed"] == ["Hall"] and reply["failed"] == []
        assert living.runtime_data.frame.rule() == "festive"
        assert living.runtime_data.frame.saved_link() == {"id": xmas, "name": "Xmas", "edited": True}
        assert hall.runtime_data.frame.rule() == "festive, sea"
    finally:
        await _unload(hass, living, hall)


async def test_overwrite_cannot_exclude_origin_without_a_frame_id(client, ws):
    saved = client.runtime_data.saved_rotations
    await ws.ok("save", name="Xmas", rule="festive")

    assert await ws.error(
        "save", name="Xmas", rule="sea", overwrite=True, follow_origin=False
    ) == "invalid_format"
    assert saved.list()[0]["rule"] == "festive"


async def test_overwrite_from_a_draft_leaves_an_edited_origin_alone(hass, client, ws):
    (living, hall), xmas = await _linked_pair(hass, client, ws)
    try:
        a, b = living.runtime_data.frame, hall.runtime_data.frame
        await a.set_rule("festive, hill", link="keep")

        reply = await ws.full(
            "save", name="Xmas", rule="festive, sea", overwrite=True, entry_id=living.entry_id
        )

        assert reply["followed"] == ["Hall"] and reply["failed"] == []
        assert a.rule() == "festive, hill"
        assert a.saved_link() == {"id": xmas, "name": "Xmas", "edited": True}
        assert b.rule() == "festive, sea"
    finally:
        await _unload(hass, living, hall)


async def test_two_concurrent_updates_leave_every_follower_on_the_stored_rule(hass, client, ws, hass_ws_client):
    import asyncio

    # Living (edited to R1) and Hall (edited to R2) press Update one after the
    # other; Den is on Xmas unchanged (R0). Update 1 is held up linking Living
    # while Update 2 runs. Whatever the interleaving, Den ends on the rule the
    # store holds, not on R1 shown as "Xmas (edited)".
    (living, hall, den), xmas = await _linked_pair(
        hass, client, ws, titles=("Living", "Hall", "Den")
    )
    try:
        a, b, c = (entry.runtime_data.frame for entry in (living, hall, den))
        await a.set_rule("festive, sea", link="keep")
        await b.set_rule("festive, sea, hill", link="keep")

        entered, release = asyncio.Event(), asyncio.Event()
        real_link = a.set_saved_link

        async def slow_link(saved_id, **kwargs):
            entered.set()
            await release.wait()
            return await real_link(saved_id, **kwargs)

        a.set_saved_link = slow_link
        other = await hass_ws_client(hass)
        await ws._ws.send_json(
            {"id": 901, "type": f"{DOMAIN}/saved_rotations/update", "saved_id": xmas, "entry_id": living.entry_id}
        )
        await asyncio.wait_for(entered.wait(), 5)
        await other.send_json(
            {"id": 902, "type": f"{DOMAIN}/saved_rotations/update", "saved_id": xmas, "entry_id": hall.entry_id}
        )
        for _ in range(50):
            await asyncio.sleep(0.01)
        release.set()
        first = await asyncio.wait_for(ws._ws.receive_json(), 5)
        second = await asyncio.wait_for(other.receive_json(), 5)
        assert first["success"] and second["success"], (first, second)

        stored = client.runtime_data.saved_rotations.get(xmas)["rule"]
        assert stored == "festive, sea, hill", "Update 2 was pressed last"
        for frame in (a, b, c):
            assert frame.rule() == stored, (frame.entry.title, frame.rule())
            assert frame.saved_link() == {"id": xmas, "name": "Xmas", "edited": False}
    finally:
        await _unload(hass, living, hall, den)


def _fail_link_on(frame):
    """A ``frame_store.set_saved_id`` that fails only on this frame's database."""
    import sqlite3

    from custom_components.frame_curator import frame_store

    real = frame_store.set_saved_id

    def _set(conn, saved_id):
        if conn.execute("PRAGMA database_list").fetchone()[2] == str(frame.db_path):
            raise sqlite3.OperationalError("disk I/O error")
        return real(conn, saved_id)

    return patch(f"{PKG}.frame_store.set_saved_id", _set)

async def test_update_with_a_failing_link_write_still_succeeds_and_follows(hass, client, ws, hass_storage):
    (living, hall), xmas = await _linked_pair(hass, client, ws)
    try:
        a, b = living.runtime_data.frame, hall.runtime_data.frame
        await a.set_rule("festive, sea", link="keep")
        with _fail_link_on(a):
            reply = await ws.full("update", saved_id=xmas, entry_id=living.entry_id)

        # The store change happened, so it is a success; the link problem is in the reply.
        assert _stored(hass_storage) == [{"name": "Xmas", "rule": "festive, sea"}]
        assert reply["followed"] == ["Hall"]
        assert reply["failed"] == [{"title": "Living", "error": "Cannot save the link: disk I/O error"}]
        assert b.rule() == "festive, sea"
    finally:
        await _unload(hass, living, hall)


async def test_save_with_a_failing_link_write_still_succeeds(hass, client, ws, hass_storage):
    (living, hall), xmas = await _linked_pair(hass, client, ws)
    try:
        with _fail_link_on(living.runtime_data.frame):
            reply = await ws.full("save", name="Same", rule="festive", entry_id=living.entry_id)
        assert {"name": "Same", "rule": "festive"} in _stored(hass_storage)
        assert reply["failed"] == [{"title": "Living", "error": "Cannot save the link: disk I/O error"}]
        assert living.runtime_data.frame.saved_link()["name"] == "Xmas"
    finally:
        await _unload(hass, living, hall)


async def test_update_reports_an_origin_that_was_retired(hass, client, ws):
    (living, hall), xmas = await _linked_pair(hass, client, ws)
    try:
        a = living.runtime_data.frame
        await a.set_rule("festive, sea", link="keep")
        with patch.object(type(a), "set_saved_link", AsyncMock(return_value=type(a).LINK_RETIRED)):
            reply = await ws.full("update", saved_id=xmas, entry_id=living.entry_id)
        assert reply["failed"] == [{"title": "Living", "error": "The frame was unloaded"}]
        assert reply["followed"] == ["Hall"]
        assert client.runtime_data.saved_rotations.get(xmas)["rule"] == "festive, sea"
    finally:
        await _unload(hass, living, hall)


# -- Astra review of PR #21 ---------------------------------------------------

CHANGED_MEANWHILE = "The frame's rule or saved rotation changed meanwhile, so it was not linked"


async def test_a_stale_update_from_a_frame_no_longer_on_the_rotation_is_refused(hass, client, ws):
    # Living showed "Xmas (edited)" and Update was pending; an automation then
    # moved Living to another rule. The Update must not save that rule as Xmas.
    (living, hall), xmas = await _linked_pair(hass, client, ws)
    try:
        a, b = living.runtime_data.frame, hall.runtime_data.frame
        saved = client.runtime_data.saved_rotations
        await ws.full("save", name="Beach", rule="sea")
        for rule in ("sea", "unrelated"):  # linked to Beach; then unsaved
            assert await a.set_rule(rule) is None
            assert (a.saved_link() or {}).get("id") != xmas

            reply = await ws.call("update", saved_id=xmas, entry_id=living.entry_id)

            assert not reply["success"] and reply["error"]["code"] == "not_linked", reply
            assert saved.get(xmas)["rule"] == "festive"
            assert b.rule() == "festive"
            assert b.saved_link() == {"id": xmas, "name": "Xmas", "edited": False}
            assert a.rule() == rule
    finally:
        await _unload(hass, living, hall)


def _hold_store(saved):
    """Hold the next store writes until ``release`` is set; ``entered`` is set on the first."""
    import asyncio

    entered, release = asyncio.Event(), asyncio.Event()
    real = saved._store.async_save_checked

    async def held(data):
        entered.set()
        await release.wait()
        return await real(data)

    saved._store.async_save_checked = held
    return entered, release


async def test_an_automation_change_during_an_update_keeps_the_origin_off_the_rotation(hass, client, ws):
    import asyncio

    (living, hall), xmas = await _linked_pair(hass, client, ws)
    try:
        a, b = living.runtime_data.frame, hall.runtime_data.frame
        await a.set_rule("festive, sea", link="keep")
        entered, release = _hold_store(client.runtime_data.saved_rotations)
        await ws._ws.send_json(
            {"id": 701, "type": f"{DOMAIN}/saved_rotations/update", "saved_id": xmas, "entry_id": living.entry_id}
        )
        await asyncio.wait_for(entered.wait(), 5)
        assert await a.set_rule("automation") is None  # an automation, meanwhile
        release.set()
        reply = await asyncio.wait_for(ws._ws.receive_json(), 5)

        assert reply["success"], reply
        assert reply["result"]["failed"] == [{"title": "Living", "error": CHANGED_MEANWHILE}]
        assert reply["result"]["followed"] == ["Hall"]
        assert a.rule() == "automation" and a.saved_link() is None
        assert b.rule() == "festive, sea"
    finally:
        await _unload(hass, living, hall)


async def test_an_automation_change_during_a_save_keeps_the_origin_unlinked(hass, client, ws):
    import asyncio

    (living, hall), xmas = await _linked_pair(hass, client, ws)
    try:
        a = living.runtime_data.frame
        entered, release = _hold_store(client.runtime_data.saved_rotations)
        await ws._ws.send_json(
            {
                "id": 702,
                "type": f"{DOMAIN}/saved_rotations/save",
                "name": "Same",
                "rule": "festive",
                "overwrite": False,
                "entry_id": living.entry_id,
            }
        )
        await asyncio.wait_for(entered.wait(), 5)
        assert await a.set_rule("automation") is None
        release.set()
        reply = await asyncio.wait_for(ws._ws.receive_json(), 5)

        assert reply["success"], reply
        assert reply["result"]["failed"] == [{"title": "Living", "error": CHANGED_MEANWHILE}]
        assert a.rule() == "automation" and a.saved_link() is None
    finally:
        await _unload(hass, living, hall)


async def test_a_cancelled_update_still_brings_every_follower_along(hass, client, ws, monkeypatch):
    # The dashboard goes away (its websocket handler is cancelled) while Hall
    # follows and Den waits its turn. The store already holds the new rule,
    # so both must still follow; a retry could not repair them.
    from custom_components.frame_curator import saved_links

    (living, hall, den), xmas = await _linked_pair(hass, client, ws, titles=("Living", "Hall", "Den"))
    saved = client.runtime_data.saved_rotations
    hall_entered, release_hall = asyncio.Event(), asyncio.Event()
    followers_done, release_owner = asyncio.Event(), asyncio.Event()
    owner_name = f"{DOMAIN} saved rotation change"
    handler_name = "websocket_api.async:websocket_update"
    tasks = {}
    create_background_task = hass.async_create_background_task

    def capture_task(coro, name, *args, **kwargs):
        task = create_background_task(coro, name, *args, **kwargs)
        if name in (owner_name, handler_name):
            tasks[name] = task
        return task

    try:
        origin, hall_frame, den_frame = (entry.runtime_data.frame for entry in (living, hall, den))
        new_rule = "festive, sea"
        assert await origin.set_rule(new_rule, link="keep") is None
        follow_hall = hall_frame.follow_saved
        follow_all = saved_links.async_follow

        async def hold_hall(*args, **kwargs):
            hall_entered.set()
            await release_hall.wait()
            return await follow_hall(*args, **kwargs)

        async def hold_after_follow(*args, **kwargs):
            result = await follow_all(*args, **kwargs)
            followers_done.set()
            await release_owner.wait()
            return result

        monkeypatch.setattr(hass, "async_create_background_task", capture_task)
        monkeypatch.setattr(hall_frame, "follow_saved", hold_hall)
        monkeypatch.setattr(saved_links, "async_follow", hold_after_follow)
        await _send(ws, 703, "update", saved_id=xmas, entry_id=living.entry_id)
        await asyncio.wait_for(hall_entered.wait(), 5)
        owner, handler = tasks[owner_name], tasks[handler_name]
        handler.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(asyncio.shield(handler), 5)
        assert handler.cancelled()
        assert not owner.done()
        assert hall_frame.rule() == den_frame.rule() == "festive"

        release_hall.set()
        await asyncio.wait_for(followers_done.wait(), 5)

        assert saved.get(xmas)["rule"] == new_rule
        link = {"id": xmas, "name": "Xmas", "edited": False}
        for frame in (hall_frame, den_frame):
            assert frame.rule() == new_rule, frame.entry.title
            assert frame.saved_link() == link
        # The changed rules and links are visible before the owner releases the lock.
        assert saved.follow_lock.locked()

        release_owner.set()
        result = await asyncio.wait_for(asyncio.shield(owner), 5)

        assert result["id"] == xmas
        assert result["rotations"] == [{"id": xmas, "name": "Xmas", "rule": new_rule}]
        assert sorted(result["followed"]) == ["Den", "Hall"]
        assert result["failed"] == []
        for frame in (origin, hall_frame, den_frame):
            assert frame.saved_link() == link, frame.entry.title
        assert not saved.follow_lock.locked()
    finally:
        release_hall.set()
        release_owner.set()
        try:
            await asyncio.wait_for(asyncio.gather(*tasks.values(), return_exceptions=True), 5)
        finally:
            await _unload(hass, living, hall, den)


async def test_duplicate_ids_in_a_damaged_store_get_their_own_ids(hass, http, hass_storage, hass_ws_client):
    from pathlib import Path

    dup = "d" * 32
    hass_storage[STORE_KEY] = {
        "version": 2,
        "key": STORE_KEY,
        "data": {
            "rotations": [
                {"id": dup, "name": "First", "rule": "a"},
                {"id": _v1_id("Third"), "name": "Zed", "rule": "z"},
                {"id": dup, "name": "Second", "rule": "b"},
                {"id": dup, "name": "Third", "rule": "c"},
            ]
        },
    }
    entry = await _setup(hass, _client_entry())
    try:
        saved = entry.runtime_data.saved_rotations
        by_name = {item["name"]: item["id"] for item in saved.list()}
        assert len(set(by_name.values())) == 4, by_name
        assert by_name["First"] == dup  # the first keeps its id
        assert by_name["Zed"] == _v1_id("Third")
        assert by_name["Second"] == _v1_id("Second")
        assert re.fullmatch(r"[0-9a-f]{32}", by_name["Third"])
        assert by_name["Third"] not in {dup, _v1_id("Third")}

        # An update of the first id changes the first only.
        await saved.async_set_rule(dup, "a2")
        assert {item["name"]: item["rule"] for item in saved.list()} == {
            "First": "a2",
            "Second": "b",
            "Third": "c",
            "Zed": "z",
        }
        # That change backed the damaged file up first, and wrote unique ids.
        backups = list(Path(hass.config.path(".storage")).glob(f"{STORE_KEY}.corrupt-*"))
        assert len(backups) == 1
        stored_ids = [item["id"] for item in hass_storage[STORE_KEY]["data"]["rotations"]]
        assert len(set(stored_ids)) == 4
    finally:
        await _unload(hass, entry)


async def test_delete_by_id_deletes_only_that_rotation(hass, client, ws):
    # Delete "Xmas" was opened; elsewhere it was renamed and a new "Xmas" saved.
    old = (await ws.full("save", name="Xmas", rule="a"))["id"]
    await ws.ok("rename", name="Xmas", new_name="Old Xmas")
    new = (await ws.full("save", name="Xmas", rule="b"))["id"]

    after = await ws.raw("delete", saved_id=old)
    assert after == [{"id": new, "name": "Xmas", "rule": "b"}]
    assert await ws.error("delete", saved_id=old) == "not_found"
    assert await ws.error("delete", saved_id="0" * 32) == "not_found"
    assert await ws.raw("list") == [{"id": new, "name": "Xmas", "rule": "b"}]
    # A name still works; one of the two is needed.
    assert await ws.error("delete") == "invalid_format"
    assert await ws.raw("delete", name="xmas") == []


async def test_rename_by_id_follows_the_rotation_not_its_old_name(hass, client, ws):
    original = (await ws.full("save", name="Xmas", rule="a"))["id"]
    await ws.ok("rename", name="xmas", new_name="Old Xmas")
    replacement = (await ws.full("save", name="Xmas", rule="b"))["id"]

    assert await ws.raw("rename", saved_id=original, new_name="Festive") == [
        {"id": original, "name": "Festive", "rule": "a"},
        {"id": replacement, "name": "Xmas", "rule": "b"},
    ]


async def test_rename_by_id_refuses_a_deleted_rotation(hass, client, ws):
    original = (await ws.full("save", name="Xmas", rule="a"))["id"]
    await ws.raw("delete", saved_id=original)
    replacement = (await ws.full("save", name="Xmas", rule="b"))["id"]

    assert await ws.error("rename", saved_id=original, new_name="Festive") == "not_found"
    assert await ws.error("rename", saved_id=original, name="Xmas", new_name="Festive") == "invalid_format"
    assert await ws.error("rename", new_name="Festive") == "invalid_format"
    assert await ws.raw("list") == [{"id": replacement, "name": "Xmas", "rule": "b"}]


async def test_rename_by_id_refuses_an_existing_name(hass, client, ws):
    original = (await ws.full("save", name="Xmas", rule="a"))["id"]
    await ws.ok("save", name="Beach", rule="b")
    before = await ws.raw("list")

    assert await ws.error("rename", saved_id=original, new_name="beach") == "name_exists"
    assert await ws.raw("list") == before


@pytest.fixture
async def players_ws(hass, client, hass_ws_client):
    """``ws``, opened only after media_player can be set up: opening a
    websocket freezes the HTTP router, and then the frames get no media player."""
    assert await async_setup_component(hass, "media_player", {})
    assert await async_setup_component(hass, "image", {})
    return _Ws(await hass_ws_client(hass))


def _media_player(hass, entry) -> str:
    from custom_components.frame_curator.index import _media_player_entity

    entity_id = _media_player_entity(hass, entry)
    assert entity_id, "the frame has a media player"
    return entity_id


async def test_save_and_update_need_control_of_the_origin_frame(
    hass, client, players_ws, hass_ws_client, hass_read_only_user, hass_read_only_access_token
):
    ws = players_ws
    (living, hall), xmas = await _linked_pair(hass, client, ws)
    try:
        a, b = living.runtime_data.frame, hall.runtime_data.frame
        saved = client.runtime_data.saved_rotations
        await a.set_rule("festive, sea", link="keep")
        user = _Ws(await hass_ws_client(hass, hass_read_only_access_token))

        for policy in (None, {"entities": {"entity_ids": {_media_player(hass, hall): True}}}):
            if policy is not None:  # may control Hall, not Living
                set_entity_policy(hass_read_only_user, policy)
            reply = await user.call("update", saved_id=xmas, entry_id=living.entry_id)
            assert not reply["success"] and reply["error"]["code"] == "unauthorized", reply
            reply = await user.call("save", name="New", rule="festive, sea", entry_id=living.entry_id)
            assert not reply["success"] and reply["error"]["code"] == "unauthorized", reply
            assert _noid(saved.list()) == [{"name": "Xmas", "rule": "festive"}]
            assert b.rule() == "festive"
            assert a.saved_link() == {"id": xmas, "name": "Xmas", "edited": True}

        # list, rename and delete are unchanged; a save without a frame too.
        assert await user.ok("list") == [{"name": "Xmas", "rule": "festive"}]
        await user.ok("save", name="Loose", rule="x")
        await user.ok("rename", name="Loose", new_name="Looser")
        await user.ok("delete", name="Looser")
    finally:
        await _unload(hass, living, hall)


async def test_a_follower_the_user_cannot_control_is_skipped_and_reported(
    hass, client, players_ws, hass_ws_client, hass_read_only_user, hass_read_only_access_token
):
    ws = players_ws
    (living, hall, den), xmas = await _linked_pair(hass, client, ws, titles=("Living", "Hall", "Den"))
    try:
        a, b, c = (entry.runtime_data.frame for entry in (living, hall, den))
        await a.set_rule("festive, sea", link="keep")
        await c.set_rule("elsewhere", link="keep")  # edited: not a follower anyway
        set_entity_policy(hass_read_only_user, {"entities": {"entity_ids": {_media_player(hass, living): True}}})
        user = _Ws(await hass_ws_client(hass, hass_read_only_access_token))

        reply = await user.full("update", saved_id=xmas, entry_id=living.entry_id)

        assert reply["followed"] == []
        assert reply["failed"] == [{"title": "Hall", "error": "Not permitted"}]
        assert client.runtime_data.saved_rotations.get(xmas)["rule"] == "festive, sea"
        assert a.saved_link() == {"id": xmas, "name": "Xmas", "edited": False}
        assert b.rule() == "festive" and b.saved_link()["edited"] is True
        assert c.rule() == "elsewhere"

        # An overwrite from the builder reports the same (Hall back on Xmas, unchanged).
        assert await b.set_rule("festive, sea", link="keep") is None
        reply = await user.full(
            "save", name="Xmas", rule="festive, sea, hill", overwrite=True, entry_id=living.entry_id
        )
        assert reply["followed"] == ["Living"]
        assert reply["failed"] == [{"title": "Hall", "error": "Not permitted"}]
        assert b.rule() == "festive, sea"
    finally:
        await _unload(hass, living, hall, den)


# -- Astra review, round 2 ----------------------------------------------------


def _send(ws, msg_id: int, command: str, **payload):
    return ws._ws.send_json({"id": msg_id, "type": f"{DOMAIN}/saved_rotations/{command}", **payload})


class _SignalLock(asyncio.Lock):
    """An asyncio.Lock whose ``waiting`` is set when an acquire has to wait."""

    def __init__(self) -> None:
        super().__init__()
        self.waiting = asyncio.Event()

    async def acquire(self):
        if self.locked():
            self.waiting.set()
        return await super().acquire()


def _signal_lock(saved, attr: str = "follow_lock") -> _SignalLock:
    """Swap ``saved.<attr>`` (follow_lock, or the store's _lock) for a _SignalLock."""
    lock = _SignalLock()
    setattr(saved, attr, lock)
    return lock


async def test_a_queued_update_reads_the_reloaded_origin_not_the_retired_one(hass, client, ws, hass_storage):
    # Update waits behind another change; meanwhile Living's entry reloads and
    # the new runtime is put on Beach. The Update must see the live frame
    # (not on Xmas any more): no store write, nobody follows.
    import asyncio

    (living, hall), xmas = await _linked_pair(hass, client, ws)
    saved = client.runtime_data.saved_rotations
    try:
        beach = (await ws.full("save", name="Beach", rule="sea"))["id"]
        old = living.runtime_data.frame
        await old.set_rule("festive, sea", link="keep")
        before = list(hass_storage[STORE_KEY]["data"]["rotations"])
        lock = _signal_lock(saved)
        await lock.acquire()
        try:
            await _send(ws, 801, "update", saved_id=xmas, entry_id=living.entry_id)
            await asyncio.wait_for(lock.waiting.wait(), 5)  # the Update is queued
            new = await _reload_frame(hass, living)
            assert new is not old
            assert await new.set_rule("sea", link=beach) is None
        finally:
            lock.release()
        reply = await asyncio.wait_for(ws._ws.receive_json(), 5)

        assert not reply["success"] and reply["error"]["code"] == "not_linked", reply
        assert hass_storage[STORE_KEY]["data"]["rotations"] == before
        assert saved.get(xmas)["rule"] == "festive"
        assert hall.runtime_data.frame.rule() == "festive"
        assert new.saved_link()["id"] == beach
    finally:
        await _unload(hass, living, hall)


async def test_a_queued_save_uses_the_reloaded_origin(hass, client, ws):
    import asyncio

    (living, hall), xmas = await _linked_pair(hass, client, ws)
    saved = client.runtime_data.saved_rotations
    try:
        beach = (await ws.full("save", name="Beach", rule="sea"))["id"]
        old = living.runtime_data.frame
        await old.set_rule("festive, sea", link="keep")
        lock = _signal_lock(saved)
        await lock.acquire()
        try:
            await _send(
                ws, 802, "save", name="Draft", rule="festive, sea", overwrite=False, entry_id=living.entry_id
            )
            await asyncio.wait_for(lock.waiting.wait(), 5)  # the Save is queued
            new = await _reload_frame(hass, living)
            assert await new.set_rule("sea", link=beach) is None
        finally:
            lock.release()
        reply = await asyncio.wait_for(ws._ws.receive_json(), 5)

        # Saved. Living was playing that rule when Save was pressed, but the
        # live frame has since moved to Beach: it keeps Beach, and the reply
        # says why it was not linked (never "unloaded", about the old runtime).
        assert reply["success"], reply
        assert reply["result"]["failed"] == [{"title": "Living", "error": CHANGED_MEANWHILE}]
        assert new.saved_link()["id"] == beach
    finally:
        await _unload(hass, living, hall)


async def test_a_queued_update_checks_permission_on_the_live_origin(
    hass, client, players_ws, hass_ws_client, hass_read_only_user, hass_read_only_access_token
):
    import asyncio

    ws = players_ws
    (living, hall), xmas = await _linked_pair(hass, client, ws)
    saved = client.runtime_data.saved_rotations
    try:
        await living.runtime_data.frame.set_rule("festive, sea", link="keep")
        set_entity_policy(hass_read_only_user, {"entities": {"entity_ids": {_media_player(hass, living): True}}})
        user = await hass_ws_client(hass, hass_read_only_access_token)
        lock = _signal_lock(saved)
        await lock.acquire()
        try:
            await user.send_json(
                {"id": 803, "type": f"{DOMAIN}/saved_rotations/update", "saved_id": xmas, "entry_id": living.entry_id}
            )
            await asyncio.wait_for(lock.waiting.wait(), 5)  # the Update is queued
            set_entity_policy(hass_read_only_user, {"entities": {"entity_ids": {_media_player(hass, hall): True}}})
        finally:
            lock.release()
        reply = await asyncio.wait_for(user.receive_json(), 5)
        assert not reply["success"] and reply["error"]["code"] == "unauthorized", reply
        assert saved.get(xmas)["rule"] == "festive"
    finally:
        await _unload(hass, living, hall)


async def test_a_save_never_replaces_a_newer_link_to_a_rotation_with_the_same_rule(hass, client, ws):
    # Living plays "festive" (Xmas). It saves "Same" (rule "festive"); while
    # the store writes, another dashboard switches it to Twin, whose rule is
    # also "festive". The Save must not take Living off Twin.
    import asyncio

    (living, hall), xmas = await _linked_pair(hass, client, ws)
    try:
        a = living.runtime_data.frame
        twin = (await ws.full("save", name="Twin", rule="festive"))["id"]
        entered, release = _hold_store(client.runtime_data.saved_rotations)
        await _send(ws, 804, "save", name="Same", rule="festive", overwrite=False, entry_id=living.entry_id)
        await asyncio.wait_for(entered.wait(), 5)
        assert await a.set_rule("festive", link=twin) is None
        release.set()
        reply = await asyncio.wait_for(ws._ws.receive_json(), 5)

        assert reply["success"], reply
        assert reply["result"]["failed"] == [{"title": "Living", "error": CHANGED_MEANWHILE}]
        assert a.saved_link()["id"] == twin
    finally:
        await _unload(hass, living, hall)


async def test_a_save_links_an_unlinked_origin_and_refuses_if_it_got_linked_meanwhile(hass, client, ws):
    import asyncio

    (living, hall), xmas = await _linked_pair(hass, client, ws)
    try:
        a = living.runtime_data.frame
        assert await a.set_rule("plain") is None and a.saved_link() is None
        reply = await ws.full("save", name="Plain", rule="plain", entry_id=living.entry_id)
        assert reply["failed"] == [] and a.saved_link()["id"] == reply["id"]

        # Unlinked when Save was pressed; linked (same rule) while the store wrote.
        assert await a.set_rule("other") is None and a.saved_link() is None
        other = (await ws.full("save", name="Other", rule="other"))["id"]
        assert a.saved_link() is None  # saving without entry_id links nothing
        entered, release = _hold_store(client.runtime_data.saved_rotations)
        await _send(ws, 805, "save", name="Mine", rule="other", overwrite=False, entry_id=living.entry_id)
        await asyncio.wait_for(entered.wait(), 5)
        assert await a.set_rule("other", link=other) is None
        release.set()
        reply = await asyncio.wait_for(ws._ws.receive_json(), 5)
        assert reply["result"]["failed"] == [{"title": "Living", "error": CHANGED_MEANWHILE}]
        assert a.saved_link()["id"] == other
    finally:
        await _unload(hass, living, hall)


async def test_duplicate_id_repair_respects_later_ids_and_is_stable_across_loads(
    hass, http, hass_storage, hass_ws_client
):
    dup = "d" * 32
    data = {
        "rotations": [
            {"id": dup, "name": "First", "rule": "a"},
            {"id": dup, "name": "Second", "rule": "b"},
            {"id": dup, "name": "Fourth", "rule": "d"},
            # Later rows whose own ids are what a naive repair would hand out.
            {"id": _v1_id("Second"), "name": "Zed", "rule": "z"},
            {"id": _v1_id("Fourth"), "name": "Yak", "rule": "y"},
            {"name": "Idless", "rule": "i"},
            {"id": _v1_id("Idless"), "name": "Xen", "rule": "x"},
        ]
    }
    hass_storage[STORE_KEY] = {"version": 2, "key": STORE_KEY, "data": data}

    async def load():
        entry = await _setup(hass, _client_entry())
        ids = {item["name"]: item["id"] for item in entry.runtime_data.saved_rotations.list()}
        await _unload(hass, entry)
        return ids

    first = await load()
    assert hass_storage[STORE_KEY]["data"] == data, "loading writes nothing"
    second = await load()

    assert first == second, "the repaired ids are the same on every load"
    assert len(set(first.values())) == len(first) == 7, first
    # Explicit ids win: every row that had a unique id keeps it.
    assert first["First"] == dup
    assert first["Zed"] == _v1_id("Second")
    assert first["Yak"] == _v1_id("Fourth")
    assert first["Xen"] == _v1_id("Idless")
    for name in ("Second", "Fourth", "Idless"):
        assert re.fullmatch(r"[0-9a-f]{32}", first[name])


def _logged(caplog, message: str) -> list[str]:
    """The loggers of the records whose exception says ``message``, one per record."""
    return [
        record.name for record in caplog.records
        if record.exc_info and record.exc_info[1] is not None and message in str(record.exc_info[1])
    ]


async def _cancelled_change(hass, saved, error: Exception) -> None:
    """Run a change that raises ``error`` after its caller was cancelled, to the end."""
    started = asyncio.Event()
    release = asyncio.Event()
    change = None

    async def operation(_saved):
        nonlocal change
        change = asyncio.current_task()
        started.set()
        await release.wait()
        raise error

    caller = asyncio.ensure_future(saved_rotations._to_completion(hass, saved, operation))
    await asyncio.wait_for(started.wait(), 5)
    caller.cancel()  # the dashboard went away
    with pytest.raises(asyncio.CancelledError):
        await caller
    assert not change.done(), "the change goes on without its caller"
    release.set()
    await asyncio.wait((change,), timeout=5)
    await asyncio.sleep(0)  # the task's done callbacks run
    assert not saved.follow_lock.locked()


async def test_an_unexpected_error_in_a_change_nobody_waits_for_is_logged_once(hass, client, caplog):
    await _cancelled_change(hass, client.runtime_data.saved_rotations, RuntimeError("kaboom"))
    assert _logged(caplog, "kaboom") == [saved_rotations.__name__]
    assert "Saved rotations: a change failed" in caplog.text


async def test_a_refused_change_nobody_waits_for_is_not_logged(hass, client, caplog):
    refused = saved_rotations.SavedRotationError("not_found", "gone")
    await _cancelled_change(hass, client.runtime_data.saved_rotations, refused)
    assert _logged(caplog, "gone") == []


async def test_an_unexpected_error_in_a_change_is_logged_once_by_its_websocket_handler(hass, client, ws, caplog):
    saved = client.runtime_data.saved_rotations
    with patch.object(saved, "async_save_item", side_effect=RuntimeError("kaboom")):
        assert await ws.error("save", name="New", rule="sea") == "unknown_error"
    await hass.async_block_till_done()
    assert len(_logged(caplog, "kaboom")) == 1
    assert "Saved rotations: a change failed" not in caplog.text
    assert not saved.follow_lock.locked()


async def test_a_change_that_failed_as_its_caller_was_cancelled_is_logged_once(hass, client, caplog):
    # The change ends first, but the caller is cancelled before it reads the result.
    saved = client.runtime_data.saved_rotations
    started = asyncio.Event()
    caller = None

    async def operation(_saved):
        started.set()
        await asyncio.sleep(0)
        asyncio.current_task().add_done_callback(lambda _task: caller.cancel())
        raise RuntimeError("kaboom")

    caller = asyncio.ensure_future(saved_rotations._to_completion(hass, saved, operation))
    await asyncio.wait_for(started.wait(), 5)
    with pytest.raises(asyncio.CancelledError):
        await caller
    await asyncio.sleep(0)
    assert _logged(caplog, "kaboom") == [saved_rotations.__name__]


# -- Astra review, round 3 ----------------------------------------------------


async def test_a_queued_save_keeps_a_same_rule_switch_made_while_it_waited(hass, client, ws):
    # Save is pressed on Living (on Xmas, "festive") and waits for follow_lock;
    # meanwhile another dashboard switches Living to Twin (also "festive").
    # The Save must not take Living off Twin.
    (living, hall), xmas = await _linked_pair(hass, client, ws)
    saved = client.runtime_data.saved_rotations
    try:
        a = living.runtime_data.frame
        twin = (await ws.full("save", name="Twin", rule="festive"))["id"]
        lock = _signal_lock(saved)
        await lock.acquire()
        try:
            await _send(ws, 901, "save", name="Same", rule="festive", overwrite=False, entry_id=living.entry_id)
            await asyncio.wait_for(lock.waiting.wait(), 5)  # the Save is queued
            assert await a.set_rule("festive", link=twin) is None
        finally:
            lock.release()
        reply = await asyncio.wait_for(ws._ws.receive_json(), 5)

        assert reply["success"], reply
        assert reply["result"]["failed"] == [{"title": "Living", "error": CHANGED_MEANWHILE}]
        assert a.saved_link()["id"] == twin
    finally:
        await _unload(hass, living, hall)


async def test_a_save_authorizes_the_origin_under_the_store_lock(
    hass, client, players_ws, hass_ws_client, hass_read_only_user, hass_read_only_access_token
):
    # A rename holds the store lock; the user's Save from Living waits for it
    # and meanwhile the user loses control of Living. Nothing is saved.
    ws = players_ws
    (living, hall), xmas = await _linked_pair(hass, client, ws)
    saved = client.runtime_data.saved_rotations
    try:
        set_entity_policy(hass_read_only_user, {"entities": {"entity_ids": {_media_player(hass, living): True}}})
        user = await hass_ws_client(hass, hass_read_only_access_token)
        store = _signal_lock(saved, "_lock")
        await store.acquire()
        try:
            await user.send_json(
                {
                    "id": 902,
                    "type": f"{DOMAIN}/saved_rotations/save",
                    "name": "Same",
                    "rule": "festive",
                    "entry_id": living.entry_id,
                }
            )
            await asyncio.wait_for(store.waiting.wait(), 5)  # waiting for the store
            set_entity_policy(hass_read_only_user, {"entities": {"entity_ids": {_media_player(hass, hall): True}}})
        finally:
            store.release()
        reply = await asyncio.wait_for(user.receive_json(), 5)

        assert not reply["success"] and reply["error"]["code"] == "unauthorized", reply
        assert [item["name"] for item in saved.list()] == ["Xmas"]
    finally:
        await _unload(hass, living, hall)


async def test_a_save_links_the_live_origin_after_a_reload_while_the_store_was_busy(hass, client, ws):
    (living, hall), xmas = await _linked_pair(hass, client, ws)
    saved = client.runtime_data.saved_rotations
    try:
        old = living.runtime_data.frame
        store = _signal_lock(saved, "_lock")
        await store.acquire()
        try:
            await _send(ws, 903, "save", name="Same", rule="festive", overwrite=False, entry_id=living.entry_id)
            await asyncio.wait_for(store.waiting.wait(), 5)  # waiting for the store
            new = await _reload_frame(hass, living)  # same rule and link, from its database
            assert new is not old and new.rule() == "festive" and new.saved_link()["id"] == xmas
        finally:
            store.release()
        reply = await asyncio.wait_for(ws._ws.receive_json(), 5)

        assert reply["success"], reply
        assert reply["result"]["failed"] == []
        assert new.saved_link()["id"] == reply["result"]["id"]
    finally:
        await _unload(hass, living, hall)


async def test_duplicate_id_repair_never_takes_an_id_a_discarded_row_owned(hass, http, hass_storage):
    dup = "d" * 32
    data = {
        "rotations": [
            {"id": dup, "name": "First", "rule": "a"},
            {"id": _v1_id("Second"), "name": "Broken", "rule": 3},  # unreadable: dropped
            {"id": dup, "name": "Second", "rule": "b"},
            {"id": _v1_id("Idless"), "name": "FIRST", "rule": "again"},  # duplicate name: dropped
            {"name": "Idless", "rule": "i"},
        ]
    }
    hass_storage[STORE_KEY] = {"version": 2, "key": STORE_KEY, "data": data}

    async def load():
        entry = await _setup(hass, _client_entry())
        ids = {item["name"]: item["id"] for item in entry.runtime_data.saved_rotations.list()}
        await _unload(hass, entry)
        return ids

    first = await load()
    assert first == await load(), "stable across loads"
    assert set(first) == {"First", "Second", "Idless"}
    assert first["First"] == dup
    assert first["Second"] not in {dup, _v1_id("Second")}
    assert first["Idless"] != _v1_id("Idless")
    assert len(set(first.values())) == 3


async def test_an_id_given_on_load_is_written_only_after_a_backup(hass, http, hass_storage, hass_ws_client):
    from pathlib import Path

    hass_storage[STORE_KEY] = {
        "version": 2,
        "key": STORE_KEY,
        "data": {"rotations": [{"id": "a" * 32, "name": "Has", "rule": "x"}, {"name": "Lacks", "rule": "y"}]},
    }
    entry = await _setup(hass, _client_entry())
    try:
        ws = _Ws(await hass_ws_client(hass))
        await ws.ok("save", name="New", rule="z")
        backups = list(Path(hass.config.path(".storage")).glob(f"{STORE_KEY}.corrupt-*"))
        assert len(backups) == 1, "the file was backed up before its ids were written"
        stored = {item["name"]: item["id"] for item in hass_storage[STORE_KEY]["data"]["rotations"]}
        assert stored["Lacks"] == _v1_id("Lacks")
    finally:
        await _unload(hass, entry)


# -- the origin frame after the store write (review points 2 and 3) -----------

OLD, NEW = "festive", "festive, sea"
ORIGIN_UNLOADED = {"title": "Living", "error": "The frame was unloaded"}
ORIGIN_NOT_PERMITTED = {"title": "Living", "error": "Not permitted"}
ORIGIN_CHANGED = {"title": "Living", "error": CHANGED_MEANWHILE}


async def _origin_on_new_rule(hass, client, ws):
    """Living and Hall on Xmas (OLD); Living then plays NEW, shown as "Xmas (edited)"."""
    (living, hall), xmas = await _linked_pair(hass, client, ws)
    assert await living.runtime_data.frame.set_rule(NEW, link="keep") is None
    return living, hall, xmas


def _press(ws, command: str, xmas: str, entry, **save):
    """Send Update, or a Save from ``entry`` (by default NEW over "Xmas"). The reply is not read.

    Message id 801: do not use ``ws.call`` and the like on this socket afterwards.
    """
    if command == "update":
        return _send(ws, 801, "update", saved_id=xmas, entry_id=entry.entry_id)
    payload = {"name": "Xmas", "rule": NEW, "overwrite": True, "entry_id": entry.entry_id, **save}
    return _send(ws, 801, "save", **payload)


async def _during_the_write(client, ws, press, meanwhile):
    """Send ``press``, run ``meanwhile()`` while the store write is held, and return the reply."""
    entered, release = _hold_store(client.runtime_data.saved_rotations)
    await press
    await asyncio.wait_for(entered.wait(), 5)
    try:
        await meanwhile()
    finally:
        release.set()
    return await asyncio.wait_for(ws._ws.receive_json(), 5)


@contextmanager
def _held_load():
    """Hold Living's next load until ``go`` is set; ``loading`` is set when it waits."""
    from custom_components.frame_curator.frame_runtime import FrameRuntime

    loading, go = asyncio.Event(), asyncio.Event()
    real = FrameRuntime.async_load

    async def held(self):
        loading.set()
        await go.wait()
        return await real(self)

    with patch.object(FrameRuntime, "async_load", held), patch(
        f"{PKG}.api.SamsungFrameClient", return_value=_tv("living.local")
    ):
        try:
            yield loading, go
        finally:
            go.set()


@pytest.mark.parametrize("command", ["update", "save"])
async def test_an_origin_reloaded_during_the_write_is_linked(hass, client, ws, command):
    living, hall, xmas = await _origin_on_new_rule(hass, client, ws)
    try:
        old = living.runtime_data.frame
        # Save: under a new name, so the link must really move.
        press = _press(ws, command, xmas, living, name="Sea", overwrite=False)
        reply = await _during_the_write(client, ws, press, lambda: _reload_frame(hass, living))
        new = living.runtime_data.frame

        assert reply["success"], reply
        result = reply["result"]
        assert result["failed"] == []
        assert new is not old and new.rule() == NEW
        assert new.stored_link() == result["id"]
        assert (result["id"] == xmas) is (command == "update")
        assert result["followed"] == (["Hall"] if command == "update" else [])
    finally:
        await _unload(hass, living, hall)


@pytest.mark.parametrize(
    ("command", "reload"),
    [("update", False), ("save", False), ("save", True)],
    ids=["update", "save", "save-reloaded"],
)
async def test_an_origin_the_user_lost_control_of_during_the_write_is_not_linked(
    hass, client, players_ws, hass_ws_client, hass_read_only_user, hass_read_only_access_token, command, reload
):
    living, hall, xmas = await _origin_on_new_rule(hass, client, players_ws)
    try:
        set_entity_policy(hass_read_only_user, {"entities": {"entity_ids": {_media_player(hass, living): True}}})
        user = _Ws(await hass_ws_client(hass, hass_read_only_access_token))

        async def lose_control():
            if reload:
                await _reload_frame(hass, living)
            set_entity_policy(hass_read_only_user, {"entities": {"entity_ids": {}}})

        # Save: under a new name, so a link written all the same would show.
        press = _press(user, command, xmas, living, name="Sea", overwrite=False)
        reply = await _during_the_write(client, user, press, lose_control)
        frame = living.runtime_data.frame

        assert reply["success"], reply  # the change is saved, so nothing is raised
        result = reply["result"]
        hall_too = [{"title": "Hall", "error": "Not permitted"}] if command == "update" else []
        assert result["failed"] == [ORIGIN_NOT_PERMITTED, *hall_too]
        assert result["followed"] == []
        assert frame.rule() == NEW and frame.stored_link() == xmas
        assert client.runtime_data.saved_rotations.get(result["id"])["rule"] == NEW
    finally:
        await _unload(hass, living, hall)


async def test_a_save_links_an_origin_that_was_reloading_when_the_change_was_checked(hass, client, ws):
    (living, hall), xmas = await _linked_pair(hass, client, ws)
    saved = client.runtime_data.saved_rotations
    try:
        store = _signal_lock(saved, "_lock")
        await store.acquire()
        entered, release = _hold_store(saved)
        try:
            with _held_load() as (loading, go):
                try:
                    await _send(ws, 801, "save", name="Same", rule=OLD, entry_id=living.entry_id)
                    await asyncio.wait_for(store.waiting.wait(), 5)  # pressed while loaded; waits for the store
                    reload = asyncio.ensure_future(hass.config_entries.async_reload(living.entry_id))
                    await asyncio.wait_for(loading.wait(), 10)
                finally:
                    store.release()
                await asyncio.wait_for(entered.wait(), 5)  # checked while Living was not loaded
                go.set()
                assert await asyncio.wait_for(reload, 10)
        finally:
            release.set()
        reply = await asyncio.wait_for(ws._ws.receive_json(), 5)

        assert reply["success"], reply
        assert reply["result"]["failed"] == []
        assert living.runtime_data.frame.stored_link() == reply["result"]["id"] != xmas
    finally:
        await _unload(hass, living, hall)


@pytest.mark.parametrize("command", ["update", "save"])
async def test_an_origin_still_reloading_when_the_write_ends_is_reported_at_once(hass, client, ws, command):
    living, hall, xmas = await _origin_on_new_rule(hass, client, ws)
    try:
        with _held_load() as (loading, go):
            reload = None

            async def start_reload():
                nonlocal reload
                reload = asyncio.ensure_future(hass.config_entries.async_reload(living.entry_id))
                await asyncio.wait_for(loading.wait(), 10)

            reply = await _during_the_write(client, ws, _press(ws, command, xmas, living), start_reload)
            assert not reload.done(), "the reply did not wait for the reload"
            go.set()
            assert await asyncio.wait_for(reload, 10)

        assert reply["success"], reply
        assert reply["result"]["failed"] == [ORIGIN_UNLOADED]
        assert reply["result"]["followed"] == ["Hall"]
    finally:
        await _unload(hass, living, hall)


@pytest.mark.parametrize("command", ["update", "save"])
@pytest.mark.parametrize("how", ["unload", "remove"])
async def test_an_origin_unloaded_during_the_write_is_reported_once(hass, client, ws, command, how):
    living, hall, xmas = await _origin_on_new_rule(hass, client, ws)
    try:
        async def gone():
            assert await getattr(hass.config_entries, f"async_{how}")(living.entry_id)

        reply = await _during_the_write(client, ws, _press(ws, command, xmas, living), gone)

        assert reply["success"], reply
        assert reply["result"]["failed"] == [ORIGIN_UNLOADED]
        assert reply["result"]["followed"] == ["Hall"]
    finally:
        await _unload(hass, living, hall)


@pytest.mark.parametrize("command", ["update", "save"])
@pytest.mark.parametrize("link", ["auto", "keep"])
async def test_an_origin_back_on_the_old_rule_during_the_write_follows(hass, client, ws, command, link):
    living, hall, xmas = await _origin_on_new_rule(hass, client, ws)
    try:
        a = living.runtime_data.frame

        async def meanwhile():
            assert await a.set_rule(OLD, link=link) is None

        reply = await _during_the_write(client, ws, _press(ws, command, xmas, living), meanwhile)

        assert reply["success"], reply
        assert reply["result"]["failed"] == []
        assert reply["result"]["followed"] == ["Living", "Hall"]
        assert a.rule() == NEW
        assert a.saved_link() == {"id": xmas, "name": "Xmas", "edited": False}
    finally:
        await _unload(hass, living, hall)


@pytest.mark.parametrize("command", ["update", "save"])
async def test_an_origin_that_cannot_follow_reports_the_follow_error(hass, client, ws, command, caplog):
    living, hall, xmas = await _origin_on_new_rule(hass, client, ws)
    try:
        a = living.runtime_data.frame

        async def living_members(rule, *, toggle=None):
            return ([], "Living has none") if rule == NEW else (["a.jpg"], None)

        async def meanwhile():
            a._members = living_members
            assert await a.set_rule(OLD, link="keep") is None

        reply = await _during_the_write(client, ws, _press(ws, command, xmas, living), meanwhile)

        assert reply["success"], reply
        assert reply["result"]["failed"] == [{"title": "Living", "error": "Living has none"}]
        assert reply["result"]["followed"] == ["Hall"]
        assert a.rule() == OLD and a.saved_link()["edited"] is True
        assert "Living did not follow the saved rotation: Living has none" in caplog.text
    finally:
        await _unload(hass, living, hall)


@pytest.mark.parametrize("command", ["update", "save"])
async def test_a_reloaded_origin_back_on_the_old_rule_follows(hass, client, ws, command):
    living, hall, xmas = await _origin_on_new_rule(hass, client, ws)
    try:
        async def meanwhile():
            new = await _reload_frame(hass, living)
            assert await new.set_rule(OLD, link="keep") is None

        reply = await _during_the_write(client, ws, _press(ws, command, xmas, living), meanwhile)
        new = living.runtime_data.frame

        assert reply["success"], reply
        assert reply["result"]["failed"] == []
        assert reply["result"]["followed"] == ["Living", "Hall"]
        assert new.rule() == NEW and new.saved_link() == {"id": xmas, "name": "Xmas", "edited": False}
    finally:
        await _unload(hass, living, hall)


@pytest.mark.parametrize("command", ["update", "save"])
async def test_a_followed_origin_keeps_the_failure_of_another_frame_with_its_title(hass, client, ws, command):
    living, hall, xmas = await _origin_on_new_rule(hass, client, ws)
    try:
        a, b = living.runtime_data.frame, hall.runtime_data.frame
        hass.config_entries.async_update_entry(hall, title="Living")
        await hass.async_block_till_done()

        async def other_members(rule, *, toggle=None):
            return ([], "The other has none") if rule == NEW else (["a.jpg"], None)

        b._members = other_members

        async def meanwhile():
            assert await a.set_rule(OLD, link="keep") is None

        reply = await _during_the_write(client, ws, _press(ws, command, xmas, living), meanwhile)

        assert reply["success"], reply
        assert reply["result"]["followed"] == ["Living"]
        assert reply["result"]["failed"] == [{"title": "Living", "error": "The other has none"}]
        assert a.rule() == NEW and b.rule() == OLD
    finally:
        await _unload(hass, living, hall)


@pytest.mark.parametrize(
    ("command", "save", "link"),
    [
        ("update", {}, "twin"), ("save", {}, "twin"),  # the old rule text, on another rotation
        ("update", {}, ""), ("save", {}, ""),  # the old rule text, on no rotation
        ("save", {"follow_origin": False}, "keep"),  # the editor keeps its frame's rule
        ("save", {"name": "Sea", "overwrite": False}, "keep"),  # a new name: there is no old rule
    ],
    ids=["update-other", "save-other", "update-none", "save-none", "save-no-follow", "save-new-name"],
)
async def test_an_origin_that_changed_otherwise_during_the_write_is_left_alone(
    hass, client, ws, command, save, link
):
    living, hall, xmas = await _origin_on_new_rule(hass, client, ws)
    try:
        a = living.runtime_data.frame
        twin = (await ws.full("save", name="Twin", rule=OLD))["id"]
        wanted = {"twin": twin, "keep": xmas}.get(link, link)

        async def meanwhile():
            assert await a.set_rule(OLD, link=twin if link == "twin" else link) is None

        reply = await _during_the_write(client, ws, _press(ws, command, xmas, living, **save), meanwhile)

        assert reply["success"], reply
        assert reply["result"]["failed"] == [ORIGIN_CHANGED]
        assert reply["result"]["followed"] == ([] if "name" in save else ["Hall"])
        assert a.rule() == OLD and a.stored_link() == wanted
    finally:
        await _unload(hass, living, hall)


async def test_an_origin_moved_to_another_rotation_with_the_new_rule_is_left_alone(hass, client, ws):
    living, hall, xmas = await _origin_on_new_rule(hass, client, ws)
    try:
        a = living.runtime_data.frame
        twin = (await ws.full("save", name="Twin", rule=NEW))["id"]

        async def meanwhile():
            assert await a.set_rule(NEW, link=twin) is None

        reply = await _during_the_write(client, ws, _press(ws, "update", xmas, living), meanwhile)

        assert reply["success"], reply
        assert reply["result"]["failed"] == [ORIGIN_CHANGED]
        assert reply["result"]["followed"] == ["Hall"]
        assert a.rule() == NEW and a.stored_link() == twin
    finally:
        await _unload(hass, living, hall)


async def test_an_overwrite_with_the_same_rule_reports_a_failed_link_and_follows_nobody(hass, client, ws):
    (living, hall), _xmas = await _linked_pair(hass, client, ws)
    try:
        with _fail_link_on(living.runtime_data.frame):
            reply = await ws.full("save", name="Xmas", rule=OLD, overwrite=True, entry_id=living.entry_id)
        assert reply["failed"] == [{"title": "Living", "error": "Cannot save the link: disk I/O error"}]
        assert reply["followed"] == []
    finally:
        await _unload(hass, living, hall)
