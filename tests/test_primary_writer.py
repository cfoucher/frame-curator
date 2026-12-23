"""Offline Primary admission and continuity against real storage and locks."""

import asyncio
import hashlib
import io
import os
import sqlite3
import stat
import subprocess
import sys
import threading
from contextlib import closing, contextmanager, nullcontext
from copy import deepcopy
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from homeassistant.components.media_player import BrowseError
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import EVENT_HOMEASSISTANT_STOP
from homeassistant.core import callback
from homeassistant.exceptions import ConfigEntryError, ConfigEntryNotReady, ServiceValidationError
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.setup import async_setup_component
from PIL import Image

from custom_components.frame_curator import api, async_setup_entry, prepared_artwork, primary_writer, verified_artwork
from custom_components.frame_curator import inbox_coordination as coordination
from custom_components.frame_curator import library_runtime as setup
from custom_components.frame_curator.const import DOMAIN
from custom_components.frame_curator.database import entry_database_path
from custom_components.frame_curator.library_db import prepare_library_database
from custom_components.frame_curator.library_guard import curator_lock
from custom_components.frame_curator.roles import library_runtime
from custom_components.frame_curator.share_auth import keys_to_options, new_key
from tests.ha_helpers import MockConfigEntry
from tests.test_upload_faults import _fake_samsungtvws, _UploadArt

pytestmark = [
    pytest.mark.no_library,
    pytest.mark.skipif(sys.platform != "linux", reason="Linux ext4 and flock"),
]
ENROLLMENT = "primary_writer_enrollment"
ENROLLMENT_ID = "a" * 32
READY = b"frame-curator-coordination-v1 ready\n"
HOLD = b"frame-curator-coordination-v1 consumer-hold\n"
CONTINUITY_FILE = "continuity.record"
CONTINUITY_DISAGREES = "^Primary continuity record disagrees with the enrollment, generation or state$"

LOCK_PROCESS = """
import fcntl, os, sys
with open(sys.argv[1], 'rb') as fd:
    mode = fcntl.LOCK_SH if sys.argv[2] == 'shared' else fcntl.LOCK_EX
    try:
        fcntl.flock(fd, mode | fcntl.LOCK_NB)
    except BlockingIOError:
        sys.exit(2)
    if sys.argv[3] == 'hold':
        print('held', flush=True)
        sys.stdin.read()
"""


@contextmanager
def _held_elsewhere(lock, mode="exclusive"):
    with subprocess.Popen(
        [sys.executable, "-c", LOCK_PROCESS, str(lock), mode, "hold"],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
    ) as process:
        try:
            assert process.stdout.readline() == "held\n"
            yield
        finally:
            process.stdin.close()
            assert process.wait(timeout=5) == 0


def _available_elsewhere(lock, mode="exclusive"):
    completed = subprocess.run(
        [sys.executable, "-c", LOCK_PROCESS, str(lock), mode, "probe"], timeout=5,
        check=False,
    )
    assert completed.returncode in (0, 2)
    return completed.returncode == 0


def _pin(path):
    fd = os.open(path, os.O_RDONLY)
    try:
        info = os.fstat(fd)
        mount_id = int(dict(
            line.split(":", 1) for line in Path(f"/proc/self/fdinfo/{fd}").read_text().splitlines()
        )["mnt_id"])
        return [mount_id, info.st_dev, info.st_ino]
    finally:
        os.close(fd)


def _generation(counter, enrollment=ENROLLMENT_ID):
    return f"frame-curator-generation-v1 {enrollment} {counter}\n".encode("ascii")


def _continuity_record(counter, *, gate=None, enrollment=ENROLLMENT_ID):
    prefix = f"frame-curator-continuity-v1 {enrollment} {counter}"
    if gate is None:
        return f"{prefix} active\n".encode("ascii")
    identities = []
    for name in ("gate.state", "gate.generation"):
        info = (gate / name).stat()
        identities.extend((info.st_dev, info.st_ino, info.st_mtime_ns, info.st_ctime_ns))
    return f"{prefix} clean {' '.join(map(str, identities))}\n".encode("ascii")


def _publish_fixture_record(path, data):
    replacement = path.with_suffix(".fixture")
    with replacement.open("wb") as stream:
        os.fchmod(stream.fileno(), 0o600)
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())
    replacement.replace(path)
    fd = os.open(path.parent, os.O_DIRECTORY | os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _fixture_checkpoint(storage, counter):
    """Install a matching gate and certificate to isolate reader high-water checks."""
    _publish_fixture_record(storage.generation, _generation(counter))
    _publish_fixture_record(storage.continuity, _continuity_record(counter, gate=storage.gate))


def _provision_storage(hass, tmp_path, monkeypatch):
    hass.config.config_dir = str(tmp_path / "config")
    db = Path(hass.config.path("frame_curator", "art_library.db"))
    library, inbox, gate, cache = (tmp_path / name for name in ("lib", "inbox", "gate", "cache"))
    for path in (library, inbox, gate, cache):
        path.mkdir()
    gate.chmod(0o700)
    lock, state, generation = (gate / name for name in ("gate.lock", "gate.state", "gate.generation"))
    lock.touch(mode=0o600)
    state.write_bytes(READY)
    state.chmod(0o600)
    generation.write_bytes(_generation(7))
    generation.chmod(0o600)
    part = cache / "stale.jpg.123.part"
    part.write_bytes(b"unfinished")
    prepare_library_database(str(db))
    pins = {name: _pin(path) for name, path in {
        "gate": gate, "lock": lock, "library": library, "inbox": inbox,
        "database_dir": db.parent, "database": db,
    }.items()}
    if not any(line.startswith(f"{pins['gate'][0]} ") and " - ext4 " in line
               for line in Path("/proc/self/mountinfo").read_text().splitlines()):
        pytest.skip("The disposable storage must sit on ext4")
    independent = tmp_path / "independent"
    independent.mkdir(mode=0o700)
    continuity = independent / CONTINUITY_FILE
    _publish_fixture_record(continuity, _continuity_record(7, gate=gate))
    enrollment = {
        "id": ENROLLMENT_ID,
        "boot_id": Path("/proc/sys/kernel/random/boot_id").read_text().strip(),
        "mount_namespace": Path("/proc/self/ns/mnt").stat().st_ino,
        "pins": pins,
        "continuity_dir": str(independent),
        "continuity_pin": _pin(independent),
    }
    options = {
        "library_dir": str(library), "inbox_dir": str(inbox),
        "inbox_coordination_dir": str(gate), ENROLLMENT: enrollment,
    }
    monkeypatch.setattr(setup, "CACHE_DIR", cache)
    return SimpleNamespace(
        db=db, gate=gate, lock=lock, state=state, generation=generation,
        part=part, options=options, enrollment=enrollment, library=library, inbox=inbox,
        replica=db.with_name("library_replica.db"), continuity=continuity,
    )


@pytest.fixture
def storage(hass, tmp_path, monkeypatch):
    result = _provision_storage(hass, tmp_path, monkeypatch)
    monkeypatch.setattr(setup, "async_at_started", lambda *_: lambda: None)
    monkeypatch.setattr(hass.config_entries, "async_forward_entry_setups", AsyncMock())
    return result


def _entry(hass, storage, *, enrolled):
    options = dict(storage.options)
    if not enrolled:
        options.pop(ENROLLMENT)
    entry = MockConfigEntry(
        domain=DOMAIN, version=4, data={
            "kind": "library", "role": "primary", "internal_key": "fixture",
            "adopted_from": "/offline/old.db",
        },
        options=options,
    )
    entry.add_to_hass(hass)
    return entry


@pytest.fixture
async def enrolled_fixture(hass, tmp_path, monkeypatch):
    storage = _provision_storage(hass, tmp_path, monkeypatch)
    monkeypatch.setattr(hass.config, "media_dirs", {"inbox": str(storage.inbox), "library": str(storage.library)})
    original = storage.library / "art.png"
    Image.new("RGB", (8, 11), "blue").save(original)
    known = storage.library / "known.png"
    Image.new("RGB", (8, 11), "red").save(known)
    with closing(sqlite3.connect(storage.db)) as conn, conn:
        conn.execute("INSERT INTO local_art(file_path, width, height) VALUES (?, 8, 11)", (str(original),))
        conn.execute(
            "INSERT INTO local_art(file_path, sha256) VALUES (?, ?)",
            (str(known), hashlib.sha256(known.read_bytes()).hexdigest()),
        )
    token, key = new_key("offline fixture")
    storage.options["client_keys"] = keys_to_options([key])
    monkeypatch.setattr(setup, "async_at_started", lambda *_: lambda: None)
    entry = _entry(hass, storage, enrolled=True)
    assert await async_setup_component(hass, "http", {})
    return storage, entry, original, token


async def _load_enrolled(hass, fixture):
    storage, entry, _, _ = fixture
    assert await hass.config_entries.async_setup(entry.entry_id)
    assert entry.state is ConfigEntryState.LOADED
    assert library_runtime(hass) is entry.runtime_data
    assert storage.generation.read_bytes() == _generation(7)
    assert not storage.replica.exists()
    assert storage.part.read_bytes() == b"unfinished"


@pytest.fixture
async def enrolled_service(hass, enrolled_fixture):
    await _load_enrolled(hass, enrolled_fixture)
    return enrolled_fixture


async def _crop_service(hass, action):
    options = {"name": "art.png", "action": action}
    if action == "crop":
        options["crop"] = [0.1, 0.2, 0.8, 0.9]
    return await hass.services.async_call(DOMAIN, "set_crop", options, blocking=True, return_response=True)


async def test_enrolled_browse_refuses_without_creating_replica(hass, enrolled_service):
    from custom_components.frame_curator.media_source import ArtLibraryMediaSource

    storage, _, _, _ = enrolled_service
    with _held_elsewhere(storage.lock):
        with pytest.raises(BrowseError, match="enrollment"):
            await ArtLibraryMediaSource(hass).async_browse_media(SimpleNamespace(identifier=None))
    assert not storage.replica.exists()
    assert storage.generation.read_bytes() == _generation(7)


async def test_enrolled_local_thumb_cannot_touch_alias(hass, enrolled_service, hass_client_no_auth):
    from custom_components.frame_curator.index import signed_local_url

    storage, entry, original, _ = enrolled_service
    entry.runtime_data.cache.thumb_dir.symlink_to(storage.library, target_is_directory=True)
    os.utime(original, ns=(1_000_000_000, 1_000_000_000))
    client = await hass_client_no_auth()
    with _held_elsewhere(storage.lock):
        response = await client.get(signed_local_url(hass, "thumb", original.name))
        await response.read()
    assert response.status == 503
    assert original.stat().st_mtime_ns == 1_000_000_000
    assert storage.generation.read_bytes() == _generation(7)


async def test_local_thumb_refuses_enrollment_after_wait(
    hass, storage, legacy_loaded, hass_client_no_auth, monkeypatch,
):
    from custom_components.frame_curator import index

    waiting = asyncio.Event()

    class ObservedSemaphore(asyncio.Semaphore):
        async def acquire(self):
            waiting.set()
            return await super().acquire()

    semaphore = ObservedSemaphore(0)
    monkeypatch.setattr(index, "_THUMB_SEMAPHORE", semaphore)
    monkeypatch.setattr(hass.config_entries, "async_schedule_reload", lambda *_: None)
    original = storage.library / "cached.png"
    Image.new("RGB", (8, 11), "blue").save(original)
    legacy_loaded.runtime_data.cache.thumb_dir.symlink_to(storage.library, target_is_directory=True)
    os.utime(original, ns=(1_000_000_000, 1_000_000_000))

    assert await async_setup_component(hass, "http", {})
    hass.http.register_view(index.LocalThumbView(hass))
    client = await hass_client_no_auth()
    url = index.signed_local_url(hass, "thumb", original.name)
    async with asyncio.timeout(10), asyncio.TaskGroup() as requests:
        request = requests.create_task(client.get(url))
        await waiting.wait()
        assert hass.config_entries.async_update_entry(
            legacy_loaded, options={**legacy_loaded.options, ENROLLMENT: storage.enrollment},
        )
        semaphore.release()

    response = request.result()
    await response.read()
    assert response.status == 503
    assert original.stat().st_mtime_ns == 1_000_000_000
    assert storage.generation.read_bytes() == _generation(7)


@pytest.mark.parametrize("stage", ["cold", "write"])
@pytest.mark.parametrize("maximum_in", ["row", "tombstone"])
@pytest.mark.parametrize("offset", [0, -1], ids=["equal", "behind"])
async def test_enrolled_rejects_reused_revision_at_admission(hass, enrolled_fixture, stage, maximum_in, offset):
    storage, entry, _, _ = enrolled_fixture
    if stage == "write":
        await _load_enrolled(hass, enrolled_fixture)
    with closing(sqlite3.connect(storage.db)) as conn, conn:
        if maximum_in == "tombstone":
            path = str(storage.library / "deleted.png")
            conn.execute("INSERT INTO local_art(file_path) VALUES (?)", (path,))
            conn.execute("DELETE FROM local_art WHERE file_path = ?", (path,))
            newest = conn.execute("SELECT MAX(revision) FROM local_art_deleted").fetchone()[0]
        else:
            newest = conn.execute("SELECT MAX(revision) FROM local_art").fetchone()[0]
        conn.execute("UPDATE library_meta SET value = ? WHERE key = 'next_revision'", (str(newest + offset),))
    before = storage.db.read_bytes()
    if stage == "cold":
        with pytest.raises(ConfigEntryNotReady, match="revision"):
            await async_setup_entry(hass, entry)
        assert library_runtime(hass) is None
    else:
        with pytest.raises(ServiceValidationError, match="revision"):
            await _crop_service(hass, "whole")
    assert storage.db.read_bytes() == before
    assert storage.state.read_bytes() == READY
    assert storage.generation.read_bytes() == _generation(7)
    assert _available_elsewhere(storage.lock)


@pytest.mark.parametrize("stage", ["cold", "write"])
@pytest.mark.parametrize("counter", ["9223372036854775807", "+9"], ids=["exhausted", "malformed"])
async def test_enrolled_rejects_invalid_revision_counter(hass, enrolled_fixture, stage, counter):
    storage, entry, _, _ = enrolled_fixture
    if stage == "write":
        await _load_enrolled(hass, enrolled_fixture)
    with closing(sqlite3.connect(storage.db)) as conn, conn:
        conn.execute("UPDATE library_meta SET value = ? WHERE key = 'next_revision'", (counter,))

    before = storage.db.read_bytes()
    if stage == "cold":
        assert not await hass.config_entries.async_setup(entry.entry_id)
        assert entry.state is ConfigEntryState.SETUP_RETRY
        assert "next revision is invalid or exhausted" in entry.reason
        assert library_runtime(hass) is None
    else:
        with pytest.raises(ServiceValidationError, match="next revision is invalid or exhausted"):
            await _crop_service(hass, "whole")
    assert storage.db.read_bytes() == before
    assert storage.state.read_bytes() == READY
    assert storage.generation.read_bytes() == _generation(7)
    assert _available_elsewhere(storage.lock)


async def test_changed_crop_without_revision_advancement_keeps_hold(hass, enrolled_service):
    from custom_components.frame_curator.primary_writer import WriterUncertain

    storage, _, _, _ = enrolled_service
    with closing(sqlite3.connect(storage.db)) as conn, conn:
        old_revision, old_focus = conn.execute(
            "SELECT revision, focus FROM local_art WHERE name = 'art.png'",
        ).fetchone()
        # Simulate a trigger that is lost after the cold schema check.
        conn.execute("DROP TRIGGER local_art_rev_upd")
    assert old_focus is None
    with pytest.raises(WriterUncertain, match="reconcile"):
        await _crop_service(hass, "whole")
    with closing(sqlite3.connect(storage.db)) as conn:
        revision, focus = conn.execute("SELECT revision, focus FROM local_art WHERE name = 'art.png'").fetchone()
    assert focus is not None
    assert revision == old_revision
    assert storage.state.read_bytes() == HOLD
    assert storage.generation.read_bytes() == _generation(8)
    assert _available_elsewhere(storage.lock)


async def test_enrolled_crop_noop_does_not_need_a_revision_bump(hass, enrolled_service):
    storage, _, _, _ = enrolled_service
    before = storage.db.read_bytes()
    assert await _crop_service(hass, "reset") == {"name": "art.png", "focus": None}
    assert storage.db.read_bytes() == before
    assert storage.state.read_bytes() == READY
    assert storage.generation.read_bytes() == _generation(8)


@pytest.mark.parametrize("path_kind", ["null", "outside", "symlink", "hardlink", "wrong-name", "missing"])
async def test_cold_admission_rejects_unsafe_registered_media(hass, enrolled_fixture, path_kind):
    storage, entry, _, _ = enrolled_fixture
    path = storage.library / "unsafe.png"
    if path_kind in ("outside", "symlink", "hardlink"):
        outside = storage.inbox / "unsafe.png"
        outside.write_bytes(b"fixture")
        if path_kind == "outside":
            path = outside
        elif path_kind == "symlink":
            path.symlink_to(outside)
        else:
            path.hardlink_to(outside)
    elif path_kind == "wrong-name":
        path.write_bytes(b"fixture")
    name = "mismatch.png" if path_kind == "wrong-name" else path.name
    with closing(sqlite3.connect(storage.db)) as conn, conn:
        conn.execute(
            "INSERT INTO local_art(file_path, name) VALUES (?, ?)",
            (None if path_kind == "null" else str(path), name),
        )
    before = storage.db.read_bytes()
    assert not await hass.config_entries.async_setup(entry.entry_id)
    assert entry.state is ConfigEntryState.SETUP_RETRY
    assert "registered media" in entry.reason
    assert library_runtime(hass) is None
    assert storage.db.read_bytes() == before
    assert not storage.replica.exists()
    assert storage.part.read_bytes() == b"unfinished"
    assert storage.state.read_bytes() == READY
    assert storage.generation.read_bytes() == _generation(7)


SQLITE_LOCK_PROBE = """
import sqlite3
import sys
try:
    with sqlite3.connect(sys.argv[1], timeout=0) as conn:
        conn.execute("BEGIN EXCLUSIVE")
except sqlite3.OperationalError as err:
    if str(err) != "database is locked":
        raise
    sys.exit(2)
"""


def _sqlite_can_begin_exclusive_elsewhere(path):
    completed = subprocess.run(
        [sys.executable, "-B", "-c", SQLITE_LOCK_PROBE, str(path)], timeout=5,
        check=False,
    )
    assert completed.returncode in (0, 2)
    return completed.returncode == 0


@pytest.mark.parametrize("stage", ["cold", "finalization"])
async def test_pin_checks_preserve_same_process_sqlite_reader_lock(hass, enrolled_fixture, stage):
    storage, entry, _, _ = enrolled_fixture
    if stage == "finalization":
        await _load_enrolled(hass, enrolled_fixture)
    with closing(sqlite3.connect(storage.db)) as reader:
        reader.execute("BEGIN")
        assert reader.execute("SELECT count(*) FROM local_art").fetchone() == (2,)
        assert not _sqlite_can_begin_exclusive_elsewhere(storage.db)
        if stage == "cold":
            await _load_enrolled(hass, enrolled_fixture)
        else:
            writer = entry.runtime_data.primary.writer
            assert await writer.async_commit(_verify, _verify) is True
        assert not _sqlite_can_begin_exclusive_elsewhere(storage.db)
    assert _sqlite_can_begin_exclusive_elsewhere(storage.db)
    assert storage.state.read_bytes() == READY


async def test_cold_admission_rejects_wal_without_creating_sidecars(hass, enrolled_fixture):
    storage, entry, _, _ = enrolled_fixture
    with closing(sqlite3.connect(storage.db)) as conn:
        assert conn.execute("PRAGMA journal_mode=WAL").fetchone() == ("wal",)
    before = {path.name: path.read_bytes() for path in storage.db.parent.iterdir()}
    assert set(before) == {storage.db.name}
    with pytest.raises(ConfigEntryNotReady, match="schema"):
        await async_setup_entry(hass, entry)
    assert {path.name: path.read_bytes() for path in storage.db.parent.iterdir()} == before
    assert library_runtime(hass) is None
    assert storage.generation.read_bytes() == _generation(7)


async def test_ha_stop_event_drains_enrolled_crop_finalization(hass, enrolled_service, monkeypatch):
    from custom_components.frame_curator import inbox_coordination as gate

    storage, entry, _, _ = enrolled_service
    runtime = entry.runtime_data
    writing_ready, release = asyncio.Event(), threading.Event()
    loop = asyncio.get_running_loop()
    write_state = gate._write_state

    def pause_ready(directory, value):
        if value == gate.READY:
            loop.call_soon_threadsafe(writing_ready.set)
            assert release.wait(5)
        write_state(directory, value)

    monkeypatch.setattr(gate, "_write_state", pause_ready)
    active = asyncio.create_task(_crop_service(hass, "whole"))
    try:
        await asyncio.wait_for(writing_ready.wait(), 5)
        hass.bus.async_fire(EVENT_HOMEASSISTANT_STOP)
        await asyncio.sleep(0)
        assert runtime.retiring
        stop_task = runtime.stop_task
        assert stop_task is not None and not stop_task.done()
        assert not active.done()
        assert storage.state.read_bytes() == HOLD
        assert not _available_elsewhere(storage.lock, "shared")
        queued = asyncio.create_task(_crop_service(hass, "whole"))
    finally:
        release.set()
        await asyncio.wait_for(active, 5)
    await asyncio.wait_for(stop_task, 5)
    with pytest.raises(ServiceValidationError, match="no longer current"):
        await asyncio.wait_for(queued, 5)
    assert storage.state.read_bytes() == READY
    assert storage.generation.read_bytes() == _generation(8)
    assert _available_elsewhere(storage.lock)


async def test_real_enrolled_startup_and_crop_commit(hass, enrolled_fixture, monkeypatch):
    from custom_components.frame_curator import primary_crop

    await _load_enrolled(hass, enrolled_fixture)
    storage, _, _, _ = enrolled_fixture
    store = primary_crop._store
    consumed = []

    def observe_committed_scope(*args):
        assert storage.state.read_bytes() == HOLD
        assert not _available_elsewhere(storage.lock, "shared")
        consumed.append(storage.generation.read_bytes())
        return store(*args)

    monkeypatch.setattr(primary_crop, "_store", observe_committed_scope)
    with _held_elsewhere(storage.lock, "shared"):
        with pytest.raises(ServiceValidationError, match="busy"):
            await _crop_service(hass, "whole")
    assert storage.generation.read_bytes() == _generation(7)
    for counter, action in enumerate(("crop", "whole", "reset"), 8):
        result = await _crop_service(hass, action)
        assert result["name"] == "art.png"
        with closing(sqlite3.connect(storage.db)) as conn:
            from custom_components.frame_curator.library_db import get_focus

            assert get_focus(conn, "art.png") == result["focus"]
        assert storage.generation.read_bytes() == _generation(counter)
        assert storage.state.read_bytes() == READY
        assert _available_elsewhere(storage.lock)
    assert consumed == [_generation(counter) for counter in (8, 9, 10)]


async def test_legacy_runtime_cannot_reload_into_enrollment(hass, storage, legacy_loaded, monkeypatch):
    monkeypatch.setattr(hass.config_entries, "async_schedule_reload", lambda *_: None)
    assert hass.config_entries.async_update_entry(
        legacy_loaded, options={**legacy_loaded.options, ENROLLMENT: deepcopy(storage.enrollment)},
    )
    with pytest.raises(ConfigEntryError, match="offline restart"):
        await setup.async_setup_library(hass, legacy_loaded)
    assert storage.generation.read_bytes() == _generation(7)


@pytest.mark.parametrize("change", ["file", "row", "runtime"])
async def test_enrolled_crop_discards_stale_work(hass, enrolled_service, monkeypatch, change):
    storage, entry, original, _ = enrolled_service
    writer = entry.runtime_data.primary.writer
    commit = writer.async_commit

    async def intervening_change(work, verify):
        if change == "file":
            Image.new("RGB", (8, 11), "green").save(original)
        elif change == "row":
            with closing(sqlite3.connect(storage.db)) as conn, conn:
                conn.execute("UPDATE local_art SET description = 'new row version'")
        else:
            entry.runtime_data.retiring = True
        return await commit(work, verify)

    monkeypatch.setattr(writer, "async_commit", intervening_change)
    with pytest.raises(ServiceValidationError, match="changed|current"):
        await _crop_service(hass, "whole")
    with closing(sqlite3.connect(storage.db)) as conn:
        assert conn.execute("SELECT focus FROM local_art WHERE name='art.png'").fetchone() == (None,)
    assert storage.state.read_bytes() == READY
    assert storage.generation.read_bytes() == _generation(7 if change == "runtime" else 8)


@pytest.mark.parametrize("service", [
    "purge_database", "delete_art",
])
async def test_enrolled_refuses_unguarded_services(hass, enrolled_service, service):
    storage, _, original, _ = enrolled_service
    options = {
        "purge_database": {"confirm_bulk_delete": True},
        "delete_art": {"content_id": "MY_OFFLINE"},
    }.get(service, {})
    before = storage.db.read_bytes(), original.read_bytes()
    with pytest.raises(ServiceValidationError, match="disabled while the Primary"):
        await hass.services.async_call(
            DOMAIN, service, options, blocking=True,
        )
    assert (storage.db.read_bytes(), original.read_bytes()) == before
    assert storage.state.read_bytes() == READY
    assert storage.generation.read_bytes() == _generation(7)


async def test_enrolled_refuses_direct_writers(hass, enrolled_service):
    from custom_components.frame_curator import migration

    storage, entry, original, _ = enrolled_service
    frame_path = storage.db.with_name("frame-test.db")
    client = api.SamsungFrameClient(hass, "192.0.2.1")
    client.set_db_path(str(frame_path))
    client.set_local_db_path(str(storage.db))
    for action in (
        client.async_initialize_database, lambda: client.async_delete_art("MY_TEST"),
        client.async_purge_database,
    ):
        with pytest.raises(ServiceValidationError, match="disabled while the Primary"):
            await action()
    frame = MockConfigEntry(domain=DOMAIN, version=4, data={migration.CONF_MIGRATE_FRAME_DATA: True})
    frame.add_to_hass(hass)
    with pytest.raises(ServiceValidationError, match="disabled while the Primary"):
        await migration.async_migrate_frame_data(hass, frame, frame_db=str(frame_path), library_db=str(storage.db))
    with pytest.raises(ConfigEntryError, match="disabled while the Primary"):
        await async_setup_entry(hass, frame)

    with closing(sqlite3.connect(storage.db)) as conn:
        assert conn.execute("SELECT sha256, focus FROM local_art WHERE name='art.png'").fetchone() == (None, None)
    assert not frame_path.exists()
    assert original.is_file()
    assert storage.generation.read_bytes() == _generation(7)


def _import_image(folder, name, *, sidecar=True):
    image = folder / name
    Image.new("RGB", (9, 13), "purple").save(image)
    tags = image.with_name(f"{name}.tags.json")
    if sidecar:
        tags.write_text('{"tags":["Winter","gallery"]}')
    return image, tags


async def _import_service(hass, service, **options):
    await hass.services.async_call(DOMAIN, service, options, blocking=True)


@pytest.mark.parametrize("service", ["process_inbox", "sync_library", "tag_untagged"])
async def test_enrolled_library_action_with_two_targets_runs_once(hass, enrolled_service, monkeypatch, service):
    from homeassistant.components import persistent_notification
    from homeassistant.helpers import entity_registry as er

    registry = er.async_get(hass)
    targets = []
    for _ in range(2):
        entry = MockConfigEntry(domain=DOMAIN, data={"kind": "frame"})
        entry.add_to_hass(hass)
        entry.runtime_data = SimpleNamespace(client=None)
        targets.append(registry.async_get_or_create("media_player", DOMAIN, entry.entry_id, config_entry=entry).entity_id)
    notifications = []
    monkeypatch.setattr(persistent_notification, "async_create", lambda hass, message, **kw: notifications.append(message))

    await _import_service(hass, service, entity_id=targets)

    assert len(notifications) == 1


@pytest.mark.parametrize("service", ["process_inbox", "sync_library"])
async def test_enrolled_import_analyzes_off_lock_and_confirms_exact_row(
    hass, enrolled_fixture, monkeypatch, service,
):
    from custom_components.frame_curator import curator

    storage, entry, _, _ = enrolled_fixture
    hass.config_entries.async_update_entry(entry, options={
        **entry.options, "ai_provider": "gemini", "gemini_api_key": "offline-credential",
        "gemini_model": "offline-test-model",
    })
    await _load_enrolled(hass, enrolled_fixture)
    inbox = service == "process_inbox"
    name = "art.png" if inbox else "ART.png"
    image, tags = _import_image(storage.inbox if inbox else storage.library, name)
    calls = []

    async def analyze(data, *, prompt, api_key):
        with Image.open(io.BytesIO(data)) as payload:
            assert payload.format == "JPEG"
            assert payload.size == (9, 13)
        assert api_key == "offline-credential"
        assert curator_lock(hass).available()
        assert _available_elsewhere(storage.lock)
        assert storage.state.read_bytes() == READY
        calls.append(prompt)
        return {"tags": ["blue"], "description": "Synthetic description"}

    def build(provider, *, model, session):
        assert (provider, model) == ("gemini", "offline-test-model")
        return SimpleNamespace(analyze_image=analyze), None

    monkeypatch.setattr(curator, "create_analyzer", build)
    await _import_service(hass, service)
    assert calls == ["Describe this image"]
    destination = storage.library / ("art_1.png" if inbox else name)
    assert destination.is_file()
    assert image.exists() is (not inbox)
    assert not tags.exists()
    assert not destination.with_name(destination.name + ".tags.json").exists()
    with closing(sqlite3.connect(storage.db)) as conn:
        assert conn.execute(
            "SELECT name, specified_tags, ai_tags, description, width, height, ai_tagged_at IS NOT NULL "
            "FROM local_art WHERE file_path=?", (str(destination),),
        ).fetchone() == ("art_1.png" if inbox else name, "winter,gallery", "blue", "Synthetic description", 9, 13, 1)
    assert storage.generation.read_bytes() == _generation(8)
    assert storage.state.read_bytes() == READY
    assert not storage.replica.exists()


@pytest.mark.parametrize("service", ["process_inbox", "sync_library"])
async def test_enrolled_import_busy_gate_does_not_start_ai_or_change_files(
    hass, enrolled_service, monkeypatch, service,
):
    from custom_components.frame_curator import curator

    storage, _, _, _ = enrolled_service
    folder = storage.inbox if service == "process_inbox" else storage.library
    image, tags = _import_image(folder, "busy.png")
    before = storage.db.read_bytes(), image.read_bytes(), tags.read_bytes()

    def build(*args):
        pytest.fail("Busy gate reached AI preparation")

    monkeypatch.setattr(curator.ContentCurator, "_build_analyzer", build)
    with _held_elsewhere(storage.lock, "shared"):
        with pytest.raises(ServiceValidationError, match="busy"):
            await _import_service(hass, service)
    assert (storage.db.read_bytes(), image.read_bytes(), tags.read_bytes()) == before
    assert storage.generation.read_bytes() == _generation(7)
    assert storage.state.read_bytes() == READY


@pytest.mark.parametrize("service", ["process_inbox", "sync_library"])
async def test_enrolled_import_without_ai_keeps_unusable_sidecar(
    hass, enrolled_fixture, monkeypatch, service,
):
    from custom_components.frame_curator import curator

    storage, entry, _, _ = enrolled_fixture
    hass.config_entries.async_update_entry(entry, options={**entry.options, "ai_provider": "none"})
    await _load_enrolled(hass, enrolled_fixture)
    folder = storage.inbox if service == "process_inbox" else storage.library
    image, tags = _import_image(folder, "local.png", sidecar=False)
    tags.write_bytes(b"invalid JSON")

    def build(*args, **kwargs):
        pytest.fail("Disabled AI reached provider factory")

    monkeypatch.setattr(curator, "create_analyzer", build)
    await _import_service(hass, service)
    dest = storage.library / image.name
    assert dest.is_file()
    assert tags.read_bytes() == b"invalid JSON"
    with closing(sqlite3.connect(storage.db)) as conn:
        assert conn.execute(
            "SELECT ai_tagged_at, ai_tags, specified_tags FROM local_art WHERE file_path = ?", (str(dest),),
        ).fetchone() == (None, "", "")
    assert storage.state.read_bytes() == READY


async def test_enrolled_import_requests_active_sync_after_release(hass, enrolled_fixture, monkeypatch):
    from custom_components.frame_curator import curator

    storage, entry, _, _ = enrolled_fixture
    await _load_enrolled(hass, enrolled_fixture)
    _import_image(storage.inbox, "notify.png")
    sync = entry.runtime_data.sync
    signals = []

    async def observe():
        assert _available_elsewhere(storage.lock)
        assert curator_lock(hass).available()
        assert storage.state.read_bytes() == READY
        signals.append(True)

    monkeypatch.setattr(sync, "_run_locked", observe)
    monkeypatch.setattr(curator.ContentCurator, "_build_analyzer", lambda self: (None, "", None))
    sync.async_start()
    await hass.async_block_till_done(wait_background_tasks=True)
    signals.clear()
    await _import_service(hass, "process_inbox")
    await hass.async_block_till_done(wait_background_tasks=True)
    assert signals == [True]


@pytest.mark.parametrize("service", ["process_inbox", "sync_library"])
@pytest.mark.parametrize("change", ["image", "new sidecar", "AI settings", "runtime"])
async def test_enrolled_import_discards_stale_analysis(hass, enrolled_service, monkeypatch, service, change):
    from custom_components.frame_curator import curator

    storage, entry, _, _ = enrolled_service
    folder = storage.inbox if service == "process_inbox" else storage.library
    image, tags = _import_image(folder, "stale.png", sidecar=False)
    calls = []

    async def analyze(*args, **kwargs):
        calls.append(True)
        if change == "image":
            Image.new("RGB", (9, 13), "orange").save(image)
        elif change == "new sidecar":
            tags.write_text('{"tags":["new"]}')
        elif change == "AI settings":
            monkeypatch.setattr(hass.config_entries, "async_schedule_reload", lambda *_: None)
            hass.config_entries.async_update_entry(entry, options={**entry.options, "ai_provider": "none"})
        else:
            entry.runtime_data.retiring = True
        return {"tags": ["stale"]}

    monkeypatch.setattr(
        curator.ContentCurator, "_build_analyzer",
        lambda self: (SimpleNamespace(analyze_image=analyze), "offline-credential", None),
    )
    if change == "runtime":
        with pytest.raises(ServiceValidationError, match="current"):
            await _import_service(hass, service)
    else:
        await _import_service(hass, service)
    assert calls == [True]
    assert image.exists()
    assert tags.exists() is (change == "new sidecar")
    with closing(sqlite3.connect(storage.db)) as conn:
        assert conn.execute("SELECT 1 FROM local_art WHERE name='stale.png'").fetchone() is None
    assert storage.state.read_bytes() == READY


async def test_enrolled_sync_preserves_bulk_guard_and_recovers_registered_sidecar(
    hass, enrolled_service, monkeypatch,
):
    from custom_components.frame_curator import curator

    storage, _, original, _ = enrolled_service
    matching = original.with_name(original.name + ".tags.json")
    matching.write_text('{"tags":["winter"]}')
    others = storage.library / "known.png.tags.json"
    others.write_text('{"tags":["do not remove"]}')
    missing = storage.library / "missing.png"
    with closing(sqlite3.connect(storage.db)) as conn, conn:
        conn.execute("UPDATE local_art SET specified_tags='winter,gallery' WHERE file_path=?", (str(original),))
        conn.execute("INSERT INTO local_art(file_path) VALUES (?)", (str(missing),))
    monkeypatch.setattr(curator.ContentCurator, "_build_analyzer", lambda self: (None, "", None))
    await _import_service(hass, "sync_library")
    assert not matching.exists()
    assert others.exists()
    with closing(sqlite3.connect(storage.db)) as conn:
        assert conn.execute("SELECT 1 FROM local_art WHERE file_path=?", (str(missing),)).fetchone() == (1,)
    await _import_service(hass, "sync_library", confirm_bulk_delete=True)
    with closing(sqlite3.connect(storage.db)) as conn:
        assert conn.execute("SELECT 1 FROM local_art WHERE file_path=?", (str(missing),)).fetchone() is None
        assert conn.execute("SELECT 1 FROM local_art_deleted WHERE name='missing.png'").fetchone() == (1,)
    assert storage.generation.read_bytes() == _generation(9)
    assert storage.state.read_bytes() == READY


@pytest.mark.parametrize("change", ["file", "row"])
async def test_enrolled_sync_discards_stale_delete_plan(hass, enrolled_service, monkeypatch, change):
    storage, entry, _, _ = enrolled_service
    path = storage.library / "reappears.png"
    with closing(sqlite3.connect(storage.db)) as conn, conn:
        conn.execute("INSERT INTO local_art(file_path) VALUES (?)", (str(path),))
    writer = entry.runtime_data.primary.writer
    commit = writer.async_commit

    async def intervene(work, verify, **kwargs):
        if change == "file":
            _import_image(storage.library, path.name)
        else:
            # A change to tag provenance alone does not bump the library revision.
            with closing(sqlite3.connect(storage.db)) as conn, conn:
                conn.execute("UPDATE local_art SET specified_tags='new' WHERE file_path=?", (str(path),))
        return await commit(work, verify, **kwargs)

    monkeypatch.setattr(writer, "async_commit", intervene)
    await _import_service(hass, "sync_library", confirm_bulk_delete=True)
    with closing(sqlite3.connect(storage.db)) as conn:
        assert conn.execute(
            "SELECT specified_tags FROM local_art WHERE file_path=?", (str(path),),
        ).fetchone() == ("new" if change == "row" else "",)
        assert conn.execute("SELECT 1 FROM local_art_deleted WHERE name='reappears.png'").fetchone() is None
    assert storage.generation.read_bytes() == _generation(8)
    assert storage.state.read_bytes() == READY


@pytest.mark.parametrize("bad_path", ["outside", "noncanonical", "null", "symlink", "invalid", "null_name"])
async def test_enrolled_sync_never_deletes_untrusted_path(hass, enrolled_service, bad_path):
    storage, _, _, _ = enrolled_service
    safe = storage.library / "safe-missing.png"
    other = storage.library / "unsafe.png"
    raw = {
        "outside": str(storage.inbox / other.name),
        "noncanonical": f"{storage.library}/./{other.name}",
        "null": None,
        "symlink": str(other),
        "invalid": f"{storage.library}/bad\0name.png",
        "null_name": str(other),
    }[bad_path]
    if bad_path == "symlink":
        other.symlink_to(storage.inbox / "missing.png")
    with closing(sqlite3.connect(storage.db)) as conn, conn:
        conn.execute("INSERT INTO local_art(file_path) VALUES (?)", (str(safe),))
        rejected = conn.execute("INSERT INTO local_art(file_path) VALUES (?)", (raw,)).lastrowid
        if bad_path == "null_name":
            conn.execute("UPDATE local_art SET name = NULL WHERE rowid = ?", (rejected,))
    await _import_service(hass, "sync_library", confirm_bulk_delete=True)
    with closing(sqlite3.connect(storage.db)) as conn:
        assert conn.execute("SELECT file_path FROM local_art WHERE rowid = ?", (rejected,)).fetchone() == (raw,)
        assert conn.execute("SELECT 1 FROM local_art WHERE file_path = ?", (str(safe),)).fetchone() is None
    assert storage.state.read_bytes() == READY


@pytest.mark.parametrize("matching_row", ["exact", "null alias"])
async def test_enrolled_sync_only_exact_named_row_can_clear_sidecar(hass, enrolled_service, matching_row):
    storage, _, image, _ = enrolled_service
    tags = image.with_name(image.name + ".tags.json")
    tags.write_text('{"tags":["winter"]}')
    alias = f"{storage.library}/./{image.name}"
    with closing(sqlite3.connect(storage.db)) as conn, conn:
        conn.execute(
            "UPDATE local_art SET specified_tags = ? WHERE file_path = ?",
            ("winter" if matching_row == "exact" else "different", str(image)),
        )
        conn.execute(
            "INSERT INTO local_art(file_path, specified_tags) VALUES (?, ?)",
            (alias, "winter" if matching_row == "null alias" else "different"),
        )
        assert conn.execute("SELECT name FROM local_art WHERE file_path = ?", (alias,)).fetchone() == (None,)
    await _import_service(hass, "sync_library")
    assert tags.exists() is (matching_row == "null alias")
    assert storage.generation.read_bytes() == _generation(8 if matching_row == "exact" else 7)
    assert storage.state.read_bytes() == READY


def _sqlite_exclusive_available(path):
    script = """
import sqlite3, sys
with sqlite3.connect(f"file:{sys.argv[1]}?mode=rw", uri=True, timeout=0) as conn:
    try:
        conn.execute("BEGIN EXCLUSIVE")
    except sqlite3.OperationalError as err:
        if err.sqlite_errorcode != sqlite3.SQLITE_BUSY:
            raise
        sys.exit(2)
"""
    completed = subprocess.run([sys.executable, "-c", script, str(path)], timeout=5, check=False)
    assert completed.returncode in (0, 2)
    return completed.returncode == 0


@pytest.mark.parametrize("competing", ["scan", "admission"])
async def test_enrolled_sync_preserves_sqlite_read_lock_during_concurrent_scan(
    hass, enrolled_service, monkeypatch, competing,
):
    from custom_components.frame_curator import library_db

    storage, entry, _, _ = enrolled_service
    read_epoch = library_db.current_epoch
    started, release = threading.Event(), threading.Event()

    def hold_read_transaction(conn):
        epoch = read_epoch(conn)
        if not started.is_set():
            started.set()
            assert release.wait(10)
        return epoch

    monkeypatch.setattr(library_db, "current_epoch", hold_read_transaction)
    scan = asyncio.create_task(_import_service(hass, "sync_library"))
    try:
        assert await hass.async_add_executor_job(started.wait, 5)
        assert not _sqlite_exclusive_available(storage.db)
        if competing == "scan":
            await _import_service(hass, "sync_library")
        else:
            async def no_write(scope):
                assert not _sqlite_exclusive_available(storage.db)

            async def verified(scope):
                return True

            await entry.runtime_data.primary.writer.async_commit(no_write, verified)
        assert not _sqlite_exclusive_available(storage.db)
    finally:
        release.set()
        await scan
    assert _sqlite_exclusive_available(storage.db)


@pytest.mark.parametrize("rollback", ["proved", "claim left", "claim missing", "sidecar ctime"])
async def test_enrolled_inbox_conflict_requires_proof_of_rollback(hass, enrolled_fixture, monkeypatch, rollback):
    from custom_components.frame_curator import curator
    from custom_components.frame_curator.primary_writer import WriterUncertain

    storage, entry, _, _ = enrolled_fixture
    hass.config_entries.async_update_entry(entry, options={**entry.options, "ai_provider": "none"})
    await _load_enrolled(hass, enrolled_fixture)
    source, tags = _import_image(storage.inbox, "conflict.png")
    source_bytes, tag_bytes = source.read_bytes(), tags.read_bytes()
    with closing(sqlite3.connect(storage.db)) as conn, conn:
        conn.execute(
            "CREATE TRIGGER reject_import BEFORE INSERT ON local_art WHEN NEW.file_path LIKE '%/conflict.png' "
            "BEGIN SELECT RAISE(IGNORE); END"
        )
        revision = conn.execute("SELECT value FROM library_meta WHERE key='next_revision'").fetchone()
    move = curator._move_import_pair

    def observe_before_move(*args, **kwargs):
        assert storage.state.read_bytes() == HOLD
        assert storage.generation.read_bytes() == _generation(8)
        assert not _available_elsewhere(storage.lock, "shared")
        return move(*args, **kwargs)

    monkeypatch.setattr(curator, "_move_import_pair", observe_before_move)
    rollback_import = curator._rollback_inbox_import

    def change_before_rollback(hass, pending):
        if rollback == "claim missing":
            (pending.source_claims / source.name).unlink()
        elif rollback == "sidecar ctime":
            before = tags.lstat()
            os.utime(tags, ns=(before.st_atime_ns, before.st_mtime_ns))
            assert tags.lstat().st_ctime_ns != before.st_ctime_ns
        return rollback_import(hass, pending)

    monkeypatch.setattr(curator, "_rollback_inbox_import", change_before_rollback)
    if rollback in {"claim left", "claim missing"}:
        if rollback == "claim left":
            monkeypatch.setattr(curator, "_restore_claim", lambda *args: False)
        with pytest.raises(WriterUncertain, match="reconcile before retrying"):
            await _import_service(hass, "process_inbox")
        [held] = storage.inbox.glob(".frame-curator-*/conflict.png")
        assert held.read_bytes() == source_bytes
        assert held.with_name(tags.name).read_bytes() == tag_bytes
        if rollback == "claim missing":
            assert held.parent.name.startswith(".frame-curator-recovery-")
        assert storage.state.read_bytes() == HOLD
    else:
        await _import_service(hass, "process_inbox")
        assert source.read_bytes() == source_bytes
        assert tags.read_bytes() == tag_bytes
        assert not list(storage.inbox.glob(".frame-curator-*"))
        assert storage.state.read_bytes() == READY
    assert not (storage.library / source.name).exists()
    assert not (storage.library / tags.name).exists()
    assert not list(storage.library.glob(".frame-curator-*"))
    assert storage.generation.read_bytes() == _generation(8)
    with closing(sqlite3.connect(storage.db)) as conn:
        assert conn.execute("SELECT 1 FROM local_art WHERE name = 'conflict.png'").fetchone() is None
        assert conn.execute("SELECT value FROM library_meta WHERE key='next_revision'").fetchone() == revision


@pytest.mark.parametrize("settles_at", [1, 3], ids=["commit-readback", "before-ready"])
async def test_enrolled_inbox_uses_verified_destination_ctime_after_commit(hass, enrolled_service, monkeypatch, settles_at):
    from custom_components.frame_curator import curator
    from custom_components.frame_curator.primary_imports import EnrolledImports

    storage, _, _, _ = enrolled_service
    source, tags = _import_image(storage.inbox, "settling.png")
    original = source.read_bytes()
    dest = storage.library / source.name
    confirm = EnrolledImports._confirm_row
    confirmations = 0

    def confirm_then_change_ctime(self, epoch, path, row, specified):
        nonlocal confirmations
        confirm(self, epoch, path, row, specified)
        if path == dest:
            confirmations += 1
            if confirmations == settles_at:
                before = dest.lstat()
                os.utime(dest, ns=(before.st_atime_ns, before.st_mtime_ns))
                assert dest.lstat().st_ctime_ns != before.st_ctime_ns

    monkeypatch.setattr(EnrolledImports, "_confirm_row", confirm_then_change_ctime)
    monkeypatch.setattr(curator.ContentCurator, "_build_analyzer", lambda self: (None, "", None))
    await _import_service(hass, "process_inbox")
    assert confirmations >= settles_at and dest.read_bytes() == original
    assert not dest.with_name(tags.name).exists()
    assert not list(storage.inbox.iterdir())
    assert storage.state.read_bytes() == READY


@pytest.mark.parametrize("service", ["process_inbox", "sync_library"])
async def test_enrolled_import_reopens_cold_tag_metadata_before_admission(hass, enrolled_service, monkeypatch, service):
    from custom_components.frame_curator import curator

    from .test_tag_files import model_cold_tag_open

    storage, _, _, _ = enrolled_service
    source, tags = _import_image(storage.inbox if service == "process_inbox" else storage.library, "cold.png")
    original = source.read_bytes()
    opened = model_cold_tag_open(monkeypatch, tags, shift_mtime=True)
    monkeypatch.setattr(curator.ContentCurator, "_build_analyzer", lambda self: (None, "", None))
    await _import_service(hass, service)
    assert opened == [tags, tags]
    dest = storage.library / source.name
    assert dest.read_bytes() == original
    assert not tags.exists() and not dest.with_name(tags.name).exists()
    assert storage.state.read_bytes() == READY
    with closing(sqlite3.connect(storage.db)) as conn:
        assert conn.execute("SELECT specified_tags FROM local_art WHERE name = 'cold.png'").fetchone() == ("winter,gallery",)


@pytest.mark.parametrize("service", ["process_inbox", "sync_library"])
async def test_enrolled_import_leaves_recoverable_pair_when_row_readback_cannot_confirm(
    hass, enrolled_service, monkeypatch, service,
):
    from custom_components.frame_curator import curator
    from custom_components.frame_curator.primary_writer import WriterUncertain

    storage, _, _, _ = enrolled_service
    image, tags = _import_image(storage.inbox if service == "process_inbox" else storage.library, "unknown.png")
    with closing(sqlite3.connect(storage.db)) as conn, conn:
        conn.execute(
            "CREATE TRIGGER lose_specified AFTER INSERT ON local_art BEGIN "
            "UPDATE local_art SET specified_tags = 'wrong' WHERE rowid = NEW.rowid; END"
        )
    monkeypatch.setattr(curator.ContentCurator, "_build_analyzer", lambda self: (None, "", None))
    with pytest.raises(WriterUncertain, match="reconcile before retrying"):
        await _import_service(hass, service)
    dest = storage.library / image.name
    assert dest.is_file()
    assert dest.with_name(tags.name).read_text() == '{"tags":["Winter","gallery"]}'
    assert storage.state.read_bytes() == HOLD
    assert storage.generation.read_bytes() == _generation(8)
    assert _available_elsewhere(storage.lock)
    with pytest.raises(primary_writer.WriterBlocked, match="^Primary mutation continuity failed; re-enrollment is required$"):
        await _import_service(hass, "sync_library")
    assert storage.generation.read_bytes() == _generation(8)


async def test_enrolled_import_cancellation_keeps_scope_until_worker_settles(
    hass, enrolled_service, monkeypatch,
):
    from custom_components.frame_curator import curator

    storage, entry, _, _ = enrolled_service
    source, _ = _import_image(storage.inbox, "cancel.png")
    finish = curator._finish_inbox_import
    started = threading.Event()
    release = threading.Event()

    def hold_after_registration(*args):
        started.set()
        assert release.wait(10)
        return finish(*args)

    monkeypatch.setattr(curator, "_finish_inbox_import", hold_after_registration)
    monkeypatch.setattr(curator.ContentCurator, "_build_analyzer", lambda self: (None, "", None))
    client = api.SamsungFrameClient(hass, "192.0.2.1")
    client.set_local_db_path(str(storage.db))
    task = asyncio.create_task(curator.ContentCurator(hass, entry, client).async_process_inbox())
    try:
        assert await hass.async_add_executor_job(started.wait, 5)
        task.cancel()
        await asyncio.sleep(0)
        task.cancel()
        assert not task.done()
        assert not _available_elsewhere(storage.lock, "shared")
        assert not curator_lock(hass).available()
        assert storage.state.read_bytes() == HOLD
        assert storage.generation.read_bytes() == _generation(8)
    finally:
        release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert not source.exists()
    assert (storage.library / source.name).is_file()
    assert _available_elsewhere(storage.lock)
    assert storage.state.read_bytes() == HOLD


async def test_enrolled_frame_upload_tracks_off_gate_and_rejects_alias(hass, enrolled_service, monkeypatch):
    storage, _, _, _ = enrolled_service
    frame_db = Path(entry_database_path(hass, "enrolled-offline"))
    art = _UploadArt()
    monkeypatch.setitem(sys.modules, "samsungtvws", _fake_samsungtvws(art))
    client = api.SamsungFrameClient(hass, "192.0.2.1")
    client.set_db_path(str(frame_db))
    client.set_local_db_path(str(storage.db))
    image = io.BytesIO()
    Image.new("RGB", (64, 36), "navy").save(image, "JPEG")
    db_before = storage.db.read_bytes()
    with _held_elsewhere(storage.lock):
        assert await client.async_upload_image(image.getvalue(), tags="frame tag", crop_fp="crop") == "MY_OK"
    with closing(sqlite3.connect(frame_db)) as conn:
        assert conn.execute("SELECT content_id, on_tv, tags, crop_fp FROM art_library").fetchall() == [
            ("MY_OK", 1, "frame tag", "crop"),
        ]
    frame_db.unlink()
    frame_db.hardlink_to(storage.db)
    with pytest.raises(ServiceValidationError, match="unsafe file"):
        await client.async_track_art("MY_OTHER")
    assert storage.db.read_bytes() == db_before
    assert storage.generation.read_bytes() == _generation(7)


async def test_enrolled_keeps_share_original_without_persisting_digest(
    hass, enrolled_service, hass_client_no_auth,
):
    storage, _, original, token = enrolled_service
    http = await hass_client_no_auth()
    headers = {"Authorization": f"Bearer {token}"}
    path = "/api/frame_curator/share"
    with _held_elsewhere(storage.lock):
        response = await http.get(f"{path}/image/art.png", headers=headers)
        assert response.status == 200
        assert await response.read() == original.read_bytes()
        assert "ETag" not in response.headers
        known = storage.library / "known.png"
        etag = f'"{hashlib.sha256(known.read_bytes()).hexdigest()}"'
        response = await http.get(f"{path}/image/known.png", headers={**headers, "If-None-Match": etag})
        assert response.status == 200
        assert await response.read() == known.read_bytes()
        assert "ETag" not in response.headers
        response = await http.get(f"{path}/thumb/art.png", headers=headers)
        assert response.status == 503
    with closing(sqlite3.connect(storage.db)) as conn:
        assert conn.execute("SELECT sha256 FROM local_art WHERE name='art.png'").fetchone() == (None,)
    assert storage.generation.read_bytes() == _generation(7)


async def test_enrolled_prepared_and_verified_legacy_authority_cannot_write(hass, enrolled_service):
    storage, entry, _, _ = enrolled_service
    capability = entry.runtime_data.verified_artwork
    with pytest.raises(ServiceValidationError, match="prepared"):
        capability.enable_prepared_artwork(SimpleNamespace(try_read=lambda: pytest.fail("opened shared lease")))
    async with curator_lock(hass):
        with pytest.raises(ServiceValidationError, match="Legacy verified artwork guard"):
            async with asyncio.timeout(1), capability.async_guard(external_writers_excluded=True):
                pytest.fail("The caller-supplied lease reached the legacy write guard")
    assert storage.generation.read_bytes() == _generation(7)


@pytest.fixture
async def verified_enrolled(hass, enrolled_fixture):
    storage, entry, original, _ = enrolled_fixture
    hass.config.media_dirs = {"fixture": str(storage.library)}
    storage.enrollment["coverage_version"] = 1
    with closing(sqlite3.connect(storage.db)) as conn, conn:
        conn.execute(
            "UPDATE local_art SET tags='first,sea', specified_tags='first', ai_tags='sea' WHERE name='art.png'",
        )
    await _load_enrolled(hass, enrolled_fixture)
    return storage, entry, _art_identity(original)


def _art_identity(path):
    content = path.read_bytes()
    return hashlib.sha256(content).hexdigest(), len(content)


def _verified(hass, entry):
    cap = verified_artwork.get_verified_artwork(hass, entry.entry_id)
    assert cap is not None, "the matching offline coverage version must admit this runtime"
    return cap


async def test_enrolled_verified_requires_offline_coverage(hass, enrolled_service):
    _, entry, _, _ = enrolled_service
    assert verified_artwork.get_verified_artwork(hass, entry.entry_id) is None
    with pytest.raises(ServiceValidationError):
        entry.runtime_data.verified_artwork.enable_prepared_artwork()


async def test_verified_read_and_last_check_preserve_live_sqlite_reader_lock(hass, verified_enrolled):
    storage, entry, _ = verified_enrolled
    with closing(sqlite3.connect(storage.db)) as reader:
        reader.execute("BEGIN")
        assert reader.execute("SELECT COUNT(*) FROM local_art").fetchone() == (2,)
        assert not _sqlite_can_begin_exclusive_elsewhere(storage.db)
        async with _verified(hass, entry).async_read_guard() as guard:
            assert (await guard.async_read_exact("art.png")).artwork is not None
            assert guard.still_trusted()
            assert not _sqlite_can_begin_exclusive_elsewhere(storage.db)
        assert not _sqlite_can_begin_exclusive_elsewhere(storage.db)
    assert _sqlite_can_begin_exclusive_elsewhere(storage.db)


async def test_enrolled_read_prepared_and_provenance_under_real_shared_gate(hass, verified_enrolled, monkeypatch):
    storage, entry, identity = verified_enrolled
    storage.db.chmod(0o400)
    cap = _verified(hass, entry)
    assert cap._prepared is None
    prepared = cap.enable_prepared_artwork()
    assert await prepared.async_prepare_slice(1, (identity[1],)) == "ready"
    async with cap.async_read_guard() as guard:
        assert guard.still_trusted()
        assert _available_elsewhere(storage.lock, "shared") and not _available_elsewhere(storage.lock)
        evidence = (await guard.async_read_exact("art.png")).artwork
        matches = await guard.async_combined_tag_matches(" SEA ")
        assert [(row.name, row.combined_tags, row.specified_tags, row.ai_tags) for row in matches.matches] == [
            ("art.png", "first,sea", "first", "sea"),
        ]
        assert (await guard.async_add_specified(evidence, ["sea"])).status == "unknown"
        assert (await cap.async_add_specified(evidence, ["sea"])).status == "unknown"
    assert not guard.still_trusted()
    assert _available_elsewhere(storage.lock)

    def unexpected_hash(*_args):
        pytest.fail("a prepared lookup hashed artwork")

    monkeypatch.setattr(verified_artwork._Inventory, "digest", unexpected_hash)
    async with prepared.async_read_guard() as guard:
        assert guard.still_trusted()
        assert (await guard.async_lookup_many((identity,)))[identity].artwork == evidence
    assert storage.generation.read_bytes() == _generation(7)
    assert not list(storage.db.parent.glob("art_library.db-*"))


@pytest.mark.parametrize("tags,combined,revision_delta", [(["sea"], "first,sea", 0), (["sky"], "first,sky,sea", 1)])
async def test_enrolled_add_consumes_generation_and_signals_only_after_release(
    hass, verified_enrolled, monkeypatch, tags, combined, revision_delta,
):
    storage, entry, identity = verified_enrolled
    cap = _verified(hass, entry)
    async with cap.async_read_guard() as guard:
        evidence = (await guard.async_read_exact("art.png")).artwork
        matches = await guard.async_combined_tag_matches("sea")

    observations = []

    @callback
    def require_export(entry_id, generation):
        observations.append((entry_id, generation, curator_lock(hass).locked(), _available_elsewhere(storage.lock)))

    cancel = async_dispatcher_connect(hass, "frame_curator_verified_artwork_export_required", require_export)
    entry.async_on_unload(cancel)
    write = verified_artwork._write_tags

    def observe(*args):
        assert storage.generation.read_bytes() == _generation(8)
        assert storage.state.read_bytes() == HOLD
        assert not _available_elsewhere(storage.lock, "shared")
        return write(*args)

    monkeypatch.setattr(verified_artwork, "_write_tags", observe)
    with _held_elsewhere(storage.lock, "shared"):
        assert (await cap.async_add_specified(evidence, tags, expected_matches=(matches,))).status == "unknown"
    assert storage.generation.read_bytes() == _generation(7)
    result = await cap.async_add_specified(evidence, tags, expected_matches=(matches,))
    await hass.async_block_till_done()
    assert result.status == "added"
    assert result.artwork.sha256 == identity[0]
    with closing(sqlite3.connect(storage.db)) as conn:
        assert conn.execute(
            "SELECT tags, specified_tags, ai_tags, revision FROM local_art WHERE name='art.png'",
        ).fetchone() == (combined, f"first,{tags[0]}", "sea", evidence.revision + revision_delta)
    assert observations == [(entry.entry_id, (ENROLLMENT_ID, 8), False, True)]
    assert storage.state.read_bytes() == READY
    retry = await cap.async_add_specified(result.artwork, tags)
    assert retry.status == "already_specified"
    assert (await cap.async_add_specified(evidence, tags)).status == "conflict"
    await hass.async_block_till_done()
    assert len(observations) == 1


@pytest.mark.parametrize("fault", ["generation", "storage", "hold", "expiry", "coverage"])
async def test_enrolled_prepared_rechecks_trust_after_a_successful_read(hass, verified_enrolled, monkeypatch, fault):
    storage, entry, identity = verified_enrolled
    monkeypatch.setattr(hass.config_entries, "async_schedule_reload", lambda *_: None)
    cap = _verified(hass, entry)
    clock = [1.0]
    monkeypatch.setattr(prepared_artwork, "monotonic", lambda: clock[0])
    prepared = cap.enable_prepared_artwork()
    assert await prepared.async_prepare_slice(1, (identity[1],)) == "ready"
    async with prepared.async_read_guard() as guard:
        assert (await guard.async_lookup_many((identity,)))[identity].status == "unique"
        if fault == "generation":
            storage.generation.write_bytes(_generation(8))
        elif fault == "storage":
            storage.db.rename(storage.db.with_suffix(".displaced"))
            storage.db.touch()
        elif fault == "hold":
            storage.state.write_bytes(HOLD)
        elif fault == "coverage":
            updated = {**storage.enrollment, "coverage_version": 2}
            hass.config_entries.async_update_entry(entry, options={**entry.options, ENROLLMENT: updated})
        else:
            clock[0] = 5.0
        assert not guard.still_trusted()
        assert await guard.async_lookup_many((identity,)) is None
    assert not guard.still_trusted()
    assert _available_elsewhere(storage.lock)


async def test_verified_read_runs_full_storage_checks_off_event_loop(hass, verified_enrolled, monkeypatch):
    _, entry, _ = verified_enrolled
    storage = entry.runtime_data.primary.writer.storage
    full_snapshot = storage._reader_snapshot
    gate_records = storage._gate_records
    from threading import get_ident

    loop_thread = get_ident()
    threads = []

    def record(fn, *args, **kwargs):
        threads.append(get_ident())
        return fn(*args, **kwargs)

    monkeypatch.setattr(storage, "_reader_snapshot", lambda *a, **kw: record(full_snapshot, *a, **kw))
    monkeypatch.setattr(storage, "_gate_records", lambda *a, **kw: record(gate_records, *a, **kw))
    async with _verified(hass, entry).async_read_guard() as guard:
        assert guard.mutation_generation() == (ENROLLMENT_ID, 7)
        assert (await guard.async_read_exact("art.png")).status == "unique"

    assert threads and loop_thread not in threads


async def test_enrolled_prepared_discards_previous_generation_and_rejects_rollback(hass, verified_enrolled):
    storage, entry, identity = verified_enrolled
    cap = _verified(hass, entry)
    prepared = cap.enable_prepared_artwork()
    sizes = (identity[1],)
    assert await prepared.async_prepare_slice(1, sizes) == "ready"
    async with prepared.async_read_guard() as guard:
        evidence = (await guard.async_lookup_many((identity,)))[identity].artwork
    assert (await cap.async_add_specified(evidence, ["sea"])).status == "added"
    async with prepared.async_read_guard() as guard:
        assert guard is None
    assert await prepared.async_prepare_slice(2, sizes) == "ready"
    storage.generation.write_bytes(_generation(7))
    async with prepared.async_read_guard() as guard:
        assert guard is None
    assert await prepared.async_prepare_slice(3, sizes) == "unknown"
    async with cap.async_read_guard() as guard:
        assert guard is None


async def test_enrolled_prepared_warmup_does_not_cross_writer_generation(hass, verified_enrolled, monkeypatch):
    storage, entry, identity = verified_enrolled
    other = storage.library / "warmup.png"
    other.write_bytes(b"x" * identity[1])
    with closing(sqlite3.connect(storage.db)) as conn, conn:
        conn.execute("INSERT INTO local_art(file_path) VALUES (?)", (str(other),))
    monkeypatch.setattr(verified_artwork, "_MAX_HASH_BYTES", identity[1])
    prepared = _verified(hass, entry).enable_prepared_artwork()
    sizes = (identity[1],)
    assert await prepared.async_prepare_slice(1, sizes) == "pending"
    await _crop_service(hass, "whole")
    assert storage.generation.read_bytes() == _generation(8)
    assert await prepared.async_prepare_slice(1, sizes) == "unknown"
    async with prepared.async_read_guard() as guard:
        assert guard is None
    for _ in range(4):
        status = await prepared.async_prepare_slice(2, sizes)
        if status != "pending":
            break
    assert status == "ready"
    async with prepared.async_read_guard() as guard:
        assert guard.mutation_generation() == (ENROLLMENT_ID, 8)


async def test_observed_generation_rollback_blocks_cold_readmission_in_same_ha(hass, verified_enrolled):
    storage, entry, _ = verified_enrolled
    await _crop_service(hass, "whole")
    assert storage.generation.read_bytes() == _generation(8)
    assert await hass.config_entries.async_unload(entry.entry_id)
    storage.generation.write_bytes(_generation(7))
    with pytest.raises(ConfigEntryNotReady, match=CONTINUITY_DISAGREES):
        await setup.async_setup_library(hass, entry)
    assert library_runtime(hass) is None


@pytest.mark.parametrize("fault", ["missing", "malformed", "foreign", "exhausted", "sidecar"])
async def test_enrolled_verified_reads_fail_closed_on_missing_prerequisites(hass, verified_enrolled, fault):
    storage, entry, identity = verified_enrolled
    cap = _verified(hass, entry)
    prepared = cap.enable_prepared_artwork()
    assert await prepared.async_prepare_slice(1, (identity[1],)) == "ready"
    if fault == "missing":
        storage.generation.unlink()
    elif fault == "malformed":
        storage.generation.write_bytes(b"bad generation")
    elif fault == "foreign":
        storage.generation.write_bytes(_generation(7, "b" * 32))
    elif fault == "exhausted":
        storage.generation.write_bytes(_generation(2**63 - 1))
    else:
        storage.db.with_suffix(".db-journal").write_bytes(b"offline recovery required")
    before = {item: item.read_bytes() for directory in (storage.gate, storage.db.parent) for item in directory.iterdir()}
    async with cap.async_read_guard() as guard:
        assert guard is None
    async with prepared.async_read_guard() as guard:
        assert guard is None
    assert {item: item.read_bytes() for item in before} == before
    assert _available_elsewhere(storage.lock)


async def test_enrolled_prepared_busy_does_not_wait_or_hash(hass, verified_enrolled):
    storage, entry, identity = verified_enrolled
    cap = _verified(hass, entry)
    prepared = cap.enable_prepared_artwork()
    sizes = (identity[1],)
    with _held_elsewhere(storage.lock):
        async with asyncio.timeout(1):
            assert await prepared.async_prepare_slice(1, sizes) == "busy"
            async with cap.async_read_guard() as guard:
                assert guard is None
    assert await prepared.async_prepare_slice(1, sizes) == "ready"


async def test_enrolled_read_releases_shared_lease_in_queued_handoff(hass, verified_enrolled, monkeypatch):
    storage, entry, _ = verified_enrolled
    cap = _verified(hass, entry)
    lock = curator_lock(hass)
    try_acquire = lock.try_acquire
    queued, acquired = asyncio.Event(), asyncio.Event()
    waiter = None

    async def wait_for_curator():
        queued.set()
        async with lock:
            assert _available_elsewhere(storage.lock)
            acquired.set()

    async def observe_handoff():
        nonlocal waiter
        assert not _available_elsewhere(storage.lock)
        async with lock:
            waiter = asyncio.create_task(wait_for_curator())
            await queued.wait()
        assert not lock.locked() and not acquired.is_set()
        return await try_acquire()

    monkeypatch.setattr(lock, "try_acquire", observe_handoff)
    try:
        async with asyncio.timeout(2), cap.async_read_guard() as guard:
            assert guard is None
            assert not acquired.is_set()
            assert _available_elsewhere(storage.lock)
    finally:
        if waiter is not None:
            await waiter
    assert acquired.is_set()


@pytest.mark.parametrize("changed", ["bytes", "duplicate", "provenance", "matches", "forged-match"])
async def test_enrolled_add_rechecks_exact_inputs_inside_exclusive_scope(hass, verified_enrolled, changed):
    storage, entry, _ = verified_enrolled
    cap = _verified(hass, entry)
    async with cap.async_read_guard() as guard:
        evidence = (await guard.async_read_exact("art.png")).artwork
        matches = await guard.async_combined_tag_matches("sea")
    # Inject changes without touching the generation. These deliberately ignore
    # the publisher protocol to exercise the independent commit predicates.
    with closing(sqlite3.connect(storage.db)) as conn, conn:
        if changed == "bytes":
            (storage.library / "art.png").write_bytes(b"changed bytes")
        elif changed in ("duplicate", "matches"):
            other = storage.library / "other.png"
            other.write_bytes((storage.library / "art.png").read_bytes() if changed == "duplicate" else b"other")
            conn.execute(
                "INSERT INTO local_art(file_path, tags, specified_tags, ai_tags) VALUES (?, 'sea', '', 'sea')",
                (str(other),),
            )
        elif changed == "provenance":
            conn.execute("UPDATE local_art SET specified_tags='first,sea' WHERE name='art.png'")
            assert conn.execute("SELECT revision FROM local_art WHERE name='art.png'").fetchone() == (evidence.revision,)
        else:
            matches = replace(matches, matches=())
    before = storage.db.read_bytes()
    result = await cap.async_add_specified(evidence, ["sky"], expected_matches=(matches,))
    assert (result.status, result.artwork) == ("conflict", None)
    assert storage.db.read_bytes() == before
    assert storage.generation.read_bytes() == _generation(8)
    assert storage.state.read_bytes() == READY


async def test_enrolled_read_rejects_replaced_ready_record_at_same_generation(hass, verified_enrolled):
    storage, entry, identity = verified_enrolled
    cap = _verified(hass, entry)
    prepared = cap.enable_prepared_artwork()
    assert await prepared.async_prepare_slice(1, (identity[1],)) == "ready"
    replacement = storage.state.with_name("other.state")
    replacement.write_bytes(READY)
    replacement.chmod(0o600)
    replacement.replace(storage.state)
    async with prepared.async_read_guard() as guard:
        assert guard is None
    async with cap.async_read_guard() as guard:
        assert guard is None


async def test_only_the_issued_enrolled_artwork_guard_can_use_its_scope(hass, verified_enrolled):
    storage, entry, _ = verified_enrolled
    cap = _verified(hass, entry)
    before = storage.db.read_bytes()
    async with cap.async_read_guard() as guard:
        evidence = (await guard.async_read_exact("art.png")).artwork
        unissued = verified_artwork.GuardedArtwork(cap, True)
        assert (await unissued.async_add_specified(evidence, ["sea"])).status == "unknown"
        assert (await unissued.async_read_exact("art.png")).status == "unknown"
        assert guard.still_trusted()
    assert storage.db.read_bytes() == before
    assert storage.generation.read_bytes() == _generation(7)


def _replace_with_identical_record(path):
    replacement = path.with_name("replacement-record")
    replacement.write_bytes(path.read_bytes())
    replacement.chmod(0o600)
    replacement.replace(path)


@pytest.mark.parametrize("record", ["state", "generation"])
@pytest.mark.parametrize("checkpoint", ["startup", "commit"])
async def test_first_read_refuses_replaced_gate_record_at_same_counter(hass, verified_enrolled, checkpoint, record):
    storage, entry, _ = verified_enrolled
    cap = _verified(hass, entry)
    if checkpoint == "commit":
        await _crop_service(hass, "whole")
    previous = storage.generation.read_bytes()
    _replace_with_identical_record(getattr(storage, record))
    async with cap.async_read_guard() as guard:
        assert guard is None
    reason = CONTINUITY_DISAGREES if checkpoint == "startup" else "re-enrollment"
    with pytest.raises(ServiceValidationError, match=reason):
        await _crop_service(hass, "whole")
    assert storage.generation.read_bytes() == previous


async def test_ready_record_identities_are_registered_under_the_exclusive_gate(hass, enrolled_fixture, monkeypatch):
    storage, _, _, _ = enrolled_fixture
    storage.enrollment["coverage_version"] = 1
    observe = primary_writer._observe_generation
    snapshots = []

    def observe_locked(ha, enrollment, counter, records=None):
        if records is not None:
            assert storage.state.read_bytes() == READY
            assert not _available_elsewhere(storage.lock, "shared")
            snapshots.append((counter, records))
        observe(ha, enrollment, counter, records)

    monkeypatch.setattr(primary_writer, "_observe_generation", observe_locked)
    await _load_enrolled(hass, enrolled_fixture)
    assert [counter for counter, _ in snapshots] == [7]
    await _crop_service(hass, "whole")
    assert [counter for counter, _ in snapshots] == [7, 7, 8]
    assert all(before != after for before, after in zip(snapshots[0][1], snapshots[-1][1], strict=True))


@pytest.mark.parametrize("record", ["state", "generation"])
async def test_commit_refuses_gate_record_replaced_during_hold(hass, verified_enrolled, monkeypatch, record):
    storage, entry, _ = verified_enrolled
    add = verified_artwork._add_specified
    cap = _verified(hass, entry)
    async with cap.async_read_guard() as guard:
        evidence = (await guard.async_read_exact("art.png")).artwork

    def replace_after_work(*args):
        outcome = add(*args)
        _replace_with_identical_record(getattr(storage, record))
        return outcome

    monkeypatch.setattr(verified_artwork, "_add_specified", replace_after_work)
    assert (await cap.async_add_specified(evidence, ["sea"])).status == "unknown"
    assert storage.state.read_bytes() == HOLD
    assert _available_elsewhere(storage.lock)


async def test_enrolled_add_hash_budget_refuses_before_writing_without_holding_primary(hass, verified_enrolled):
    storage, entry, _ = verified_enrolled
    cap = _verified(hass, entry)
    size = 20 * 1024 * 1024
    with (storage.library / "art.png").open("r+b") as file:
        file.truncate(size)
    with closing(sqlite3.connect(storage.db)) as conn, conn:
        for index in range(6):
            other = storage.library / f"budget-{index}.png"
            with other.open("wb") as file:
                file.write(bytes([index]))
                file.truncate(size)
            conn.execute("INSERT INTO local_art(file_path) VALUES (?)", (str(other),))
    async with cap.async_read_guard() as guard:
        evidence = (await guard.async_read_exact("art.png")).artwork
        assert evidence.size == size
    before = storage.db.read_bytes()
    assert (await cap.async_add_specified(evidence, ["sea"])).status == "unknown"
    assert storage.db.read_bytes() == before
    assert storage.generation.read_bytes() == _generation(8)
    assert storage.state.read_bytes() == READY
    assert _available_elsewhere(storage.lock)
    assert (await _crop_service(hass, "whole"))["name"] == "art.png"


def _exports_after_release(hass, storage, entry):
    signals = []

    @callback
    def received(entry_id, generation):
        signals.append((
            entry_id, generation, curator_lock(hass).locked(), _available_elsewhere(storage.lock),
        ))

    entry.async_on_unload(async_dispatcher_connect(
        hass, verified_artwork.SIGNAL_VERIFIED_ARTWORK_EXPORT_REQUIRED, received,
    ))
    return signals


@pytest.mark.parametrize("committed", [False, True])
async def test_verified_sqlite_commit_error_never_claims_success(hass, verified_enrolled, monkeypatch, committed):
    storage, entry, _ = verified_enrolled
    cap = _verified(hass, entry)
    async with cap.async_read_guard() as guard:
        evidence = (await guard.async_read_exact("art.png")).artwork
    signals = _exports_after_release(hass, storage, entry)
    locked_db = verified_artwork._locked_db

    class CommitFault:
        def __init__(self, connection):
            self.connection = connection

        def __getattr__(self, name):
            return getattr(self.connection, name)

        def commit(self):
            assert storage.state.read_bytes() == HOLD
            assert not _available_elsewhere(storage.lock, "shared")
            if committed:
                self.connection.commit()
            raise sqlite3.OperationalError("injected commit error")

    @contextmanager
    def with_commit_fault(*args, **kwargs):
        with locked_db(*args, **kwargs) as conn:
            yield CommitFault(conn)

    monkeypatch.setattr(verified_artwork, "_locked_db", with_commit_fault)
    result = await cap.async_add_specified(evidence, ["sea"])
    assert (result.status, result.artwork) == ("unknown", None)
    await hass.async_block_till_done()
    assert signals == ([(entry.entry_id, (ENROLLMENT_ID, 8), False, True)] if committed else [])
    assert storage.generation.read_bytes() == _generation(8)
    assert storage.state.read_bytes() == HOLD
    with closing(sqlite3.connect(storage.db)) as conn:
        assert conn.execute("SELECT specified_tags FROM local_art WHERE name='art.png'").fetchone() == (
            "first,sea" if committed else "first",
        )
    async with cap.async_read_guard() as guard:
        assert guard is None

    _replace_hold_with_ready(storage)
    async with cap.async_read_guard() as guard:
        assert guard is None
    assert storage.generation.read_bytes() == _generation(8)


def _replace_hold_with_ready(storage):
    replacement = storage.state.with_name("replacement-ready")
    replacement.write_bytes(READY)
    replacement.chmod(0o600)
    replacement.replace(storage.state)


@pytest.mark.parametrize("admission", ["read", "write", "reload"])
async def test_verified_failed_finalization_exports_committed_change_after_release(
    hass, verified_enrolled, monkeypatch, admission,
):
    storage, entry, _ = verified_enrolled
    cap = _verified(hass, entry)
    async with cap.async_read_guard() as guard:
        evidence = (await guard.async_read_exact("art.png")).artwork
    signals = _exports_after_release(hass, storage, entry)
    sync = os.fsync
    gate_info = storage.gate.stat()
    failed = []

    def fail_ready_directory_sync(fd):
        if os.path.samestat(os.fstat(fd), gate_info) and storage.state.read_bytes() == READY:
            assert not _available_elsewhere(storage.lock, "shared")
            failed.append(True)
            raise OSError("injected ready directory fsync failure")
        return sync(fd)

    with monkeypatch.context() as patch:
        patch.setattr(coordination.os, "fsync", fail_ready_directory_sync)
        result = await cap.async_add_specified(evidence, ["sea"])
    assert (result.status, result.artwork) == ("unknown", None)
    await hass.async_block_till_done()
    assert failed == [True]
    assert signals == [(entry.entry_id, (ENROLLMENT_ID, 8), False, True)]
    assert storage.generation.read_bytes() == _generation(8)
    assert storage.state.read_bytes() == HOLD
    with closing(sqlite3.connect(storage.db)) as conn:
        assert conn.execute("SELECT specified_tags FROM local_art WHERE name='art.png'").fetchone() == ("first,sea",)
    async with cap.async_read_guard() as guard:
        assert guard is None

    # Simulate another participant replacing the restored hold without an
    # enrollment change. Exercise each first attempt on a fresh fixture.
    _replace_hold_with_ready(storage)
    before = storage.db.read_bytes()
    if admission == "read":
        async with cap.async_read_guard() as guard:
            assert guard is None
    elif admission == "write":
        with pytest.raises(ServiceValidationError, match="re-enrollment is required"):
            await _crop_service(hass, "whole")
    else:
        assert not await hass.config_entries.async_reload(entry.entry_id)
        assert entry.state is ConfigEntryState.SETUP_RETRY
        assert library_runtime(hass) is None
    assert storage.state.read_bytes() == READY
    assert storage.generation.read_bytes() == _generation(8)
    assert storage.db.read_bytes() == before
    assert _available_elsewhere(storage.lock)


@pytest.mark.parametrize("cancelled", [False, True])
async def test_verified_cleanup_error_blocks_admission_even_when_ready(hass, verified_enrolled, monkeypatch, cancelled):
    storage, entry, _ = verified_enrolled
    cap = _verified(hass, entry)
    async with cap.async_read_guard() as guard:
        evidence = (await guard.async_read_exact("art.png")).artwork
    signals = _exports_after_release(hass, storage, entry)
    track_close = coordination._track_close
    sync = os.fsync
    gate_info = storage.gate.stat()
    cancellation_sent = threading.Event()

    def report_lock_cleanup_error(stack, fd, name, errors):
        if name == "lock":
            # Run after the real descriptor close. Report an uncertain release
            # without leaving a real descriptor or a lock behind in the fixture.
            stack.callback(errors.append, (name, OSError("injected lock cleanup error")))
        return track_close(stack, fd, name, errors)

    with monkeypatch.context() as patch:
        patch.setattr(coordination, "_track_close", report_lock_cleanup_error)
        if cancelled:
            def cancel_commit():
                task.cancel()
                cancellation_sent.set()

            def sync_then_cancel(fd):
                sync(fd)
                if os.path.samestat(os.fstat(fd), gate_info) and storage.state.read_bytes() == READY:
                    hass.loop.call_soon_threadsafe(cancel_commit)
                    assert cancellation_sent.wait(5)

            patch.setattr(coordination.os, "fsync", sync_then_cancel)
        task = asyncio.create_task(cap.async_add_specified(evidence, ["sea"]))
        if cancelled:
            with pytest.raises(asyncio.CancelledError):
                await task
        else:
            result = await task
            assert (result.status, result.artwork) == ("unknown", None)
    await hass.async_block_till_done()
    assert signals == [(entry.entry_id, (ENROLLMENT_ID, 8), False, True)]
    assert storage.state.read_bytes() == READY
    async with cap.async_read_guard() as guard:
        assert guard is None
    with pytest.raises(ServiceValidationError, match="re-enrollment is required"):
        await _crop_service(hass, "whole")
    assert storage.generation.read_bytes() == _generation(8)


def test_legacy_standalone_gate_streams_large_mount_table(storage, tmp_path, monkeypatch):
    mount_id = _pin(storage.gate)[0]
    fake_mountinfo = tmp_path / "mountinfo"
    with fake_mountinfo.open("w") as file:
        for index in range(15000):
            file.write(f"{1000000 + index} 1 0:1 / /synthetic/{'p' * 80} ro - tmpfs none ro\n")
        file.write(f"{mount_id} 1 0:2 / /storage rw - ext4 offline rw\n")
    assert fake_mountinfo.stat().st_size > 1024 * 1024
    mountinfo_name = "/proc/self/mountinfo"
    os_open = os.open

    def fake_os_open(path, *args, **kwargs):
        return os_open(fake_mountinfo if path == mountinfo_name else path, *args, **kwargs)

    def fake_open(path, *args, **kwargs):
        return open(fake_mountinfo if path == mountinfo_name else path, *args, **kwargs)

    monkeypatch.setattr(coordination.os, "open", fake_os_open)
    monkeypatch.setattr(coordination, "open", fake_open, raising=False)
    with coordination._lease(str(storage.gate), (storage.library, storage.inbox), [None]) as directory:
        assert storage.state.read_bytes() == READY
        coordination.ConsumerEffects(directory).begin()
        assert storage.state.read_bytes() == HOLD
        assert not _available_elsewhere(storage.lock, "shared")
    assert _available_elsewhere(storage.lock)


async def test_enrolled_shutdown_drains_pending_shared_acquisition(hass, verified_enrolled, monkeypatch):
    storage, entry, _ = verified_enrolled
    cap = _verified(hass, entry)
    writer = entry.runtime_data.primary.writer
    original = writer.storage._open_storage
    holding, shutdown_started, resume = asyncio.Event(), asyncio.Event(), threading.Event()

    def pause_after_open(*args, **kwargs):
        result = original(*args, **kwargs)
        hass.loop.call_soon_threadsafe(holding.set)
        assert resume.wait(5)
        return result

    async def read():
        async with cap.async_read_guard() as guard:
            assert guard is None

    async def shut_down():
        shutdown_started.set()
        await writer.async_shutdown()

    monkeypatch.setattr(writer.storage, "_open_storage", pause_after_open)
    reader = asyncio.create_task(read())
    shutdown = None
    try:
        await asyncio.wait_for(holding.wait(), 5)
        shutdown = asyncio.create_task(shut_down())
        await asyncio.wait_for(shutdown_started.wait(), 5)
        assert entry.runtime_data.retiring
        reader.cancel()
        for _ in range(3):
            await asyncio.sleep(0)
        assert not shutdown.done()
        assert not _available_elsewhere(storage.lock)
    finally:
        resume.set()
        if shutdown is not None:
            await shutdown
        with pytest.raises(asyncio.CancelledError):
            await reader
    assert _available_elsewhere(storage.lock)


@pytest.mark.parametrize("acquisition", ["verified", "share"])
async def test_ha_stop_event_drains_shared_acquisition_before_open(
    hass, verified_enrolled, enrolled_fixture, hass_client_no_auth, monkeypatch, acquisition,
):
    from custom_components.frame_curator import primary_share

    storage, entry, _ = verified_enrolled
    runtime = entry.runtime_data
    writer = runtime.primary.writer
    cap = _verified(hass, entry)
    await _crop_service(hass, "whole")
    assert storage.continuity.read_bytes() == _continuity_record(8)
    opening, holding = asyncio.Event(), asyncio.Event()
    stop_started = asyncio.Event()
    open_gate, return_descriptors = threading.Event(), threading.Event()
    acquisitions = []
    stop_writer = writer.async_shutdown

    async def observe_writer_stop():
        stop_started.set()
        await stop_writer()

    monkeypatch.setattr(writer, "async_shutdown", observe_writer_stop)

    def pause_acquisition(original):
        def paused(*args, **kwargs):
            acquisitions.append(True)
            hass.loop.call_soon_threadsafe(opening.set)
            assert open_gate.wait(5)
            result = original(*args, **kwargs)
            hass.loop.call_soon_threadsafe(holding.set)
            assert return_descriptors.wait(5)
            return result

        return paused

    if acquisition == "share":
        monkeypatch.setattr(primary_share, "_open", pause_acquisition(primary_share._open))
        http = await hass_client_no_auth()
        token = enrolled_fixture[-1]

        async def read():
            response = await http.get(
                "/api/frame_curator/share/library", headers={"Authorization": f"Bearer {token}"},
            )
            assert response.status == 503

        async def refused():
            # HA also stops its HTTP server on this event. Exercise the
            # publication lease directly for requests that arrive too late.
            with pytest.raises(primary_writer.WriterBlocked, match="no longer current"):
                async with primary_share.async_published_read(hass, runtime.primary):
                    pytest.fail("A retiring Primary admitted a Share lease")
    else:
        monkeypatch.setattr(writer.storage, "_open_storage", pause_acquisition(writer.storage._open_storage))

        async def read():
            async with cap.async_read_guard() as guard:
                assert guard is None

        refused = read

    pending = asyncio.create_task(read())
    shutdown = None
    try:
        await asyncio.wait_for(opening.wait(), 5)
        hass.bus.async_fire(EVENT_HOMEASSISTANT_STOP)
        await asyncio.wait_for(stop_started.wait(), 5)
        assert runtime.retiring
        shutdown = runtime.stop_task
        _, unfinished = await asyncio.wait((shutdown,), timeout=0.05)
        assert shutdown in unfinished
        assert _available_elsewhere(storage.lock)
        await asyncio.wait_for(refused(), 5)
        open_gate.set()
        await asyncio.wait_for(holding.wait(), 5)
        assert not shutdown.done()
        assert not _available_elsewhere(storage.lock)
        assert storage.continuity.read_bytes() == _continuity_record(8)
        return_descriptors.set()
        await asyncio.wait_for(shutdown, 5)
        assert _available_elsewhere(storage.lock)
    finally:
        open_gate.set()
        return_descriptors.set()
        if shutdown is not None:
            await asyncio.wait_for(shutdown, 5)
        await asyncio.wait_for(pending, 5)
    assert acquisitions == [True]
    assert not writer._readers
    assert storage.continuity.read_bytes() == _continuity_record(8, gate=storage.gate)


@pytest.mark.parametrize("phase", ["open", "readback"])
async def test_share_refuses_unavailable_continuity(hass_client_no_auth, enrolled_service, monkeypatch, phase):
    from custom_components.frame_curator import primary_share

    storage, _, _, token = enrolled_service
    client = await hass_client_no_auth()
    url = "/api/frame_curator/share/library"
    headers = {"Authorization": f"Bearer {token}"}
    async with await client.get(url, headers=headers) as response:
        assert response.status == 200
    before = storage.db.read_bytes(), storage.generation.read_bytes(), storage.state.read_bytes()
    if phase == "open":
        storage.continuity.unlink()
    else:
        check = primary_share._check

        def remove_before_check(*args):
            storage.continuity.unlink()
            return check(*args)

        monkeypatch.setattr(primary_share, "_check", remove_before_check)
    async with await client.get(url, headers=headers) as response:
        assert response.status == 503
    assert (storage.db.read_bytes(), storage.generation.read_bytes(), storage.state.read_bytes()) == before
    assert _available_elsewhere(storage.lock)


@pytest.mark.parametrize("outcome", ["success", "body-error", "cancellation"])
async def test_verified_lease_cleanup_failure_blocks_clean_checkpoint(hass, verified_enrolled, monkeypatch, outcome):
    storage, entry, _ = verified_enrolled
    writer = entry.runtime_data.primary.writer
    await _crop_service(hass, "whole")
    close_error = OSError("injected verified gate close failure")
    body_error = ValueError("injected verified operation failure")
    track_close = coordination._track_close
    entered = asyncio.Event()

    def fail_close(stack, fd, name, errors):
        if name == "lock":
            stack.callback(errors.append, (name, close_error))
        return track_close(stack, fd, name, errors)

    async def read():
        async with writer.async_read() as lease:
            assert lease.generation() == 8
            if outcome == "body-error":
                raise body_error
            if outcome == "cancellation":
                entered.set()
                await asyncio.Future()

    error_type = {
        "success": primary_writer.WriterBlocked,
        "body-error": ValueError,
        "cancellation": asyncio.CancelledError,
    }[outcome]
    with monkeypatch.context() as patch:
        patch.setattr(coordination, "_track_close", fail_close)
        with pytest.raises(error_type) as caught:
            if outcome == "cancellation":
                task = asyncio.create_task(read())
                await asyncio.wait_for(entered.wait(), 5)
                task.cancel("cancel verified read")
                await task
            else:
                await read()

    assert _available_elsewhere(storage.lock)
    await writer.async_shutdown()
    assert storage.continuity.read_bytes() == _continuity_record(8)
    assert primary_writer._generation_history(hass)[ENROLLMENT_ID] is None
    assert getattr(caught.value, "cleanup_errors", ()) == (("lock", close_error),)
    if outcome == "body-error":
        assert caught.value is body_error
    if outcome == "cancellation":
        assert caught.value.args == ("cancel verified read",)


async def test_enrolled_verified_cancelled_commit_signals_after_fenced_settlement(hass, verified_enrolled, monkeypatch):
    storage, entry, _ = verified_enrolled
    cap = _verified(hass, entry)
    async with cap.async_read_guard() as guard:
        evidence = (await guard.async_read_exact("art.png")).artwork

    entered, resume = asyncio.Event(), threading.Event()
    add = verified_artwork._add_specified
    notifications = []

    def pause_after_commit(*args):
        result = add(*args)
        hass.loop.call_soon_threadsafe(entered.set)
        assert resume.wait(5)
        return result

    @callback
    def require_export(*args):
        notifications.append((args, storage.state.read_bytes(), _available_elsewhere(storage.lock)))

    entry.async_on_unload(async_dispatcher_connect(
        hass, "frame_curator_verified_artwork_export_required", require_export,
    ))
    monkeypatch.setattr(verified_artwork, "_add_specified", pause_after_commit)
    task = asyncio.create_task(cap.async_add_specified(evidence, ["sea"]))
    try:
        await asyncio.wait_for(entered.wait(), 5)
        task.cancel()
        await asyncio.sleep(0)
        task.cancel()
        await asyncio.sleep(0)
        assert not task.done()
        assert not notifications
        assert not _available_elsewhere(storage.lock, "shared")
    finally:
        resume.set()
        with pytest.raises(asyncio.CancelledError):
            await task
    await hass.async_block_till_done()
    assert notifications == [((entry.entry_id, (ENROLLMENT_ID, 8)), HOLD, True)]
    with closing(sqlite3.connect(storage.db)) as conn:
        assert conn.execute("SELECT specified_tags FROM local_art WHERE name='art.png'").fetchone() == ("first,sea",)
    async with cap.async_read_guard() as guard:
        assert guard is None


@pytest.mark.parametrize("fault, reason", [
    ("busy", "busy"),
    ("wrong_mount", "pins"),
    ("missing_mount", "unavailable"),
    ("replacement_lock", "pins"),
    ("schema", "schema"),
    ("old_trigger", "schema"),
    ("journal", "schema"),
    ("missing_generation", "generation"),
    ("enrollment", "generation"),
    ("hold", "producer-hold"),
    ("continuity-missing", "storage unavailable"),
    ("continuity-disagrees", "continuity record disagrees"),
    ("continuity-overlaps-recovery", "continuity directory overlaps protected storage"),
])
async def test_cold_admission_never_mutates_startup_storage(hass, storage, monkeypatch, fault, reason):
    # The default replica and Primary database share a parent. Give the
    # replica a separate absent directory to expose a mkdir before admission.
    monkeypatch.setattr(setup, "REPLICA_FILE", "replica-offline/library_replica.db")
    replica_dir = storage.db.parent / "replica-offline"
    if fault == "wrong_mount":
        storage.enrollment["pins"]["library"][0] += 1
    elif fault == "missing_mount":
        storage.inbox.rename(storage.inbox.with_suffix(".offline"))
    elif fault == "replacement_lock":
        storage.lock.rename(storage.lock.with_suffix(".old"))
        storage.lock.touch(mode=0o600)
    elif fault in ("schema", "old_trigger"):
        with closing(sqlite3.connect(storage.db)) as conn, conn:
            conn.execute("DROP TRIGGER local_art_rev_upd")
            if fault == "schema":
                conn.execute("ALTER TABLE local_art DROP COLUMN focus")
            else:
                conn.execute("CREATE TRIGGER local_art_rev_upd AFTER UPDATE ON local_art BEGIN SELECT 1; END")
    elif fault == "journal":
        storage.db.with_suffix(".db-journal").write_bytes(b"must remain untouched")
    elif fault == "missing_generation":
        storage.generation.unlink()
    elif fault == "enrollment":
        storage.generation.write_bytes(_generation(7, "b" * 32))
    elif fault == "hold":
        storage.state.write_bytes(b"frame-curator-coordination-v1 producer-hold\n")
    elif fault == "continuity-missing":
        storage.continuity.unlink()
    elif fault == "continuity-disagrees":
        _publish_fixture_record(storage.continuity, _continuity_record(6, gate=storage.gate))
    elif fault == "continuity-overlaps-recovery":
        storage.enrollment["restore_check_dir"] = str(storage.continuity.parent)
        storage.enrollment["pins"]["restore_check_dir"] = _pin(storage.continuity.parent)

    def snapshot():
        return {
            path: (path.stat().st_ino, path.read_bytes() if path.is_file() else None)
            for directory in (storage.db.parent, storage.gate, storage.part.parent, storage.continuity.parent)
            for path in directory.iterdir()
        }

    calls = []
    for owner, name in [
        (setup, "_prepare_replica"), (setup.FrameCache, "sweep_parts"),
        (setup, "_make_dirs"), (setup, "prepare_library_database"),
    ]:
        original = getattr(owner, name)

        def record(*args, original=original, name=name):
            calls.append(name)
            return original(*args)

        monkeypatch.setattr(owner, name, record)
    entry = _entry(hass, storage, enrolled=True)
    before = snapshot()
    context = _held_elsewhere(storage.lock, "shared") if fault == "busy" else nullcontext()
    with context, pytest.raises((ConfigEntryNotReady, ConfigEntryError), match=reason):
        await async_setup_entry(hass, entry)
    assert calls == []
    assert snapshot() == before
    assert not storage.replica.exists()
    assert not replica_dir.exists()
    assert storage.part.read_bytes() == b"unfinished"
    assert library_runtime(hass) is None
    assert getattr(entry, "runtime_data", None) is None
    assert entry.data["adopted_from"] == "/offline/old.db"


@pytest.fixture
async def legacy_loaded(hass, storage):
    entry = _entry(hass, storage, enrolled=False)
    assert await setup.async_setup_library(hass, entry)
    entry.mock_state(hass, ConfigEntryState.LOADED)
    try:
        yield entry
    finally:
        await setup._async_teardown(hass, entry, entry.runtime_data)


@pytest.fixture
def loaded(hass, storage, legacy_loaded, monkeypatch):
    # Attach the offline configuration to a fixture runtime. The actual
    # startup path refuses to publish an enrolled runtime.
    monkeypatch.setattr(hass.config_entries, "async_schedule_reload", lambda *_: None)
    assert hass.config_entries.async_update_entry(
        legacy_loaded, options={**legacy_loaded.options, ENROLLMENT: deepcopy(storage.enrollment)},
    )
    return legacy_loaded


async def test_legacy_startup_is_independent_of_generation_and_gate(hass, storage):
    storage.generation.unlink()
    entry = _entry(hass, storage, enrolled=False)
    with _held_elsewhere(storage.lock):
        assert await setup.async_setup_library(hass, entry)
    try:
        assert library_runtime(hass) is entry.runtime_data
        assert storage.replica.is_file()
        assert not storage.part.exists()
        assert not storage.generation.exists()
    finally:
        await setup._async_teardown(hass, entry, entry.runtime_data)


async def test_frame_upload_initializes_and_tracks_with_busy_primary_gate(
    hass, storage, legacy_loaded, monkeypatch,
):
    frame_db = entry_database_path(hass, "offline-frame")
    assert not Path(frame_db).exists()
    client = api.SamsungFrameClient(hass, "192.0.2.1")
    client.set_db_path(frame_db)
    client.set_local_db_path(str(storage.db))
    art = _UploadArt()
    monkeypatch.setitem(sys.modules, "samsungtvws", _fake_samsungtvws(art))
    image = io.BytesIO()
    Image.new("RGB", (64, 36), "navy").save(image, "JPEG")
    db_before = storage.db.read_bytes()
    with _held_elsewhere(storage.lock):
        result = await client.async_upload_image(image.getvalue(), tags="frame tag", crop_fp="crop")
    assert result == "MY_OK"
    assert art.upload_calls == art.select_calls == 1
    with closing(sqlite3.connect(f"file:{frame_db}?mode=ro", uri=True)) as conn:
        assert conn.execute("SELECT content_id, on_tv, tags, crop_fp FROM art_library").fetchall() == [
            ("MY_OK", 1, "frame tag", "crop"),
        ]
        assert conn.execute("SELECT name FROM sqlite_master WHERE name = 'local_art'").fetchall() == []
    assert storage.db.read_bytes() == db_before
    assert storage.generation.read_bytes() == _generation(7)
    assert storage.state.read_bytes() == READY


async def test_reader_refuses_released_guard_reserved_for_queued_writer(hass, storage):
    from custom_components.frame_curator.primary_writer import try_reader_curator

    guard = curator_lock(hass)
    await guard.acquire()
    handoff = asyncio.Event()
    queued = asyncio.Event()

    async def writer():
        queued.set()
        async with guard:
            handoff.set()

    task = asyncio.create_task(writer())
    await queued.wait()
    guard.release()
    assert not guard.locked()
    assert not handoff.is_set()
    with storage.lock.open("rb") as lease:
        import fcntl

        fcntl.flock(lease, fcntl.LOCK_SH | fcntl.LOCK_NB)
        async with try_reader_curator(hass, lease.close) as admitted:
            assert not admitted
            assert _available_elsewhere(storage.lock)
            assert not handoff.is_set()
    await asyncio.wait_for(task, timeout=5)
    assert handoff.is_set()


def _writer(hass, storage, loaded):
    from custom_components.frame_curator.primary_writer import PrimaryWriter, WriterStorage

    pins = WriterStorage(
        storage.enrollment, str(storage.gate), str(storage.library),
        str(storage.inbox), str(storage.db),
    )
    return PrimaryWriter(hass, loaded, loaded.runtime_data, pins)


async def _verify(_scope):
    return True


async def test_generation_precedes_revision_neutral_commit_and_survives_rebind(hass, storage, loaded):
    writer = _writer(hass, storage, loaded)
    with closing(sqlite3.connect(storage.db)) as conn, conn:
        conn.execute("INSERT INTO local_art(file_path) VALUES ('art.jpg')")
        original_revision = conn.execute("SELECT revision FROM local_art").fetchone()[0]

    def change():
        assert storage.generation.read_bytes() == _generation(8)
        assert storage.state.read_bytes() == HOLD
        assert not _available_elsewhere(storage.lock, "shared")
        with closing(sqlite3.connect(storage.db)) as conn, conn:
            conn.execute("UPDATE local_art SET ai_tags = 'tag'")

    async def verify(scope):
        def confirm():
            with closing(sqlite3.connect(storage.db)) as conn:
                return conn.execute("SELECT ai_tags, revision FROM local_art").fetchone()

        assert not _available_elsewhere(storage.lock, "shared")
        return await scope.async_run_job(confirm) == ("tag", original_revision)

    async def work(scope):
        assert scope.generation == (ENROLLMENT_ID, 8)
        await scope.async_run_job(change)
        return "committed"

    assert await writer.async_commit(work, verify) == "committed"
    assert storage.state.read_bytes() == READY
    assert storage.generation.read_bytes() == _generation(8)
    assert storage.continuity.read_bytes() == _continuity_record(8)
    assert _available_elsewhere(storage.lock)

    async def unexpected(_scope):
        pytest.fail("A rebound writer used the active record from the previous writer")

    with pytest.raises(primary_writer.WriterBlocked, match=CONTINUITY_DISAGREES):
        await _writer(hass, storage, loaded).async_commit(unexpected, _verify)
    assert storage.continuity.read_bytes() == _continuity_record(8)
    assert storage.generation.read_bytes() == _generation(8)

    await writer.async_shutdown()
    assert storage.continuity.read_bytes() == _continuity_record(8, gate=storage.gate)
    successor = replace(loaded.runtime_data, retiring=False)
    loaded.runtime_data = successor
    hass.data[DOMAIN][setup.LIBRARY_RUNTIME_KEY] = successor

    async def rollback(scope):
        assert scope.generation == (ENROLLMENT_ID, 9)
        return "proven rollback"

    rebound = _writer(hass, storage, loaded)
    assert await rebound.async_commit(rollback, _verify) == "proven rollback"
    assert storage.generation.read_bytes() == _generation(9)
    assert storage.continuity.read_bytes() == _continuity_record(9)


@pytest.mark.parametrize("fault", ["shared", "exclusive", "retiring", "config", "replacement", "exhausted"])
async def test_commit_refusal_has_no_effects(hass, storage, loaded, monkeypatch, fault):
    writer = _writer(hass, storage, loaded)
    if fault == "retiring":
        loaded.runtime_data.retiring = True
    elif fault == "config":
        new_options = {**loaded.options, "library_dir": str(storage.inbox)}
        monkeypatch.setattr(hass.config_entries, "async_schedule_reload", lambda *_: None)
        assert hass.config_entries.async_update_entry(loaded, options=new_options)
    elif fault == "replacement":
        storage.db.rename(storage.db.with_suffix(".old"))
        prepare_library_database(str(storage.db))
    elif fault == "exhausted":
        storage.generation.write_bytes(_generation(2**63 - 1))
    from custom_components.frame_curator.inbox_coordination import CoordinationBlocked
    from custom_components.frame_curator.primary_writer import WriterBlocked

    before = storage.generation.read_bytes()

    async def work(_scope):
        pytest.fail("Refused work had an effect")

    context = _held_elsewhere(storage.lock, fault) if fault in ("shared", "exclusive") else nullcontext()
    with context, pytest.raises((CoordinationBlocked, WriterBlocked)):
        await writer.async_commit(work, _verify)
    assert storage.generation.read_bytes() == before
    assert storage.state.read_bytes() == READY


@pytest.mark.parametrize("fault", ["absent", "id", "pins", "boot_id", "mount_namespace"])
async def test_commit_requires_coordinator_enrollment_to_match_current_entry(hass, storage, loaded, fault):
    from custom_components.frame_curator.primary_writer import WriterBlocked

    options = deepcopy(dict(loaded.options))
    if fault == "absent":
        options.pop(ENROLLMENT)
    elif fault == "id":
        options[ENROLLMENT]["id"] = "b" * 32
    elif fault == "pins":
        options[ENROLLMENT]["pins"]["library"][2] += 1
    elif fault == "boot_id":
        options[ENROLLMENT]["boot_id"] = "00000000-0000-0000-0000-000000000000"
    else:
        options[ENROLLMENT]["mount_namespace"] += 1
    assert hass.config_entries.async_update_entry(loaded, options=options)
    writer = _writer(hass, storage, loaded)
    effects = []

    async def work(_scope):
        effects.append("ran")

    with pytest.raises(WriterBlocked, match="enrollment"):
        await writer.async_commit(work, _verify)
    assert effects == []
    assert storage.state.read_bytes() == READY
    assert storage.generation.read_bytes() == _generation(7)


@pytest.mark.parametrize("stage", ["generation", "work", "verify", "ready", "replace_db"])
async def test_uncertain_commit_leaves_hold(hass, storage, loaded, monkeypatch, stage):
    from custom_components.frame_curator import inbox_coordination as gate
    from custom_components.frame_curator.primary_writer import WriterUncertain

    writer = _writer(hass, storage, loaded)
    replace = gate._replace_gate_file

    def replace_file(directory, name, data):
        if (stage == "generation" and name == "gate.generation") or (stage == "ready" and data == READY):
            raise OSError("test failed gate write")
        replace(directory, name, data)

    monkeypatch.setattr(gate, "_replace_gate_file", replace_file)
    effects = []

    async def work(_scope):
        effects.append("ran")
        if stage == "work":
            raise ValueError("commit outcome unknown")
        if stage == "replace_db":
            storage.db.rename(storage.db.with_suffix(".old"))
            prepare_library_database(str(storage.db))

    async def verify(_scope):
        return stage != "verify"

    with pytest.raises(WriterUncertain):
        await writer.async_commit(work, verify)
    assert effects == ([] if stage == "generation" else ["ran"])
    assert storage.generation.read_bytes() == _generation(7 if stage == "generation" else 8)
    assert storage.state.read_bytes() == HOLD
    assert _available_elsewhere(storage.lock)


async def test_cancel_acquisition_releases_real_gate_without_advancing(hass, storage, loaded, monkeypatch):
    writer = _writer(hass, storage, loaded)
    loop = asyncio.get_running_loop()
    entered, release = asyncio.Event(), threading.Event()
    acquire = writer.storage._open_storage

    def delayed_acquire(*args, **kwargs):
        lease = acquire(*args, **kwargs)
        loop.call_soon_threadsafe(entered.set)
        assert release.wait(5)
        return lease

    monkeypatch.setattr(writer.storage, "_open_storage", delayed_acquire)

    async def work(_scope):
        pytest.fail("Work ran after cancelled lease acquisition")

    task = asyncio.create_task(writer.async_commit(work, _verify))
    try:
        await asyncio.wait_for(entered.wait(), 5)
        for _ in range(2):
            task.cancel()
            await asyncio.sleep(0)
        assert not task.done()
        assert curator_lock(hass).locked()
        assert not _available_elsewhere(storage.lock)
    finally:
        release.set()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, 5)
    assert _available_elsewhere(storage.lock)
    assert not curator_lock(hass).locked()
    assert storage.generation.read_bytes() == _generation(7)
    assert storage.state.read_bytes() == READY


async def test_repeated_cancellation_drains_child_and_actual_worker(hass, storage, loaded):
    writer = _writer(hass, storage, loaded)
    loop = asyncio.get_running_loop()
    entered, release = asyncio.Event(), threading.Event()
    finished = []

    def worker():
        loop.call_soon_threadsafe(entered.set)
        assert release.wait(5)
        finished.append(storage.generation.read_bytes())

    async def child(scope):
        await scope.async_run_job(worker)

    async def work(scope):
        scope.start_child(child)

    task = asyncio.create_task(writer.async_commit(work, _verify))
    try:
        await asyncio.wait_for(entered.wait(), 5)
        for _ in range(2):
            task.cancel()
            await asyncio.sleep(0)
        assert not task.done()
        assert curator_lock(hass).locked()
        assert not _available_elsewhere(storage.lock, "shared")
    finally:
        release.set()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, 5)
    assert finished == [_generation(8)]
    assert storage.state.read_bytes() == HOLD
    assert not curator_lock(hass).locked()
    assert _available_elsewhere(storage.lock)


@pytest.mark.parametrize("clear_cancellation", [False, True])
async def test_child_only_cancellation_after_partial_effect_keeps_hold(
    hass, storage, loaded, clear_cancellation,
):
    from custom_components.frame_curator.primary_writer import WriterUncertain

    writer = _writer(hass, storage, loaded)
    loop = asyncio.get_running_loop()
    entered, fail = asyncio.Event(), threading.Event()
    verifier_calls = []

    def worker():
        with closing(sqlite3.connect(storage.db)) as conn, conn:
            conn.execute("INSERT INTO local_art(file_path) VALUES ('partial.jpg')")
        loop.call_soon_threadsafe(entered.set)
        assert fail.wait(5)
        raise OSError("worker failed after a partial effect")

    async def child(scope):
        try:
            await scope.async_run_job(worker)
        except asyncio.CancelledError:
            if not clear_cancellation:
                raise
            asyncio.current_task().uncancel()

    async def work(scope):
        task = scope.start_child(child)
        try:
            await asyncio.wait_for(entered.wait(), 5)
            task.cancel()
            await asyncio.sleep(0)
            assert not task.done()
            assert curator_lock(hass).locked()
            assert not _available_elsewhere(storage.lock, "shared")
        finally:
            fail.set()

    async def verify(_scope):
        verifier_calls.append("ran")
        return True

    with pytest.raises(WriterUncertain):
        await writer.async_commit(work, verify)

    with closing(sqlite3.connect(storage.db)) as conn:
        assert conn.execute("SELECT file_path FROM local_art").fetchall() == [("partial.jpg",)]
    assert verifier_calls == []
    assert storage.state.read_bytes() == HOLD
    assert storage.generation.read_bytes() == _generation(8)
    assert _available_elsewhere(storage.lock)


async def test_child_cancelled_before_start_keeps_hold(hass, storage, loaded):
    from custom_components.frame_curator.primary_writer import WriterUncertain

    writer = _writer(hass, storage, loaded)

    async def child(_scope):
        pytest.fail("The cancelled child started")

    async def work(scope):
        scope.start_child(child).cancel()

    with pytest.raises(WriterUncertain):
        await writer.async_commit(work, _verify)
    assert storage.state.read_bytes() == HOLD
    assert storage.generation.read_bytes() == _generation(8)


@pytest.mark.parametrize("cancel_cleanup", [True, False], ids=["cancel-in-finally", "swallow-error"])
async def test_worker_failure_retains_hold_when_child_returns_normally(hass, storage, loaded, cancel_cleanup):
    from custom_components.frame_curator.primary_writer import WriterUncertain

    writer = _writer(hass, storage, loaded)
    cleanup = asyncio.Event()
    child_outcomes = []
    verifier_calls = []

    def worker():
        with closing(sqlite3.connect(storage.db)) as conn, conn:
            conn.execute("INSERT INTO local_art(file_path) VALUES ('partial.jpg')")
        raise OSError("worker failed after a partial effect")

    async def child(scope):
        try:
            try:
                await scope.async_run_job(worker)
            finally:
                if cancel_cleanup:
                    assert isinstance(sys.exception(), OSError)
                    cleanup.set()
                    await asyncio.Future()
        except asyncio.CancelledError:
            assert cancel_cleanup
            asyncio.current_task().uncancel()
            child_outcomes.append("cancelled in cleanup")
        except OSError:
            assert not cancel_cleanup
            child_outcomes.append("worker error caught")

    async def work(scope):
        task = scope.start_child(child)
        if cancel_cleanup:
            await asyncio.wait_for(cleanup.wait(), 5)
            task.cancel()
        await task
        assert task.cancelling() == 0

    async def verify(_scope):
        verifier_calls.append("ran")
        return True

    with pytest.raises(WriterUncertain, match="reconcile"):
        await writer.async_commit(work, verify)

    with closing(sqlite3.connect(storage.db)) as conn:
        assert conn.execute("SELECT file_path FROM local_art").fetchall() == [("partial.jpg",)]
    assert child_outcomes == ["cancelled in cleanup" if cancel_cleanup else "worker error caught"]
    assert verifier_calls == []
    assert storage.state.read_bytes() == HOLD
    assert storage.generation.read_bytes() == _generation(8)
    assert _available_elsewhere(storage.lock)


async def test_worker_failure_retains_hold_when_verifier_catches_error(hass, storage, loaded):
    from custom_components.frame_curator.primary_writer import WriterUncertain

    writer = _writer(hass, storage, loaded)

    def fail_readback():
        raise OSError("readback failed")

    async def verify(scope):
        with pytest.raises(OSError, match="readback failed"):
            await scope.async_run_job(fail_readback)
        return True

    with pytest.raises(WriterUncertain, match="reconcile"):
        await writer.async_commit(_verify, verify)

    assert storage.state.read_bytes() == HOLD
    assert storage.generation.read_bytes() == _generation(8)


async def test_queued_executor_is_disarmed_before_lease_release(hass, storage, loaded, monkeypatch):
    from custom_components.frame_curator.primary_writer import WriterUncertain

    writer = _writer(hass, storage, loaded)
    executor = hass.async_add_executor_job
    saved = []
    effects = []

    def do_not_start():
        effects.append("ran")

    def submit(function, *args):
        if function.__name__ != "do_not_start":
            return executor(function, *args)
        saved.append(function)
        future = asyncio.get_running_loop().create_future()
        future.set_exception(RuntimeError("executor initializer failed"))
        return future

    monkeypatch.setattr(hass, "async_add_executor_job", submit)

    async def work(scope):
        await scope.async_run_job(do_not_start)

    with pytest.raises(WriterUncertain):
        await writer.async_commit(work, _verify)
    assert _available_elsewhere(storage.lock)
    (late_job,) = saved
    late_job()
    assert effects == []
    assert storage.state.read_bytes() == HOLD
    assert storage.generation.read_bytes() == _generation(8)


async def test_shutdown_drains_finalization_and_refuses_queued_writer(hass, storage, loaded, monkeypatch):
    from custom_components.frame_curator import inbox_coordination as gate
    from custom_components.frame_curator.primary_writer import WriterBlocked

    writer = _writer(hass, storage, loaded)
    loop = asyncio.get_running_loop()
    entered, release = asyncio.Event(), threading.Event()
    write = gate._write_state

    def pause_ready(directory, value):
        if value == gate.READY:
            loop.call_soon_threadsafe(entered.set)
            assert release.wait(5)
        write(directory, value)

    monkeypatch.setattr(gate, "_write_state", pause_ready)

    async def work(_scope):
        return "committed"

    async def refused(_scope):
        pytest.fail("Retiring writer ran queued work")

    active = asyncio.create_task(writer.async_commit(work, _verify))
    try:
        await asyncio.wait_for(entered.wait(), 5)
        queued = asyncio.create_task(writer.async_commit(refused, _verify))
        shutdown = asyncio.create_task(writer.async_shutdown())
        await asyncio.sleep(0)
        assert loaded.runtime_data.retiring
        assert not shutdown.done()
        assert not _available_elsewhere(storage.lock, "shared")
    finally:
        release.set()
    assert await asyncio.wait_for(active, 5) == "committed"
    with pytest.raises(WriterBlocked):
        await asyncio.wait_for(queued, 5)
    await asyncio.wait_for(shutdown, 5)
    assert storage.state.read_bytes() == READY
    assert storage.generation.read_bytes() == _generation(8)


@pytest.mark.parametrize("recovery", ["hold", "invalidate", "unfenced"])
async def test_directory_fsync_after_ready_replacement_fences_even_with_cancellation(
    hass, storage, loaded, monkeypatch, recovery,
):
    from custom_components.frame_curator import inbox_coordination as gate
    from custom_components.frame_curator.primary_writer import WriterBlocked

    writer = _writer(hass, storage, loaded)
    loop = asyncio.get_running_loop()
    entered, release = asyncio.Event(), threading.Event()
    sync = os.fsync
    gate_identity = storage.gate.stat()
    failures = []

    def fail_directory_sync(fd):
        info = os.fstat(fd)
        if not stat.S_ISDIR(info.st_mode) or (
            (info.st_dev, info.st_ino) != (gate_identity.st_dev, gate_identity.st_ino)
        ):
            return sync(fd)
        state = storage.state.read_bytes() if storage.state.exists() else None
        if state == READY:
            failures.append(READY)
            loop.call_soon_threadsafe(entered.set)
            assert release.wait(5)
            raise OSError("test failed directory fsync after ready replacement")
        if failures and (recovery == "unfenced" or (recovery == "invalidate" and state == HOLD)):
            failures.append(state)
            raise OSError("test failed directory fsync during recovery")
        return sync(fd)

    monkeypatch.setattr(os, "fsync", fail_directory_sync)

    async def work(_scope):
        return "committed"

    task = asyncio.create_task(writer.async_commit(work, _verify))
    try:
        await asyncio.wait_for(entered.wait(), 5)
        assert storage.state.read_bytes() == READY
        task.cancel()
        await asyncio.sleep(0)
        assert curator_lock(hass).locked()
        assert not _available_elsewhere(storage.lock)
    finally:
        release.set()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, 5)
    assert storage.generation.read_bytes() == _generation(8)
    if recovery == "hold":
        assert failures == [READY]
        assert storage.state.read_bytes() == HOLD
    else:
        assert not storage.state.exists()
        assert failures == ([READY, HOLD] if recovery == "invalidate" else [READY, HOLD, None])
    assert _available_elsewhere(storage.lock)
    if recovery == "unfenced":
        exception, reason = gate.CoordinationBlocked, "unfenced"
    else:
        exception = WriterBlocked
        reason = "^Primary mutation continuity failed; re-enrollment is required$"
    with pytest.raises(exception, match=reason):
        await writer.async_commit(work, _verify)


async def test_unexpected_ready_state_during_work_is_refenced(hass, storage, loaded):
    from custom_components.frame_curator.primary_writer import WriterUncertain

    writer = _writer(hass, storage, loaded)

    async def work(_scope):
        storage.state.write_bytes(READY)

    with pytest.raises(WriterUncertain):
        await writer.async_commit(work, _verify)
    assert storage.state.read_bytes() == HOLD
    assert storage.generation.read_bytes() == _generation(8)


async def test_cancelled_handoff_wakes_next_writer(hass):
    guard = curator_lock(hass)
    entered = []
    queued = asyncio.Event()

    async def writer(name):
        if name == "next":
            queued.set()
        async with guard:
            entered.append(name)

    async with guard:
        first = asyncio.create_task(writer("first"))
        second = asyncio.create_task(writer("next"))
        await queued.wait()
    first.cancel()
    with pytest.raises(asyncio.CancelledError):
        await first
    # The queued writer may already own and release the guard by the time
    # cancellation reaches this task. Its progress must never be stranded.
    await asyncio.wait_for(second, 5)
    assert entered == ["next"]
    assert await guard.try_acquire()
    guard.release()


async def test_scope_refuses_nesting_and_expires_after_commit(hass, storage, loaded):
    from custom_components.frame_curator.primary_writer import WriterBlocked

    writer = _writer(hass, storage, loaded)
    scopes = []
    effects = []

    async def child(scope):
        await scope.async_run_job(effects.append, "child")

    async def work(scope):
        scopes.append(scope)
        with pytest.raises(WriterBlocked, match="already-owned"):
            await asyncio.wait_for(writer.async_commit(work, _verify), 5)
        scope.start_child(child)

    async def verify(_scope):
        return effects == ["child"]

    await writer.async_commit(work, verify)
    (expired,) = scopes
    with pytest.raises(WriterBlocked, match="not owned"):
        await expired.async_run_job(effects.append, "expired")
    assert effects == ["child"]
    assert storage.generation.read_bytes() == _generation(8)
