"""Tests for async_migrate_entry (config entry v2 -> v3 -> v4)."""
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.frame_curator import async_migrate_entry
from custom_components.frame_curator.const import (
    DEFAULT_MATTE_COLOR,
    DEFAULT_MATTE_STYLE,
    DOMAIN,
)


async def test_migrate_v2_to_v3_cleans_legacy_keys(hass):
    entry = MockConfigEntry(
        domain=DOMAIN,
        version=2,
        data={"host": "1.2.3.4"},
        options={"matte_enabled": True, "slideshow_source_dir": "/media/custom"},
    )
    entry.add_to_hass(hass)

    assert await async_migrate_entry(hass, entry)

    assert entry.version == 4
    assert entry.data["kind"] == "frame"
    assert entry.options["matte_style"] == DEFAULT_MATTE_STYLE
    assert entry.options["matte_color"] == DEFAULT_MATTE_COLOR
    assert "matte_enabled" not in entry.options
    # The customised folder moves on to the library entry.
    assert entry.data["pending_library"] == {"library_dir": "/media/custom"}
    assert "library_dir" not in entry.options
    assert "slideshow_source_dir" not in entry.options


async def test_migrate_legacy_matte_disabled(hass):
    entry = MockConfigEntry(
        domain=DOMAIN, version=2, data={"host": "1.2.3.4"}, options={"matte_enabled": False}
    )
    entry.add_to_hass(hass)
    assert await async_migrate_entry(hass, entry)
    assert entry.options["matte_style"] == "none"


async def test_migrate_v3_marks_a_frame_and_stashes_library_settings(hass):
    entry = MockConfigEntry(
        domain=DOMAIN,
        version=3,
        data={"host": "1.2.3.4"},
        options={"matte_style": "none", "library_dir": "/media/lib"},
    )
    entry.add_to_hass(hass)
    assert await async_migrate_entry(hass, entry)
    assert entry.version == 4
    assert entry.data == {
        "host": "1.2.3.4",
        "kind": "frame",
        "migrate_frame_data": True,
        "pending_library": {"library_dir": "/media/lib"},
    }
    # 4.2 (2.0.4): the old default fit (crop) becomes smart.
    assert entry.options == {"matte_style": "none", "resize_mode": "smart"}


async def test_migrate_is_noop_on_v4(hass):
    entry = MockConfigEntry(
        domain=DOMAIN, version=4, data={"kind": "library", "role": "client"}, options={"a": 1}
    )
    entry.add_to_hass(hass)
    assert await async_migrate_entry(hass, entry)
    assert entry.version == 4
    assert entry.data == {"kind": "library", "role": "client"}
    assert entry.options == {"a": 1}


async def test_migrate_refuses_downgrade(hass):
    entry = MockConfigEntry(domain=DOMAIN, version=5, data={})
    entry.add_to_hass(hass)
    assert not await async_migrate_entry(hass, entry)


async def test_migrate_4_1_to_4_2_moves_crop_users_to_smart(hass):
    """2.0.4: Image fit 'crop' (and the old unset default) becomes 'smart'."""
    entries = {}
    for key, options in (
        ("crop", {"resize_mode": "crop", "matte_style": "none"}),
        ("unset", {"matte_style": "none"}),
        ("fit", {"resize_mode": "fit"}),
    ):
        entry = MockConfigEntry(
            domain=DOMAIN, version=4, minor_version=1, data={"host": "h", "kind": "frame"}, options=options
        )
        entry.add_to_hass(hass)
        assert await async_migrate_entry(hass, entry)
        assert entry.minor_version == 2
        entries[key] = entry
    assert entries["crop"].options == {"resize_mode": "smart", "matte_style": "none"}
    assert entries["unset"].options == {"resize_mode": "smart", "matte_style": "none"}
    assert entries["fit"].options == {"resize_mode": "fit"}

    # A user who picks Crop again after 2.0.4 keeps it: 4.2 is not migrated.
    hass.config_entries.async_update_entry(entries["crop"], options={"resize_mode": "crop"})
    assert await async_migrate_entry(hass, entries["crop"])
    assert entries["crop"].options == {"resize_mode": "crop"}


async def test_migrate_4_1_library_entry_only_bumps_the_minor_version(hass):
    entry = MockConfigEntry(
        domain=DOMAIN, version=4, minor_version=1, data={"kind": "library", "role": "primary"}, options={"a": 1}
    )
    entry.add_to_hass(hass)
    assert await async_migrate_entry(hass, entry)
    assert entry.minor_version == 2
    assert entry.options == {"a": 1}


def test_config_flow_minor_version_is_2():
    from custom_components.frame_curator.config_flow import SamsungFrameConfigFlow

    assert SamsungFrameConfigFlow.VERSION == 4
    assert SamsungFrameConfigFlow.MINOR_VERSION == 2


async def test_old_versions_migrate_through_to_4_2(hass):
    entry = MockConfigEntry(domain=DOMAIN, version=3, data={"host": "1.2.3.4"}, options={"resize_mode": "crop"})
    entry.add_to_hass(hass)
    assert await async_migrate_entry(hass, entry)
    assert (entry.version, entry.minor_version) == (4, 2)
    assert entry.options["resize_mode"] == "smart"
