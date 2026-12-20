"""Exercise coordination through registered actions with disposable files and SQLite."""

import asyncio
import errno
import os
import signal
import subprocess
import sys
import threading
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from homeassistant.components import persistent_notification
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import EVENT_HOMEASSISTANT_STOP
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.exceptions import HomeAssistantError
from PIL import Image

from custom_components.frame_curator import async_setup, curator, inbox_coordination, library_runtime
from custom_components.frame_curator.const import DOMAIN
from custom_components.frame_curator.frame_runtime import FrameRuntime
from custom_components.frame_curator.verified_artwork import get_verified_artwork
from tests.ha_helpers import MockConfigEntry
from tests.test_local_import import prepare

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="Linux flock coordination")

ACTIONS = ("process_inbox", "sync_library")
OPTION = "inbox_coordination_dir"
READY = b"frame-curator-coordination-v1 ready\n"
PRODUCER_HOLD = b"frame-curator-coordination-v1 producer-hold\n"
CONSUMER_HOLD = b"frame-curator-coordination-v1 consumer-hold\n"


def write_state(gate, data):
    state = gate / "gate.state"
    state.write_bytes(data)
    state.chmod(0o600)


def provision_gate(tmp_path):
    directory = tmp_path / "coordination"
    directory.mkdir(mode=0o700)
    (directory / "gate.lock").touch(mode=0o600)
    write_state(directory, READY)
    return directory


@pytest.fixture
def gate(tmp_path):
    return provision_gate(tmp_path)


async def setup_actions(hass, tmp_path, gate, monkeypatch, *, enabled=True, path=None):
    _, api, inbox, library = await prepare(hass, tmp_path)
    hass.http = MagicMock(async_register_static_paths=AsyncMock())
    await async_setup(hass, {})
    options = {"ai_provider": "none", "inbox_dir": str(inbox), "library_dir": str(library)}
    if enabled:
        options[OPTION] = str(gate) if path is None else path
    primary = MockConfigEntry(
        domain=DOMAIN, data={"kind": "library", "role": "primary", "internal_key": "fixture"},
        options=options,
    )
    primary.add_to_hass(hass)
    # Keep the real primary setup/teardown but do not start network discovery or replication.
    monkeypatch.setattr(library_runtime, "async_at_started", lambda *_: lambda: None)
    monkeypatch.setattr(library_runtime, "_build_client", lambda *_: object())
    monkeypatch.setattr(library_runtime, "_reload_detached_frames", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(hass.config_entries, "async_forward_entry_setups", AsyncMock())
    monkeypatch.setattr(hass.config_entries, "async_unload_platforms", AsyncMock(return_value=True))
    assert await library_runtime.async_setup_library(hass, primary)
    primary.mock_state(hass, ConfigEntryState.LOADED)
    api.set_local_db_path(primary.runtime_data.primary.db_path)
    frame = MockConfigEntry(domain=DOMAIN, data={"kind": "frame"})
    frame.add_to_hass(hass)
    frame.runtime_data = SimpleNamespace(client=api)
    return primary, api, inbox, library


async def call(hass, action, **data):
    return await hass.services.async_call(DOMAIN, action, data, blocking=True)


def image(path, color="white"):
    Image.new("RGB", (4, 3), color).save(path)
    return path.read_bytes()


def tags(path):
    return path.with_name(path.name + ".tags.json")


def rows(api):
    with api._get_db() as connection:
        return {
            row["file_path"]: (row["specified_tags"], row["ai_tags"])
            for row in connection.execute("SELECT * FROM local_art")
        }


@asynccontextmanager
async def external_lock(gate, *, hold=None, probe=False):
    child = await asyncio.to_thread(subprocess.Popen, [
        sys.executable, "-c",
        """
import fcntl
import os
from pathlib import Path
import sys

gate = Path(sys.argv[1])
with (gate / 'gate.lock').open('r+b') as lock:
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        print('busy', flush=True)
        sys.exit(0)
    if sys.argv[2]:
        temporary = gate / '.fixture-state'
        with temporary.open('xb') as file:
            os.fchmod(file.fileno(), 0o600)
            file.write(sys.argv[2].encode())
            file.flush()
            os.fsync(file.fileno())
        os.replace(temporary, gate / 'gate.state')
        fd = os.open(gate, os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    print('locked', flush=True)
    if sys.argv[3] == 'wait':
        sys.stdin.buffer.read(1)
        """,
        str(gate), hold.decode() if hold else "", "probe" if probe else "wait",
    ], stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    try:
        outcome = await asyncio.wait_for(asyncio.to_thread(child.stdout.readline), 5)
        yield child, outcome.strip()
    finally:
        child.stdin.close()
        try:
            await asyncio.to_thread(child.wait, 5)
        finally:
            child.stdout.close()


async def test_both_actions_refuse_cross_process_contention_and_restart_hold(hass, tmp_path, gate, monkeypatch):
    primary, api, inbox, library = await setup_actions(hass, tmp_path, gate, monkeypatch)
    pending = inbox / "partial.png"
    tags(pending).write_text('{"tags":["fixture"]}')
    image(inbox / "manual.png")
    image(library / "unregistered.png")
    await api.async_add_local_art(str(library / "stale.png"), "", "", 4, 3, 10)
    initial = rows(api)
    async with external_lock(gate, hold=PRODUCER_HOLD) as (producer, outcome):
        assert outcome == b"locked"
        for action in ACTIONS:
            with pytest.raises(HomeAssistantError, match="busy"):
                await asyncio.wait_for(call(hass, action, confirm_bulk_delete=True), 2)
            assert rows(api) == initial
            assert (inbox / "manual.png").exists()
        producer.kill()
        assert await asyncio.to_thread(producer.wait, 5) == -signal.SIGKILL
    assert await library_runtime.async_unload_library(hass, primary)
    assert await library_runtime.async_setup_library(hass, primary)
    for action in ACTIONS:
        with pytest.raises(HomeAssistantError, match="producer-hold"):
            await call(hass, action, confirm_bulk_delete=True)
        assert rows(api) == initial
    assert (gate / "gate.state").read_bytes() == PRODUCER_HOLD
    assert tags(pending).read_text() == '{"tags":["fixture"]}'


@pytest.mark.parametrize("action", ACTIONS)
async def test_committed_pairs_and_manual_images_release_ready(hass, tmp_path, gate, monkeypatch, action):
    _, api, inbox, library = await setup_actions(hass, tmp_path, gate, monkeypatch)
    source = inbox if action == "process_inbox" else library
    content = image(source / "tagged.png")
    tags(source / "tagged.png").write_text('{"tags":["typed-tag"]}')
    manual = image(source / "manual.png", "blue")
    analyzer = SimpleNamespace(
        analyze_image=AsyncMock(return_value={"tags": ["fixture-ai"], "description": "Fixture"})
    )
    monkeypatch.setattr(curator.ContentCurator, "_build_analyzer", lambda _: (analyzer, "fixture", None))
    real_add = api.async_add_local_art

    async def add(**kwargs):
        assert (gate / "gate.state").read_bytes() == CONSUMER_HOLD
        await real_add(**kwargs)

    monkeypatch.setattr(api, "async_add_local_art", add)
    await call(hass, action)
    assert (library / "tagged.png").read_bytes() == content
    assert (library / "manual.png").read_bytes() == manual
    assert rows(api) == {
        str(library / "tagged.png"): ("typed-tag", "fixture-ai"),
        str(library / "manual.png"): ("", "fixture-ai"),
    }
    assert not tags(library / "tagged.png").exists()
    assert (gate / "gate.state").read_bytes() == READY


async def test_disabled_import_does_not_touch_guard(hass, tmp_path, gate, monkeypatch):
    _, api, inbox, library = await setup_actions(hass, tmp_path, gate, monkeypatch, enabled=False)
    write_state(gate, PRODUCER_HOLD)
    image(inbox / "manual.png")
    await call(hass, "process_inbox")
    assert rows(api) == {str(library / "manual.png"): ("", "")}
    assert (gate / "gate.state").read_bytes() == PRODUCER_HOLD


async def test_queued_uncoordinated_action_rejects_retired_primary_before_opt_in(hass, tmp_path, gate, monkeypatch):
    primary, api, inbox, _ = await setup_actions(hass, tmp_path, gate, monkeypatch, enabled=False)
    monkeypatch.setattr(hass.config_entries, "async_schedule_reload", MagicMock())
    image(inbox / "manual.png")
    write_state(gate, PRODUCER_HOLD)
    arrived, platforms_unloaded = asyncio.Event(), asyncio.Event()
    dispatch = curator.ContentCurator._async_with_inbox_coordination

    async def queue(self, *args):
        arrived.set()
        return await dispatch(self, *args)

    async def unload_platforms(*args):
        platforms_unloaded.set()
        return True

    monkeypatch.setattr(curator.ContentCurator, "_async_with_inbox_coordination", queue)
    monkeypatch.setattr(hass.config_entries, "async_unload_platforms", unload_platforms)
    async with curator._curator_lock(hass):
        request = asyncio.create_task(call(hass, "process_inbox"))
        await asyncio.wait_for(arrived.wait(), 5)
        assert not request.done()
        hass.config_entries.async_update_entry(primary, options={**primary.options, OPTION: str(gate)})
        unload = asyncio.create_task(library_runtime.async_unload_library(hass, primary))
        await asyncio.wait_for(platforms_unloaded.wait(), 5)
        assert primary.runtime_data.retiring and not unload.done()
    with pytest.raises(HomeAssistantError, match="unavailable"):
        await request
    assert await unload
    assert await library_runtime.async_setup_library(hass, primary)
    with pytest.raises(HomeAssistantError, match="producer-hold"):
        await call(hass, "process_inbox")
    assert not rows(api)
    assert (inbox / "manual.png").exists()


async def test_verified_scope_shares_local_lock_but_does_not_supply_publisher_exclusion(hass, tmp_path, gate, monkeypatch):
    primary, api, inbox, _ = await setup_actions(hass, tmp_path, gate, monkeypatch)
    image(inbox / "manual.png")
    capability = get_verified_artwork(hass, primary.entry_id)
    assert capability is not None
    async with capability.async_guard() as artwork:
        assert (await artwork.async_read_exact("manual.png")).status == "unknown"
        with pytest.raises(HomeAssistantError, match="busy"):
            await call(hass, "process_inbox")
        async with external_lock(gate, probe=True) as (_, outcome):
            assert outcome == b"locked"
        assert (gate / "gate.state").read_bytes() == READY
        assert not rows(api)
    await call(hass, "process_inbox")
    assert rows(api)


@pytest.mark.parametrize(
    "invalid", ["missing-lock", "symlink", "relative", "inside-media", "missing-state", "bad-state", "open-lock", "lock-error"],
)
async def test_enabled_unavailable_gate_never_runs_either_action(hass, tmp_path, gate, monkeypatch, invalid):
    path = str(gate)
    if invalid == "missing-lock":
        (gate / "gate.lock").unlink()
    elif invalid == "missing-state":
        (gate / "gate.state").unlink()
    elif invalid == "bad-state":
        write_state(gate, b"frame-curator-coordination-v2 ready\n")
    elif invalid == "relative":
        path = "coordination"
    elif invalid == "inside-media":
        path = str(tmp_path / "inbox" / "coordination")
    elif invalid == "open-lock":
        (gate / "gate.lock").chmod(0o666)
    elif invalid == "lock-error":
        monkeypatch.setattr(inbox_coordination.fcntl, "flock", MagicMock(side_effect=OSError(errno.EOPNOTSUPP, "fixture")))
    else:
        alias = tmp_path / "alias"
        alias.symlink_to(gate, target_is_directory=True)
        path = str(alias)
    _, api, inbox, library = await setup_actions(hass, tmp_path, gate, monkeypatch, path=path)
    if invalid == "inside-media":
        nested = inbox / "coordination"
        nested.mkdir(mode=0o700)
        (nested / "gate.lock").touch(mode=0o600)
        write_state(nested, READY)
    image(inbox / "manual.png")
    image(library / "untracked.png")
    for action in ACTIONS:
        with pytest.raises(HomeAssistantError, match="unavailable"):
            await call(hass, action)
        assert not rows(api)
        assert (inbox / "manual.png").exists()


async def test_count_does_not_certify_retained_claims(hass, tmp_path, gate, monkeypatch):
    _, api, inbox, library = await setup_actions(hass, tmp_path, gate, monkeypatch)
    path = inbox / "art.png"
    content = image(path)
    tags(path).write_text('{"tags":["fixture"]}')
    discard = curator._discard_private_file

    def keep_claim(claim):
        if claim.parent.parent != inbox or claim.name != path.name:
            discard(claim)

    monkeypatch.setattr(curator, "_discard_private_file", keep_claim)
    with pytest.raises(HomeAssistantError, match="Reconcile") as caught:
        await call(hass, "process_inbox")
    assert caught.value.result == {"count": 1, "skipped": 0}
    assert rows(api) == {str(library / "art.png"): ("fixture", "")}
    [claim] = inbox.glob(".frame-curator-*/art.png")
    assert claim.read_bytes() == content
    assert (gate / "gate.state").read_bytes() == CONSUMER_HOLD
    with pytest.raises(HomeAssistantError, match="consumer-hold"):
        await call(hass, "sync_library")


@pytest.mark.parametrize("rollback_fails", [False, True], ids=["rolled-back", "uncertain"])
async def test_inbox_collision_requires_verified_rollback(hass, tmp_path, gate, monkeypatch, rollback_fails):
    _, api, inbox, library = await setup_actions(hass, tmp_path, gate, monkeypatch)
    source, manual = inbox / "art.png", library / "art.png"
    source_bytes = image(source)
    manual_bytes = image(manual, "blue")
    tags(source).write_text('{"tags":["inbox-tags"]}')
    lexists = os.path.lexists
    remove = curator._remove_import_file

    def transient_lookup(path):
        # Simulate the fast lookup missing an existing manual image. The
        # exclusive create still detects the file.
        return False if path == manual else lexists(path)

    def remove_output(hass, path, *args, **kwargs):
        if rollback_fails and path == tags(manual):
            raise OSError(errno.EIO, "fixture rollback failed")
        return remove(hass, path, *args, **kwargs)

    monkeypatch.setattr(os.path, "lexists", transient_lookup)
    monkeypatch.setattr(curator, "_remove_import_file", remove_output)
    renamed = library / "art_1.png"
    if rollback_fails:
        with pytest.raises(HomeAssistantError, match="Reconcile") as caught:
            await call(hass, "process_inbox")
        assert caught.value.result == {"count": 0, "skipped": 1}
        assert source.read_bytes() == source_bytes
        assert tags(source).is_file()
        assert not renamed.exists()
        assert rows(api) == {}
        assert (gate / "gate.state").read_bytes() == CONSUMER_HOLD
    else:
        await call(hass, "process_inbox")
        assert renamed.read_bytes() == source_bytes
        assert rows(api) == {str(renamed): ("inbox-tags", "")}
        assert not tags(manual).exists()
        assert (gate / "gate.state").read_bytes() == READY
    assert manual.read_bytes() == manual_bytes


@pytest.mark.parametrize("action", ACTIONS)
async def test_long_manual_name_without_possible_sidecar_releases_ready(hass, tmp_path, gate, monkeypatch, action):
    _, api, inbox, library = await setup_actions(hass, tmp_path, gate, monkeypatch)
    source = inbox if action == "process_inbox" else library
    limit = os.pathconf(source, "PC_NAME_MAX")
    path = source / ("x" * (limit - 4) + ".png")
    original = image(path)
    dest = library / path.name
    lookups = []
    lstat = Path.lstat

    def observe_lookup(candidate):
        if candidate == tags(dest):
            lookups.append(candidate)
        return lstat(candidate)

    monkeypatch.setattr(Path, "lstat", observe_lookup)
    await call(hass, action)
    assert len(lookups) >= 2  # Discovery and final absence verification.
    assert dest.read_bytes() == original
    assert rows(api) == {str(dest): ("", "")}
    assert (gate / "gate.state").read_bytes() == READY


def _wide_image_path(library):
    path = library / ("é" * 121 + ".png")
    assert os.pathconf(library, "PC_NAME_MAX") == 255
    assert len(tags(path).name) == 135
    assert len(os.fsencode(tags(path).name)) == 256
    return path


@pytest.mark.parametrize("lookup_error", [False, True], ids=["exists", "io-error"])
async def test_inbox_checks_sidecar_beyond_reported_byte_limit(hass, tmp_path, gate, monkeypatch, lookup_error):
    _, api, inbox, library = await setup_actions(hass, tmp_path, gate, monkeypatch)
    dest = _wide_image_path(library)
    source = inbox / dest.name
    original = image(source)
    existing = library / "unrelated.fixture"
    unrelated_tags = b'{"tags":["unrelated"]}'
    existing.write_bytes(unrelated_tags)
    lstat = Path.lstat

    def mount_lstat(path):
        if path != tags(dest):
            return lstat(path)
        if lookup_error:
            raise OSError(errno.EIO, "fixture sidecar lookup failed")
        # The local fixture stores the entry under a shorter name. The
        # simulated mount can address it at the 256-byte component.
        return lstat(existing)

    monkeypatch.setattr(Path, "lstat", mount_lstat)
    suffixed = dest.with_name(dest.stem + "_1.png")
    if lookup_error:
        with pytest.raises(HomeAssistantError, match="Reconcile"):
            await call(hass, "process_inbox")
        assert source.read_bytes() == original
        assert not suffixed.exists()
        assert rows(api) == {}
        assert (gate / "gate.state").read_bytes() == CONSUMER_HOLD
    else:
        await call(hass, "process_inbox")
        assert suffixed.read_bytes() == original
        assert rows(api) == {str(suffixed): ("", "")}
        assert (gate / "gate.state").read_bytes() == READY
    assert not dest.exists()
    assert existing.read_bytes() == unrelated_tags


@pytest.mark.parametrize("lookup_error", [False, True], ids=["exists", "io-error"])
@pytest.mark.parametrize("action", ACTIONS)
async def test_final_sidecar_check_probes_past_reported_byte_limit(hass, tmp_path, gate, monkeypatch, action, lookup_error):
    _, api, inbox, library = await setup_actions(hass, tmp_path, gate, monkeypatch)
    dest = _wide_image_path(library)
    source = inbox / dest.name if action == "process_inbox" else dest
    original = image(source)
    existing = library / "unrelated.fixture"
    unrelated_tags = b'{"tags":["unrelated"]}'
    lstat = Path.lstat
    insert = api.async_add_local_art

    async def insert_and_publish(**kwargs):
        await insert(**kwargs)
        existing.write_bytes(unrelated_tags)

    def mount_lstat(path):
        if path != tags(dest) or not existing.exists():
            return lstat(path)
        if lookup_error:
            raise OSError(errno.EIO, "fixture final sidecar lookup failed")
        return lstat(existing)

    monkeypatch.setattr(Path, "lstat", mount_lstat)
    monkeypatch.setattr(api, "async_add_local_art", insert_and_publish)
    with pytest.raises(HomeAssistantError, match="Reconcile") as caught:
        await call(hass, action)
    if lookup_error:
        assert caught.value.__cause__.errno == errno.EIO
    assert dest.read_bytes() == original
    assert existing.read_bytes() == unrelated_tags
    assert rows(api) == {str(dest): ("", "")}
    assert (gate / "gate.state").read_bytes() == CONSUMER_HOLD


@pytest.mark.parametrize("fault", [None, "image", "sidecar", "directory"])
async def test_inbox_syncs_destination_before_claiming_source(hass, tmp_path, gate, monkeypatch, fault):
    _, api, inbox, library = await setup_actions(hass, tmp_path, gate, monkeypatch)
    source, dest = inbox / "art.png", library / "art.png"
    original = image(source)
    original_tags = b'{"tags":["fixture"]}'
    tags(source).write_bytes(original_tags)
    checkpoints = {str(dest): "image", str(tags(dest)): "sidecar", str(library): "directory"}
    synced = []
    sync = os.fsync
    claim = curator._claim_import_file

    def observe_sync(fd):
        stage = checkpoints.get(os.readlink(f"/proc/self/fd/{fd}"))
        if stage is not None and stage not in synced:
            assert source.read_bytes() == original
            assert tags(source).read_bytes() == original_tags
            synced.append(stage)
            if stage == fault:
                raise OSError(errno.EIO, f"fixture failed {stage} sync")
        sync(fd)

    def observe_claim(hass, path, *args):
        if path == source:
            assert set(synced) == {"image", "sidecar", "directory"}
            assert synced[-1] == "directory"
        return claim(hass, path, *args)

    monkeypatch.setattr(os, "fsync", observe_sync)
    monkeypatch.setattr(curator, "_claim_import_file", observe_claim)
    if fault:
        with pytest.raises(HomeAssistantError, match="Reconcile"):
            await call(hass, "process_inbox")
        assert fault in synced
        assert source.read_bytes() == original
        assert tags(source).read_bytes() == original_tags
        assert not dest.exists()
        assert not tags(dest).exists()
        assert rows(api) == {}
        assert (gate / "gate.state").read_bytes() == CONSUMER_HOLD
    else:
        await call(hass, "process_inbox")
        assert not source.exists()
        assert dest.read_bytes() == original
        assert rows(api) == {str(dest): ("fixture", "")}
        assert (gate / "gate.state").read_bytes() == READY


@pytest.mark.parametrize("action", ACTIONS)
async def test_cancelled_action_retains_lock_until_file_worker_settles(hass, tmp_path, gate, monkeypatch, action):
    _, api, inbox, library = await setup_actions(hass, tmp_path, gate, monkeypatch)
    source = inbox if action == "process_inbox" else library
    path = source / "art.png"
    image(path)
    tags(path).write_text('{"tags":["fixture"]}')
    loop = asyncio.get_running_loop()
    active = asyncio.Event()
    release = threading.Event()
    if action == "process_inbox":
        worker_name = "_move_import_pair"
    else:
        worker_name = "_consume_tag_file"
    real_worker = getattr(curator, worker_name)

    def paused_worker(*args, **kwargs):
        loop.call_soon_threadsafe(active.set)
        assert release.wait(10), "test did not release the worker"
        return real_worker(*args, **kwargs)

    monkeypatch.setattr(curator, worker_name, paused_worker)
    request = asyncio.create_task(call(hass, action))
    try:
        await asyncio.wait_for(active.wait(), 5)
        for _ in range(2):
            request.cancel()
            async with external_lock(gate, probe=True) as (_, outcome):
                assert outcome == b"busy"
            assert not request.done()
    finally:
        release.set()
    with pytest.raises(asyncio.CancelledError):
        await request
    assert rows(api) == {str(library / "art.png"): ("fixture", "")}
    assert (gate / "gate.state").read_bytes() == READY


@pytest.mark.parametrize("action", ACTIONS)
async def test_acknowledged_registration_without_exact_row_preserves_tags(hass, tmp_path, gate, monkeypatch, action):
    _, api, inbox, library = await setup_actions(hass, tmp_path, gate, monkeypatch)
    source = inbox if action == "process_inbox" else library
    path = source / "art.png"
    content = image(path)
    original_tags = '{"tags":["fixture"]}'
    tags(path).write_text(original_tags)
    monkeypatch.setattr(api, "async_add_local_art", AsyncMock(return_value=None))
    with pytest.raises(HomeAssistantError, match="Reconcile"):
        await call(hass, action)
    assert rows(api) == {}
    assert (library / path.name).read_bytes() == content
    assert tags(library / path.name).read_text() == original_tags
    assert (gate / "gate.state").read_bytes() == CONSUMER_HOLD


async def test_sync_confirms_stale_removal_and_registered_sidecar_cleanup(hass, tmp_path, gate, monkeypatch):
    _, api, _, library = await setup_actions(hass, tmp_path, gate, monkeypatch)
    path = library / "art.png"
    image(path)
    tags(path).write_text('{"tags":["fixture"]}')
    await api.async_add_local_art(str(path), "", "", 4, 3, path.stat().st_size, specified_tags="fixture,extra")
    await api.async_add_local_art(str(library / "stale.png"), "", "", 4, 3, 0)
    await call(hass, "sync_library", confirm_bulk_delete=True)
    assert not tags(path).exists()
    assert rows(api) == {str(path): ("fixture,extra", "")}
    assert (gate / "gate.state").read_bytes() == READY


@pytest.mark.parametrize("fault", ["before-rename", "after-rename", "invalidate"])
async def test_ready_failure_keeps_completed_result_and_fences(hass, tmp_path, gate, monkeypatch, fault):
    _, api, inbox, library = await setup_actions(hass, tmp_path, gate, monkeypatch)
    image(inbox / "art.png")
    write = inbox_coordination._write_state
    failed = False
    io_error = OSError(errno.EIO, "synthetic ready failure")

    def fail_ready(directory, state):
        nonlocal failed
        if state == "ready":
            if fault != "before-rename":
                write(directory, state)
            failed = True
            raise io_error
        if failed and fault == "invalidate":
            raise OSError(errno.EIO, "synthetic hold restoration failure")
        write(directory, state)

    monkeypatch.setattr(inbox_coordination, "_write_state", fail_ready)
    with pytest.raises(HomeAssistantError, match="finalize") as caught:
        await call(hass, "process_inbox")
    assert caught.value.result == {"count": 1, "skipped": 0}
    assert caught.value.__cause__ is io_error
    assert rows(api) == {str(library / "art.png"): ("", "")}
    if fault == "invalidate":
        assert not (gate / "gate.state").exists()
    else:
        assert (gate / "gate.state").read_bytes() == CONSUMER_HOLD
    with pytest.raises(HomeAssistantError, match="No work ran"):
        await call(hass, "sync_library")


async def test_shutdown_drains_direct_work_cancellation_during_sqlite_write(hass, tmp_path, gate, monkeypatch):
    primary, api, _, library = await setup_actions(hass, tmp_path, gate, monkeypatch)
    frame, = (entry for entry in hass.config_entries.async_entries(DOMAIN) if entry is not primary)
    runtime = FrameRuntime(hass, frame, api, primary.runtime_data, str(tmp_path / "tv.db"))
    await runtime.async_load()
    path = library / "art.png"
    image(path)
    loop = asyncio.get_running_loop()
    active = asyncio.Event()
    release = threading.Event()
    get_db = api._get_db

    @contextmanager
    def pause_before_commit(*, write=False, frame_only=False):
        with get_db(write=write, frame_only=frame_only) as conn:
            yield conn
            if write and not frame_only and conn.in_transaction and conn.execute(
                "SELECT 1 FROM shared_local.local_art WHERE file_path=?", (str(path),),
            ).fetchone():
                loop.call_soon_threadsafe(active.set)
                assert release.wait(10), "test did not release the SQLite transaction"

    monkeypatch.setattr(api, "_get_db", pause_before_commit)
    request = asyncio.create_task(call(hass, "sync_library"))
    try:
        await asyncio.wait_for(active.wait(), 5)
        assert rows(api) == {}  # This separate connection cannot see the uncommitted row.
        [worker] = [task for task in asyncio.all_tasks() if task.get_name() == "Frame Curator coordinated work"]
        [writer] = [task for task in asyncio.all_tasks() if task.get_name() == f"frame write {frame.entry_id}"]
        hass.bus.async_fire(EVENT_HOMEASSISTANT_STOP)
        for _ in range(2):
            worker.cancel()
            writer.cancel()
            async with external_lock(gate, probe=True) as (_, outcome):
                assert outcome == b"busy"
            assert not request.done()
            assert not writer.done()
        with pytest.raises(HomeAssistantError, match="No work ran"):
            await call(hass, "process_inbox")
    finally:
        release.set()
    with pytest.raises(asyncio.CancelledError):
        await request
    await hass.async_block_till_done()
    assert rows(api) == {str(path): ("", "")}
    assert (gate / "gate.state").read_bytes() == CONSUMER_HOLD


@pytest.mark.parametrize("cancelled", [False, True])
async def test_unfenced_ready_failure_refuses_work_even_after_entry_reload(hass, tmp_path, gate, monkeypatch, cancelled):
    primary, api, inbox, library = await setup_actions(hass, tmp_path, gate, monkeypatch)
    image(inbox / "art.png")
    write = inbox_coordination._write_state
    had_ready_failure = False
    loop = asyncio.get_running_loop()
    active = asyncio.Event()
    release = threading.Event()
    notify = MagicMock()
    monkeypatch.setattr(persistent_notification, "async_create", notify)

    def fail_ready(directory, state):
        nonlocal had_ready_failure
        if had_ready_failure:
            raise OSError(errno.EIO, "synthetic hold write failure")
        write(directory, state)
        if state == "ready":
            loop.call_soon_threadsafe(active.set)
            if cancelled:
                assert release.wait(10), "test did not release finalization"
            had_ready_failure = True
            raise OSError(errno.EIO, "synthetic ready sync failure")

    with monkeypatch.context() as faults:
        faults.setattr(inbox_coordination, "_write_state", fail_ready)
        faults.setattr(inbox_coordination, "_fence", lambda _: False)
        if cancelled:
            request = asyncio.create_task(call(hass, "process_inbox"))
            try:
                await asyncio.wait_for(active.wait(), 5)
                for _ in range(2):
                    request.cancel()
                    async with external_lock(gate, probe=True) as (_, outcome):
                        assert outcome == b"busy"
            finally:
                release.set()
            with pytest.raises(asyncio.CancelledError):
                await request
        else:
            with pytest.raises(HomeAssistantError, match="Stop all participants"):
                await call(hass, "process_inbox")

    notify.assert_called_once()
    assert "Stop all participants" in notify.call_args.args[1]
    assert "count: 1" in notify.call_args.args[1]

    assert (gate / "gate.state").read_bytes() == READY
    assert await library_runtime.async_unload_library(hass, primary)
    assert await library_runtime.async_setup_library(hass, primary)
    image(library / "unregistered.png")
    with pytest.raises(HomeAssistantError, match="No work ran"):
        await call(hass, "sync_library")
    assert rows(api) == {str(library / "art.png"): ("", "")}


async def test_primary_folders_config_persists_opt_in_and_removes_only_on_blank(hass, tmp_path, gate, monkeypatch):
    primary, _, inbox, library = await setup_actions(hass, tmp_path, gate, monkeypatch, enabled=False)
    # Exercise the options flow without asking HA to reload the synthetic entry.
    monkeypatch.setattr(hass.config_entries, "async_schedule_reload", MagicMock())
    for value in (str(gate), ""):
        result = await hass.config_entries.options.async_init(primary.entry_id)
        result = await hass.config_entries.options.async_configure(result["flow_id"], {"next_step_id": "folders"})
        assert result["type"] == FlowResultType.FORM
        assert OPTION in {marker.schema for marker in result["data_schema"].schema}
        result = await hass.config_entries.options.async_configure(
            result["flow_id"], {"inbox_dir": str(inbox), "library_dir": str(library), OPTION: value}
        )
        assert result["type"] == FlowResultType.CREATE_ENTRY
        assert primary.options.get(OPTION) == (value or None)
    assert (gate / "gate.state").read_bytes() == READY
