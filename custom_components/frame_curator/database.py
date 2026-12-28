"""Prepare entry-owned SQLite databases for frame runtimes."""

from __future__ import annotations

import os
import sqlite3
from contextlib import contextmanager
from pathlib import Path

from homeassistant.core import HomeAssistant

from .const import DB_DIR, DB_FILE
from .library_db import SHARED_LIBRARY_TABLES


@contextmanager
def sqlite_connection(*args, **kwargs):
    """Yield a transactional SQLite connection and always close it."""
    connection = sqlite3.connect(*args, **kwargs)
    try:
        with connection:
            yield connection
    finally:
        connection.close()


def sqlite_readonly(path):
    """Open an existing SQLite database without granting write authority."""
    return sqlite_connection(Path(path).absolute().as_uri() + "?mode=ro", uri=True)


def _drop_shared_library_tables(connection) -> None:
    """Remove library tables that belong only to the shared database.

    A per-frame copy of them would shadow the attached shared tables for
    unqualified names.
    """
    for table in SHARED_LIBRARY_TABLES:
        connection.execute(f"DROP TABLE IF EXISTS {table}")


def _prepare_entry_database(legacy_path: str, entry_path: str) -> None:
    """Create the database directory and migrate legacy data once."""
    os.makedirs(os.path.dirname(entry_path), exist_ok=True)
    if os.path.exists(entry_path):
        with sqlite_connection(entry_path) as connection:
            _drop_shared_library_tables(connection)
        return
    if not os.path.exists(legacy_path):
        return

    migration_path = f"{entry_path}.migrating"
    try:
        with (
            sqlite_connection(f"file:{legacy_path}?mode=ro", uri=True) as source,
            sqlite_connection(migration_path) as destination,
        ):
            source.backup(destination)
            _drop_shared_library_tables(destination)
        os.replace(migration_path, entry_path)
    finally:
        if os.path.exists(migration_path):
            os.remove(migration_path)


def entry_database_path(hass: HomeAssistant, entry_id: str) -> str:
    """The frame entry's own database, ``<config>/frame_curator/art_library_<entry>.db``."""
    db_stem, db_extension = os.path.splitext(DB_FILE)
    return hass.config.path(f"{DB_DIR}/{db_stem}_{entry_id}{db_extension}")


async def async_prepare_entry_database(
    hass: HomeAssistant, entry_id: str
) -> tuple[str, str]:
    """Return the isolated TV-state and shared local-art database paths."""
    legacy_path = hass.config.path(f"{DB_DIR}/{DB_FILE}")
    entry_path = entry_database_path(hass, entry_id)
    await hass.async_add_executor_job(
        _prepare_entry_database,
        legacy_path,
        entry_path,
    )
    return entry_path, legacy_path
