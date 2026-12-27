"""Media Player platform for Frame Curator."""

from __future__ import annotations

import logging
from urllib.parse import unquote

from homeassistant.components import media_source
from homeassistant.components.media_player import MediaPlayerEntity
from homeassistant.components.media_player.const import MediaPlayerEntityFeature
from homeassistant.components.media_source.models import MediaSourceItem
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.update_coordinator import CoordinatorEntity, DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .cache import check_name
from .compat import create_entry_coordinator
from .const import DOMAIN
from .health import ART_POLL_SECONDS
from .runtime import SamsungFrameConfigEntry, frame_device_info
from .tv_entity import TvBackedEntity, tv_ready

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: SamsungFrameConfigEntry,
    async_add_entities,
) -> None:
    """Set up the Samsung Frame media player from a config entry."""
    client = entry.runtime_data.client
    coordinator = ensure_art_coordinator(hass, entry)

    if tv_ready(client):
        await coordinator.async_config_entry_first_refresh()

    async_add_entities([SamsungFrameMediaPlayer(hass, entry, coordinator)])
    # NOTE: the set_artmode / upload_art / playlist services are registered
    # as domain services in __init__.py (with WoL / power-key / matte
    # handling) and target this entity via services.yaml. They are intentionally
    # not registered as entity-platform services here to avoid a duplicate,
    # divergent implementation.


def ensure_art_coordinator(hass: HomeAssistant, entry: SamsungFrameConfigEntry) -> DataUpdateCoordinator:
    """The frame's Art Mode poll, shared by the frame runtime (3.3.0: seen-time
    rotation), the media player and the Art Mode switch (2.1.0). Created at
    frame setup; synchronous, so it is created once.

    Its data carries ``fresh``: True for an answer from this poll, False for
    the previous data kept over one tolerated failure (never counted as seen).
    """
    runtime = entry.runtime_data
    if runtime.coordinator is not None:
        return runtime.coordinator
    client = runtime.client
    failures = 0

    async def async_update_data():
        """Fetch art-mode status + current artwork over a single connection."""
        nonlocal failures
        if not tv_ready(client):
            # 2.1.0: asleep since startup; the entity is unavailable and the
            # poll makes no TV call until the handshake finishes. After an Art
            # handshake failure it asks REST only, to time the outage.
            await client.async_poll_before_connect()
            return {"status": None, "content_id": None, "fresh": True}
        try:
            data = await client.async_get_state()
        except Exception as err:
            # The TV drops one short-lived socket now and then; one failed poll
            # keeps the previous data so the entity does not flap unavailable.
            failures += 1
            lost = failures > 1 or coordinator.data is None
            runtime.tv_settings.observe(hass, entry, False if lost else None)
            if failures > 1:
                await client.async_record_lost_poll(err)
            else:
                client.health.power(None)
            if lost:
                raise UpdateFailed(str(err)) from err
            _LOGGER.debug(
                "Tolerated poll failure host=%s: %r", client.host, err
            )
            return {**coordinator.data, "fresh": False}
        failures = 0
        data = data or {}
        status = data.get("status")
        art_on = status in ("on", "true", "1")
        runtime.tv_settings.observe(hass, entry, None if status is None else art_on)
        client.health.power(True if art_on else None)
        return {**data, "fresh": True}

    coordinator = create_entry_coordinator(
        hass,
        _LOGGER,
        entry,
        name="frame_curator_art_mode",
        update_method=async_update_data,
        update_interval=dt_util.dt.timedelta(seconds=ART_POLL_SECONDS),
    )
    runtime.coordinator = coordinator
    return coordinator


class SamsungFrameMediaPlayer(TvBackedEntity, CoordinatorEntity, MediaPlayerEntity):
    """Representation of the Samsung Frame TV."""

    _attr_has_entity_name = True
    _attr_name = None  # Use device name
    _attr_supported_features = (
        MediaPlayerEntityFeature.TURN_ON
        | MediaPlayerEntityFeature.TURN_OFF
        | MediaPlayerEntityFeature.PLAY_MEDIA
        | MediaPlayerEntityFeature.BROWSE_MEDIA
    )

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry, coordinator: DataUpdateCoordinator) -> None:
        """Initialize the entity."""
        super().__init__(coordinator)
        self.hass = hass
        self._entry = entry
        self._client = entry.runtime_data.client
        self._attr_unique_id = entry.data.get("duid") or entry.entry_id
        self._attr_device_info = frame_device_info(entry)

    async def _async_tv_connected(self) -> None:
        """The TV answered: poll it now rather than at the next interval.

        (Not on add: setup already did the first refresh when the TV was up.)
        """
        await self.coordinator.async_request_refresh()
        if self.entity_id:
            self.async_write_ha_state()

    @property
    def available(self) -> bool:
        # 2.1.5, as the Art Mode switch (2.1.1): with a wake path configured,
        # turn_on can wake the TV, so the player stays available while the TV
        # sleeps (state off). Without one it follows the TV, as before.
        from .art_mode_on import has_wake_path

        if has_wake_path(self._entry.options):
            return True
        return super().available

    def _reachable(self) -> bool:
        """The TV answered the handshake and the last poll."""
        return tv_ready(self._client) and self.coordinator.last_update_success

    @property
    def state(self):
        """Return the state of the entity based on art mode."""
        if not self._reachable():
            # Asleep (only reached with a wake path; otherwise unavailable):
            # off, not the failed poll's stale value.
            return "off"
        # Prefer the coordinator's status: a poll that failed over a dropped
        # socket still carries the last known art mode, so a cached poll must
        # not flip the state to off just because the TV socket is closed.
        status = (self.coordinator.data or {}).get("status")
        if status in ("on", "true", "1"):
            return "on"
        elif status in ("off", "false", "0"):
            return "off"
        # If we can't tell, fallback to connected assumption
        return "on" if self._client.is_connected else "off"

    @property
    def extra_state_attributes(self):
        """Return the state attributes."""
        data = self.coordinator.data or {}
        status = data.get("status")
        reachable = self._reachable()
        return {
            "art_mode_status": status if status is not None else "unknown",
            # 2.1.5: false whenever the TV is asleep, also since startup
            # (the poll then succeeds with no status and is_connected may be
            # a stale flag from an earlier session).
            "connected": bool(reachable and self._client.is_connected),
            # The TV answered the handshake and the last poll. The card reads
            # it: with a wake path the player stays available while asleep.
            "tv_reachable": reachable,
            "content_id": data.get("content_id"),
        }

    async def _async_set_art_mode(self, enabled: bool) -> None:
        # 2.1.5: the Art Mode switch's path (art_mode_on): on wakes the TV
        # (Wake-on-LAN, wait, verified retries) and shares one sequence per
        # frame with the switch and set_artmode; off is a verified
        # set_artmode(False). 2.1.4 called set_artmode directly: no wake, no
        # power key, no retries and no error.
        from .art_mode_on import async_entity_set_art_mode

        await async_entity_set_art_mode(self.hass, self._entry, self._client, enabled)
        await self.coordinator.async_request_refresh()

    async def async_turn_on(self) -> None:
        """Turn the media player on (enter Art Mode, waking the TV if needed)."""
        await self._async_set_art_mode(True)

    async def async_turn_off(self) -> None:
        """Turn the media player off (leave Art Mode)."""
        await self._async_set_art_mode(False)

    async def async_browse_media(self, media_content_type=None, media_content_id=None):
        """Browse media sources, limited to images (the art library)."""
        return await media_source.async_browse_media(
            self.hass,
            media_content_id,
            content_filter=lambda item: item.media_content_type.startswith("image"),
        )

    async def async_play_media(self, media_type: str, media_id: str, **kwargs) -> None:
        """Show a library image selected from the Media panel now (Show now)."""
        if not media_source.is_media_source_id(media_id):
            raise HomeAssistantError("Only Home Assistant media-source items are supported")
        sourced = MediaSourceItem.from_uri(self.hass, media_id, None)
        if sourced.domain != DOMAIN:
            raise HomeAssistantError("Only Samsung Frame Art library items can be sent to the Frame")

        name = unquote(sourced.identifier or "")
        try:
            check_name(name)
        except ValueError as err:
            raise HomeAssistantError("Not a library item") from err
        frame = self._entry.runtime_data.frame
        if frame is None:
            raise HomeAssistantError("This Frame's playlist runtime is not ready")
        try:
            shown = await frame.show_now(name)
        except ValueError as err:  # includes ArtworkDecodeError
            raise HomeAssistantError(f"Cannot show {name}: {err}") from err
        if not shown:
            raise HomeAssistantError(
                f"Cannot show {name} now: Art Mode is off, or the image is not "
                "available or could not be uploaded"
            )
