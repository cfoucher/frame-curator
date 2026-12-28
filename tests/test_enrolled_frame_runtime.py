"""Enrolled Frame attachment and local storage with synthetic transport."""

import asyncio
import hashlib
import io
import json
import sqlite3
import threading
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from homeassistant import config_entries
from homeassistant.components.media_player import BrowseError
from homeassistant.const import EVENT_HOMEASSISTANT_STOP
from homeassistant.core import CoreState, callback
from homeassistant.exceptions import ConfigEntryError, ConfigEntryNotReady
from homeassistant.helpers.entity_platform import async_get_platforms
from homeassistant.helpers.start import async_at_started
from PIL import Image

from custom_components.frame_curator import api, async_setup_entry, frame_store, roles, saved_rotations, thumbs
from custom_components.frame_curator import library_runtime as setup
from custom_components.frame_curator import sync as sync_module
from custom_components.frame_curator.const import AI_PROVIDER_NONE, CONF_AI_PROVIDER, DOMAIN
from custom_components.frame_curator.database import entry_database_path
from custom_components.frame_curator.media_source import ArtLibraryMediaSource
from custom_components.frame_curator.playlist import Playlist
from custom_components.frame_curator.primary_writer import WriterBlocked
from custom_components.frame_curator.share_auth import keys_to_options, new_key
from custom_components.frame_curator.verified_artwork import get_verified_artwork
from tests import test_primary_writer as primary_tests
from tests.ha_helpers import MockConfigEntry
from tests.test_mount_safety import _mountinfo

enrolled_fixture = primary_tests.enrolled_fixture
pytestmark = primary_tests.pytestmark
OPTION = "enrolled_frame_runtime"
SOURCE = "http://127.0.0.1:8123/api/frame_curator/share"


def _frame(hass, data=None):
    entry = MockConfigEntry(
        domain=DOMAIN, version=4, minor_version=2, title="Synthetic Frame",
        data={"kind": "frame", "host": "192.0.2.15", **(data or {})},
    )
    entry.add_to_hass(hass)
    return entry


def _enable(hass, fixture):
    storage, entry, _original, _token = fixture
    store = Path(hass.config.path(".storage", "frame_curator.saved_rotations"))
    store.parent.mkdir(exist_ok=True)
    secret, key = new_key("Synthetic loopback", internal=True)
    hass.config_entries.async_update_entry(
        entry, data={**entry.data, "internal_key": secret},
        options={**entry.options, OPTION: True, "client_keys": keys_to_options([key])},
    )
    return storage, entry, store


def _start_sync(entry):
    # The combined writer fixture disables the HA start callback so these
    # Frame-specific cases do not also start guarded metadata and exports.
    runtime = entry.runtime_data
    runtime.sync.async_start()
    return runtime


@pytest.fixture
def synthetic(monkeypatch):
    async def offline(*args):
        raise ConnectionError("Synthetic sleeping Frame")

    monkeypatch.setattr(api.SamsungFrameClient, "async_connect_and_pair", offline)
    monkeypatch.setattr("custom_components.frame_curator.TV_PROBE_SECONDS", 0)
    offer = AsyncMock()
    monkeypatch.setattr(setup, "async_offer_tvs", offer)
    return offer


async def test_normal_frame_sync_browse_and_saved_rotation(
    hass, enrolled_fixture, synthetic, aioclient_mock, hass_client,
):
    storage, entry, store = _enable(hass, enrolled_fixture)
    store.write_text(json.dumps({
        "version": 2, "minor_version": 1, "key": store.name,
        "data": {"rotations": [{"id": "stable", "name": "Kept", "rule": "blue"}]},
    }))
    original = (storage.library / "art.png").read_bytes()
    thumb = io.BytesIO()
    Image.new("RGB", (4, 4), "blue").save(thumb, "JPEG")
    aioclient_mock.get(f"{SOURCE}/library", json={
        "epoch": "synthetic", "revision": 3, "full": True,
        "rows": [{
            "name": "art.png", "tags": "blue", "revision": 3,
            "file_size": len(original), "sha256": hashlib.sha256(original).hexdigest(),
        }],
        "deleted": [],
    })
    aioclient_mock.get(f"{SOURCE}/image/art.png", content=original)
    aioclient_mock.get(f"{SOURCE}/thumb/art.png", content=thumb.getvalue(), headers={"Content-Type": "image/jpeg"})
    protected = [storage.db, storage.generation, storage.state]
    before = [path.read_bytes() for path in protected]

    assert await hass.config_entries.async_setup(entry.entry_id), entry.reason
    frame_entry = _frame(hass)
    assert await hass.config_entries.async_setup(frame_entry.entry_id)
    runtime = _start_sync(entry)
    await runtime.sync.run()
    assert frame_entry.runtime_data.frame.library is runtime
    assert runtime.frames[frame_entry.entry_id] is frame_entry.runtime_data.frame
    assert runtime.saved_rotations.get("stable") == {"id": "stable", "name": "Kept", "rule": "blue"}
    reply = await hass.services.async_call(
        DOMAIN, "set_rule", {"rule": "blue", "saved_link": "stable"},
        blocking=True, return_response=True,
    )
    assert reply == {"error": None, "count": 1}
    await runtime.sync.run()
    assert runtime.cache.path("art.png").read_bytes() == original
    await runtime.saved_rotations.async_rename("Kept", "Renamed")
    assert json.loads(store.read_text())["data"]["rotations"][0]["name"] == "Renamed"
    assert frame_entry.runtime_data.frame.saved_link()["id"] == "stable"
    media = await ArtLibraryMediaSource(hass).async_browse_media(SimpleNamespace(identifier=None))
    assert [child.identifier for child in media.children] == ["art.png"]
    client = await hass_client()
    async with client.get(media.children[0].thumbnail) as response:
        assert response.status == 200
        assert await response.read() == thumb.getvalue()
    assert not runtime.cache.thumb_dir.exists()
    assert [path.read_bytes() for path in protected] == before


async def test_browse_stays_read_only_after_replica_disappears(hass, enrolled_fixture, synthetic, aioclient_mock):
    storage, entry, _store = _enable(hass, enrolled_fixture)
    aioclient_mock.get(f"{SOURCE}/library", status=304)
    assert await hass.config_entries.async_setup(entry.entry_id), entry.reason
    await entry.runtime_data.sync.async_stop()
    storage.replica.unlink()
    with pytest.raises(BrowseError, match="replica is unavailable"):
        await ArtLibraryMediaSource(hass).async_browse_media(SimpleNamespace(identifier=None))
    assert not storage.replica.exists()


async def test_local_thumbnail_never_renders_via_loopback_share(
    hass, enrolled_fixture, synthetic, hass_client, tmp_path,
):
    storage, entry, _store = _enable(hass, enrolled_fixture)
    thumbs = tmp_path / "thumbs"
    thumbs.mkdir(mode=0o700)
    hass.config_entries.async_update_entry(entry, options={**entry.options, "thumbs_dir": str(thumbs)})
    assert await hass.config_entries.async_setup(entry.entry_id), entry.reason
    client = await hass_client()
    entry.runtime_data.client._base = str(client.make_url("/api/frame_curator/share"))
    local = "/api/frame_curator/local/thumb/known.png"
    public = "/api/frame_curator/share/thumb/known.png"
    before = [path.read_bytes() for path in (storage.db, storage.generation, storage.state)]

    async with client.get(local) as response:
        assert response.status == 502
    headers = {"Authorization": f"Bearer {entry.data['internal_key']}"}
    async with client.get(public, headers=headers, params={"published_only": "1"}) as response:
        assert response.status == 503
    assert not list(thumbs.iterdir())
    assert [path.read_bytes() for path in (storage.db, storage.generation, storage.state)] == before

    async with client.get(public, headers=headers) as response:
        assert response.status == 200
        published = await response.read()
    assert len(list(thumbs.iterdir())) == 1
    generation = storage.generation.read_bytes()
    assert generation == primary_tests._generation(8)

    async with client.get(local) as response:
        assert response.status == 200
        assert await response.read() == published
    assert storage.generation.read_bytes() == generation
    assert not entry.runtime_data.cache.thumb_dir.exists()


async def test_frame_setup_refuses_restore_check_below_the_saved_store(
    hass, enrolled_fixture, synthetic, aioclient_mock,
):
    storage, entry, store = _enable(hass, enrolled_fixture)
    check = store.parent / "restore-check"
    check.mkdir(mode=0o700)
    enrollment = {
        **storage.enrollment,
        "restore_check_dir": str(check),
        "pins": {**storage.enrollment["pins"], "restore_check_dir": primary_tests._pin(check)},
    }
    hass.config_entries.async_update_entry(
        entry, options={**entry.options, primary_tests.ENROLLMENT: enrollment},
    )

    assert not await hass.config_entries.async_setup(entry.entry_id)
    assert "overlaps protected storage" in entry.reason
    assert not storage.replica.exists()
    assert storage.part.read_bytes() == b"unfinished"
    assert storage.generation.read_bytes() == primary_tests._generation(7)
    assert not list(check.iterdir())
    assert aioclient_mock.call_count == 0


async def test_frame_setup_refuses_mount_with_control_byte_in_nonroot_path(
    hass, enrolled_fixture, synthetic, aioclient_mock, monkeypatch,
):
    storage, entry, _store = _enable(hass, enrolled_fixture)
    mount_id = str(primary_tests._pin(storage.db.parent)[0]).encode("ascii")
    rows = Path("/proc/self/mountinfo").read_bytes().splitlines(keepends=True)
    for index, row in enumerate(rows):
        if row.startswith(mount_id + b" "):
            fields = row.split(b" ", 5)
            fields[3] = b"/\vnonroot"
            rows[index] = b" ".join(fields)
            break
    else:
        pytest.fail("Fixture's ext4 record was not found")
    _mountinfo(monkeypatch, b"".join(rows))

    assert not await hass.config_entries.async_setup(entry.entry_id)
    assert "uses a bind mount" in entry.reason
    assert not storage.replica.exists()
    assert storage.part.read_bytes() == b"unfinished"
    assert storage.generation.read_bytes() == primary_tests._generation(7)
    assert aioclient_mock.call_count == 0


async def test_frame_start_keeps_guarded_metadata_and_pinned_backup(
    hass, enrolled_fixture, synthetic, aioclient_mock, tmp_path, monkeypatch,
):
    storage, entry, _store = _enable(hass, enrolled_fixture)
    thumbs = tmp_path / "thumbs"
    export = tmp_path / "export"
    check = tmp_path / "restore-check"
    for output in (thumbs, export, check):
        output.mkdir(mode=0o700)
    enrollment = {
        **storage.enrollment,
        "restore_check_dir": str(check),
        "pins": {
            **storage.enrollment["pins"],
            "export_dir": primary_tests._pin(export),
            "restore_check_dir": primary_tests._pin(check),
        },
        "coverage_version": 1,
    }
    hass.config_entries.async_update_entry(entry, options={
        **entry.options, primary_tests.ENROLLMENT: enrollment, "thumbs_dir": str(thumbs),
        "export_dir": str(export), CONF_AI_PROVIDER: AI_PROVIDER_NONE,
    })
    aioclient_mock.get(f"{SOURCE}/library", status=304)
    monkeypatch.setattr(setup, "async_at_started", async_at_started)
    backfilled = asyncio.Event()
    backfill = setup.async_backfill

    async def observe_backfill(*args):
        await backfill(*args)
        backfilled.set()

    monkeypatch.setattr(setup, "async_backfill", observe_backfill)
    assert await hass.config_entries.async_setup(entry.entry_id), entry.reason

    await asyncio.wait_for(backfilled.wait(), 15)
    assert synthetic.await_count == 1
    assert storage.replica.exists()
    assert len(list(thumbs.iterdir())) == 2
    assert entry.runtime_data.focus.status.state == "disabled"
    assert storage.generation.read_bytes() == primary_tests._generation(10)
    await hass.services.async_call(DOMAIN, "export_now", {}, blocking=True, return_response=True)
    backup = json.loads((export / "library.json").read_bytes())
    assert sorted(row["name"] for row in backup["rows"] if row["sha256"]) == ["art.png", "known.png"]
    assert storage.generation.read_bytes() == primary_tests._generation(11)
    assert storage.state.read_bytes() == primary_tests.READY
    assert not list(check.iterdir())
    frame = _frame(hass)
    assert await hass.config_entries.async_setup(frame.entry_id), frame.reason
    assert entry.runtime_data.frames[frame.entry_id] is frame.runtime_data.frame
    assert storage.continuity.read_bytes() == primary_tests._continuity_record(11)

    exporter = entry.runtime_data.primary.exporter
    request = exporter.async_request
    requested = asyncio.Event()

    @callback
    def observe_request():
        assert storage.state.read_bytes() == primary_tests.READY
        assert primary_tests._available_elsewhere(storage.lock)
        request()
        requested.set()

    monkeypatch.setattr(exporter, "async_request", observe_request)
    cap = get_verified_artwork(hass, entry.entry_id)
    async with cap.async_read_guard() as guard:
        evidence = (await guard.async_read_exact("art.png")).artwork
    assert (await cap.async_add_specified(evidence, ["startup dispatch"])).status == "added"
    await asyncio.wait_for(requested.wait(), 5)
    assert storage.continuity.read_bytes() == primary_tests._continuity_record(12)


async def test_discovery_waits_for_admitted_library(hass, enrolled_fixture, synthetic, aioclient_mock, monkeypatch):
    _storage, entry, _store = _enable(hass, enrolled_fixture)
    aioclient_mock.get(f"{SOURCE}/library", status=304)
    probe = AsyncMock(return_value=(8002, {"device": {"duid": "synthetic", "name": "Synthetic"}}))
    monkeypatch.setattr("custom_components.frame_curator.config_flow.async_probe_device_info", probe)
    context = {"source": config_entries.SOURCE_INTEGRATION_DISCOVERY}
    refused = await hass.config_entries.flow.async_init(DOMAIN, context=context.copy(), data={"host": "192.0.2.20"})
    assert refused["reason"] == "library_required"
    assert not probe.called
    assert await hass.config_entries.async_setup(entry.entry_id), entry.reason
    offered = await hass.config_entries.flow.async_init(DOMAIN, context=context.copy(), data={"host": "192.0.2.20"})
    assert offered["step_id"] == "discovery_confirm"
    probe.assert_awaited_once_with("192.0.2.20", quiet=True)


async def test_stop_waits_for_admitted_replica_commit(
    hass, enrolled_fixture, synthetic, aioclient_mock, monkeypatch,
):
    storage, entry, _store = _enable(hass, enrolled_fixture)
    aioclient_mock.get(f"{SOURCE}/library", json={
        "epoch": "synthetic", "revision": 7, "full": True, "rows": [],
    })
    entered = threading.Event()
    release = threading.Event()
    committed = threading.Event()
    apply = sync_module._apply

    def paused_apply(*args):
        entered.set()
        assert release.wait(5)
        result = apply(*args)
        committed.set()
        return result

    monkeypatch.setattr(sync_module, "_apply", paused_apply)
    assert await hass.config_entries.async_setup(entry.entry_id), entry.reason
    frame_entry = _frame(hass)
    assert await hass.config_entries.async_setup(frame_entry.entry_id)
    runtime = _start_sync(entry)
    stop_entered = asyncio.Event()
    stop = runtime.sync.async_stop

    async def observed_stop():
        stop_entered.set()
        await stop()

    monkeypatch.setattr(runtime.sync, "async_stop", observed_stop)
    try:
        assert await asyncio.to_thread(entered.wait, 5)
        hass.bus.async_fire(EVENT_HOMEASSISTANT_STOP)
        await asyncio.wait_for(stop_entered.wait(), 5)
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(asyncio.shield(runtime.stop_task), 0.05)
        assert not committed.is_set()
    finally:
        release.set()
    await asyncio.wait_for(runtime.stop_task, 5)
    assert committed.is_set()
    assert runtime.retiring
    assert runtime.sync._stopped
    assert frame_entry.runtime_data.frame._closed
    assert await runtime.sync.run() is runtime.sync.status
    with closing(sqlite3.connect(storage.replica)) as conn:
        assert conn.execute("SELECT value FROM replica_meta WHERE key='revision'").fetchone() == ("7",)


@pytest.mark.parametrize(
    ("fault", "reason"), [
        ("replica-link", "unsafe file"),
        ("replica-journal", "unsafe file"),
        ("replica-wal", "offline SQLite recovery"),
        ("cache-link", "unsafe file"),
        ("cache-root", "overlaps protected storage"),
        ("saved-link", "unsafe file"),
    ],
)
async def test_shared_preflight_refuses_before_effect(
    hass, enrolled_fixture, synthetic, aioclient_mock, monkeypatch, tmp_path, fault, reason,
):
    storage, entry, store = _enable(hass, enrolled_fixture)
    if fault == "replica-link":
        other = tmp_path / "unregistered-image.png"
        other.write_bytes(b"synthetic")
        storage.replica.hardlink_to(other)
    elif fault == "replica-journal":
        storage.replica.with_name(storage.replica.name + "-journal").symlink_to(storage.db)
    elif fault == "replica-wal":
        with closing(sqlite3.connect(storage.replica)) as conn:
            conn.execute("CREATE TABLE before_enrollment (value TEXT)")
            assert conn.execute("PRAGMA journal_mode=wal").fetchone() == ("wal",)
    elif fault == "cache-link":
        (storage.part.parent / "art.png").symlink_to(storage.library / "art.png")
    elif fault == "cache-root":
        monkeypatch.setattr(setup, "CACHE_DIR", storage.library)
    else:
        store.symlink_to(storage.db)
    before = storage.db.read_bytes()

    assert not await hass.config_entries.async_setup(entry.entry_id)
    assert reason in entry.reason
    assert storage.db.read_bytes() == before
    assert storage.part.read_bytes() == b"unfinished"
    assert not synthetic.called
    assert aioclient_mock.call_count == 0


@pytest.mark.parametrize("fault", ["migration", "adoption", "sidecar"])
async def test_frame_preflight_refuses_before_handshake(
    hass, enrolled_fixture, synthetic, aioclient_mock, monkeypatch, fault,
):
    storage, entry, _store = _enable(hass, enrolled_fixture)
    aioclient_mock.get(f"{SOURCE}/library", status=304)
    assert await hass.config_entries.async_setup(entry.entry_id), entry.reason
    frame_entry = _frame(hass, {
        "migrate_frame_data": fault == "migration",
        "adopt_frame_db": str(storage.db) if fault == "adoption" else None,
    })
    path = Path(entry_database_path(hass, frame_entry.entry_id))
    if fault == "sidecar":
        path.with_name(path.name + "-wal").hardlink_to(storage.library / "art.png")
    before = storage.db.read_bytes()
    transport = AsyncMock(side_effect=AssertionError("Frame started before preflight"))
    monkeypatch.setattr(api.SamsungFrameClient, "async_connect_and_pair", transport)
    reason = {"migration": "unfinished upgrade", "adoption": "unfinished upgrade", "sidecar": "unsafe file"}
    with pytest.raises((ConfigEntryError, ConfigEntryNotReady), match=reason[fault]):
        await async_setup_entry(hass, frame_entry)
    assert not path.exists()
    assert not transport.called
    assert storage.db.read_bytes() == before
    with closing(sqlite3.connect(storage.db)) as conn:
        assert conn.execute("SELECT count(*) FROM local_art").fetchone() == (2,)


@pytest.mark.parametrize("option", ["thumbs_dir", "export_dir"])
@pytest.mark.parametrize("linked_parent", [False, True])
async def test_protected_directory_rejects_original_link_components(
    hass, enrolled_fixture, synthetic, aioclient_mock, tmp_path, option, linked_parent,
):
    storage, entry, _store = _enable(hass, enrolled_fixture)
    target = tmp_path / "separate-output"
    target.mkdir()
    link = tmp_path / "protected-link"
    link.symlink_to(target, target_is_directory=True)
    configured = link / "missing-leaf" if linked_parent else link
    hass.config_entries.async_update_entry(entry, options={**entry.options, option: str(configured)})
    aioclient_mock.get(f"{SOURCE}/library", status=304)

    assert not await hass.config_entries.async_setup(entry.entry_id)
    assert "protected directory" in entry.reason
    assert not storage.replica.exists()
    assert storage.part.read_bytes() == b"unfinished"
    assert not synthetic.called
    assert aioclient_mock.call_count == 0


@pytest.mark.parametrize("not_modified", [True, False], ids=["304", "empty-delta"])
async def test_late_frame_reconciles_its_rule_without_a_replica_change(
    hass, enrolled_fixture, synthetic, aioclient_mock, not_modified,
):
    storage, entry, _store = _enable(hass, enrolled_fixture)
    original = (storage.library / "art.png").read_bytes()
    api_url = f"{SOURCE}/library"
    aioclient_mock.get(api_url, json={
        "epoch": "synthetic", "revision": 3, "full": True,
        "rows": [{"name": "art.png", "tags": "blue", "file_size": len(original), "revision": 3}],
    })
    aioclient_mock.get(f"{SOURCE}/image/art.png", content=original)
    assert await hass.config_entries.async_setup(entry.entry_id), entry.reason
    runtime = _start_sync(entry)
    assert (await runtime.sync.run()).items == 1
    if not_modified:
        aioclient_mock.get(api_url, status=304)
    else:
        aioclient_mock.get(api_url, json={
            "epoch": "synthetic", "revision": 3, "full": False, "rows": [], "deleted": [],
        })
    frame = _frame(hass)
    assert frame in roles.frame_entries(hass)
    assert frame.entry_id not in runtime.frames
    path = entry_database_path(hass, frame.entry_id)
    with closing(sqlite3.connect(path)) as conn, conn:
        frame_store.ensure_frame_schema(conn)
        frame_store.set_rule(conn, "blue")
        frame_store.save_playlist(conn, Playlist(["retired.png"], 0))

    assert await hass.config_entries.async_setup(frame.entry_id)
    assert not frame.runtime_data.client.tv_ready
    assert runtime.frames[frame.entry_id] is frame.runtime_data.frame
    assert (await runtime.sync.run()).last_error is None
    with closing(sqlite3.connect(path)) as conn:
        assert frame_store.load_playlist(conn).names == ["art.png"]
    assert runtime.cache.path("art.png").read_bytes() == original


@pytest.mark.parametrize("rule", ["blue", "favorites", ""], ids=["write-fails", "no-match", "empty-rule"])
async def test_late_attachment_retries_a_playlist_write_failure(
    hass, enrolled_fixture, synthetic, aioclient_mock, rule,
):
    _storage, entry, _store = _enable(hass, enrolled_fixture)
    url = f"{SOURCE}/library"
    aioclient_mock.get(url, json={
        "epoch": "synthetic", "revision": 3, "full": True,
        "rows": [{"name": "art.png", "tags": "blue", "revision": 3}],
    })
    aioclient_mock.get(f"{SOURCE}/image/art.png", content=b"synthetic")
    assert await hass.config_entries.async_setup(entry.entry_id)
    library = _start_sync(entry)
    assert (await library.sync.run()).items == 1
    aioclient_mock.get(url, status=304)
    frame = _frame(hass)
    path = entry_database_path(hass, frame.entry_id)
    with closing(sqlite3.connect(path)) as conn, conn:
        frame_store.ensure_frame_schema(conn)
        frame_store.set_rule(conn, rule)
        frame_store.save_playlist(conn, Playlist(["retired.png"], 0))
        conn.execute("""
            CREATE TRIGGER fail_playlist_write BEFORE DELETE ON playlist
            BEGIN SELECT RAISE(ABORT, 'synthetic playlist write failure'); END
        """)

    if rule == "blue":
        assert not await hass.config_entries.async_setup(frame.entry_id)
        assert frame.state is config_entries.ConfigEntryState.SETUP_RETRY
        assert "Cannot save the rotation rule" in frame.reason
        assert frame.entry_id not in library.frames
        assert getattr(frame, "runtime_data", None) is None
        assert all(platform.config_entry is not frame for platform in async_get_platforms(hass, DOMAIN))
        with closing(sqlite3.connect(path)) as conn, conn:
            assert frame_store.load_playlist(conn).names == ["retired.png"]
            conn.execute("DROP TRIGGER fail_playlist_write")
        assert await hass.config_entries.async_reload(frame.entry_id)
        expected = ["art.png"]
    else:
        assert await hass.config_entries.async_setup(frame.entry_id)
        expected = ["retired.png"]

    assert library.frames[frame.entry_id] is frame.runtime_data.frame
    with closing(sqlite3.connect(path)) as conn:
        assert frame_store.load_playlist(conn).names == expected


@pytest.mark.parametrize("detach", [False, True], ids=["still-attached", "unloaded"])
async def test_shutdown_reports_a_retired_follower_after_store_commit(
    hass, enrolled_fixture, synthetic, aioclient_mock, monkeypatch, caplog, detach,
):
    _storage, entry, store = _enable(hass, enrolled_fixture)
    store.write_text(json.dumps({
        "version": 2, "minor_version": 1, "key": store.name,
        "data": {"rotations": [{"id": "stable", "name": "Kept", "rule": "blue"}]},
    }))
    aioclient_mock.get(f"{SOURCE}/library", json={
        "epoch": "synthetic", "revision": 3, "full": True,
        "rows": [{"name": "art.png", "tags": "blue", "revision": 3}],
    })
    aioclient_mock.get(f"{SOURCE}/image/art.png", content=b"synthetic")
    assert await hass.config_entries.async_setup(entry.entry_id), entry.reason
    frame = _frame(hass)
    assert await hass.config_entries.async_setup(frame.entry_id)
    runtime = _start_sync(entry)
    await runtime.sync.run()
    follower = frame.runtime_data.frame
    assert await follower.set_rule("blue", link="stable") is None
    committed, finish, stopping = asyncio.Event(), asyncio.Event(), asyncio.Event()
    real_save = runtime.saved_rotations.async_save_item
    real_stop = runtime.saved_rotations.async_stop

    async def pause_after_commit(*args):
        result = await real_save(*args)
        committed.set()
        await finish.wait()
        return result

    async def observe_stop():
        stopping.set()
        await real_stop()

    monkeypatch.setattr(runtime.saved_rotations, "async_save_item", pause_after_commit)
    monkeypatch.setattr(runtime.saved_rotations, "async_stop", observe_stop)
    replies = {}
    connection = SimpleNamespace(user=None, send_result=replies.__setitem__)
    # HA closes the real socket on this event. Keep only the reply
    # transport synthetic so the test can inspect the command's outcome.
    command = asyncio.create_task(saved_rotations.websocket_save.__wrapped__(hass, connection, {
        "id": 1, "type": f"{DOMAIN}/saved_rotations/save",
        "name": "Kept", "rule": "favorites", "overwrite": True,
    }))
    try:
        await asyncio.wait_for(committed.wait(), 5)
        hass.bus.async_fire(EVENT_HOMEASSISTANT_STOP)
        await asyncio.wait_for(stopping.wait(), 5)
        assert not runtime.stop_task.done()
        if detach:
            assert await hass.config_entries.async_unload(frame.entry_id)
    finally:
        finish.set()
    await asyncio.wait_for(command, 5)
    await asyncio.wait_for(runtime.stop_task, 5)
    assert replies[1]["followed"] == []
    assert replies[1]["failed"] == [
        {"title": frame.title, "error": "The frame was unloaded"},
    ]
    assert any(
        record.levelname == "WARNING"
        and record.getMessage() == f"{frame.title} did not follow the saved rotation: The frame was unloaded"
        for record in caplog.records
    )
    assert follower.rule() == "blue"


async def _save_from_an_origin(hass, enrolled_fixture, aioclient_mock, monkeypatch, meanwhile):
    """Save a frame's edited rule over its rotation, run ``meanwhile(origin, frame)``
    once that is stored, and return the reply."""
    _storage, entry, store = _enable(hass, enrolled_fixture)
    store.write_text(json.dumps({
        "version": 2, "minor_version": 1, "key": store.name,
        "data": {"rotations": [{"id": "stable", "name": "Kept", "rule": "blue"}]},
    }))
    aioclient_mock.get(f"{SOURCE}/library", json={
        "epoch": "synthetic", "revision": 3, "full": True,
        "rows": [{"name": "art.png", "tags": "blue", "revision": 3}],
    })
    aioclient_mock.get(f"{SOURCE}/image/art.png", content=b"synthetic")
    assert await hass.config_entries.async_setup(entry.entry_id), entry.reason
    frame = _frame(hass)
    assert await hass.config_entries.async_setup(frame.entry_id)
    runtime = _start_sync(entry)
    await runtime.sync.run()
    origin = frame.runtime_data.frame
    assert await origin.set_rule("blue", link="stable") is None
    assert await origin.set_rule("blue, favorites", link="keep") is None  # Save is pressed on this rule
    committed, finish = asyncio.Event(), asyncio.Event()
    real_save = runtime.saved_rotations.async_save_item

    async def pause_after_commit(*args):
        result = await real_save(*args)
        committed.set()
        await finish.wait()
        return result

    monkeypatch.setattr(runtime.saved_rotations, "async_save_item", pause_after_commit)
    replies = {}
    connection = SimpleNamespace(user=None, send_result=replies.__setitem__)
    command = asyncio.create_task(saved_rotations.websocket_save.__wrapped__(hass, connection, {
        "id": 1, "type": f"{DOMAIN}/saved_rotations/save",
        "name": "Kept", "rule": "blue, favorites", "overwrite": True, "entry_id": frame.entry_id,
    }))
    try:
        await asyncio.wait_for(committed.wait(), 5)
        await meanwhile(origin, frame)
    finally:
        finish.set()
    await asyncio.wait_for(command, 5)
    return replies[1]


async def test_an_unloaded_origin_is_reported_once(
    hass, enrolled_fixture, synthetic, aioclient_mock, monkeypatch,
):
    async def unload(origin, frame):
        # Back on the old rule and unloaded: an admitted follower, if it were not the origin.
        assert await origin.set_rule("blue", link="stable") is None
        assert await hass.config_entries.async_unload(frame.entry_id)

    reply = await _save_from_an_origin(hass, enrolled_fixture, aioclient_mock, monkeypatch, unload)
    assert reply["followed"] == []
    assert reply["failed"] == [{"title": "Synthetic Frame", "error": "The frame was unloaded"}]


@pytest.mark.parametrize("step", ["link", "follow"])
async def test_storage_that_refuses_the_origin_is_reported_and_not_raised(
    hass, enrolled_fixture, synthetic, aioclient_mock, monkeypatch, caplog, step,
):
    async def block(origin, _frame_entry):
        if step == "follow":  # back on the old rule, so it cannot be linked
            assert await origin.set_rule("blue", link="stable") is None

        def refuse(*_args, **_kwargs):
            raise WriterBlocked("synthetic refusal")

        monkeypatch.setattr(type(origin.library.frame_storage), "validate_frame", refuse)

    reply = await _save_from_an_origin(hass, enrolled_fixture, aioclient_mock, monkeypatch, block)
    assert [item["rule"] for item in reply["rotations"]] == ["blue, favorites"]
    assert reply["followed"] == []
    assert reply["failed"] == [{"title": "Synthetic Frame", "error": "synthetic refusal"}]
    assert "Synthetic Frame did not follow the saved rotation: synthetic refusal" in caplog.text


@pytest.mark.parametrize("child_fails", [False, True], ids=["child-succeeds", "child-fails"])
async def test_cancelled_setup_unloads_child_after_it_attaches(
    hass, enrolled_fixture, synthetic, aioclient_mock, monkeypatch, child_fails,
):
    _storage, entry, _store = _enable(hass, enrolled_fixture)
    aioclient_mock.get(f"{SOURCE}/library", status=304)
    assert await hass.config_entries.async_setup(entry.entry_id), entry.reason
    frame = _frame(hass)
    attached, finish = asyncio.Event(), asyncio.Event()
    forward = hass.config_entries.async_forward_entry_setups

    async def pause_after_platforms(config_entry, platforms):
        await forward(config_entry, platforms)
        attached.set()
        await finish.wait()
        if child_fails:
            raise ConfigEntryNotReady("Synthetic platform setup failed after forwarding")

    monkeypatch.setattr(hass.config_entries, "async_forward_entry_setups", pause_after_platforms)
    task = asyncio.create_task(hass.config_entries.async_setup(frame.entry_id))
    try:
        await asyncio.wait_for(attached.wait(), 15)
        runtime = frame.runtime_data
        assert entry.runtime_data.frames[frame.entry_id] is runtime.frame
        await hass.async_block_till_done()
        platforms = [
            platform for platform in async_get_platforms(hass, DOMAIN)
            if platform.config_entry is frame
        ]
        assert any(platform.entities for platform in platforms)
        task.cancel()
    finally:
        finish.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert frame.entry_id not in entry.runtime_data.frames
    assert frame.runtime_data is None
    assert runtime.client._closing
    assert runtime.frame._closed
    assert all(not platform.entities for platform in platforms)


async def test_library_stop_waits_for_delayed_platform_rollback(
    hass, enrolled_fixture, synthetic, aioclient_mock, monkeypatch,
):
    _storage, entry, _store = _enable(hass, enrolled_fixture)
    aioclient_mock.get(f"{SOURCE}/library", status=304)
    assert await hass.config_entries.async_setup(entry.entry_id)
    library = entry.runtime_data
    frame = _frame(hass)
    forwarded, finish_setup = asyncio.Event(), asyncio.Event()
    rotations_stopped = asyncio.Event()
    unloading, finish_unload = asyncio.Event(), asyncio.Event()
    forward = hass.config_entries.async_forward_entry_setups
    unload = hass.config_entries.async_unload_platforms
    stop_rotations = library.saved_rotations.async_stop

    async def pause_after_forward(config_entry, platforms):
        await forward(config_entry, platforms)
        if config_entry is frame:
            forwarded.set()
            await finish_setup.wait()

    async def pause_before_unload(config_entry, platforms):
        if config_entry is frame:
            unloading.set()
            await finish_unload.wait()
        return await unload(config_entry, platforms)

    async def observe_rotations_stopped():
        await stop_rotations()
        rotations_stopped.set()

    monkeypatch.setattr(hass.config_entries, "async_forward_entry_setups", pause_after_forward)
    monkeypatch.setattr(hass.config_entries, "async_unload_platforms", pause_before_unload)
    monkeypatch.setattr(library.saved_rotations, "async_stop", observe_rotations_stopped)
    task = asyncio.create_task(hass.config_entries.async_setup(frame.entry_id))
    try:
        await asyncio.wait_for(forwarded.wait(), 15)
        platforms = [p for p in async_get_platforms(hass, DOMAIN) if p.config_entry is frame]
        assert any(p.entities for p in platforms)
        hass.bus.async_fire(EVENT_HOMEASSISTANT_STOP)
        await asyncio.wait_for(rotations_stopped.wait(), 5)
        task.cancel()
        finish_setup.set()
        await asyncio.wait_for(unloading.wait(), 5)
        assert any(p.entities for p in platforms)
        completed, _pending = await asyncio.wait({library.stop_task}, timeout=0.25)
    finally:
        finish_setup.set()
        finish_unload.set()

    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, 5)
    await asyncio.wait_for(library.stop_task, 5)
    assert not completed, "Library stop finished before the delayed Frame platform unload"
    assert frame.entry_id not in library.frames
    assert frame.runtime_data is None
    assert all(not p.entities for p in platforms)


@pytest.mark.parametrize("branch", ["writer", "sync", "rotations", "frame"])
async def test_enrolled_stop_settles_other_branches_and_both_caches(
    hass, enrolled_fixture, synthetic, monkeypatch, branch,
):
    _storage, entry, _store = _enable(hass, enrolled_fixture)
    assert await hass.config_entries.async_setup(entry.entry_id)
    frames = [_frame(hass), _frame(hass, {"host": "192.0.2.16"})]
    for frame in frames:
        assert await hass.config_entries.async_setup(frame.entry_id)
    runtime = entry.runtime_data
    first, second = [frame.runtime_data.frame for frame in frames]
    error = OSError(f"injected {branch} shutdown error")
    cache_error = OSError("injected Frame cache close error")
    methods = {
        "writer": (runtime.primary.writer, "async_shutdown"),
        "sync": (runtime.sync, "async_stop"),
        "rotations": (runtime.saved_rotations, "async_stop"),
        "frame": (first, "async_shutdown"),
    }
    target, name = methods[branch]
    original = getattr(target, name)
    cache_stop = runtime.cache.async_stop

    async def fail_after_stop():
        await original()
        raise error

    async def fail_after_cache_stop():
        await cache_stop()
        raise cache_error

    monkeypatch.setattr(target, name, fail_after_stop)
    if branch == "writer":
        monkeypatch.setattr(runtime.cache, "async_stop", fail_after_cache_stop)
    with pytest.raises(OSError) as caught:
        await setup._async_stop_enrolled(hass, runtime)

    assert caught.value is error
    assert first._closed and second._closed
    assert runtime.cache._closed and runtime.primary.digest_cache.closed
    if branch == "writer":
        assert any(str(cache_error) in note for note in caught.value.__notes__)


async def test_real_ha_stop_waits_for_admitted_startup_backfill(
    hass, enrolled_fixture, synthetic, tmp_path, monkeypatch,
):
    storage, entry, _store = _enable(hass, enrolled_fixture)
    thumbnails = tmp_path / "thumbs"
    thumbnails.mkdir(mode=0o700)
    hass.config_entries.async_update_entry(entry, options={
        **entry.options, "thumbs_dir": str(thumbnails), CONF_AI_PROVIDER: AI_PROVIDER_NONE,
    })
    with closing(sqlite3.connect(storage.db)) as conn, conn:
        conn.execute("DELETE FROM local_art WHERE name='known.png'")
    monkeypatch.setattr(setup, "async_at_started", async_at_started)
    entered, writer_stopping = asyncio.Event(), asyncio.Event()
    release = threading.Event()
    prepare = thumbs._prepare_hash

    def pause_hash(media):
        hass.loop.call_soon_threadsafe(entered.set)
        assert release.wait(10)
        return prepare(media)

    monkeypatch.setattr(thumbs, "_prepare_hash", pause_hash)
    hass.set_state(CoreState.running)
    assert await hass.config_entries.async_setup(entry.entry_id)
    runtime = entry.runtime_data
    writer_stop = runtime.primary.writer.async_shutdown

    async def observe_writer_stop():
        writer_stopping.set()
        await writer_stop()

    monkeypatch.setattr(runtime.primary.writer, "async_shutdown", observe_writer_stop)
    stopping = None
    try:
        await asyncio.wait_for(entered.wait(), 5)
        stopping = asyncio.create_task(hass.async_stop())
        await asyncio.wait_for(writer_stopping.wait(), 5)
        done, _ = await asyncio.wait({runtime.stop_task}, timeout=0.25)
    finally:
        release.set()
        if stopping is not None:
            await asyncio.wait_for(stopping, 10)

    assert not done, "The Library stop returned while the startup hash worker still owned work"
    assert hass.state is CoreState.stopped
    assert entry.state is config_entries.ConfigEntryState.LOADED
    assert runtime.cache._closed and runtime.primary.digest_cache.closed
    assert storage.generation.read_bytes() == primary_tests._generation(7)
    assert storage.continuity.read_bytes() == primary_tests._continuity_record(7, gate=storage.gate)
