"""A new export must pass the complete format 2 restore before publication."""

import os
import sqlite3
from contextlib import closing

import pytest

from custom_components.frame_curator import export
from tests.test_export import NOW, _make_db


def test_restore_rejects_oversized_source_before_parsing(tmp_path, monkeypatch):
    source = tmp_path / "oversized.json"
    target = tmp_path / "restore.db"
    with source.open("wb") as handle:
        handle.truncate(64 * 1024 * 1024 + 1)

    def fail_parse(*args, **kwargs):
        pytest.fail("Oversized restore source reached the JSON decoder")

    monkeypatch.setattr(export.json, "load", fail_parse)
    monkeypatch.setattr(export.json, "loads", fail_parse)
    with pytest.raises(export.ExportFormatError, match="64 MiB"):
        export.restore_export(source, target, str(tmp_path / "Library"))

    assert not target.exists()


def test_invalid_ai_tagged_at_cannot_replace_either_good_export(tmp_path):
    db = tmp_path / "library.db"
    output = tmp_path / "export"
    library = str(tmp_path / "Library")
    _make_db(db, library)
    latest = export.write_export(str(db), output, NOW)
    dated, = output.glob("library-*.json")
    original = latest.read_bytes(), dated.read_bytes()

    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute(
            "UPDATE local_art SET ai_tagged_at = 'not-a-date' WHERE name=(SELECT MAX(name) FROM local_art)",
        )
    with pytest.raises(export.ExportFormatError, match="malformed tag fields"):
        export.write_export(str(db), output, NOW, accept_shrink=True)

    assert (latest.read_bytes(), dated.read_bytes()) == original
    assert export.restore_export(latest, tmp_path / "usable.db", library)["rows"] == 3


def test_nonfinite_sqlite_width_cannot_replace_either_good_export(tmp_path):
    db = tmp_path / "library.db"
    output = tmp_path / "export"
    library = str(tmp_path / "Library")
    _make_db(db, library)
    latest = export.write_export(str(db), output, NOW)
    dated, = output.glob("library-*.json")
    original = latest.read_bytes(), dated.read_bytes()

    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute("UPDATE local_art SET width=1e999 WHERE name=(SELECT MAX(name) FROM local_art)")
        assert conn.execute("SELECT MAX(width) FROM local_art").fetchone() == (float("inf"),)
    with pytest.raises(export.ExportFormatError, match="Cannot encode the library export"):
        export.write_export(str(db), output, NOW, accept_shrink=True)
    assert (latest.read_bytes(), dated.read_bytes()) == original
    assert export.restore_export(latest, tmp_path / "usable.db", library)["rows"] == 3


def test_ordinary_export_rejects_damaged_staging_before_replace(tmp_path, monkeypatch):
    db = tmp_path / "library.db"
    output = tmp_path / "export"
    _make_db(db, str(tmp_path / "Library"))
    latest = export.write_export(str(db), output, NOW)
    dated, = output.glob("library-*.json")
    original = latest.read_bytes(), dated.read_bytes()
    sync = os.fsync

    def corrupt(fd):
        os.pwrite(fd, b"!", 0)
        sync(fd)

    with monkeypatch.context() as patch:
        patch.setattr(os, "fsync", corrupt)
        with pytest.raises(OSError, match="readback"):
            export.write_export(str(db), output, NOW)
    assert (latest.read_bytes(), dated.read_bytes()) == original


def test_export_validation_exercises_the_restore_insert_rules(tmp_path, monkeypatch):
    db = tmp_path / "library.db"
    output = tmp_path / "export"
    _make_db(db, str(tmp_path / "Library"))
    latest = export.write_export(str(db), output, NOW)
    dated, = output.glob("library-*.json")
    original = latest.read_bytes(), dated.read_bytes()
    snapshot = export._snapshot(str(db))
    snapshot["rows"][-1]["focus"] = {"cannot": "bind a JSON object to SQLite"}
    monkeypatch.setattr(export, "_snapshot", lambda _: snapshot)

    with pytest.raises(export.ExportFormatError, match="cannot rebuild"):
        export.write_export(str(db), output, NOW)
    assert (latest.read_bytes(), dated.read_bytes()) == original
