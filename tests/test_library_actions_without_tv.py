"""The library's own actions work on the primary without a loaded TV.

Real library setup, real files and database; only the AI and the TV setup
that is meant to fail are faked.
"""

import sqlite3
import sys
from contextlib import closing, suppress
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from homeassistant.components import persistent_notification
from homeassistant.config_entries import ConfigEntryState
from homeassistant.exceptions import ConfigEntryAuthFailed, ServiceValidationError
from PIL import Image

import custom_components.frame_curator as integration
from custom_components.frame_curator import curator, library_runtime
from custom_components.frame_curator.api import AuthenticationRejectedError, SamsungFrameClient
from custom_components.frame_curator.const import DOMAIN
from tests.ha_helpers import MockConfigEntry
from tests.test_inbox_coordination import READY, provision_gate
from tests.test_tv_asleep import _client, _setup_patches

ACTIONS = ("process_inbox", "sync_library", "tag_untagged")
NO_TV = "No loaded Frame Curator frame entity"


@pytest.fixture
def connections(monkeypatch):
    """Record every attempt to open a TV connection, and refuse it."""
    attempts = []

    def _refuse(*args, **kwargs):
        attempts.append(args)
        raise AssertionError("a TV connection was opened")

    monkeypatch.setattr(SamsungFrameClient, "_make_tv", _refuse)
    return attempts


@pytest.fixture
def notifications(monkeypatch):
    messages = []
    monkeypatch.setattr(persistent_notification, "async_create", lambda hass, message, **kw: messages.append(message))
    return messages


async def setup_services(hass, tmp_path):
    hass.config.config_dir = str(tmp_path)
    hass.http = MagicMock(async_register_static_paths=AsyncMock())
    await integration.async_setup(hass, {})


async def setup_library(hass, tmp_path, monkeypatch, **options):
    await setup_services(hass, tmp_path)
    inbox, library = tmp_path / "inbox", tmp_path / "library"
    inbox.mkdir()
    library.mkdir()
    entry = MockConfigEntry(
        domain=DOMAIN, data={"kind": "library", "role": "primary", "internal_key": "fixture"},
        options={"ai_provider": "none", "inbox_dir": str(inbox), "library_dir": str(library), **options},
    )
    entry.add_to_hass(hass)
    # Keep the real primary setup but do not start network discovery or replication.
    monkeypatch.setattr(library_runtime, "async_at_started", lambda *_: lambda: None)
    monkeypatch.setattr(library_runtime, "_build_client", lambda *_: object())
    monkeypatch.setattr(library_runtime, "_reload_detached_frames", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(hass.config_entries, "async_forward_entry_setups", AsyncMock())
    assert await library_runtime.async_setup_library(hass, entry)
    entry.mock_state(hass, ConfigEntryState.LOADED)
    return SimpleNamespace(entry=entry, inbox=inbox, library=library, db=entry.runtime_data.primary.db_path)


def add_tv(hass, runtime):
    entry = MockConfigEntry(domain=DOMAIN, data={"kind": "frame"})
    entry.add_to_hass(hass)
    entry.runtime_data = runtime


def add_loaded_tv(hass, tmp_path, home, name):
    client = SamsungFrameClient(hass, f"{name}.local")
    client.set_db_path(str(tmp_path / f"{name}.db"))
    client.set_local_db_path(home.db)
    add_tv(hass, SimpleNamespace(client=client))


async def add_refused_tv(hass, tmp_path):
    """A TV that refuses its saved token: the real setup raises and leaves no runtime."""
    entry = MockConfigEntry(domain=DOMAIN, data={"kind": "frame", "host": "frame.local", "token": "SAVED"})
    entry.add_to_hass(hass)
    patches = _setup_patches(hass, tmp_path, _client(side_effect=AuthenticationRejectedError("rejected")))
    with patches[0], patches[1], patches[2], patches[3], patches[4], patches[5], pytest.raises(ConfigEntryAuthFailed):
        await integration.async_setup_entry(hass, entry)
    entry.mock_state(hass, ConfigEntryState.SETUP_ERROR)
    assert getattr(entry, "runtime_data", None) is None


def image(path):
    Image.new("RGB", (4, 3), "red").save(path)
    return path.read_bytes()


async def register(hass, tmp_path, home, path):
    """Add a library row, as an earlier import would have."""
    client = SamsungFrameClient(hass, "seed.local")
    client.set_db_path(str(tmp_path / "seed.db"))
    client.set_local_db_path(home.db)
    await client.async_add_local_art(str(path), "", "", 4, 3, 10)


def rows(db):
    with closing(sqlite3.connect(db)) as conn:
        return dict(conn.execute("SELECT file_path, tags FROM local_art"))


def tables(db):
    with closing(sqlite3.connect(db)) as conn:
        return {name for (name,) in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}


async def give_work(hass, tmp_path, monkeypatch, home, action):
    """Give the action real work to do, and return the check that it did it."""
    if action == "process_inbox":
        original = image(home.inbox / "new.png")

        def done():
            assert (home.library / "new.png").read_bytes() == original
            assert not list(home.inbox.iterdir())
            assert list(rows(home.db)) == [str(home.library / "new.png")]
    elif action == "sync_library":
        image(home.library / "added.png")
        await register(hass, tmp_path, home, home.library / "gone.png")

        def done():
            assert list(rows(home.db)) == [str(home.library / "added.png")]
    else:
        path = home.library / "untagged.png"
        image(path)
        await register(hass, tmp_path, home, path)
        analyzer = SimpleNamespace(analyze_image=AsyncMock(return_value={"tags": ["fixture"], "description": "Art"}))
        monkeypatch.setattr(curator.ContentCurator, "_build_analyzer", lambda _: (analyzer, "key", None))

        def done():
            assert rows(home.db) == {str(path): "fixture"}
            analyzer.analyze_image.assert_awaited_once()
    return done


async def call(hass, action, **data):
    if action == "sync_library":
        data["confirm_bulk_delete"] = True
    return await hass.services.async_call(DOMAIN, action, data, blocking=True, return_response=True)


# Breaks if an untargeted library action asks for a loaded TV again, or if the
# client can no longer open the library database without a frame database.
@pytest.mark.parametrize("tv", ["none", "refused"])
@pytest.mark.parametrize("action", ACTIONS)
async def test_library_action_needs_no_tv(hass, tmp_path, monkeypatch, connections, notifications, action, tv):
    home = await setup_library(hass, tmp_path, monkeypatch)
    if tv == "refused":
        await add_refused_tv(hass, tmp_path)
    done = await give_work(hass, tmp_path, monkeypatch, home, action)
    notifications.clear()

    assert await call(hass, action) == {"last_error": None}

    done()
    assert len(notifications) == 1
    # Breaks if the library database is opened as a frame database.
    assert "art_library" not in tables(home.db)
    assert connections == []


# Breaks if two loaded TVs make an untargeted library action ask for a target,
# or if it runs once per TV.
@pytest.mark.parametrize("action", ACTIONS)
async def test_untargeted_library_action_runs_once_with_two_tvs(
    hass, tmp_path, monkeypatch, connections, notifications, action,
):
    home = await setup_library(hass, tmp_path, monkeypatch)
    add_loaded_tv(hass, tmp_path, home, "first")
    add_loaded_tv(hass, tmp_path, home, "second")
    done = await give_work(hass, tmp_path, monkeypatch, home, action)

    assert await call(hass, action) == {"last_error": None}

    done()
    assert len(notifications) == 1
    assert "art_library" not in tables(home.db)
    assert connections == []


# Breaks if the first TV entry is taken without asking whether it is available.
@pytest.mark.parametrize("other_tv", [True, False])
async def test_untargeted_library_action_passes_over_a_retiring_tv(
    hass, tmp_path, monkeypatch, connections, notifications, other_tv,
):
    home = await setup_library(hass, tmp_path, monkeypatch)
    retiring = SimpleNamespace(library=SimpleNamespace(retiring=True))
    add_tv(hass, SimpleNamespace(client=object(), frame=retiring))
    if other_tv:
        add_loaded_tv(hass, tmp_path, home, "second")
    done = await give_work(hass, tmp_path, monkeypatch, home, "process_inbox")

    assert await call(hass, "process_inbox") == {"last_error": None}

    done()
    assert len(notifications) == 1


# Breaks if the database-only client does not carry the primary's own database
# path: the coordinated Inbox then refuses it as unavailable.
@pytest.mark.skipif(sys.platform != "linux", reason="Linux flock coordination")
async def test_coordinated_inbox_without_a_tv_leaves_the_gate_ready(
    hass, tmp_path, monkeypatch, connections, notifications,
):
    gate = provision_gate(tmp_path)
    home = await setup_library(hass, tmp_path, monkeypatch, inbox_coordination_dir=str(gate))
    done = await give_work(hass, tmp_path, monkeypatch, home, "process_inbox")

    assert await call(hass, "process_inbox") == {"last_error": None}

    done()
    assert (gate / "gate.state").read_bytes() == READY
    assert len(notifications) == 1
    assert connections == []


# Breaks if a call that names a target, however wrongly, falls back to the library.
@pytest.mark.parametrize(("target", "message"), [
    ({"entity_id": "media_player.nope"}, "Target is not a loaded Frame Curator frame entity"),
    ({"entity_id": []}, NO_TV),
    ({"device_id": "nope"}, NO_TV),
    ({"area_id": "living_room"}, NO_TV),
    ({"floor_id": "nope"}, NO_TV),
    ({"label_id": "nope"}, NO_TV),
])
async def test_a_named_target_is_resolved_as_before(hass, tmp_path, monkeypatch, target, message):
    home = await setup_library(hass, tmp_path, monkeypatch)
    image(home.inbox / "new.png")

    with pytest.raises(ServiceValidationError, match=message):
        await call(hass, "process_inbox", **target)

    assert (home.inbox / "new.png").exists()


# Breaks if a target that selects no TV counts as no target.
async def test_an_area_without_a_tv_still_needs_a_target_with_two_tvs(hass, tmp_path, monkeypatch):
    home = await setup_library(hass, tmp_path, monkeypatch)
    add_loaded_tv(hass, tmp_path, home, "first")
    add_loaded_tv(hass, tmp_path, home, "second")

    with pytest.raises(ServiceValidationError, match="A target is required"):
        await call(hass, "process_inbox", area_id="living_room")


# Breaks if purge_database gets the library actions' fallback.
@pytest.mark.parametrize(("tvs", "message"), [(0, NO_TV), (2, "A target is required")])
async def test_purge_still_needs_a_tv_and_a_target(hass, tmp_path, monkeypatch, tvs, message):
    home = await setup_library(hass, tmp_path, monkeypatch)
    for number in range(tvs):
        add_loaded_tv(hass, tmp_path, home, f"tv{number}")
    await register(hass, tmp_path, home, home.library / "kept.png")

    with pytest.raises(ServiceValidationError, match=message):
        await hass.services.async_call(DOMAIN, "purge_database", {"confirm_bulk_delete": True}, blocking=True)

    assert list(rows(home.db)) == [str(home.library / "kept.png")]


# Breaks if the fallback assumes that a library exists.
@pytest.mark.parametrize("action", ACTIONS)
async def test_without_a_library_entry_a_tv_is_still_needed(hass, tmp_path, action):
    await setup_services(hass, tmp_path)

    with pytest.raises(ServiceValidationError, match=NO_TV):
        await call(hass, action)


# Breaks if the fallback trusts a library that is unloading or not loaded.
@pytest.mark.parametrize("state", ["unloaded", "retiring"])
async def test_a_library_that_is_not_loaded_keeps_the_error(hass, tmp_path, monkeypatch, state):
    home = await setup_library(hass, tmp_path, monkeypatch)
    if state == "unloaded":
        home.entry.mock_state(hass, ConfigEntryState.NOT_LOADED)
    else:
        home.entry.runtime_data.retiring = True

    with pytest.raises(ServiceValidationError, match=NO_TV):
        await call(hass, "process_inbox")


def library_only_client(hass, path):
    client = SamsungFrameClient(hass, "")
    client.set_local_db_path(str(path))
    return client


# Breaks if a client without a frame database skips the library schema.
async def test_client_with_only_a_library_database_creates_its_schema(hass, tmp_path):
    db = tmp_path / "new" / "library.db"

    assert await library_only_client(hass, db).async_get_local_art_paths() == []

    assert "local_art" in tables(db)
    assert "art_library" not in tables(db)


# Breaks if a frame-only request is served from the library database.
async def test_client_with_only_a_library_database_ignores_a_frame_request(hass, tmp_path):
    db = tmp_path / "library.db"
    client = library_only_client(hass, db)

    await client.async_initialize_database(frame_only=True)
    with suppress(TypeError), client._get_db(frame_only=True):  # There is no frame database to open.
        pass

    assert not db.exists()
