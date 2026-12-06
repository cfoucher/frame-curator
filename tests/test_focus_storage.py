"""2.0.4: ``local_art.focus`` is library metadata that travels to every box."""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing

import pytest

from custom_components.frame_curator import export, library_db, replica

LIB = "/media/FrameArt/library"
AI_FOCUS = {"box": [0.317, 0.0, 0.692, 0.706], "source": "ai", "subject": "heart", "model": "g", "at": "t"}


def _library(tmp_path) -> sqlite3.Connection:
    conn = sqlite3.connect(tmp_path / "art_library.db")
    library_db.ensure_library_schema(conn)
    conn.commit()
    conn.execute(
        "INSERT INTO local_art (file_path, tags, description, processed_at, width, height, file_size) "
        "VALUES (?, 'red', '', '2026-12-01', 3000, 2160, 10)",
        (f"{LIB}/candy.jpg",),
    )
    conn.commit()
    return conn


def test_focus_is_a_row_field_and_changes_bump_the_revision(tmp_path):
    conn = _library(tmp_path)
    assert "focus" in library_db.ROW_FIELDS
    before = library_db.max_revision(conn)
    assert library_db.set_ai_focus(conn, "candy.jpg", AI_FOCUS) is True
    conn.commit()
    assert library_db.max_revision(conn) == before + 1
    change = library_db.changes_since(conn, before, library_db.current_epoch(conn))
    assert [row["name"] for row in change.rows] == ["candy.jpg"]
    assert json.loads(change.rows[0]["focus"]) == AI_FOCUS
    assert library_db.get_focus(conn, "candy.jpg") == AI_FOCUS


def test_an_ai_focus_never_overwrites_a_manual_one(tmp_path):
    conn = _library(tmp_path)
    manual = {"crop": [0.0, 0.1, 1.0, 0.9], "source": "manual"}
    library_db.set_focus(conn, "candy.jpg", manual)
    conn.commit()
    revision = library_db.max_revision(conn)
    assert library_db.set_ai_focus(conn, "candy.jpg", AI_FOCUS) is False
    assert library_db.get_focus(conn, "candy.jpg") == manual
    assert library_db.max_revision(conn) == revision
    # Reset (set_focus to the AI-only value) is allowed; clearing too.
    library_db.set_focus(conn, "candy.jpg", None)
    assert library_db.get_focus(conn, "candy.jpg") is None
    assert library_db.set_focus(conn, "missing.jpg", manual) is False


def test_an_old_database_gains_the_column_and_a_trigger_that_tracks_it(tmp_path, monkeypatch):
    """A 2.0.3 DB: no focus column, an update trigger without focus."""
    path = tmp_path / "old.db"
    with closing(sqlite3.connect(path)) as conn, conn:
        monkeypatch.setattr(
            library_db,
            "_TRACKED_COLUMNS",
            "tags, description, processed_at, width, height, file_size, sha256, file_path",
        )
        monkeypatch.setattr(library_db, "_FOCUS_COLUMN", False, raising=False)
        conn.execute(
            "CREATE TABLE local_art (file_path TEXT PRIMARY KEY, tags TEXT, description TEXT, "
            "processed_at TIMESTAMP, width INTEGER, height INTEGER, file_size INTEGER)"
        )
        conn.execute("PRAGMA recursive_triggers = OFF")
        for column in ("sha256 TEXT", "revision INTEGER", "name TEXT"):
            conn.execute(f"ALTER TABLE local_art ADD COLUMN {column}")
        conn.execute("CREATE TABLE local_art_deleted (name TEXT PRIMARY KEY, revision INTEGER)")
        conn.execute("CREATE TABLE library_meta (key TEXT PRIMARY KEY, value TEXT)")
        conn.execute("INSERT INTO library_meta VALUES ('next_revision', '1'), ('epoch', 'e')")
        library_db._create_triggers(conn)
        conn.execute(
            "INSERT INTO local_art (file_path, tags) VALUES (?, 'red')", (f"{LIB}/candy.jpg",)
        )
    monkeypatch.undo()
    with closing(sqlite3.connect(path)) as conn:
        library_db.ensure_library_schema(conn)
        conn.commit()
        assert "focus" in [row[1] for row in conn.execute("PRAGMA table_info(local_art)")]
        before = library_db.max_revision(conn)
        library_db.set_ai_focus(conn, "candy.jpg", AI_FOCUS)
        conn.commit()
        assert library_db.max_revision(conn) == before + 1, "the recreated trigger tracks focus"
        # Idempotent: a second schema pass keeps one working trigger.
        library_db.ensure_library_schema(conn)
        library_db.set_focus(conn, "candy.jpg", None)
        conn.commit()
        assert library_db.max_revision(conn) == before + 2


def test_replica_stores_focus_and_an_old_replica_resyncs_fully(tmp_path):
    path = tmp_path / "replica.db"
    with closing(sqlite3.connect(path)) as conn, conn:
        # A 2.0.3 replica: no focus column, at revision 7.
        conn.execute(
            "CREATE TABLE replica (name TEXT PRIMARY KEY, tags TEXT, description TEXT, "
            "processed_at TEXT, width INT, height INT, file_size INT, sha256 TEXT, revision INT)"
        )
        conn.execute("CREATE TABLE replica_meta (key TEXT PRIMARY KEY, value TEXT)")
        conn.execute("INSERT INTO replica_meta VALUES ('epoch', 'e'), ('revision', '7')")
    with closing(sqlite3.connect(path)) as conn, conn:
        replica.ensure_replica_schema(conn)
        # The column was added: forget the revision so the next sync is full.
        assert replica.replica_state(conn) == ("e", None)
        replica.apply_changes(
            conn,
            {
                "epoch": "e",
                "revision": 9,
                "full": True,
                "rows": [{"name": "candy.jpg", "tags": "red", "focus": json.dumps(AI_FOCUS)}],
                "deleted": [],
            },
        )
        assert json.loads(replica.row(conn, "candy.jpg")["focus"]) == AI_FOCUS
        # Old primaries send no focus: stored as NULL.
        replica.apply_changes(
            conn, {"epoch": "e", "revision": 10, "rows": [{"name": "b.jpg", "tags": "x"}], "deleted": []}
        )
        assert replica.row(conn, "b.jpg")["focus"] is None
        # A second schema pass keeps the revision.
        replica.ensure_replica_schema(conn)
        assert replica.replica_state(conn) == ("e", 10)


def test_export_carries_focus_and_restores_it(tmp_path):
    conn = _library(tmp_path)
    library_db.set_ai_focus(conn, "candy.jpg", AI_FOCUS)
    conn.commit()
    conn.close()
    rows = export._snapshot(str(tmp_path / "art_library.db"))["rows"]
    assert json.loads(rows[0]["focus"]) == AI_FOCUS
    assert "focus" in export._INSERT_FIELDS
    target = tmp_path / "restored.db"
    with closing(sqlite3.connect(target)) as out:
        library_db.ensure_library_schema(out)
        export._fill(out, rows, LIB)
        out.commit()
        assert library_db.get_focus(out, "candy.jpg") == AI_FOCUS
    # An export from 2.0.3 (no focus key) restores with focus NULL.
    with closing(sqlite3.connect(target)) as out:
        export._fill(out, [{k: v for k, v in rows[0].items() if k != "focus"}], LIB)
        out.commit()
        assert library_db.get_focus(out, "candy.jpg") is None


@pytest.mark.parametrize("raw", ['{"source": "ai"}', "garbage", '{"box": [2, 0, 3, 1], "source": "ai"}'])
def test_invalid_stored_focus_reads_as_none(tmp_path, raw):
    conn = _library(tmp_path)
    conn.execute("UPDATE local_art SET focus = ?", (raw,))
    assert library_db.get_focus(conn, "candy.jpg") is None


def test_keep_whole_travels_with_focus(tmp_path):
    art = {**AI_FOCUS, "keep_whole": True}
    conn = _library(tmp_path)
    library_db.set_ai_focus(conn, "candy.jpg", art)
    conn.commit()
    conn.close()
    rows = export._snapshot(str(tmp_path / "art_library.db"))["rows"]  # export and share API rows
    assert json.loads(rows[0]["focus"])["keep_whole"] is True
    with closing(sqlite3.connect(tmp_path / "replica.db")) as rep, rep:
        replica.ensure_replica_schema(rep)
        replica.apply_changes(rep, {"epoch": "e", "revision": 1, "full": True, "rows": rows})
        from custom_components.frame_curator.crop import parse_focus

        assert parse_focus(replica.row(rep, "candy.jpg")["focus"])["keep_whole"] is True
