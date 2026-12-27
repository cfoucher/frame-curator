"""Offline service-boundary tests for the owner-bound publisher."""

import asyncio
import json
import os
import sqlite3
import threading
import time
from contextlib import closing
from types import SimpleNamespace

import pytest
from homeassistant.exceptions import ServiceValidationError
from PIL import Image

from custom_components.frame_curator import curator
from custom_components.frame_curator import inbox_coordination as gate
from custom_components.frame_curator import inbox_handoff as handoff
from custom_components.frame_curator.inbox_handoff import read_inbox_handoff_receipt_offline
from custom_components.frame_curator.library_guard import curator_lock
from custom_components.frame_curator.primary_writer import ENROLLMENT_OPTION, WriterBlocked, WriterStorage
from custom_components.frame_curator.reserved_inbox import _ReservedInbox
from tests.test_primary_writer import (
    ENROLLMENT_ID,
    HOLD,
    READY,
    _available_elsewhere,
    _continuity_record,
    _generation,
    _held_elsewhere,
    _import_image,
    _import_service,
    _load_enrolled,
    _replace_with_identical_record,
)
from tests.test_primary_writer import enrolled_fixture as enrolled_fixture
from tests.test_primary_writer import enrolled_service as enrolled_service
from tests.test_tag_files import mock_case_insensitive_lookup

pytestmark = pytest.mark.no_library
OPERATION = "1" * 32
PRODUCER = b"frame-curator-coordination-v1 producer-hold\n"


def _publisher(storage, tmp_path, *, late=None):
    image, tags = _import_image(tmp_path, "new.png")
    additions = {image.name: (image.stat().st_size, tags.stat().st_size)}

    def publish():
        assert storage.state.read_bytes() == PRODUCER
        assert storage.continuity.read_bytes() == _continuity_record(8)
        assert not _available_elsewhere(storage.lock)
        destination = storage.inbox / image.name
        sidecar = storage.inbox / tags.name
        os.replace(tags, sidecar)
        os.replace(image, destination)
        versions = {destination.name: (destination.lstat(), sidecar.lstat())}
        if late == "inbox":
            _import_image(storage.inbox, "late.png")
        elif late == "library":
            _import_image(storage.library, "late.png")
        return versions

    return additions, publish


def _library(storage):
    return {path.name: path.lstat() for path in storage.library.iterdir()}


def _start(content, storage, additions, publish, authorize, *, library_limit=32, previous=7, library=None):
    assert hasattr(content, "async_handoff_inbox"), "Owner-bound Inbox handoff is missing"
    return content.async_handoff_inbox(
        OPERATION, (ENROLLMENT_ID, previous), {}, _library(storage) if library is None else library,
        additions, library_limit=library_limit, publish=publish, authorize=authorize,
    )


def _no_effect(*args):
    pytest.fail("An inadmissible handoff ran a publisher, authorization, or analyzer")


def _analyzer(monkeypatch, analyze):
    monkeypatch.setattr(curator.ContentCurator, "_build_analyzer", lambda _: (
        SimpleNamespace(analyze_image=analyze), "offline-key", None,
    ))


def _cold_storage(entry):
    storage = entry.runtime_data.primary.writer.storage
    return WriterStorage(
        entry.options[ENROLLMENT_OPTION], storage.gate_path,
        storage.library, storage.inbox, storage.database,
    )


async def _cold_receipt(entry):
    return await asyncio.to_thread(read_inbox_handoff_receipt_offline, _cold_storage(entry), OPERATION)


async def _checkpoint_receipt(hass, entry):
    storage = _cold_storage(entry)
    assert await hass.config_entries.async_unload(entry.entry_id)
    return await asyncio.to_thread(read_inbox_handoff_receipt_offline, storage, OPERATION)


@pytest.mark.parametrize("action", ["reserved", "handoff"])
async def test_enrolled_inbox_writes_refuse_nested_folders(hass, enrolled_fixture, tmp_path, monkeypatch, action):
    storage, entry, _, _ = enrolled_fixture
    inbox = storage.library / "inbox"
    storage.inbox.rename(inbox)
    storage.inbox = inbox
    hass.config_entries.async_update_entry(entry, options={**entry.options, "inbox_dir": str(inbox)})
    await _load_enrolled(hass, enrolled_fixture)

    def unexpected_commit(*args, **kwargs):
        pytest.fail("Overlapping folders must be refused before writer admission")

    monkeypatch.setattr(entry.runtime_data.primary.writer, "async_reserved_commit", unexpected_commit)
    content = curator.ContentCurator(hass, entry, None)

    if action == "reserved":
        image, tags = _import_image(inbox, "new.png")
        result = await content.async_process_reserved_inbox({image.name: (image.lstat(), tags.lstat())})
    else:
        additions, _ = _publisher(storage, tmp_path)
        result = await _start(content, storage, additions, _no_effect, _no_effect, library={})

    assert result.status == "refused"
    assert "must not overlap" in result.reason
    assert storage.generation.read_bytes() == _generation(7)


async def test_owner_handoff_holds_through_ai_and_replays_receipt(hass, enrolled_service, tmp_path, monkeypatch):
    storage, entry, _, _ = enrolled_service
    additions, publish = _publisher(storage, tmp_path)
    content = curator.ContentCurator(hass, entry, None)
    awaiting_response, release_response = asyncio.Event(), asyncio.Event()
    charges = []

    def authorize(generation):
        assert storage.state.read_bytes() == PRODUCER
        assert storage.generation.read_bytes() == _generation(7)
        assert not _available_elsewhere(storage.lock)
        charges.append(generation)

    async def analyze(*args, **kwargs):
        assert storage.state.read_bytes() == HOLD
        assert storage.generation.read_bytes() == _generation(8)
        assert curator_lock(hass).available()
        assert _available_elsewhere(storage.lock)
        awaiting_response.set()
        await release_response.wait()
        return {"tags": ["fixture ai"]}

    _analyzer(monkeypatch, analyze)
    task = asyncio.create_task(_start(content, storage, additions, publish, authorize))
    try:
        await asyncio.wait_for(awaiting_response.wait(), 5)
        with pytest.raises(ServiceValidationError, match="busy"):
            await _import_service(hass, "process_inbox")
        with pytest.raises(ServiceValidationError, match="busy"):
            await _import_service(hass, "sync_library")
        probe = await content.async_inbox_handoff_receipt(OPERATION)
        assert probe.status == "held"
        assert probe.generation == (ENROLLMENT_ID, 8)
        assert not (storage.library / "new.png").exists()
    finally:
        release_response.set()
        result = await task
    assert result.status == "settled"
    assert result.generation == (ENROLLMENT_ID, 8)
    assert result.operation_id == OPERATION
    item, = result.files
    assert item["status"] == "committed" and item["library_name"] == "new.png"
    assert item["specified_tags"] == ["gallery", "winter"]
    assert (storage.library / "new.png").lstat().st_ino == item["library_version"]["inode"]
    assert charges == [(ENROLLMENT_ID, 8)]
    assert storage.state.read_bytes() == READY
    assert not list(storage.inbox.iterdir())
    assert not (storage.library / "new.png.tags.json").exists()

    reopened = curator.ContentCurator(hass, entry, None)
    assert await reopened.async_inbox_handoff_receipt(OPERATION) == result
    active = await _cold_receipt(entry)
    assert active.status == "unknown" and "continuity record disagrees" in active.reason
    duplicate = await _start(reopened, storage, additions, _no_effect, _no_effect, previous=8)
    assert duplicate.status == "refused"
    assert storage.generation.read_bytes() == _generation(8)
    with closing(sqlite3.connect(storage.db)) as conn:
        assert conn.execute("SELECT revision, ai_tags FROM local_art WHERE name='new.png'").fetchall() == [
            (item["row_revision"], "fixture ai"),
        ]
    assert await _checkpoint_receipt(hass, entry) == result
    assert storage.continuity.read_bytes() == _continuity_record(8, gate=storage.gate)


async def test_handoff_merges_duplicate_and_replays_receipt(hass, enrolled_service, tmp_path, monkeypatch):
    storage, entry, _, _ = enrolled_service
    additions, publish = _publisher(storage, tmp_path)
    source = tmp_path / "new.png"
    target = storage.library / "art.png"
    source.write_bytes(target.read_bytes())
    additions[source.name] = (source.stat().st_size, additions[source.name][1])
    _analyzer(monkeypatch, _no_effect)
    content = curator.ContentCurator(hass, entry, None)

    result = await _start(content, storage, additions, publish, lambda _: None)

    assert result.status == "settled"
    item, = result.files
    assert item["status"] == "merged"
    assert item["library_name"] == target.name
    assert not (storage.library / source.name).exists()
    assert not list(storage.inbox.iterdir())
    assert await content.async_inbox_handoff_receipt(OPERATION) == result


async def test_handoff_merges_into_an_entry_with_another_spelling(hass, enrolled_service, tmp_path, monkeypatch):
    storage, entry, stored, _ = enrolled_service
    registered = stored.with_name("Art.png")
    with closing(sqlite3.connect(storage.db)) as conn, conn:
        conn.execute("UPDATE local_art SET name=?, file_path=? WHERE name='art.png'", (registered.name, str(registered)))
    additions, publish = _publisher(storage, tmp_path)
    source = tmp_path / "new.png"
    source.write_bytes(stored.read_bytes())
    additions[source.name] = (source.stat().st_size, additions[source.name][1])
    before = sorted(storage.library.iterdir())
    mock_case_insensitive_lookup(monkeypatch, registered, stored)
    _analyzer(monkeypatch, _no_effect)

    result = await _start(curator.ContentCurator(hass, entry, None), storage, additions, publish, lambda _: None)
    assert result.status == "settled"
    assert [(item["status"], item["library_name"]) for item in result.files] == [("merged", registered.name)]
    assert sorted(storage.library.iterdir()) == before and not list(storage.inbox.iterdir())
    assert storage.state.read_bytes() == READY


async def test_handoff_recovery_replays_prepare_exception_type(hass, enrolled_service, tmp_path, monkeypatch):
    storage, entry, _, _ = enrolled_service
    additions, publish = _publisher(storage, tmp_path)
    content = curator.ContentCurator(hass, entry, None)

    def prepare_error():
        raise ValueError("fixture preparation error")

    monkeypatch.setattr(content, "_build_analyzer", prepare_error)
    result = await _start(content, storage, additions, publish, lambda _: None)
    assert result.status == "settled"
    assert result.preparation_error == "ValueError"
    assert await content.async_inbox_handoff_receipt(OPERATION) == result
    assert storage.state.read_bytes() == READY


async def test_receipt_gate_records_run_in_executor(hass, enrolled_service, tmp_path, monkeypatch):
    storage, entry, _, _ = enrolled_service
    additions, publish = _publisher(storage, tmp_path)
    content = curator.ContentCurator(hass, entry, None)
    monkeypatch.setattr(content, "_build_analyzer", lambda: (None, "", None))
    writer_storage = entry.runtime_data.primary.writer.storage
    gate_records = writer_storage._gate_records
    loop_thread = threading.get_ident()
    threads = []

    def record(directory):
        threads.append(threading.get_ident())
        return gate_records(directory)

    monkeypatch.setattr(writer_storage, "_gate_records", record)
    result = await _start(content, storage, additions, publish, lambda _: None)
    assert result.status == "settled"
    assert await content.async_inbox_handoff_receipt(OPERATION) == result
    assert threads and loop_thread not in threads


async def test_cold_admission_prunes_only_old_verified_receipts_and_gate_temps(
    hass, enrolled_service, tmp_path, monkeypatch,
):
    from tests.test_primary_writer import _fixture_checkpoint

    storage, entry, _, _ = enrolled_service
    additions, publish = _publisher(storage, tmp_path)
    content = curator.ContentCurator(hass, entry, None)

    async def analyze(*args, **kwargs):
        return {"tags": ["sea"]}

    _analyzer(monkeypatch, analyze)
    assert (await _start(content, storage, additions, publish, lambda _: None)).status == "settled"
    assert await hass.config_entries.async_unload(entry.entry_id)
    _fixture_checkpoint(storage, 100)
    old = storage.gate / f"handoff-{OPERATION}.json"
    old_seconds = time.time() - 8 * 86400
    os.utime(old, (old_seconds, old_seconds))
    for digit, phase, counter in [("2", "verified", 99), ("3", "consumer", 8)]:
        op = digit * 32
        record = json.loads(old.read_bytes())
        record.update(operation_id=op, phase=phase, counter=counter)
        receipt = storage.gate / f"handoff-{op}.json"
        receipt.touch(mode=0o600)
        receipt.write_text(json.dumps(record))
        os.utime(receipt, (old_seconds, old_seconds))
    temps = [root / (".state-" + "a" * 32) for root in (storage.gate, storage.continuity.parent)]
    for path in temps:
        path.touch(mode=0o600)
    unlink = os.unlink

    def unlink_under_lease(path, *args, **kwargs):
        if path in {old.name, temps[0].name}:
            assert not _available_elsewhere(storage.lock)
        return unlink(path, *args, **kwargs)

    monkeypatch.setattr(os, "unlink", unlink_under_lease)
    assert await hass.config_entries.async_setup(entry.entry_id)
    assert not old.exists()
    assert all(not path.exists() for path in temps)
    assert (storage.gate / f"handoff-{'2' * 32}.json").is_file()
    assert (storage.gate / f"handoff-{'3' * 32}.json").is_file()


async def test_a_burst_of_writes_does_not_prune_a_recent_receipt(hass, enrolled_service, tmp_path, monkeypatch):
    storage, entry, _, _ = enrolled_service
    additions, publish = _publisher(storage, tmp_path)
    content = curator.ContentCurator(hass, entry, None)
    monkeypatch.setattr(content, "_build_analyzer", lambda: (None, "", None))
    original = await _start(content, storage, additions, publish, lambda _: None)
    assert original.status == "settled"
    receipt = storage.gate / f"handoff-{OPERATION}.json"
    minutes_ago = time.time() - 180
    os.utime(receipt, (minutes_ago, minutes_ago))

    async def work(scope):
        pass

    async def verify(scope):
        return True

    writer = entry.runtime_data.primary.writer
    for _ in range(100):
        await writer.async_commit(work, verify)
    assert storage.generation.read_bytes() == _generation(108)
    assert await _checkpoint_receipt(hass, entry) == original
    assert await hass.config_entries.async_setup(entry.entry_id)
    assert await curator.ContentCurator(hass, entry, None).async_inbox_handoff_receipt(OPERATION) == original


async def test_handoff_records_verified_destination_ctime_at_final_inventory(hass, enrolled_service, tmp_path, monkeypatch):
    storage, entry, _, _ = enrolled_service
    additions, publish = _publisher(storage, tmp_path)
    content = curator.ContentCurator(hass, entry, None)
    dest = storage.library / "new.png"
    check = handoff._Publication._check_final_library
    settled = None

    async def analyze(*_args, **_kwargs):
        return {}

    def settle_at_inventory(self):
        nonlocal settled
        if settled is None:
            before = dest.lstat()
            os.utime(dest, ns=(before.st_atime_ns, before.st_mtime_ns))
            settled = dest.lstat().st_ctime_ns
            assert settled != before.st_ctime_ns
        return check(self)

    _analyzer(monkeypatch, analyze)
    monkeypatch.setattr(handoff._Publication, "_check_final_library", settle_at_inventory)
    result = await _start(content, storage, additions, publish, lambda _: None)
    [item] = result.files
    assert result.status == "settled" and item["status"] == "committed"
    assert item["library_version"]["ctime_ns"] == settled
    assert storage.state.read_bytes() == READY


@pytest.mark.parametrize("failure", ["generation", "capacity", "library drift", "busy gate"])
async def test_handoff_refuses_before_publication(hass, enrolled_service, tmp_path, monkeypatch, failure):
    storage, entry, _, _ = enrolled_service
    additions, _ = _publisher(storage, tmp_path)
    content = curator.ContentCurator(hass, entry, None)
    library = _library(storage)
    if failure == "library drift":
        _import_image(storage.library, "late.png")
    _analyzer(monkeypatch, _no_effect)

    async def attempt():
        return await _start(
            content, storage, additions, _no_effect, _no_effect, library=library,
            previous=6 if failure == "generation" else 7,
            library_limit=len(library) + 2 if failure == "capacity" else 32,
        )

    if failure == "busy gate":
        with _held_elsewhere(storage.lock):
            result = await attempt()
    else:
        result = await attempt()
    assert result.status == "refused"
    assert storage.state.read_bytes() == READY
    assert storage.generation.read_bytes() == _generation(7)
    assert not list(storage.inbox.iterdir())
    assert (await content.async_inbox_handoff_receipt(OPERATION)).status == "unknown"


@pytest.mark.parametrize("late", ["inbox", "library"])
async def test_drift_after_publication_refuses_before_scan_charge(hass, enrolled_service, tmp_path, monkeypatch, late):
    storage, entry, _, _ = enrolled_service
    additions, publish = _publisher(storage, tmp_path, late=late)
    content = curator.ContentCurator(hass, entry, None)
    _analyzer(monkeypatch, _no_effect)
    result = await _start(content, storage, additions, publish, _no_effect)
    assert result.status == "held"
    assert storage.state.read_bytes() == PRODUCER
    assert storage.generation.read_bytes() == _generation(7)
    assert (storage.inbox / "new.png").exists()
    assert not (storage.library / "new.png").exists()
    with pytest.raises(WriterBlocked, match="^Primary mutation continuity failed; re-enrollment is required$"):
        await _import_service(hass, "process_inbox")
    receipt = await content.async_inbox_handoff_receipt(OPERATION)
    assert receipt.status == "held" and not receipt.files
    assert await _cold_receipt(entry) == receipt


@pytest.mark.parametrize("name", ["dir\\new.png", "dir/new.png", "new.txt", "é" * 126 + ".png"])
async def test_handoff_refuses_invalid_enrolled_name_before_producer_hold(hass, enrolled_service, name):
    storage, entry, _, _ = enrolled_service
    content = curator.ContentCurator(hass, entry, None)
    before = storage.state.stat(), storage.generation.stat(), storage.db.read_bytes()
    gate_names = set(storage.gate.iterdir())
    published = []

    def publish():
        published.append(name)
        return {}

    result = await _start(content, storage, {name: (79, None)}, publish, _no_effect)
    assert result.status == "refused"
    assert not published
    assert (storage.state.stat(), storage.generation.stat(), storage.db.read_bytes()) == before
    assert set(storage.gate.iterdir()) == gate_names
    assert storage.state.read_bytes() == READY
    assert storage.generation.read_bytes() == _generation(7)
    assert not list(storage.inbox.iterdir())


async def test_handoff_receipt_allows_sidecarless_image_without_specified_tags(hass, enrolled_fixture, tmp_path):
    storage, entry, _, _ = enrolled_fixture
    assert hass.config_entries.async_update_entry(entry, options={**entry.options, "ai_provider": "none"})
    await _load_enrolled(hass, enrolled_fixture)
    image, _ = _import_image(tmp_path, "unlabelled.png", sidecar=False)
    additions = {image.name: (image.stat().st_size, None)}
    content = curator.ContentCurator(hass, entry, None)

    def publish():
        target = storage.inbox / image.name
        image.replace(target)
        return {target.name: (target.lstat(), None)}

    result = await _start(content, storage, additions, publish, lambda _: None)
    assert result.status == "settled"
    file, = result.files
    assert file["status"] == "committed"
    assert file["sidecar_version"] is None and file["specified_tags"] == []
    assert await content.async_inbox_handoff_receipt(OPERATION) == result
    assert await _checkpoint_receipt(hass, entry) == result


async def test_published_receipt_keeps_the_unsettled_file_readable(hass, enrolled_service, tmp_path, monkeypatch):
    storage, entry, _, _ = enrolled_service
    additions, publish = _publisher(storage, tmp_path)
    content = curator.ContentCurator(hass, entry, None)
    _analyzer(monkeypatch, _no_effect)

    def stop_before_authorization(_generation):
        raise OSError("Authorization unavailable")

    result = await _start(content, storage, additions, publish, stop_before_authorization)
    assert result.status == "held"
    assert storage.state.read_bytes() == PRODUCER
    assert storage.generation.read_bytes() == _generation(7)
    receipt = await content.async_inbox_handoff_receipt(OPERATION)
    assert receipt.status == "held" and receipt.reason == "producer-hold: published"
    assert [(item["source_name"], item["status"], item["reason"]) for item in receipt.files] == [
        ("new.png", "unknown", None),
    ]
    assert await _cold_receipt(entry) == receipt


@pytest.mark.parametrize("late", ["inbox", "library", "cancel"])
async def test_consumer_hold_survives_interrupted_work(hass, enrolled_service, tmp_path, monkeypatch, late):
    storage, entry, _, _ = enrolled_service
    additions, publish = _publisher(storage, tmp_path)
    content = curator.ContentCurator(hass, entry, None)
    started = asyncio.Event()

    async def analyze(*args, **kwargs):
        assert _available_elsewhere(storage.lock)
        started.set()
        if late == "cancel":
            await asyncio.Future()
        else:
            _import_image(storage.inbox if late == "inbox" else storage.library, "late.png")
        return {"tags": ["fixture ai"]}

    _analyzer(monkeypatch, analyze)
    task = asyncio.create_task(_start(content, storage, additions, publish, lambda _: None))
    try:
        await asyncio.wait_for(started.wait(), 5)
    except BaseException:
        await task
        raise
    if late == "cancel":
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert storage.state.read_bytes() == READY
        receipt = await content.async_inbox_handoff_receipt(OPERATION)
        assert receipt.status == "settled"
        assert [(item["status"], item["reason"]) for item in receipt.files] == [("kept", "preparation_failed")]
        assert (storage.inbox / "new.png").exists()
        return
    else:
        assert (await task).status == "held"
    assert storage.state.read_bytes() == HOLD
    assert storage.generation.read_bytes() == _generation(8)
    reopened = curator.ContentCurator(hass, entry, None)
    receipt = await reopened.async_inbox_handoff_receipt(OPERATION)
    assert receipt.status == "held"
    assert [(item["status"], item["reason"]) for item in receipt.files] == [("unknown", None)]
    assert await _cold_receipt(entry) == receipt
    assert not (storage.library / "new.png").exists()
    assert (storage.inbox / "new.png").exists()


@pytest.mark.parametrize("existing_hold", [False, True])
async def test_matching_inventory_under_hold_and_drift_at_ready(
    hass, enrolled_service, tmp_path, monkeypatch, existing_hold,
):
    storage, entry, _, _ = enrolled_service
    additions, _ = _publisher(storage, tmp_path)
    content = curator.ContentCurator(hass, entry, None)
    image, tags = _import_image(storage.inbox, "existing.png")
    matching = {image.name: (image.lstat(), tags.lstat())}
    _analyzer(monkeypatch, _no_effect)
    library = _library(storage)

    async def attempt():
        return await content.async_handoff_inbox(
            OPERATION, (ENROLLMENT_ID, 7), matching, library, additions,
            library_limit=32, publish=_no_effect, authorize=_no_effect,
        )

    # This seed represents a different publisher. Exact inventory alone
    # cannot grant its hold to another caller.
    if existing_hold:
        _set_fixture_gate(storage.state.parent, "producer-hold")
    else:
        _import_image(storage.inbox, "late.png")
    result = await attempt()
    assert result.status == "refused"
    if existing_hold:
        assert "producer-hold" in result.reason
        assert storage.state.read_bytes() == PRODUCER
    else:
        assert result.reason == "The exact Inbox inventory changed"
        assert storage.state.read_bytes() == READY
    assert storage.generation.read_bytes() == _generation(7)


def _set_fixture_gate(path, state):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        gate._write_state(fd, state)
    finally:
        os.close(fd)


async def test_consumer_verifies_after_charge_before_ai(hass, enrolled_service, tmp_path, monkeypatch):
    storage, entry, _, _ = enrolled_service
    additions, publish = _publisher(storage, tmp_path)
    content = curator.ContentCurator(hass, entry, None)
    _analyzer(monkeypatch, _no_effect)
    charged = []

    def authorize(generation):
        charged.append(generation)
        _import_image(storage.inbox, "after-charge.png")

    result = await _start(content, storage, additions, publish, authorize)
    assert result.status == "held" and result.reason == "The exact Inbox inventory changed"
    assert charged == [(ENROLLMENT_ID, 8)]
    assert storage.state.read_bytes() == HOLD
    assert storage.generation.read_bytes() == _generation(8)
    assert not (storage.library / "new.png").exists()


@pytest.mark.parametrize("record", ["ready", "generation", "receipt"])
async def test_producer_rejects_replaced_record_without_releasing_ready(
    hass, enrolled_service, tmp_path, monkeypatch, record,
):
    storage, entry, _, _ = enrolled_service
    additions, publish = _publisher(storage, tmp_path)
    content = curator.ContentCurator(hass, entry, None)
    _analyzer(monkeypatch, _no_effect)

    def publish_then_replace():
        versions = publish()
        if record == "ready":
            _set_fixture_gate(storage.gate, "ready")
        elif record == "generation":
            _replace_with_identical_record(storage.generation)
        else:
            _replace_with_identical_record(storage.gate / f"handoff-{OPERATION}.json")
        return versions

    result = await _start(content, storage, additions, publish_then_replace, _no_effect)
    assert result.status == "held"
    assert storage.state.read_bytes() == PRODUCER
    assert storage.generation.read_bytes() == _generation(7)
    assert not (storage.library / "new.png").exists()


async def test_consumer_rejects_identical_replacement_of_owned_receipt(hass, enrolled_service, tmp_path, monkeypatch):
    storage, entry, _, _ = enrolled_service
    additions, publish = _publisher(storage, tmp_path)
    content = curator.ContentCurator(hass, entry, None)

    async def analyze(*args, **kwargs):
        assert _available_elsewhere(storage.lock)
        _replace_with_identical_record(storage.gate / f"handoff-{OPERATION}.json")
        return {"tags": ["fixture ai"]}

    _analyzer(monkeypatch, analyze)
    result = await _start(content, storage, additions, publish, lambda _: None)
    assert result.status == "held" and "receipt identity" in result.reason
    assert storage.state.read_bytes() == HOLD
    assert storage.generation.read_bytes() == _generation(8)
    assert not (storage.library / "new.png").exists()


async def test_verified_receipt_precedes_ready_and_failed_ready_keeps_hold(
    hass, enrolled_service, tmp_path, monkeypatch,
):
    storage, entry, _, _ = enrolled_service
    additions, publish = _publisher(storage, tmp_path)
    content = curator.ContentCurator(hass, entry, None)
    monkeypatch.setattr(curator.ContentCurator, "_build_analyzer", lambda _: (None, "", None))
    write = gate._write_state

    def fail_ready(directory, state):
        if state == "ready":
            record = (storage.state.parent / f"handoff-{OPERATION}.json").read_text()
            assert '"phase":"verified"' in record
            assert storage.state.read_bytes() == HOLD
            raise OSError("Synthetic final gate write error")
        write(directory, state)

    monkeypatch.setattr(gate, "_write_state", fail_ready)
    result = await _start(content, storage, additions, publish, lambda _: None)
    assert result.status == "held" and "final gate write error" in result.reason
    assert storage.state.read_bytes() == HOLD
    found = await content.async_inbox_handoff_receipt(OPERATION)
    assert found.status == "held" and found.files[0]["status"] == "committed"
    assert (storage.library / "new.png").exists()


def _stage_batch(tmp_path, storage, names, tags=None):
    pairs = [_import_image(tmp_path, name) for name in names]
    for index, (source, _) in enumerate(pairs):
        Image.new("RGB", (9, 13), (index, 64, 128)).save(source)
    if tags is not None:
        for _, sidecar in pairs:
            sidecar.write_text(json.dumps({"tags": tags}, ensure_ascii=False), encoding="utf-8")
    additions = {source.name: (source.stat().st_size, sidecar.stat().st_size) for source, sidecar in pairs}

    def publish():
        result = {}
        for source, sidecar in pairs:
            dest, dest_sidecar = storage.inbox / source.name, storage.inbox / sidecar.name
            sidecar.rename(dest_sidecar)
            source.rename(dest)
            result[source.name] = (dest.lstat(), dest_sidecar.lstat())
        return result

    return additions, publish


@pytest.mark.parametrize("ai_unavailable", [False, True])
async def test_receipt_accepts_serializer_kept_reasons(hass, enrolled_service, tmp_path, monkeypatch, ai_unavailable):
    storage, entry, _, _ = enrolled_service
    additions, publish = _stage_batch(tmp_path, storage, ["a-first.png", "z-last.png"])
    content = curator.ContentCurator(hass, entry, None)

    async def analyze(*args, **kwargs):
        return {"error": "Synthetic provider failure", "batch_fatal": True}

    if ai_unavailable:
        monkeypatch.setattr(curator.ContentCurator, "_build_analyzer", lambda _: (None, "", "No provider"))
        expected = ["ai_unavailable", "ai_unavailable"]
    else:
        _analyzer(monkeypatch, analyze)
        expected = ["analysis_failed", "batch_stopped"]
    result = await _start(content, storage, additions, publish, lambda _: None)
    assert result.status == "settled"
    assert [(item["status"], item["reason"]) for item in result.files] == [("kept", reason) for reason in expected]
    assert await content.async_inbox_handoff_receipt(OPERATION) == result
    assert await _checkpoint_receipt(hass, entry) == result


@pytest.mark.parametrize(("statuses", "reasons"), [
    ([400, 200, 400, 200, 400, 200], ["analysis_failed", None, "analysis_failed", None, "analysis_failed", None]),
    ([400, 400, 400, 200], ["analysis_failed", "analysis_failed", "analysis_failed", "batch_stopped"]),
])
async def test_reserved_inbox_counts_consecutive_provider_failures(
    hass, enrolled_service, tmp_path, monkeypatch, statuses, reasons,
):
    storage, entry, _, _ = enrolled_service
    names = [f"{number}.png" for number in range(len(statuses))]
    additions, publish = _stage_batch(tmp_path, storage, names)
    replies = iter(statuses)
    attempts = []

    async def analyze(*args, **kwargs):
        status = next(replies)
        attempts.append(status)
        if status == 200:
            return {"tags": ["art"], "description": "Artwork"}
        return {"error": "AI provider request failed (HTTP 400)", "status": 400, "category": "configuration"}

    _analyzer(monkeypatch, analyze)
    content = curator.ContentCurator(hass, entry, None)

    result = await _start(content, storage, additions, publish, lambda _: None)

    assert result.status == "settled"
    assert attempts == (statuses[:3] if "batch_stopped" in reasons else statuses)
    assert [(item["source_name"], item["status"], item["reason"]) for item in result.files] == [
        (name, "committed" if reason is None else "kept", reason)
        for name, reason in zip(names, reasons, strict=True)
    ]


@pytest.mark.parametrize("partial", [False, True])
async def test_handoff_persists_corrected_readback_downgrade(hass, enrolled_service, tmp_path, monkeypatch, partial):
    storage, entry, _, _ = enrolled_service
    additions, publish = _stage_batch(tmp_path, storage, ["a-first.png", "z-last.png"])
    condition = "name = 'a-first.png' OR rowid = NEW.rowid" if partial else "name = 'a-first.png'"
    with closing(sqlite3.connect(storage.db)) as conn, conn:
        conn.execute(
            "CREATE TRIGGER rewrite_receipt AFTER INSERT ON local_art "
            "WHEN NEW.file_path LIKE '%/z-last.png' BEGIN "
            f"UPDATE local_art SET specified_tags = 'rewritten' WHERE {condition}; END"
        )
    monkeypatch.setattr(curator.ContentCurator, "_build_analyzer", lambda _: (None, "", None))
    content = curator.ContentCurator(hass, entry, None)
    result = await _start(content, storage, additions, publish, lambda _: None)
    assert result.status == "held"
    assert storage.state.read_bytes() == HOLD
    receipt = await content.async_inbox_handoff_receipt(OPERATION)
    assert receipt.status == "held"
    assert [(file["source_name"], file["status"]) for file in receipt.files] == [
        ("a-first.png", "unknown"), ("z-last.png", "unknown" if partial else "committed"),
    ]
    assert receipt.files[0]["reason"] == "readback_failed"
    assert receipt.files[0]["library_version"] is None
    assert result.files == receipt.files
    assert await _cold_receipt(entry) == receipt


@pytest.mark.parametrize("checkpoint", ["verification", "before_ready"])
async def test_handoff_persists_downgrade_when_inbox_and_destination_both_change(
    hass, enrolled_fixture, tmp_path, monkeypatch, checkpoint,
):
    storage, entry, _, _ = enrolled_fixture
    assert hass.config_entries.async_update_entry(entry, options={**entry.options, "ai_provider": "none"})
    await _load_enrolled(hass, enrolled_fixture)
    additions, publish = _stage_batch(tmp_path, storage, ["a-first.png", "z-last.png"])
    verify = _ReservedInbox._verify
    content = curator.ContentCurator(hass, entry, None)
    checks = 0

    def change_both(batch, *args):
        nonlocal checks
        checks += 1
        assert storage.state.read_bytes() == HOLD
        assert not _available_elsewhere(storage.lock, "shared")
        if checks == (1 if checkpoint == "verification" else 2):
            (tmp_path / "alias.png").hardlink_to(storage.library / "a-first.png")
            _import_image(storage.inbox, "late.png")
        return verify(batch, *args)

    monkeypatch.setattr(_ReservedInbox, "_verify", change_both)
    result = await _start(content, storage, additions, publish, lambda _: None)
    assert result.status == "held"
    assert "The exact Inbox inventory changed" in result.reason
    assert [(file["status"], file["reason"]) for file in result.files] == [
        ("unknown", "readback_failed"), ("committed", None),
    ]
    assert result.files[0]["library_version"] is None
    assert result.files[0]["row_revision"] is None
    assert storage.state.read_bytes() == HOLD
    assert storage.generation.read_bytes() == _generation(8)
    assert (await content.async_inbox_handoff_receipt(OPERATION)).files == result.files
    assert (await _cold_receipt(entry)).files == result.files


async def test_handoff_receipt_fits_32_files_with_50_unicode_tags(hass, enrolled_service, tmp_path, monkeypatch):
    storage, entry, _, _ = enrolled_service
    tags = [f"{index:02}" + "\U0001f30c" * 78 for index in range(50)]
    names = [f"{index:02}.png" for index in range(32)]
    additions, publish = _stage_batch(tmp_path, storage, names, tags)
    monkeypatch.setattr(curator.ContentCurator, "_build_analyzer", lambda _: (None, "", None))
    content = curator.ContentCurator(hass, entry, None)
    charges = []
    result = await _start(content, storage, additions, publish, charges.append, library_limit=100)
    assert result.status == "settled", result.reason
    assert charges == [(ENROLLMENT_ID, 8)]
    assert [file["source_name"] for file in result.files] == names
    assert all(file["specified_tags"] == tags for file in result.files)
    assert await content.async_inbox_handoff_receipt(OPERATION) == result


@pytest.mark.parametrize("damage", ["epoch", "missing epoch", "empty", "wrong name", "no version", "busy"])
async def test_receipt_rejects_invalid_evidence_or_failed_lease(hass, enrolled_service, tmp_path, monkeypatch, damage):
    storage, entry, _, _ = enrolled_service
    additions, publish = _publisher(storage, tmp_path)
    monkeypatch.setattr(curator.ContentCurator, "_build_analyzer", lambda _: (None, "", None))
    content = curator.ContentCurator(hass, entry, None)
    result = await _start(content, storage, additions, publish, lambda _: None)
    assert result.status == "settled"
    writer_storage = entry.runtime_data.primary.writer.storage
    path = storage.state.parent / f"handoff-{OPERATION}.json"
    if damage == "busy":
        with _held_elsewhere(storage.lock):
            assert (await content.async_inbox_handoff_receipt(OPERATION)).status == "unknown"
            assert (await asyncio.to_thread(read_inbox_handoff_receipt_offline, writer_storage, OPERATION)).status == "unknown"
    else:
        if damage in {"epoch", "missing epoch"}:
            with closing(sqlite3.connect(storage.db)) as conn, conn:
                if damage == "epoch":
                    conn.execute("UPDATE library_meta SET value=? WHERE key='epoch'", ("b" * 32,))
                else:
                    conn.execute("DELETE FROM library_meta WHERE key='epoch'")
        else:
            record = json.loads(path.read_text())
            if damage == "empty":
                record["files"] = []
            elif damage == "wrong name":
                record["files"][0]["source_name"] = "different.png"
            else:
                record["files"][0]["library_version"] = None
            path.write_text(json.dumps(record))
        assert (await content.async_inbox_handoff_receipt(OPERATION)).status == "unknown"
        assert (await asyncio.to_thread(read_inbox_handoff_receipt_offline, writer_storage, OPERATION)).status == "unknown"


@pytest.mark.parametrize("reader", ["enrolled", "cold"])
@pytest.mark.parametrize("damage", [
    "duplicate source_name", "committed with failure", "published commit", "79 vs 80",
    "producer manifest backslash", "source backslash", "destination backslash",
    "manifest too many bytes", "destination too many bytes", "tags without sidecar",
])
async def test_receipt_rejects_contradictory_file_evidence(hass, enrolled_service, tmp_path, monkeypatch, reader, damage):
    storage, entry, _, _ = enrolled_service
    additions, publish = _publisher(storage, tmp_path)
    monkeypatch.setattr(curator.ContentCurator, "_build_analyzer", lambda _: (None, "", None))
    content = curator.ContentCurator(hass, entry, None)
    result = await _start(content, storage, additions, publish, lambda _: None)
    assert result.status == "settled"
    path = storage.state.parent / f"handoff-{OPERATION}.json"
    record = json.loads(path.read_text())
    file, = record["files"]
    assert file["status"] == "committed" and file["reason"] is None
    if damage == "committed with failure":
        file["reason"] = "readback_failed"
    elif damage == "published commit":
        record["phase"] = "published"
        _set_fixture_gate(storage.state.parent, "producer-hold")
    elif damage == "79 vs 80":
        assert file["source_version"]["size"] == file["library_version"]["size"] == 79
        file["library_version"]["size"] = 80
    elif damage == "producer manifest backslash":
        record.update(phase="producer", names=["dir\\new.png"], files=[])
        _set_fixture_gate(storage.state.parent, "producer-hold")
    elif damage in {"source backslash", "manifest too many bytes"}:
        name = "dir\\new.png" if damage == "source backslash" else "é" * 126 + ".png"
        record["names"] = [name]
        file["source_name"] = name
    elif damage == "destination backslash":
        file["library_name"] = "dir\\new.png"
    elif damage == "destination too many bytes":
        file["library_name"] = "é" * 126 + ".png"
    elif damage == "tags without sidecar":
        assert file["specified_tags"] and file["sidecar_version"] is not None
        file["sidecar_version"] = None
    raw = json.dumps(record)
    if damage == "duplicate source_name":
        key = '"source_name": "new.png"'
        assert raw.count(key) == 1
        raw = raw.replace(key, f'"source_name": "different.png", {key}')
    path.write_text(raw)

    receipt = await _cold_receipt(entry) if reader == "cold" else await content.async_inbox_handoff_receipt(OPERATION)
    assert receipt.status == "unknown"
    assert receipt.generation is None and not receipt.files
    if damage == "duplicate source_name":
        assert receipt.reason == "Duplicate JSON field"
    elif damage in {"producer manifest backslash", "source backslash", "manifest too many bytes"}:
        assert receipt.reason == "Invalid handoff receipt inventory"
    else:
        assert receipt.reason == "Handoff receipt does not match the exact batch"
