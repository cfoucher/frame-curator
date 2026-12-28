"""Frame entity names come from translation keys; categories group them (3.1.0)."""

from __future__ import annotations

import random
import sqlite3
from contextlib import closing
from unittest.mock import AsyncMock, MagicMock

import pytest
from homeassistant.components.sensor import SensorStateClass
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import EntityCategory
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.translation import async_get_translations

from custom_components.frame_curator import async_setup, sensor
from custom_components.frame_curator.cache import FrameCache
from custom_components.frame_curator.const import (
    CONF_KIND,
    CONF_ROLE,
    DOMAIN,
    KIND_LIBRARY,
    LIBRARY_UNIQUE_ID,
    ROLE_CLIENT,
    ROLE_PRIMARY,
)
from custom_components.frame_curator.focus_backfill import FocusStatus
from custom_components.frame_curator.frame_runtime import FrameRuntime
from custom_components.frame_curator.library_runtime import LibraryRuntime
from custom_components.frame_curator.replica import ensure_replica_schema
from custom_components.frame_curator.runtime import SamsungFrameRuntimeData
from custom_components.frame_curator.sync import LibrarySync
from tests.ha_helpers import MockConfigEntry

FRAME_PLATFORMS = ["number", "switch", "select", "text", "image", "sensor", "button", "media_player"]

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
    "art_brightness": ("number", "art_mode_brightness", CONFIG, "Art mode brightness"),
    "art_color_temp": (
        "number",
        "art_mode_color_temperature",
        CONFIG,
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

# The device name the test entry produces, as HA slugs it into entity IDs.
DEVICE_SLUG = "living"


@pytest.fixture
def frame_db(tmp_path):
    path = str(tmp_path / "art_library_frame.db")
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.execute(
            "CREATE TABLE art_library (content_id TEXT PRIMARY KEY, created_at TIMESTAMP, "
            "last_displayed_at TIMESTAMP, on_tv INTEGER DEFAULT 0, is_favorite INTEGER DEFAULT 0, "
            "tags TEXT, category TEXT, source_file TEXT, deleted_at TIMESTAMP, "
            "width INTEGER, height INTEGER, name TEXT, crop_fp TEXT)"
        )
        conn.execute("PRAGMA user_version = 1")
    return path


@pytest.mark.parametrize("duid", [None, "uuid:frame"])
async def test_frame_entities_use_translation_keys_and_categories(
    hass, library_loaded, frame_db, duid,
):
    hass.config.language = "en"
    tv = MagicMock(name="tv")
    tv.tv_ready = False  # asleep: no TV reads during setup
    tv.host = "frame.local"
    tv.async_get_library_data = AsyncMock(return_value={"items": []})
    tv.async_disconnect = AsyncMock()
    entry = MockConfigEntry(
        domain=DOMAIN, data={"host": "frame.local", "duid": duid}, options={}, title="Living"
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
        entities = er.async_entries_for_config_entry(registry, entry.entry_id)
        (device,) = dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)
        assert device.identifiers == {(DOMAIN, duid or entry.entry_id)}
        assert (device.name, device.manufacturer, device.model) == ("Living", "Samsung", "The Frame")
        assert {reg.device_id for reg in entities} == {device.id}
        player = next(reg for reg in entities if reg.domain == "media_player")
        assert player.unique_id == (duid or entry.entry_id)
        by_suffix = {
            reg.unique_id.removeprefix(prefix): reg
            for reg in entities
            if reg is not player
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
            # The default object ID is the device slug plus the translation
            # key: the 3.1 entity-ID migration renames to exactly this.
            assert reg.entity_id == f"{platform}.{DEVICE_SLUG}_{key}", suffix

        assert await async_setup(hass, {})
        assert not hass.services.has_service(DOMAIN, "change_gallery_page")
    finally:
        await frame.async_shutdown()


# -- the Images sensor on the library device ---------------------------------


def _replica_with(tmp_path, count: int) -> str:
    path = str(tmp_path / "library_replica.db")
    with closing(sqlite3.connect(path)) as conn, conn:
        ensure_replica_schema(conn)
        for index in range(count):
            conn.execute(
                "INSERT INTO replica (name, tags, processed_at, file_size, revision) "
                "VALUES (?, '', '2026-01-01', 4, 1)",
                (f"img{index}.jpg",),
            )
    return path


async def _library_sensors(hass, tmp_path, role: str, count: int):
    """A library entry of ``role`` whose sync has run once over ``count`` rows."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        version=4,
        unique_id="library",
        data={CONF_KIND: KIND_LIBRARY, CONF_ROLE: role},
    )
    entry.add_to_hass(hass)
    share = MagicMock()
    share.fetch_changes = AsyncMock(return_value=None)  # 304: nothing new
    sync = LibrarySync(
        hass, _replica_with(tmp_path, count), share, FrameCache(tmp_path / "cache"), list
    )
    runtime = MagicMock(spec=LibraryRuntime)
    runtime.role = role
    runtime.sync = sync
    runtime.focus = None
    entry.runtime_data = runtime

    add = MagicMock()
    await sensor.async_setup_entry(hass, entry, add)
    entities = [e for call in add.call_args_list for e in call.args[0]]
    return entry, sync, entities


def _images(entry, entities):
    found = [e for e in entities if e.unique_id == f"{entry.entry_id}_images"]
    assert len(found) == 1, [e.unique_id for e in entities]
    return found[0]


async def _forward_sensors(hass, entry) -> None:
    """Set the library's sensors up through the real platform (registry and state)."""
    entry.mock_state(hass, ConfigEntryState.LOADED)
    hass.config.components.add(DOMAIN)
    await hass.config_entries.async_forward_entry_setups(entry, ["sensor"])
    await hass.async_block_till_done()


def _state(hass, entry, suffix: str):
    """The state of a library sensor, found by unique ID (IDs vary by HA version)."""
    entity_id = er.async_get(hass).async_get_entity_id(
        "sensor", DOMAIN, f"{entry.entry_id}_{suffix}"
    )
    assert entity_id is not None, suffix
    state = hass.states.get(entity_id)
    assert state is not None, entity_id
    return state


async def test_library_images_sensor_reports_library_count(hass, tmp_path):
    hass.config.language = "en"
    entry, sync, entities = await _library_sensors(hass, tmp_path, ROLE_PRIMARY, 7)
    images = _images(entry, entities)
    sync_sensor = next(
        e for e in entities if e.unique_id == f"{entry.entry_id}_library_sync"
    )
    assert images.translation_key == "images"
    assert images.entity_category is None
    assert images.state_class == SensorStateClass.MEASUREMENT
    assert images.device_info.identifiers == {(DOMAIN, LIBRARY_UNIQUE_ID)}
    assert images.device_info == sync_sensor.device_info

    await _forward_sensors(hass, entry)
    # No sync run yet: no count to show.
    assert _state(hass, entry, "images").state == "unknown"

    # A sync run updates it, with the count Library Sync reports.
    await sync.run()
    await hass.async_block_till_done()
    state = _state(hass, entry, "images")
    assert state.state == "7"
    assert state.attributes["unit_of_measurement"] == "images"
    key = f"component.{DOMAIN}.entity.sensor.images.name"
    assert (await async_get_translations(hass, "en", "entity", [DOMAIN]))[key] == "Images"
    assert (await async_get_translations(hass, "de", "entity", [DOMAIN]))[key] == "Bilder"
    assert _state(hass, entry, "library_sync").attributes["items"] == 7


async def test_library_images_sensor_on_client_library(hass, tmp_path):
    """A client has a replica and a sync too: it shows the replica count."""
    entry, sync, entities = await _library_sensors(hass, tmp_path, ROLE_CLIENT, 3)
    _images(entry, entities)
    await _forward_sensors(hass, entry)
    assert _state(hass, entry, "images").state == "unknown"

    await sync.run()
    await hass.async_block_till_done()
    assert _state(hass, entry, "images").state == "3"


async def test_library_diagnostic_sensor_names_keep_their_entity_ids(hass, tmp_path):
    """Library sync and Smart crop back-fill use translation keys (3.1.0).

    Their sentence-case names slug to the same object IDs as the old
    title-case ones, so their entity IDs do not change.
    """
    hass.config.language = "en"
    entry, _sync, _entities = await _library_sensors(hass, tmp_path, ROLE_PRIMARY, 1)
    entry.runtime_data.focus = MagicMock(status=FocusStatus())
    entry.mock_state(hass, ConfigEntryState.LOADED)
    hass.config.components.add(DOMAIN)

    await hass.config_entries.async_forward_entry_setups(entry, ["sensor"])
    await hass.async_block_till_done()

    registry = er.async_get(hass)
    expected = {
        "library_sync": ("Library sync", "Bibliotheks-Sync", "library_sync"),
        "smart_crop": ("Smart crop back-fill", "Smart-Crop-Nachtrag", "smart_crop_back_fill"),
    }
    en = await async_get_translations(hass, "en", "entity", [DOMAIN])
    de = await async_get_translations(hass, "de", "entity", [DOMAIN])
    for key, (name, german, slug) in expected.items():
        reg = registry.async_get(
            registry.async_get_entity_id("sensor", DOMAIN, f"{entry.entry_id}_{key}")
        )
        assert reg.translation_key == key
        assert reg.entity_category == DIAGNOSTIC
        assert reg.original_name == name
        # The same ID 3.0 generated from "Library Sync" / "Smart Crop Back-fill".
        assert reg.entity_id == f"sensor.frame_curator_library_{slug}"
        assert en[f"component.{DOMAIN}.entity.sensor.{key}.name"] == name
        assert de[f"component.{DOMAIN}.entity.sensor.{key}.name"] == german
    for cls in (sensor.LibrarySyncSensor, sensor.SmartCropSensor):
        assert "_attr_name" not in vars(cls), cls


async def test_smart_crop_sensor_is_disabled_by_default(hass, tmp_path):
    """Smart crop back-fill is disabled by default for new installs (3.1.1).

    The back-fill keeps running; only the sensor starts disabled.
    """
    entry, _sync, _entities = await _library_sensors(hass, tmp_path, ROLE_PRIMARY, 1)
    entry.runtime_data.focus = MagicMock(status=FocusStatus())
    smart_crop = sensor.SmartCropSensor(entry, entry.runtime_data.focus)
    assert smart_crop.entity_registry_enabled_default is False
    await _forward_sensors(hass, entry)

    registry = er.async_get(hass)
    entity_id = registry.async_get_entity_id("sensor", DOMAIN, f"{entry.entry_id}_smart_crop")
    assert entity_id is not None
    reg = registry.async_get(entity_id)
    assert reg.disabled_by == er.RegistryEntryDisabler.INTEGRATION
    assert hass.states.get(entity_id) is None
    # Library sync stays enabled.
    assert _state(hass, entry, "library_sync") is not None
