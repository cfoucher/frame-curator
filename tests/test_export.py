"""Flat JSON export of the library, restore from it, and the export scheduler."""

from __future__ import annotations

import asyncio
import json
import sqlite3
import threading
import time
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import event as ha_event
from homeassistant.helpers import issue_registry as ir
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util

from custom_components.frame_curator import async_setup, replica
from custom_components.frame_curator.api import SamsungFrameClient
from custom_components.frame_curator.const import (
    CONF_KIND,
    CONF_ROLE,
    DOMAIN,
    KIND_LIBRARY,
    ROLE_CLIENT,
)
from custom_components.frame_curator.export import (
    ExportFormatError,
    ExportScheduler,
    ExportShrunk,
    read_export,
    restore_export,
    sample_diff,
    write_export,
)
from custom_components.frame_curator.library_db import (
    changes_since,
    current_epoch,
    ensure_revision_schema,
    max_revision,
    prepare_library_database,
)
from custom_components.frame_curator.library_runtime import LibraryRuntime, _async_teardown
from custom_components.frame_curator.migration import migrate_frame_data
from custom_components.frame_curator.share_api import (
    SHARE_CONTEXT_KEY,
    URL_PREFIX,
    ShareContext,
    register_share_views,
)
from custom_components.frame_curator.share_auth import new_key
from tests.ha_helpers import MockConfigEntry, async_fire_time_changed

NOW = datetime(2026, 12, 1, 3, 30, tzinfo=UTC)
_TAG_ORIGIN_FIELDS = ("specified_tags", "ai_tags", "ai_tagged_at")


def _make_db(path: Path, library_dir: str, count: int = 3) -> None:
    prepare_library_database(str(path))
    with closing(sqlite3.connect(path)) as conn, conn:
        for i in range(count):
            conn.execute(
                "INSERT INTO local_art (file_path, tags, description, processed_at,"
                " width, height, file_size, sha256) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    f"{library_dir}/img{i}.jpg",
                    f"tag{i},nature",
                    f"Description {i}",
                    f"2026-11-0{i + 1} 10:00:00",
                    3840,
                    2160,
                    1000 + i,
                    f"{i:064x}",
                ),
            )


def _rows(path: Path) -> list[dict]:
    with closing(sqlite3.connect(path)) as conn:
        return changes_since(conn, None, None).rows


def test_export_and_restore_preserve_tag_suppression(tmp_path):
    from custom_components.frame_curator.library_db import update_specified_tags

    db = tmp_path / "library.db"
    _make_db(db, "/media/library")
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.row_factory = sqlite3.Row
        conn.execute("UPDATE local_art SET ai_tags='nature,forest' WHERE name='img0.jpg'")
        row = conn.execute("SELECT rowid, * FROM local_art WHERE name='img0.jpg'").fetchone()
        assert update_specified_tags(conn, row, [], ["nature"])
    exported = write_export(str(db), tmp_path / "exports", NOW)
    restored = tmp_path / "restored.db"
    restore_export(exported, restored, "/media/library")
    with closing(sqlite3.connect(restored)) as conn:
        assert conn.execute(
            "SELECT tags, ai_tags, suppressed_tags FROM local_art WHERE name='img0.jpg'"
        ).fetchone() == ("forest", "nature,forest", "nature")


def test_export_round_trip_restore_matches(tmp_path):
    library_dir = str(tmp_path / "FrameArt" / "library")
    db = tmp_path / "art_library.db"
    _make_db(db, library_dir)
    export_dir = tmp_path / "FrameArt" / ".export"  # created on demand

    written = write_export(str(db), export_dir, NOW)

    assert written == export_dir / "library.json"
    data = json.loads(written.read_text(encoding="utf-8"))
    with closing(sqlite3.connect(db)) as conn:
        assert data["epoch"] == current_epoch(conn)
        assert data["revision"] == max_revision(conn)
    assert data["format"] == 2
    assert datetime.fromisoformat(data["generated"]) == NOW
    shared_rows = [
        {k: v for k, v in row.items() if k not in (*_TAG_ORIGIN_FIELDS, "legacy_playlist_marker", "suppressed_tags")}
        for row in data["rows"]
    ]
    assert shared_rows == _rows(db)
    assert len(data["rows"]) == 3
    dated = export_dir / "library-20261201.json"
    assert json.loads(dated.read_text(encoding="utf-8")) == data
    assert not list(export_dir.glob("*.part"))

    target = tmp_path / "check" / "restore-check.db"
    result = restore_export(written, target, library_dir)

    assert result == {"rows": 3, "target_rows": 3, "sample_diff": []}
    rebuilt = _rows(target)
    strip = [{k: v for k, v in row.items() if k != "revision"} for row in rebuilt]
    assert strip == [{k: v for k, v in row.items() if k != "revision"} for row in shared_rows]
    with closing(sqlite3.connect(target)) as conn:
        paths = sorted(row[0] for row in conn.execute("SELECT file_path FROM local_art"))
    assert paths == [f"{library_dir}/img{i}.jpg" for i in range(3)]

    # The diff reports what differs, capped at 20 entries.
    other = [dict(row) for row in data["rows"]]
    other[0]["tags"] = "changed"
    del other[2]
    diff = sample_diff(data["rows"], other)
    assert {"name": "img0.jpg", "field": "tags", "export": "tag0,nature", "target": "changed"} in diff
    assert {"name": "img2.jpg", "field": "row", "export": "present", "target": "missing"} in diff
    many = [{**row, "name": f"n{i}"} for i, row in enumerate(data["rows"] * 10)]
    assert len(sample_diff(many, [])) == 20

    # A name that is a path never reaches file_path.
    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps({**data, "rows": [{**data["rows"][0], "name": "../evil.jpg"}]}))
    with pytest.raises(ValueError, match="malformed"):
        restore_export(bad, tmp_path / "bad.db", library_dir)


def _make_split_db(path: Path, library_dir: str) -> None:
    prepare_library_database(str(path))
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.execute(
            "INSERT INTO local_art "
            "(file_path, tags, specified_tags, ai_tags, ai_tagged_at, processed_at) "
            "VALUES (?, 'blue,source', 'source', 'blue', "
            "'2026-11-01T10:00:00+00:00', '2026-11-01 10:00:00.010')",
            (f"{library_dir}/art.jpg",),
        )


def test_restore_split_roundtrip(tmp_path):
    library_dir = str(tmp_path / "library")
    db = tmp_path / "art_library.db"
    _make_split_db(db, library_dir)
    source = write_export(str(db), tmp_path / ".export", NOW)
    row = _load(source)["rows"][0]
    assert (row["tags"], *(row.get(field) for field in _TAG_ORIGIN_FIELDS)) == (
        "blue,source", "source", "blue", "2026-11-01T10:00:00+00:00"
    )
    assert row["processed_at"] == "2026-11-01 10:00:00.010"

    target = tmp_path / "restore.db"
    replacement = tmp_path / "replace.db"
    _make_db(replacement, library_dir)
    result = restore_export(source, target, library_dir, live_db=replacement)

    assert result == {"rows": 1, "target_rows": 1, "sample_diff": []}
    for restored in (target, replacement):
        with closing(sqlite3.connect(restored)) as conn:
            assert conn.execute(
                "SELECT tags, specified_tags, ai_tags, ai_tagged_at, processed_at FROM local_art"
            ).fetchall() == [
                ("blue,source", "source", "blue", "2026-11-01T10:00:00+00:00", "2026-11-01 10:00:00.010")
            ]


def test_restore_legacy(tmp_path, freezer):
    freezer.move_to(NOW)
    source = tmp_path / "legacy.json"
    source.write_text(
        json.dumps(
            {
                "format": 1,
                "rows": [
                    {
                        "name": "art.jpg",
                        "tags": " Blue,écru,Blue ",
                        "processed_at": "2026-11-01 10:00:00",
                    },
                    {"name": "fallback.jpg", "tags": "blue"},
                    {"name": "described.jpg", "tags": "", "description": "A picture"},
                    {"name": "empty.jpg", "tags": ""},
                    {"name": "null.jpg", "tags": None},
                    {"name": "marker.jpg", "tags": "current rotation"},
                ],
            }
        ),
        encoding="utf-8",
    )
    target = tmp_path / "restore.db"

    result = restore_export(source, target, str(tmp_path / "library"))

    assert result == {"rows": 6, "target_rows": 6, "sample_diff": []}
    with closing(sqlite3.connect(target)) as conn:
        assert conn.execute(
            "SELECT name, tags, specified_tags, ai_tags, ai_tagged_at "
            "FROM local_art ORDER BY name"
        ).fetchall() == [
            ("art.jpg", " Blue,écru,Blue ", "", " Blue,écru,Blue ", "2026-11-01 10:00:00"),
            ("described.jpg", "", "", "", "2026-12-01T03:30:00"),
            ("empty.jpg", "", "", "", None),
            ("fallback.jpg", "blue", "", "blue", "2026-12-01T03:30:00"),
            ("marker.jpg", "current rotation", "", "current rotation", None),
            ("null.jpg", None, "", "", None),
        ]
    exported = write_export(str(target), tmp_path / ".export", NOW)
    assert next(row for row in read_export(exported)["rows"] if row["name"] == "null.jpg")[
        "tags"
    ] is None
    roundtrip = tmp_path / "roundtrip.db"
    assert restore_export(exported, roundtrip, str(tmp_path / "library"))["sample_diff"] == []
    migration = migrate_frame_data(
        str(tmp_path / "frame.db"), str(roundtrip), rule=None, current_content_id=None,
    )
    assert migration.markers == ["marker.jpg"]
    assert migration.report.stripped == 1
    assert next(row for row in _rows(roundtrip) if row["name"] == "marker.jpg")["tags"] == ""


def test_restore_split_backup_preserves_ai_tag_with_legacy_marker_spelling(tmp_path):
    source = tmp_path / "split.json"
    source.write_text(json.dumps({
        "format": 2,
        "rows": [{
            "name": "modern.jpg",
            "tags": "current rotation",
            "specified_tags": "",
            "ai_tags": "current rotation",
            "ai_tagged_at": "2026-11-01T10:00:00",
        }],
    }))
    restored = tmp_path / "restored.db"
    assert restore_export(source, restored, str(tmp_path / "library"))["sample_diff"] == []

    result = migrate_frame_data(
        str(tmp_path / "frame.db"), str(restored), rule=None, current_content_id=None,
    )

    assert result.markers == []
    assert result.report.stripped == 0
    assert _rows(restored)[0]["tags"] == "current rotation"


@pytest.mark.parametrize("processed_at", ["not-a-date", "42", 42, "20261101"])
def test_restore_legacy_invalid_processed_at_uses_restore_time(tmp_path, freezer, processed_at):
    freezer.move_to(NOW)
    source = tmp_path / "legacy.json"
    source.write_text(json.dumps(
        {"format": 1, "rows": [{"name": "art.jpg", "tags": "blue", "processed_at": processed_at}]}
    ))
    library_dir = str(tmp_path / "library")
    target = tmp_path / "restore.db"

    assert restore_export(source, target, library_dir)["sample_diff"] == []
    exported = write_export(str(target), tmp_path / ".export", NOW)
    row = read_export(exported)["rows"][0]
    assert row["processed_at"] is None
    assert row["ai_tagged_at"] == "2026-12-01T03:30:00"
    assert restore_export(exported, tmp_path / "roundtrip.db", library_dir)["sample_diff"] == []


def test_export_after_schema_upgrade_with_invalid_processed_at(tmp_path, freezer):
    freezer.move_to(NOW)
    db = tmp_path / "art_library.db"
    library_dir = tmp_path / "library"
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute(
            "CREATE TABLE local_art (file_path TEXT PRIMARY KEY, tags TEXT, description TEXT, "
            "processed_at TIMESTAMP, width INTEGER, height INTEGER, file_size INTEGER)"
        )
        ensure_revision_schema(conn)
        conn.execute(
            "INSERT INTO local_art (file_path, tags, processed_at) VALUES (?, 'blue', '42')",
            (str(library_dir / "art.jpg"),),
        )
    before = _rows(db)

    prepare_library_database(str(db))
    exported = write_export(str(db), tmp_path / ".export", NOW)

    assert _rows(db) == before
    row = read_export(exported)["rows"][0]
    assert row["processed_at"] is None
    assert row["ai_tagged_at"] == "2026-12-01T03:30:00"
    assert restore_export(exported, tmp_path / "roundtrip.db", str(library_dir))["sample_diff"] == []


async def test_export_private_fields(hass, hass_client_no_auth, tmp_path):
    library_dir = str(tmp_path / "library")
    db = tmp_path / "art_library.db"
    _make_split_db(db, library_dir)
    source = write_export(str(db), tmp_path / ".export", NOW)
    exported = _load(source)["rows"][0]
    assert set(_TAG_ORIGIN_FIELDS) <= exported.keys()

    assert await async_setup_component(hass, "http", {})
    key, client_key = new_key("test")
    hass.data.setdefault(DOMAIN, {})[SHARE_CONTEXT_KEY] = ShareContext(
        db_path=str(db), library_dir=library_dir, thumbs_dir=str(tmp_path), keys=[client_key]
    )
    register_share_views(hass)
    client = await hass_client_no_auth()
    response = await client.get(f"{URL_PREFIX}/library", headers={"Authorization": f"Bearer {key}"})
    assert response.status == 200
    payload = await response.json()
    shared = payload["rows"][0]
    assert shared["tags"] == "blue,source"
    assert set(_TAG_ORIGIN_FIELDS).isdisjoint(shared)

    with closing(sqlite3.connect(":memory:")) as conn:
        replica.ensure_replica_schema(conn)
        replica.apply_changes(conn, payload)
        assert replica.all_rows(conn) == [shared]
        assert set(_TAG_ORIGIN_FIELDS).isdisjoint(
            col[1] for col in conn.execute("PRAGMA table_info(replica)")
        )


@pytest.mark.parametrize(
    ("version", "override"),
    [
        (1, {"tags": ["blue"]}),
        (1, {"description": 42}),
        (1, {"processed_at": True}),
        (2, {"specified_tags": ["source"]}),
        (2, {"ai_tags": None}),
        (2, {"ai_tags": "\ud800"}),
        (2, {"ai_tagged_at": 42}),
        (2, {"ai_tagged_at": "42"}),
        (2, {"ai_tagged_at": "20261101"}),
        (2, {"ai_tagged_at": "not-a-date"}),
        (2, {"ai_tagged_at": "2026-02-30T10:00:00"}),
        (2, {"processed_at": "not-a-date"}),
    ],
)
def test_restore_rejects_malformed_tag_fields(tmp_path, version, override):
    row = {"name": "art.jpg", "tags": "blue"}
    if version == 2:
        row.update(specified_tags="", ai_tags="blue", ai_tagged_at=None)
    source = tmp_path / "library.json"
    source.write_text(json.dumps({"format": version, "rows": [{**row, **override}]}))
    target = tmp_path / "restore.db"

    with pytest.raises(ExportFormatError, match="malformed tag fields"):
        restore_export(source, target, str(tmp_path / "library"))

    assert not target.exists()
    assert not target.with_suffix(".db.part").exists()


@pytest.mark.parametrize(
    ("version", "field"),
    [(1, "tags"), (2, "tags"), (2, "specified_tags"), (2, "ai_tags"), (2, "ai_tagged_at")],
)
def test_restore_rejects_missing_tag_field(tmp_path, version, field):
    row = {"name": "art.jpg", "tags": ""}
    if version == 2:
        row.update(specified_tags="", ai_tags="", ai_tagged_at=None)
    del row[field]
    source = tmp_path / "library.json"
    source.write_text(json.dumps({"format": version, "rows": [row]}))

    with pytest.raises(ExportFormatError, match="malformed tag fields"):
        restore_export(source, tmp_path / "restore.db", str(tmp_path / "library"))


@pytest.mark.parametrize(
    ("field", "before", "after"),
    [
        ("specified_tags", "source", ""),
        ("ai_tags", "blue", ""),
        ("ai_tagged_at", None, "2026-11-01T10:00:00"),
    ],
)
def test_restore_diff_reports_tag_origins(field, before, after):
    assert sample_diff(
        [{"name": "art.jpg", field: before}], [{"name": "art.jpg", field: after}]
    ) == [{"name": "art.jpg", "field": field, "export": before, "target": after}]


@pytest.mark.parametrize("shrank", [False, True])
def test_export_upgrades_over_legacy_backup(tmp_path, shrank):
    db = tmp_path / "art_library.db"
    _make_db(db, str(tmp_path / "library"))
    export_dir = tmp_path / ".export"
    export_dir.mkdir()
    latest = export_dir / "library.json"
    dated = export_dir / "library-20261201.json"
    legacy = json.dumps({"format": 1, "rows": _rows(db)})
    latest.write_text(legacy)
    dated.write_text(legacy)

    if shrank:
        _delete_rows(db, 1)
        with pytest.raises(ExportShrunk) as caught:
            write_export(str(db), export_dir, NOW)
        assert caught.value.previous_rows == 3
        assert latest.read_text() == dated.read_text() == legacy
        assert _load(caught.value.side_path)["format"] == 2
        write_export(str(db), export_dir, NOW, accept_shrink=True)
        assert dated.read_text() == legacy
    else:
        write_export(str(db), export_dir, NOW)
        assert _load(dated)["format"] == 2

    assert _load(latest)["format"] == 2


def test_export_retention_30(tmp_path):
    db = tmp_path / "art_library.db"
    _make_db(db, "/media/FrameArt/library", count=1)
    export_dir = tmp_path / ".export"
    export_dir.mkdir()
    (export_dir / "unrelated.json").write_text("{}")

    for day in range(35):
        write_export(str(db), export_dir, NOW + timedelta(days=day))
    # A second write the same day replaces that day's copy.
    write_export(str(db), export_dir, NOW + timedelta(days=34, hours=5))

    dated = sorted(p.name for p in export_dir.glob("library-*.json"))
    assert len(dated) == 30
    assert dated[0] == (NOW + timedelta(days=5)).strftime("library-%Y%m%d.json")
    assert dated[-1] == (NOW + timedelta(days=34)).strftime("library-%Y%m%d.json")
    latest = json.loads((export_dir / "library.json").read_text(encoding="utf-8"))
    assert datetime.fromisoformat(latest["generated"]) == NOW + timedelta(days=34, hours=5)
    assert (export_dir / "unrelated.json").exists()
    assert not list(export_dir.glob("*.part"))


def test_accepted_export_with_fewer_tagged_rows_keeps_dated_copy(tmp_path):
    db = tmp_path / "art_library.db"
    _make_db(db, str(tmp_path / "library"))
    export_dir = tmp_path / "export"
    write_export(str(db), export_dir, NOW)
    dated = export_dir / "library-20261201.json"
    original = dated.read_bytes()

    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute("UPDATE local_art SET tags = '', ai_tags = '', specified_tags = ''")
    latest = write_export(str(db), export_dir, NOW + timedelta(hours=1), accept_shrink=True)

    assert len(read_export(latest)["rows"]) == 3
    assert not any(row["tags"] for row in read_export(latest)["rows"])
    assert dated.read_bytes() == original


def _install_primary(hass, tmp_path, count: int = 3):
    config = tmp_path / "config"
    config.mkdir()
    hass.config.config_dir = str(config)
    library_dir = str(config / "FrameArt" / "library")
    db = config / "frame_curator" / "art_library.db"
    db.parent.mkdir()
    _make_db(db, library_dir, count)
    export_dir = config / "FrameArt" / ".export"
    runtime = hass.data[DOMAIN]["library_runtime"]
    runtime.primary = SimpleNamespace(
        db_path=str(db), library_dir=library_dir, inbox_dir=str(config / "FrameArt" / "inbox"), export_dir=str(export_dir)
    )
    return db, export_dir, library_dir


async def test_restore_replace_rotates_epoch(hass, tmp_path):
    db, export_dir, library_dir = _install_primary(hass, tmp_path)
    hass.http = MagicMock(async_register_static_paths=AsyncMock())
    assert await async_setup(hass, {})
    await hass.async_add_executor_job(write_export, str(db), export_dir, NOW)
    exported = _rows(db)
    with closing(sqlite3.connect(db)) as conn, conn:
        old_epoch = current_epoch(conn)
        old_revision = max_revision(conn)
        conn.execute("DELETE FROM local_art WHERE name = 'img1.jpg'")
        conn.execute("UPDATE local_art SET tags = 'lost' WHERE name = 'img0.jpg'")

    # A custom check leaves the live DB alone. Live restore needs a fresh
    # check name or the reusable default.
    custom = {"check_db": str(db.with_name("inspect.db"))}
    check = await hass.services.async_call(
        DOMAIN, "library_restore", custom, blocking=True, return_response=True
    )
    assert check == {"rows": 3, "target_rows": 3, "sample_diff": []}
    with pytest.raises(ServiceValidationError, match="already exists"):
        await hass.services.async_call(
            DOMAIN, "library_restore", {**custom, "replace_live": True}, blocking=True, return_response=True
        )
    assert len(_rows(db)) == 2

    result = await hass.services.async_call(
        DOMAIN, "library_restore", {"replace_live": True}, blocking=True, return_response=True
    )

    assert result["rows"] == 3 and result["target_rows"] == 3
    assert result["sample_diff"] == []
    backup = db.with_name("art_library.db.pre-restore")
    assert sorted(r["name"] for r in _rows(backup)) == ["img0.jpg", "img2.jpg"]
    restored = _rows(db)
    assert [{k: v for k, v in r.items() if k != "revision"} for r in restored] == [
        {k: v for k, v in r.items() if k != "revision"} for r in exported
    ]
    with closing(sqlite3.connect(db)) as conn:
        assert current_epoch(conn) != old_epoch
        assert min(r["revision"] for r in restored) > old_revision
        triggers = {
            row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='trigger'")
        }
        paths = sorted(row[0] for row in conn.execute("SELECT file_path FROM local_art"))
    assert triggers == {"local_art_rev_ins", "local_art_rev_upd", "local_art_rev_del"}
    assert paths == [f"{library_dir}/img{i}.jpg" for i in range(3)]


async def test_restore_refused_on_client_and_for_live_target(hass, tmp_path):
    db, _export_dir, _library_dir = _install_primary(hass, tmp_path)
    hass.http = MagicMock(async_register_static_paths=AsyncMock())
    assert await async_setup(hass, {})
    with pytest.raises(ServiceValidationError, match="live database"):
        await hass.services.async_call(
            DOMAIN, "library_restore", {"check_db": str(db)}, blocking=True, return_response=True
        )
    MockConfigEntry(
        domain=DOMAIN, data={CONF_KIND: KIND_LIBRARY, CONF_ROLE: ROLE_CLIENT}
    ).add_to_hass(hass)
    with pytest.raises(ServiceValidationError, match="Only available on the library primary"):
        await hass.services.async_call(
            DOMAIN, "library_restore", {}, blocking=True, return_response=True
        )


# -- 2.1.5: library_restore's check database is `check_db` (was `target`) ------


async def _restore_setup(hass, tmp_path):
    db, export_dir, _library_dir = _install_primary(hass, tmp_path)
    hass.http = MagicMock(async_register_static_paths=AsyncMock())
    assert await async_setup(hass, {})
    await hass.async_add_executor_job(write_export, str(db), export_dir, NOW)
    return db


@pytest.mark.parametrize("name", ["outside/new.db", "frame_curator/check.txt"])
async def test_restore_requires_a_db_in_an_output_folder(hass, tmp_path, name):
    await _restore_setup(hass, tmp_path)
    check = Path(hass.config.path(name))
    with pytest.raises(ServiceValidationError, match=r"\.db"):
        await hass.services.async_call(
            DOMAIN, "library_restore", {"check_db": str(check)}, blocking=True, return_response=True
        )
    assert not check.exists()


@pytest.mark.parametrize("suffix", [".part", "-wal", "-shm"])
async def test_restore_refuses_existing_check_sidecar(hass, tmp_path, suffix):
    db = await _restore_setup(hass, tmp_path)
    check = db.with_name("mine.db")
    sidecar = check.with_name(check.name + suffix)
    sidecar.touch()
    with pytest.raises(ServiceValidationError, match="already exists"):
        await hass.services.async_call(
            DOMAIN, "library_restore", {"check_db": str(check)}, blocking=True, return_response=True
        )
    assert sidecar.is_file()
    assert not check.exists()


@pytest.mark.parametrize("field", [None, "check_db", "target"])
async def test_default_restore_check_can_be_rebuilt(hass, tmp_path, field):
    db = await _restore_setup(hass, tmp_path)
    check = db.with_name("restore-check.db")
    data = {field: str(check)} if field is not None else {}
    first = await hass.services.async_call(DOMAIN, "library_restore", data, blocking=True, return_response=True)
    with closing(sqlite3.connect(check)) as conn, conn:
        conn.execute("DELETE FROM local_art")
    second = await hass.services.async_call(DOMAIN, "library_restore", data, blocking=True, return_response=True)
    assert first == second == {"rows": 3, "target_rows": 3, "sample_diff": []}
    assert len(_rows(check)) == 3


@pytest.mark.parametrize("suffix", [".part", "-wal", "-shm", "-journal", ".part-wal"])
async def test_default_restore_removes_only_its_stale_sidecar(hass, tmp_path, suffix):
    db = await _restore_setup(hass, tmp_path)
    check = db.with_name("restore-check.db")
    stale = check.with_name(check.name + suffix)
    stale.touch()
    other = check.with_name("separate.db" + suffix)
    other.write_bytes(b"keep")

    result = await hass.services.async_call(DOMAIN, "library_restore", {}, blocking=True, return_response=True)

    assert result["target_rows"] == 3
    assert not stale.exists()
    assert other.read_bytes() == b"keep"


@pytest.mark.parametrize("suffix", [".part", "-wal"])
async def test_default_restore_reports_directory_in_place_of_sidecar(hass, tmp_path, suffix):
    db = await _restore_setup(hass, tmp_path)
    check = db.with_name("restore-check.db")
    sidecar = check.with_name(check.name + suffix)
    sidecar.mkdir()

    with pytest.raises(ServiceValidationError) as error:
        await hass.services.async_call(DOMAIN, "library_restore", {}, blocking=True, return_response=True)

    assert str(sidecar) in str(error.value)
    assert "Remove this directory" in str(error.value)
    assert sidecar.is_dir()
    assert not check.exists()


async def test_custom_and_default_restore_checks_use_the_same_permissions(hass, tmp_path):
    db = await _restore_setup(hass, tmp_path)
    default = db.with_name("restore-check.db")
    export_dir = Path(hass.data[DOMAIN]["library_runtime"].primary.export_dir)
    custom = export_dir / "inspect.db"
    for data in ({}, {"check_db": str(custom)}):
        await hass.services.async_call(DOMAIN, "library_restore", data, blocking=True, return_response=True)

    assert custom.stat().st_mode & 0o777 == default.stat().st_mode & 0o777


async def test_restore_into_the_named_check_db(hass, tmp_path):
    await _restore_setup(hass, tmp_path)
    check = Path(hass.data[DOMAIN]["library_runtime"].primary.export_dir) / "restore-check.db"
    result = await hass.services.async_call(
        DOMAIN, "library_restore", {"check_db": str(check)}, blocking=True, return_response=True
    )
    assert result["target_rows"] == 3
    assert check.exists()
    assert not Path(hass.config.path("frame_curator", "restore-check.db")).exists()
    assert ir.async_get(hass).async_get_issue(DOMAIN, "library_restore_target_deprecated") is None
    before = check.read_bytes()
    with pytest.raises(ServiceValidationError, match="already exists"):
        await hass.services.async_call(
            DOMAIN, "library_restore", {"check_db": str(check)}, blocking=True, return_response=True
        )
    assert check.read_bytes() == before


async def test_the_old_target_name_still_works_warns_once_and_raises_a_repair(hass, tmp_path, caplog):
    db = await _restore_setup(hass, tmp_path)
    old = db.with_name("old.db")
    result = await hass.services.async_call(
        DOMAIN, "library_restore", {"target": str(old)}, blocking=True, return_response=True
    )
    assert result["target_rows"] == 3
    with pytest.raises(ServiceValidationError, match="already exists"):
        result = await hass.services.async_call(
            DOMAIN, "library_restore", {"target": str(old)}, blocking=True, return_response=True
        )
    assert old.exists()
    warnings = [r for r in caplog.records if r.levelname == "WARNING" and "check_db" in r.getMessage()]
    assert len(warnings) == 1, "warned once"
    assert "'target' is deprecated" in warnings[0].getMessage()
    issue = ir.async_get(hass).async_get_issue(DOMAIN, "library_restore_target_deprecated")
    assert issue is not None
    assert issue.translation_key == "library_restore_target_deprecated"
    assert issue.severity == ir.IssueSeverity.WARNING


async def test_with_both_names_check_db_wins(hass, tmp_path):
    db = await _restore_setup(hass, tmp_path)
    new = db.with_name("new.db")
    old = db.with_name("old.db")
    await hass.services.async_call(
        DOMAIN,
        "library_restore",
        {"check_db": str(new), "target": str(old)},
        blocking=True,
        return_response=True,
    )
    assert new.exists()
    assert not old.exists()


def test_the_restore_field_is_check_db_in_services_and_translations():
    import yaml

    component = Path(__file__).parent.parent / "custom_components" / "frame_curator"
    services = yaml.safe_load((component / "services.yaml").read_text(encoding="utf-8"))
    fields = services["library_restore"]["fields"]
    assert "check_db" in fields and "target" not in fields
    # Service fields come from services.yaml (no "services" translations);
    # the deprecation repair is translated in all three files.
    for name in ("strings.json", "translations/en.json", "translations/de.json"):
        data = json.loads((component / name).read_text(encoding="utf-8"))
        issue = data["issues"]["library_restore_target_deprecated"]
        assert "check_db" in issue["description"], name


def _load(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _delete_rows(db: Path, count: int) -> None:
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute(
            "DELETE FROM local_art WHERE rowid IN "
            "(SELECT rowid FROM local_art ORDER BY name LIMIT ?)",
            (count,),
        )


def test_export_refuses_large_shrink_and_writes_side_file(tmp_path):
    db = tmp_path / "art_library.db"
    _make_db(db, "/media/FrameArt/library", count=100)
    export_dir = tmp_path / ".export"
    latest = write_export(str(db), export_dir, NOW)
    dated = export_dir / "library-20261201.json"

    _delete_rows(db, 21)  # > 20 rows
    later = NOW + timedelta(hours=1)
    with pytest.raises(ExportShrunk) as caught:
        write_export(str(db), export_dir, later)

    err = caught.value
    assert (err.previous_rows, err.rows) == (100, 79)
    assert (err.previous_tagged, err.tagged) == (100, 79)
    assert err.side_path == export_dir / "library-suspect-20261201043000.json"
    assert len(_load(err.side_path)["rows"]) == 79
    assert len(_load(latest)["rows"]) == 100
    assert len(_load(dated)["rows"]) == 100

    # Tags wiped on more than 5% of rows, with the row count unchanged.
    db2 = tmp_path / "tags.db"
    _make_db(db2, "/media/FrameArt/library", count=100)
    export2 = tmp_path / ".export2"
    write_export(str(db2), export2, NOW)
    with closing(sqlite3.connect(db2)) as conn, conn:
        conn.execute(
            "UPDATE local_art SET tags = '' WHERE rowid IN "
            "(SELECT rowid FROM local_art ORDER BY name LIMIT 6)"
        )
    with pytest.raises(ExportShrunk) as caught:
        write_export(str(db2), export2, later)
    assert (caught.value.previous_tagged, caught.value.tagged) == (100, 94)
    assert all(row["tags"] for row in _load(export2 / "library.json")["rows"])

    # A deliberate shrink goes through, but today's dated copy keeps its rows.
    write_export(str(db), export_dir, later, accept_shrink=True)
    assert len(_load(latest)["rows"]) == 79
    assert len(_load(dated)["rows"]) == 100


def test_dated_copy_never_shrinks(tmp_path):
    db = tmp_path / "art_library.db"
    _make_db(db, "/media/FrameArt/library", count=100)
    export_dir = tmp_path / ".export"
    latest = write_export(str(db), export_dir, NOW)
    dated = export_dir / "library-20261201.json"

    _delete_rows(db, 5)  # 5 rows = 5%: within the thresholds
    write_export(str(db), export_dir, NOW + timedelta(hours=1))
    assert len(_load(latest)["rows"]) == 95
    assert len(_load(dated)["rows"]) == 100

    write_export(str(db), export_dir, NOW + timedelta(days=1))
    assert len(_load(export_dir / "library-20261202.json")["rows"]) == 95
    assert len(_load(dated)["rows"]) == 100


async def test_export_shrink_repair_cleared_after_normal_export(hass, tmp_path):
    db = tmp_path / "art_library.db"
    _make_db(db, "/media/FrameArt/library", count=100)
    export_dir = tmp_path / ".export"
    scheduler = ExportScheduler(hass, SimpleNamespace(db_path=str(db), export_dir=str(export_dir)))
    assert await scheduler.async_export() == export_dir / "library.json"
    with closing(sqlite3.connect(db)) as conn:
        saved = conn.execute(
            "SELECT file_path, name, tags FROM local_art ORDER BY name LIMIT 21"
        ).fetchall()

    _delete_rows(db, 21)
    assert await scheduler.async_export() is None
    issue = ir.async_get(hass).async_get_issue(DOMAIN, "export_shrank")
    assert issue is not None
    assert issue.severity == ir.IssueSeverity.WARNING
    assert not issue.is_fixable
    assert issue.translation_placeholders["previous"] == "100"
    assert issue.translation_placeholders["current"] == "79"
    assert len(_load(export_dir / "library.json")["rows"]) == 100

    with closing(sqlite3.connect(db)) as conn, conn:
        conn.executemany("INSERT INTO local_art (file_path, name, tags) VALUES (?, ?, ?)", saved)
    assert await scheduler.async_export() == export_dir / "library.json"
    assert ir.async_get(hass).async_get_issue(DOMAIN, "export_shrank") is None


async def test_export_now_accepts_shrink(hass, tmp_path):
    db, export_dir, _library_dir = _install_primary(hass, tmp_path, count=100)
    hass.http = MagicMock(async_register_static_paths=AsyncMock())
    assert await async_setup(hass, {})
    first = await hass.services.async_call(
        DOMAIN, "export_now", {}, blocking=True, return_response=True
    )
    assert first == {"exported": True, "path": str(export_dir / "library.json")}

    _delete_rows(db, 21)
    refused = await hass.services.async_call(
        DOMAIN, "export_now", {}, blocking=True, return_response=True
    )
    assert refused["exported"] is False
    assert len(_load(export_dir / "library.json")["rows"]) == 100
    assert ir.async_get(hass).async_get_issue(DOMAIN, "export_shrank") is not None

    forced = await hass.services.async_call(
        DOMAIN, "export_now", {"accept_export_shrink": True}, blocking=True, return_response=True
    )
    assert forced["exported"] is True
    assert len(_load(export_dir / "library.json")["rows"]) == 79
    assert ir.async_get(hass).async_get_issue(DOMAIN, "export_shrank") is None

    MockConfigEntry(
        domain=DOMAIN, data={CONF_KIND: KIND_LIBRARY, CONF_ROLE: ROLE_CLIENT}
    ).add_to_hass(hass)
    with pytest.raises(ServiceValidationError, match="Only available on the library primary"):
        await hass.services.async_call(
            DOMAIN, "export_now", {}, blocking=True, return_response=True
        )


def test_second_replace_live_keeps_first_backup(tmp_path):
    library_dir = "/media/FrameArt/library"
    db = tmp_path / "art_library.db"
    _make_db(db, library_dir)
    source = write_export(str(db), tmp_path / ".export", NOW)

    _delete_rows(db, 1)  # live: 2 rows
    restore_export(source, tmp_path / "check1.db", library_dir, live_db=db)
    backup = db.with_name("art_library.db.pre-restore")
    assert len(_rows(backup)) == 2

    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute("UPDATE local_art SET tags = 'second' WHERE name = 'img0.jpg'")
    restore_export(source, tmp_path / "check2.db", library_dir, live_db=db)

    rotated = list(tmp_path.glob("art_library.db.pre-restore-*"))
    assert len(rotated) == 1
    assert rotated[0].name[len("art_library.db.pre-restore-"):].isdigit()
    assert len(_rows(rotated[0])) == 2  # the first backup, intact
    newest = {row["name"]: row["tags"] for row in _rows(backup)}
    assert newest["img0.jpg"] == "second"
    assert len(newest) == 3


@pytest.fixture
def export_clock(freezer, monkeypatch):
    # HA binds these callables before freezegun starts. Use the frozen clock
    # for the initial schedule (dt_util.utcnow) and later timer calculations.
    monkeypatch.setattr(dt_util, "utcnow", lambda: datetime.now(UTC))
    monkeypatch.setattr(ha_event, "time_tracker_utcnow", lambda: datetime.now(UTC))
    monkeypatch.setattr(ha_event, "time_tracker_timestamp", lambda: time.time())
    return freezer


async def _advance(hass, export_clock, seconds: float) -> None:
    export_clock.tick(timedelta(seconds=seconds))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)


async def test_restore_holds_curator_lock(hass, tmp_path):
    """replace_live waits for the curator lock; a check-only run does not."""
    import asyncio

    from custom_components.frame_curator.curator import _curator_lock

    db, export_dir, _library_dir = _install_primary(hass, tmp_path)
    hass.http = MagicMock(async_register_static_paths=AsyncMock())
    assert await async_setup(hass, {})
    await hass.async_add_executor_job(write_export, str(db), export_dir, NOW)
    _delete_rows(db, 1)

    lock = _curator_lock(hass)
    await lock.acquire()
    try:
        check = await hass.services.async_call(
            DOMAIN, "library_restore", {}, blocking=True, return_response=True
        )
        assert check["rows"] == 3
        task = asyncio.ensure_future(
            hass.services.async_call(
                DOMAIN, "library_restore", {"replace_live": True},
                blocking=True, return_response=True,
            )
        )
        for _ in range(50):
            await asyncio.sleep(0.01)
        assert not task.done()
        assert len(_rows(db)) == 2
    finally:
        lock.release()
    result = await asyncio.wait_for(task, 10)
    assert result["rows"] == 3
    assert len(_rows(db)) == 3


async def test_purge_requires_confirm_and_exports_first(hass, tmp_path):
    """On the primary, purge needs confirm_bulk_delete and a successful export first."""
    import os

    from custom_components.frame_curator.const import ROLE_PRIMARY
    from custom_components.frame_curator.runtime import (
        SamsungFrameRuntimeData,
    )

    db, export_dir, _library_dir = _install_primary(hass, tmp_path, count=100)
    hass.http = MagicMock(async_register_static_paths=AsyncMock())
    assert await async_setup(hass, {})
    MockConfigEntry(
        domain=DOMAIN, data={CONF_KIND: KIND_LIBRARY, CONF_ROLE: ROLE_PRIMARY}
    ).add_to_hass(hass)
    frame = MockConfigEntry(domain=DOMAIN, data={"host": "frame.local"})
    frame.add_to_hass(hass)
    client = MagicMock()
    client.async_purge_database = AsyncMock()
    frame.runtime_data = SamsungFrameRuntimeData(client=client)
    latest = export_dir / "library.json"

    # No confirmation: refused with the bulk-delete repair; nothing exported or deleted.
    with pytest.raises(ServiceValidationError, match="confirm_bulk_delete"):
        await hass.services.async_call(DOMAIN, "purge_database", {}, blocking=True)
    client.async_purge_database.assert_not_awaited()
    issue = ir.async_get(hass).async_get_issue(DOMAIN, "bulk_delete_blocked")
    assert issue is not None and issue.translation_key == "bulk_delete_blocked_purge"
    assert not latest.exists()

    # Confirmed, but the export is refused (the library already shrank): nothing deleted.
    await hass.async_add_executor_job(write_export, str(db), export_dir, NOW)
    _delete_rows(db, 21)
    with pytest.raises(ServiceValidationError, match="Nothing was deleted"):
        await hass.services.async_call(
            DOMAIN, "purge_database", {"confirm_bulk_delete": True}, blocking=True
        )
    client.async_purge_database.assert_not_awaited()
    assert len(_load(latest)["rows"]) == 100

    # Confirmed with a healthy library: the export is written before the purge.
    await hass.services.async_call(
        DOMAIN, "export_now", {"accept_export_shrink": True}, blocking=True, return_response=True
    )
    os.utime(latest, (1_000_000, 1_000_000))
    seen = []
    client.async_purge_database.side_effect = lambda: seen.append(latest.stat().st_mtime)
    await hass.services.async_call(
        DOMAIN, "purge_database", {"confirm_bulk_delete": True}, blocking=True
    )
    client.async_purge_database.assert_awaited_once_with()
    assert seen and seen[0] > 1_000_000
    assert ir.async_get(hass).async_get_issue(DOMAIN, "bulk_delete_blocked") is None


async def test_purge_service_reports_failed_database_write(hass, tmp_path):
    from custom_components.frame_curator.runtime import SamsungFrameRuntimeData

    db, _export_dir, _library_dir = _install_primary(hass, tmp_path)
    hass.http = MagicMock(async_register_static_paths=AsyncMock())
    assert await async_setup(hass, {})
    frame = MockConfigEntry(domain=DOMAIN, data={"host": "frame.local"})
    frame.add_to_hass(hass)
    client = SamsungFrameClient(hass, "frame.local")
    client.set_db_path(str(db))
    frame.runtime_data = SamsungFrameRuntimeData(client=client)
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute("CREATE TABLE art_library (name TEXT)")
        conn.execute("INSERT INTO art_library VALUES ('history')")
        conn.execute(
            "CREATE TRIGGER reject_purge BEFORE DELETE ON local_art "
            "BEGIN SELECT RAISE(ABORT, 'test write failure'); END"
        )

    with (
        patch("homeassistant.components.persistent_notification.async_create") as notify,
        pytest.raises(HomeAssistantError, match="purge"),
    ):
        await hass.services.async_call(DOMAIN, "purge_database", {}, blocking=True)
    notify.assert_not_called()
    assert len(_rows(db)) == 3
    with closing(sqlite3.connect(db)) as conn:
        assert conn.execute("SELECT name FROM art_library").fetchall() == [("history",)]


async def test_fresh_primary_exports_baseline(hass, tmp_path, export_clock):
    """At start, a missing or day-old library.json is exported soon; a fresh one is not."""
    import os

    db = tmp_path / "art_library.db"
    _make_db(db, "/media/FrameArt/library", count=3)
    export_dir = tmp_path / ".export"
    latest = export_dir / "library.json"
    primary = SimpleNamespace(db_path=str(db), export_dir=str(export_dir))

    scheduler = ExportScheduler(hass, primary)
    stop = scheduler.async_start()
    await hass.async_block_till_done()
    await _advance(hass, export_clock, 31)
    await hass.async_block_till_done(wait_background_tasks=True)
    stop()
    assert len(_load(latest)["rows"]) == 3

    # Fresh: no export at start.
    fresh = latest.stat().st_mtime
    with patch(
        "custom_components.frame_curator.export.write_export"
    ) as write:
        stop = ExportScheduler(hass, primary).async_start()
        await hass.async_block_till_done()
        await _advance(hass, export_clock, 31)
        stop()
        assert write.call_count == 0

        # Older than a day: exported again.
        old = time.time() - 25 * 3600
        os.utime(latest, (old, old))
        stop = ExportScheduler(hass, primary).async_start()
        await hass.async_block_till_done()
        await _advance(hass, export_clock, 31)
        stop()
        assert write.call_count == 1
    assert fresh


async def test_unreadable_export_refused(hass, tmp_path):
    """An existing library.json that cannot be parsed is never overwritten silently."""
    from custom_components.frame_curator.export import ExportUnreadable

    db = tmp_path / "art_library.db"
    _make_db(db, "/media/FrameArt/library", count=3)
    export_dir = tmp_path / ".export"
    export_dir.mkdir()
    latest = export_dir / "library.json"
    latest.write_bytes(b'{"format": 1, "rows": [trunc')

    with pytest.raises(ExportUnreadable) as caught:
        write_export(str(db), export_dir, NOW)
    assert latest.read_bytes() == b'{"format": 1, "rows": [trunc'
    assert len(_load(caught.value.side_path)["rows"]) == 3
    assert not (export_dir / "library-20261201.json").exists()

    scheduler = ExportScheduler(hass, SimpleNamespace(db_path=str(db), export_dir=str(export_dir)))
    assert await scheduler.async_export() is None
    issue = ir.async_get(hass).async_get_issue(DOMAIN, "export_unreadable")
    assert issue is not None and not issue.is_fixable
    assert latest.read_bytes() == b'{"format": 1, "rows": [trunc'

    # A deliberate export_now (accept_export_shrink) replaces it and clears the repair.
    assert await scheduler.async_export(accept_shrink=True) == latest
    assert len(_load(latest)["rows"]) == 3
    assert ir.async_get(hass).async_get_issue(DOMAIN, "export_unreadable") is None


async def test_export_scheduler_debounces_and_runs_daily(hass, tmp_path, export_clock):
    export_clock.move_to(dt_util.now().replace(hour=12, minute=0, second=0, microsecond=0))
    primary = SimpleNamespace(db_path=str(tmp_path / "db"), export_dir=str(tmp_path / "x"))
    with patch(
        "custom_components.frame_curator.export.write_export"
    ) as write:
        scheduler = ExportScheduler(hass, primary)
        unsub = scheduler.async_start()
        scheduler.async_request()
        await _advance(hass, export_clock, 20)
        scheduler.async_request()  # resets the 30 s debounce
        await _advance(hass, export_clock, 20)
        assert write.call_count == 0
        await _advance(hass, export_clock, 15)
        assert write.call_count == 1
        assert write.call_args.args[:2] == (primary.db_path, Path(primary.export_dir))

        # Nightly at 03:30 local.
        nightly = dt_util.now().replace(hour=3, minute=30, second=0, microsecond=0) + timedelta(days=1)
        export_clock.move_to(nightly)
        async_fire_time_changed(hass, nightly)
        await hass.async_block_till_done(wait_background_tasks=True)
        assert write.call_count == 2

        scheduler.async_request()
        unsub()
        await _advance(hass, export_clock, 60)
        assert write.call_count == 2


@pytest.mark.parametrize("scheduled", [True, False], ids=["scheduled", "manual"])
async def test_unload_waits_for_active_export_worker(hass, tmp_path, monkeypatch, scheduled):
    started = asyncio.Event()
    release = threading.Event()
    finished = threading.Event()

    def write(_db, export_dir, _now, _accept_shrink):
        hass.loop.call_soon_threadsafe(started.set)
        assert release.wait(5)
        finished.set()
        return export_dir / "library.json"

    monkeypatch.setattr("custom_components.frame_curator.export.write_export", write)
    primary = SimpleNamespace(
        db_path=str(tmp_path / "db"), export_dir=str(tmp_path), writer=None, inbox_coordination=None
    )
    primary.exporter = scheduler = ExportScheduler(hass, primary)
    runtime = LibraryRuntime(
        role="primary", replica_path="", cache=None, sync=SimpleNamespace(async_stop=AsyncMock()), primary=primary
    )
    runtime.unsubs.append(scheduler.async_start())
    entry = SimpleNamespace(runtime_data=runtime)
    manual = None
    if scheduled:
        scheduler._async_fire()
    else:
        manual = asyncio.create_task(scheduler.async_export())
    await asyncio.wait_for(started.wait(), 5)
    teardown = asyncio.create_task(_async_teardown(hass, entry, runtime))
    try:
        await asyncio.sleep(0)
        assert not teardown.done()
        assert entry.runtime_data is runtime
    finally:
        release.set()
        await asyncio.wait_for(teardown, 5)
        await hass.async_block_till_done(wait_background_tasks=True)
        if manual is not None:
            assert await manual == tmp_path / "library.json"
    assert finished.is_set()
    assert entry.runtime_data is None
    with pytest.raises(HomeAssistantError, match="stopped"):
        await scheduler.async_export()
