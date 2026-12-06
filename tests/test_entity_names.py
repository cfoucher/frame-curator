"""Frame entity names come from translation keys; categories group them (3.1.0)."""

from __future__ import annotations

import random
import sqlite3
from contextlib import closing
from unittest.mock import AsyncMock, MagicMock

import pytest
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import EntityCategory
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.frame_curator import async_setup
from custom_components.frame_curator.const import DOMAIN
from custom_components.frame_curator.frame_runtime import FrameRuntime
from custom_components.frame_curator.runtime import SamsungFrameRuntimeData

FRAME_PLATFORMS = ["number", "switch", "select", "text", "image", "sensor", "button"]

CONFIG = EntityCategory.CONFIG
DIAGNOSTIC = EntityCategory.DIAGNOSTIC

# unique-ID suffix: (platform, translation key, category, English name)
EXPECTED = {
    "art_mode": ("switch", "art_mode", None, "Art mode"),
    "slideshow_enabled": ("switch", "rotation", None, "Rotation"),
    "auto_shuffle": ("switch", "rotation_auto_shuffle", CONFIG, "Rotation auto shuffle"),
    "brightness_sensor": (
        "switch",
        "art_mode_auto_brightness",
        CONFIG,
        "Art mode auto brightness",
    ),
    "slideshow_interval": ("number", "rotation_interval", CONFIG, "Rotation interval"),
    "tv_window": ("number", "cache_on_tv", CONFIG, "Cache on TV"),
    "ha_window": ("number", "cache_in_ha", CONFIG, "Cache in HA"),
    "art_brightness": ("number", "art_mode_brightness", None, "Art mode brightness"),
    "art_color_temp": (
        "number",
        "art_mode_color_temperature",
        None,
        "Art mode color temperature",
    ),
    "motion_sensitivity": ("number", "motion_sensitivity", CONFIG, "Motion sensitivity"),
    "matte_style": ("select", "matte_style", CONFIG, "Matte style"),
    "matte_color": ("select", "matte_color", CONFIG, "Matte color"),
    "motion_timer": ("select", "motion_timer", CONFIG, "Motion timer"),
    "rotation_rule": ("text", "rotation_rule", CONFIG, "Rotation rule"),
    "next": ("button", "next", None, "Next"),
    "previous": ("button", "previous", None, "Previous"),
    "shuffle": ("button", "shuffle", None, "Shuffle"),
    "trim_tv": ("button", "trim_tv_now", DIAGNOSTIC, "Trim TV now"),
    "reset_tv_connection": ("button", "reset_tv_connection", DIAGNOSTIC, "Reset TV connection"),
    "art_preview": ("image", "art_preview", None, "Art preview"),
    "playlist": ("sensor", "playlist", None, "Playlist"),
}

REMOVED = ("interval_preset", "gallery_page", "art_library")


@pytest.fixture
def frame_db(tmp_path):
    path = str(tmp_path / "art_library_frame.db")
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.execute(
            "CREATE TABLE art_library (content_id TEXT PRIMARY KEY, created_at TIMESTAMP, "
            "last_displayed_at TIMESTAMP, on_tv INTEGER DEFAULT 0, is_favorite INTEGER DEFAULT 0, "
            "tags TEXT, category TEXT, source_file TEXT, deleted_at TIMESTAMP, "
            "width INTEGER, height INTEGER)"
        )
    return path


async def test_frame_entities_use_translation_keys_and_categories(
    hass, library_loaded, frame_db
):
    hass.config.language = "en"
    tv = MagicMock(name="tv")
    tv.tv_ready = False  # asleep: no TV reads during setup
    tv.host = "frame.local"
    tv.async_get_library_data = AsyncMock(return_value={"items": []})
    entry = MockConfigEntry(
        domain=DOMAIN, data={"host": "frame.local"}, options={}, title="Living"
    )
    entry.add_to_hass(hass)
    frame = FrameRuntime(hass, entry, tv, library_loaded, frame_db, rng=random.Random(0))
    await frame.async_load()
    frame.request_fill = MagicMock()
    entry.runtime_data = SamsungFrameRuntimeData(client=tv, frame=frame)
    entry.mock_state(hass, ConfigEntryState.LOADED)

    # The image component depends on http: a stand-in, marked as set up.
    hass.http = MagicMock(async_register_static_paths=AsyncMock())
    hass.config.components.add("http")
    # Marked as set up too: otherwise forwarding sets the entry itself up
    # first and waits on the setup lock that the forward holds.
    hass.config.components.add(DOMAIN)
    try:
        await hass.config_entries.async_forward_entry_setups(entry, FRAME_PLATFORMS)
        await hass.async_block_till_done()

        registry = er.async_get(hass)
        prefix = f"{entry.entry_id}_"
        by_suffix = {
            reg.unique_id.removeprefix(prefix): reg
            for reg in er.async_entries_for_config_entry(registry, entry.entry_id)
        }

        for suffix in REMOVED:
            assert suffix not in by_suffix, suffix
        assert set(by_suffix) == set(EXPECTED)

        for suffix, (platform, key, category, name) in EXPECTED.items():
            reg = by_suffix[suffix]
            assert reg.domain == platform, suffix
            assert reg.translation_key == key, suffix
            assert reg.entity_category == category, suffix
            assert reg.original_name == name, suffix

        assert await async_setup(hass, {})
        assert not hass.services.has_service(DOMAIN, "change_gallery_page")
    finally:
        await frame.async_shutdown()
