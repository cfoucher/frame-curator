"""3.1.0: frame entity IDs follow the new names once; stored adoption paths are cleared."""

from __future__ import annotations

import logging
from unittest.mock import AsyncMock, patch

from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry

import custom_components.frame_curator as api_init
from custom_components.frame_curator import entity_migration
from custom_components.frame_curator.const import (
    CONF_ADOPT_FRAME_DB,
    CONF_ADOPTED,
    CONF_ADOPTED_FRAME_ID,
    CONF_ADOPTED_FROM,
    CONF_ADOPTED_ROWS,
    CONF_ENTITY_IDS_V31,
    CONF_KIND,
    CONF_ROLE,
    DOMAIN,
    KIND_LIBRARY,
    LEGACY_DB_DIR,
    ROLE_PRIMARY,
)
from custom_components.frame_curator.entity_migration import (
    REMOVED,
    RENAMES,
    async_migrate_entity_ids,
    clear_adoption_paths,
)

from .test_adoption import OLD_ID, _make_frame_db, _pair_frame, config_dir  # noqa: F401

PREFIX = "living_room_living_room_frame_tv"
OPTIONS = {"slideshow_interval": 45, "tv_window": 12, "ha_window": 40}


def _frame_entry(hass, **data) -> MockConfigEntry:
    entry = MockConfigEntry(domain=DOMAIN, data={"host": "192.0.2.10", **data}, options=dict(OPTIONS))
    entry.add_to_hass(hass)
    return entry


def _register(hass, entry, domain: str, uid_suffix: str, object_id: str) -> str:
    registry = er.async_get(hass)
    return registry.async_get_or_create(
        domain,
        DOMAIN,
        f"{entry.entry_id}_{uid_suffix}",
        suggested_object_id=object_id,
        config_entry=entry,
    ).entity_id


def _register_old_defaults(hass, entry) -> None:
    for domain, uid_suffix, old, _new in RENAMES:
        _register(hass, entry, domain, uid_suffix, f"{PREFIX}_{old}")


def _ids_by_uid(hass, entry) -> dict[str, str]:
    registry = er.async_get(hass)
    prefix = f"{entry.entry_id}_"
    return {
        reg.unique_id.removeprefix(prefix): reg.entity_id
        for reg in er.async_entries_for_config_entry(registry, entry.entry_id)
    }


def test_tables_are_the_agreed_values():
    assert RENAMES == (
        ("switch", "slideshow_enabled", "slideshow_enabled", "rotation"),
        ("switch", "auto_shuffle", "auto_shuffle", "rotation_auto_shuffle"),
        ("switch", "brightness_sensor", "auto_brightness", "art_mode_auto_brightness"),
        ("number", "slideshow_interval", "slideshow_interval", "rotation_interval"),
        ("number", "tv_window", "tv_window", "cache_on_tv"),
        ("number", "ha_window", "ha_window", "cache_in_ha"),
    )
    assert REMOVED == (("select", "interval_preset"), ("number", "gallery_page"), ("sensor", "art_library"))


async def test_renames_default_ids(hass):
    entry = _frame_entry(hass)
    _register_old_defaults(hass, entry)
    assert _ids_by_uid(hass, entry)["slideshow_enabled"] == f"switch.{PREFIX}_slideshow_enabled"

    await async_migrate_entity_ids(hass, entry)

    assert _ids_by_uid(hass, entry) == {
        "slideshow_enabled": f"switch.{PREFIX}_rotation",
        "auto_shuffle": f"switch.{PREFIX}_rotation_auto_shuffle",
        "brightness_sensor": f"switch.{PREFIX}_art_mode_auto_brightness",
        "slideshow_interval": f"number.{PREFIX}_rotation_interval",
        "tv_window": f"number.{PREFIX}_cache_on_tv",
        "ha_window": f"number.{PREFIX}_cache_in_ha",
    }
    assert entry.data[CONF_ENTITY_IDS_V31] is True


async def test_bare_old_object_id_is_renamed(hass):
    """An object ID that is exactly the old suffix has no prefix to keep."""
    entry = _frame_entry(hass)
    _register(hass, entry, "switch", "slideshow_enabled", "slideshow_enabled")
    await async_migrate_entity_ids(hass, entry)
    assert _ids_by_uid(hass, entry)["slideshow_enabled"] == "switch.rotation"


async def test_customised_id_untouched(hass):
    entry = _frame_entry(hass)
    _register(hass, entry, "switch", "slideshow_enabled", "my_rotation_toggle")
    await async_migrate_entity_ids(hass, entry)
    assert _ids_by_uid(hass, entry)["slideshow_enabled"] == "switch.my_rotation_toggle"
    assert entry.data[CONF_ENTITY_IDS_V31] is True


async def test_target_taken_is_skipped(hass, caplog):
    entry = _frame_entry(hass)
    registry = er.async_get(hass)
    # An orphan from another platform holds the registry target ...
    registry.async_get_or_create("switch", "other", "orphan", suggested_object_id="x_rotation")
    _register(hass, entry, "switch", "slideshow_enabled", "x_slideshow_enabled")
    # ... and a state without a registry entry holds the state-machine target.
    hass.states.async_set("number.x_rotation_interval", "5")
    _register(hass, entry, "number", "slideshow_interval", "x_slideshow_interval")
    _register(hass, entry, "number", "tv_window", "x_tv_window")

    with caplog.at_level(logging.WARNING, logger=entity_migration.__name__):
        await async_migrate_entity_ids(hass, entry)

    ids = _ids_by_uid(hass, entry)
    assert ids["slideshow_enabled"] == "switch.x_slideshow_enabled"
    assert ids["slideshow_interval"] == "number.x_slideshow_interval"
    assert ids["tv_window"] == "number.x_cache_on_tv"  # the others still move
    assert registry.async_get("switch.x_rotation").platform == "other"
    warnings = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    assert any("switch.x_rotation" in m for m in warnings), warnings
    assert any("number.x_rotation_interval" in m for m in warnings), warnings
    assert entry.data[CONF_ENTITY_IDS_V31] is True


async def test_second_run_is_noop(hass):
    entry = _frame_entry(hass)
    _register_old_defaults(hass, entry)
    await async_migrate_entity_ids(hass, entry)
    registry = er.async_get(hass)
    registry.async_update_entity(f"switch.{PREFIX}_rotation", new_entity_id=f"switch.{PREFIX}_slideshow_enabled")

    await async_migrate_entity_ids(hass, entry)

    assert _ids_by_uid(hass, entry)["slideshow_enabled"] == f"switch.{PREFIX}_slideshow_enabled"


async def test_removed_entities_deleted(hass):
    entry = _frame_entry(hass)
    for domain, uid_suffix in REMOVED:
        _register(hass, entry, domain, uid_suffix, f"{PREFIX}_{uid_suffix}")
    _register(hass, entry, "switch", "art_mode", f"{PREFIX}_art_mode")

    await async_migrate_entity_ids(hass, entry)

    assert _ids_by_uid(hass, entry) == {"art_mode": f"switch.{PREFIX}_art_mode"}


async def test_options_unchanged(hass):
    entry = _frame_entry(hass)
    _register_old_defaults(hass, entry)
    before = dict(entry.options)
    await async_migrate_entity_ids(hass, entry)
    assert dict(entry.options) == before == OPTIONS


async def test_frame_setup_migrates_before_forwarding(hass, tmp_path, library_loaded):
    src = _make_frame_db(tmp_path / "copies" / f"art_library_{OLD_ID}.db")
    entry = _frame_entry(hass, token="SAVED", **{CONF_ADOPT_FRAME_DB: str(src)})
    _register_old_defaults(hass, entry)
    _register(hass, entry, "select", "interval_preset", f"{PREFIX}_interval_preset")
    seen: list[dict[str, str]] = []

    async def _forward(entry_, platforms):
        seen.append(_ids_by_uid(hass, entry_))

    from .test_adoption import _frame_client

    with (
        patch.object(hass.config, "path", side_effect=lambda *parts: str(tmp_path.joinpath(*parts))),
        patch("custom_components.frame_curator.api.SamsungFrameClient", return_value=_frame_client()),
        patch.object(hass.config_entries, "async_forward_entry_setups", side_effect=_forward),
        patch("custom_components.frame_curator._reload_slideshow_timer", AsyncMock()),
    ):
        assert await api_init.async_setup_entry(hass, entry)

    assert seen[0]["slideshow_enabled"] == f"switch.{PREFIX}_rotation"
    assert "interval_preset" not in seen[0]
    assert entry.data[CONF_ENTITY_IDS_V31] is True
    # Adopted at this setup, so the source path is no longer stored.
    assert entry.data[CONF_ADOPTED] is True
    assert CONF_ADOPT_FRAME_DB not in entry.data
    assert entry.data[CONF_ADOPTED_FRAME_ID] == OLD_ID
    with patch.object(hass.config_entries, "async_unload_platforms", AsyncMock(return_value=True)):
        assert await api_init.async_unload_entry(hass, entry)


# -- adoption paths ---------------------------------------------------------------------


async def test_adoption_paths_cleared(hass, config_dir):  # noqa: F811
    src = _make_frame_db(config_dir / LEGACY_DB_DIR / f"art_library_{OLD_ID}.db")
    frame = _frame_entry(
        hass, **{CONF_ADOPT_FRAME_DB: str(src), CONF_ADOPTED: True, CONF_ADOPTED_ROWS: {"playlist": 3}}
    )

    clear_adoption_paths(hass, frame)

    assert CONF_ADOPT_FRAME_DB not in frame.data
    assert frame.data[CONF_ADOPTED] is True
    assert frame.data[CONF_ADOPTED_ROWS] == {"playlist": 3}

    # The next frame paired is not offered the database the first one adopted.
    result = await _pair_frame(hass)
    assert result["type"] == FlowResultType.CREATE_ENTRY
    assert CONF_ADOPT_FRAME_DB not in result["result"].data


async def test_adoption_path_kept_until_adopted(hass):
    """Before the first setup copies it, the frame still needs its source path."""
    frame = _frame_entry(hass, **{CONF_ADOPT_FRAME_DB: "/config/old/art_library_X.db"})
    clear_adoption_paths(hass, frame)
    assert frame.data[CONF_ADOPT_FRAME_DB] == "/config/old/art_library_X.db"


async def test_cleared_frame_still_takes_only_its_own_database(hass, config_dir):  # noqa: F811
    """With two old databases, the one not adopted is still offered."""
    legacy = config_dir / LEGACY_DB_DIR
    adopted = _make_frame_db(legacy / f"art_library_{OLD_ID}.db")
    _make_frame_db(legacy / "art_library_01AAAAAAAAAAAAAAAAAAAAAAAA.db")
    frame = _frame_entry(hass, **{CONF_ADOPT_FRAME_DB: str(adopted), CONF_ADOPTED: True})
    clear_adoption_paths(hass, frame)
    assert frame.data[CONF_ADOPTED_FRAME_ID] == OLD_ID

    result = await _pair_frame(hass)

    assert result["step_id"] == "frame_adopt"
    assert result["description_placeholders"]["candidates"].startswith("01AAAAAA")
    assert OLD_ID[:8] not in result["description_placeholders"]["candidates"]


async def test_library_setup_clears_adopted_from(hass):
    rows = {"art_library.db": {"local_art": 3}}
    library = MockConfigEntry(
        domain=DOMAIN,
        data={
            CONF_KIND: KIND_LIBRARY,
            CONF_ROLE: ROLE_PRIMARY,
            CONF_ADOPTED_FROM: "/config/old",
            CONF_ADOPTED_ROWS: rows,
        },
    )
    library.add_to_hass(hass)
    with patch("custom_components.frame_curator.library_runtime.async_setup_library", AsyncMock(return_value=True)):
        assert await api_init.async_setup_entry(hass, library)
    assert CONF_ADOPTED_FROM not in library.data
    assert library.data[CONF_ADOPTED_ROWS] == rows
