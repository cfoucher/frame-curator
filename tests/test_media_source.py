"""Tests for the Media Source provider: browse the replica, play = Show now."""

import logging
import sqlite3
import types
from contextlib import closing
from unittest.mock import AsyncMock, MagicMock
from urllib.parse import quote

import pytest
from homeassistant.exceptions import HomeAssistantError
from homeassistant.setup import async_setup_component

from custom_components.frame_curator.api import ArtworkDecodeError
from custom_components.frame_curator.compat import create_entry_coordinator
from custom_components.frame_curator.const import DOMAIN
from custom_components.frame_curator.media_player import (
    SamsungFrameMediaPlayer,
)
from custom_components.frame_curator.media_source import (
    ArtLibraryMediaSource,
    async_get_media_source,
)
from custom_components.frame_curator.runtime import (
    SamsungFrameRuntimeData,
)
from tests.ha_helpers import MockConfigEntry

LOCAL = "/api/frame_curator/local"


@pytest.fixture
def library(library_loaded):
    with closing(sqlite3.connect(library_loaded.replica_path)) as conn, conn:
        for name, tags in (("b.png", "city"), ("a.jpg", "nature"), ("c.webp", "")):
            conn.execute(
                "INSERT INTO replica (name, tags, processed_at, file_size, revision) "
                "VALUES (?, ?, '2026-01-01', 4, 1)",
                (name, tags),
            )
    return library_loaded


async def test_factory_returns_source(hass):
    source = await async_get_media_source(hass)
    assert isinstance(source, ArtLibraryMediaSource)
    assert source.domain == "frame_curator"


async def test_media_source_display_name(hass):
    source = await async_get_media_source(hass)
    assert source.name == "Frame Curator Photos"


async def test_browse_lists_replica_items(hass, library):
    assert await async_setup_component(hass, "http", {})
    source = ArtLibraryMediaSource(hass)

    result = await source.async_browse_media(types.SimpleNamespace(identifier=None))

    assert result.can_expand is True
    assert result.title == "Frame Curator Photos Library"
    assert [child.identifier for child in result.children] == ["a.jpg", "b.png", "c.webp"]
    first = result.children[0]
    assert first.can_play is True
    assert first.can_expand is False
    assert first.title == "a.jpg"
    assert first.thumbnail.startswith(f"{LOCAL}/thumb/a.jpg?authSig=")
    assert [child.media_content_type for child in result.children] == [
        "image/jpeg",
        "image/png",
        "image/webp",
    ]


@pytest.mark.no_library
async def test_browse_without_library_is_empty(hass):
    source = ArtLibraryMediaSource(hass)
    result = await source.async_browse_media(types.SimpleNamespace(identifier=None))
    assert result.children == []


async def test_resolve_returns_signed_thumbnail(hass, library):
    assert await async_setup_component(hass, "http", {})
    source = ArtLibraryMediaSource(hass)
    media = await source.async_resolve_media(types.SimpleNamespace(identifier="b.png"))
    assert media.url.startswith(f"{LOCAL}/thumb/b.png?authSig=")
    assert media.mime_type == "image/jpeg"


def _media_player(hass, frame):
    entry = MockConfigEntry(domain=DOMAIN, data={"host": "frame.local"})
    entry.add_to_hass(hass)
    client = MagicMock()
    client.async_upload_image = AsyncMock()
    coordinator = create_entry_coordinator(
        hass, logging.getLogger(__name__), entry, name="test-frame"
    )
    entry.runtime_data = SamsungFrameRuntimeData(
        client=client, frame=frame, coordinator=coordinator
    )
    return SamsungFrameMediaPlayer(hass, entry, coordinator), client


async def test_media_source_play_calls_show_now(hass, library):
    frame = MagicMock()
    frame.show_now = AsyncMock(return_value=True)
    entity, client = _media_player(hass, frame)

    await entity.async_play_media(
        "image", f"media-source://{DOMAIN}/{quote('a b.jpg', safe='')}"
    )

    frame.show_now.assert_awaited_once_with("a b.jpg")
    client.async_upload_image.assert_not_awaited()


@pytest.mark.parametrize(
    "side_effect",
    [False, ArtworkDecodeError("bad"), ValueError("bad"), RuntimeError("boom")],
)
async def test_media_source_play_failure_raises(hass, library, side_effect):
    frame = MagicMock()
    if isinstance(side_effect, bool):
        frame.show_now = AsyncMock(return_value=side_effect)
    else:
        frame.show_now = AsyncMock(side_effect=side_effect)
    entity, _client = _media_player(hass, frame)

    if isinstance(side_effect, RuntimeError):
        # Unexpected errors are not hidden.
        with pytest.raises(RuntimeError):
            await entity.async_play_media("image", f"media-source://{DOMAIN}/a.jpg")
        return
    with pytest.raises(HomeAssistantError):
        await entity.async_play_media("image", f"media-source://{DOMAIN}/a.jpg")


@pytest.mark.parametrize("name", ["/config/secrets.yaml", "..", "thumbs"])
async def test_media_source_play_rejects_unsafe_names(hass, library, name):
    frame = MagicMock()
    frame.show_now = AsyncMock(return_value=True)
    entity, _client = _media_player(hass, frame)

    with pytest.raises(HomeAssistantError):
        await entity.async_play_media(
            "image", f"media-source://{DOMAIN}/{quote(name, safe='')}"
        )
    frame.show_now.assert_not_awaited()


async def test_media_source_play_rejects_other_domains(hass, library):
    frame = MagicMock()
    frame.show_now = AsyncMock(return_value=True)
    entity, _client = _media_player(hass, frame)

    with pytest.raises(HomeAssistantError, match="Only Frame Curator Photos library items"):
        await entity.async_play_media("image", "media-source://other/a.jpg")
    with pytest.raises(HomeAssistantError):
        await entity.async_play_media("image", "https://example.test/a.jpg")
    frame.show_now.assert_not_awaited()
