"""Tests for the library replica written by the sync."""

from __future__ import annotations

import sqlite3

import pytest

from custom_components.frame_curator.database import sqlite_connection
from custom_components.frame_curator.replica import (
    REPLICA_FILE,
    ApplyResult,
    all_rows,
    apply_changes,
    ensure_replica_schema,
    names_by_processed_at,
    replica_state,
    row,
    tag_strings,
)


def _row(name: str, revision: int, **overrides) -> dict:
    data = {
        "name": name,
        "tags": "sea",
        "description": f"{name} description",
        "processed_at": "2026-11-01T00:00:00",
        "width": 3840,
        "height": 2160,
        "file_size": 1000,
        "sha256": "ab" * 32,
        "focus": None,
        "revision": revision,
    }
    data.update(overrides)
    return data


def _change(revision, rows=(), deleted=(), full=False, epoch="e1") -> dict:
    return {
        "epoch": epoch,
        "revision": revision,
        "rows": list(rows),
        "deleted": list(deleted),
        "full": full,
    }


@pytest.fixture
def conn(tmp_path):
    with sqlite_connection(tmp_path / REPLICA_FILE) as connection:
        ensure_replica_schema(connection)
        yield connection


def test_replica_file_name():
    assert REPLICA_FILE == "library_replica.db"


def test_schema_is_idempotent(conn):
    ensure_replica_schema(conn)
    assert replica_state(conn) == (None, None)
    assert all_rows(conn) == []


def test_tag_strings_returns_the_tags_column(conn):
    assert tag_strings(conn) == []
    apply_changes(conn, _change(1, [_row("a.jpg", 1, tags="art-deco, sky"), _row("b.jpg", 1)], full=True))
    conn.execute("INSERT INTO replica (name, revision) VALUES ('untagged.jpg', 1)")
    tags = tag_strings(conn)
    assert len(tags) == 3
    assert set(tags) == {"art-deco, sky", "sea", None}


def test_full_replaces_and_removes_missing(conn):
    apply_changes(conn, _change(2, [_row("a.jpg", 1), _row("b.jpg", 2)], full=True))

    result = apply_changes(
        conn,
        _change(
            5,
            [_row("b.jpg", 4, tags="forest"), _row("c.jpg", 5)],
            full=True,
            epoch="e2",
        ),
    )

    assert result == ApplyResult(added=["c.jpg"], updated=["b.jpg"], removed=["a.jpg"])
    assert [r["name"] for r in all_rows(conn)] == ["b.jpg", "c.jpg"]
    assert row(conn, "b.jpg") == _row("b.jpg", 4, tags="forest")
    assert row(conn, "a.jpg") is None
    assert replica_state(conn) == ("e2", 5)


def test_delta_applies_rows_and_tombstones(conn):
    apply_changes(
        conn,
        _change(3, [_row("a.jpg", 1), _row("b.jpg", 2), _row("c.jpg", 3)], full=True),
    )

    result = apply_changes(
        conn,
        _change(
            6,
            [_row("b.jpg", 5, description="new"), _row("d.jpg", 6)],
            deleted=["a.jpg", "zz.jpg"],
        ),
    )

    assert result == ApplyResult(added=["d.jpg"], updated=["b.jpg"], removed=["a.jpg"])
    assert [r["name"] for r in all_rows(conn)] == ["b.jpg", "c.jpg", "d.jpg"]
    assert row(conn, "b.jpg")["description"] == "new"
    assert row(conn, "b.jpg")["revision"] == 5
    assert row(conn, "c.jpg") == _row("c.jpg", 3)
    assert replica_state(conn) == ("e1", 6)


def test_unchanged_row_is_not_reported_as_updated(conn):
    apply_changes(conn, _change(1, [_row("a.jpg", 1)], full=True))
    result = apply_changes(conn, _change(1, [_row("a.jpg", 1)], full=True))
    assert result == ApplyResult(added=[], updated=[], removed=[])


def test_apply_is_atomic_on_bad_row(conn):
    apply_changes(conn, _change(2, [_row("a.jpg", 1), _row("b.jpg", 2)], full=True))
    before_rows = all_rows(conn)
    bad = _row("x.jpg", 9)
    del bad["name"]

    with pytest.raises((KeyError, ValueError)):
        apply_changes(
            conn,
            _change(9, [_row("c.jpg", 8), bad], deleted=["a.jpg"], epoch="e9"),
        )
    with pytest.raises((KeyError, ValueError)):
        apply_changes(conn, _change(9, [_row("c.jpg", 8), bad], full=True))

    assert all_rows(conn) == before_rows
    assert replica_state(conn) == ("e1", 2)


def test_apply_is_atomic_on_database_error(conn):
    apply_changes(conn, _change(1, [_row("a.jpg", 1)], full=True))
    conn.commit()
    conn.execute(
        "CREATE TRIGGER boom BEFORE INSERT ON replica "
        "WHEN NEW.name = 'boom.jpg' BEGIN SELECT RAISE(ABORT, 'boom'); END"
    )
    conn.commit()

    with pytest.raises(sqlite3.DatabaseError):
        apply_changes(
            conn,
            _change(3, [_row("c.jpg", 2), _row("boom.jpg", 3)], deleted=["a.jpg"]),
        )

    assert [r["name"] for r in all_rows(conn)] == ["a.jpg"]
    assert replica_state(conn) == ("e1", 1)


@pytest.mark.parametrize(("field", "value"), [
    ("file_size", "1000"), ("file_size", True), ("file_size", -1),
    ("file_size", 1.5), ("file_size", 2**63),
    ("sha256", False), ("sha256", "ab"), ("sha256", "z" * 64),
])
def test_invalid_file_metadata_rejects_the_entire_change(conn, field, value):
    original = _row("a.jpg", 1)
    apply_changes(conn, _change(1, [original], full=True))
    with pytest.raises(ValueError, match=field):
        apply_changes(conn, _change(3, [_row("b.jpg", 2), _row("c.jpg", 3, **{field: value})], full=True))
    assert all_rows(conn) == [original]
    assert replica_state(conn) == ("e1", 1)


def test_state_round_trips(conn, tmp_path):
    assert replica_state(conn) == (None, None)
    apply_changes(conn, _change(42, [_row("a.jpg", 42)], full=True, epoch="abc"))
    assert replica_state(conn) == ("abc", 42)

    conn.commit()
    with sqlite_connection(tmp_path / REPLICA_FILE) as other:
        ensure_replica_schema(other)
        assert replica_state(other) == ("abc", 42)
        assert row(other, "a.jpg") == _row("a.jpg", 42)


def test_names_by_processed_at_orders_by_time_then_name(conn):
    apply_changes(
        conn,
        _change(
            4,
            [
                _row("c.jpg", 1, processed_at="2026-11-02T00:00:00"),
                _row("b.jpg", 2, processed_at="2026-11-01T00:00:00"),
                _row("a.jpg", 3, processed_at="2026-11-02T00:00:00"),
                _row("d.jpg", 4, processed_at="2026-10-01T00:00:00"),
            ],
            full=True,
        ),
    )
    assert names_by_processed_at(conn) == ["d.jpg", "b.jpg", "a.jpg", "c.jpg"]
