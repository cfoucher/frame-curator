"""A Library with retired options cannot open its storage."""

import sqlite3
from contextlib import closing
from copy import deepcopy
from hashlib import sha256
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from homeassistant.config_entries import ConfigEntryState
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.exceptions import HomeAssistantError

from custom_components.frame_curator import library_runtime
from custom_components.frame_curator.const import (
    CONF_INBOX_COORDINATION_DIR,
    CONF_KIND,
    CONF_NOTIFY_TV_FAULTS,
    DB_DIR,
    DB_FILE,
    DOMAIN,
    KIND_FRAME,
)
from custom_components.frame_curator.library_db import ensure_library_schema
from custom_components.frame_curator.retired_options import retired_library_options_present
from tests.ha_helpers import MockConfigEntry
from tests.test_library_runtime import _primary

pytestmark = pytest.mark.no_library

RETIRED_KEYS = ("primary_writer_enrollment", "enrolled_frame_runtime")
RETIRED_VALUES = [True, False, None, "", 0, "garbage", {}, [], {"unexpected": 1}]


@pytest.fixture
def library_storage(hass, tmp_path, monkeypatch):
    """Keep real Library files and active SQLite sidecars in disposable directories."""
    library = tmp_path / "FrameArt" / "library"
    inbox = tmp_path / "FrameArt" / "inbox"
    gate = tmp_path / "coordination"
    cache = tmp_path / "cache"
    database = Path(hass.config.path(DB_DIR, DB_FILE))
    for root in (library, inbox, gate, database.parent):
        root.mkdir(parents=True)
    (library / "library.jpg").write_bytes(b"registered photo")
    (inbox / "inbox.jpg").write_bytes(b"waiting photo")
    (gate / "gate.lock").touch(mode=0o600)
    (gate / "gate.state").write_bytes(b"frame-curator-coordination-v1 ready\n")
    (gate / "continuity.record").write_bytes(b"legacy continuity")
    monkeypatch.setattr(library_runtime, "CACHE_DIR", cache)
    with closing(sqlite3.connect(database)) as conn:
        assert conn.execute("PRAGMA journal_mode=WAL").fetchone() == ("wal",)
        ensure_library_schema(conn)
        conn.commit()
        assert (database.parent / f"{database.name}-wal").is_file()
        assert (database.parent / f"{database.name}-shm").is_file()
        yield gate, (library, inbox, gate, database.parent, cache)


def _snapshot(roots):
    return {
        path: sha256(path.read_bytes()).digest() if path.is_file() else None
        for root in roots
        if root.exists()
        for path in (root, *root.rglob("*"))
    }


def _library_entry(hass, tmp_path, gate, options):
    entry, _, _ = _primary(tmp_path)
    entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        entry, options={**entry.options, CONF_INBOX_COORDINATION_DIR: str(gate), **options}
    )
    return entry


@pytest.mark.parametrize("key", RETIRED_KEYS)
@pytest.mark.parametrize("value", RETIRED_VALUES)
def test_presence_counts_whatever_the_value(key, value):
    assert retired_library_options_present({key: value}) == (key,)


def test_both_keys_reported_in_fixed_order():
    assert retired_library_options_present(dict.fromkeys(reversed(RETIRED_KEYS))) == RETIRED_KEYS


def test_normal_options_pass():
    assert retired_library_options_present({CONF_INBOX_COORDINATION_DIR: "/coordination"}) == ()


@pytest.mark.parametrize("key", RETIRED_KEYS)
@pytest.mark.parametrize("value", RETIRED_VALUES)
async def test_setup_refused_and_nothing_written(hass, tmp_path, library_storage, key, value):
    gate, roots = library_storage
    entry = _library_entry(hass, tmp_path, gate, {key: value})
    options = deepcopy(dict(entry.options))
    before = _snapshot(roots)

    assert not await hass.config_entries.async_setup(entry.entry_id)

    assert entry.state is ConfigEntryState.SETUP_ERROR
    assert key in entry.reason
    assert entry.options == options
    assert (entry.version, entry.minor_version) == (4, 2)
    assert _snapshot(roots) == before


async def test_reload_keeps_refusing_and_keeps_keys(hass, tmp_path, library_storage):
    gate, roots = library_storage
    entry = _library_entry(hass, tmp_path, gate, dict(zip(RETIRED_KEYS, [None, False], strict=True)))
    options = deepcopy(dict(entry.options))
    before = _snapshot(roots)

    assert not await hass.config_entries.async_setup(entry.entry_id)
    assert not await hass.config_entries.async_reload(entry.entry_id)

    assert entry.state is ConfigEntryState.SETUP_ERROR
    assert entry.options == options
    assert _snapshot(roots) == before


async def test_options_flow_never_strips_retired_keys(hass, tmp_path, library_storage):
    gate, _ = library_storage
    retired = dict(zip(RETIRED_KEYS, [None, {"invalid": 1}], strict=True))
    entry = _library_entry(hass, tmp_path, gate, retired)
    assert not await hass.config_entries.async_setup(entry.entry_id)

    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(result["flow_id"], {"next_step_id": "notifications"})
    result = await hass.config_entries.options.async_configure(result["flow_id"], {CONF_NOTIFY_TV_FAULTS: True})

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options[CONF_NOTIFY_TV_FAULTS] is True
    assert {key: entry.options[key] for key in RETIRED_KEYS} == retired
    assert not await hass.config_entries.async_reload(entry.entry_id)
    assert entry.state is ConfigEntryState.SETUP_ERROR


async def test_error_names_the_keys_and_the_doc(hass, tmp_path, library_storage, caplog):
    gate, _ = library_storage
    entry = _library_entry(hass, tmp_path, gate, dict.fromkeys(RETIRED_KEYS))

    assert not await hass.config_entries.async_setup(entry.entry_id)

    assert ', '.join(RETIRED_KEYS) in entry.reason
    assert '"Retiring Strict mode" in docs/upgrades.md' in entry.reason
    assert any(entry.reason in record.getMessage() for record in caplog.records)


async def test_normal_setup_keeps_leftover_strict_files(hass, tmp_path, library_storage, aioclient_mock):
    gate, _ = library_storage
    (gate / "gate.state").chmod(0o600)
    (gate / "gate.generation").write_bytes(b"frame-curator-generation-v1 0123456789abcdef0123456789abcdef 7\n")
    (gate / "handoff-0001.json").write_bytes(b'{"legacy":true}')
    files = ("gate.lock", "gate.state", "gate.generation", "continuity.record", "handoff-0001.json")
    before = {name: (gate / name).read_bytes() for name in files}
    entry = _library_entry(hass, tmp_path, gate, {})
    aioclient_mock.get(library_runtime.loopback_url(hass) + "/api/frame_curator/share/library", status=304)

    assert await hass.config_entries.async_setup(entry.entry_id), entry.reason
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED
    assert entry.runtime_data.primary.inbox_coordination is not None
    assert {name: (gate / name).read_bytes() for name in files} == before


async def test_retirement_does_not_override_a_producer_hold(hass, tmp_path, library_storage, aioclient_mock):
    gate, (library_dir, inbox_dir, *_) = library_storage
    state = gate / "gate.state"
    hold = b"frame-curator-coordination-v1 producer-hold\n"
    state.write_bytes(hold)
    state.chmod(0o600)
    entry = _library_entry(hass, tmp_path, gate, dict.fromkeys(RETIRED_KEYS, True))
    aioclient_mock.get(library_runtime.loopback_url(hass) + "/api/frame_curator/share/library", status=304)

    assert not await hass.config_entries.async_setup(entry.entry_id)
    assert entry.state is ConfigEntryState.SETUP_ERROR
    hass.config_entries.async_update_entry(entry, options={k: v for k, v in entry.options.items() if k not in RETIRED_KEYS})
    assert await hass.config_entries.async_reload(entry.entry_id), entry.reason
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED

    before = _snapshot((library_dir, inbox_dir))
    for action in ("process_inbox", "sync_library"):
        with pytest.raises(HomeAssistantError, match="producer-hold"):
            await hass.services.async_call(DOMAIN, action, {}, blocking=True)
    assert _snapshot((library_dir, inbox_dir)) == before
    assert state.read_bytes() == hold


async def test_frame_waits_when_its_library_was_refused(hass, tmp_path, library_storage, monkeypatch):
    gate, _ = library_storage
    library = _library_entry(hass, tmp_path, gate, {RETIRED_KEYS[0]: True})
    start_frame = AsyncMock(side_effect=AssertionError("A Frame must not reach TV setup until the Library loads"))
    monkeypatch.setattr("custom_components.frame_curator._async_setup_frame", start_frame)

    assert not await hass.config_entries.async_setup(library.entry_id)
    frame = MockConfigEntry(domain=DOMAIN, version=4, data={CONF_KIND: KIND_FRAME, "host": "192.0.2.1"})
    frame.add_to_hass(hass)
    assert not await hass.config_entries.async_setup(frame.entry_id)

    assert library.state is ConfigEntryState.SETUP_ERROR
    assert frame.state is ConfigEntryState.SETUP_RETRY
    assert frame.reason == "library entry not loaded"
    start_frame.assert_not_awaited()
