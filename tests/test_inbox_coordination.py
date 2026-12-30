"""Exercise coordination through registered actions with disposable files and SQLite."""

import asyncio
import errno
import os
import re
import signal
import subprocess
import sys
import threading
from contextlib import asynccontextmanager, contextmanager
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from homeassistant.components import persistent_notification
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import EVENT_HOMEASSISTANT_STOP
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import issue_registry as ir
from PIL import Image

import custom_components.frame_curator as integration
from custom_components.frame_curator import async_setup, curator, inbox_coordination, library_runtime
from custom_components.frame_curator.api import LocalArtConflictError
from custom_components.frame_curator.const import DOMAIN
from custom_components.frame_curator.frame_runtime import FrameRuntime
from custom_components.frame_curator.library_guard import curator_lock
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
    # Without a target the actions use the library's own client, not the TV's. Hand the
    # tests that one, so that what they patch on it is what runs.
    library_client = integration._library_database_client(hass, primary.runtime_data.primary.db_path)
    monkeypatch.setattr(integration, "_library_database_client", lambda *_: library_client)
    return primary, library_client, inbox, library


async def call(hass, action, **data):
    return await hass.services.async_call(DOMAIN, action, data, blocking=True)


@pytest.mark.parametrize("action", ["process_inbox", "sync_library", "tag_untagged"])
async def test_targeted_library_action_reports_once_for_two_frames(hass, tmp_path, monkeypatch, action):
    from homeassistant.helpers import entity_registry as er

    await setup_actions(hass, tmp_path, None, monkeypatch, enabled=False)
    first = next(entry for entry in hass.config_entries.async_entries(DOMAIN) if entry.data["kind"] == "frame")
    second = MockConfigEntry(domain=DOMAIN, data={"kind": "frame"})
    second.add_to_hass(hass)
    second.runtime_data = SimpleNamespace(client=first.runtime_data.client)
    registry = er.async_get(hass)
    targets = [
        registry.async_get_or_create("media_player", DOMAIN, entry.entry_id, config_entry=entry).entity_id
        for entry in (first, second)
    ]
    notifications = []
    monkeypatch.setattr(persistent_notification, "async_create", lambda hass, message, **kw: notifications.append(message))

    await call(hass, action, entity_id=targets)

    assert len(notifications) == 1


@pytest.mark.parametrize("action", ["process_inbox", "sync_library", "tag_untagged"])
async def test_library_action_skips_and_reports_separated_ai_failures(hass, tmp_path, monkeypatch, action):
    _, api, inbox, library = await setup_actions(hass, tmp_path, None, monkeypatch, enabled=False)
    folder = inbox if action == "process_inbox" else library
    names = ["a-failed.png", "b-good.png", "c-failed.png", "d-good.png", "e-failed.png", "f-good.png"]
    for name, color in zip(names, ["white", "red", "green", "blue", "yellow", "purple"], strict=True):
        path = folder / name
        image(path, color)
        if action == "tag_untagged":
            await api.async_add_local_art(str(path), "", "", 4, 3, path.stat().st_size)
    failed = {"error": "AI provider request failed (HTTP 400)", "category": "configuration", "batch_fatal": False}
    good = {"tags": ["art"], "description": "Artwork"}
    responses = AsyncMock(side_effect=[failed, good, failed, good, failed, good])
    analyzer = SimpleNamespace(analyze_image=responses)
    monkeypatch.setattr(curator.ContentCurator, "_build_analyzer", lambda _: (analyzer, "key", None))
    notifications = []
    monkeypatch.setattr(persistent_notification, "async_create", lambda hass, message, **kw: notifications.append(message))

    response = await hass.services.async_call(DOMAIN, action, {}, blocking=True, return_response=True)
    assert response == {"last_error": None}
    assert len(notifications) == 1
    for name in names[::2]:
        assert name in notifications[0]
    for name in names[1::2]:
        assert name not in notifications[0]
    untagged = set(await api.async_get_untagged_local_art_paths())
    registered = set(await api.async_get_local_art_paths())
    assert {str(library / name) for name in names[1::2]} <= registered - untagged


@pytest.mark.parametrize("action", ["process_inbox", "sync_library", "tag_untagged"])
@pytest.mark.parametrize(("status", "category", "expected"), [
    (400, "configuration", "Stopped after 3 consecutive provider failures (configuration): AI provider request failed (HTTP 400)"),
    (429, "rate_limited", "Stopped: the AI provider refused the request (HTTP 429). Try again after the rate limit resets."),
])
async def test_library_action_reports_ai_stop_reason(hass, tmp_path, monkeypatch, action, status, category, expected):
    _, api, inbox, library = await setup_actions(hass, tmp_path, None, monkeypatch, enabled=False)
    folder = inbox if action == "process_inbox" else library
    for number in range(4):
        path = folder / f"{number}.png"
        image(path)
        if action == "tag_untagged":
            await api.async_add_local_art(str(path), "", "", 4, 3, path.stat().st_size)
    analyzer = SimpleNamespace(analyze_image=AsyncMock(return_value={
        "error": f"AI provider request failed (HTTP {status})",
        "status": status, "category": category, "batch_fatal": status == 429,
    }))
    monkeypatch.setattr(curator.ContentCurator, "_build_analyzer", lambda _: (analyzer, "key", None))
    notifications = []
    monkeypatch.setattr(persistent_notification, "async_create", lambda hass, message, **kw: notifications.append(message))

    response = await hass.services.async_call(DOMAIN, action, {}, blocking=True, return_response=True)

    assert response == {"last_error": expected}
    assert len(notifications) == 1 and expected in notifications[0]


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


async def test_standalone_gate_streams_large_mount_table(gate, tmp_path, monkeypatch):
    fd = os.open(gate, os.O_RDONLY)
    try:
        mount_id = inbox_coordination._mount_id(fd)
    finally:
        os.close(fd)
    fake_mountinfo = tmp_path / "mountinfo"
    with fake_mountinfo.open("w") as file:
        for index in range(15000):
            file.write(f"{1000000 + index} 1 0:1 / /synthetic/{'p' * 80} ro - tmpfs none ro\n")
        file.write(f"{mount_id} 1 0:2 / /storage rw - ext4 offline rw\n")
    assert fake_mountinfo.stat().st_size > 1024 * 1024
    builtin_open = open

    def open_mountinfo(path, *args, **kwargs):
        return builtin_open(fake_mountinfo if path == "/proc/self/mountinfo" else path, *args, **kwargs)

    monkeypatch.setattr("builtins.open", open_mountinfo)
    with inbox_coordination._lease(str(gate), (tmp_path / "library", tmp_path / "inbox"), [None]) as directory:
        assert (gate / "gate.state").read_bytes() == READY
        inbox_coordination.ConsumerEffects(directory).begin()
        assert (gate / "gate.state").read_bytes() == CONSUMER_HOLD
        async with external_lock(gate, probe=True) as (_, status):
            assert status == b"busy"
    async with external_lock(gate, probe=True) as (_, status):
        assert status == b"locked"


async def test_normal_library_setup_is_independent_of_busy_gate(hass, tmp_path, gate, monkeypatch):
    cache = tmp_path / "cache-busy"
    cache.mkdir()
    part = cache / "stale.jpg.123.part"
    part.write_bytes(b"unfinished")
    monkeypatch.setattr(library_runtime, "CACHE_DIR", cache)
    async with external_lock(gate) as (_, status):
        assert status == b"locked"
        entry, _, _, _ = await setup_actions(hass, tmp_path, gate, monkeypatch)
    assert library_runtime.roles.library_runtime(hass) is entry.runtime_data
    assert Path(entry.runtime_data.replica_path).is_file()
    assert not (gate / "gate.generation").exists()
    assert not part.exists()


async def test_cancelled_lock_handoff_wakes_next_writer(hass):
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
    await asyncio.wait_for(second, 5)
    assert entered == ["next"]
    assert await guard.try_acquire()
    guard.release()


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


@pytest.mark.parametrize("left", ["empty", "note"])
@pytest.mark.parametrize("action", ACTIONS)
async def test_empty_claim_folders_are_removed_and_the_action_runs(hass, tmp_path, gate, monkeypatch, action, left):
    _, api, inbox, library = await setup_actions(hass, tmp_path, gate, monkeypatch)
    claims = [inbox / ".frame-curator-inbox-claim", library / ".frame-curator-library-claim"]
    for claim in claims:
        claim.mkdir()
    image(inbox / "pending.png")
    ready = (gate / "gate.state").stat()

    def issue():
        return ir.async_get(hass).async_get_issue(DOMAIN, "import_hold")

    if left == "empty":
        image(library / "extra.png", "blue")
        await call(hass, action)
        assert not any(claim.exists() for claim in claims)
        assert (gate / "gate.state").read_bytes() == READY
        assert (str(library / "pending.png") in rows(api)) is (action == "process_inbox")
        assert issue() is None
        return
    (claims[0] / "note.txt").write_text("note")
    with pytest.raises(HomeAssistantError, match="No work ran") as refused:
        await call(hass, action)

    assert claims[0].name in str(refused.value) and not claims[1].exists()
    details = issue().translation_placeholders["details"]
    assert all(text in details for text in (str(claims[0]), "needs a look by hand", "Files in it: note.txt"))
    assert "delete empty claim folders when no import is running" in str(refused.value)
    assert (gate / "gate.state").read_bytes() == READY
    assert os.path.samestat(ready, (gate / "gate.state").stat())
    assert not rows(api)


@pytest.mark.parametrize("action", ACTIONS)
@pytest.mark.parametrize("stop_after", [0, 1])
async def test_coordinated_scan_stops_between_images(hass, tmp_path, gate, monkeypatch, action, stop_after):
    primary, api, inbox, library = await setup_actions(hass, tmp_path, gate, monkeypatch)
    source = inbox if action == "process_inbox" else library
    image(source / "first.png")
    image(source / "second.png", "blue")
    content = curator.ContentCurator(hass, primary, api)
    stopping = False
    monkeypatch.setattr(type(hass), "is_stopping", property(lambda self: stopping))
    add = api.async_add_local_art
    build = content._build_analyzer

    def build_then_stop():
        nonlocal stopping
        stopping = stop_after == 0
        return build()

    async def add_then_stop(**kwargs):
        nonlocal stopping
        await add(**kwargs)
        stopping = True

    monkeypatch.setattr(content, "_build_analyzer", build_then_stop)
    monkeypatch.setattr(api, "async_add_local_art", add_then_stop)
    summary = await getattr(content, f"async_{action}")()

    assert summary["count" if action == "process_inbox" else "added"] == stop_after
    assert summary["skipped"] == 0
    assert "Home Assistant is shutting down" in summary["warning"]
    assert ("1 image left" if stop_after else "2 images left") in summary["warning"]
    assert len(rows(api)) == stop_after
    assert (gate / "gate.state").read_bytes() == READY


@pytest.mark.parametrize("action", ACTIONS)
async def test_stop_summary_reaches_registered_action_notification(hass, tmp_path, gate, monkeypatch, action):
    _, api, inbox, library = await setup_actions(hass, tmp_path, gate, monkeypatch)
    folder = inbox if action == "process_inbox" else library
    image(folder / "first.png")
    image(folder / "next.png", "blue")
    stopping = False
    monkeypatch.setattr(type(hass), "is_stopping", property(lambda self: stopping))
    add = api.async_add_local_art

    async def add_then_stop(**kwargs):
        nonlocal stopping
        await add(**kwargs)
        stopping = True

    monkeypatch.setattr(api, "async_add_local_art", add_then_stop)
    notify = MagicMock()
    monkeypatch.setattr(persistent_notification, "async_create", notify)
    await call(hass, action)

    assert len(rows(api)) == 1
    assert (gate / "gate.state").read_bytes() == READY
    notify.assert_called_once()
    message = notify.call_args.args[1]
    assert "Home Assistant is shutting down" in message and "1 image left" in message


@pytest.mark.parametrize("action", ACTIONS)
@pytest.mark.parametrize(
    "fault", ["after-claim", "rename-reported-failure", "rename-no-effect", "source-replaced", "claim-present"],
)
async def test_v1_claim_holds_when_a_move_may_have_happened(
    hass, tmp_path, gate, monkeypatch, action, fault,
):
    primary, api, inbox, library = await setup_actions(hass, tmp_path, gate, monkeypatch)
    target = library / "original.png"
    data = image(target)
    await api.async_add_local_art(str(target), "", "", 4, 3, len(data), specified_tags="winter")
    source = inbox / "same.png" if action == "process_inbox" else tags(target)
    source.write_bytes(data if action == "process_inbox" else b'{"tags":["winter"]}')
    rename, sync, unlink = Path.rename, curator._sync_import_directory, Path.unlink

    def rename_with_fault(path, destination):
        if path != source or fault == "after-claim":
            return rename(path, destination)
        if fault == "rename-reported-failure":
            rename(path, destination)
        elif fault == "source-replaced":
            replacement = tmp_path / "replacement"
            replacement.write_bytes(path.read_bytes()[:-1] + b" ")
            replacement.replace(path)
        elif fault == "claim-present":
            destination.write_bytes(b"unexpected claim")
        raise OSError(errno.EIO, "fixture rename reported failure")

    def fail_claim_sync(path):
        if path.parent == inbox and path.name.startswith(".frame-curator-"):
            raise OSError(errno.EIO, "fixture claim sync failed")
        sync(path)

    def fail_claim_unlink(path, *args, **kwargs):
        if path.name == source.name and path.parent.name.startswith(".frame-curator-"):
            raise OSError(errno.EIO, "fixture claim unlink failed")
        return unlink(path, *args, **kwargs)

    monkeypatch.setattr(Path, "rename", rename_with_fault)
    if fault == "after-claim":
        monkeypatch.setattr(curator, "_sync_import_directory", fail_claim_sync)
        if action == "sync_library":
            monkeypatch.setattr(Path, "unlink", fail_claim_unlink)
    run = getattr(curator.ContentCurator(hass, primary, api), f"async_{action}")
    if fault == "rename-no-effect":
        await run()
        assert (gate / "gate.state").read_bytes() == READY
        assert source.exists()
    else:
        with pytest.raises(inbox_coordination.ReconciliationRequired):
            await run()
        assert (gate / "gate.state").read_bytes() == CONSUMER_HOLD
        if fault == "rename-reported-failure":
            assert not source.exists()
            [claim] = source.parent.glob(f".frame-curator-*/{source.name}")
            assert claim.is_file()
    assert rows(api) == {str(target): ("winter", "")}


async def test_v1_prunes_only_old_consumer_temporaries_while_locked(hass, tmp_path, gate, monkeypatch):
    _, _, inbox, _ = await setup_actions(hass, tmp_path, gate, monkeypatch)
    image(inbox / "art.png")
    old, recent, producer = [gate / name for name in (
        ".state-consumer-" + "a" * 32, ".state-consumer-" + "b" * 32, ".state-" + "c" * 32,
    )]
    alias = gate / (".state-consumer-" + "d" * 32)
    for path in (old, recent, producer):
        path.touch(mode=0o600)
    for path in (old, producer):
        timestamp = path.stat().st_mtime - 3700
        os.utime(path, (timestamp, timestamp))
    alias.symlink_to(producer)
    os.utime(alias, (timestamp, timestamp), follow_symlinks=False)
    unlink, replace = os.unlink, os.replace
    state_temporaries = []

    def check_unlink(name, **kwargs):
        if name == old.name:
            with (gate / "gate.lock").open("r+b") as other:
                with pytest.raises(BlockingIOError):
                    inbox_coordination.fcntl.flock(other, inbox_coordination.fcntl.LOCK_EX | inbox_coordination.fcntl.LOCK_NB)
        return unlink(name, **kwargs)

    def record_replace(source, dest, **kwargs):
        if dest == "gate.state":
            state_temporaries.append(source)
        return replace(source, dest, **kwargs)

    monkeypatch.setattr(os, "unlink", check_unlink)
    monkeypatch.setattr(os, "replace", record_replace)
    await call(hass, "process_inbox")
    assert not old.exists()
    assert recent.exists() and producer.exists() and alias.is_symlink()
    assert len(state_temporaries) == 2
    assert all(re.fullmatch(r"\.state-consumer-[0-9a-f]{32}", name) for name in state_temporaries)
    assert (gate / "gate.state").read_bytes() == READY


async def test_duplicate_sidecar_appearing_before_claim_leaves_ready(hass, tmp_path, gate, monkeypatch):
    primary, api, inbox, library = await setup_actions(hass, tmp_path, gate, monkeypatch)
    source, target = inbox / "same.png", library / "original.png"
    data = image(source)
    target.write_bytes(data)
    await api.async_add_local_art(str(target), "", "", 4, 3, len(data))
    find = curator._find_inbox_duplicate

    def find_with_new_sidecar(*args):
        match = find(*args)
        assert match is not None
        tags(source).write_text('{"tags":["new"]}')
        return match

    monkeypatch.setattr(curator, "_find_inbox_duplicate", find_with_new_sidecar)
    summary = await curator.ContentCurator(hass, primary, api).async_process_inbox()
    assert summary == {"count": 0, "skipped": 1}
    assert source.read_bytes() == target.read_bytes() == data
    assert tags(source).exists()
    assert rows(api) == {str(target): ("", "")}
    assert (gate / "gate.state").read_bytes() == READY


async def test_first_destination_create_failure_leaves_ready(hass, tmp_path, gate, monkeypatch):
    primary, api, inbox, library = await setup_actions(hass, tmp_path, gate, monkeypatch)
    source = inbox / "art.png"
    original = image(source)
    open_file = Path.open

    def deny_first_output(path, mode="r", *args, **kwargs):
        if path.parent == library and mode == "xb":
            raise OSError(errno.ENOSPC, "fixture destination create failed")
        return open_file(path, mode, *args, **kwargs)

    monkeypatch.setattr(Path, "open", deny_first_output)
    summary = await curator.ContentCurator(hass, primary, api).async_process_inbox()
    assert summary == {"count": 0, "skipped": 1}
    assert source.read_bytes() == original
    assert not list(library.iterdir()) and not rows(api)
    assert (gate / "gate.state").read_bytes() == READY


@pytest.mark.parametrize("action", ACTIONS)
async def test_full_disk_before_the_first_hold_leaves_ready(hass, tmp_path, gate, monkeypatch, action):
    """Nothing was changed yet, so a gate that still says ready must stay for the next action."""
    _, api, inbox, library = await setup_actions(hass, tmp_path, gate, monkeypatch)
    source = (inbox if action == "process_inbox" else library) / "art.png"
    original = image(source)

    def full_disk(*_args, **_kwargs):
        raise OSError(errno.ENOSPC, "No space left on device")

    with monkeypatch.context() as patch:
        patch.setattr(inbox_coordination, "_replace_gate_file", full_disk)
        with pytest.raises(HomeAssistantError, match="No work ran"):
            await call(hass, action)
    assert (gate / "gate.state").exists() and (gate / "gate.state").read_bytes() == READY
    assert source.read_bytes() == original and not rows(api)
    await call(hass, action)
    assert set(rows(api)) == {str(library / "art.png")}
    assert (gate / "gate.state").read_bytes() == READY


@pytest.mark.parametrize("fault", ["unreadable-state", "ready-not-synced"])
async def test_failed_first_hold_still_fences_an_uncertain_state(hass, tmp_path, gate, monkeypatch, fault):
    _, api, inbox, _ = await setup_actions(hass, tmp_path, gate, monkeypatch)
    original = image(inbox / "art.png")
    sync, failed = os.fsync, []

    def fail_write(*_args, **_kwargs):
        failed.append(True)
        if fault == "unreadable-state":
            write_state(gate, b"cut off")
        raise OSError(errno.EIO, "Input/output error")

    def fail_directory_sync(fd):
        if fault == "ready-not-synced" and len(failed) == 1 and os.path.samestat(os.fstat(fd), gate.stat()):
            raise OSError(errno.EIO, "Input/output error")
        sync(fd)

    with monkeypatch.context() as patch:
        patch.setattr(inbox_coordination, "_replace_gate_file", fail_write)
        patch.setattr(os, "fsync", fail_directory_sync)
        with pytest.raises(HomeAssistantError, match="finalize"):
            await call(hass, "process_inbox")
    assert not (gate / "gate.state").exists()
    assert (inbox / "art.png").read_bytes() == original and not rows(api)


@pytest.mark.parametrize("phase", ["before-write", "after-commit"])
async def test_sync_registration_error_fences_only_possible_db_effects(hass, tmp_path, gate, monkeypatch, phase):
    primary, api, _, library = await setup_actions(hass, tmp_path, gate, monkeypatch)
    source = library / "art.png"
    content = image(source)
    add = api.async_add_local_art

    async def fail_registration(**kwargs):
        if phase == "after-commit":
            await add(**kwargs)
        raise OSError(errno.EIO, "fixture registration failed")

    monkeypatch.setattr(api, "async_add_local_art", fail_registration)
    sync = curator.ContentCurator(hass, primary, api).async_sync_library
    if phase == "before-write":
        assert (await sync())["skipped"] == 1
        assert rows(api) == {}
        assert (gate / "gate.state").read_bytes() == READY
    else:
        with pytest.raises(HomeAssistantError, match="Reconcile"):
            await sync()
        assert rows(api) == {str(source): ("", "")}
        assert (gate / "gate.state").read_bytes() == CONSUMER_HOLD
    assert source.read_bytes() == content


async def test_inbox_keeps_a_cut_off_photo_and_imports_the_others(hass, tmp_path, gate, monkeypatch, caplog):
    _, api, inbox, library = await setup_actions(hass, tmp_path, gate, monkeypatch)
    whole = BytesIO()
    Image.effect_noise((900, 600), 60).convert("RGB").save(whole, "JPEG")
    cut_off = inbox / "b-cut.jpg"
    cut_off.write_bytes(whole.getvalue()[:-4096])
    for name in ("a.png", "c.png"):
        image(inbox / name, "red" if name == "a.png" else "blue")

    await call(hass, "process_inbox")

    assert set(rows(api)) == {str(library / "a.png"), str(library / "c.png")}
    assert [path.name for path in inbox.iterdir()] == ["b-cut.jpg"]
    assert cut_off.read_bytes() == whole.getvalue()[:-4096]
    assert "b-cut.jpg" in caplog.text
    assert (gate / "gate.state").read_bytes() == READY


@pytest.mark.parametrize("moment", ["before-folder-check", "during-last-folder-check", "between-removals"])
async def test_sync_keeps_an_entry_whose_file_is_back(hass, tmp_path, gate, monkeypatch, moment):
    primary, api, _, library = await setup_actions(hass, tmp_path, gate, monkeypatch)
    content = image(library / "here.png")
    for name in ("here.png", "first.png", "second.png"):
        await api.async_add_local_art(str(library / name), "", "", 4, 3, len(content), specified_tags="family")
    sync = curator.ContentCurator(hass, primary, api)
    readable, is_stale, remove = sync._library_readable, sync._is_stale, api.async_remove_local_art_by_path
    returned = library / "second.png"
    folder_looks, file_looks = [], []

    def note_file(path):
        file_looks.append(path)
        return is_stale(path)

    def return_during_folder_look():
        nonlocal returned
        folder_looks.append(True)
        reason = readable()
        # The first look guards the sync, the second follows the scan, the third precedes a removal.
        if len(folder_looks) == (2 if moment == "before-folder-check" else 3):
            if moment == "during-last-folder-check":
                returned = Path(file_looks[-1])
            returned.write_bytes(content)
        return reason

    async def return_after_first_removal(path, *args):
        nonlocal returned
        removed = await remove(path, *args)
        if not returned.exists():
            returned = next(library / name for name in ("first.png", "second.png") if str(library / name) in rows(api))
            returned.write_bytes(content)
        return removed

    if moment != "between-removals":
        monkeypatch.setattr(sync, "_is_stale", note_file)
        monkeypatch.setattr(sync, "_library_readable", return_during_folder_look)
    else:
        monkeypatch.setattr(api, "async_remove_local_art_by_path", return_after_first_removal)

    result = await sync.async_sync_library(confirm_bulk_delete=True)

    assert (result["stale_removed"], result["added"]) == (1, 0)
    assert rows(api) == {str(library / "here.png"): ("family", ""), str(returned): ("family", "")}
    assert (gate / "gate.state").read_bytes() == READY


@pytest.mark.parametrize("enabled", [False, True])
async def test_sync_stops_when_the_share_drops_between_removals(hass, tmp_path, gate, monkeypatch, enabled):
    primary, api, _, library = await setup_actions(hass, tmp_path, gate, monkeypatch, enabled=enabled)
    content = image(library / "here.png")
    names = ("here.png", "first.png", "second.png")
    for name in names:
        await api.async_add_local_art(str(library / name), "", "", 4, 3, len(content), specified_tags="family")
    sync = curator.ContentCurator(hass, primary, api)
    remove = api.async_remove_local_art_by_path
    calls = []

    async def drop_the_share(path, *args):
        # Without coordination: after one removal. With it: before any change.
        calls.append(path)
        if len(calls) == (1 if enabled else 2):
            library.rename(library.with_name("dropped"))
            library.mkdir()
        return await remove(path, *args)

    monkeypatch.setattr(api, "async_remove_local_art_by_path", drop_the_share)

    result = await sync.async_sync_library(confirm_bulk_delete=True)

    assert "holds no images" in result["error"]
    assert result["stale_removed"] == (0 if enabled else 1)
    assert len(calls) == (1 if enabled else 2)
    assert len(rows(api)) == (3 if enabled else 2)
    assert (gate / "gate.state").read_bytes() == READY


@pytest.mark.parametrize(
    "stage", ["roots", "read-pair", "lookup", "claim-folders", "write-sidecar", "write-image", "claim-source"],
)
async def test_killed_consumer_fences_the_first_file_effect(tmp_path, gate, stage):
    inbox, library = tmp_path / "inbox", tmp_path / "library"
    inbox.mkdir()
    library.mkdir()
    source, dest = inbox / "art.png", library / "art.png"
    original = image(source)
    tags(source).write_text('{"tags":["fixture"]}')
    proc = await asyncio.to_thread(
        subprocess.run,
        [sys.executable, "-c", _KILL_CONSUMER, str(tmp_path), stage],
        capture_output=True, timeout=10, check=False,
    )
    assert proc.returncode == -signal.SIGKILL, proc.stderr.decode()
    if stage in {"roots", "read-pair", "lookup", "claim-folders"}:
        assert (gate / "gate.state").read_bytes() == READY
        assert source.read_bytes() == original and tags(source).is_file()
        for root in (inbox, library):
            claims = list(root.glob(".frame-curator-*"))
            if stage == "claim-folders":
                [claim] = claims
                assert not list(claim.iterdir())
            else:
                assert not claims
        assert not dest.exists() and not tags(dest).exists()
    else:
        assert (gate / "gate.state").read_bytes() == CONSUMER_HOLD
        assert tags(dest).is_file()
        if stage != "write-sidecar":
            assert dest.read_bytes() == original
        if stage == "claim-source":
            assert not source.exists()
            [claim] = inbox.glob(".frame-curator-*/art.png")
            assert claim.read_bytes() == original


_KILL_CONSUMER = """
import asyncio
import os
from pathlib import Path
import signal
import sys
from types import SimpleNamespace

from custom_components.frame_curator import curator, inbox_coordination

root, stage = Path(sys.argv[1]), sys.argv[2]
folders = (root / "inbox", root / "library")
source = folders[0] / "art.png"

class FixtureHA:
    config = SimpleNamespace(path=lambda: str(root), media_dirs={"local": str(root)})

hass = FixtureHA()

def stop(at):
    if stage == at:
        os.kill(os.getpid(), signal.SIGKILL)

write, rename, lstat = curator._write_exclusive, Path.rename, Path.lstat

def write_then_stop(path, *args, **kwargs):
    if path.parent == folders[1]:
        stop("claim-folders")
    write(path, *args, **kwargs)
    if path.parent == folders[1]:
        stop("write-image" if path.suffix == ".png" else "write-sidecar")

def rename_then_stop(path, target):
    result = rename(path, target)
    if path == source:
        stop("claim-source")
    return result

def lookup_then_stop(path):
    if path == folders[1] / "art.png.tags.json":
        stop("lookup")
    return lstat(path)

curator._write_exclusive = write_then_stop
Path.rename = rename_then_stop
Path.lstat = lookup_then_stop

async def work(effects=None):
    curator._CoordinationEvidence().check_roots(hass, folders, False)
    stop("roots")
    image, tags = curator._read_import_pair(hass, source, "Process Inbox")
    stop("read-pair")
    kwargs = {} if effects is None else {"effects": effects}
    curator._move_import_pair(hass, source, folders[1], image, tags, set(), **kwargs)
    raise AssertionError("Expected the process to stop during work")

gate = inbox_coordination.InboxCoordination(hass, str(root / "coordination"))
asyncio.run(gate.async_run(folders, work, None, "Process Inbox"))
"""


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
    later = image(inbox / "later.png", "blue")
    discard = curator._discard_private_file

    def keep_claim(claim):
        if claim.parent.parent != inbox or claim.name != path.name:
            discard(claim)

    monkeypatch.setattr(curator, "_discard_private_file", keep_claim)
    with pytest.raises(HomeAssistantError, match="Reconcile") as caught:
        await call(hass, "process_inbox")
    result = caught.value.result
    assert (result["count"], result["skipped"]) == (1, 0)
    assert "Photos left in the Inbox for the next run: 1" in result["warning"]
    assert rows(api) == {str(library / "art.png"): ("fixture", "")}
    assert (inbox / "later.png").read_bytes() == later
    [claim] = inbox.glob(".frame-curator-*/art.png")
    assert claim.read_bytes() == content
    assert (gate / "gate.state").read_bytes() == CONSUMER_HOLD
    await call(hass, "sync_library")
    assert not list(inbox.glob(".frame-curator-*"))
    assert (gate / "gate.state").read_bytes() == READY
    assert rows(api) == {str(library / "art.png"): ("fixture", "")}
    assert (inbox / "later.png").read_bytes() == later


@pytest.mark.parametrize("rewrite", [False, True], ids=["timestamp-only", "same-size-rewrite"])
async def test_inbox_confirms_library_sidecar_cleanup_after_commit(hass, tmp_path, gate, monkeypatch, rewrite):
    _, api, inbox, library = await setup_actions(hass, tmp_path, gate, monkeypatch)
    source, dest = inbox / "art.png", library / "art.png"
    original = image(source)
    tags(source).write_bytes(b'{"tags":["winter"]}')
    replacement = b'{"tags":["summer"]}'
    rename = Path.rename

    def change_at_first_library_claim(path, target):
        claimed = rename(path, target)
        if path == tags(dest):
            assert rows(api) == {str(dest): ("winter", "")}
            before = claimed.lstat()
            if rewrite:
                claimed.write_bytes(replacement)
            mtime = before.st_mtime_ns if rewrite else before.st_mtime_ns + 10_000_000_000
            os.utime(claimed, ns=(before.st_atime_ns, mtime))
            after = claimed.lstat()
            assert os.path.samestat(before, after) and before.st_size == after.st_size
        return claimed

    monkeypatch.setattr(Path, "rename", change_at_first_library_claim)
    if rewrite:
        with pytest.raises(HomeAssistantError, match="Reconcile"):
            await call(hass, "process_inbox")
        assert tags(dest).read_bytes() == replacement
        assert (gate / "gate.state").read_bytes() == CONSUMER_HOLD
    else:
        await call(hass, "process_inbox")
        assert not tags(dest).exists()
        assert (gate / "gate.state").read_bytes() == READY

    assert rows(api) == {str(dest): ("winter", "")}
    assert dest.read_bytes() == original
    assert not list(inbox.iterdir())
    assert not list(library.glob(".frame-curator-*"))


@pytest.mark.parametrize("loss", ["missing", "replaced", "recovery-write-error", "recovery-sync-error"])
async def test_conflict_preserves_original_pair_when_private_claim_is_lost(hass, tmp_path, gate, monkeypatch, loss):
    _, api, inbox, library = await setup_actions(hass, tmp_path, gate, monkeypatch)
    source, dest = inbox / "art.png", library / "art.png"
    original = image(source)
    original_tags = b'{"tags":["winter"]}'
    tags(source).write_bytes(original_tags)
    replacement = original[:-1] + bytes([original[-1] ^ 1])
    save, open_file, sync = api.async_add_local_art, Path.open, os.fsync
    changed_claim = None

    async def conflict(**_kwargs):
        nonlocal changed_claim
        [changed_claim] = inbox.glob(".frame-curator-*/art.png")
        if loss == "replaced":
            alternate = changed_claim.with_name("alternate")
            alternate.write_bytes(replacement)
            alternate.replace(changed_claim)
        else:
            changed_claim.unlink()
        await save(str(dest), "foreign", "", 4, 3, 0)
        raise LocalArtConflictError("fixture registration conflict")

    def fail_recovery_write(path, mode="r", *args, **kwargs):
        if loss == "recovery-write-error" and path.parent.name.startswith(".frame-curator-recovery-") and mode == "xb":
            raise OSError(errno.ENOSPC, "fixture recovery write failed")
        return open_file(path, mode, *args, **kwargs)

    def fail_recovery_sync(fd):
        path = Path(os.readlink(f"/proc/self/fd/{fd}"))
        if loss == "recovery-sync-error" and path.parent.name.startswith(".frame-curator-recovery-"):
            raise OSError(errno.EIO, "fixture recovery sync failed")
        sync(fd)

    monkeypatch.setattr(api, "async_add_local_art", conflict)
    monkeypatch.setattr(Path, "open", fail_recovery_write)
    monkeypatch.setattr(os, "fsync", fail_recovery_sync)
    with pytest.raises(HomeAssistantError, match="Reconcile"):
        await call(hass, "process_inbox")
    assert (gate / "gate.state").read_bytes() == CONSUMER_HOLD
    assert rows(api) == {str(dest): ("", "foreign")}
    assert changed_claim is not None and not source.exists()
    if loss == "replaced":
        assert changed_claim.read_bytes() == replacement
    else:
        assert not changed_claim.exists()
    if loss.endswith("-error"):
        assert tags(source).read_bytes() == original_tags
        assert dest.read_bytes() == original
        assert tags(dest).read_bytes() == original_tags
    else:
        [recovery] = inbox.glob(".frame-curator-recovery-*/art.png")
        assert recovery.read_bytes() == original
        assert tags(recovery).read_bytes() == original_tags
        assert not dest.exists() and not tags(dest).exists()


async def test_inbox_finish_keeps_replacement_private_sidecar(hass, tmp_path, gate, monkeypatch):
    _, api, inbox, library = await setup_actions(hass, tmp_path, gate, monkeypatch)
    source, dest = inbox / "art.png", library / "art.png"
    original = image(source)
    tags(source).write_bytes(b'{"tags":["winter"]}')
    changed = b'{"tags":["summer"]}'
    save = api.async_add_local_art
    private_image = None

    async def save_then_replace_private_tag(**kwargs):
        nonlocal private_image
        await save(**kwargs)
        [private_image] = inbox.glob(".frame-curator-*/art.png")
        new = private_image.with_name("alternate")
        new.write_bytes(changed)
        new.replace(tags(private_image))

    monkeypatch.setattr(api, "async_add_local_art", save_then_replace_private_tag)
    with pytest.raises(HomeAssistantError, match="Reconcile"):
        await call(hass, "process_inbox")
    assert private_image.read_bytes() == original
    assert tags(private_image).read_bytes() == changed
    assert dest.read_bytes() == original
    assert tags(dest).read_bytes() == b'{"tags":["winter"]}'
    assert (gate / "gate.state").read_bytes() == CONSUMER_HOLD


async def test_inbox_finish_rechecks_private_image_after_verifying_private_tag(hass, tmp_path, gate, monkeypatch):
    _, api, inbox, library = await setup_actions(hass, tmp_path, gate, monkeypatch)
    source, dest = inbox / "art.png", library / "art.png"
    original = image(source)
    tags(source).write_bytes(b'{"tags":["winter"]}')
    replacement = b"foreign private image"
    save, open_file = api.async_add_local_art, curator.open_regular_local_file
    private_image = None

    async def observe_commit(**kwargs):
        nonlocal private_image
        await save(**kwargs)
        [private_image] = inbox.glob(".frame-curator-*/art.png")

    def replace_private_image_during_tag_read(path, **kwargs):
        if private_image is not None and path == tags(private_image):
            new = path.with_name("alternate")
            new.write_bytes(replacement)
            new.replace(private_image)
        return open_file(path, **kwargs)

    monkeypatch.setattr(api, "async_add_local_art", observe_commit)
    monkeypatch.setattr(curator, "open_regular_local_file", replace_private_image_during_tag_read)
    with pytest.raises(HomeAssistantError, match="Reconcile"):
        await call(hass, "process_inbox")
    assert private_image.read_bytes() == replacement
    assert tags(private_image).read_bytes() == b'{"tags":["winter"]}'
    assert dest.read_bytes() == original
    assert tags(dest).read_bytes() == b'{"tags":["winter"]}'
    assert (gate / "gate.state").read_bytes() == CONSUMER_HOLD


def _change_ctime_with_same_mtime(path, data=None):
    before = path.lstat()
    if data is not None:
        path.write_bytes(data)
    os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
    after = path.lstat()
    assert os.path.samestat(before, after)
    assert before.st_size == after.st_size and before.st_mtime_ns == after.st_mtime_ns
    assert before.st_ctime_ns != after.st_ctime_ns


@pytest.mark.parametrize("stage", ["copy", "registration", "private-tag", "sidecar-claim", "final", "final-rewrite", "source"])
async def test_inbox_accepts_delayed_ctime(hass, tmp_path, gate, monkeypatch, stage):
    _, api, inbox, library = await setup_actions(hass, tmp_path, gate, monkeypatch)
    source, dest = inbox / "art.png", library / "art.png"
    original = image(source)
    tags(source).write_bytes(b'{"tags":["winter"]}')
    mtime = 1_765_432_100_123_456_700
    os.utime(source, ns=(mtime, mtime))
    lstat, fstat = Path.lstat, os.fstat
    write, move, open_file, rename = curator._write_exclusive, curator._move_import_pair, curator.open_regular_local_file, Path.rename
    check_files = curator._CoordinationEvidence.check_files
    changed_inode = None
    stage_seen = []
    moved = False

    def settle(path):
        nonlocal changed_inode
        if stage_seen:
            return
        version = lstat(path)
        assert version.st_ctime_ns != version.st_mtime_ns == mtime
        changed_inode = (version.st_dev, version.st_ino)
        stage_seen.append(path)

    def reported(info):
        if (info.st_dev, info.st_ino) != changed_inode:
            return info
        return os.stat_result(tuple(info), {
            "st_atime_ns": info.st_atime_ns, "st_mtime_ns": info.st_mtime_ns, "st_ctime_ns": info.st_mtime_ns,
        })

    def write_then_settle(path, data, version, created, **kwargs):
        write(path, data, version, created, **kwargs)
        if path == dest and stage in {"copy", "source"}:
            assert tags(dest) in created
            settle(source if stage == "source" else dest)

    def move_then_settle(*args, **kwargs):
        nonlocal moved
        pending = move(*args, **kwargs)
        moved = True
        if stage == "registration":
            settle(dest)
        return pending

    def open_private_tag(path, **kwargs):
        if stage == "private-tag" and moved and path.name == tags(source).name and path.parent.parent == inbox:
            settle(dest)
        return open_file(path, **kwargs)

    def rename_then_settle(path, target):
        claimed = rename(path, target)
        if stage == "sidecar-claim" and path == tags(dest):
            settle(dest)
        return claimed

    def settle_at_final(self, *args):
        if stage == "final-rewrite":
            _change_ctime_with_same_mtime(dest, original[:-1] + bytes([original[-1] ^ 1]))
        if stage in {"final", "final-rewrite"}:
            settle(dest)
        return check_files(self, *args)

    monkeypatch.setattr(Path, "lstat", lambda path: reported(lstat(path)))
    monkeypatch.setattr(os, "fstat", lambda fd: reported(fstat(fd)))
    monkeypatch.setattr(curator, "_write_exclusive", write_then_settle)
    monkeypatch.setattr(curator, "_move_import_pair", move_then_settle)
    monkeypatch.setattr(curator, "open_regular_local_file", open_private_tag)
    monkeypatch.setattr(Path, "rename", rename_then_settle)
    monkeypatch.setattr(curator._CoordinationEvidence, "check_files", settle_at_final)
    await call(hass, "process_inbox")
    assert stage_seen == [source if stage == "source" else dest]
    assert set(library.iterdir()) == {dest}
    assert (dest.read_bytes() == original) is (stage != "final-rewrite")
    assert rows(api) == {str(dest): ("winter", "")}
    assert not list(inbox.iterdir())
    assert (gate / "gate.state").read_bytes() == READY


@pytest.mark.parametrize("recovery_fails", [False, True])
@pytest.mark.parametrize("claim_change", ["lost", "swapped", "edited"])
@pytest.mark.parametrize("replace_tag", [False, True], ids=["original-tag", "foreign-tag"])
async def test_failed_initial_source_claim_keeps_a_verified_pair(
    hass, tmp_path, gate, monkeypatch, recovery_fails, claim_change, replace_tag,
):
    _, api, inbox, library = await setup_actions(hass, tmp_path, gate, monkeypatch)
    source, dest = inbox / "art.png", library / "art.png"
    original = image(source)
    original_tags = b'{"tags":["winter"]}'
    changed_image = original[:-1] + bytes([original[-1] ^ 1])
    foreign_tags = b'{"tags":["summer"]}'
    tags(source).write_bytes(original_tags)
    rename, open_file = Path.rename, Path.open

    def change_claim(path, target):
        claimed = rename(path, target)
        if path == source:
            if claim_change == "lost":
                claimed.unlink()
            elif claim_change == "edited":
                _change_ctime_with_same_mtime(claimed, changed_image)
            else:
                alternate = tmp_path / "foreign.png"
                alternate.write_bytes(changed_image)
                rename(alternate, claimed)
            if replace_tag:
                alternate = tmp_path / "foreign.tags.json"
                alternate.write_bytes(foreign_tags)
                rename(alternate, tags(source))
        return claimed

    def fail_recovery(path, mode="r", *args, **kwargs):
        if recovery_fails and path.parent.name.startswith(".frame-curator-recovery-") and mode == "xb":
            raise OSError(errno.ENOSPC, "fixture recovery failed")
        return open_file(path, mode, *args, **kwargs)

    monkeypatch.setattr(Path, "rename", change_claim)
    monkeypatch.setattr(Path, "open", fail_recovery)
    with pytest.raises(HomeAssistantError, match="Reconcile"):
        await call(hass, "process_inbox")
    assert not rows(api) and (gate / "gate.state").read_bytes() == CONSUMER_HOLD
    assert not source.exists()
    if claim_change != "lost":
        [rejected] = [
            path for path in inbox.glob(".frame-curator-*/art.png") if path.read_bytes() == changed_image
        ]
        assert not tags(rejected).exists()
    if replace_tag:
        assert tags(source).read_bytes() == foreign_tags
    else:
        assert not tags(source).exists()
        [detached] = inbox.glob(".frame-curator-*/.claimed-source-tag")
        assert detached.read_bytes() == original_tags
    if recovery_fails:
        assert dest.read_bytes() == original
        assert tags(dest).read_bytes() == original_tags
    else:
        [recovery] = inbox.glob(".frame-curator-recovery-*/art.png")
        assert recovery.read_bytes() == original
        assert tags(recovery).read_bytes() == original_tags
        assert not dest.exists() and not tags(dest).exists()


async def test_failed_source_claim_keeps_sidecar_swapped_during_detach(hass, tmp_path, gate, monkeypatch):
    _, api, inbox, library = await setup_actions(hass, tmp_path, gate, monkeypatch)
    source = inbox / "art.png"
    original = image(source)
    original_tags = b'{"tags":["winter"]}'
    tags(source).write_bytes(original_tags)
    changed = original[:-1] + bytes([original[-1] ^ 1])
    public_image = image(tmp_path / "new.png", "red")
    foreign_tag = tmp_path / "new.tags.json"
    foreign_tag.write_bytes(b'{"tags":["summer"]}')
    foreign_inode = foreign_tag.stat().st_ino
    rename = Path.rename

    def substitute_during_rename(path, target):
        if path == tags(source):
            rename(foreign_tag, path)
        moved = rename(path, target)
        if path == source:
            _change_ctime_with_same_mtime(moved, changed)
            rename(tmp_path / "new.png", source)
        return moved

    monkeypatch.setattr(Path, "rename", substitute_during_rename)
    with pytest.raises(HomeAssistantError, match="Reconcile"):
        await call(hass, "process_inbox")
    assert not rows(api) and (gate / "gate.state").read_bytes() == CONSUMER_HOLD
    assert source.read_bytes() == public_image
    assert tags(source).read_bytes() == b'{"tags":["summer"]}'
    assert tags(source).stat().st_ino == foreign_inode
    [recovery] = inbox.glob(".frame-curator-recovery-*/art.png")
    assert recovery.read_bytes() == original and tags(recovery).read_bytes() == original_tags
    assert not list(library.iterdir())


async def test_failed_rename_leaves_verified_public_pair_in_place(hass, tmp_path, gate, monkeypatch):
    _, api, inbox, library = await setup_actions(hass, tmp_path, gate, monkeypatch)
    source = inbox / "art.png"
    original = image(source)
    original_tags = b'{"tags":["winter"]}'
    tags(source).write_bytes(original_tags)
    rename = Path.rename

    def deny_source_rename(path, target):
        if path == source:
            raise OSError(errno.EACCES, "fixture source rename failed")
        return rename(path, target)

    monkeypatch.setattr(Path, "rename", deny_source_rename)
    with pytest.raises(HomeAssistantError, match="Reconcile"):
        await call(hass, "process_inbox")
    assert not rows(api) and (gate / "gate.state").read_bytes() == CONSUMER_HOLD
    assert source.read_bytes() == original and tags(source).read_bytes() == original_tags
    assert not list(inbox.glob(".frame-curator-*")) and not list(library.iterdir())


@pytest.mark.parametrize("timing", ["before-rollback", "at-claim"])
@pytest.mark.parametrize("tagged", [False, True], ids=["placeholder", "tagged"])
@pytest.mark.parametrize("tamper", [False, True], ids=["ctime-only", "foreign-output"])
async def test_late_collision_rechecks_ctime_before_rolling_back_sidecar(
    hass, tmp_path, gate, monkeypatch, timing, tagged, tamper,
):
    _, api, inbox, library = await setup_actions(hass, tmp_path, gate, monkeypatch)
    source, dest = inbox / "art.png", library / "art.png"
    original = image(source)
    if tagged:
        tags(source).write_bytes(b'{"tags":["winter"]}')
    foreign = b"foreign image"
    changed_tags = b'{"tags":["summer"]}' if tagged else b""
    open_file, claim = Path.open, curator._claim_import_file
    changed = False

    def change_sidecar():
        nonlocal changed
        assert not changed
        changed = True
        sidecar = tags(dest)
        if tamper and not tagged:
            before = sidecar.lstat()
            replacement = library / "alternate"
            replacement.write_bytes(b"")
            os.utime(replacement, ns=(before.st_atime_ns, before.st_mtime_ns))
            replacement.replace(sidecar)
            assert not os.path.samestat(before, sidecar.lstat())
        else:
            _change_ctime_with_same_mtime(sidecar, changed_tags if tamper else None)

    def collide_after_tag_check(path, mode="r", *args, **kwargs):
        if path == dest and mode == "xb":
            if timing == "before-rollback":
                change_sidecar()
            dest.write_bytes(foreign)
        return open_file(path, mode, *args, **kwargs)

    def change_at_claim(hass, path, *args, **kwargs):
        if timing == "at-claim" and path == tags(dest):
            change_sidecar()
        return claim(hass, path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", collide_after_tag_check)
    monkeypatch.setattr(curator, "_claim_import_file", change_at_claim)
    retry = dest.with_stem("art_1")
    if tamper and tagged:
        with pytest.raises(HomeAssistantError, match="Reconcile"):
            await call(hass, "process_inbox")
        assert tags(dest).read_bytes() == changed_tags
        assert set(library.iterdir()) == {dest, tags(dest)}
        assert source.read_bytes() == original and not rows(api)
        assert (gate / "gate.state").read_bytes() == CONSUMER_HOLD
    else:
        await call(hass, "process_inbox")
        assert retry.read_bytes() == original
        assert set(library.iterdir()) == {dest, retry}
        assert rows(api) == {str(retry): ("winter" if tagged else "", "")}
        assert (gate / "gate.state").read_bytes() == READY
    assert changed and dest.read_bytes() == foreign


@pytest.mark.parametrize("timing", ["file-sync", "directory-sync"])
@pytest.mark.parametrize("change", ["ctime-only", "mtime-and-ctime", "same-size-rewrite"])
async def test_initial_claim_recovery_checks_late_ctime_before_removing_library_outputs(
    hass, tmp_path, gate, monkeypatch, timing, change,
):
    _, api, inbox, library = await setup_actions(hass, tmp_path, gate, monkeypatch)
    source, dest = inbox / "art.png", library / "art.png"
    original = image(source)
    original_tags = b'{"tags":["winter"]}'
    tags(source).write_bytes(original_tags)
    changed_tags = b'{"tags":["summer"]}'
    rename, sync_file, sync_dir = Path.rename, os.fsync, curator._sync_import_directory
    changed = False

    def settle_metadata(path):
        if change == "mtime-and-ctime":
            before = path.lstat()
            os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns + 10_000_000_000))
        else:
            _change_ctime_with_same_mtime(path, changed_tags if change == "same-size-rewrite" else None)

    def lose_claim(path, target):
        claimed = rename(path, target)
        if path == source:
            claimed.unlink()
        return claimed

    def change_during_file_sync(fd):
        nonlocal changed
        path = Path(os.readlink(f"/proc/self/fd/{fd}"))
        if timing == "file-sync" and path.parent.name.startswith(".frame-curator-recovery-") and path.name == tags(source).name:
            if not changed:
                changed = True
                settle_metadata(path)
        sync_file(fd)

    def change_after_directory_sync(path):
        nonlocal changed
        sync_dir(path)
        if timing == "directory-sync" and path.name.startswith(".frame-curator-recovery-"):
            changed = True
            settle_metadata(path / tags(source).name)

    monkeypatch.setattr(Path, "rename", lose_claim)
    monkeypatch.setattr(os, "fsync", change_during_file_sync)
    monkeypatch.setattr(curator, "_sync_import_directory", change_after_directory_sync)
    with pytest.raises(HomeAssistantError, match="Reconcile"):
        await call(hass, "process_inbox")
    assert changed and not rows(api)
    assert (gate / "gate.state").read_bytes() == CONSUMER_HOLD
    [recovery] = inbox.glob(".frame-curator-recovery-*/art.png")
    assert recovery.read_bytes() == original
    if change == "same-size-rewrite":
        assert tags(recovery).read_bytes() == changed_tags
        assert dest.read_bytes() == original
        assert tags(dest).read_bytes() == original_tags
    else:
        assert tags(recovery).read_bytes() == original_tags
        assert not dest.exists() and not tags(dest).exists()


@pytest.mark.parametrize("change", ["settled-timestamps", "drifting-timestamps", "rewrite", "swap"])
async def test_recovery_rechecks_pair_when_sidecar_changes_after_readback(hass, tmp_path, gate, monkeypatch, change):
    _, api, inbox, library = await setup_actions(hass, tmp_path, gate, monkeypatch)
    source, dest = inbox / "art.png", library / "art.png"
    original = image(source)
    original_tags = b'{"tags":["winter"]}'
    changed_tags = b'{"tags":["summer"]}'
    tags(source).write_bytes(original_tags)
    rename, recheck = Path.rename, curator._recheck_new_recovery_file
    edited_image = original[:-1] + bytes([original[-1] ^ 1])
    changes = 0

    def edit_claim(path, target):
        claimed = rename(path, target)
        if path == source:
            _change_ctime_with_same_mtime(claimed, edited_image)
        return claimed

    def change_tag_after_pair_readback(hass, path, output):
        nonlocal changes
        version = recheck(hass, path, output)
        if path.name == source.name and (changes == 0 or change == "drifting-timestamps"):
            changes += 1
            sidecar = tags(path)
            before = sidecar.lstat()
            if change == "swap":
                replacement = tmp_path / "replacement.tags.json"
                replacement.write_bytes(original_tags)
                os.utime(replacement, ns=(before.st_atime_ns, before.st_mtime_ns))
                rename(replacement, sidecar)
            elif change == "rewrite":
                _change_ctime_with_same_mtime(sidecar, changed_tags)
            else:
                os.utime(sidecar, ns=(before.st_atime_ns, before.st_mtime_ns + 10_000_000_000))
        return version

    monkeypatch.setattr(Path, "rename", edit_claim)
    monkeypatch.setattr(curator, "_recheck_new_recovery_file", change_tag_after_pair_readback)
    with pytest.raises(HomeAssistantError, match="Reconcile"):
        await call(hass, "process_inbox")
    assert changes == (2 if change == "drifting-timestamps" else 1)
    assert not rows(api) and (gate / "gate.state").read_bytes() == CONSUMER_HOLD
    [rejected] = [path for path in inbox.glob(".frame-curator-*/art.png") if path.read_bytes() == edited_image]
    assert not tags(rejected).exists()
    assert not source.exists() and not tags(source).exists()
    [recovery] = inbox.glob(".frame-curator-recovery-*/art.png")
    assert recovery.read_bytes() == original
    assert tags(recovery).read_bytes() == (changed_tags if change == "rewrite" else original_tags)
    if change == "settled-timestamps":
        assert not list(library.iterdir())
    else:
        assert dest.read_bytes() == original and tags(dest).read_bytes() == original_tags


@pytest.mark.parametrize("rewrite", [False, True], ids=["ctime-only", "same-size-rewrite"])
async def test_library_change_after_commit_does_not_hold_the_gate(hass, tmp_path, gate, monkeypatch, rewrite):
    _, api, inbox, library = await setup_actions(hass, tmp_path, gate, monkeypatch)
    source, dest = inbox / "art.png", library / "art.png"
    original = image(source)
    tags(source).write_bytes(b'{"tags":["winter"]}')
    changed = original[:-1] + bytes([original[-1] ^ 1])
    save = api.async_add_local_art

    async def save_then_change_ctime(**kwargs):
        await save(**kwargs)
        _change_ctime_with_same_mtime(dest, changed if rewrite else None)

    monkeypatch.setattr(api, "async_add_local_art", save_then_change_ctime)
    await call(hass, "process_inbox")
    assert dest.read_bytes() == (changed if rewrite else original)
    assert not tags(dest).exists()
    assert not list(inbox.iterdir())
    assert (gate / "gate.state").read_bytes() == READY


@pytest.mark.parametrize("timing", ["before-rollback", "at-claim"])
@pytest.mark.parametrize("change", ["ctime-only", "same-size-rewrite", "replacement"])
async def test_conflict_rechecks_public_tag_ctime_before_claim(hass, tmp_path, gate, monkeypatch, timing, change):
    _, api, inbox, library = await setup_actions(hass, tmp_path, gate, monkeypatch)
    source, dest = inbox / "art.png", library / "art.png"
    original = image(source)
    original_tags = b'{"tags":["winter"]}'
    tags(source).write_bytes(original_tags)
    replacement, changed_tags = b"foreign image", b'{"tags":["summer"]}'
    save, claim = api.async_add_local_art, curator._claim_import_file
    changed = False

    def change_source_tag():
        nonlocal changed
        assert not changed
        changed = True
        path = tags(source)
        if change == "replacement":
            before = path.lstat()
            alternate = path.with_suffix(".new")
            alternate.write_bytes(changed_tags)
            os.utime(alternate, ns=(before.st_atime_ns, before.st_mtime_ns))
            alternate.replace(path)
        else:
            _change_ctime_with_same_mtime(path, changed_tags if change == "same-size-rewrite" else None)

    async def conflict(**_kwargs):
        source.write_bytes(replacement)
        if timing == "before-rollback":
            change_source_tag()
        await save(str(dest), "foreign", "", 4, 3, 0)
        raise LocalArtConflictError("fixture registration conflict")

    def change_at_claim(hass, path, *args, **kwargs):
        if timing == "at-claim" and path == tags(source):
            change_source_tag()
        return claim(hass, path, *args, **kwargs)

    monkeypatch.setattr(api, "async_add_local_art", conflict)
    monkeypatch.setattr(curator, "_claim_import_file", change_at_claim)
    with pytest.raises(HomeAssistantError, match="Reconcile"):
        await call(hass, "process_inbox")
    assert changed and source.read_bytes() == replacement
    [private_image] = inbox.glob(".frame-curator-*/art.png")
    assert private_image.read_bytes() == original
    assert tags(private_image).read_bytes() == original_tags
    assert not dest.exists() and not tags(dest).exists()
    assert (gate / "gate.state").read_bytes() == CONSUMER_HOLD
    if change != "ctime-only":
        assert tags(source).read_bytes() == changed_tags
    else:
        assert not tags(source).exists()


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
        await call(hass, "process_inbox")
        assert source.read_bytes() == original
        assert not suffixed.exists()
        assert rows(api) == {}
        assert (gate / "gate.state").read_bytes() == READY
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

    def observe_claim(hass, path, *args, **kwargs):
        if path == source:
            assert set(synced) == {"image", "sidecar", "directory"}
            assert synced[-1] == "directory"
        return claim(hass, path, *args, **kwargs)

    monkeypatch.setattr(os, "fsync", observe_sync)
    monkeypatch.setattr(curator, "_claim_import_file", observe_claim)
    if fault:
        await call(hass, "process_inbox")
        assert fault in synced
        assert source.read_bytes() == original
        assert tags(source).read_bytes() == original_tags
        assert not dest.exists()
        assert not tags(dest).exists()
        assert rows(api) == {}
        assert (gate / "gate.state").read_bytes() == READY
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


@pytest.mark.parametrize("content", [b"", b"{}", b'{"tags":["fix'], ids=["empty", "no-tags", "damaged"])
@pytest.mark.parametrize("enabled", [True, False], ids=["coordination", "no-coordination"])
@pytest.mark.parametrize("action", ACTIONS)
async def test_ignored_tag_file_does_not_fail_the_import(
    hass, tmp_path, gate, monkeypatch, caplog, action, enabled, content,
):
    _, api, inbox, library = await setup_actions(hass, tmp_path, gate, monkeypatch, enabled=enabled)
    source = inbox if action == "process_inbox" else library
    picture = image(source / "art.png")
    sidecar = tags(source / "art.png")
    sidecar.write_bytes(content)
    before = sidecar.stat()

    await call(hass, action)

    assert (library / "art.png").read_bytes() == picture
    assert rows(api) == {str(library / "art.png"): ("", "")}
    after = sidecar.stat()
    assert sidecar.read_bytes() == content
    assert (after.st_ino, after.st_mtime_ns) == (before.st_ino, before.st_mtime_ns)
    assert any(
        "Ignoring invalid tag file 'art.png.tags.json'" in record.getMessage() for record in caplog.records
    )
    assert (gate / "gate.state").read_bytes() == READY


@pytest.mark.parametrize(
    ("action", "stuck"),
    [("sync_library", "library"), ("process_inbox", "library"), ("process_inbox", "inbox")],
)
async def test_valid_tag_file_that_cannot_be_deleted_still_fails(hass, tmp_path, gate, monkeypatch, action, stuck):
    _, api, inbox, library = await setup_actions(hass, tmp_path, gate, monkeypatch)
    source = inbox if action == "process_inbox" else library
    image(source / "art.png")
    tags(source / "art.png").write_text('{"tags":["fixture"]}')
    kept = tags((inbox if stuck == "inbox" else library) / "art.png")
    remove = curator._remove_import_file

    def refuse(hass, path, *args, **kwargs):
        if path == kept:
            raise OSError(errno.EACCES, "fixture tag file removal refused")
        return remove(hass, path, *args, **kwargs)

    monkeypatch.setattr(curator, "_remove_import_file", refuse)
    with pytest.raises(HomeAssistantError, match="Reconcile"):
        await call(hass, action)
    assert rows(api) == {str(library / "art.png"): ("fixture", "")}
    assert kept.read_text() == '{"tags":["fixture"]}'
    assert (gate / "gate.state").read_bytes() == CONSUMER_HOLD


@pytest.mark.parametrize("fault", ["before-rename", "after-rename", "invalidate"])
async def test_ready_failure_keeps_completed_result_and_fences(hass, tmp_path, gate, monkeypatch, fault):
    _, api, inbox, library = await setup_actions(hass, tmp_path, gate, monkeypatch)
    image(inbox / "art.png")
    write = inbox_coordination._write_state
    failed = False
    io_error = OSError(errno.EIO, "synthetic ready failure")

    def fail_ready(directory, state, **kwargs):
        nonlocal failed
        if state == "ready":
            if fault != "before-rename":
                write(directory, state, **kwargs)
            failed = True
            raise io_error
        if failed and fault == "invalidate":
            raise OSError(errno.EIO, "synthetic hold restoration failure")
        write(directory, state, **kwargs)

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
    if fault == "invalidate":
        with pytest.raises(HomeAssistantError, match="No work ran"):
            await call(hass, "sync_library")
    else:
        # The check is clean, but ready still cannot be written: fenced again.
        with pytest.raises(HomeAssistantError, match="finalize"):
            await call(hass, "sync_library")
        assert (gate / "gate.state").read_bytes() == CONSUMER_HOLD
    assert rows(api) == {str(library / "art.png"): ("", "")}


@pytest.mark.parametrize("through_tv", [False, True], ids=["no-target", "tv-target"])
async def test_shutdown_drains_direct_work_cancellation_during_sqlite_write(
    hass, tmp_path, gate, monkeypatch, through_tv,
):
    primary, api, _, library = await setup_actions(hass, tmp_path, gate, monkeypatch)
    from homeassistant.helpers import entity_registry as er

    target = {}
    if through_tv:  # A TV as target writes through that TV's client and frame writer.
        frame, = (entry for entry in hass.config_entries.async_entries(DOMAIN) if entry is not primary)
        api = frame.runtime_data.client
        runtime = FrameRuntime(hass, frame, api, primary.runtime_data, str(tmp_path / "tv.db"))
        await runtime.async_load()
        target["entity_id"] = er.async_get(hass).async_get_or_create(
            "media_player", DOMAIN, frame.entry_id, config_entry=frame,
        ).entity_id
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
            # Unqualified: a TV's connection attaches the library, the library's own opens it.
            if write and not frame_only and conn.in_transaction and conn.execute(
                "SELECT 1 FROM local_art WHERE file_path=?", (str(path),),
            ).fetchone():
                loop.call_soon_threadsafe(active.set)
                assert release.wait(10), "test did not release the SQLite transaction"

    monkeypatch.setattr(api, "_get_db", pause_before_commit)
    request = asyncio.create_task(call(hass, "sync_library", **target))
    try:
        await asyncio.wait_for(active.wait(), 5)
        assert rows(api) == {}  # This separate connection cannot see the uncommitted row.
        [worker] = [task for task in asyncio.all_tasks() if task.get_name() == "Frame Curator coordinated work"]
        writers = [task for task in asyncio.all_tasks() if task.get_name().startswith("frame write ")]
        assert len(writers) == through_tv
        hass.bus.async_fire(EVENT_HOMEASSISTANT_STOP)
        for _ in range(2):
            worker.cancel()
            for writer in writers:
                writer.cancel()
            async with external_lock(gate, probe=True) as (_, outcome):
                assert outcome == b"busy"
            assert not request.done()
            assert not any(writer.done() for writer in writers)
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

    def fail_ready(directory, state, **kwargs):
        nonlocal had_ready_failure
        if had_ready_failure:
            raise OSError(errno.EIO, "synthetic hold write failure")
        write(directory, state, **kwargs)
        if state == "ready":
            loop.call_soon_threadsafe(active.set)
            if cancelled:
                assert release.wait(10), "test did not release finalization"
            had_ready_failure = True
            raise OSError(errno.EIO, "synthetic ready sync failure")

    with monkeypatch.context() as faults:
        faults.setattr(inbox_coordination, "_write_state", fail_ready)
        faults.setattr(inbox_coordination, "_fence", lambda *_args, **_kwargs: False)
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


def _inbox_batch(inbox, count):
    originals = {}
    for index in range(count):
        path = inbox / f"art-{index:02}.png"
        originals[path.name] = image(path, (index * 9, 40, 90))
        tags(path).write_text('{"tags":["winter"]}')
    return originals


@pytest.mark.parametrize("count", [1, 3, 25])
async def test_changed_file_times_do_not_stop_an_inbox_batch(hass, tmp_path, gate, monkeypatch, count):
    """A network share can replace the times of a new file about a second later."""
    _, api, inbox, library = await setup_actions(hass, tmp_path, gate, monkeypatch)
    originals = _inbox_batch(inbox, count)
    save = api.async_add_local_art

    async def save_then_change_times(**kwargs):
        await save(**kwargs)
        for path in [*library.rglob("*.*"), *inbox.rglob("*.*")]:
            if path.is_file():
                info = path.stat()
                os.utime(path, ns=(info.st_atime_ns, info.st_mtime_ns + 60_000_000_000))

    monkeypatch.setattr(api, "async_add_local_art", save_then_change_times)
    await call(hass, "process_inbox")

    assert {path.name: path.read_bytes() for path in library.iterdir()} == originals
    assert rows(api) == {str(library / name): ("winter", "") for name in originals}
    assert not list(inbox.iterdir())
    assert (gate / "gate.state").read_bytes() == READY


@pytest.mark.parametrize("change", ["edited", "truncated", "missing"])
async def test_library_photo_changed_after_commit_does_not_stop_imports(hass, tmp_path, gate, monkeypatch, change):
    _, api, inbox, library = await setup_actions(hass, tmp_path, gate, monkeypatch)
    originals = _inbox_batch(inbox, 3)
    save = api.async_add_local_art

    async def save_then_change_photo(**kwargs):
        await save(**kwargs)
        path = library / "art-00.png"
        if Path(kwargs["file_path"]) != path:
            return
        if change == "missing":
            path.unlink()
        else:
            path.write_bytes(b"edited" if change == "edited" else originals[path.name][:20])

    monkeypatch.setattr(api, "async_add_local_art", save_then_change_photo)
    await call(hass, "process_inbox")
    assert set(rows(api)) == {str(library / name) for name in originals}
    assert not list(inbox.iterdir())
    assert (gate / "gate.state").read_bytes() == READY

    later = image(inbox / "later.png", "green")
    await call(hass, "process_inbox")
    assert (library / "later.png").read_bytes() == later


class _FileCutAfterLastBlock:
    """Shorten the file after its last block is read, before the reader checks it again."""

    def __init__(self, handle, path, size):
        self.handle, self.path, self.size = handle, path, size

    def __enter__(self):
        self.handle.__enter__()
        return self

    def __exit__(self, *args):
        return self.handle.__exit__(*args)

    def fileno(self):
        return self.handle.fileno()

    def read(self, size=-1):
        data = self.handle.read(size)
        if self.handle.tell() == self.size:
            os.truncate(self.path, 20)
        return data


@pytest.mark.parametrize("damage", [
    "truncated", "truncated-after-last-block", "same-size", "missing", "disk-full", "delayed-write-error",
    "delayed-tag-write-error", "disk-full-after-copy", "folder-sync-error",
    "delayed-private-tag-write-error",
])
async def test_incomplete_library_copy_keeps_inbox_original_and_continues(
    hass, tmp_path, gate, monkeypatch, caplog, damage,
):
    _, api, inbox, library = await setup_actions(hass, tmp_path, gate, monkeypatch)
    originals = _inbox_batch(inbox, 3)
    write, open_file, fsync, damaged = (
        curator._write_exclusive, curator.open_regular_local_file, os.fsync, library / "art-01.png",
    )
    folder_synced = []

    def write_then_damage(path, data, *args, **kwargs):
        if damage == "disk-full-after-copy" and path.name == tags(damaged).name and path.parent != library:
            raise OSError(errno.ENOSPC, "No space left on device")
        write(path, data, *args, **kwargs)
        if path == damaged:
            if damage == "disk-full":
                path.write_bytes(data[:20])
                raise OSError(errno.ENOSPC, "No space left on device")
            if damage == "missing":
                path.unlink()
            elif damage in ("truncated", "same-size"):
                path.write_bytes(data[:20] if damage == "truncated" else data[:-1] + bytes([data[-1] ^ 1]))

    def open_then_truncate(path):
        handle = open_file(path)
        # Cut the file in the last read before the original moves.
        if path == damaged and damage == "truncated-after-last-block" and folder_synced:
            return _FileCutAfterLastBlock(handle, path, len(originals[path.name]))
        return handle

    def fail_late_write(fd):
        path = Path(os.readlink(f"/proc/self/fd/{fd}"))
        if (
            (damage == "delayed-write-error" and path == damaged)
            or (damage == "delayed-tag-write-error" and path == tags(damaged))
            or (damage == "delayed-private-tag-write-error" and path.name == tags(damaged).name and path.parent != library)
        ):
            os.truncate(path, 5)
            raise OSError(errno.ENOSPC, "No space left on device")
        fsync(fd)
        if path == library and damaged.exists():
            if damage == "folder-sync-error" and not folder_synced:
                folder_synced.append(True)
                raise OSError(errno.EIO, "Input/output error")
            folder_synced.append(True)
            if damage == "truncated-after-last-block":
                os.utime(damaged, (1, 1))

    with monkeypatch.context() as patch:
        patch.setattr(curator, "_write_exclusive", write_then_damage)
        patch.setattr(curator, "open_regular_local_file", open_then_truncate)
        patch.setattr(os, "fsync", fail_late_write)
        await call(hass, "process_inbox")
    assert (inbox / "art-01.png").read_bytes() == originals["art-01.png"]
    assert {path.name for path in inbox.iterdir()} == {"art-01.png", "art-01.png.tags.json"}
    assert {path.name for path in library.iterdir()} == {"art-00.png", "art-02.png"}
    assert "art-01.png" in caplog.text and "original stays in the Inbox" in caplog.text
    assert (gate / "gate.state").read_bytes() == READY

    # The incomplete copy is gone, so Sync Library cannot add it as a photo.
    await call(hass, "sync_library")
    assert set(rows(api)) == {str(library / name) for name in ("art-00.png", "art-02.png")}

    await call(hass, "process_inbox")
    assert {path.name: path.read_bytes() for path in library.iterdir()} == originals
    assert not list(inbox.iterdir())


async def test_other_file_at_the_library_name_is_kept_and_holds(hass, tmp_path, gate, monkeypatch):
    """A different file is not our copy. Do not delete it or let Sync Library add it."""
    _, api, inbox, library = await setup_actions(hass, tmp_path, gate, monkeypatch)
    source, dest = inbox / "art.png", library / "art.png"
    original, write = image(source), curator._write_exclusive

    def write_then_replace(path, *args, **kwargs):
        write(path, *args, **kwargs)
        if path == dest:
            (tmp_path / "other").write_bytes(b"another file")
            (tmp_path / "other").replace(dest)

    monkeypatch.setattr(curator, "_write_exclusive", write_then_replace)
    with pytest.raises(HomeAssistantError, match="Reconcile"):
        await call(hass, "process_inbox")
    assert source.read_bytes() == original and dest.read_bytes() == b"another file"
    with pytest.raises(HomeAssistantError, match="consumer-hold"):
        await call(hass, "sync_library")
    assert rows(api) == {}


async def test_same_bytes_with_a_new_inode_are_the_same_photo(hass, tmp_path, gate, monkeypatch):
    _, api, inbox, library = await setup_actions(hass, tmp_path, gate, monkeypatch)
    originals, write, snapshot = _inbox_batch(inbox, 2), curator._write_exclusive, curator._snapshot_inbox_candidates

    def new_inode(path):
        copy = tmp_path / "copy"
        copy.write_bytes(path.read_bytes())
        copy.replace(path)

    def write_then_replace(path, *args, **kwargs):
        write(path, *args, **kwargs)
        if path.parent == library:
            new_inode(path)

    monkeypatch.setattr(curator, "_write_exclusive", write_then_replace)
    await call(hass, "process_inbox")
    assert {path.name: path.read_bytes() for path in library.iterdir()} == originals
    assert not list(inbox.iterdir())

    def snapshot_then_replace(*args):
        candidates = snapshot(*args)
        for path in list(library.glob("*.png")):
            new_inode(path)
        return candidates

    monkeypatch.setattr(curator, "_snapshot_inbox_candidates", snapshot_then_replace)
    (inbox / "again.png").write_bytes(originals["art-00.png"])
    await call(hass, "process_inbox")
    assert {path.name: path.read_bytes() for path in library.iterdir()} == originals
    assert set(rows(api)) == {str(library / name) for name in originals}
    assert not list(inbox.iterdir())
    assert (gate / "gate.state").read_bytes() == READY


@pytest.mark.parametrize("change", ["times", "edited", "truncated", "missing"])
@pytest.mark.parametrize("moment", ["claimed", "committed", "tag-removed"])
async def test_changed_library_photo_does_not_stop_a_duplicate_merge(hass, tmp_path, gate, monkeypatch, change, moment):
    _, api, inbox, library = await setup_actions(hass, tmp_path, gate, monkeypatch)
    target, source = library / "art.png", inbox / "again.png"
    data = image(target)
    await api.async_add_local_art(str(target), "", "", 4, 3, len(data), specified_tags="winter")
    source.write_bytes(data)
    tags(source).write_text('{"tags":["snow"]}')
    rename, save, unlink, changes = Path.rename, curator._save_inbox_recovery, Path.unlink, []

    def change_photo(at):
        if at != moment or changes:
            return
        changes.append(at)
        if change == "missing":
            unlink(target)
        elif change == "times":
            os.utime(target, (1, 1))
        else:
            target.write_bytes(b"edited" if change == "edited" else data[:20])

    def rename_then_change(path, destination):
        result = rename(path, destination)
        if path == tags(source):
            change_photo("claimed")
        return result

    def save_then_change(*args):
        change_photo("committed")
        return save(*args)

    def unlink_then_change(path, *args, **kwargs):
        unlink(path, *args, **kwargs)
        if path.name == tags(source).name:
            change_photo("tag-removed")

    monkeypatch.setattr(Path, "rename", rename_then_change)
    monkeypatch.setattr(curator, "_save_inbox_recovery", save_then_change)
    monkeypatch.setattr(Path, "unlink", unlink_then_change)
    await call(hass, "process_inbox")
    assert changes == [moment]
    assert rows(api) == {str(target): ("winter,snow", "")}
    assert not list(inbox.iterdir())
    assert (gate / "gate.state").read_bytes() == READY


@pytest.mark.parametrize("coordinated", [False, True])
@pytest.mark.parametrize("duplicate", [False, True])
async def test_library_photo_is_synced_and_then_read_once_before_the_original_moves(
    hass, tmp_path, gate, monkeypatch, coordinated, duplicate,
):
    _, api, inbox, library = await setup_actions(hass, tmp_path, gate, monkeypatch, enabled=coordinated)
    source, dest = inbox / "art.png", library / "art.png"
    data = image(source)
    if duplicate:
        dest.write_bytes(data)
        await api.async_add_local_art(str(dest), "", "", 4, 3, len(data))
    fsync, open_file, rename, events = os.fsync, curator.open_regular_local_file, Path.rename, []

    def record_sync(fd):
        path = Path(os.readlink(f"/proc/self/fd/{fd}"))
        if path in (dest, library):
            events.append(f"sync {path.name}")
        fsync(fd)
        if path == dest:
            os.utime(dest, (1, 1))  # The share replaces the times after the write.

    def record_read(path):
        if path == dest:
            events.append("open")
        return open_file(path)

    def record_move(path, destination):
        if path == source:
            events.append("move")
        return rename(path, destination)

    monkeypatch.setattr(os, "fsync", record_sync)
    monkeypatch.setattr(curator, "open_regular_local_file", record_read)
    monkeypatch.setattr(Path, "rename", record_move)
    await call(hass, "process_inbox")
    before = events[:events.index("move")]
    assert before[-1] == "open"
    assert before.index("sync art.png") < before.index("sync library") < len(before) - 1
    if not duplicate:
        assert events.count("open") == 1
    assert not list(inbox.iterdir()) and dest.read_bytes() == data


def test_final_check_compares_the_size_at_the_public_name(hass, tmp_path, monkeypatch):
    """The file can be cut between the last look at the open file and the look at its name."""
    monkeypatch.setattr(curator, "ensure_allowed_local_path", lambda _hass, target: target)
    path = tmp_path / "art.png"
    data, lstat = image(path), Path.lstat

    def cut_then_lstat(target):
        if target == path:
            os.truncate(path, 20)
        return lstat(target)

    monkeypatch.setattr(Path, "lstat", cut_then_lstat)
    with pytest.raises(curator._ImportFileChangedError):
        curator._verify_import_transition(hass, path, data)


@pytest.mark.parametrize("change", ["missing", "edited"])
@pytest.mark.parametrize("recovery_fails", [False, True])
async def test_lost_inbox_original_keeps_a_good_copy_and_holds(
    hass, tmp_path, gate, monkeypatch, change, recovery_fails,
):
    _, api, inbox, library = await setup_actions(hass, tmp_path, gate, monkeypatch)
    source, dest = inbox / "art.png", library / "art.png"
    original, sync, open_file = image(source), curator._sync_import_directory, Path.open

    def sync_then_lose_original(path):
        sync(path)
        if path == library:
            source.unlink()
            if change == "edited":
                source.write_bytes(b"another file")

    def fail_recovery(path, mode="r", *args, **kwargs):
        if recovery_fails and path.parent.name.startswith(".frame-curator-recovery-") and mode == "xb":
            raise OSError(errno.ENOSPC, "fixture recovery failed")
        return open_file(path, mode, *args, **kwargs)

    monkeypatch.setattr(curator, "_sync_import_directory", sync_then_lose_original)
    monkeypatch.setattr(Path, "open", fail_recovery)
    with pytest.raises(HomeAssistantError, match="Reconcile"):
        await call(hass, "process_inbox")
    copies = [dest] if recovery_fails else list(inbox.glob(".frame-curator-recovery-*/art.png"))
    assert [path.read_bytes() for path in copies] == [original]
    assert source.exists() is (change == "edited")
    assert not rows(api) and (gate / "gate.state").read_bytes() == CONSUMER_HOLD


@pytest.mark.parametrize("failures", [1, 9])
async def test_failed_first_look_at_a_new_library_file_leaves_nothing_to_sync(
    hass, tmp_path, gate, monkeypatch, failures,
):
    """Remove the empty file if it can be identified. Otherwise hold."""
    _, api, inbox, library = await setup_actions(hass, tmp_path, gate, monkeypatch)
    source, dest = inbox / "art.png", library / "art.png"
    original, fstat, failed = image(source), os.fstat, []

    def fail_first_looks(fd):
        if len(failed) < failures and os.readlink(f"/proc/self/fd/{fd}") == str(dest):
            failed.append(fd)
            raise OSError(errno.EIO, "Input/output error")
        return fstat(fd)

    with monkeypatch.context() as patch:
        patch.setattr(os, "fstat", fail_first_looks)
        if failures == 1:
            await call(hass, "process_inbox")
        else:
            with pytest.raises(HomeAssistantError, match="Reconcile"):
                await call(hass, "process_inbox")
    assert source.read_bytes() == original and not rows(api)
    assert dest.exists() is (failures > 1)
    assert (gate / "gate.state").read_bytes() == (READY if failures == 1 else CONSUMER_HOLD)


def _coordination(hass, gate):
    return inbox_coordination.InboxCoordination(hass, str(gate))


async def _run(hass, gate, tmp_path, recover, ran, coordination=None):
    async def work(effects):
        ran.append(True)
        return {"count": 0}

    roots = (tmp_path / "inbox", tmp_path / "library")
    return await (coordination or _coordination(hass, gate)).async_run(roots, work, None, "Fixture", recover=recover)


async def test_found_hold_becomes_ready_only_after_a_clean_recover(hass, tmp_path, gate):
    write_state(gate, CONSUMER_HOLD)
    ran = []
    assert await _run(hass, gate, tmp_path, AsyncMock(return_value=True), ran) == {"count": 0}
    assert ran and (gate / "gate.state").read_bytes() == READY


@pytest.mark.parametrize("outcome", ["not-clean", "none", "error", "check-cancelled"])
async def test_found_hold_stays_without_a_clean_recover(hass, tmp_path, gate, outcome):
    write_state(gate, CONSUMER_HOLD)
    before, ran = (gate / "gate.state").stat(), []
    # "check-cancelled": the check itself ends cancelled. A cancelled caller is another case, see Step 4.
    effect = {"not-clean": False, "none": None, "error": RuntimeError("fixture"),
              "check-cancelled": asyncio.CancelledError()}[outcome]
    recover = AsyncMock(side_effect=[effect] if isinstance(effect, BaseException) else None, return_value=effect)
    with pytest.raises((HomeAssistantError, RuntimeError, asyncio.CancelledError)):
        await _run(hass, gate, tmp_path, recover, ran)
    assert not ran
    assert (gate / "gate.state").read_bytes() == CONSUMER_HOLD
    assert os.path.samestat(before, (gate / "gate.state").stat())   # no write at all


async def test_stop_during_recover_leaves_the_hold(hass, tmp_path, gate):
    write_state(gate, CONSUMER_HOLD)
    before, ran = (gate / "gate.state").stat(), []
    coordination = _coordination(hass, gate)
    started, release = asyncio.Event(), asyncio.Event()

    async def recover():
        started.set()
        await release.wait()
        return True                         # the check itself was clean

    request = asyncio.create_task(_run(hass, gate, tmp_path, recover, ran, coordination))
    await asyncio.wait_for(started.wait(), 5)
    shutdown = asyncio.create_task(coordination.async_shutdown())   # sets _closing, then waits for the owner
    await asyncio.sleep(0)
    release.set()
    with pytest.raises(HomeAssistantError, match="shutting-down"):
        await request
    await shutdown
    assert not ran
    assert os.path.samestat(before, (gate / "gate.state").stat())


@pytest.mark.parametrize("fault", ["before-rename", "after-rename", "invalidate", "unfenced"])
async def test_failed_ready_write_after_a_clean_recover_is_fenced(hass, tmp_path, gate, monkeypatch, fault):
    write_state(gate, CONSUMER_HOLD)
    write, failed, ran = inbox_coordination._write_state, [], []

    def fail_ready(directory, state, **kwargs):
        if state == "ready":
            if fault != "before-rename":
                write(directory, state, **kwargs)
            failed.append(True)
            raise OSError(errno.EIO, "synthetic ready failure")
        if failed and fault == "invalidate":
            raise OSError(errno.EIO, "synthetic hold restoration failure")
        write(directory, state, **kwargs)

    monkeypatch.setattr(inbox_coordination, "_write_state", fail_ready)
    if fault == "unfenced":
        monkeypatch.setattr(inbox_coordination, "_fence", lambda *_args, **_kwargs: False)
    expected = "Stop all participants" if fault == "unfenced" else "Reconcile before retrying"
    with pytest.raises(inbox_coordination.FinalizationError, match=expected):
        await _run(hass, gate, tmp_path, AsyncMock(return_value=True), ran)
    assert not ran
    if fault == "invalidate":
        assert not (gate / "gate.state").exists()
    elif fault != "unfenced":
        assert (gate / "gate.state").read_bytes() == CONSUMER_HOLD
    else:
        with pytest.raises(HomeAssistantError, match="unfenced"):   # only finalize() records this
            await _run(hass, gate, tmp_path, AsyncMock(return_value=True), ran)


@pytest.mark.parametrize("state", ["producer-hold", "missing", "malformed", "wrong-mode", "ready"])
async def test_recover_runs_for_a_consumer_hold_only(hass, tmp_path, gate, state):
    if state == "missing":
        (gate / "gate.state").unlink()
    elif state != "ready":
        write_state(gate, PRODUCER_HOLD if state == "producer-hold" else b"something else\n")
        if state == "wrong-mode":
            write_state(gate, CONSUMER_HOLD)
            (gate / "gate.state").chmod(0o644)
    recover, ran = AsyncMock(return_value=True), []
    before = (gate / "gate.state").read_bytes() if state != "missing" else None
    if state == "ready":
        await _run(hass, gate, tmp_path, recover, ran)
    else:
        with pytest.raises(HomeAssistantError, match="producer-hold|unavailable"):
            await _run(hass, gate, tmp_path, recover, ran)
        assert not ran
    recover.assert_not_awaited()
    assert ((gate / "gate.state").read_bytes() if state != "missing" else None) == before
    assert state != "missing" or not (gate / "gate.state").exists()


async def test_busy_lock_refuses_before_recover(hass, tmp_path, gate):
    write_state(gate, CONSUMER_HOLD)
    recover = AsyncMock(return_value=True)
    async with external_lock(gate) as (_, outcome):
        assert outcome == b"locked"
        with pytest.raises(HomeAssistantError, match="busy"):
            await _run(hass, gate, tmp_path, recover, [])
        assert _coordination(hass, gate).state_hint() == "consumer-hold"   # no lock needed
    recover.assert_not_awaited()
    assert (gate / "gate.state").read_bytes() == CONSUMER_HOLD


def test_state_hint_reads_exact_words_only(hass, gate):
    coordination = _coordination(hass, gate)
    assert coordination.state_hint() == "ready"
    write_state(gate, b"frame-curator-coordination-v1 consumer-hold")   # no newline
    assert coordination.state_hint() is None
    (gate / "gate.state").unlink()
    assert coordination.state_hint() is None


@pytest.mark.parametrize("first", ["unconfirmed-save", "merge-leftover", "clean-skip", "kept-tag-file"])
async def test_unconfirmed_step_stops_the_batch(hass, tmp_path, gate, monkeypatch, caplog, first):
    _, api, inbox, library = await setup_actions(hass, tmp_path, gate, monkeypatch)
    originals = _inbox_batch(inbox, 3)
    save, write, discard, saves = api.async_add_local_art, curator._write_exclusive, curator._discard_private_file, []
    twin = library / "first.png"

    async def fail_first_save(**kwargs):
        saves.append(kwargs["file_path"])
        if len(saves) == 1:
            raise OSError(errno.EIO, "fixture database write failed")
        await save(**kwargs)

    def cut_first_copy(path, data, *args, **kwargs):
        write(path, data, *args, **kwargs)
        if path == library / "art-00.png":
            path.write_bytes(data[:20])     # the copy fails its check: a clean skip

    def keep_recovery(path):
        if not path.parent.name.startswith(".frame-curator-recovery-"):
            discard(path)

    if first in ("unconfirmed-save", "merge-leftover"):
        if first == "unconfirmed-save":
            monkeypatch.setattr(api, "async_add_local_art", fail_first_save)
        else:   # art-00.png is a duplicate of a registered photo, and its merge leaves the recovery folder
            twin.write_bytes(originals["art-00.png"])
            await save(str(twin), "", "", 4, 3, twin.stat().st_size)
            monkeypatch.setattr(curator, "_discard_private_file", keep_recovery)
        with pytest.raises(HomeAssistantError, match="Reconcile"):
            await call(hass, "process_inbox")
        if first == "unconfirmed-save":
            assert len(saves) == 1
            assert len(list(library.glob("*.png"))) <= 1 and not rows(api)
        else:
            assert rows(api) == {str(twin): ("winter", "")}
            assert list(inbox.glob(".frame-curator-recovery-*/art-00.png"))
        for name in ("art-01.png", "art-02.png"):
            assert (inbox / name).read_bytes() == originals[name]
            assert tags(inbox / name).read_text() == '{"tags":["winter"]}'
        assert "Photos left in the Inbox for the next run: 2" in caplog.text
        assert "shutting down" not in caplog.text
        assert (gate / "gate.state").read_bytes() == CONSUMER_HOLD
    elif first == "clean-skip":
        monkeypatch.setattr(curator, "_write_exclusive", cut_first_copy)
        await call(hass, "process_inbox")
        assert set(rows(api)) == {str(library / name) for name in ("art-01.png", "art-02.png")}
        assert (inbox / "art-00.png").read_bytes() == originals["art-00.png"]
        assert (gate / "gate.state").read_bytes() == READY
    else:   # an empty tag file is kept on purpose: no failed cleanup, the batch goes on
        tags(inbox / "art-00.png").write_bytes(b"")
        await call(hass, "process_inbox")
        assert set(rows(api)) == {str(library / name) for name in originals}
        assert tags(inbox / "art-00.png").read_bytes() == b""
        assert "Photos left in the Inbox" not in caplog.text
        assert (gate / "gate.state").read_bytes() == READY
