"""Exercise why an empty private claim set cannot prove Inbox rollback."""

import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from custom_components.frame_curator.primary_writer import WriterBlocked, WriterUncertain
from tests.test_primary_writer import (
    HOLD,
    _available_elsewhere,
    _generation,
    _import_image,
    _import_service,
    _load_enrolled,
)
from tests.test_primary_writer import (
    enrolled_fixture as enrolled_fixture,
)

pytestmark = pytest.mark.no_library


async def test_enrolled_inbox_conflict_keeps_hold_with_both_public_pairs(
    hass, enrolled_fixture, monkeypatch,
):
    storage, entry, _, _ = enrolled_fixture
    hass.config_entries.async_update_entry(entry, options={**entry.options, "ai_provider": "none"})
    await _load_enrolled(hass, enrolled_fixture)
    source, source_tags = _import_image(storage.inbox, "rejected.png")
    original, tags = source.read_bytes(), source_tags.read_bytes()
    dest = storage.library / source.name
    dest_tags = storage.library / source_tags.name
    with closing(sqlite3.connect(storage.db)) as conn, conn:
        conn.execute(
            "CREATE TRIGGER reject_import BEFORE INSERT ON local_art WHEN NEW.file_path LIKE '%/rejected.png' "
            "BEGIN SELECT RAISE(IGNORE); END"
        )
        revision = conn.execute("SELECT value FROM library_meta WHERE key='next_revision'").fetchone()

    unlink = Path.unlink
    failures = []

    def fail_destination_unlink(path, missing_ok=False):
        if (not missing_ok and path.name == dest.name and path.parent.parent == storage.library
                and path.parent.name.startswith(".frame-curator-")):
            # Source restoration and the destination's move into its delete
            # claim already happened. Let the real error path relink the
            # destination and remove its temporary claim.
            assert source.read_bytes() == original
            assert source_tags.read_bytes() == tags
            assert not dest.exists()
            assert dest_tags.read_bytes() == tags
            assert storage.state.read_bytes() == HOLD
            assert storage.generation.read_bytes() == _generation(8)
            failures.append(path)
            raise PermissionError("synthetic destination unlink failure")
        return unlink(path, missing_ok=missing_ok)

    monkeypatch.setattr(Path, "unlink", fail_destination_unlink)
    with pytest.raises(WriterUncertain, match="reconcile before retrying"):
        await _import_service(hass, "process_inbox")

    assert len(failures) == 1
    assert source.read_bytes() == dest.read_bytes() == original
    assert source_tags.read_bytes() == dest_tags.read_bytes() == tags
    assert not list(storage.inbox.glob(".frame-curator-*"))
    assert not list(storage.library.glob(".frame-curator-*"))
    with closing(sqlite3.connect(storage.db)) as conn:
        assert conn.execute("SELECT 1 FROM local_art WHERE file_path = ?", (str(dest),)).fetchone() is None
        assert conn.execute("SELECT value FROM library_meta WHERE key='next_revision'").fetchone() == revision
    assert _available_elsewhere(storage.lock)
    assert storage.state.read_bytes() == HOLD
    assert storage.generation.read_bytes() == _generation(8)
    for service in ("process_inbox", "sync_library"):
        with pytest.raises(WriterBlocked, match="^Primary mutation continuity failed; re-enrollment is required$"):
            await _import_service(hass, service)
    assert storage.generation.read_bytes() == _generation(8)
