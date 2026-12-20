"""Per-TV incident state. Update and subscribe on the Home Assistant loop."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from datetime import UTC, datetime
from functools import partial
from time import monotonic
from typing import Any

from homeassistant.const import EVENT_HOMEASSISTANT_FINAL_WRITE
from homeassistant.core import CoreState, Event, HomeAssistant, callback
from homeassistant.helpers.storage import Store

from .const import DOMAIN

ART_POLL_SECONDS = 30
_CONNECTION_SECONDS = 900
_CHANNEL_CAUSES = {"art": "art_connection", "remote": "remote_connection"}
_CAUSES = frozenset({"upload", "rotation", "storage", *_CHANNEL_CAUSES.values()})
_LOGGER = logging.getLogger(__name__)
_HEALTH_STORES = f"{DOMAIN}.health"


def _as_utc(value: Any) -> datetime | None:
    try:
        if isinstance(value, str):
            value = datetime.fromisoformat(value)
        if isinstance(value, datetime) and value.utcoffset() is not None:
            return value.astimezone(UTC)
    except (OverflowError, ValueError):
        pass
    return None


class FrameHealth:
    """Track independent failure streaks inside a single visible incident."""

    def __init__(
        self,
        *,
        monotonic: Callable[[], float] = monotonic,
        utcnow: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._monotonic = monotonic
        self._utcnow = utcnow
        self._causes: set[str] = set()
        self._incident_since: datetime | None = None
        self._retry_at: datetime | None = None
        self._upload_failures = 0
        self._rotation_failures = 0
        self._channel_failure_since: dict[str, float] = {}
        self._awake_seconds = 0.0
        self._awake_window: tuple[float, float] | None = None
        self._listeners: dict[object, Callable[[], None]] = {}

    def upload(self, outcome: str, retry_at: datetime | None = None) -> None:
        """Record a final transfer outcome. Timeouts count in the TV breaker."""
        causes = self._causes.copy()
        retry = self._retry_at
        if outcome == "success":
            self._upload_failures = 0
            causes.difference_update(("upload", "storage"))
            retry = None
        elif outcome == "paused":
            causes.add("upload")
            retry = _as_utc(retry_at)
        elif outcome == "failed":
            self._upload_failures += 1
            if self._upload_failures >= 2:
                causes.add("upload")
        elif outcome == "storage_full":
            causes.add("storage")
        self._update(causes, retry)

    def rotation(self, ok: bool) -> None:
        causes = self._causes.copy()
        if ok:
            self._rotation_failures = 0
            causes.discard("rotation")
        else:
            self._rotation_failures += 1
            if self._rotation_failures >= 2:
                causes.add("rotation")
        self._update(causes, self._retry_at)

    def power(self, awake: bool | None) -> None:
        """Replace wake evidence and keep elapsed time only up to its expiry."""
        now = self._monotonic()
        if self._awake_window is not None:
            start, expires = self._awake_window
            self._awake_seconds += min(now, expires) - start
        self._awake_window = (now, now + ART_POLL_SECONDS) if awake else None

    def command(self, channel: str, ok: bool) -> None:
        """Track the final transport result of a command on one channel."""
        cause = _CHANNEL_CAUSES[channel]
        causes = self._causes.copy()
        if ok:
            self._channel_failure_since.pop(channel, None)
            causes.discard(cause)
        else:
            now = self._monotonic()
            if self._awake_window is None or now >= self._awake_window[1]:
                return
            elapsed = self._awake_seconds + now - self._awake_window[0]
            since = self._channel_failure_since.setdefault(channel, elapsed)
            if elapsed - since >= _CONNECTION_SECONDS:
                causes.add(cause)
        self._update(causes, self._retry_at)

    def snapshot(self) -> dict[str, Any]:
        """Return public JSON-safe incident data, with no expired retry time."""
        retry = self._future(self._retry_at, self._utcnow())
        return {
            "causes": sorted(self._causes),
            "incident_since": self._incident_since.isoformat() if self._incident_since else None,
            "retry_at": retry.isoformat() if retry is not None else None,
        }

    def restore(self, data: dict[str, Any]) -> None:
        """Restore an active incident silently. Do not restore timing evidence."""
        causes = data.get("causes")
        self._causes = (
            {cause for cause in causes if isinstance(cause, str) and cause in _CAUSES}
            if isinstance(causes, list)
            else set()
        )
        self._incident_since = (_as_utc(data.get("incident_since")) or self._utcnow()) if self._causes else None
        # The upload breaker starts fresh with the client, even during an incident.
        self._retry_at = None
        self._upload_failures = 0
        self._rotation_failures = 0
        self._channel_failure_since.clear()
        self._awake_seconds = 0.0
        self._awake_window = None

    def subscribe(self, listener: Callable[[], None]) -> Callable[[], None]:
        """Subscribe to changes to the visible incident, and return an unsubscribe."""
        key = object()
        self._listeners[key] = listener

        def unsubscribe() -> None:
            self._listeners.pop(key, None)

        return unsubscribe

    @staticmethod
    def _future(value: datetime | None, now: datetime) -> datetime | None:
        return value if value is not None and value > now else None

    def _update(self, causes: set[str], retry_at: datetime | None) -> None:
        now = self._utcnow()
        retry_at = self._future(retry_at, now)
        changed = causes != self._causes or retry_at != self._future(self._retry_at, now)
        self._retry_at = retry_at
        if not changed:
            return
        if not causes:
            self._incident_since = None
        elif not self._causes:
            self._incident_since = now
        self._causes = causes
        for listener in tuple(self._listeners.values()):
            try:
                listener()
            except Exception:
                _LOGGER.exception("TV health listener failed")


@callback
def frame_health_store(hass: HomeAssistant, entry_id: str) -> FrameHealthStore:
    """Keep the same writer across reloads, including after a cancelled unload."""
    stores = hass.data.setdefault(_HEALTH_STORES, {})
    if entry_id not in stores:
        stores[entry_id] = FrameHealthStore(hass, entry_id)
    return stores[entry_id]


async def async_remove_frame_health(hass: HomeAssistant, entry_id: str) -> None:
    """Remove the incident after any in-flight write completes."""
    store = frame_health_store(hass, entry_id)

    async def remove() -> None:
        await store.async_remove()
        hass.data[_HEALTH_STORES].pop(entry_id)

    task = hass.async_create_task(remove(), f"remove frame health {entry_id}", eager_start=False)
    try:
        await asyncio.shield(task)
    except asyncio.CancelledError:
        # Keep HA's entry lock until the unlink finishes, even if the caller
        # cancels. A reload must not restore data that is about to be deleted.
        await asyncio.shield(task)
        raise


class FrameHealthStore:
    """Persist a TV incident independently of its entity and upload breaker."""

    def __init__(self, hass: HomeAssistant, entry_id: str) -> None:
        self._hass = hass
        self._store = Store[dict[str, Any]](hass, 1, f"{_HEALTH_STORES}.{entry_id}", atomic_writes=True)
        self._incident: dict[str, Any] | None = None
        self._pending: dict[str, Any] | None = None
        self._writer: asyncio.Task[None] | None = None
        self._unsubscribe: Callable[[], None] | None = None
        self._unsubscribe_final_write: Callable[[], None] | None = None

    async def async_attach(self, health: FrameHealth) -> None:
        """Restore the incident before listening to live changes."""
        await self.async_detach()
        # If the flush still fails, the pending snapshot is newer than disk.
        data = self._pending
        if data is None:
            data = await self._store.async_load()
        health.restore(data if isinstance(data, dict) else {})
        self._incident = self._incident_data(health)
        self._unsubscribe = health.subscribe(partial(self._async_changed, health))
        self._cancel_final_write()
        self._unsubscribe_final_write = self._hass.bus.async_listen_once(
            EVENT_HOMEASSISTANT_FINAL_WRITE, self._async_final_write
        )

    async def async_detach(self) -> None:
        """Stop listening and flush the last incident on unload."""
        self._detach()
        await self._async_flush()
        if self._pending is None:
            self._cancel_final_write()

    async def async_remove(self) -> None:
        """Discard pending data and wait for any write before deleting."""
        self._detach()
        self._cancel_final_write()
        self._pending = None
        await self._async_flush()
        await self._store.async_remove()

    def _detach(self) -> None:
        if self._unsubscribe is not None:
            self._unsubscribe()
            self._unsubscribe = None

    def _cancel_final_write(self) -> None:
        if self._unsubscribe_final_write is not None:
            self._unsubscribe_final_write()
            self._unsubscribe_final_write = None

    @staticmethod
    def _incident_data(health: FrameHealth) -> dict[str, Any]:
        data = health.snapshot()
        del data["retry_at"]
        return data

    @callback
    def _async_changed(self, health: FrameHealth) -> None:
        incident = self._incident_data(health)
        if incident != self._incident:
            self._incident = self._pending = incident
            self._async_start_writer()

    @callback
    def _async_start_writer(self) -> None:
        if (
            self._pending is not None
            and self._hass.state is not CoreState.stopping
            and (self._writer is None or self._writer.done())
        ):
            # Register the writer before Store submits executor work. HA
            # cancels executor jobs from untracked tasks when it starts to stop.
            self._writer = self._hass.async_create_task(
                self._async_write(), f"save {self._store.key}", eager_start=False
            )

    async def _async_write(self) -> None:
        # Store defers writes during STOP. Keep ownership of pending data until
        # FINAL_WRITE so removal only ever needs to drain this one writer.
        while (data := self._pending) is not None and self._hass.state is not CoreState.stopping:
            try:
                await self._store.async_save(data)
                # HA logs some write failures and returns normally. Verify the
                # snapshot before discarding it, so reload can use newer data.
                saved = await self._store.async_load()
            except Exception:  # noqa: BLE001 - a storage failure must not block teardown
                _LOGGER.exception("Could not save the Frame Curator health incident")
                saved = None
            if self._pending is data:
                if saved != data:
                    return  # Leave this snapshot for the next update or flush.
                self._pending = None

    async def _async_flush(self) -> None:
        writer = self._writer
        if writer is not None:
            await asyncio.shield(writer)
        self._async_start_writer()
        if self._writer is not None and self._writer is not writer:
            await asyncio.shield(self._writer)

    async def _async_final_write(self, _event: Event) -> None:
        self._unsubscribe_final_write = None
        await self.async_detach()
