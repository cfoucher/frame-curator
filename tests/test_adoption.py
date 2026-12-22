"""3.0.0 data adoption from the 2.x folder (spec tests A1-A6).

The 2.x integration kept its databases in ``<config>/<LEGACY_DB_DIR>/``. 3.0
copies them (never moves them) into ``<config>/frame_curator/``: the library
in the config flow, a frame's database at its first setup.
"""

from __future__ import annotations

import os
import shutil
import sqlite3
import stat
from contextlib import closing
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from homeassistant import config_entries
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.exceptions import ConfigEntryError
from homeassistant.helpers import issue_registry as ir

import custom_components.frame_curator as api_init
from custom_components.frame_curator import adoption, frame_store
from custom_components.frame_curator.bridge import PairResult
from custom_components.frame_curator.const import (
    CONF_ADOPT_FRAME_DB,
    CONF_ADOPT_LEGACY_LIBRARY,
    CONF_ADOPTED,
    CONF_ADOPTED_FROM,
    CONF_ADOPTED_ROWS,
    CONF_KIND,
    CONF_ROLE,
    DB_DIR,
    DOMAIN,
    KIND_LIBRARY,
    LEGACY_DB_DIR,
    LEGACY_DOMAIN,
    RESULT_SUCCESS,
    ROLE_PRIMARY,
)
from custom_components.frame_curator.playlist import Playlist
from tests.ha_helpers import MockConfigEntry

_SETUP = "custom_components.frame_curator.async_setup_entry"
_FLOW = "custom_components.frame_curator.config_flow"
FOLDERS = {"library_dir": "/media/FrameArt/library", "inbox_dir": "/media/FrameArt/inbox", "ai_provider": "none"}
OLD_ID = "01M85QH13M6MTV0H586DPXEWWM"


# -- fixtures: 2.x databases ---------------------------------------------------


def _make_library(directory: Path, rows: int = 3) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(directory / "art_library.db")) as conn, conn:
        conn.execute("CREATE TABLE local_art (name TEXT PRIMARY KEY, tags TEXT)")
        conn.execute("CREATE TABLE local_art_deleted (name TEXT)")
        conn.execute("CREATE TABLE library_meta (key TEXT PRIMARY KEY, value TEXT)")
        conn.executemany("INSERT INTO local_art VALUES (?, ?)", [(f"{i}.jpg", "festive") for i in range(rows)])
        conn.execute("INSERT INTO library_meta VALUES ('schema', '4')")
    with closing(sqlite3.connect(directory / "library_replica.db")) as conn, conn:
        conn.execute("CREATE TABLE replica (name TEXT PRIMARY KEY)")
        conn.execute("CREATE TABLE replica_meta (key TEXT, value TEXT)")
        conn.executemany("INSERT INTO replica VALUES (?)", [("a.jpg",), ("b.jpg",)])


def _make_frame_db(path: Path, rule="festive, holiday decoration", names=("a.jpg", "b.jpg", "c.jpg"), cursor=1):
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.execute(
            "CREATE TABLE art_library (content_id TEXT PRIMARY KEY, source_file TEXT, "
            "on_tv INTEGER, name TEXT, crop_fp TEXT)"
        )
        conn.execute("INSERT INTO art_library VALUES ('MY_F0001', '/media/frameart_cache/a.jpg', 1, 'a.jpg', 'fp')")
        frame_store.ensure_frame_schema(conn)
        frame_store.save_playlist(conn, Playlist(list(names), cursor))
        frame_store.set_rule(conn, rule)
        frame_store.set_auto_shuffle(conn, True)
        conn.execute("INSERT INTO frame_favorite VALUES ('b.jpg')")
        conn.executemany(
            "INSERT INTO shown VALUES (?, ?)",
            [("a.jpg", "2026-12-04T10:00:00"), ("b.jpg", "2026-12-05T08:30:00")],
        )
    return path


def _dump(path) -> dict[str, list]:
    with closing(sqlite3.connect(f"file:{path}?mode=ro", uri=True)) as conn:
        tables = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]
        return {t: sorted(conn.execute(f"SELECT * FROM {t}").fetchall(), key=repr) for t in tables}


def _fingerprint(directory: Path) -> dict[str, tuple[bytes, int]]:
    return {p.name: (p.read_bytes(), p.stat().st_mtime_ns) for p in sorted(directory.iterdir())}


def _integrity(path) -> str:
    with closing(sqlite3.connect(path)) as conn:
        return conn.execute("PRAGMA integrity_check").fetchone()[0]


@pytest.fixture
def config_dir(hass, tmp_path):
    hass.config.config_dir = str(tmp_path)
    return tmp_path


# -- copy helper -----------------------------------------------------------------


def test_copy_database_verifies_and_leaves_the_source(tmp_path):
    src = _make_frame_db(tmp_path / "old" / f"art_library_{OLD_ID}.db")
    before = _fingerprint(src.parent)
    dst = tmp_path / "new" / "art_library_NEW.db"

    counts = adoption.copy_database(str(src), str(dst))

    assert counts == {"art_library": 1, "frame_favorite": 1, "frame_state": 3, "playlist": 3, "shown": 2}
    assert _dump(dst) == _dump(src)
    assert _integrity(dst) == "ok"
    assert _fingerprint(src.parent) == before
    assert sorted(p.name for p in dst.parent.iterdir()) == ["art_library_NEW.db"]


def test_copy_database_counts_tables_with_a_quote_in_the_name(tmp_path):
    src = tmp_path / "old.db"
    dst = tmp_path / "new.db"
    with closing(sqlite3.connect(src)) as conn, conn:
        conn.execute('CREATE TABLE "old""notes" (note TEXT)')
        conn.execute('INSERT INTO "old""notes" VALUES (?)', ("keep me",))

    assert adoption.copy_database(str(src), str(dst)) == {'old"notes': 1}
    with closing(sqlite3.connect(dst)) as conn:
        assert conn.execute('SELECT note FROM "old""notes"').fetchall() == [("keep me",)]


def test_copy_database_replays_a_hot_journal_on_a_copy(tmp_path):
    """An interrupted 2.x write: the copy is the rolled-back state; the source keeps its journal."""
    live = tmp_path / "live" / "art_library.db"
    _make_library(live.parent, rows=3)
    src_dir = tmp_path / "old"
    src_dir.mkdir()
    conn = sqlite3.connect(live, isolation_level=None)
    try:
        conn.execute("PRAGMA cache_size=1")
        conn.execute("BEGIN")
        conn.executemany("INSERT INTO local_art VALUES (?, ?)", [(f"x{i}.jpg", "y" * 500) for i in range(400)])
        journal = Path(f"{live}-journal")
        assert journal.exists() and journal.stat().st_size > 0
        # Crash here: the file and its hot journal are what 2.x leaves behind.
        shutil.copyfile(live, src_dir / "art_library.db")
        shutil.copyfile(journal, src_dir / "art_library.db-journal")
    finally:
        conn.close()
    before = _fingerprint(src_dir)
    dst = tmp_path / "new" / "art_library.db"

    counts = adoption.copy_database(str(src_dir / "art_library.db"), str(dst))

    assert counts["local_art"] == 3
    assert _integrity(dst) == "ok"
    assert _fingerprint(src_dir) == before
    assert not Path(f"{dst}-journal").exists()


def test_copy_database_failure_leaves_nothing(tmp_path):
    src = tmp_path / "old" / "art_library.db"
    src.parent.mkdir()
    src.write_bytes(b"not a database" * 100)
    before = _fingerprint(src.parent)
    dst = tmp_path / "new" / "art_library.db"

    with pytest.raises(adoption.AdoptionError):
        adoption.copy_database(str(src), str(dst))

    assert not dst.parent.exists() or list(dst.parent.iterdir()) == []
    assert _fingerprint(src.parent) == before


def test_copy_database_count_mismatch_fails(tmp_path):
    src = _make_frame_db(tmp_path / "old" / "art_library_X.db")
    dst = tmp_path / "new" / "art_library_Y.db"
    with (
        patch.object(adoption, "table_counts", side_effect=[{"playlist": 3}, {"playlist": 2}]),
        pytest.raises(adoption.AdoptionError, match="playlist"),
    ):
        adoption.copy_database(str(src), str(dst))
    assert not dst.parent.exists() or list(dst.parent.iterdir()) == []


def test_copy_database_replaces_atomically_and_syncs_the_directory(tmp_path):
    """The file is never deleted first: os.replace overwrites it; only a stray journal goes."""
    src = _make_frame_db(tmp_path / "old" / "art_library_X.db")
    dst = tmp_path / "new" / "art_library_Y.db"
    dst.parent.mkdir()
    dst.write_bytes(b"previous")
    Path(f"{dst}-journal").write_bytes(b"stray journal")
    seen: list[tuple[bool, bool]] = []
    real_replace = os.replace

    def _replace(a, b):
        seen.append((os.path.exists(b), os.path.exists(f"{b}-journal")))
        return real_replace(a, b)

    synced: list[int] = []
    real_fsync = os.fsync

    def _fsync(fd):
        synced.append(os.fstat(fd).st_mode)
        return real_fsync(fd)

    with patch.object(adoption.os, "replace", side_effect=_replace), patch.object(adoption.os, "fsync", side_effect=_fsync):
        adoption.copy_database(str(src), str(dst))

    assert seen == [(True, False)]  # dst still there at replace time; the journal was removed
    assert any(stat.S_ISDIR(mode) for mode in synced)  # the directory entry is durable
    assert _dump(dst) == _dump(src)


def test_cleanup_errors_do_not_hide_the_real_error(tmp_path, caplog):
    src = tmp_path / "old" / "art_library.db"
    src.parent.mkdir()
    src.write_bytes(b"not a database" * 100)
    dst = tmp_path / "new" / "art_library.db"
    real_remove = os.remove

    def _remove(path):
        if os.path.exists(path) and ".adopt-" in str(path):
            raise PermissionError(13, "Permission denied", str(path))
        return real_remove(path)

    with patch.object(adoption.os, "remove", side_effect=_remove), pytest.raises(adoption.AdoptionError) as err:
        adoption.copy_database(str(src), str(dst))

    assert "not a database" in str(err.value)
    assert "Permission denied" in caplog.text


def test_adopt_library_is_all_or_nothing(tmp_path):
    _make_library(tmp_path / "old")
    (tmp_path / "old" / "library_replica.db").write_bytes(b"garbage" * 200)

    with pytest.raises(adoption.AdoptionError, match="library_replica.db"):
        adoption.adopt_library(str(tmp_path / "old"), str(tmp_path / "new"))

    assert not (tmp_path / "new" / "art_library.db").exists()


def test_scan_frame_dbs_labels_from_contents(tmp_path):
    _make_frame_db(tmp_path / f"art_library_{OLD_ID}.db")
    _make_library(tmp_path)  # art_library.db and the replica are not frame databases

    [found] = adoption.scan_frame_dbs(str(tmp_path))

    assert found.path == str(tmp_path / f"art_library_{OLD_ID}.db")
    assert found.label == (
        f"{OLD_ID[:8]}… — rule 'festive, holiday decoration', 3 in playlist, last shown 2026-12-05"
    )
    assert adoption.scan_frame_dbs(str(tmp_path / "missing")) == []


# -- A1-A3: library adoption in the config flow ---------------------------------


async def _library_primary_form(hass):
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"next_step_id": "library"})
    return await hass.config_entries.flow.async_configure(result["flow_id"], {"next_step_id": "library_primary"})


def _schema_keys(result) -> dict[str, object]:
    return {str(key): key for key in result["data_schema"].schema}


async def test_a1_library_adoption_copies_both_databases(hass, config_dir):
    legacy = config_dir / LEGACY_DB_DIR
    _make_library(legacy)
    before = _fingerprint(legacy)

    result = await _library_primary_form(hass)
    key = _schema_keys(result)[CONF_ADOPT_LEGACY_LIBRARY]
    assert key.default() is True
    with patch(_SETUP, return_value=True):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {**FOLDERS, CONF_ADOPT_LEGACY_LIBRARY: True}
        )

    assert result["type"] == FlowResultType.CREATE_ENTRY
    new = config_dir / DB_DIR
    for name in ("art_library.db", "library_replica.db"):
        assert _dump(new / name) == _dump(legacy / name)
        assert _integrity(new / name) == "ok"
    assert _fingerprint(legacy) == before
    entry = result["result"]
    assert entry.data[CONF_ADOPTED_FROM] == str(legacy)
    assert entry.data[CONF_ADOPTED_ROWS]["art_library.db"]["local_art"] == 3
    assert entry.data[CONF_ADOPTED_ROWS]["library_replica.db"]["replica"] == 2
    assert CONF_ADOPT_LEGACY_LIBRARY not in entry.options
    assert sorted(p.name for p in new.iterdir()) == ["art_library.db", "library_replica.db"]


async def test_a2_not_offered_when_the_new_library_exists(hass, config_dir):
    _make_library(config_dir / LEGACY_DB_DIR)
    _make_library(config_dir / DB_DIR, rows=1)

    result = await _library_primary_form(hass)

    assert CONF_ADOPT_LEGACY_LIBRARY not in _schema_keys(result)


async def test_a2_not_offered_without_old_data(hass, config_dir):
    result = await _library_primary_form(hass)
    assert CONF_ADOPT_LEGACY_LIBRARY not in _schema_keys(result)


async def test_a2_unticked_starts_an_empty_library(hass, config_dir):
    _make_library(config_dir / LEGACY_DB_DIR)

    result = await _library_primary_form(hass)
    with patch(_SETUP, return_value=True):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {**FOLDERS, CONF_ADOPT_LEGACY_LIBRARY: False}
        )

    assert result["type"] == FlowResultType.CREATE_ENTRY
    assert not (config_dir / DB_DIR / "art_library.db").exists()
    assert CONF_ADOPTED_FROM not in result["result"].data


async def test_a3_corrupt_source_shows_adopt_failed_and_creates_nothing(hass, config_dir):
    legacy = config_dir / LEGACY_DB_DIR
    _make_library(legacy)
    (legacy / "art_library.db").write_bytes(b"not a database" * 100)
    before = _fingerprint(legacy)

    result = await _library_primary_form(hass)
    with patch(_SETUP, return_value=True) as setup:
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {**FOLDERS, CONF_ADOPT_LEGACY_LIBRARY: True}
        )

    assert result["type"] == FlowResultType.FORM
    assert result["step_id"] == "library_primary"
    assert result["errors"] == {"base": "adopt_failed"}
    assert "art_library.db" in result["description_placeholders"]["reason"]
    assert hass.config_entries.async_entries(DOMAIN) == []
    setup.assert_not_called()
    new = config_dir / DB_DIR
    assert not new.exists() or list(new.iterdir()) == []
    assert _fingerprint(legacy) == before

    # Unticking the box gets past it.
    with patch(_SETUP, return_value=True):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {**FOLDERS, CONF_ADOPT_LEGACY_LIBRARY: False}
        )
    assert result["type"] == FlowResultType.CREATE_ENTRY


async def test_a3_count_mismatch_shows_adopt_failed(hass, config_dir):
    _make_library(config_dir / LEGACY_DB_DIR)
    result = await _library_primary_form(hass)
    with patch.object(adoption, "table_counts", side_effect=[{"local_art": 3}, {"local_art": 2}]):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {**FOLDERS, CONF_ADOPT_LEGACY_LIBRARY: True}
        )
    assert result["errors"] == {"base": "adopt_failed"}
    assert hass.config_entries.async_entries(DOMAIN) == []


# -- A4: frame adoption step -------------------------------------------------------


def _library_entry() -> MockConfigEntry:
    return MockConfigEntry(
        domain=DOMAIN,
        version=4,
        unique_id="library",
        title="Frame Curator library",
        data={CONF_KIND: KIND_LIBRARY, CONF_ROLE: ROLE_PRIMARY},
    )


async def _pair_frame(hass):
    _library_entry().add_to_hass(hass)
    info = {"device": {"duid": "uuid:frame", "modelName": "QN55LS03BAFXZC"}}
    with (
        patch(f"{_FLOW}.async_probe_device_info", AsyncMock(return_value=(8002, info))),
        patch(f"{_FLOW}.async_try_connect", AsyncMock(return_value=PairResult(RESULT_SUCCESS, token="T"))),
    ):
        result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {"next_step_id": "frame"})
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"host": "192.0.2.10", "name": "Living Room Frame"}
        )
        assert result["step_id"] == "pairing"
        with patch(_SETUP, return_value=True):
            return await hass.config_entries.flow.async_configure(result["flow_id"], {})


async def test_a4_no_old_frame_databases_skips_the_step(hass, config_dir):
    _make_library(config_dir / LEGACY_DB_DIR)  # library files only

    result = await _pair_frame(hass)

    assert result["type"] == FlowResultType.CREATE_ENTRY
    assert CONF_ADOPT_FRAME_DB not in result["result"].data
    assert result["result"].title == "Living Room Frame"


async def test_a4_one_old_frame_database_is_preselected(hass, config_dir):
    src = _make_frame_db(config_dir / LEGACY_DB_DIR / f"art_library_{OLD_ID}.db")

    result = await _pair_frame(hass)

    assert result["type"] == FlowResultType.FORM
    assert result["step_id"] == "frame_adopt"
    assert _schema_keys(result)[CONF_ADOPT_FRAME_DB].default() is True
    assert result["description_placeholders"]["candidates"] == (
        f"{OLD_ID[:8]}… — rule 'festive, holiday decoration', 3 in playlist, last shown 2026-12-05"
    )
    with patch(_SETUP, return_value=True):
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {CONF_ADOPT_FRAME_DB: True})
    assert result["type"] == FlowResultType.CREATE_ENTRY
    assert result["result"].data[CONF_ADOPT_FRAME_DB] == str(src)
    assert result["result"].data["token"] == "T"


async def test_a4_one_old_frame_database_can_be_declined(hass, config_dir):
    _make_frame_db(config_dir / LEGACY_DB_DIR / f"art_library_{OLD_ID}.db")
    result = await _pair_frame(hass)
    with patch(_SETUP, return_value=True):
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {CONF_ADOPT_FRAME_DB: False})
    assert result["type"] == FlowResultType.CREATE_ENTRY
    assert CONF_ADOPT_FRAME_DB not in result["result"].data


async def test_a4_two_old_frame_databases_offer_a_dropdown(hass, config_dir):
    legacy = config_dir / LEGACY_DB_DIR
    first = _make_frame_db(legacy / "art_library_01AAAAAAAAAAAAAAAAAAAAAAAA.db", rule="dogs", names=("a.jpg",), cursor=0)
    second = _make_frame_db(legacy / f"art_library_{OLD_ID}.db")

    result = await _pair_frame(hass)

    assert result["step_id"] == "frame_adopt"
    selector = result["data_schema"].schema[_schema_keys(result)[CONF_ADOPT_FRAME_DB]]
    options = selector.config["options"]
    assert [o["value"] for o in options] == [adoption.DONT_ADOPT, str(first), str(second)]
    assert options[1]["label"] == "01AAAAAA… — rule 'dogs', 1 in playlist, last shown 2026-12-05"
    with patch(_SETUP, return_value=True):
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {CONF_ADOPT_FRAME_DB: str(second)})
    assert result["result"].data[CONF_ADOPT_FRAME_DB] == str(second)


async def test_a4_dropdown_dont_adopt(hass, config_dir):
    legacy = config_dir / LEGACY_DB_DIR
    _make_frame_db(legacy / "art_library_01AAAAAAAAAAAAAAAAAAAAAAAA.db")
    _make_frame_db(legacy / f"art_library_{OLD_ID}.db")
    result = await _pair_frame(hass)
    with patch(_SETUP, return_value=True):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_ADOPT_FRAME_DB: adoption.DONT_ADOPT}
        )
    assert CONF_ADOPT_FRAME_DB not in result["result"].data


# -- A5: frame adoption at setup -----------------------------------------------------


def _frame_client():
    client = MagicMock()
    client.token = "SAVED"
    client.async_initialize_database = AsyncMock()
    client.async_connect_and_pair = AsyncMock()
    client.async_disconnect = AsyncMock()
    return client


async def _setup_frame(hass, tmp_path, entry, prepare_seen):
    real_prepare = api_init.async_prepare_entry_database

    async def _prepare(hass_, entry_id):
        dst = tmp_path / DB_DIR / f"art_library_{entry_id}.db"
        prepare_seen.append(dst.exists())
        return await real_prepare(hass_, entry_id)

    with (
        patch.object(hass.config, "path", side_effect=lambda *parts: str(tmp_path.joinpath(*parts))),
        patch("custom_components.frame_curator.api.SamsungFrameClient", return_value=_frame_client()),
        patch.object(hass.config_entries, "async_forward_entry_setups", AsyncMock()),
        patch("custom_components.frame_curator.async_prepare_entry_database", side_effect=_prepare),
    ):
        return await api_init.async_setup_entry(hass, entry)


async def test_a5_frame_database_adopted_before_prepare(hass, tmp_path, library_loaded):
    # Any folder works as the source (the D2 dry run uses copies elsewhere).
    src = _make_frame_db(tmp_path / "copies" / f"art_library_{OLD_ID}.db")
    before = _dump(src)
    # The shared library DB a missing frame DB would be seeded from.
    shared = tmp_path / DB_DIR / "art_library.db"
    shared.parent.mkdir(parents=True)
    with closing(sqlite3.connect(shared)) as conn, conn:
        conn.execute("CREATE TABLE art_library (content_id TEXT PRIMARY KEY, source_file TEXT)")
        conn.execute("INSERT INTO art_library VALUES ('SEEDED', '/x.jpg')")
    entry = MockConfigEntry(domain=DOMAIN, data={"host": "192.0.2.10", "token": "SAVED", CONF_ADOPT_FRAME_DB: str(src)})
    entry.add_to_hass(hass)
    seen: list[bool] = []

    assert await _setup_frame(hass, tmp_path, entry, seen)

    assert seen == [True]  # the copy was in place when prepare ran
    dst = tmp_path / DB_DIR / f"art_library_{entry.entry_id}.db"
    after = _dump(dst)
    # 3.4.0: the frame runtime that set-up starts claims the DB's first
    # generation; every adopted row is unchanged.
    assert ("generation", "1") in after["frame_state"]
    after["frame_state"] = [row for row in after["frame_state"] if row[0] != "generation"]
    for table in ("playlist", "frame_state", "frame_favorite", "shown", "art_library"):
        assert after[table] == before[table], table
    assert ("SEEDED", "/x.jpg") not in after["art_library"]
    assert entry.data[CONF_ADOPTED] is True
    assert entry.data[CONF_ADOPTED_ROWS]["playlist"] == 3
    assert entry.runtime_data.frame.playlist() == Playlist(["a.jpg", "b.jpg", "c.jpg"], 1)
    assert _dump(src) == before

    with patch.object(hass.config_entries, "async_unload_platforms", AsyncMock(return_value=True)):
        assert await api_init.async_unload_entry(hass, entry)


async def test_a5_second_setup_does_not_copy_again(hass, tmp_path):
    src = _make_frame_db(tmp_path / "copies" / f"art_library_{OLD_ID}.db")
    entry = MockConfigEntry(domain=DOMAIN, data={"host": "h", CONF_ADOPT_FRAME_DB: str(src), CONF_ADOPTED: True})
    entry.add_to_hass(hass)
    with (
        patch.object(hass.config, "path", side_effect=lambda *parts: str(tmp_path.joinpath(*parts))),
        patch.object(adoption, "copy_database") as copy,
    ):
        from custom_components.frame_curator.database import async_adopt_frame_database

        await async_adopt_frame_database(hass, entry)
    copy.assert_not_called()


async def test_a5_existing_frame_database_is_never_overwritten(hass, tmp_path):
    """A crash after the copy (or a manual R-M copy) must not be clobbered."""
    src = _make_frame_db(tmp_path / "copies" / f"art_library_{OLD_ID}.db")
    entry = MockConfigEntry(domain=DOMAIN, data={"host": "h", CONF_ADOPT_FRAME_DB: str(src)})
    entry.add_to_hass(hass)
    dst = _make_frame_db(tmp_path / DB_DIR / f"art_library_{entry.entry_id}.db", rule="newer")
    with patch.object(hass.config, "path", side_effect=lambda *parts: str(tmp_path.joinpath(*parts))):
        from custom_components.frame_curator.database import async_adopt_frame_database

        await async_adopt_frame_database(hass, entry)
    with closing(sqlite3.connect(dst)) as conn:
        assert frame_store.get_rule(conn) == "newer"
    assert entry.data[CONF_ADOPTED] is True


async def test_a5_failure_raises_before_any_database_is_created(hass, tmp_path, library_loaded):
    src = tmp_path / "copies" / f"art_library_{OLD_ID}.db"
    src.parent.mkdir()
    src.write_bytes(b"not a database" * 100)
    entry = MockConfigEntry(domain=DOMAIN, data={"host": "192.0.2.10", "token": "SAVED", CONF_ADOPT_FRAME_DB: str(src)})
    entry.add_to_hass(hass)
    seen: list[bool] = []

    with pytest.raises(ConfigEntryError, match="adopt_failed"):
        await _setup_frame(hass, tmp_path, entry, seen)

    assert seen == []  # prepare never ran, so nothing was seeded
    new = tmp_path / DB_DIR
    assert not new.exists() or list(new.iterdir()) == []
    assert CONF_ADOPTED not in entry.data


# -- A6 and old issues ------------------------------------------------------------------


async def test_a6_flow_aborts_while_old_entries_exist(hass, config_dir):
    MockConfigEntry(domain=LEGACY_DOMAIN, data={}).add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})

    assert result["type"] == FlowResultType.ABORT
    assert result["reason"] == "legacy_entries_present"


async def test_old_domain_issues_are_deleted_at_library_setup(hass, config_dir):
    ir.async_create_issue(hass, LEGACY_DOMAIN, "export_failed", is_fixable=False, severity=ir.IssueSeverity.WARNING, translation_key="x")
    ir.async_create_issue(hass, DOMAIN, "keep_me", is_fixable=False, severity=ir.IssueSeverity.WARNING, translation_key="x")
    from custom_components.frame_curator.library_runtime import async_delete_legacy_issues

    async_delete_legacy_issues(hass)

    registry = ir.async_get(hass)
    assert registry.async_get_issue(LEGACY_DOMAIN, "export_failed") is None
    assert registry.async_get_issue(DOMAIN, "keep_me") is not None


def test_adoption_module_has_no_home_assistant_imports():
    """D1-D3 load adoption.py on its own against copies of the live databases."""
    source = Path(adoption.__file__).read_text(encoding="utf-8")
    assert "homeassistant" not in source
    assert "from ." not in source
    assert os.path.basename(adoption.__file__) == "adoption.py"
