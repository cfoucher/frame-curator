"""Enrolled recovery through the HA services with real SQLite and storage pins."""

import asyncio
import io
import json
import os
import sqlite3
import threading
from contextlib import closing

import pytest
from homeassistant.const import EVENT_HOMEASSISTANT_STARTED
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.start import async_at_started

from custom_components.frame_curator.const import DOMAIN
from custom_components.frame_curator.primary_writer import WriterUncertain
from custom_components.frame_curator.roles import library_runtime
from tests.test_export import _FORMAT_1_REFUSAL, _advance
from tests.test_export import export_clock as export_clock
from tests.test_primary_writer import (
    ENROLLMENT,
    HOLD,
    READY,
    _available_elsewhere,
    _generation,
    _held_elsewhere,
    _load_enrolled,
    _pin,
    _sqlite_can_begin_exclusive_elsewhere,
)
from tests.test_primary_writer import enrolled_fixture as enrolled_fixture
from tests.test_primary_writer import enrolled_service as enrolled_service
from tests.test_primary_writer import pytestmark as pytestmark
from tests.test_primary_writer import storage as storage


async def _load_recovery(hass, enrolled_fixture, tmp_path):
    storage, entry, original, _ = enrolled_fixture
    export = tmp_path / "export"
    check = tmp_path / "check"
    for path in (export, check):
        path.mkdir(mode=0o700)
    hass.config.media_dirs = {"fixture": str(tmp_path)}
    enrollment = {
        **storage.enrollment,
        "restore_check_dir": str(check),
        "pins": {**storage.enrollment["pins"], "export_dir": _pin(export), "restore_check_dir": _pin(check)},
    }
    assert hass.config_entries.async_update_entry(
        entry, options={**entry.options, ENROLLMENT: enrollment, "export_dir": str(export)},
    )
    await _load_enrolled(hass, enrolled_fixture)
    return storage, export, check, original


@pytest.fixture
async def recovery(hass, enrolled_fixture, tmp_path):
    return await _load_recovery(hass, enrolled_fixture, tmp_path)


async def _service(hass, service, **data):
    return await hass.services.async_call(DOMAIN, service, data, blocking=True, return_response=True)


@pytest.mark.parametrize("kind", ["export_dir", "restore_check_dir"])
async def test_thumbnail_storage_refuses_overlap_with_recovery_output(hass, enrolled_fixture, tmp_path, kind):
    from custom_components.frame_curator.thumbnail_storage import thumbnail_directory

    storage, entry, _, _ = enrolled_fixture
    output = tmp_path / "recovery-output"
    output.mkdir(mode=0o700)
    thumbs = output / "thumbs"
    thumbs.mkdir(mode=0o700)
    enrollment = {**storage.enrollment, "pins": {**storage.enrollment["pins"], kind: _pin(output)}}
    options = {**entry.options, ENROLLMENT: enrollment, "thumbs_dir": str(thumbs)}
    if kind == "export_dir":
        options["export_dir"] = str(output)
    else:
        enrollment["restore_check_dir"] = str(output)
    assert hass.config_entries.async_update_entry(entry, options=options)
    await _load_enrolled(hass, enrolled_fixture)

    with pytest.raises(OSError, match="overlaps a protected path"), thumbnail_directory(entry.runtime_data.primary):
        pytest.fail("A recovery output accepted thumbnail storage")
    assert not list(thumbs.iterdir())
    assert storage.generation.read_bytes() == _generation(7)
    assert storage.state.read_bytes() == READY


async def test_unpinned_recovery_requires_offline_provision(hass, enrolled_service):
    storage, _, _, _ = enrolled_service
    with pytest.raises(ServiceValidationError, match="pin.*offline"):
        await _service(hass, "export_now")
    with pytest.raises(ServiceValidationError, match="pin.*offline"):
        await _service(hass, "library_restore")
    assert storage.generation.read_bytes() == _generation(7)


async def test_recovery_repin_cannot_take_effect_through_a_warm_reload(hass, enrolled_service, tmp_path):
    storage, entry, _, _ = enrolled_service
    export = tmp_path / "extra-output"
    export.mkdir(mode=0o700)
    enrollment = {**storage.enrollment, "pins": {**storage.enrollment["pins"], "export_dir": _pin(export)}}
    assert await hass.config_entries.async_unload(entry.entry_id)
    assert hass.config_entries.async_update_entry(
        entry, options={**entry.options, ENROLLMENT: enrollment, "export_dir": str(export)},
    )
    assert not await hass.config_entries.async_setup(entry.entry_id)
    assert library_runtime(hass) is None
    assert storage.generation.read_bytes() == _generation(7)
    assert not list(export.iterdir())


async def test_export_holds_gate_and_advances_before_atomic_publication(hass, recovery, monkeypatch):
    storage, export, _, _ = recovery
    before = storage.db.read_bytes()
    replace = os.replace
    calls = []

    def observed(source, destination, **kwargs):
        if destination == "library.json":
            assert storage.state.read_bytes() == HOLD
            assert storage.generation.read_bytes() == _generation(8)
            assert not _available_elsewhere(storage.lock, "shared")
            calls.append(destination)
        return replace(source, destination, **kwargs)

    monkeypatch.setattr(os, "replace", observed)
    with _held_elsewhere(storage.lock, "shared"):
        with pytest.raises(ServiceValidationError, match="busy"):
            await _service(hass, "export_now")
    assert not list(export.iterdir())
    assert storage.generation.read_bytes() == _generation(7)
    assert await _service(hass, "export_now") == {"exported": True, "path": str(export / "library.json")}
    assert sorted(row["name"] for row in json.loads((export / "library.json").read_text())["rows"]) == [
        "art.png", "known.png",
    ]
    assert len(list(export.glob("library-*.json"))) == 1
    assert calls == ["library.json"]
    assert storage.db.read_bytes() == before
    assert storage.state.read_bytes() == READY
    assert _available_elsewhere(storage.lock)


async def test_export_shrink_preserves_live_backup_and_releases_ready(hass, export_clock, recovery):
    storage, export, _, _ = recovery
    assert (await _service(hass, "export_now"))["exported"]
    latest = export / "library.json"
    previous = latest.read_bytes()
    with closing(sqlite3.connect(storage.db)) as conn, conn:
        conn.execute("DELETE FROM local_art WHERE name = 'art.png'")
    assert not (await _service(hass, "export_now"))["exported"]
    assert latest.read_bytes() == previous
    side, = export.glob("library-suspect-*.json")
    assert [r["name"] for r in json.loads(side.read_text())["rows"]] == ["known.png"]
    assert storage.state.read_bytes() == READY
    assert storage.generation.read_bytes() == _generation(9)
    first = side.read_bytes()
    with closing(sqlite3.connect(storage.db)) as conn, conn:
        conn.execute("UPDATE local_art SET description = 'another snapshot'")
    assert not (await _service(hass, "export_now"))["exported"]
    assert side.read_bytes() == first
    assert len(list(export.glob("library-suspect-*.json"))) == 2
    assert storage.state.read_bytes() == READY
    assert storage.generation.read_bytes() == _generation(10)


async def test_enrolled_start_schedules_export_without_starting_replica(
    hass, export_clock, enrolled_fixture, tmp_path, monkeypatch,
):
    from custom_components.frame_curator import library_runtime as setup

    async def observe_backfill(_hass, primary):
        started.append(primary)

    started = []
    monkeypatch.setattr(setup, "async_at_started", async_at_started)
    monkeypatch.setattr(setup, "async_backfill", observe_backfill)
    storage, export, _, _ = await _load_recovery(hass, enrolled_fixture, tmp_path)
    with _held_elsewhere(storage.lock, "shared"):
        hass.bus.async_fire(EVENT_HOMEASSISTANT_STARTED)
        await hass.async_block_till_done()
        await _advance(hass, export_clock, 31)
    assert not list(export.iterdir())
    assert storage.generation.read_bytes() == _generation(7)
    await _service(hass, "set_crop", name="art.png", action="whole")
    await _advance(hass, export_clock, 31)
    assert (export / "library.json").is_file()
    assert storage.generation.read_bytes() == _generation(9)
    assert storage.state.read_bytes() == READY
    assert not storage.replica.exists()
    assert started == [enrolled_fixture[1].runtime_data.primary]


@pytest.mark.parametrize("uncertain", [False, True])
async def test_verified_tag_change_reaches_enrolled_export_scheduler(
    hass, export_clock, enrolled_fixture, tmp_path, monkeypatch, uncertain,
):
    from custom_components.frame_curator import library_runtime as setup
    from custom_components.frame_curator.verified_artwork import get_verified_artwork

    async def skip_backfill(_hass, _primary):
        pass

    storage, entry, _, _ = enrolled_fixture
    storage.enrollment["coverage_version"] = 1
    with closing(sqlite3.connect(storage.db)) as conn, conn:
        conn.execute("UPDATE local_art SET tags='sea', ai_tags='sea' WHERE name='art.png'")
    monkeypatch.setattr(setup, "async_at_started", async_at_started)
    monkeypatch.setattr(setup, "async_backfill", skip_backfill)
    _, output, _, _ = await _load_recovery(hass, enrolled_fixture, tmp_path)
    exporter = entry.runtime_data.primary.exporter
    export = exporter.async_export
    attempts = []

    async def observe_export(*args, **kwargs):
        attempts.append(storage.generation.read_bytes())
        return await export(*args, **kwargs)

    monkeypatch.setattr(exporter, "async_export", observe_export)
    hass.bus.async_fire(EVENT_HOMEASSISTANT_STARTED)
    await hass.async_block_till_done()
    await _advance(hass, export_clock, 31)
    latest = output / "library.json"
    previous = latest.read_bytes()
    assert storage.generation.read_bytes() == _generation(8)

    capability = get_verified_artwork(hass, entry.entry_id)
    async with capability.async_read_guard() as guard:
        evidence = (await guard.async_read_exact("art.png")).artwork

    def fail_finish(*_):
        raise OSError("synthetic tag finalization failure")

    with monkeypatch.context() as patch:
        if uncertain:
            patch.setattr(entry.runtime_data.primary.writer.storage, "_finish", fail_finish)
        result = await capability.async_add_specified(evidence, ["sea"])
    assert result.status == ("unknown" if uncertain else "added")
    with closing(sqlite3.connect(storage.db)) as conn:
        assert conn.execute(
            "SELECT specified_tags, revision FROM local_art WHERE name='art.png'",
        ).fetchone() == ("sea", evidence.revision)
    assert latest.read_bytes() == previous
    await _advance(hass, export_clock, 31)
    assert attempts == [_generation(7), _generation(9)]
    if uncertain:
        assert latest.read_bytes() == previous
        assert storage.state.read_bytes() == HOLD
        assert storage.generation.read_bytes() == _generation(9)
    else:
        row = next(row for row in json.loads(latest.read_bytes())["rows"] if row["name"] == "art.png")
        assert row["specified_tags"] == "sea"
        assert storage.state.read_bytes() == READY
        assert storage.generation.read_bytes() == _generation(10)
    assert not storage.replica.exists()


@pytest.mark.parametrize(
    ("original", "message"),
    [
        (b"unrecognized existing content", "The dated export is unreadable; inspect it during offline maintenance"),
        (b'{"format": 1, "rows": [{"name": "art.jpg", "tags": "blue"}]}', _FORMAT_1_REFUSAL),
    ],
    ids=["malformed", "format-1"],
)
async def test_export_does_not_replace_unreadable_dated_copy(hass, recovery, original, message):
    from custom_components.frame_curator.export import dt_util

    storage, export, _, _ = recovery
    dated = export / dt_util.now().strftime("library-%Y%m%d.json")
    dated.write_bytes(original)
    dated.chmod(0o600)
    with pytest.raises(ServiceValidationError) as caught:
        await _service(hass, "export_now")
    assert str(caught.value) == message
    assert dated.read_bytes() == original
    assert not (export / "library.json").exists()
    assert storage.generation.read_bytes() == _generation(7)


async def test_export_refuses_unrecovered_sqlite_journal(hass, recovery):
    storage, export, _, _ = recovery
    journal = storage.db.with_name(storage.db.name + "-journal")
    journal.write_bytes(b"requires inspection")
    with pytest.raises(ServiceValidationError, match="offline SQLite recovery"):
        await _service(hass, "export_now")
    assert journal.read_bytes() == b"requires inspection"
    assert not list(export.iterdir())
    assert storage.generation.read_bytes() == _generation(7)


@pytest.mark.parametrize("fault", ["directory", "latest_symlink", "latest_hardlink", "dated_hardlink"])
async def test_export_refuses_changed_or_aliased_destination_without_effects(hass, recovery, fault):
    from custom_components.frame_curator.export import dt_util

    storage, export, _, _ = recovery
    before = storage.db.read_bytes()
    if fault == "directory":
        export.rename(export.with_name("old-export"))
        export.mkdir(mode=0o700)
    else:
        name = dt_util.now().strftime("library-%Y%m%d.json") if fault == "dated_hardlink" else "library.json"
        if fault == "latest_symlink":
            (export / name).symlink_to(storage.db)
        else:
            (export / name).hardlink_to(storage.state)
    with pytest.raises(ServiceValidationError, match="pins changed|unsafe|isolated"):
        await _service(hass, "export_now")
    assert storage.db.read_bytes() == before
    assert storage.state.read_bytes() == READY
    assert storage.generation.read_bytes() == _generation(7)
    assert len(list(export.iterdir())) == (fault != "directory")


async def test_export_failure_after_publication_keeps_hold(hass, recovery, monkeypatch):
    storage, export, _, _ = recovery
    replace = os.replace

    def fail_after_replace(source, destination, **kwargs):
        answer = replace(source, destination, **kwargs)
        if destination == "library.json":
            raise OSError("synthetic error after export rename")
        return answer

    monkeypatch.setattr(os, "replace", fail_after_replace)
    with pytest.raises(WriterUncertain, match="reconcile"):
        await _service(hass, "export_now")
    assert (export / "library.json").is_file()
    assert storage.state.read_bytes() == HOLD
    assert storage.generation.read_bytes() == _generation(8)
    assert _available_elsewhere(storage.lock)


async def test_enrolled_export_preserves_same_process_sqlite_transaction(hass, recovery):
    storage, _, _, _ = recovery
    with closing(sqlite3.connect(storage.db)) as reader:
        reader.execute("BEGIN")
        assert reader.execute("SELECT COUNT(*) FROM local_art").fetchone() == (2,)
        assert not _sqlite_can_begin_exclusive_elsewhere(storage.db)
        assert (await _service(hass, "export_now"))["exported"]
        assert reader.in_transaction
        assert not _sqlite_can_begin_exclusive_elsewhere(storage.db)
        assert storage.state.read_bytes() == READY
    assert _sqlite_can_begin_exclusive_elsewhere(storage.db)


async def test_enrolled_export_preserves_both_copies_on_invalid_provenance(hass, recovery):
    storage, output, _, _ = recovery
    assert (await _service(hass, "export_now"))["exported"]
    original = {path.name: path.read_bytes() for path in output.iterdir()}
    with closing(sqlite3.connect(storage.db)) as conn, conn:
        conn.execute("UPDATE local_art SET ai_tagged_at='not-a-date' WHERE name='known.png'")
    assert not (await _service(hass, "export_now", accept_export_shrink=True))["exported"]
    assert {path.name: path.read_bytes() for path in output.iterdir()} == original
    assert storage.state.read_bytes() == READY
    assert storage.generation.read_bytes() == _generation(8)


async def test_enrolled_export_preserves_both_copies_on_nonfinite_width(hass, recovery):
    storage, output, _, _ = recovery
    assert (await _service(hass, "export_now"))["exported"]
    latest = output / "library.json"
    dated, = output.glob("library-*.json")
    original = latest.read_bytes(), dated.read_bytes()
    with closing(sqlite3.connect(storage.db)) as conn, conn:
        conn.execute("UPDATE local_art SET width=1e999 WHERE name='known.png'")
        assert conn.execute("SELECT width FROM local_art WHERE name='known.png'").fetchone() == (float("inf"),)

    assert not (await _service(hass, "export_now", accept_export_shrink=True))["exported"]
    assert (latest.read_bytes(), dated.read_bytes()) == original
    assert sorted(p.name for p in output.iterdir()) == sorted([latest.name, dated.name])
    assert storage.state.read_bytes() == READY
    assert storage.generation.read_bytes() == _generation(8)


async def test_enrolled_export_reports_unreadable_baseline_by_filename(hass, recovery):
    _, output, _, _ = recovery
    latest = output / "library.json"
    original = b'{"format": 3}'
    latest.write_bytes(original)

    assert not (await _service(hass, "export_now"))["exported"]

    issue = ir.async_get(hass).async_get_issue(DOMAIN, "export_unreadable")
    assert issue is not None
    assert issue.translation_placeholders["error"] == "library.json is not a format 2 library export"
    assert latest.read_bytes() == original


@pytest.mark.parametrize(
    ("mountpoint", "directory"),
    [
        (br"/fotos-\303\251t\303\251/alias", "/fotos-été/alias"),
        (br"/ascii\040spaces/alias", "/ascii spaces/alias"),
        (b"/ascii\rreturn/alias", "/ascii\rreturn/alias"),
        (b"/ascii\vvertical/alias", "/ascii\vvertical/alias"),
    ],
)
def test_mountinfo_octets_cannot_hide_a_protected_alias(monkeypatch, mountpoint, directory):
    from pathlib import Path

    from custom_components.frame_curator.primary_recovery import _require_isolated_mount

    data = b"82 1 8:48 / / rw - ext4 /dev/sdd rw\n84 1 8:48 /safe " + mountpoint + b" rw - ext4 /dev/sdd rw\n"

    def mountinfo(path, mode="r", **kwargs):
        assert path == "/proc/self/mountinfo"
        return io.BytesIO(data) if mode == "rb" else io.StringIO(data.decode("ascii"))

    monkeypatch.setattr("builtins.open", mountinfo)
    with pytest.raises(ServiceValidationError, match="alternate mount"):
        _require_isolated_mount(Path("/safe/output"), "82", (Path(directory) / "output",))


@pytest.mark.parametrize("fields", ["path_only", "pin_only", "null_path"])
def test_restore_check_requires_both_enrollment_fields(storage, fields):
    from custom_components.frame_curator.primary_writer import WriterStorage

    enrollment = {**storage.enrollment, "pins": dict(storage.enrollment["pins"])}
    if fields != "pin_only":
        enrollment["restore_check_dir"] = str(storage.library) if fields == "path_only" else None
    if fields == "pin_only":
        enrollment["pins"]["restore_check_dir"] = _pin(storage.library)
    with pytest.raises(ServiceValidationError, match="restore_check_dir path and pin"):
        WriterStorage._enrollment_identity(enrollment)


async def test_restore_check_is_readable_outside_busy_gate(hass, recovery):
    storage, export, check, _ = recovery
    await _service(hass, "export_now")
    before = storage.db.read_bytes()
    with _held_elsewhere(storage.lock):
        result = await _service(hass, "library_restore")
        assert result == {"rows": 2, "target_rows": 2, "sample_diff": []}
        custom = check / "new-check.db"
        assert await _service(
            hass, "library_restore", source=str(export / "library.json"), check_db=str(custom),
        ) == result
    with closing(sqlite3.connect(check / "restore-check.db")) as conn:
        assert conn.execute("SELECT name FROM local_art ORDER BY name").fetchall() == [
            ("art.png",), ("known.png",),
        ]
    assert sorted(p.name for p in check.iterdir()) == ["new-check.db", "restore-check.db"]
    assert storage.db.read_bytes() == before
    assert storage.generation.read_bytes() == _generation(8)
    assert storage.state.read_bytes() == READY
    with pytest.raises(ServiceValidationError, match="already exists"):
        await _service(hass, "library_restore")


async def test_enrolled_restore_reports_invalid_source_by_filename(hass, recovery):
    _, output, check, _ = recovery
    source = output / "library-20261228.json"
    source.write_text('{"format": 3}', encoding="utf-8")

    with pytest.raises(ServiceValidationError) as caught:
        await _service(hass, "library_restore", source=str(source))

    assert str(caught.value) == "Restore check failed: library-20261228.json is not a format 2 library export"
    assert not list(check.iterdir())


async def test_restore_uses_safe_source_and_refuses_replaced_check_directory(hass, recovery):
    storage, export, check, _ = recovery
    await _service(hass, "export_now")
    alias = check / "alias.json"
    alias.symlink_to(export / "library.json")
    with pytest.raises(ServiceValidationError, match="unsafe"):
        await _service(hass, "library_restore", source=str(alias))
    assert list(check.iterdir()) == [alias]
    previous = check.with_name("old-check")
    check.rename(previous)
    check.mkdir(mode=0o700)
    with pytest.raises(ServiceValidationError, match="pins changed"):
        await _service(hass, "library_restore")
    assert list(previous.iterdir()) == [previous / alias.name]
    assert not list(check.iterdir())
    assert storage.generation.read_bytes() == _generation(8)


@pytest.mark.parametrize(
    "target", ["media", "inbox", "db", "db_wal", "replica", "gate", "export", "symlink", "hardlink", "sidecar", "part"],
)
async def test_restore_check_refuses_protected_paths_and_existing_artifacts(hass, recovery, target):
    storage, export, check, original = recovery
    await _service(hass, "export_now")
    selected = {
        "media": original,
        "inbox": storage.inbox / "inbox-check.db",
        "db": storage.db,
        "db_wal": storage.db.with_name(storage.db.name + "-wal"),
        "replica": storage.replica,
        "gate": storage.generation,
        "export": export / "library.json",
    }.get(target, check / "check.db")
    if target == "symlink":
        selected.symlink_to(storage.state)
    if target == "hardlink":
        selected.hardlink_to(storage.state)
    if target in {"sidecar", "part"}:
        suffix = "-journal" if target == "sidecar" else ".part"
        (check / (selected.name + suffix)).symlink_to(storage.state)
    before = {p.name: p.lstat().st_ino for p in check.iterdir()}
    contents = [p.read_bytes() for p in (storage.db, storage.state, storage.generation, original)]
    with pytest.raises(ServiceValidationError, match="isolated|already exists"):
        await _service(hass, "library_restore", check_db=str(selected))
    assert {p.name: p.lstat().st_ino for p in check.iterdir()} == before
    assert [p.read_bytes() for p in (storage.db, storage.state, storage.generation, original)] == contents
    assert not storage.replica.exists()


async def test_live_restore_and_destructive_calls_refuse_without_effects(hass, recovery):
    storage, export, check, original = recovery
    before = storage.db.read_bytes(), original.read_bytes()
    with pytest.raises(ServiceValidationError, match="offline maintenance.*fresh enrollment"):
        await _service(hass, "library_restore", replace_live=True)
    with pytest.raises(ServiceValidationError, match="confirm_bulk_delete"):
        await hass.services.async_call(DOMAIN, "purge_database", {}, blocking=True)
    with pytest.raises(ServiceValidationError, match="same admission.*frame history"):
        await hass.services.async_call(DOMAIN, "purge_database", {"confirm_bulk_delete": True}, blocking=True)
    with pytest.raises(ServiceValidationError, match="filesystem unlink.*SQLite commit"):
        await hass.services.async_call(DOMAIN, "delete_art", {"content_id": "MY_OFFLINE"}, blocking=True)
    assert (storage.db.read_bytes(), original.read_bytes()) == before
    assert not list(export.iterdir())
    assert not list(check.iterdir())
    assert storage.generation.read_bytes() == _generation(7)
    assert storage.state.read_bytes() == READY


async def test_export_cancel_waits_for_publication_worker(hass, recovery, monkeypatch):
    storage, _, _, _ = recovery
    replace = os.replace
    entered = threading.Event()
    release = threading.Event()

    def paused(source, destination, **kwargs):
        if destination == "library.json":
            entered.set()
            assert release.wait(5)
        return replace(source, destination, **kwargs)

    monkeypatch.setattr(os, "replace", paused)
    task = asyncio.create_task(_service(hass, "export_now"))
    try:
        assert await asyncio.to_thread(entered.wait, 3)
        task.cancel()
        await asyncio.sleep(0)
        assert not task.done()
        assert not _available_elsewhere(storage.lock, "shared")
        assert storage.state.read_bytes() == HOLD
    finally:
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await task
    assert _available_elsewhere(storage.lock)
    assert storage.state.read_bytes() == HOLD
    assert storage.generation.read_bytes() == _generation(8)
