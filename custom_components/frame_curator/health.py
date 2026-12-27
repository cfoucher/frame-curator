"""TV fault streaks from the final outcomes of TV commands.

Memory only. Call it on the Home Assistant loop.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from time import monotonic

ART_POLL_SECONDS = 30  # also how long one piece of "the TV is awake" evidence lasts
_CONNECTION_SECONDS = 900
_STALE_SECONDS = 3600  # a channel failure after a longer gap starts a new streak
_CHANNEL_CAUSES = {"art": "art_connection", "remote": "remote_connection"}
CAUSES = ("upload", "rotation", *_CHANNEL_CAUSES.values())
_LOGGER = logging.getLogger(__name__)


class FrameHealth:
    """Track one failure streak for each cause.

    A cause opens after two failed uploads or display changes in a row, when the
    upload breaker pauses uploads, or when a channel still fails after 15 minutes
    in which the TV was known to be awake; two failures more than an hour apart do
    not count together. A success of the same operation closes it.
    ``on_outcome(cause, ok, failing)`` is called for every counted outcome.
    """

    def __init__(self, *, monotonic: Callable[[], float] = monotonic) -> None:
        self.on_outcome: Callable[[str, bool, bool], None] | None = None
        self._monotonic = monotonic
        self._causes: set[str] = set()
        self._upload_failures = 0
        self._rotation_failures = 0
        self._upload_timeouts = 0
        self._channel_failure_since: dict[str, float] = {}
        self._channel_last_failure: dict[str, float] = {}
        self._awake_seconds = 0.0
        self._awake_window: tuple[float, float] | None = None

    @property
    def causes(self) -> set[str]:
        """The causes that are failing now."""
        return set(self._causes)

    @property
    def awake(self) -> bool:
        """Whether current evidence says that the TV is on."""
        return self._awake_window is not None and self._monotonic() < self._awake_window[1]

    def upload(self, outcome: str) -> None:
        """Record a final transfer outcome: success, failed, timeout or paused.

        Timeouts count in the TV's upload breaker, which reports "paused". The
        breaker also counts timeouts that are not recorded here (the TV was not
        known to be on), so "paused" opens the fault only after two recorded ones.
        """
        if outcome == "success":
            self._upload_failures = self._upload_timeouts = 0
            self._record("upload", True)
            return
        if outcome == "failed":
            self._upload_failures += 1
        else:
            self._upload_timeouts += 1
        opens = (outcome == "failed" and self._upload_failures >= 2) or (
            outcome == "paused" and self._upload_timeouts >= 2
        )
        self._record("upload", False, opens)

    def rotation(self, ok: bool) -> None:
        """Record whether a change of the picture worked."""
        self._rotation_failures = 0 if ok else self._rotation_failures + 1
        self._record("rotation", ok, self._rotation_failures >= 2)

    def power(self, awake: bool | None) -> None:
        """Replace wake evidence and keep elapsed time only up to its expiry."""
        now = self._monotonic()
        if self._awake_window is not None:
            start, expires = self._awake_window
            self._awake_seconds += min(now, expires) - start
        self._awake_window = (now, now + ART_POLL_SECONDS) if awake else None

    def command(self, channel: str, ok: bool) -> None:
        """Record the final transport result of a command on one channel.

        A failure counts only while the TV is known to be awake.
        """
        cause = _CHANNEL_CAUSES[channel]
        if ok:
            self._channel_failure_since.pop(channel, None)
            self._channel_last_failure.pop(channel, None)
            self._record(cause, True)
            return
        if not self.awake:
            return
        now = self._monotonic()
        if now - self._channel_last_failure.get(channel, now) > _STALE_SECONDS:
            self._channel_failure_since.pop(channel, None)
        self._channel_last_failure[channel] = now
        elapsed = self._awake_seconds + now - self._awake_window[0]
        since = self._channel_failure_since.setdefault(channel, elapsed)
        self._record(cause, False, elapsed - since >= _CONNECTION_SECONDS)

    def _record(self, cause: str, ok: bool, opens: bool = False) -> None:
        if ok:
            self._causes.discard(cause)
        elif opens:
            self._causes.add(cause)
        if self.on_outcome is None:
            return
        try:
            self.on_outcome(cause, ok, cause in self._causes)
        except Exception:  # a report must never break the TV command
            _LOGGER.exception("Could not record a TV outcome")
