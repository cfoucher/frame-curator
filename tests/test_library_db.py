"""Tests for authoritative library revisions on local_art."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from datetime import datetime

import pytest

from custom_components.frame_curator import library_db
from custom_components.frame_curator.api import SamsungFrameClient
from custom_components.frame_curator.export import restore_export, write_export
from custom_components.frame_curator.library_db import (
    ChangeSet,
    changes_since,
    current_epoch,
    end_rebuild,
    ensure_library_schema,
    library_schema,
    max_revision,
    note_rebuilt_row,
    prepare_library_database,
    published_epoch,
    rotate_epoch,
    start_rebuild,
)

LIB = "/media/FrameArt/library"

def _db(tmp_path) -> sqlite3.Connection:
    conn = sqlite3.connect(tmp_path / "art_library.db")
    conn.row_factory = sqlite3.Row
    ensure_library_schema(conn)
    conn.commit()
    return conn


def _insert(conn, file_path: str, tags: str) -> None:
    # Model a write from outside the integration.
    conn.execute(
        "INSERT OR REPLACE INTO local_art (file_path, tags, description, "
        "processed_at, width, height, file_size) VALUES (?, ?, '', "
        "'2026-11-30T00:00:00', 10, 10, 100)",
        (file_path, tags),
    )
    conn.commit()


def epoch_of(conn) -> str:
    return current_epoch(conn)


def test_metadata_connection_defaults_to_read_only(tmp_path):
    path = tmp_path / "art_library.db"
    prepare_library_database(str(path))

    with library_db.metadata_connection(path) as conn:
        assert conn.execute("SELECT count(*) FROM local_art").fetchone() == (0,)
        with pytest.raises(sqlite3.OperationalError, match="readonly"):
            conn.execute("CREATE TABLE write_check (value INTEGER)")


def test_metadata_connection_can_write_to_an_existing_database(tmp_path):
    path = tmp_path / "art_library.db"
    prepare_library_database(str(path))

    with library_db.metadata_connection(path, "rw") as conn:
        conn.execute("CREATE TABLE write_check (value INTEGER)")

    with library_db.metadata_connection(path) as conn:
        assert conn.execute("SELECT count(*) FROM write_check").fetchone() == (0,)


@pytest.mark.parametrize("mode", ["ro", "rw"])
def test_metadata_connection_does_not_create_missing_database(tmp_path, mode):
    path = tmp_path / "missing.db"
    with pytest.raises(sqlite3.OperationalError, match="unable to open database file"):
        with library_db.metadata_connection(path, mode):
            pytest.fail("The connection opened a missing database")
    assert not path.exists()


def test_insert_update_delete_bump_revision(tmp_path):
    conn = _db(tmp_path)
    _insert(conn, f"{LIB}/a.jpg", "red")
    r1 = max_revision(conn)
    assert r1 >= 1
    conn.execute("update local_art set tags='blue' where name='a.jpg'")
    assert max_revision(conn) > r1
    conn.execute("delete from local_art where name='a.jpg'")
    cs = changes_since(conn, r1, epoch_of(conn))
    assert isinstance(cs, ChangeSet)
    assert cs.deleted == ["a.jpg"] and not cs.full
    assert cs.rows == []
    assert cs.revision == max_revision(conn)


def test_outside_writer_is_caught(tmp_path):
    conn = _db(tmp_path)
    _insert(conn, f"{LIB}/b.jpg", "x")
    _insert(conn, f"{LIB}/other.jpg", "x")
    r = max_revision(conn)
    raw = sqlite3.connect(tmp_path / "art_library.db")  # plain, no helper
    raw.execute("update local_art set tags='y' where name='b.jpg'")
    raw.commit()
    raw.close()
    cs = changes_since(conn, r, epoch_of(conn))
    assert [row["name"] for row in cs.rows] == ["b.jpg"]
    assert cs.rows[0]["tags"] == "y"


def test_since_beyond_current_forces_full(tmp_path):
    conn = _db(tmp_path)
    _insert(conn, f"{LIB}/c.jpg", "x")
    cs = changes_since(conn, 10_000, epoch_of(conn))
    assert cs.full
    assert [row["name"] for row in cs.rows] == ["c.jpg"]


def test_epoch_change_forces_full(tmp_path):
    conn = _db(tmp_path)
    _insert(conn, f"{LIB}/c.jpg", "x")
    assert changes_since(conn, 1, "other-epoch").full


def test_since_none_forces_full_with_row_keys(tmp_path):
    conn = _db(tmp_path)
    _insert(conn, f"{LIB}/c.jpg", "x")
    cs = changes_since(conn, None, None)
    assert cs.full and cs.deleted == []
    assert set(cs.rows[0]) == {
        "name",
        "tags",
        "description",
        "processed_at",
        "width",
        "height",
        "file_size",
        "sha256",
        "focus",
        "revision",
    }
    assert cs.epoch == epoch_of(conn)


@pytest.mark.parametrize("ai_succeeded", [None, True])
async def test_marker_does_not_override_explicit_ai_success(hass, tmp_path, ai_succeeded):
    client = SamsungFrameClient(hass, "frame.local")
    client.set_db_path(str(tmp_path / "art_library.db"))
    path = f"{LIB}/art.jpg"
    await client.async_add_local_art(
        path, "current rotation", "", 1, 1, 3, ai_succeeded=ai_succeeded
    )

    assert await client.async_get_untagged_local_art_paths() == ([] if ai_succeeded else [path])
    with client._get_db() as conn:
        assert conn.execute("SELECT tags, ai_tags FROM local_art").fetchone()[:] == (
            "current rotation", "current rotation"
        )


async def test_insert_only_rejects_null_name_and_rolls_back_revision(hass, tmp_path):
    client = SamsungFrameClient(hass, "frame.local")
    client.set_db_path(str(tmp_path / "art_library.db"))
    existing = f"{LIB}/art.jpg"
    await client.async_add_local_art(existing, "legacy", "Trees", 4, 3, 90)
    with client._get_db() as conn:
        before = changes_since(conn, None, None)
        next_revision = conn.execute("SELECT value FROM library_meta WHERE key='next_revision'").fetchone()[0]

    with pytest.raises(FileExistsError):
        await client.async_add_local_art(
            "/media/elsewhere/art.jpg", "", "", 4, 3, 91, specified_tags="winter", insert_only=True
        )

    assert await client.async_get_local_art_paths() == [existing]
    with client._get_db() as conn:
        assert changes_since(conn, None, None) == before
        assert conn.execute("SELECT value FROM library_meta WHERE key='next_revision'").fetchone()[0] == next_revision


def test_duplicate_basename_insert_keeps_the_existing_name(tmp_path):
    conn = _db(tmp_path)
    _insert(conn, f"{LIB}/dup.jpg", "a")
    _insert(conn, "/media/elsewhere/dup.jpg", "b")
    rows = conn.execute(
        "select file_path, name from local_art order by rowid"
    ).fetchall()
    assert [tuple(r) for r in rows] == [
        (f"{LIB}/dup.jpg", "dup.jpg"),
        ("/media/elsewhere/dup.jpg", None),
    ]


def test_reinsert_clears_tombstone(tmp_path):
    conn = _db(tmp_path)
    _insert(conn, f"{LIB}/d.jpg", "x")
    conn.execute("delete from local_art where name='d.jpg'")
    conn.commit()
    r = max_revision(conn)
    _insert(conn, f"{LIB}/d.jpg", "x")
    cs = changes_since(conn, r, epoch_of(conn))
    assert cs.deleted == []
    assert [row["name"] for row in cs.rows] == ["d.jpg"]
    assert changes_since(conn, 0, epoch_of(conn)).deleted == []


def test_insert_or_replace_bumps_revision_without_tombstone(tmp_path):
    conn = _db(tmp_path)
    _insert(conn, f"{LIB}/e.jpg", "x")
    r = max_revision(conn)
    _insert(conn, f"{LIB}/e.jpg", "y")
    cs = changes_since(conn, r, epoch_of(conn))
    assert cs.deleted == []
    assert [(row["name"], row["tags"]) for row in cs.rows] == [("e.jpg", "y")]


def test_unrelated_column_update_does_not_bump(tmp_path):
    conn = _db(tmp_path)
    _insert(conn, f"{LIB}/f.jpg", "x")
    r = max_revision(conn)
    conn.execute("update local_art set is_favorite=1 where name='f.jpg'")
    assert max_revision(conn) == r


def test_rename_tombstones_old_name(tmp_path):
    conn = _db(tmp_path)
    _insert(conn, f"{LIB}/old.jpg", "x")
    r = max_revision(conn)
    conn.execute(
        "update local_art set file_path=? where name='old.jpg'",
        (f"{LIB}/new.jpg",),
    )
    cs = changes_since(conn, r, epoch_of(conn))
    assert cs.deleted == ["old.jpg"]
    assert [row["name"] for row in cs.rows] == ["new.jpg"]


@pytest.mark.parametrize("shared", [False, True])
async def test_api_schema_setup_adds_revisions(hass, tmp_path, shared):
    """Both api.py schema paths (same DB and shared local DB) add revisions."""
    client = SamsungFrameClient(hass, "1.2.3.4")
    client.set_db_path(str(tmp_path / "frame.db"))
    local_db = tmp_path / ("shared.db" if shared else "frame.db")
    if shared:
        client.set_local_db_path(str(local_db))
    await client.async_initialize_database()
    await client.async_add_local_art(f"{LIB}/api.jpg", "t", "d", 1, 1, 3)

    with closing(sqlite3.connect(local_db)) as conn:
        cs = changes_since(conn, None, None)
        assert [(r["name"], r["tags"]) for r in cs.rows] == [("api.jpg", "t")]
        assert cs.revision == max_revision(conn) >= 1
        columns = {row[1] for row in conn.execute("PRAGMA table_info(local_art)")}
        assert {"specified_tags", "ai_tags", "ai_tagged_at"} <= columns
        specified, ai, tagged_at, processed_at = conn.execute(
            "SELECT specified_tags, ai_tags, ai_tagged_at, processed_at FROM local_art"
        ).fetchone()
        assert (specified, ai, tagged_at) == ("", "t", processed_at)


async def _client_with_stale_frame_copy(hass, tmp_path):
    """Shared library plus a per-frame DB copied from it before cleanup."""
    shared = tmp_path / "shared.db"
    frame = tmp_path / "frame.db"
    seed = SamsungFrameClient(hass, "seed")
    seed.set_db_path(str(shared))
    await seed.async_initialize_database()
    # Old _prepare_entry_database: copy everything, drop only local_art.
    with closing(sqlite3.connect(shared)) as src, closing(
        sqlite3.connect(frame)
    ) as dst:
        src.backup(dst)
        dst.execute("DROP TABLE local_art")
        dst.commit()

    client = SamsungFrameClient(hass, "1.2.3.4")
    client.set_db_path(str(frame))
    client.set_local_db_path(str(shared))
    await client.async_initialize_database()
    await client.async_add_local_art(f"{LIB}/one.jpg", "t", "d", 1, 1, 3)
    return client, shared


async def test_reads_through_get_db_use_shared_library(hass, tmp_path):
    client, shared = await _client_with_stale_frame_copy(hass, tmp_path)
    with closing(sqlite3.connect(shared)) as direct:
        expected_rev = max_revision(direct)
        expected_epoch = current_epoch(direct)
    assert expected_rev >= 1

    with client._get_db() as conn:
        assert library_schema(conn) == "shared_local"
        assert max_revision(conn) == expected_rev
        assert current_epoch(conn) == expected_epoch
        cs = changes_since(conn, 0, expected_epoch)
        assert not cs.full and cs.revision == expected_rev
        assert [r["name"] for r in cs.rows] == ["one.jpg"]
        conn.execute("DELETE FROM shared_local.local_art")
        assert changes_since(conn, expected_rev, expected_epoch).deleted == [
            "one.jpg"
        ]
        new_epoch = rotate_epoch(conn)
    with closing(sqlite3.connect(shared)) as direct:
        assert current_epoch(direct) == new_epoch


def test_library_schema_refuses_ambiguous_connection(tmp_path):
    conn = _db(tmp_path)
    other = tmp_path / "other.db"
    _db_at(other)
    conn.execute("ATTACH DATABASE ? AS other", (str(other),))
    with pytest.raises(sqlite3.OperationalError):
        max_revision(conn)


def _db_at(path) -> None:
    prepare_library_database(str(path))


def test_rotate_epoch_changes_epoch(tmp_path):
    conn = _db(tmp_path)
    _insert(conn, f"{LIB}/g.jpg", "x")
    old = epoch_of(conn)
    new = rotate_epoch(conn)
    assert new != old and epoch_of(conn) == new
    assert changes_since(conn, 0, old).full


def test_a_rebuild_moves_only_the_published_epoch(tmp_path):
    path = tmp_path / "library.db"
    prepare_library_database(str(path))
    with closing(sqlite3.connect(path)) as conn, conn:
        old = current_epoch(conn)
        note_rebuilt_row(conn)  # no rebuild: nothing moves
        assert published_epoch(conn) == old

        start_rebuild(conn)
        new = current_epoch(conn)
        first = published_epoch(conn)
        assert new != old and first == f"{new}.0"
        note_rebuilt_row(conn)
        assert (current_epoch(conn), published_epoch(conn)) == (new, f"{new}.1")
        change = changes_since(conn, max_revision(conn), first)
        assert (change.epoch, change.full) == (f"{new}.1", True)

        end_rebuild(conn)
        assert (current_epoch(conn), published_epoch(conn)) == (new, new)


def test_a_restore_ends_a_rebuild(tmp_path):
    library = tmp_path / "library.db"
    prepare_library_database(str(library))
    with closing(sqlite3.connect(library)) as conn, conn:
        conn.execute("INSERT INTO local_art (file_path) VALUES (?)", (f"{LIB}/a.jpg",))
    backup = write_export(str(library), tmp_path / "export", datetime.now())
    with closing(sqlite3.connect(library)) as conn, conn:
        start_rebuild(conn)

    restore_export(backup, tmp_path / "check.db", LIB, live_db=library)

    with closing(sqlite3.connect(library)) as conn:
        assert published_epoch(conn) == current_epoch(conn)
