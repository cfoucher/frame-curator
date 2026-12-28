"""Tests for the per-frame playlist store in the frame DB."""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime
from pathlib import Path

import pytest

from custom_components.frame_curator.cache import CACHE_DIR, FrameCache
from custom_components.frame_curator.frame_store import (
    ensure_frame_schema,
    favorites,
    get_rule,
    load_playlist,
    name_roots,
    record_shown,
    save_playlist,
    set_rule,
    toggle_favorite,
    upload_name,
    uploaded_by_name,
)
from custom_components.frame_curator.playlist import Playlist

# Mirrors the art_library table created by api._init_db.
_ART_LIBRARY = """
CREATE TABLE IF NOT EXISTS art_library (
    content_id TEXT PRIMARY KEY,
    created_at TIMESTAMP,
    last_displayed_at TIMESTAMP,
    on_tv INTEGER DEFAULT 0,
    is_favorite INTEGER DEFAULT 0,
    tags TEXT,
    category TEXT,
    source_file TEXT,
    deleted_at TIMESTAMP,
    width INTEGER,
    height INTEGER,
    name TEXT,
    crop_fp TEXT
)
"""


@pytest.fixture
def conn():
    connection = sqlite3.connect(":memory:")
    connection.execute(_ART_LIBRARY)
    connection.execute("PRAGMA user_version = 1")
    ensure_frame_schema(connection)
    connection.commit()
    yield connection
    connection.close()


def _tables(connection) -> set[str]:
    return {
        row[0]
        for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")
    }


def test_schema_creates_tables_and_is_idempotent(conn):
    ensure_frame_schema(conn)
    assert {"playlist", "frame_state", "frame_favorite", "shown"} <= _tables(conn)
    cols = [row[1] for row in conn.execute("PRAGMA table_info(art_library)")]
    assert cols.count("name") == 1


def test_schema_backfills_name_from_source_file():
    connection = sqlite3.connect(":memory:")
    connection.execute(_ART_LIBRARY)
    connection.executemany(
        "INSERT INTO art_library (content_id, on_tv, source_file) VALUES (?, ?, ?)",
        [
            ("MY_F1", 1, "/media/frame/art/sunset.jpg"),
            ("MY_F2", 1, None),
        ],
    )
    ensure_frame_schema(connection, name_roots(["/media/frame/art"]))
    names = dict(connection.execute("SELECT content_id, name FROM art_library"))
    assert names == {"MY_F1": "sunset.jpg", "MY_F2": None}
    connection.close()


def test_backfill_names_url_and_oneoff_uploads_distinctly():
    connection = sqlite3.connect(":memory:")
    connection.execute(_ART_LIBRARY)
    connection.executemany(
        "INSERT INTO art_library (content_id, on_tv, source_file) VALUES (?, 1, ?)",
        [
            ("MY_URL", "https://render.local/sun.jpg?v=2"),
            ("MY_LOCAL", "/media/uploads/sun.jpg"),
            ("MY_DEEP", "/media/frameart_cache/sub/sun.jpg"),
        ],
    )
    ensure_frame_schema(connection, name_roots(["/media/frameart_cache", "/media/frame/library"]))
    names = dict(connection.execute("SELECT content_id, name FROM art_library"))
    assert names == {
        "MY_URL": "oneoff/MY_URL",
        "MY_LOCAL": "oneoff/MY_LOCAL",
        "MY_DEEP": "oneoff/MY_DEEP",
    }
    # Distinct, never a library name, and still listed (so trim can remove them).
    assert set(uploaded_by_name(connection)) == set(names.values())
    # The frame cache refuses such a name, so no library item can carry it.
    with pytest.raises(ValueError):
        FrameCache(Path("/tmp/cache")).path("oneoff/MY_URL")
    connection.close()


def test_cache_and_legacy_library_uploads_keep_basename():
    connection = sqlite3.connect(":memory:")
    connection.execute(_ART_LIBRARY)
    connection.executemany(
        "INSERT INTO art_library (content_id, on_tv, source_file) VALUES (?, 1, ?)",
        [
            ("MY_CACHE", "/media/frameart_cache/a.jpg"),
            ("MY_LEGACY", "/media/FrameArt/library/b.jpg"),
        ],
    )
    ensure_frame_schema(
        connection, name_roots(["/media/frameart_cache", "/media/FrameArt/library/"])
    )
    assert uploaded_by_name(connection) == {"a.jpg": "MY_CACHE", "b.jpg": "MY_LEGACY"}
    # Defaults: only the frame cache folder names library items.
    assert upload_name("MY_X", "/media/frameart_cache/c.jpg", name_roots([CACHE_DIR])) == "c.jpg"
    assert upload_name("MY_X", None, ()) is None
    connection.close()


def test_save_load_round_trip(conn):
    assert load_playlist(conn) == Playlist([], -1)
    save_playlist(conn, Playlist(["a", "b", "c"], 2))
    assert load_playlist(conn) == Playlist(["a", "b", "c"], 2)
    save_playlist(conn, Playlist(["c", "x"], 0))
    assert load_playlist(conn) == Playlist(["c", "x"], 0)
    positions = [row[0] for row in conn.execute("SELECT position FROM playlist ORDER BY position")]
    assert positions == [0, 1]
    save_playlist(conn, Playlist([], -1))
    assert load_playlist(conn) == Playlist([], -1)


def test_save_playlist_is_atomic(conn):
    save_playlist(conn, Playlist(["a", "b"], 1))
    conn.commit()
    with pytest.raises(sqlite3.IntegrityError):
        save_playlist(conn, Playlist(["x", "x"], 0))
    assert load_playlist(conn) == Playlist(["a", "b"], 1)


def test_load_playlist_repairs_bad_cursor(conn):
    save_playlist(conn, Playlist(["a", "b"], 1))
    conn.execute("UPDATE frame_state SET value = '9' WHERE key = 'cursor'")
    assert load_playlist(conn).cursor == 0
    conn.execute("DELETE FROM frame_state WHERE key = 'cursor'")
    assert load_playlist(conn).cursor == 0


def test_rule_round_trip(conn):
    assert get_rule(conn) == ""
    set_rule(conn, "sea+sky-night, favorites")
    assert get_rule(conn) == "sea+sky-night, favorites"
    set_rule(conn, "")
    assert get_rule(conn) == ""


def test_favorites_toggle(conn):
    assert favorites(conn) == set()
    assert toggle_favorite(conn, "a.jpg") is True
    assert toggle_favorite(conn, "b.jpg") is True
    assert favorites(conn) == {"a.jpg", "b.jpg"}
    assert toggle_favorite(conn, "a.jpg") is False
    assert favorites(conn) == {"b.jpg"}


def test_record_shown(conn):
    when = datetime(2026, 11, 30, 12, 0, tzinfo=UTC)
    record_shown(conn, "a.jpg", when)
    record_shown(conn, "a.jpg", when)
    rows = conn.execute("SELECT name, shown_at FROM shown").fetchall()
    assert rows == [("a.jpg", when.isoformat())] * 2


def test_uploaded_by_name_only_on_tv(conn):
    conn.executemany(
        "INSERT INTO art_library (content_id, on_tv, source_file) VALUES (?, ?, ?)",
        [
            ("MY_F1", 1, "/media/art/a.jpg"),
            ("MY_F2", 0, "/media/art/b.jpg"),
            ("MY_F3", 1, None),  # manual upload: no source file
            ("MY_F4", 1, "/media/art/c.jpg"),
        ],
    )
    ensure_frame_schema(conn, name_roots(["/media/art"]))
    assert uploaded_by_name(conn) == {"a.jpg": "MY_F1", "c.jpg": "MY_F4"}


def test_auto_shuffle_round_trip(conn):
    from custom_components.frame_curator.frame_store import (
        get_auto_shuffle,
        set_auto_shuffle,
    )

    assert get_auto_shuffle(conn) is False
    set_auto_shuffle(conn, True)
    assert get_auto_shuffle(conn) is True
    set_auto_shuffle(conn, False)
    assert get_auto_shuffle(conn) is False
