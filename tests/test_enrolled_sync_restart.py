"""Keep enrolled imports compatible with cold Primary admission."""

import os
import sqlite3
import sys
from contextlib import closing

import pytest
from homeassistant import bootstrap, loader
from homeassistant.auth import auth_manager_from_config
from homeassistant.config_entries import ConfigEntries, ConfigEntryState
from homeassistant.core import CoreState, HomeAssistant
from homeassistant.helpers import translation
from homeassistant.setup import async_setup_component
from PIL import Image

from custom_components.frame_curator import inbox_coordination as gate
from custom_components.frame_curator.curator import ContentCurator
from custom_components.frame_curator.primary_imports import EnrolledImports
from custom_components.frame_curator.primary_writer import WriterUncertain
from custom_components.frame_curator.roles import library_runtime
from tests.test_local_import import prepare
from tests.test_primary_writer import HOLD, READY, _entry, _generation, _import_image, _import_service, _load_enrolled
from tests.test_primary_writer import enrolled_fixture as enrolled_fixture

pytestmark = [
    pytest.mark.no_library,
    pytest.mark.skipif(sys.platform != "linux", reason="Linux ext4 and flock"),
]


async def _load_without_ai(hass, fixture):
    storage, entry, _, _ = fixture
    storage.options["ai_provider"] = "none"
    hass.config_entries.async_update_entry(entry, options={**entry.options, "ai_provider": "none"})
    await _load_enrolled(hass, fixture)


async def _restart(hass, storage, entry):
    """Unload the real entry and run normal setup in a fresh HA instance."""
    assert await hass.config_entries.async_unload(entry.entry_id)
    other = HomeAssistant(hass.config.config_dir)
    other.config.media_dirs = dict(hass.config.media_dirs)
    loader.async_setup(other)
    other.config_entries = ConfigEntries(other, {})
    restarted = None
    try:
        assert await bootstrap.async_load_base_functionality(other)
        other.auth = await auth_manager_from_config(other, [], [])
        await translation.async_load_integrations(other, {"homeassistant"})
        other.set_state(CoreState.running)
        assert await async_setup_component(other, "http", {})
        restarted = _entry(other, storage, enrolled=True)
        assert await other.config_entries.async_setup(restarted.entry_id)
        assert restarted.state is ConfigEntryState.LOADED
        assert library_runtime(other) is restarted.runtime_data
    finally:
        if restarted is not None and restarted.state is ConfigEntryState.LOADED:
            await other.config_entries.async_unload(restarted.entry_id)
        await other.async_stop(force=True)


async def test_sync_bad_untracked_entries_do_not_break_enrolled_cold_restart(hass, enrolled_fixture, tmp_path):
    storage, entry, _, _ = enrolled_fixture
    await _load_without_ai(hass, enrolled_fixture)
    linked, linked_tags = _import_image(storage.library, "linked.png")
    os.link(linked, tmp_path / "outside-link.png")
    backslash, backslash_tags = _import_image(storage.library, "literal\\name.png")
    valid, valid_tags = _import_image(storage.library, "fresh.png")

    await _import_service(hass, "sync_library")
    assert storage.state.read_bytes() == READY
    await _restart(hass, storage, entry)

    with closing(sqlite3.connect(storage.db)) as conn:
        assert set(conn.execute("SELECT name, file_path FROM local_art")) == {
            (name, str(storage.library / name)) for name in ("art.png", "known.png", "fresh.png")
        }
    assert linked.stat().st_nlink == 2
    assert linked_tags.is_file() and backslash.is_file() and backslash_tags.is_file()
    assert valid.is_file() and not valid_tags.exists()
    assert storage.generation.read_bytes() == _generation(8)


@pytest.mark.parametrize("entry_kind", ["linked", "backslash"])
@pytest.mark.parametrize("action", ["process_inbox", "reserved"])
async def test_enrolled_inbox_rejects_unsafe_source_before_registration(
    hass, enrolled_fixture, tmp_path, entry_kind, action,
):
    storage, entry, _, _ = enrolled_fixture
    await _load_without_ai(hass, enrolled_fixture)
    name = "linked.png" if entry_kind == "linked" else "literal\\name.png"
    source, tags = _import_image(storage.inbox, name)
    if entry_kind == "linked":
        os.link(source, tmp_path / "outside-link.png")
    if action == "reserved":
        outcome = await ContentCurator(hass, entry, None).async_process_reserved_inbox(
            {source.name: (source.lstat(), tags.lstat())},
        )
        assert outcome.status == "refused"
    else:
        await _import_service(hass, action)
    assert source.is_file() and tags.is_file()
    assert not (storage.library / name).exists()
    with closing(sqlite3.connect(storage.db)) as conn:
        assert conn.execute("SELECT 1 FROM local_art WHERE name = ?", (name,)).fetchone() is None
    assert storage.state.read_bytes() == READY
    assert storage.generation.read_bytes() == _generation(7)


@pytest.mark.parametrize("wrong_mount", ["image", "sidecar"])
async def test_reserved_refuses_per_file_mount_mismatch_before_begin(hass, enrolled_fixture, monkeypatch, wrong_mount):
    storage, entry, _, _ = enrolled_fixture
    await _load_without_ai(hass, enrolled_fixture)
    image, tags = _import_image(storage.inbox, "mounted.png")
    mismatch = (image if wrong_mount == "image" else tags).lstat()
    get_mount = gate._mount_id
    writer = entry.runtime_data.primary.writer
    begin = writer.storage._begin
    generations = []

    def mount_for_file(fd):
        actual = get_mount(fd)
        return str(int(actual) + 1) if os.path.samestat(os.fstat(fd), mismatch) else actual

    def record_begin(directory, counter):
        generations.append(counter)
        begin(directory, counter)

    monkeypatch.setattr(gate, "_mount_id", mount_for_file)
    monkeypatch.setattr(writer.storage, "_begin", record_begin)
    before = storage.state.read_bytes(), storage.generation.read_bytes(), storage.db.read_bytes()

    outcome = await ContentCurator(hass, entry, None).async_process_reserved_inbox(
        {image.name: (image.lstat(), tags.lstat())},
    )
    assert outcome.status == "refused"
    assert [(file.source_name, file.status) for file in outcome.files] == [(image.name, "refused")]
    assert not generations
    assert (storage.state.read_bytes(), storage.generation.read_bytes(), storage.db.read_bytes()) == before
    assert image.is_file() and tags.is_file()
    assert not (storage.library / image.name).exists()


@pytest.mark.parametrize("action", ["process_inbox", "sync_library", "reserved"])
async def test_enrolled_import_holds_if_destination_becomes_linked_before_release(
    hass, enrolled_fixture, tmp_path, monkeypatch, action,
):
    storage, entry, _, _ = enrolled_fixture
    await _load_without_ai(hass, enrolled_fixture)
    root = storage.library if action == "sync_library" else storage.inbox
    image, tags = _import_image(root, "late-link.png")
    register = EnrolledImports._register

    def link_after_registration(self, *args, **kwargs):
        saved = register(self, *args, **kwargs)
        assert saved is not None
        os.link(saved.path, tmp_path / "late-outside-link.png")
        return saved

    monkeypatch.setattr(EnrolledImports, "_register", link_after_registration)
    if action == "reserved":
        outcome = await ContentCurator(hass, entry, None).async_process_reserved_inbox(
            {image.name: (image.lstat(), tags.lstat())},
        )
        assert outcome.status == "uncertain"
        assert outcome.files[0].status == "unknown"
    else:
        with pytest.raises(WriterUncertain, match="reconcile"):
            await _import_service(hass, action)
    assert (storage.library / image.name).stat().st_nlink == 2
    assert storage.state.read_bytes() == HOLD
    assert storage.generation.read_bytes() == _generation(8)


@pytest.mark.parametrize("action", ["process_inbox", "sync_library", "reserved"])
async def test_enrolled_import_rechecks_link_count_inside_finalization(
    hass, enrolled_fixture, tmp_path, monkeypatch, action,
):
    storage, entry, _, _ = enrolled_fixture
    await _load_without_ai(hass, enrolled_fixture)
    root = storage.library if action == "sync_library" else storage.inbox
    image, tags = _import_image(root, "linked-at-finalization.png")
    destination = storage.library / image.name
    writer = entry.runtime_data.primary.writer
    finish = writer.storage._finish

    def link_then_finish(*args, **kwargs):
        assert storage.state.read_bytes() == HOLD
        assert storage.generation.read_bytes() == _generation(8)
        assert destination.stat().st_nlink == 1
        os.link(destination, tmp_path / "link-created-after-verification.png")
        return finish(*args, **kwargs)

    monkeypatch.setattr(writer.storage, "_finish", link_then_finish)
    if action == "reserved":
        outcome = await ContentCurator(hass, entry, None).async_process_reserved_inbox(
            {image.name: (image.lstat(), tags.lstat())},
        )
        assert outcome.status == "uncertain"
        assert outcome.files[0].status == "unknown"
    else:
        with pytest.raises(WriterUncertain, match="reconcile"):
            await _import_service(hass, action)
    assert destination.stat().st_nlink == 2
    assert storage.state.read_bytes() == HOLD
    assert storage.generation.read_bytes() == _generation(8)


async def test_reserved_verify_rechecks_committed_proof_after_late_link_and_inbox_entry(
    hass, enrolled_fixture, tmp_path, monkeypatch,
):
    from custom_components.frame_curator.reserved_inbox import _ReservedInbox

    storage, entry, _, _ = enrolled_fixture
    await _load_without_ai(hass, enrolled_fixture)
    linked, linked_tags = _import_image(storage.inbox, "a-linked.png")
    intact, intact_tags = _import_image(storage.inbox, "z-intact.png")
    Image.new("RGB", (9, 13), "orange").save(intact)
    inventory = {
        linked.name: (linked.lstat(), linked_tags.lstat()),
        intact.name: (intact.lstat(), intact_tags.lstat()),
    }
    destination = storage.library / linked.name
    verify = _ReservedInbox._verify

    def add_faults_then_verify(self):
        assert storage.state.read_bytes() == HOLD
        assert destination.stat().st_nlink == 1
        assert (storage.library / intact.name).is_file()
        os.link(destination, tmp_path / "late-verification-link.png")
        _import_image(storage.inbox, "unexpected.png", sidecar=False)
        verify(self)

    monkeypatch.setattr(_ReservedInbox, "_verify", add_faults_then_verify)
    result = await ContentCurator(hass, entry, None).async_process_reserved_inbox(inventory)

    assert result.status == "uncertain"
    assert storage.state.read_bytes() == HOLD
    assert storage.generation.read_bytes() == _generation(8)
    assert destination.stat().st_nlink == 2
    assert (storage.inbox / "unexpected.png").is_file()
    unknown, committed = result.files
    assert (unknown.source_name, unknown.status, unknown.reason) == (linked.name, "unknown", "readback_failed")
    assert unknown.library_name is None
    assert unknown.library_version is None
    assert unknown.row_revision is None
    assert not unknown.specified_tags
    assert (committed.source_name, committed.status, committed.library_name) == (
        intact.name, "committed", intact.name,
    )
    assert committed.library_version.st_ino == (storage.library / intact.name).stat().st_ino


async def test_cold_admission_refuses_folded_lookup_without_exact_registered_entry(
    hass, enrolled_fixture, monkeypatch,
):
    storage, entry, real_file, _ = enrolled_fixture
    stored_name = "ART.png"
    with closing(sqlite3.connect(storage.db)) as conn, conn:
        conn.execute("INSERT INTO local_art(name, file_path) VALUES (?, ?)", (
            stored_name, str(storage.library / stored_name),
        ))
    library = storage.library.stat()
    original_open = os.open

    def casefolded_open(path, flags, mode=0o777, *, dir_fd=None):
        if path == stored_name and dir_fd is not None and os.path.samestat(os.fstat(dir_fd), library):
            path = real_file.name
        return original_open(path, flags, mode, dir_fd=dir_fd)

    monkeypatch.setattr(os, "open", casefolded_open)
    root = os.open(storage.library, os.O_RDONLY | os.O_DIRECTORY)
    try:
        test_fd = os.open(stored_name, os.O_PATH | os.O_NOFOLLOW, dir_fd=root)
        try:
            assert os.path.samestat(os.fstat(test_fd), real_file.stat())
        finally:
            os.close(test_fd)
        assert stored_name not in os.listdir(root)
    finally:
        os.close(root)

    assert not await hass.config_entries.async_setup(entry.entry_id)
    assert entry.state is ConfigEntryState.SETUP_RETRY
    assert library_runtime(hass) is None
    assert storage.state.read_bytes() == READY
    assert storage.generation.read_bytes() == _generation(7)


async def test_legacy_sync_accepts_previous_filename_and_link_shapes(hass, tmp_path):
    curator, api, _, library = await prepare(hass, tmp_path)
    linked, _ = _import_image(library, "linked.png")
    os.link(linked, tmp_path / "other-link.png")
    backslash, _ = _import_image(library, "literal\\name.png")
    summary = await curator.async_sync_library()
    assert summary["added"] == 2
    assert set(await api.async_get_local_art_paths()) == {str(path) for path in (linked, backslash)}
