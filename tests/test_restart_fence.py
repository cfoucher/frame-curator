"""Fresh HA processes against the same disposable, independently pinned storage."""

import asyncio
import hashlib
import json
import os
import sqlite3
import subprocess
import sys
import threading
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace

import pytest
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import CoreState
from homeassistant.helpers.start import async_at_started
from homeassistant.setup import async_setup_component
from PIL import Image

from custom_components.frame_curator import inbox_coordination, library_runtime, primary_crop, primary_metadata, primary_writer
from custom_components.frame_curator.const import AI_PROVIDER_NONE, CONF_AI_PROVIDER
from custom_components.frame_curator.roles import library_runtime as current_library
from custom_components.frame_curator.verified_artwork import get_verified_artwork
from tests.test_primary_writer import CONTINUITY_FILE, HOLD, READY, _crop_service, _entry, _generation, _pin, _provision_storage
from tests.test_primary_writer import _continuity_record as _record
from tests.test_primary_writer import _publish_fixture_record as _publish

pytestmark = [
    pytest.mark.no_library,
    pytest.mark.skipif(sys.platform != "linux", reason="Linux ext4 and flock"),
]

_REQUEST = "FRAME_CURATOR_RESTART_TEST_REQUEST"


@pytest.fixture
def restart_storage(hass, tmp_path, monkeypatch):
    storage = _provision_storage(hass, tmp_path, monkeypatch)
    storage.enrollment["coverage_version"] = 1
    image = storage.library / "art.png"
    Image.new("RGB", (8, 11), "blue").save(image)
    with closing(sqlite3.connect(storage.db)) as conn, conn:
        conn.execute("INSERT INTO local_art(file_path, width, height) VALUES (?, 8, 11)", (str(image),))
    return storage


def _fresh_process(storage, label, action, *, exit_code=0):
    root = storage.gate.parent
    request = root / f"{label}-request.json"
    result = root / f"{label}-result.json"
    request.write_text(json.dumps({
        "options": storage.options,
        "config": str(storage.db.parent.parent),
        "cache": str(storage.part.parent),
        "db": str(storage.db),
        "gate": str(storage.gate),
        "record": str(storage.continuity),
        "action": action,
        "result": str(result),
    }))
    with (root / f"{label}.log").open("w+") as log:
        process = subprocess.Popen(
            [
                sys.executable, "-m", "pytest", "-p", "no:cacheprovider",
                "-o", "addopts=--allow-hosts=127.0.0.1,::1 --allow-unix-socket",
                "--basetemp", str(root / f"{label}-pytest"), "-q",
                "tests/test_restart_fence.py::test_restart_child",
            ],
            cwd=Path(__file__).resolve().parents[1],
            env={**os.environ, _REQUEST: str(request)},
            stdout=log, stderr=subprocess.STDOUT,
        )
        with process:
            try:
                code = process.wait(timeout=45)
            except subprocess.TimeoutExpired:
                process.kill()
                raise
        log.seek(0)
        assert code == exit_code, log.read()
    observed = json.loads(result.read_text())
    assert observed["pid"] == process.pid != os.getpid()
    result.write_text(json.dumps({**observed, "action": action, "exit_code": code}))
    return observed


@pytest.mark.skipif(not os.environ.get(_REQUEST), reason="invoked by a restart fixture in a fresh Python process")
async def test_restart_child(hass, monkeypatch, caplog):
    case = json.loads(Path(os.environ[_REQUEST]).read_text())
    action = case["action"]
    hass.config.config_dir = case["config"]
    hass.config.media_dirs = {"fixture": case["options"]["library_dir"]}
    monkeypatch.setattr(library_runtime, "CACHE_DIR", Path(case["cache"]))
    # Match the parent writer fixtures. Keep unrelated background metadata
    # jobs out of other assertions. The drain case needs real startup metadata.
    metadata_drain = action in {"metadata-unload", "metadata-ha-stop"}
    if metadata_drain:
        assert library_runtime.async_at_started is async_at_started
    else:
        monkeypatch.setattr(library_runtime, "async_at_started", lambda *_: lambda: None)
    assert await async_setup_component(hass, "http", {})
    entry = _entry(hass, SimpleNamespace(options=case["options"]), enrolled=action != "legacy-restore")
    admitted = await hass.config_entries.async_setup(entry.entry_id)
    output = Path(case["result"])
    result = {"pid": os.getpid(), "admitted": admitted}
    if not admitted:
        assert current_library(hass) is None
        assert entry.state is ConfigEntryState.SETUP_RETRY
        output.write_text(json.dumps(result))
        return

    owner = entry.runtime_data.primary.writer
    if metadata_drain:
        await _drain_startup_write(hass, entry, case, result, monkeypatch)
        output.write_text(json.dumps(result))
        return
    if action == "legacy-restore":
        assert owner is None
        assert await hass.config_entries.async_unload(entry.entry_id)
        output.write_text(json.dumps(result))
        return

    cap = get_verified_artwork(hass, entry.entry_id)
    async with cap.async_read_guard() as guard:
        assert (await guard.async_read_exact("art.png")).status == "unique"
    record = Path(case["record"])
    gate = Path(case["gate"])
    checkpoint_close_fault = action in {"post-clean-lock-close", "post-clean-directory-close"}
    if action in {"whole", "reset", "failed-clean-sync", "ha-stop"} or checkpoint_close_fault:
        store = primary_crop._store

        def observe_before_effect(*args):
            result["before_effect"] = record.read_text()
            return store(*args)

        with monkeypatch.context() as patch:
            patch.setattr(primary_crop, "_store", observe_before_effect)
            await _crop_service(hass, "reset" if action == "reset" else "whole")
        async with cap.async_read_guard() as guard:
            assert (await guard.async_read_exact("art.png")).status == "unique"
        result["before_unload"] = record.read_text()
    elif action == "failed-ready-sync":
        sync = os.fsync
        gate_version = gate.stat()

        def fail_gate_ready_sync(fd):
            if os.path.samestat(os.fstat(fd), gate_version) and (gate / "gate.state").read_bytes() == READY:
                raise OSError("injected failure after gate ready replacement")
            return sync(fd)

        with monkeypatch.context() as patch:
            patch.setattr(inbox_coordination.os, "fsync", fail_gate_ready_sync)
            with pytest.raises(primary_writer.WriterUncertain):
                await _crop_service(hass, "whole")
    elif action == "abrupt-exit":
        finish = owner.storage._finish

        def exit_after_gate_ready(*args):
            finish(*args)
            assert (gate / "gate.state").read_bytes() == READY
            output.write_text(json.dumps({**result, "before_exit": record.read_text()}))
            os._exit(73)

        monkeypatch.setattr(owner.storage, "_finish", exit_after_gate_ready)
        await _crop_service(hass, "whole")
        pytest.fail("The writer did not reach the exit point")
    elif action == "failed-active-sync":
        sync = os.fsync
        independent = record.parent.stat()

        def fail_active_sync(fd):
            if os.path.samestat(os.fstat(fd), independent) and record.read_bytes() == _record(8):
                raise OSError("injected failure after active record replacement")
            return sync(fd)

        with monkeypatch.context() as patch:
            patch.setattr(inbox_coordination.os, "fsync", fail_active_sync)
            with pytest.raises(primary_writer.WriterUncertain):
                await _crop_service(hass, "whole")
    else:
        assert action == "probe"

    if action == "ha-stop":
        await hass.async_stop()
        assert hass.state is CoreState.stopped
        assert entry.state is ConfigEntryState.LOADED
        result["after_stop"] = record.read_text()
        output.write_text(json.dumps(result))
        # The real HA stop has finished. Skip fixture teardown so it cannot
        # unload the entry and certify the record on behalf of a broken listener.
        os._exit(0)

    with monkeypatch.context() as patch:
        if action == "failed-clean-sync":
            sync = os.fsync
            independent = record.parent.stat()

            def fail_clean_sync(fd):
                if os.path.samestat(os.fstat(fd), independent) and record.read_bytes() == _record(8, gate=gate):
                    raise OSError("injected failure after clean record replacement")
                return sync(fd)

            patch.setattr(inbox_coordination.os, "fsync", fail_clean_sync)
        elif checkpoint_close_fault:
            track_close = inbox_coordination._track_close
            independent = record.parent.stat()

            def report_post_close_error(stack, fd, resource, errors):
                target = (
                    resource == "lock" if action == "post-clean-lock-close"
                    else resource == "directory" and os.path.samestat(os.fstat(fd), independent)
                )
                if target:
                    def record_error_after_close():
                        if record.read_bytes() == _record(8, gate=gate):
                            errors.append((resource, OSError("injected post-publication close report")))
                            result["post_clean_close"] = resource

                    # ExitStack runs this callback after the real close.
                    stack.callback(record_error_after_close)
                return track_close(stack, fd, resource, errors)

            patch.setattr(inbox_coordination, "_track_close", report_post_close_error)
        assert await hass.config_entries.async_unload(entry.entry_id)
    result["restart_warnings"] = [
        message for item in caplog.records
        if item.name == primary_writer.__name__ and (message := item.getMessage()).startswith("Primary restart")
    ]
    output.write_text(json.dumps(result))


async def _drain_startup_write(hass, entry, case, result, monkeypatch):
    gate = Path(case["gate"])
    record = Path(case["record"])
    entered, stopping = asyncio.Event(), asyncio.Event()
    release = threading.Event()
    writer = entry.runtime_data.primary.writer
    write = primary_metadata._write_row
    stop_writer = writer.async_shutdown

    def pause_write(*args):
        assert (gate / "gate.state").read_bytes() == HOLD
        assert record.read_bytes() == _record(8)
        hass.loop.call_soon_threadsafe(entered.set)
        assert release.wait(10)
        return write(*args)

    async def observe_stop():
        stopping.set()
        await stop_writer()

    # Setup schedules startup through the entry setup lock. Install the hooks
    # before the callback reaches the first admitted metadata write.
    monkeypatch.setattr(primary_metadata, "_write_row", pause_write)
    monkeypatch.setattr(writer, "async_shutdown", observe_stop)
    shutdown = None
    try:
        await asyncio.wait_for(entered.wait(), 5)
        assert (gate / "gate.generation").read_bytes() == _generation(8)
        if case["action"] == "metadata-unload":
            shutdown = asyncio.create_task(hass.config_entries.async_unload(entry.entry_id))
        else:
            shutdown = asyncio.create_task(hass.async_stop())
        await asyncio.wait_for(stopping.wait(), 5)
        done, _ = await asyncio.wait({shutdown}, timeout=0.25)
        assert not done
    finally:
        release.set()
        if shutdown is not None:
            result["shutdown_return"] = await asyncio.wait_for(shutdown, 10)
    with closing(sqlite3.connect(case["db"])) as conn:
        result["digest"], = conn.execute("SELECT sha256 FROM local_art WHERE name = 'art.png'").fetchone()
    result["state"] = (gate / "gate.state").read_text().split()[-1]
    result["certificate"] = record.read_text().split()[3]


@pytest.mark.parametrize("mode", ["unload", "ha-stop"])
def test_startup_metadata_write_drain_allows_cold_start(restart_storage, mode):
    storage = restart_storage
    thumbs = storage.gate.parent / "thumbs"
    thumbs.mkdir(mode=0o700)
    storage.options.update({"thumbs_dir": str(thumbs), CONF_AI_PROVIDER: AI_PROVIDER_NONE})

    first = _fresh_process(storage, mode, f"metadata-{mode}")
    second = _fresh_process(storage, "cold-start", "probe")

    assert first["admitted"] and second["pid"] != first["pid"]
    if mode == "unload":
        assert first["shutdown_return"] is True
    assert first["digest"] == hashlib.sha256((storage.library / "art.png").read_bytes()).hexdigest()
    assert (first["state"], first["certificate"], second["admitted"]) == ("ready", "clean", True), (
        "admitted startup metadata write must settle before a cold restart"
    )
    assert storage.generation.read_bytes() == _generation(8)
    assert storage.continuity.read_bytes() == _record(8, gate=storage.gate)


def test_orderly_process_drain_allows_a_fresh_writer(restart_storage):
    storage = restart_storage
    first = _fresh_process(storage, "first", "whole")
    assert first["admitted"]
    assert first["before_effect"] == first["before_unload"] == _record(8).decode("ascii")
    assert storage.continuity.read_bytes() == _record(8, gate=storage.gate)
    second = _fresh_process(storage, "second", "reset")
    assert second["pid"] != first["pid"]
    assert second["admitted"]
    assert second["before_effect"] == _record(9).decode("ascii")
    assert storage.continuity.read_bytes() == _record(9, gate=storage.gate)


def test_real_ha_stop_checkpoints_without_explicit_unload(restart_storage):
    storage = restart_storage
    first = _fresh_process(storage, "ha-stop", "ha-stop")
    assert first["before_unload"] == _record(8).decode("ascii")
    assert first["after_stop"] == _record(8, gate=storage.gate).decode("ascii")
    second = _fresh_process(storage, "after-ha-stop", "probe")
    assert second["pid"] != first["pid"]
    assert second["admitted"]


@pytest.mark.parametrize("action", ["failed-ready-sync", "abrupt-exit"])
def test_fresh_process_refuses_uncertified_ready_at_same_counter(restart_storage, action):
    storage = restart_storage
    first = _fresh_process(storage, "interrupted", action, exit_code=73 if action == "abrupt-exit" else 0)
    assert first["admitted"]
    assert storage.generation.read_bytes() == _generation(8)
    assert storage.state.read_bytes() == (HOLD if action == "failed-ready-sync" else READY)
    _publish(storage.state, READY)
    before = storage.db.read_bytes(), storage.generation.read_bytes(), storage.state.read_bytes()
    second = _fresh_process(storage, "restart", "probe")
    assert second["pid"] != first["pid"]
    assert not second["admitted"]
    assert (storage.db.read_bytes(), storage.generation.read_bytes(), storage.state.read_bytes()) == before
    assert storage.continuity.read_bytes() == _record(8)


@pytest.mark.parametrize(
    "fault", ["missing-config", "missing-record", "foreign", "older", "replaced-ready", "replaced-generation", "overlap"],
)
def test_fresh_process_refuses_missing_or_disagreeing_continuity(restart_storage, fault):
    storage = restart_storage
    if fault == "missing-config":
        storage.enrollment.pop("continuity_dir")
    elif fault == "missing-record":
        storage.continuity.unlink()
    elif fault == "foreign":
        _publish(storage.continuity, _record(7, gate=storage.gate, enrollment="b" * 32))
    elif fault == "older":
        _publish(storage.continuity, _record(6, gate=storage.gate))
    elif fault == "replaced-ready":
        _publish(storage.state, READY)
    elif fault == "replaced-generation":
        _publish(storage.generation, _generation(7))
    elif fault == "overlap":
        _publish(storage.gate / CONTINUITY_FILE, storage.continuity.read_bytes())
        storage.enrollment["continuity_dir"] = str(storage.gate)
        storage.enrollment["continuity_pin"] = _pin(storage.gate)
    assert not _fresh_process(storage, "bad-record", "probe")["admitted"]
    assert storage.state.read_bytes() == READY
    assert storage.generation.read_bytes() == _generation(7)


def test_active_record_sync_failure_prevents_first_effect(restart_storage):
    storage = restart_storage
    before = storage.db.read_bytes()
    assert _fresh_process(storage, "failed-arm", "failed-active-sync")["admitted"]
    assert storage.db.read_bytes() == before
    assert storage.generation.read_bytes() == _generation(7)
    assert storage.state.read_bytes() == HOLD
    assert storage.continuity.read_bytes() == _record(8)
    _publish(storage.state, READY)
    assert not _fresh_process(storage, "restart", "probe")["admitted"]


def test_failed_clean_checkpoint_retains_the_active_record(restart_storage):
    storage = restart_storage
    first = _fresh_process(storage, "failed-checkpoint", "failed-clean-sync")
    assert first["admitted"]
    assert storage.generation.read_bytes() == _generation(8)
    assert storage.state.read_bytes() == READY
    assert storage.continuity.read_bytes() == _record(8)
    assert not _fresh_process(storage, "restart", "probe")["admitted"]
    assert first["restart_warnings"] == [
        "Primary restart checkpoint not certified: injected failure after clean record replacement",
    ]


@pytest.mark.parametrize(("action", "resource"), [
    ("post-clean-lock-close", "lock"), ("post-clean-directory-close", "directory"),
])
def test_post_clean_close_error_does_not_block_fresh_admission(restart_storage, action, resource):
    storage = restart_storage
    first = _fresh_process(storage, "post-close", action)
    assert first["post_clean_close"] == resource
    assert storage.continuity.read_bytes() == _record(8, gate=storage.gate)
    assert _fresh_process(storage, "restart", "probe")["admitted"]
    closed = "checkpoint" if resource == "lock" else "directory"
    assert first["restart_warnings"] == [
        "Primary restart checkpoint is durable; descriptor cleanup reported an error: "
        f"Primary continuity {closed} descriptor cleanup failed",
    ]


def test_restored_config_without_enrollment_uses_legacy_startup(restart_storage):
    storage = restart_storage
    assert _fresh_process(storage, "interrupted-owner", "abrupt-exit", exit_code=73)["admitted"]
    assert storage.continuity.read_bytes() == _record(8)
    assert _fresh_process(storage, "legacy-restore", "legacy-restore")["admitted"]
    assert storage.continuity.read_bytes() == _record(8)
