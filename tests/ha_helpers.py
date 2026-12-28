"""Small test helpers for real Home Assistant config entries and timers."""

import logging
import time
from datetime import UTC, datetime, timedelta
from types import MappingProxyType
from unittest.mock import patch

from homeassistant.config_entries import SOURCE_USER, ConfigEntry, ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.helpers import event
from homeassistant.helpers.entity_platform import EntityPlatform
from homeassistant.util import dt as dt_util
from homeassistant.util.async_ import get_scheduled_timer_handles


class MockConfigEntry(ConfigEntry):
    """Build a real entry with defaults for the fields these tests omit."""

    def __init__(
        self,
        *,
        domain,
        data=None,
        options=None,
        title="Mock Title",
        unique_id=None,
        version=1,
        minor_version=None,
        source=SOURCE_USER,
        entry_id=None,
    ):
        if minor_version is None:
            minor_version = 2 if domain == "frame_curator" and version == 4 else 1
        super().__init__(
            domain=domain,
            data=data or {},
            options=options,
            title=title,
            unique_id=unique_id,
            version=version,
            minor_version=minor_version,
            source=source,
            entry_id=entry_id,
            discovery_keys=MappingProxyType({}),
            subentries_data=(),
        )

    def add_to_hass(self, hass: HomeAssistant) -> None:
        """Seed an entry without setup so each test controls its lifecycle."""
        hass.config_entries._entries[self.entry_id] = self

    def mock_state(self, hass: HomeAssistant, state: ConfigEntryState) -> None:
        """Put an entry in a partial lifecycle state for a focused test."""
        self._async_set_state(hass, state, None)


def MockEntityPlatform(hass: HomeAssistant) -> EntityPlatform:
    """Provide real platform data to an entity tested outside platform setup."""
    return EntityPlatform(
        hass=hass,
        logger=logging.getLogger(__name__),
        domain="test_domain",
        platform_name="frame_curator",
        platform=None,
        scan_interval=timedelta(seconds=30),
        entity_namespace=None,
    )


def async_fire_time_changed(hass: HomeAssistant, when: datetime | None = None) -> None:
    """Run due event-loop timers against the wall clock supplied by a test."""
    # HA adds up to half a second of jitter to scheduled work.
    now = (datetime.now(UTC) if when is None else dt_util.as_utc(when)) + timedelta(
        microseconds=event.RANDOM_MICROSECOND_MAX
    )
    timestamp = now.timestamp()
    deadline = hass.loop.time() + (timestamp - time.time())
    with patch.object(event, "time_tracker_utcnow", return_value=now), patch.object(
        event, "time_tracker_timestamp", return_value=timestamp
    ):
        for timer in list(get_scheduled_timer_handles(hass.loop)):
            if not timer.cancelled() and timer.when() <= deadline:
                timer._run()
                timer.cancel()
