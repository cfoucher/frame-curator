"""Seen-time accounting for rotation (pure; no Home Assistant imports).

A picture rotates after it has been *seen* for the Rotation interval. Seen
time is credited only between two consecutive fresh, successful polls that
both report Art Mode on with the same content, and that content is the timed
picture. Every time value is monotonic seconds supplied by the caller.

The Art Mode session (for the 5-minute minimum):

* A *live* poll (fresh, Art Mode on) starts a session when none is running.
* A fresh poll with Art Mode explicitly off, or an *unreachable* poll (the
  update itself failed), ends the session.
* Any other poll is neutral for the session: a stale poll (the previous data
  kept over one tolerated failure) or one whose Art Mode status is unknown.
  It earns no credit and breaks the segment, so the next live poll earns no
  credit for the gap, but the session keeps running.
"""
from __future__ import annotations

from dataclasses import dataclass

MIN_SESSION_SECONDS = 300
MAX_CREDIT_SECONDS = 90
EXPECT_GRACE_SECONDS = 90


@dataclass
class Poll:
    """One Art Mode coordinator poll result.

    ``fresh`` is False for data kept over a tolerated failure (stale).
    ``unreachable`` is True when the update itself failed: the TV did not
    answer, which ends the Art Mode session.
    """

    at: float
    fresh: bool
    art_on: bool | None
    content_id: str | None
    unreachable: bool = False


@dataclass(frozen=True)
class Observation:
    """What one poll meant for the account."""

    manual_pick: str | None = None
    session_started: bool = False


def _is_live(poll: Poll | None) -> bool:
    """True for a fresh poll that reports Art Mode on."""
    return poll is not None and poll.fresh and poll.art_on is True


class SeenTimeAccount:
    """Seen time of the timed picture plus the current Art Mode session."""

    def __init__(self, content_id: str | None = None, seen_seconds: float = 0.0) -> None:
        self.content_id: str | None = content_id
        self.seen_seconds: float = float(seen_seconds)
        self.session_start: float | None = None
        self._prev: Poll | None = None
        # Pending display: polls showing ``_expect_previous`` are ignored until
        # one shows ``content_id`` or EXPECT_GRACE_SECONDS pass.
        self._expect_previous: str | None = None
        self._expect_at: float | None = None

    def expect(self, content_id: str, at: float) -> None:
        """The frame just displayed ``content_id``; time it from 0 s."""
        previous = self.content_id
        self.content_id = content_id
        self.seen_seconds = 0.0
        if previous is not None and previous != content_id:
            self._expect_previous = previous
            self._expect_at = at
        else:
            self._clear_expectation()

    def reset(self, content_id: str | None) -> None:
        """Time ``content_id`` from 0 s, with no pending expectation."""
        self.content_id = content_id
        self.seen_seconds = 0.0
        self._clear_expectation()

    def start_session(self, at: float) -> None:
        """Start an Art Mode session now (Rotation was switched on)."""
        self.session_start = at

    def due(self, now: float, interval_seconds: float, enabled: bool) -> bool:
        """True when the timed picture has used its turn and may advance."""
        return (
            enabled
            and self.seen_seconds >= interval_seconds
            and self.session_start is not None
            and now - self.session_start >= MIN_SESSION_SECONDS
        )

    def due_at(self, interval_seconds: float) -> float | None:
        """When the timed picture has used its turn if the polls keep coming.

        None while no time is counted: the last poll was not live, or the TV
        has not confirmed the timed picture. The value stays the same while
        polls follow each other, because the seen time grows with them.
        """
        prev = self._prev
        if (
            prev is None
            or not _is_live(prev)
            or self.content_id is None
            or prev.content_id != self.content_id
            or self.session_start is None
        ):
            return None
        return max(
            prev.at + interval_seconds - self.seen_seconds,
            self.session_start + MIN_SESSION_SECONDS,
        )

    def observe(self, poll: Poll) -> Observation:
        """Account for one poll and report a manual pick or session start."""
        prev = self._prev
        self._prev = poll

        if not _is_live(poll):
            # No credit, and the segment breaks (``_prev`` is not live).
            if poll.unreachable or (poll.fresh and poll.art_on is False):
                # The TV did not answer, or Art Mode is off: the session ends.
                self.session_start = None
            # Otherwise stale or unknown: neutral, the session keeps running.
            return Observation()

        session_started = self.session_start is None
        if session_started:
            self.session_start = poll.at

        shown = poll.content_id
        if shown is None:
            return Observation(session_started=session_started)

        if self._expect_at is not None:
            if shown == self.content_id:
                self._clear_expectation()
            elif (
                shown == self._expect_previous
                and poll.at - self._expect_at < EXPECT_GRACE_SECONDS
            ):
                # The TV still reports the picture we just replaced.
                return Observation(session_started=session_started)
            else:
                self._clear_expectation()

        if shown != self.content_id:
            self.content_id = shown
            self.seen_seconds = 0.0
            return Observation(manual_pick=shown, session_started=session_started)

        if _is_live(prev) and prev is not None and prev.content_id == shown:
            elapsed = poll.at - prev.at
            if elapsed > 0:
                self.seen_seconds += min(elapsed, MAX_CREDIT_SECONDS)
        return Observation(session_started=session_started)

    def _clear_expectation(self) -> None:
        self._expect_previous = None
        self._expect_at = None
