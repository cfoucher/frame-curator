"""Per-TV incident state. Update and subscribe on the Home Assistant loop."""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import UTC, datetime
from time import monotonic
from typing import Any

ART_POLL_SECONDS = 30
_CONNECTION_SECONDS = 900
_CHANNEL_CAUSES = {"art": "art_connection", "remote": "remote_connection"}
_CAUSES = frozenset({"upload", "rotation", "storage", *_CHANNEL_CAUSES.values()})
_LOGGER = logging.getLogger(__name__)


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
