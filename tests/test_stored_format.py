"""Compatibility gate for stored data written by Frame Curator 4.9.0."""

import json
import sqlite3
from contextlib import closing
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from homeassistant.config_entries import SOURCE_USER, ConfigEntryDisabler, ConfigEntryState
from homeassistant.const import EVENT_HOMEASSISTANT_FINAL_WRITE
from homeassistant.core import CoreState
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.exceptions import ConfigEntryError
from homeassistant.helpers import issue_registry
from homeassistant.setup import async_setup_component

from custom_components import frame_curator
from custom_components.frame_curator import export, library_db, library_runtime, primary_writer, replica
from custom_components.frame_curator.alert_sender import ALERT_SENDER_KEY, AlertSender
from custom_components.frame_curator.api import DeviceUnavailableError, SamsungFrameClient
from custom_components.frame_curator.const import DOMAIN
from custom_components.frame_curator.database import async_prepare_entry_database
from custom_components.frame_curator.roles import library_runtime as active_library
from custom_components.frame_curator.saved_rotations import STORAGE_KEY, SavedRotations
from tests.test_export import _FORMAT_1_REFUSAL

FIXTURES = Path(__file__).parent / "fixtures" / "v4_9_0"
FRAME_ID = "golden-frame"
PRIMARY_ID = "golden-primary"
CLIENT_ID = "golden-client"
TV_ISSUE = "tv_upload_golden-frame"
STAMP = "2026-01-04T12:00:00+00:00"
EPOCH = "00000000000000000000000000000000"
ROTATION = {
    "id": "11111111111111111111111111111111",
    "name": "Ochre study",
    "rule": "golden-ochre",
}


def _seed_sql(path, name):
    """Materialize the frozen schema and sample rows without product writers."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path)) as conn:
        if name.endswith("-upgraded"):
            base = FIXTURES / f"{name.removesuffix('-upgraded')}-fresh.sql"
            conn.executescript(base.read_text(encoding="utf-8"))
        conn.executescript((FIXTURES / f"{name}.sql").read_text(encoding="utf-8"))
    return path


def load_sql(tmp_path, name) -> Path:
    """Build a named golden database in an isolated test directory."""
    return _seed_sql(tmp_path / f"{name}.db", name)


def snapshot(path) -> tuple[int, list[str]]:
    """Read the schema, rows and version without creating or writing the DB."""
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as conn:
        return conn.execute("PRAGMA user_version").fetchone()[0], list(conn.iterdump())


def _file_state(path):
    stat = path.stat()
    return path.read_bytes(), stat.st_ino, stat.st_mtime_ns


@pytest.mark.parametrize(
    "name", ["frame-fresh", "frame-upgraded", "library-fresh", "library-upgraded", "replica"]
)
async def test_4_9_0_databases_load_unchanged(hass, tmp_path, name):
    path = load_sql(tmp_path, name)
    before = snapshot(path)
    file_before = _file_state(path)

    if name.startswith("frame-"):
        client = SamsungFrameClient(hass, "192.0.2.25", "fake-token")
        client.set_db_path(str(path))
        await client.async_initialize_database(frame_only=True)
    elif name.startswith("library-"):
        await hass.async_add_executor_job(library_db.prepare_library_database, str(path))
    else:
        await hass.async_add_executor_job(library_runtime._prepare_replica, str(path))

    assert snapshot(path) == before, f"{name} schema or rows changed at load"
    assert _file_state(path) == file_before, f"{name} was rewritten at load"


def _stored_entries(hass, ids):
    """Add the HA 1.5 envelope fields to the synthetic 4.2 entry data."""
    records = (FIXTURES / "config_entries.json").read_text(encoding="utf-8")
    entries = json.loads(records.replace("$CONFIG", hass.config.config_dir))
    return {
        "version": 1,
        "minor_version": 5,
        "key": "core.config_entries",
        "data": {
            "entries": [
                {
                    **entry,
                    "domain": "frame_curator",
                    "version": 4,
                    "minor_version": 2,
                    "created_at": STAMP,
                    "modified_at": STAMP,
                    "disabled_by": None,
                    "discovery_keys": {},
                    "pref_disable_new_entities": False,
                    "pref_disable_polling": False,
                    "source": "user",
                    "subentries": [],
                }
                for entry in entries
                if entry["entry_id"] in ids
            ]
        },
    }


@pytest.mark.no_library
@pytest.mark.parametrize("role", ["primary-with-frame", "client"])
async def test_4_9_0_config_entries_set_up_unchanged(hass, hass_storage, monkeypatch, role):
    """Exercise actual HA setup against existing files, not mock Stores or databases."""
    ids = (PRIMARY_ID, FRAME_ID) if role == "primary-with-frame" else (CLIENT_ID,)
    entries = _stored_entries(hass, ids)
    stores = json.loads((FIXTURES / "stores.json").read_text(encoding="utf-8"))
    stores["core.config_entries"] = entries
    for key, value in stores.items():
        hass_storage[key] = value
    storage_paths = [Path(hass.config.path(".storage", key)) for key in stores]
    storage_before = {path: _file_state(path) for path in storage_paths}

    db_dir = Path(hass.config.path("frame_curator"))
    replica_path = _seed_sql(db_dir / "library_replica.db", "replica")
    replica_before = _file_state(replica_path)
    if role == "primary-with-frame":
        primary_path = _seed_sql(db_dir / "art_library.db", "library-upgraded")
        frame_path = _seed_sql(db_dir / f"art_library_{FRAME_ID}.db", "frame-upgraded")
        primary_before, frame_before = _file_state(primary_path), snapshot(frame_path)
        frame_inode = frame_path.stat().st_ino

    # Test cold loading, before the normal sync/export jobs start. Do not poll
    # the TV or reconcile loaded alerts with newly created Repairs in this test.
    hass.set_state(CoreState.starting)
    monkeypatch.setattr(library_runtime, "CACHE_DIR", Path(hass.config.path("test-cache")))
    monkeypatch.setattr(frame_curator, "TV_PROBE_SECONDS", 0)
    monkeypatch.setattr(
        SamsungFrameClient, "async_connect_and_pair", AsyncMock(side_effect=DeviceUnavailableError("offline"))
    )
    monkeypatch.setattr(AlertSender, "async_scan", AsyncMock())

    # Do not allow the compatibility callback to run even if it became a no-op.
    migration = AsyncMock(wraps=getattr(frame_curator, "async_migrate_entry", None))
    if hasattr(frame_curator, "async_migrate_entry"):
        monkeypatch.setattr(frame_curator, "async_migrate_entry", migration)

    # Load the domain before reading entries, so this test controls setup order.
    assert await async_setup_component(hass, DOMAIN, {})
    await hass.config_entries.async_initialize()
    for record in entries["data"]["entries"]:
        entry = hass.config_entries.async_get_entry(record["entry_id"])
        assert await hass.config_entries.async_setup(entry.entry_id), entry.reason
        assert entry.state is ConfigEntryState.LOADED
        assert (entry.version, entry.minor_version) == (4, 2)
        assert entry.data == record["data"]
        assert entry.options == record["options"]
    migration.assert_not_called()

    # Flush delayed writes and wait for setup tasks before checking the stored
    # state. A load that schedules a rewrite must fail even if the payload
    # itself would compare equal.
    hass.bus.async_fire(EVENT_HOMEASSISTANT_FINAL_WRITE)
    await hass.async_block_till_done()

    runtime = active_library(hass)
    assert runtime.saved_rotations.list() == [ROTATION]
    assert runtime.role == ("primary" if role == "primary-with-frame" else "client")
    with closing(sqlite3.connect(replica_path.as_uri() + "?mode=ro", uri=True)) as conn:
        assert replica.replica_state(conn) == (EPOCH, 11)
        assert [(row["name"], row["tags"]) for row in replica.all_rows(conn)] == [("b.jpg", "golden-ochre")]
    assert _file_state(replica_path) == replica_before

    sender = hass.data[DOMAIN][ALERT_SENDER_KEY]
    assert sender.has_told(TV_ISSUE)
    assert sender.problems() == [{"group": "tv:golden-frame", "title": "Golden upload fault", "since": STAMP}]

    if role == "primary-with-frame":
        assert runtime.last_seen.get("golden-client-key") == "2026-01-04T13:05:00+00:00"
        assert issue_registry.async_get(hass).async_get_issue(DOMAIN, TV_ISSUE).data == {
            "frame_curator_alert": 1, "after_minutes": 60, "group": "tv:golden-frame",
        }
        frame = runtime.frames[FRAME_ID]
        assert frame.playlist().names == ["a.jpg", "b.jpg"]
        assert frame.playlist().cursor == 1
        assert frame.rule() == "golden-ochre"
        assert frame.auto_shuffle()
        assert frame.saved_link() == {"id": ROTATION["id"], "name": "Ochre study", "edited": False}
        assert (frame._account.content_id, frame._account.seen_seconds) == ("MY_GOLDEN_001", 29.5)

        with closing(sqlite3.connect(primary_path.as_uri() + "?mode=ro", uri=True)) as conn:
            changes = library_db.changes_since(conn, None, None, for_export=True)
        assert (changes.epoch, changes.revision) == (EPOCH, 11)
        assert [(row["name"], row["specified_tags"], row["suppressed_tags"]) for row in changes.rows] == [
            ("b.jpg", "golden-ochre", "golden-teal"),
        ]
        assert _file_state(primary_path) == primary_before

        # The ownership claim replaces the generation row, which moves it to
        # the end of the dump. Compare SQL statements without rowid order.
        version, dump = frame_before
        generation = dump.index("""INSERT INTO "frame_state" VALUES('generation','9');""")
        dump[generation] = """INSERT INTO "frame_state" VALUES('generation','10');"""
        actual_version, actual_dump = snapshot(frame_path)
        assert (actual_version, sorted(actual_dump)) == (version, sorted(dump)), "Frame setup rewrote stored data"
        assert frame_path.stat().st_ino == frame_inode, "Frame setup replaced the database"

    for path in storage_paths:
        assert _file_state(path) == storage_before[path], f"Setup rewrote {path.name}"
    assert not list(storage_paths[0].parent.glob("frame_curator.saved_rotations.corrupt-*"))


def test_4_9_0_export_restores_as_format_2(tmp_path):
    source = tmp_path / "library.json"
    source.write_bytes((FIXTURES / "library.json").read_bytes())
    before = _file_state(source)
    data = export.read_export(source)
    assert (data["format"], data["epoch"], data["revision"]) == (2, EPOCH, 11)
    assert export.read_restore_rows(source) == data["rows"]

    check = tmp_path / "restore-check.db"
    library_dir = str(tmp_path / "art")
    result = export.restore_export(source, check, library_dir)
    assert result == {"rows": 1, "target_rows": 1, "sample_diff": []}
    with closing(sqlite3.connect(check.as_uri() + "?mode=ro", uri=True)) as conn:
        assert conn.execute(
            "SELECT file_path, tags, specified_tags, ai_tags, ai_tagged_at, suppressed_tags FROM local_art"
        ).fetchall() == [
            (f"{library_dir}/b.jpg", "golden-ochre", "golden-ochre", "golden-teal",
             "2026-01-03T13:00:00+00:00", "golden-teal"),
        ]
    assert _file_state(source) == before


def test_format_1_export_is_refused(tmp_path):
    source = tmp_path / "library-20250101.json"
    source.write_bytes(b'{"format": 1, "rows": [{"name": "art.jpg", "tags": "blue"}]}')
    before = _file_state(source)
    target = tmp_path / "restore.db"

    with pytest.raises(export.ExportFormatError) as caught:
        export.restore_export(source, target, str(tmp_path / "library"))

    assert str(caught.value) == _FORMAT_1_REFUSAL
    assert _file_state(source) == before
    assert not target.exists()


def assert_refused(what: str, *messages: str) -> None:
    """Assert one exact refusal. Pass the exception text or the relevant log records."""
    assert messages == (
        f"{what} is in a format from before Frame Curator 4.9.0, which this version cannot read. "
        "Install Frame Curator 4.9.0, start Home Assistant once so it converts your data, then update again.",
    )


async def _open_primary_form(hass):
    flow = hass.config_entries.flow
    result = await flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    result = await flow.async_configure(result["flow_id"], {"next_step_id": "library"})
    return await flow.async_configure(result["flow_id"], {"next_step_id": "library_primary"})


@pytest.mark.no_library
@pytest.mark.parametrize("filename", ["art_library.db", "library_replica.db", "art_library_old-frame.db"])
async def test_version_2_store_without_entries_is_refused_and_left_untouched(hass, filename):
    assert not hass.config_entries.async_entries(DOMAIN)
    assert not hass.config_entries.async_entries("samsung_frame_art_" + "director")
    old_dir = Path(hass.config.path("samsung_frame_" + "director"))
    old_dir.mkdir()
    source = old_dir / filename
    with closing(sqlite3.connect(source)) as conn:
        conn.executescript("CREATE TABLE sample (name); INSERT INTO sample VALUES ('a.jpg');")
    journal = source.with_name(f"{filename}-journal")
    journal.write_bytes(b"journal left by version 2")
    before = {path: _file_state(path) for path in old_dir.iterdir()}
    destination = Path(hass.config.path(DOMAIN))

    result = await _open_primary_form(hass)

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "legacy_store_present"
    assert result["description_placeholders"] == {
        "reason": (
            f"The database {filename} in the old integration folder (version 2) "
            "is in a format from before Frame Curator 4.9.0, which this version cannot read. "
            "Before you update again, install Frame Curator 4.9.0, start Home Assistant, "
            'and add a Primary library with "Use the existing Frame Art' ' Director library data" selected if offered. '
            f'An enrolled Primary may need offline maintenance in 4.9.0. Move the "{old_dir.name}" '
            "folder out of your Home Assistant configuration directory to start with an empty library."
        ),
    }
    assert not hass.config_entries.async_entries(DOMAIN)
    assert {path: _file_state(path) for path in old_dir.iterdir()} == before
    assert not destination.exists()


@pytest.mark.no_library
@pytest.mark.parametrize("former_client", [False, True], ids=["new-home", "former-client"])
async def test_primary_starts_empty_after_moving_the_version_2_folder(hass, tmp_path, monkeypatch, former_client):
    hass.set_state(CoreState.starting)
    monkeypatch.setattr(library_runtime, "CACHE_DIR", Path(hass.config.path("test-cache")))
    old_dir = Path(hass.config.path("samsung_frame_" + "director"))
    old_dir.mkdir()
    filename = "library_replica.db" if former_client else "art_library.db"
    source = old_dir / filename
    if former_client:
        _seed_sql(Path(hass.config.path(DOMAIN, filename)), "replica")
        with closing(sqlite3.connect(source)) as conn:
            conn.executescript("CREATE TABLE replica (name); INSERT INTO replica VALUES ('a.jpg');")
    else:
        with closing(sqlite3.connect(source)) as conn:
            conn.executescript("CREATE TABLE local_art (file_path); INSERT INTO local_art VALUES ('a.jpg');")
    before = _file_state(source)

    refusal = await _open_primary_form(hass)
    assert refusal["type"] is FlowResultType.ABORT
    assert f'Move the "{old_dir.name}" folder' in refusal["description_placeholders"]["reason"]

    moved_dir = old_dir.rename(tmp_path / "kept-version-2")
    result = await _open_primary_form(hass)
    assert result["type"] is FlowResultType.FORM
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            "library_dir": hass.config.path("art"),
            "inbox_dir": hass.config.path("inbox"),
            "ai_provider": "none",
        },
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].state is ConfigEntryState.LOADED
    db = Path(hass.config.path(DOMAIN, "art_library.db"))
    with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as conn:
        assert conn.execute("SELECT COUNT(*) FROM local_art").fetchone() == (0,)
    assert not old_dir.exists()
    assert _file_state(moved_dir / filename) == before


@pytest.mark.no_library
async def test_4_9_0_library_can_be_configured_again_with_version_2_files_left_over(hass):
    old = Path(hass.config.path("samsung_frame_" + "director", "art_library.db"))
    old.parent.mkdir()
    old.write_bytes(b"old database")
    current = _seed_sql(Path(hass.config.path(DOMAIN, "art_library.db")), "library-fresh")
    before = {path: _file_state(path) for path in (old, current)}

    result = await _open_primary_form(hass)

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "library_primary"
    assert {path: _file_state(path) for path in (old, current)} == before


@pytest.mark.no_library
async def test_unfinished_version_2_adoption_is_refused_and_unchanged(hass, hass_storage):
    document = _stored_entries(hass, (FRAME_ID,))
    record, = document["data"]["entries"]
    record["data"].pop("adopted")
    record["data"]["adopt_frame_db"] = "/offline/art_library_old-frame.db"
    hass_storage["core.config_entries"] = document
    path = Path(hass.config.path(".storage", "core.config_entries"))
    before = _file_state(path)
    hass.set_state(CoreState.starting)
    assert await async_setup_component(hass, DOMAIN, {})
    await hass.config_entries.async_initialize()
    entry = hass.config_entries.async_get_entry(FRAME_ID)

    assert not await hass.config_entries.async_setup(FRAME_ID)
    assert entry.state is ConfigEntryState.SETUP_ERROR
    assert "version 4.2, unfinished upgrade" in entry.reason
    assert "install Frame Curator 4.9.0" in entry.reason
    assert entry.data == record["data"]
    hass.bus.async_fire(EVENT_HOMEASSISTANT_FINAL_WRITE)
    await hass.async_block_till_done()
    assert _file_state(path) == before
    assert not Path(hass.config.path(DOMAIN, f"art_library_{FRAME_ID}.db")).exists()


@pytest.mark.no_library
@pytest.mark.parametrize(
    ("version", "minor_version", "disabled"),
    [(2, 1, False), (3, 1, False), (4, 1, False), (4, 1, True)],
    ids=["2.1", "3.1", "4.1", "4.1-disabled"],
)
async def test_config_entry_before_4_2_is_refused_and_unchanged(
    hass, hass_storage, caplog, monkeypatch, version, minor_version, disabled,
):
    document = _stored_entries(hass, (FRAME_ID,))
    record, = document["data"]["entries"]
    record.update(version=version, minor_version=minor_version, options={"resize_mode": "crop"})
    if disabled:
        record["disabled_by"] = "user"
    hass_storage["core.config_entries"] = document
    path = Path(hass.config.path(".storage", "core.config_entries"))
    before = _file_state(path)
    hass.set_state(CoreState.starting)
    assert await async_setup_component(hass, DOMAIN, {})
    await hass.config_entries.async_initialize()
    entry = hass.config_entries.async_get_entry(FRAME_ID)
    monkeypatch.setattr(
        frame_curator, "async_setup_entry", AsyncMock(side_effect=AssertionError("Old entry reached setup"))
    )

    if disabled:
        assert entry.disabled_by is ConfigEntryDisabler.USER
        assert not await hass.config_entries.async_setup(FRAME_ID)
        assert entry.state is ConfigEntryState.NOT_LOADED
        assert _file_state(path) == before
        assert not await hass.config_entries.async_set_disabled_by(FRAME_ID, None)
    else:
        assert not await hass.config_entries.async_setup(FRAME_ID)
    assert entry.state is ConfigEntryState.MIGRATION_ERROR
    assert (entry.version, entry.minor_version) == (version, minor_version)
    assert entry.data == record["data"]
    assert entry.options == {"resize_mode": "crop"}
    assert entry.reason == (
        f'The config entry "{record["title"]}" (version {version}.{minor_version}) '
        "is in a format from before Frame Curator 4.9.0, which this version cannot read. "
        "Before you update again, install Frame Curator 4.9.0, enable the entry if it is disabled, "
        "and start Home Assistant until the upgrade is complete. "
        "An enrolled Primary may need offline maintenance in 4.9.0."
    )
    assert sum(entry.reason in message.getMessage() for message in caplog.records) == 1

    hass.bus.async_fire(EVENT_HOMEASSISTANT_FINAL_WRITE)
    await hass.async_block_till_done()
    if disabled:
        written, = hass_storage["core.config_entries"]["data"]["entries"]
        assert written == {**record, "disabled_by": None}
    else:
        assert _file_state(path) == before


@pytest.mark.no_library
@pytest.mark.parametrize("old_shape", ["columns", "trigger"])
async def test_older_library_database_is_refused_and_left_untouched(
    hass, hass_storage, caplog, monkeypatch, old_shape,
):
    path = Path(hass.config.path(DOMAIN, "art_library.db"))
    _seed_sql(path.with_name("library_replica.db"), "replica")
    if old_shape == "trigger":
        _seed_sql(path, "library-fresh")
        with closing(sqlite3.connect(path)) as conn:
            conn.executescript("""
                DROP TRIGGER local_art_rev_upd;
                CREATE TRIGGER local_art_rev_upd AFTER UPDATE OF
                    tags, description, processed_at, width, height, file_size, sha256, file_path
                ON local_art BEGIN SELECT 1; END;
                """)
    else:
        with closing(sqlite3.connect(path)) as conn:
            conn.executescript("""
                CREATE TABLE local_art (
                    file_path TEXT PRIMARY KEY, tags TEXT, description TEXT, processed_at TIMESTAMP,
                    width INTEGER, height INTEGER, file_size INTEGER
                );
                INSERT INTO local_art (file_path, tags) VALUES ('/golden/old.jpg', 'ochre');
                """)
    before = {db: _file_state(db) for db in path.parent.iterdir()}

    hass_storage["core.config_entries"] = _stored_entries(hass, (PRIMARY_ID,))
    hass.set_state(CoreState.starting)
    monkeypatch.setattr(library_runtime, "CACHE_DIR", Path(hass.config.path("test-cache")))
    assert await async_setup_component(hass, DOMAIN, {})
    await hass.config_entries.async_initialize()
    entry = hass.config_entries.async_get_entry(PRIMARY_ID)
    assert not await hass.config_entries.async_setup(PRIMARY_ID)
    assert entry.state is ConfigEntryState.SETUP_ERROR
    assert entry.reason == (
        "The library database art_library.db (version not recorded) "
        "is in a format from before Frame Curator 4.9.0, which this version cannot read. "
        "Before you update again, install Frame Curator 4.9.0, enable the entry if it is disabled, "
        "and start Home Assistant until the upgrade is complete. "
        "An enrolled Primary may need offline maintenance in 4.9.0."
    )
    assert sum(entry.reason in record.getMessage() for record in caplog.records) == 1
    assert {db: _file_state(db) for db in path.parent.iterdir()} == before


def test_older_replica_is_refused_and_left_untouched(tmp_path):
    path = _seed_sql(tmp_path / "library_replica.db", "replica")
    with closing(sqlite3.connect(path)) as conn:
        conn.execute("ALTER TABLE replica DROP COLUMN focus")
    before = _file_state(path)

    with pytest.raises(ConfigEntryError) as caught:
        library_runtime._prepare_replica(str(path))

    assert str(caught.value) == (
        "The library copy library_replica.db (version unknown) "
        "is in a format from before Frame Curator 4.9.0, which this version cannot read. "
        "Before you update again, install Frame Curator 4.9.0, enable the entry if it is disabled, "
        "and start Home Assistant until the upgrade is complete. "
        "An enrolled Primary may need offline maintenance in 4.9.0."
    )
    assert _file_state(path) == before


@pytest.mark.no_library
@pytest.mark.parametrize("enrolled", [False, True], ids=["standalone", "enrolled"])
@pytest.mark.parametrize(("version", "minor"), [(1, 1), (2, 0)], ids=["1.1", "2.0"])
async def test_older_saved_rotations_are_refused_and_left_untouched(hass, hass_storage, caplog, enrolled, version, minor):
    hass_storage[STORAGE_KEY] = {
        "version": version,
        "minor_version": minor,
        "key": STORAGE_KEY,
        "data": {"rotations": [{"name": "Winter", "rule": "snow"}]},
    }
    path = Path(hass.config.path(".storage", STORAGE_KEY))
    before = _file_state(path)
    saved = SavedRotations(hass, validate_storage=(lambda: None) if enrolled else None)

    await saved.async_load()
    hass.bus.async_fire(EVENT_HOMEASSISTANT_FINAL_WRITE)
    await hass.async_block_till_done()

    recovery = (
        "and start Home Assistant. Then save one change to your saved rotations to rewrite the file."
        if enrolled else "and start Home Assistant until the upgrade is complete."
    )
    message = (
        f"The saved rotations file (version {version}.{minor}) "
        "is in a format from before Frame Curator 4.9.0, which this version cannot read. "
        "Before you update again, install Frame Curator 4.9.0, enable the entry if it is disabled, "
        f"{recovery} "
        "An enrolled Primary may need offline maintenance in 4.9.0."
    )
    assert _file_state(path) == before
    assert saved.list() == []
    assert sum(message in record.getMessage() for record in caplog.records if record.levelname == "WARNING") == 1


def test_new_library_database_has_the_4_9_0_shape(tmp_path):
    golden = load_sql(tmp_path, "library-fresh")
    path = tmp_path / "art_library.db"
    library_db.prepare_library_database(str(path))
    with closing(sqlite3.connect(golden)) as actual, closing(sqlite3.connect(path)) as expected:
        primary_writer._compare_schema(actual, expected)
        for table in ("local_art", "local_art_deleted", "library_meta"):
            pragma = f"PRAGMA table_xinfo({table})"
            assert actual.execute(pragma).fetchall() == expected.execute(pragma).fetchall()
        assert expected.execute("PRAGMA user_version").fetchone() == (0,)
        meta = dict(expected.execute("SELECT key, value FROM library_meta"))
        assert meta.keys() == {"epoch", "next_revision"}
        assert len(bytes.fromhex(meta["epoch"])) == 16
        assert meta["next_revision"] == "1"
        objects = "SELECT type, name FROM sqlite_schema WHERE sql IS NOT NULL ORDER BY type, name"
        assert actual.execute(objects).fetchall() == expected.execute(objects).fetchall()


@pytest.mark.parametrize("suppression", [True, False])
def test_enrolled_schema_check_accepts_4_9_0_library_with_extra_table(tmp_path, suppression):
    path = load_sql(tmp_path, "library-upgraded")
    with closing(sqlite3.connect(path)) as actual, closing(sqlite3.connect(":memory:")) as expected:
        if not suppression:
            actual.execute("ALTER TABLE local_art DROP COLUMN suppressed_tags")
        library_db.ensure_library_schema(expected)
        primary_writer._compare_schema(actual, expected)


@pytest.mark.parametrize(
    ("version", "shape"),
    [(0, "old"), (0, "complete"), (1, "missing-name"), (2, "complete")],
    ids=["legacy-columns", "frame-db-user-version-0", "missing-current-column", "newer-version"],
)
async def test_incompatible_frame_database_is_refused_and_left_untouched(hass, version, shape):
    path = Path(hass.config.path(DOMAIN, f"art_library_{FRAME_ID}.db"))
    if shape == "old":
        path.parent.mkdir(exist_ok=True)
    else:
        _seed_sql(path, "frame-fresh")
    with closing(sqlite3.connect(path)) as conn:
        if shape == "old":
            conn.executescript(
                "CREATE TABLE art_library (content_id TEXT PRIMARY KEY, date_added, last_seen, source);"
                "INSERT INTO art_library VALUES ('MY_OLD', 'yesterday', 'today', 'a.jpg');"
            )
        elif shape == "missing-name":
            conn.execute("ALTER TABLE art_library DROP COLUMN name")
        # Refusal must not remove a leftover table during entry preparation.
        conn.execute("CREATE TABLE local_art (file_path TEXT)")
        conn.execute(f"PRAGMA user_version = {version}")
    before = _file_state(path)

    frame_path, local_path = await async_prepare_entry_database(hass, FRAME_ID)
    assert Path(frame_path) == path
    local_before = _file_state(Path(local_path)) if Path(local_path).exists() else None
    client = SamsungFrameClient(hass, "192.0.2.25", "fake-token")
    client.set_db_path(frame_path)
    client.set_local_db_path(local_path)
    with pytest.raises(ConfigEntryError) as caught:
        await client.async_initialize_database()

    if version == 2:
        assert str(caught.value) == (
            f"The frame database {path.name} (version 2) was made by a newer version of Frame Curator "
            "and this version cannot read it."
        )
    else:
        assert str(caught.value) == (
            f"The frame database {path.name} (version {version}) "
            "is in a format from before Frame Curator 4.9.0, which this version cannot read. "
            "Before you update again, install Frame Curator 4.9.0, enable the entry if it is disabled, "
            "and start Home Assistant until the upgrade is complete. "
            "An enrolled Primary may need offline maintenance in 4.9.0."
        )
    assert _file_state(path) == before
    assert (_file_state(Path(local_path)) if Path(local_path).exists() else None) == local_before


async def test_new_frame_database_does_not_copy_the_shared_database(hass):
    shared = Path(hass.config.path(DOMAIN, "art_library.db"))
    _seed_sql(shared, "frame-fresh")
    before = _file_state(shared)

    frame_path, local_path = await async_prepare_entry_database(hass, FRAME_ID)

    assert Path(frame_path).parent == shared.parent
    assert Path(local_path) == shared
    assert not Path(frame_path).exists()
    assert _file_state(shared) == before


async def test_new_frame_database_has_the_4_9_0_shape(hass, tmp_path):
    path = tmp_path / "frame.db"
    client = SamsungFrameClient(hass, "192.0.2.25", "fake-token")
    client.set_db_path(str(path))
    await client.async_initialize_database(frame_only=True)

    def schema(db_path):
        with closing(sqlite3.connect(db_path.as_uri() + "?mode=ro", uri=True)) as conn:
            version = conn.execute("PRAGMA user_version").fetchone()[0]
            # Compare the stored SQL exactly, including whitespace. Implicit
            # indexes have NULL SQL but must still appear in the same schema.
            objects = conn.execute(
                "SELECT type, name, tbl_name, sql FROM sqlite_schema ORDER BY type, name"
            ).fetchall()
            return version, objects

    assert schema(path) == schema(load_sql(tmp_path, "frame-fresh"))


async def test_frame_database_creation_recovers_after_interruption_before_version_write(
    hass, tmp_path, monkeypatch,
):
    path = tmp_path / "frame.db"
    connect = sqlite3.connect

    class InterruptedConnection(sqlite3.Connection):
        def execute(self, sql, parameters=(), /):
            if sql.startswith("PRAGMA user_version") and "=" in sql:
                super().execute("SELECT content_id FROM art_library")
                raise sqlite3.OperationalError("interrupted before the version write")
            return super().execute(sql, parameters)

    first = SamsungFrameClient(hass, "192.0.2.25", "fake-token")
    first.set_db_path(str(path))
    with monkeypatch.context() as patch:
        patch.setattr(sqlite3, "connect", lambda *args, **kwargs: connect(
            *args, factory=InterruptedConnection, **kwargs,
        ))
        with pytest.raises(sqlite3.OperationalError, match="interrupted before the version write"):
            await first.async_initialize_database(frame_only=True)

    before_restart = snapshot(path)
    restarted = SamsungFrameClient(hass, "192.0.2.25", "fake-token")
    restarted.set_db_path(str(path))
    await restarted.async_initialize_database(frame_only=True)

    assert before_restart == (0, ["BEGIN TRANSACTION;", "COMMIT;"])
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as conn:
        assert conn.execute("PRAGMA user_version").fetchone() == (1,)
        assert conn.execute("SELECT COUNT(*) FROM art_library").fetchone() == (0,)
