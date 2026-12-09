"""3.4.0: saved rotations, one store per Home Assistant, shared by its frames.

The library entry (primary or client) is set up for real; the card talks to
it over the ``frame_curator/saved_rotations/*`` websocket commands.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from homeassistant.config_entries import ConfigEntryState
from homeassistant.setup import async_setup_component
from pytest_homeassistant_custom_component.common import MockConfigEntry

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

    async def ok(self, command: str, **payload):
        reply = await self.call(command, **payload)
        assert reply["success"], reply
        return reply["result"]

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

    assert hass_storage[STORE_KEY]["version"] == 1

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
    stored = hass_storage[STORE_KEY]["data"]
    assert stored == {"rotations": [{"name": "Family", "rule": "family"}]}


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
        assert "skipped unreadable entries" in caplog.text
        assert "dropped on the next change" in caplog.text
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
    saved = await ws.ok("save", name="Keep me", rule=LONG_RULE)
    assert await hass.config_entries.async_remove(old.entry_id)
    await hass.async_block_till_done()
    assert library_runtime(hass) is None
    assert hass_storage[STORE_KEY]["data"] == {"rotations": saved}

    new = await _setup(hass, _entry(second))
    try:
        assert new.entry_id != old.entry_id
        assert new.runtime_data.role == second
        assert await ws.ok("list") == saved
        assert await ws.ok("save", name="After", rule="hill") == [
            {"name": "After", "rule": "hill"},
            {"name": "Keep me", "rule": LONG_RULE},
        ]
    finally:
        await _unload(hass, new)


def test_store_key_has_no_entry_id():
    assert saved_rotations.STORAGE_KEY == f"{DOMAIN}.saved_rotations"
