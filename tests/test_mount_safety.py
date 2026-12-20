"""Mount isolation and SQLite lock safety through the enrolled entry points."""

import io
import json
import os
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest
from homeassistant.const import EVENT_HOMEASSISTANT_STARTED
from homeassistant.helpers.start import async_at_started
from PIL import Image

from custom_components.frame_curator import inbox_coordination as gate
from custom_components.frame_curator import library_runtime, thumbs
from custom_components.frame_curator.const import AI_PROVIDER_NONE, CONF_AI_PROVIDER
from custom_components.frame_curator.mountinfo import backing_path, mount_views
from custom_components.frame_curator.primary_metadata import read_media_row
from tests.test_export import _advance
from tests.test_export import export_clock as export_clock
from tests.test_primary_recovery import _load_recovery
from tests.test_primary_writer import READY, _generation, _pin, _sqlite_can_begin_exclusive_elsewhere
from tests.test_primary_writer import enrolled_fixture as enrolled_fixture
from tests.test_primary_writer import enrolled_service as enrolled_service
from tests.test_primary_writer import pytestmark as pytestmark

_MOUNTINFO = "/proc/self/mountinfo"


def _mountinfo(monkeypatch, data):
    """Supply kernel-format records while leaving real file descriptors alone."""
    builtin_open = open

    def open_file(path, mode="r", *args, **kwargs):
        if path != _MOUNTINFO:
            return builtin_open(path, mode, *args, **kwargs)
        if "b" in mode:
            return io.BytesIO(data)
        return io.TextIOWrapper(
            io.BytesIO(data), encoding=kwargs.get("encoding", "ascii"), errors=kwargs.get("errors", "strict"),
        )

    monkeypatch.setattr("builtins.open", open_file)


@pytest.mark.parametrize("kind", ["export", "restore", "library"])
async def test_thumbnail_request_refuses_alternate_mount_under_protected_root(
    hass, enrolled_fixture, tmp_path, hass_client_no_auth, monkeypatch, kind,
):
    storage, entry, _, token = enrolled_fixture
    _, export, restore, _ = await _load_recovery(hass, enrolled_fixture, tmp_path)
    target = Path(entry.runtime_data.primary.thumbs_dir)
    target.mkdir(mode=0o700)
    alternate = {"export": export / "subdir", "restore": restore / "alias", "library": storage.library / "alias"}[kind]
    alternate.mkdir()
    mount_id = str(_pin(target)[0])
    device, root = backing_path(mount_views(), mount_id, target)
    data = Path(_MOUNTINFO).read_bytes()
    entry_fields = [b"999999900", mount_id.encode("ascii"), device, os.fsencode(root), os.fsencode(alternate)]
    data += b" ".join(entry_fields) + b" rw - ext4 /dev/fixture rw\n"
    _mountinfo(monkeypatch, data)

    http = await hass_client_no_auth()
    response = await http.get(
        "/api/frame_curator/share/thumb/known.png", headers={"Authorization": f"Bearer {token}"},
    )
    assert response.status == 503
    assert not list(target.iterdir())
    assert not list(alternate.iterdir())
    assert storage.generation.read_bytes() == _generation(7)
    assert storage.state.read_bytes() == READY


async def test_aliased_thumbnail_refusal_preserves_same_process_sqlite_lock(
    hass, enrolled_service, hass_client_no_auth,
):
    storage, entry, _, token = enrolled_service
    primary = entry.runtime_data.primary
    directory = Path(primary.thumbs_dir)
    directory.mkdir(mode=0o700)
    media = await hass.async_add_executor_job(read_media_row, primary, "known.png")
    assert media is not None
    alias = directory / thumbs._thumb_name(primary, media)
    http = await hass_client_no_auth()
    with closing(sqlite3.connect(storage.db)) as reader:
        reader.execute("BEGIN")
        assert reader.execute("SELECT count(*) FROM local_art").fetchone() == (2,)
        assert not _sqlite_can_begin_exclusive_elsewhere(storage.db)
        alias.hardlink_to(storage.db)
        response = await http.get(
            "/api/frame_curator/share/thumb/known.png", headers={"Authorization": f"Bearer {token}"},
        )
        assert response.status == 503
        assert reader.in_transaction
        assert not _sqlite_can_begin_exclusive_elsewhere(storage.db)
    assert _sqlite_can_begin_exclusive_elsewhere(storage.db)
    assert alias.samefile(storage.db)
    assert storage.generation.read_bytes() == _generation(7)
    assert storage.state.read_bytes() == READY


def test_local_mount_keeps_control_bytes_in_selected_record(monkeypatch):
    _mountinfo(monkeypatch, b"82 1 8:48 /root\vpart /fotos\rpart rw - ext4 /dev/fixture rw\n")
    monkeypatch.setattr(gate, "_mount_id", lambda _: "82")
    assert gate._require_local_mount(0) == "82"


def test_local_mount_ignores_unrelated_carriage_return_even_before_matching_id(monkeypatch):
    _mountinfo(monkeypatch, (
        b"84 1 8:48 / /another\r82 rw - ext4 /dev/fixture rw\n"
        b"82 1 8:49 / /actual rw - xfs /dev/other rw\n"
    ))
    monkeypatch.setattr(gate, "_mount_id", lambda _: "82")
    with pytest.raises(gate.CoordinationBlocked, match="unavailable"):
        gate._require_local_mount(0)


def test_local_mount_streams_large_tables_and_stops_at_requested_id(monkeypatch):
    consumed = 0

    class MountStream:
        def __enter__(self):
            return self

        def __exit__(self, *_):
            pass

        def __iter__(self):
            nonlocal consumed
            for number in range(1, 10_002):
                consumed += 1
                row = f"{number} 1 8:48 / /fixture/{number} rw - ext4 /dev/fixture rw\n"
                yield row.encode("ascii") if binary else row
            pytest.fail("Mount lookup read beyond the requested record")

    def stream(path, mode="r", **_):
        nonlocal binary
        assert path == _MOUNTINFO
        binary = "b" in mode
        return MountStream()

    binary = False
    with monkeypatch.context() as patch:
        patch.setattr("builtins.open", stream)
        patch.setattr(gate, "_mount_id", lambda _: "10001")
        assert gate._require_local_mount(0) == "10001"
    assert consumed == 10_001


async def test_enrolled_startup_runs_real_thumbnail_backfill_and_pinned_export(
    hass, export_clock, enrolled_fixture, tmp_path, monkeypatch,
):
    storage, entry, _, _ = enrolled_fixture
    thumb_dir = tmp_path / "thumbs"
    thumb_dir.mkdir(mode=0o700)
    assert hass.config_entries.async_update_entry(entry, options={
        **entry.options, "thumbs_dir": str(thumb_dir), CONF_AI_PROVIDER: AI_PROVIDER_NONE,
    })
    monkeypatch.setattr(library_runtime, "async_at_started", async_at_started)
    mount_id = str(_pin(storage.gate)[0]).encode("ascii")
    rows = Path(_MOUNTINFO).read_bytes().split(b"\n")
    for index, row in enumerate(rows):
        if row.startswith(mount_id + b" "):
            parts = row.split(b" ", 5)
            parts[3] = b"/offline\vroot\rfixture"
            rows[index] = b" ".join(parts)
            break
    else:
        pytest.fail("Fixture's ext4 record was not found")
    _mountinfo(monkeypatch, b"\n".join(rows))

    _, export_dir, _, _ = await _load_recovery(hass, enrolled_fixture, tmp_path)
    hass.bus.async_fire(EVENT_HOMEASSISTANT_STARTED)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert not list(export_dir.iterdir())
    rendered = sorted(thumb_dir.iterdir())
    assert len(rendered) == 2
    for path in rendered:
        with Image.open(path) as jpeg:
            assert jpeg.format == "JPEG"
            assert jpeg.size == (8, 11)
    assert entry.runtime_data.focus.status.state == "disabled"
    assert storage.generation.read_bytes() == _generation(10)
    await _advance(hass, export_clock, 31)
    backup = json.loads((export_dir / "library.json").read_bytes())
    assert sorted(row["name"] for row in backup["rows"] if row["sha256"]) == ["art.png", "known.png"]
    assert storage.generation.read_bytes() == _generation(11)
    assert storage.state.read_bytes() == READY
    assert not storage.replica.exists()
