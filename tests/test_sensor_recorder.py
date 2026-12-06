"""Recorder contract tests for the art-library sensor."""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from unittest.mock import AsyncMock, MagicMock, patch

from homeassistant.const import MATCH_ALL
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.frame_curator.const import DOMAIN
from custom_components.frame_curator.runtime import (
    SamsungFrameRuntimeData,
)
from custom_components.frame_curator.sensor import (
    SamsungFrameLibrarySensor,
    async_setup_entry,
)


async def test_library_sensor_ignores_superseded_filter_and_counts_replica(
    hass, library_loaded
):
    """The slideshow filter is gone: the gallery lists every replica row."""
    with closing(sqlite3.connect(library_loaded.replica_path)) as conn, conn:
        for name, tags in (("nature.png", "nature, green"), ("city.png", "city, night")):
            conn.execute(
                "INSERT INTO replica (name, tags, processed_at, file_size, revision) "
                "VALUES (?, ?, '2026-01-01', 4, 1)",
                (name, tags),
            )
    client = MagicMock()
    # The TV's own art rows are no longer the gallery.
    client.async_get_library_data = AsyncMock(return_value={"items": []})
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={"host": "frame.local"},
        unique_id="frame-filter",
    )
    entry.add_to_hass(hass)
    entry.runtime_data = SamsungFrameRuntimeData(client=client)
    filter_entity = er.async_get(hass).async_get_or_create(
        "text",
        DOMAIN,
        f"{entry.entry_id}_slideshow_filter",
        config_entry=entry,
        suggested_object_id="renamed_frame_filter",
    )
    hass.states.async_set(filter_entity.entity_id, "nature")
    add_entities = MagicMock()

    with patch(
        "custom_components.frame_curator.sensor.signed_local_url",
        return_value="/thumbnail",
    ):
        await async_setup_entry(hass, entry, add_entities)

    sensor = add_entities.call_args.args[0][0]
    assert sensor.coordinator.data["filtered_count"] == 2
    assert sensor.coordinator.data["items"] == [
        {
            "id": "city.png",
            "is_favorite": False,
            "category": "Gallery",
            "tags": "city, night",
            "name": "city.png",
            "thumbnail": "/thumbnail",
        },
        {
            "id": "nature.png",
            "is_favorite": False,
            "category": "Gallery",
            "tags": "nature, green",
            "name": "nature.png",
            "thumbnail": "/thumbnail",
        },
    ]
    assert sensor.native_value == 2
    client.async_get_library_data.assert_not_awaited()


def test_large_gallery_stays_live_without_entering_recorder_history():
    """Oversized dashboard data remains live but is excluded from Recorder."""
    items = [
        {
            "id": f"local-{index:08d}",
            "is_favorite": index % 2 == 0,
            "category": "Gallery",
            "tags": ", ".join([f"descriptive-tag-{index}-{tag}" for tag in range(30)]),
            "name": f"descriptive-artwork-name-{index}.png",
            "thumbnail": f"/api/frame_curator/thumbnail/local-{index:08d}?authSig={'x' * 180}",
        }
        for index in range(25)
    ]
    coordinator = MagicMock()
    coordinator.data = {
        "items": items,
        "total_count": 125,
        "filtered_count": 125,
        "total_pages": 5,
        "current_page": 1,
        "top_tags": [f"tag-{index}" for index in range(10)],
    }
    entry = MockConfigEntry(domain=DOMAIN, data={"host": "frame.local"})

    entity = SamsungFrameLibrarySensor(coordinator, entry)
    live_attributes = entity.extra_state_attributes

    assert entity.native_value == 125
    assert live_attributes["items"] == items
    assert len(json.dumps(live_attributes)) > 16_384
    assert MATCH_ALL in entity._unrecorded_attributes
