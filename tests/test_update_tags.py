"""Edit specified tags without replacing the photo or its AI metadata."""

import sqlite3
from contextlib import closing
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
import voluptuous as vol
from homeassistant.exceptions import ServiceValidationError

from custom_components.frame_curator import async_setup, library_db
from custom_components.frame_curator.const import DOMAIN
from custom_components.frame_curator.file_access import media_identifier


@pytest.fixture
async def photo_library(hass, tmp_path, library_loaded):
    db = tmp_path / "library.db"
    photo = tmp_path / "art.jpg"
    with closing(sqlite3.connect(db)) as conn, conn:
        library_db.ensure_library_schema(conn)
        conn.execute(
            "INSERT INTO local_art (file_path, specified_tags, ai_tags, tags, description)"
            " VALUES (?, 'winter,shared', 'shared,forest', 'winter,shared,forest', 'Trees')",
            (str(photo),),
        )
    library_loaded.primary = SimpleNamespace(db_path=str(db), exporter=MagicMock())
    library_loaded.sync = MagicMock()
    library_loaded.retiring = False
    hass.http = MagicMock(async_register_static_paths=AsyncMock())
    assert await async_setup(hass, {})
    return db, photo, library_loaded


async def _call(hass, **data):
    return await hass.services.async_call(DOMAIN, "update_tags", data, blocking=True, return_response=True)


def _row(db):
    with closing(sqlite3.connect(db)) as conn:
        conn.row_factory = sqlite3.Row
        return dict(conn.execute("SELECT * FROM local_art").fetchone())


async def test_updates_specified_tags_by_opaque_id_and_returns_all_sources(hass, photo_library):
    db, photo, runtime = photo_library
    before = _row(db)
    result = await _call(
        hass, content_id=media_identifier(photo),
        add=["  Lake   District ", "lake district"], remove=["WINTER", "shared", "forest"],
    )
    assert result == {
        "name": "art.jpg",
        "tags": ["lake district"],
        "specified_tags": ["lake district"],
        "ai_tags": ["shared", "forest"],
    }
    after = _row(db)
    assert after["revision"] > before["revision"]
    assert after == {
        **before, "specified_tags": "lake district", "tags": "lake district",
        "suppressed_tags": "forest,shared,winter",
        "revision": after["revision"],
    }
    runtime.sync.request_run.assert_called_once()
    runtime.primary.exporter.async_request.assert_called_once()


async def test_adds_an_ai_tag_as_specified_even_if_combined_tags_stay_the_same(hass, photo_library):
    db, _, _ = photo_library
    before = _row(db)
    result = await _call(hass, name="art.jpg", add=["forest"])
    assert result["specified_tags"] == ["winter", "shared", "forest"]
    assert result["tags"] == ["winter", "shared", "forest"]
    assert _row(db)["revision"] > before["revision"]


async def test_tag_read_and_noop_leave_revision_and_exports_alone(hass, photo_library):
    db, _, runtime = photo_library
    before = _row(db)
    received = await _call(hass, name="art.jpg")
    noop = await _call(hass, name="art.jpg", add=["winter"], remove=["absent"])
    assert received == noop
    assert received["specified_tags"] == ["winter", "shared"]
    assert _row(db) == before
    runtime.sync.request_run.assert_not_called()
    runtime.primary.exporter.async_request.assert_not_called()


async def test_explicit_add_clears_suppression_and_a_later_remove_hides_the_tag(hass, photo_library):
    db, _, _ = photo_library
    assert (await _call(hass, name="art.jpg", remove=["shared"]))["tags"] == ["winter", "forest"]
    before = _row(db)
    assert (await _call(hass, name="art.jpg", remove=["shared"]))["tags"] == ["winter", "forest"]
    assert _row(db) == before
    assert (await _call(hass, name="art.jpg", add=["SHARED"]))["tags"] == ["winter", "shared", "forest"]
    assert _row(db)["suppressed_tags"] == ""
    assert (await _call(hass, name="art.jpg", remove=["shared"]))["tags"] == ["winter", "forest"]
    assert _row(db)["suppressed_tags"] == "shared"


async def test_remove_wins_when_the_same_tag_is_added_and_removed(hass, photo_library):
    db, _, _ = photo_library

    result = await _call(hass, name="art.jpg", add=["shared"], remove=["shared"])

    assert result["tags"] == ["winter", "forest"]
    assert result["specified_tags"] == ["winter"]
    assert _row(db)["suppressed_tags"] == "shared"


async def test_removed_tag_stays_hidden_after_sync_and_ai_classification(hass, tmp_path):
    from unittest.mock import patch

    from PIL import Image

    from .test_local_import import prepare

    curator, api, inbox, library = await prepare(hass, tmp_path)
    photo = inbox / "art.jpg"
    Image.new("RGB", (4, 3), "red").save(photo)
    assert (await curator.async_process_inbox())["count"] == 1
    hass.http = MagicMock(async_register_static_paths=AsyncMock())
    assert await async_setup(hass, {})
    primary = SimpleNamespace(db_path=api.local_db_path, exporter=None)
    runtime = SimpleNamespace(primary=primary, sync=MagicMock(), retiring=False)
    with patch("custom_components.frame_curator.roles.library_runtime", return_value=runtime):
        added = await _call(hass, name="art.jpg", add=["collection"])
        removed = await _call(hass, name="art.jpg", remove=["collection"])
        assert added["tags"] == ["collection"]
        assert removed["tags"] == []

    (library / "art.jpg.tags.json").write_text('{"tags":["collection"]}')
    await curator.async_sync_library()
    assert await api.async_tag_local_art(str(library / "art.jpg"), "collection,forest", "Trees")
    assert (library / "art.jpg").is_file()
    result = _row(api.local_db_path)
    assert result["tags"] == "forest"
    assert result["specified_tags"] == ""
    assert result["ai_tags"] == "collection,forest"
    with patch("custom_components.frame_curator.roles.library_runtime", return_value=runtime):
        readded = await _call(hass, content_id=media_identifier(library / "art.jpg"), add=["collection"])
        assert readded["tags"] == ["collection", "forest"]
    assert _row(api.local_db_path)["suppressed_tags"] == ""


@pytest.mark.parametrize("data", [
    {}, {"name": "../art.jpg"}, {"name": "/media/art.jpg"},
    {"content_id": "art.jpg"}, {"name": "art.jpg", "content_id": "local-" + "0" * 64},
    {"name": "art.jpg", "add": "winter"}, {"name": "art.jpg", "add": ["winter,forest"]},
])
async def test_tag_edit_rejects_invalid_photo_selectors_and_tags(hass, photo_library, data):
    db, _, _ = photo_library
    before = _row(db)
    with pytest.raises((ServiceValidationError, vol.Invalid)):
        await _call(hass, **data)
    assert _row(db) == before


async def test_unknown_library_name_identifies_the_missing_photo(hass, photo_library):
    with pytest.raises(ServiceValidationError, match="missing.jpg"):
        await _call(hass, name="missing.jpg", add=["summer"])


async def test_tag_edit_requires_a_loaded_primary(hass, photo_library):
    db, _, runtime = photo_library
    runtime.primary = None
    before = _row(db)
    with pytest.raises(ServiceValidationError, match="primary"):
        await _call(hass, name="art.jpg", add=["summer"])
    assert _row(db) == before
