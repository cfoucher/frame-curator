"""Frame sensors: the gallery sensor is gone (3.1.0); only the playlist remains."""

from __future__ import annotations

from unittest.mock import MagicMock

from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.frame_curator.const import DOMAIN
from custom_components.frame_curator.runtime import (
    SamsungFrameRuntimeData,
)
from custom_components.frame_curator.sensor import async_setup_entry


async def test_frame_without_runtime_adds_no_sensors(hass, library_loaded):
    """No frame runtime, no playlist sensor, and no library gallery in its place."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={"host": "frame.local"},
        unique_id="frame-no-runtime",
    )
    entry.add_to_hass(hass)
    entry.runtime_data = SamsungFrameRuntimeData(client=MagicMock())
    add_entities = MagicMock()

    await async_setup_entry(hass, entry, add_entities)

    add_entities.assert_not_called()
