"""Tests for the slideshow interval preset select."""

from types import SimpleNamespace
from unittest.mock import patch

import pytest

from custom_components.frame_curator.const import (
    CONF_SLIDESHOW_INTERVAL,
)
from custom_components.frame_curator.select import (
    SamsungFrameSlideshowIntervalSelect,
)


@pytest.fixture
def entry():
    """A stand-in entry whose options are a plain mutable dict."""
    return SimpleNamespace(
        entry_id="frame123",
        title="The Frame",
        data={},
        options={},
    )


def test_current_option_maps_minutes(entry):
    """A saved preset value maps back to its label."""
    entry.options[CONF_SLIDESHOW_INTERVAL] = 120
    assert SamsungFrameSlideshowIntervalSelect(entry).current_option == "2 h"


@pytest.mark.parametrize(
    ("minutes", "expected"),
    [
        (45, "30 min"),  # closest preset not greater than the value
        (10, "15 min"),  # below the lowest preset: default fallback
        (500, "6 h"),  # above range: closest preset not greater
    ],
)
def test_non_preset_minutes_resolve_to_closest_preset_or_default(
    entry, minutes, expected
):
    """A saved value that is not a preset still yields a valid preset label."""
    entry.options[CONF_SLIDESHOW_INTERVAL] = minutes
    assert SamsungFrameSlideshowIntervalSelect(entry).current_option == expected


async def test_select_option_writes_minutes(entry, hass):
    """Selecting a label writes the mapped minutes into the merged options."""
    entity = SamsungFrameSlideshowIntervalSelect(entry)
    entity.hass = hass
    entry.options["existing"] = "keep"
    with (
        patch.object(hass.config_entries, "async_update_entry") as spy,
        patch.object(entity, "async_write_ha_state"),
    ):
        await entity.async_select_option("4 h")

    spy.assert_called_once()
    _, kwargs = spy.call_args
    assert kwargs["options"][CONF_SLIDESHOW_INTERVAL] == 240
    # The write merges existing options rather than replacing them.
    assert kwargs["options"]["existing"] == "keep"
