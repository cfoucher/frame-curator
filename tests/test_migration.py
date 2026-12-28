"""Compatibility checks for stored config entries."""

import pytest
from homeassistant.config_entries import ConfigEntryState

from custom_components.frame_curator import async_migrate_entry
from custom_components.frame_curator.config_flow import SamsungFrameConfigFlow
from custom_components.frame_curator.const import DOMAIN
from tests.ha_helpers import MockConfigEntry


@pytest.mark.parametrize("marker", [{"pending_library": {}}, {"migrate_frame_data": True}])
async def test_unfinished_split_is_refused(hass, marker):
    data = {"kind": "frame", "host": "192.0.2.1", **marker}
    entry = MockConfigEntry(
        domain=DOMAIN, title="Living room", version=4, minor_version=2, data=data,
    )
    entry.add_to_hass(hass)

    assert not await hass.config_entries.async_setup(entry.entry_id)
    assert entry.state is ConfigEntryState.SETUP_ERROR
    assert entry.data == data
    assert entry.reason == (
        'The config entry "Living room" (version 4.2, unfinished upgrade) is in a format from before '
        "Frame Curator 4.9.0, which this version cannot read. "
        "Before you update again, install Frame Curator 4.9.0, enable the entry if it is disabled, "
        "and start Home Assistant until the upgrade is complete. "
        "An enrolled Primary may need offline maintenance in 4.9.0."
    )


async def test_migrate_is_noop_on_newer_minor_version(hass):
    entry = MockConfigEntry(
        domain=DOMAIN, version=4, minor_version=3, data={"kind": "library", "role": "client"}, options={"a": 1}
    )
    entry.add_to_hass(hass)
    assert await async_migrate_entry(hass, entry)
    assert (entry.version, entry.minor_version) == (4, 3)
    assert entry.data == {"kind": "library", "role": "client"}
    assert entry.options == {"a": 1}


async def test_migrate_refuses_downgrade(hass):
    entry = MockConfigEntry(domain=DOMAIN, version=5, data={})
    entry.add_to_hass(hass)
    assert not await async_migrate_entry(hass, entry)


def test_config_flow_minor_version_is_2():
    assert (SamsungFrameConfigFlow.VERSION, SamsungFrameConfigFlow.MINOR_VERSION) == (4, 2)
