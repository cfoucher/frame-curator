"""2.1.0: the card index carries what the card sorts by."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from datetime import UTC, datetime

from custom_components.frame_curator import frame_store
from custom_components.frame_curator.index import build_index_data
from custom_components.frame_curator.replica import apply_changes, ensure_replica_schema
from custom_components.frame_curator.rules import picture_id


def _replica(path):
    with closing(sqlite3.connect(path)) as conn, conn:
        ensure_replica_schema(conn)
        apply_changes(
            conn,
            {
                "epoch": "e",
                "revision": 1,
                "full": True,
                "rows": [
                    {"name": "a.jpg", "processed_at": "2026-01-02T10:00:00"},
                    {"name": "b.jpg", "processed_at": "2026-03-01T10:00:00"},
                    {"name": "c.jpg"},
                ],
            },
        )


def test_items_carry_processed_at_and_this_frames_last_shown(tmp_path):
    replica_path = tmp_path / "replica.db"
    frame_db = tmp_path / "frame.db"
    _replica(replica_path)
    with closing(sqlite3.connect(frame_db)) as conn, conn:
        frame_store.ensure_frame_schema(conn)
        frame_store.record_shown(conn, "a.jpg", datetime(2026, 5, 1, 8, tzinfo=UTC))
        frame_store.record_shown(conn, "a.jpg", datetime(2026, 6, 1, 8, tzinfo=UTC))
        frame_store.record_shown(conn, "b.jpg", datetime(2026, 4, 1, 8, tzinfo=UTC))
    items, *_ = build_index_data(str(replica_path), str(frame_db), set)
    by = {item["id"]: item for item in items}
    assert by["a.jpg"]["processed_at"] == "2026-01-02T10:00:00"
    assert by["a.jpg"]["last_shown"] == "2026-06-01T08:00:00+00:00", "the latest showing"
    assert by["b.jpg"]["last_shown"] == "2026-04-01T08:00:00+00:00"
    assert by["c.jpg"]["last_shown"] is None, "never shown"
    assert by["c.jpg"]["processed_at"] is None


def test_items_carry_the_picture_id(tmp_path):
    """3.4.0: ``pid`` (no '#') is what +#id / -#id rule terms refer to."""
    replica_path = tmp_path / "replica.db"
    frame_db = tmp_path / "frame.db"
    _replica(replica_path)
    sqlite3.connect(frame_db).close()
    items, *_ = build_index_data(str(replica_path), str(frame_db), set)
    by = {item["id"]: item for item in items}
    assert by["a.jpg"]["pid"] == "56ceeb90"
    assert all(item["pid"] == picture_id(item["id"]) for item in items)


def test_last_shown_is_none_without_a_history_table(tmp_path):
    replica_path = tmp_path / "replica.db"
    frame_db = tmp_path / "frame.db"
    _replica(replica_path)
    sqlite3.connect(frame_db).close()  # an old frame DB: no ``shown`` table
    items, *_ = build_index_data(str(replica_path), str(frame_db), set)
    assert all(item["last_shown"] is None for item in items)


def test_index_maps_on_tv_content_ids_to_names(tmp_path):
    """F: the card maps the TV's content_id to a library name with this."""
    replica_path = tmp_path / "replica.db"
    frame_db = tmp_path / "frame.db"
    _replica(replica_path)
    with closing(sqlite3.connect(frame_db)) as conn, conn:
        conn.execute(
            "CREATE TABLE art_library (content_id TEXT PRIMARY KEY, created_at TIMESTAMP, "
            "last_displayed_at TIMESTAMP, on_tv INTEGER DEFAULT 0, is_favorite INTEGER DEFAULT 0, "
            "tags TEXT, category TEXT, source_file TEXT, deleted_at TIMESTAMP, "
            "width INTEGER, height INTEGER, name TEXT, crop_fp TEXT)"
        )
        conn.execute("PRAGMA user_version = 1")
        frame_store.ensure_frame_schema(conn)
        conn.executemany(
            "INSERT INTO art_library (content_id, created_at, on_tv, name) VALUES (?, '2026-01-01', ?, ?)",
            [("MY_A", 1, "a.jpg"), ("MY_X", 1, "oneoff/x.jpg"), ("MY_OLD", 0, "b.jpg")],
        )
    result = build_index_data(str(replica_path), str(frame_db), set)
    assert result[3] == ["a.jpg"]
    assert result[4] == {"a.jpg": "MY_A"}, "library uploads on the TV only"


def test_frame_store_last_shown(tmp_path):
    with closing(sqlite3.connect(tmp_path / "f.db")) as conn, conn:
        frame_store.ensure_frame_schema(conn)
        assert frame_store.last_shown(conn) == {}
        frame_store.record_shown(conn, "x.jpg", datetime(2026, 1, 1, tzinfo=UTC))
        frame_store.record_shown(conn, "x.jpg", datetime(2025, 1, 1, tzinfo=UTC))
        assert frame_store.last_shown(conn) == {"x.jpg": "2026-01-01T00:00:00+00:00"}
