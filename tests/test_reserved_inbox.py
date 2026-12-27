"""Synthetic service-boundary checks for exact reserved Inbox batches."""

import asyncio
import os
import sqlite3
import threading
from contextlib import closing
from types import SimpleNamespace

import pytest
from homeassistant.exceptions import ServiceValidationError
from PIL import Image

from custom_components.frame_curator import curator
from custom_components.frame_curator import inbox_coordination as coordination
from custom_components.frame_curator.library_guard import curator_lock
from custom_components.frame_curator.primary_writer import WriterBlocked, WriterUncertain
from tests.test_primary_writer import (
    ENROLLMENT_ID,
    HOLD,
    READY,
    _available_elsewhere,
    _continuity_record,
    _generation,
    _import_image,
    _import_service,
    _replace_with_identical_record,
)
from tests.test_primary_writer import (
    enrolled_fixture as enrolled_fixture,
)
from tests.test_primary_writer import enrolled_service as enrolled_service
from tests.test_tag_files import mock_case_insensitive_lookup

pytestmark = pytest.mark.no_library


def _expected(image, tags=None):
    return {image.name: (image.lstat(), tags.lstat() if tags else None)}


def _adapter(hass, entry, monkeypatch, analyze):
    monkeypatch.setattr(
        curator.ContentCurator, "_build_analyzer",
        lambda self: (SimpleNamespace(analyze_image=analyze), "offline-test-key", None),
    )
    return curator.ContentCurator(hass, entry, None)


@pytest.mark.parametrize("change", ["extra image", "extra sidecar", "image replacement", "sidecar replacement"])
async def test_reserved_batch_refuses_inventory_drift_before_begin(hass, enrolled_service, monkeypatch, change):
    storage, entry, _, _ = enrolled_service
    supplied = change == "sidecar replacement"
    image, tags = _import_image(storage.inbox, "candidate.png", sidecar=supplied)
    inventory = _expected(image, tags if supplied else None)
    if change == "extra image":
        _import_image(storage.inbox, "late.png")
    elif change == "extra sidecar":
        tags.write_text('{"tags":["late"]}')
    elif change == "image replacement":
        Image.new("RGB", (9, 13), "orange").save(image)
    else:
        tags.write_text('{"tags":["replacement"]}')
    before = storage.db.read_bytes(), image.read_bytes()

    async def analyze(*args, **kwargs):
        pytest.fail("Refused inventory reached AI")

    result = await _adapter(hass, entry, monkeypatch, analyze).async_process_reserved_inbox(inventory)
    assert result.status == "refused"
    assert result.files[0].source_name == image.name
    assert result.files[0].status == "refused"
    assert (storage.db.read_bytes(), image.read_bytes()) == before
    assert storage.generation.read_bytes() == _generation(7)
    assert storage.state.read_bytes() == READY


@pytest.mark.parametrize("change", ["extra image", "image replacement"])
async def test_reserved_batch_keeps_hold_if_inventory_drifts_during_ai(
    hass, enrolled_service, monkeypatch, change,
):
    storage, entry, _, _ = enrolled_service
    image, tags = _import_image(storage.inbox, "candidate.png")
    inventory = _expected(image, tags)
    before = storage.db.read_bytes()

    async def analyze(*args, **kwargs):
        assert storage.generation.read_bytes() == _generation(8)
        assert storage.state.read_bytes() == HOLD
        assert curator_lock(hass).available()
        assert _available_elsewhere(storage.lock)
        if change == "extra image":
            _import_image(storage.inbox, "late.png")
        else:
            Image.new("RGB", (9, 13), "orange").save(image)
        return {"tags": ["blue"]}

    result = await _adapter(hass, entry, monkeypatch, analyze).async_process_reserved_inbox(inventory)
    assert result.status == "uncertain"
    assert result.files[0].status == "unknown"
    assert result.files[0].library_name is None
    assert storage.db.read_bytes() == before
    assert (storage.inbox / image.name).is_file()
    assert tags.is_file()
    assert storage.state.read_bytes() == HOLD
    assert storage.generation.read_bytes() == _generation(8)


async def test_reserved_batch_excludes_manual_scan_during_ai_and_reports_each_file(
    hass, enrolled_service, monkeypatch,
):
    storage, entry, _, _ = enrolled_service
    image, tags = _import_image(storage.inbox, "art.png")
    rejected, kept_tags = _import_image(storage.inbox, "retained.png")
    Image.new("RGB", (9, 13), "orange").save(rejected)
    expected_bytes = image.read_bytes()
    inventory = {**_expected(image, tags), **_expected(rejected, kept_tags)}
    started, release = asyncio.Event(), asyncio.Event()

    async def analyze(*args, **kwargs):
        assert curator_lock(hass).available()
        assert _available_elsewhere(storage.lock, "exclusive")
        assert kwargs["api_key"] == "offline-test-key"
        if not started.is_set():
            started.set()
            await release.wait()
            return {"tags": ["blue"]}
        return {"error": "offline test provider failure"}

    task = asyncio.create_task(
        _adapter(hass, entry, monkeypatch, analyze).async_process_reserved_inbox(inventory)
    )
    try:
        await asyncio.wait_for(started.wait(), 5)
        with pytest.raises(ServiceValidationError, match="busy"):
            await _import_service(hass, "process_inbox")
        with pytest.raises(ServiceValidationError, match="busy"):
            await _import_service(hass, "sync_library")
        assert image.is_file() and tags.is_file()
        assert storage.generation.read_bytes() == _generation(8)
    finally:
        release.set()
        result = await task
    assert result.status == "settled"
    assert [(item.source_name, item.status, item.library_name) for item in result.files] == [
        ("art.png", "committed", "art_1.png"),
        ("retained.png", "kept", None),
    ]
    dest = storage.library / "art_1.png"
    assert dest.read_bytes() == expected_bytes
    assert not image.exists() and not tags.exists()
    assert rejected.is_file() and kept_tags.is_file()
    assert result.files[0].library_version.st_ino == dest.lstat().st_ino
    assert result.files[0].specified_tags == frozenset({"winter", "gallery"})
    with closing(sqlite3.connect(storage.db)) as conn:
        assert conn.execute("SELECT ai_tags FROM local_art WHERE name='art_1.png'").fetchone() == ("blue",)
    assert storage.state.read_bytes() == READY
    assert storage.generation.read_bytes() == _generation(8)


async def test_reserved_batch_cancellation_during_ai_releases_unchanged_inventory(
    hass, enrolled_service, monkeypatch,
):
    storage, entry, _, _ = enrolled_service
    image, tags = _import_image(storage.inbox, "cancel.png")
    started = asyncio.Event()

    async def analyze(*args, **kwargs):
        started.set()
        await asyncio.Future()

    task = asyncio.create_task(
        _adapter(hass, entry, monkeypatch, analyze).async_process_reserved_inbox(_expected(image, tags))
    )
    await asyncio.wait_for(started.wait(), 5)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert _available_elsewhere(storage.lock)
    assert curator_lock(hass).available()
    assert image.is_file() and tags.is_file()
    assert storage.state.read_bytes() == READY
    assert storage.generation.read_bytes() == _generation(8)
    writer = entry.runtime_data.primary.writer
    assert await writer.async_check_ready() == (ENROLLMENT_ID, 8)


async def test_orderly_stop_checkpoints_an_unchanged_pending_reservation(hass, enrolled_service, monkeypatch):
    storage, entry, _, _ = enrolled_service
    image, tags = _import_image(storage.inbox, "stop.png")
    started = asyncio.Event()

    async def analyze(*args, **kwargs):
        started.set()
        await asyncio.Future()

    task = asyncio.create_task(
        _adapter(hass, entry, monkeypatch, analyze).async_process_reserved_inbox(_expected(image, tags))
    )
    shutdown = None
    try:
        await asyncio.wait_for(started.wait(), 5)
        shutdown = asyncio.create_task(entry.runtime_data.primary.writer.async_shutdown())
        done, _ = await asyncio.wait((shutdown,), timeout=2)
        assert shutdown in done
        await shutdown
        with pytest.raises(asyncio.CancelledError):
            await task
    finally:
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        if shutdown is not None:
            await shutdown
    assert image.is_file() and tags.is_file()
    assert storage.state.read_bytes() == READY
    assert storage.continuity.read_bytes() == _continuity_record(8, gate=storage.gate)


@pytest.mark.parametrize("change", [None, "library", "extra-inbox", "image-version", "sidecar-version", "database"])
async def test_reserved_prepare_error_recovers_only_unchanged_inventory(
    hass, enrolled_service, monkeypatch, caplog, change,
):
    storage, entry, _, _ = enrolled_service
    image, tags = _import_image(storage.inbox, "candidate.png")
    before = storage.db.read_bytes(), image.read_bytes()
    content = curator.ContentCurator(hass, entry, None)

    def prepare_error():
        if change == "library":
            _import_image(storage.library, "unexpected.png")
        elif change == "extra-inbox":
            _import_image(storage.inbox, "unexpected.png")
        elif change == "image-version":
            before_mtime = image.stat().st_mtime_ns
            image.write_bytes(image.read_bytes())
            os.utime(image, ns=(before_mtime, before_mtime + 10**9))
        elif change == "sidecar-version":
            before_mtime = tags.stat().st_mtime_ns
            tags.write_bytes(tags.read_bytes())
            os.utime(tags, ns=(before_mtime, before_mtime + 10**9))
        elif change == "database":
            with closing(sqlite3.connect(storage.db)) as conn, conn:
                conn.execute("UPDATE local_art SET description='changed during prepare'")
        raise RuntimeError("fixture preparation failed")

    monkeypatch.setattr(content, "_build_analyzer", prepare_error)
    result = await content.async_process_reserved_inbox(_expected(image, tags))
    assert storage.generation.read_bytes() == _generation(8)
    assert image.read_bytes() == before[1]
    if change != "database":
        assert storage.db.read_bytes() == before[0]
    if change:
        assert result.status == "uncertain"
        assert storage.state.read_bytes() == HOLD
    else:
        assert result.status == "settled"
        assert result.preparation_error == "RuntimeError"
        assert result.files[0].status == "kept"
        assert result.files[0].reason == "preparation_failed"
        assert storage.state.read_bytes() == READY
        assert await entry.runtime_data.primary.writer.async_check_ready() == (ENROLLMENT_ID, 8)
        assert any(
            record.levelname == "WARNING" and "RuntimeError: fixture preparation failed" in record.getMessage()
            for record in caplog.records
        )


async def test_recovered_prepare_logs_do_not_disclose_credentials(hass, enrolled_service, monkeypatch, caplog):
    storage, entry, _, _ = enrolled_service
    secret = "synthetic-provider-credential"
    monkeypatch.setattr(hass.config_entries, "async_schedule_reload", lambda *_: None)
    hass.config_entries.async_update_entry(entry, options={**entry.options, "ai_provider": "none", "gemini_api_key": secret})
    image, tags = _import_image(storage.inbox, "candidate.png")
    content = curator.ContentCurator(hass, entry, None)

    def prepare_error():
        raise ValueError(f"provider rejected {secret}")

    monkeypatch.setattr(content, "_build_analyzer", prepare_error)
    result = await content.async_process_reserved_inbox(_expected(image, tags))
    assert result.status == "settled"
    assert result.preparation_error == "ValueError"
    assert "ValueError: provider rejected [redacted]" in caplog.text
    assert secret not in caplog.text and secret not in repr(result)


@pytest.mark.parametrize("already_registered", [False, True])
async def test_reserved_merges_byte_identical_images(hass, enrolled_service, monkeypatch, already_registered):
    storage, entry, _, _ = enrolled_service
    first, first_tags = _import_image(storage.inbox, "first.png")
    second, second_tags = _import_image(storage.inbox, "second.png")
    second.write_bytes(first.read_bytes())
    second_tags.write_text('{"tags":["second"]}')
    content = curator.ContentCurator(hass, entry, None)
    expected_name = first.name
    if already_registered:
        target = storage.library / "art.png"
        first.write_bytes(target.read_bytes())
        second.write_bytes(target.read_bytes())
        expected_name = target.name
    ai_calls = []

    async def analyze(*args, **kwargs):
        ai_calls.append(True)
        return {"tags": ["blue"]}

    monkeypatch.setattr(content, "_build_analyzer", lambda: (SimpleNamespace(analyze_image=analyze), "key", None))
    result = await content.async_process_reserved_inbox({**_expected(first, first_tags), **_expected(second, second_tags)})

    assert result.status == "settled"
    assert [(item.status, item.library_name) for item in result.files] == [
        ("merged" if already_registered else "committed", expected_name), ("merged", expected_name),
    ]
    assert len(ai_calls) == (0 if already_registered else 1)
    assert not list(storage.inbox.iterdir())
    with closing(sqlite3.connect(storage.db)) as conn:
        tags, revision = conn.execute(
            "SELECT specified_tags, revision FROM local_art WHERE name=?", (expected_name,),
        ).fetchone()
        assert "second" in tags.split(",")
        assert result.files[-1].row_revision == revision


async def test_reserved_duplicate_merges_into_an_entry_with_another_spelling(hass, enrolled_service, monkeypatch):
    storage, entry, stored, _ = enrolled_service
    registered = stored.with_name("Art.png")
    with closing(sqlite3.connect(storage.db)) as conn, conn:
        conn.execute("UPDATE local_art SET name=?, file_path=? WHERE name='art.png'", (registered.name, str(registered)))
    image, tags = _import_image(storage.inbox, "copy.png")
    image.write_bytes(stored.read_bytes())
    inventory = _expected(image, tags)
    before = sorted(storage.library.iterdir())
    mock_case_insensitive_lookup(monkeypatch, registered, stored)

    async def analyze(*args, **kwargs):
        pytest.fail("A duplicate needs no AI analysis")

    result = await _adapter(hass, entry, monkeypatch, analyze).async_process_reserved_inbox(inventory)
    assert result.status == "settled"
    assert [(item.status, item.library_name) for item in result.files] == [("merged", registered.name)]
    assert not image.exists() and sorted(storage.library.iterdir()) == before
    assert storage.state.read_bytes() == READY


async def test_reserved_duplicate_breaks_ai_failure_streak(hass, enrolled_service, monkeypatch):
    storage, entry, _, _ = enrolled_service
    inventory = {}
    for prefix, color in zip("abcde", ["red", "orange", "yellow", "green", "navy"], strict=True):
        image, tags = _import_image(storage.inbox, f"{prefix}.png")
        if prefix == "c":
            image.write_bytes((storage.library / "art.png").read_bytes())
        else:
            Image.new("RGB", (9, 13), color).save(image)
        inventory.update(_expected(image, tags))

    calls = 0

    async def analyze(*args, **kwargs):
        nonlocal calls
        calls += 1
        if calls <= 3:
            return {"error": "fixture provider timeout", "category": "timeout", "batch_fatal": False}
        return {"tags": ["blue"]}

    result = await _adapter(hass, entry, monkeypatch, analyze).async_process_reserved_inbox(inventory)
    assert result.status == "settled"
    assert [(item.source_name, item.status) for item in result.files] == [
        ("a.png", "kept"), ("b.png", "kept"), ("c.png", "merged"), ("d.png", "kept"), ("e.png", "committed"),
    ]
    assert calls == 4


@pytest.mark.parametrize("outcome", ["clean", "clean_checkpoint", "cleanup_error", "finalization_error"])
async def test_reserved_batch_cancellation_at_ready_publication(hass, enrolled_service, monkeypatch, outcome):
    storage, entry, _, _ = enrolled_service
    image, tags = _import_image(storage.inbox, "late-cancel.png")
    writer = entry.runtime_data.primary.writer
    gate_info = storage.gate.stat()
    ready, release = asyncio.Event(), threading.Event()
    sync = os.fsync
    track_close = coordination._track_close

    def pause_ready_sync(fd):
        if not os.path.samestat(os.fstat(fd), gate_info) or storage.state.read_bytes() != READY:
            return sync(fd)
        if outcome != "finalization_error":
            sync(fd)
        hass.loop.call_soon_threadsafe(ready.set)
        assert release.wait(5)
        if outcome == "finalization_error":
            raise OSError("injected ready directory fsync failure")

    def report_cleanup_error(stack, fd, name, errors):
        if name == "lock":
            def after_close():
                if storage.state.read_bytes() == READY:
                    errors.append((name, OSError("injected lock cleanup error")))

            stack.callback(after_close)
        return track_close(stack, fd, name, errors)

    async def analyze(*_args, **_kwargs):
        return {"tags": ["blue"]}

    with monkeypatch.context() as patch:
        patch.setattr(coordination.os, "fsync", pause_ready_sync)
        if outcome == "cleanup_error":
            patch.setattr(coordination, "_track_close", report_cleanup_error)
        task = asyncio.create_task(
            _adapter(hass, entry, patch, analyze).async_process_reserved_inbox(_expected(image, tags))
        )
        try:
            await asyncio.wait_for(ready.wait(), 5)
            assert storage.state.read_bytes() == READY
            assert not _available_elsewhere(storage.lock, "shared")
            task.cancel()
            await asyncio.sleep(0)
            assert not task.done()
        finally:
            release.set()
            with pytest.raises(asyncio.CancelledError) as cancelled:
                await task

    assert (storage.library / image.name).is_file()
    assert not image.exists() and not tags.exists()
    with closing(sqlite3.connect(storage.db)) as conn:
        assert conn.execute("SELECT ai_tags FROM local_art WHERE name='late-cancel.png'").fetchone() == ("blue",)
    assert storage.state.read_bytes() == (HOLD if outcome == "finalization_error" else READY)
    assert storage.generation.read_bytes() == _generation(8)
    assert storage.continuity.read_bytes() == _continuity_record(8)
    assert curator_lock(hass).available()
    assert _available_elsewhere(storage.lock)
    if outcome == "clean_checkpoint":
        assert await writer.async_check_ready() == (ENROLLMENT_ID, 8)
        assert await hass.config_entries.async_unload(entry.entry_id)
        assert storage.continuity.read_bytes() == _continuity_record(8, gate=storage.gate)
        return
    if outcome == "cleanup_error":
        assert any("injected lock cleanup error" in note for note in cancelled.value.__notes__)
    if outcome == "clean":
        assert await writer.async_check_ready() == (ENROLLMENT_ID, 8)
        # A fresh inode with the same contents must still break continuity.
        _replace_with_identical_record(storage.state)
    with pytest.raises(WriterBlocked, match="^Primary mutation continuity failed; re-enrollment is required$"):
        await writer.async_check_ready()


async def test_retirement_cannot_certify_a_pending_reservation(hass, enrolled_service):
    storage, entry, _, _ = enrolled_service
    writer = entry.runtime_data.primary.writer
    prepared, release = asyncio.Event(), asyncio.Event()

    async def prepare(_plan):
        prepared.set()
        await release.wait()

    async def work(_scope, _plan):
        pytest.fail("A retired reservation executed effects")

    async def verify(_scope):
        pytest.fail("A retired reservation reached verification")

    task = asyncio.create_task(writer.async_reserved_commit(lambda: None, prepare, work, verify))
    try:
        await asyncio.wait_for(prepared.wait(), 5)
        assert _available_elsewhere(storage.lock)
        await writer.async_shutdown()
        assert storage.state.read_bytes() == HOLD
        assert storage.continuity.read_bytes() == _continuity_record(8)
    finally:
        release.set()
        with pytest.raises(WriterUncertain):
            await task


@pytest.mark.parametrize("record", ["state", "generation"])
async def test_reserved_batch_rejects_replaced_hold_record_before_effects(hass, enrolled_service, monkeypatch, record):
    storage, entry, _, _ = enrolled_service
    image, tags = _import_image(storage.inbox, "hold.png")
    before = storage.db.read_bytes(), image.read_bytes(), tags.read_bytes()

    async def analyze(*args, **kwargs):
        assert _available_elsewhere(storage.lock)
        _replace_with_identical_record(getattr(storage, record))
        return {"tags": ["blue"]}

    result = await _adapter(hass, entry, monkeypatch, analyze).async_process_reserved_inbox(_expected(image, tags))
    assert result.status == "uncertain"
    assert (storage.db.read_bytes(), image.read_bytes(), tags.read_bytes()) == before
    assert storage.state.read_bytes() == HOLD
    assert storage.generation.read_bytes() == _generation(8)
    with pytest.raises(WriterBlocked, match="^Primary mutation continuity failed; re-enrollment is required$"):
        await _import_service(hass, "process_inbox")


async def test_reserved_batch_keeps_verified_evidence_when_later_registration_is_uncertain(
    hass, enrolled_service, monkeypatch,
):
    storage, entry, _, _ = enrolled_service
    first, first_tags = _import_image(storage.inbox, "a-first.png")
    last, last_tags = _import_image(storage.inbox, "z-last.png")
    Image.new("RGB", (9, 13), "orange").save(last)
    inventory = {**_expected(first, first_tags), **_expected(last, last_tags)}
    inbox = storage.inbox.stat()
    first_synced = []
    sync_file = os.fsync

    def observe_directory_sync(fd):
        if os.path.samestat(inbox, os.fstat(fd)) and not first.exists() and last.exists():
            first_synced.append(True)
        sync_file(fd)

    monkeypatch.setattr(os, "fsync", observe_directory_sync)
    with closing(sqlite3.connect(storage.db)) as conn, conn:
        conn.execute(
            "CREATE TRIGGER lose_last_tags AFTER INSERT ON local_art WHEN NEW.file_path LIKE '%/z-last.png' "
            "BEGIN UPDATE local_art SET specified_tags = '' WHERE rowid = NEW.rowid; END"
        )
    monkeypatch.setattr(curator.ContentCurator, "_build_analyzer", lambda self: (None, "", None))
    result = await curator.ContentCurator(hass, entry, None).async_process_reserved_inbox(inventory)
    assert result.status == "uncertain"
    assert [(file.source_name, file.status, file.library_name) for file in result.files] == [
        ("a-first.png", "committed", "a-first.png"),
        ("z-last.png", "unknown", None),
    ]
    assert (storage.library / first.name).is_file()
    assert not (storage.library / first_tags.name).exists()
    assert (storage.library / last.name).is_file()
    assert (storage.library / last_tags.name).is_file()
    assert first_synced
    assert storage.state.read_bytes() == HOLD
    assert storage.generation.read_bytes() == _generation(8)


async def test_reserved_inbox_cannot_fall_back_without_enrolled_writer(hass, enrolled_service, monkeypatch):
    storage, entry, _, _ = enrolled_service
    image, tags = _import_image(storage.inbox, "unavailable.png")
    other, _ = _import_image(storage.inbox, "also-unavailable.png", sidecar=False)
    monkeypatch.setattr(entry.runtime_data.primary, "writer", None)

    async def analyze(*args, **kwargs):
        pytest.fail("The reserved importer fell back to a legacy AI path")

    inventory = {**_expected(image, tags), **_expected(other)}
    result = await _adapter(hass, entry, monkeypatch, analyze).async_process_reserved_inbox(inventory)
    assert result.status == "refused"
    [second, file] = result.files
    assert (second.source_name, second.status, second.sidecar_version) == (other.name, "refused", None)
    assert (file.source_name, file.status) == (image.name, "refused")
    assert file.source_version.st_ino == image.lstat().st_ino
    assert file.sidecar_version.st_ino == tags.lstat().st_ino
    assert image.is_file() and tags.is_file()
    assert storage.state.read_bytes() == READY
    assert storage.generation.read_bytes() == _generation(7)


@pytest.mark.parametrize("change", ["tags", "provenance", "destination", "sidecar", "partial"])
async def test_reserved_batch_rechecks_every_settled_destination(hass, enrolled_service, monkeypatch, change):
    from custom_components.frame_curator.primary_imports import EnrolledImports

    storage, entry, _, _ = enrolled_service
    first, first_tags = _import_image(storage.inbox, "a-first.png")
    second, second_tags = _import_image(storage.inbox, "z-second.png")
    Image.new("RGB", (9, 13), "orange").save(second)
    first_dest = storage.library / first.name
    inventory = {**_expected(first, first_tags), **_expected(second, second_tags)}
    if change in {"tags", "provenance", "partial"}:
        column = "ai_tags" if change == "provenance" else "specified_tags"
        where = "name = 'a-first.png' OR rowid = NEW.rowid" if change == "partial" else "name = 'a-first.png'"
        with closing(sqlite3.connect(storage.db)) as conn, conn:
            conn.execute(
                "CREATE TRIGGER rewrite_previous AFTER INSERT ON local_art "
                f"WHEN NEW.file_path LIKE '%/z-second.png' BEGIN "
                f"UPDATE local_art SET {column} = 'rewritten' WHERE {where}; END"
            )
    else:
        register = EnrolledImports._register

        def change_first_after_second(self, *args, **kwargs):
            evidence = register(self, *args, **kwargs)
            if evidence.path.name == second.name:
                if change == "destination":
                    Image.new("RGB", (9, 13), "orange").save(first_dest)
                else:
                    (storage.library / first_tags.name).write_bytes(b'{"tags":["reappeared"]}')
            return evidence

        monkeypatch.setattr(EnrolledImports, "_register", change_first_after_second)
    monkeypatch.setattr(curator.ContentCurator, "_build_analyzer", lambda self: (None, "", None))
    result = await curator.ContentCurator(hass, entry, None).async_process_reserved_inbox(inventory)
    assert result.status == "uncertain"
    invalid, latter = result.files
    assert (invalid.source_name, invalid.status, invalid.library_name, invalid.library_version) == (
        first.name, "unknown", None, None,
    )
    assert (latter.source_name, latter.status) == (second.name, "unknown" if change == "partial" else "committed")
    assert storage.state.read_bytes() == HOLD
    assert storage.generation.read_bytes() == _generation(8)


async def test_reserved_batch_drains_image_reader_before_propagating_cancellation(
    hass, enrolled_service, monkeypatch,
):
    from custom_components.frame_curator.primary_imports import EnrolledImports

    storage, entry, _, _ = enrolled_service
    image, tags = _import_image(storage.inbox, "cancel-read.png")
    started, release, finished = threading.Event(), threading.Event(), threading.Event()
    read_pair = EnrolledImports._prepare_pair

    def paused_read(self, *args):
        started.set()
        try:
            assert release.wait(15)
            return read_pair(self, *args)
        finally:
            finished.set()

    async def analyze(*args, **kwargs):
        pytest.fail("Cancelled image read reached AI")

    monkeypatch.setattr(EnrolledImports, "_prepare_pair", paused_read)
    task = asyncio.create_task(
        _adapter(hass, entry, monkeypatch, analyze).async_process_reserved_inbox(_expected(image, tags))
    )
    try:
        assert await hass.async_add_executor_job(started.wait, 5)
        task.cancel()
        await asyncio.sleep(0)
        task.cancel()
        _, pending = await asyncio.wait((task,), timeout=0.1)
        assert task in pending
        assert not finished.is_set()
        assert storage.state.read_bytes() == HOLD
        assert curator_lock(hass).available()
        assert _available_elsewhere(storage.lock)
    finally:
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await task
    assert finished.is_set()
    assert image.is_file() and tags.is_file()
    assert storage.state.read_bytes() == READY


@pytest.mark.parametrize("manual_service", ["process_inbox", "sync_library"])
@pytest.mark.parametrize("reservation", ["active", "settled"])
async def test_reserved_batch_invalidates_prepared_manual_ai_dispatch(
    hass, enrolled_service, monkeypatch, manual_service, reservation,
):
    from custom_components.frame_curator.primary_imports import EnrolledImports

    storage, entry, _, _ = enrolled_service
    image, tags = _import_image(storage.inbox, "reserved.png")
    if manual_service == "sync_library":
        _import_image(storage.library, "manual.png")
    read_pair = EnrolledImports._prepare_pair
    prepared, release_manual = threading.Event(), threading.Event()
    reserved_ai, release_reserved = asyncio.Event(), asyncio.Event()
    manual_ai = []

    def prepare_then_pause(self, path, version, action):
        pair = read_pair(self, path, version, action)
        if action != "Reserved Inbox":
            prepared.set()
            assert release_manual.wait(15)
        return pair

    async def analyze(*args, **kwargs):
        if asyncio.current_task() is manual:
            manual_ai.append(True)
        else:
            reserved_ai.set()
            if reservation == "active":
                await release_reserved.wait()
        return {"tags": ["blue"]}

    monkeypatch.setattr(EnrolledImports, "_prepare_pair", prepare_then_pause)
    content = _adapter(hass, entry, monkeypatch, analyze)
    manual = asyncio.create_task(getattr(content, f"async_{manual_service}")())
    reserved = None
    try:
        assert await hass.async_add_executor_job(prepared.wait, 5)
        reserved = asyncio.create_task(content.async_process_reserved_inbox(_expected(image, tags)))
        await asyncio.wait_for(reserved_ai.wait(), 5)
        if reservation == "settled":
            assert (await reserved).status == "settled"
        release_manual.set()
        if reservation == "active":
            with pytest.raises(ServiceValidationError, match="busy"):
                await manual
        else:
            summary = await manual
            assert summary["count" if manual_service == "process_inbox" else "added"] == 0
            assert "generation changed" in summary["error"]
        assert not manual_ai
    finally:
        release_manual.set()
        release_reserved.set()
        await asyncio.gather(manual, *([reserved] if reserved else []), return_exceptions=True)
    assert reserved.result().status == "settled"
    assert storage.generation.read_bytes() == _generation(8)


@pytest.mark.parametrize("action", ["process_inbox", "sync_library"])
async def test_manual_import_keeps_partial_summary_after_tag_write(hass, enrolled_service, monkeypatch, action):
    from custom_components.frame_curator.primary_tags import async_update_tags

    storage, entry, _, _ = enrolled_service
    folder = storage.inbox if action == "process_inbox" else storage.library
    first, _ = _import_image(folder, "a-first.png")
    second, _ = _import_image(folder, "b-second.png")
    Image.new("RGB", (9, 13), "orange").save(second)
    calls = 0

    async def analyze(*args, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 2:
            await async_update_tags(hass, entry.runtime_data, name=first.name, add=["new tag"], remove=[])
        return {"tags": ["blue"]}

    content = _adapter(hass, entry, monkeypatch, analyze)
    summary = await getattr(content, f"async_{action}")()
    assert summary["count" if action == "process_inbox" else "added"] == 1
    assert summary["skipped"] == 0
    assert "generation changed" in summary["error"]
    assert storage.state.read_bytes() == READY
    assert (storage.library / first.name).is_file() and second.is_file()
    with closing(sqlite3.connect(storage.db)) as conn:
        assert conn.execute("SELECT name FROM local_art WHERE name IN (?, ?)", (first.name, second.name)).fetchall() == [
            (first.name,),
        ]
