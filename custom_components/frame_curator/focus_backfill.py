"""Smart-crop back-fill: a subject box for library images tagged before 2.0.4.

Runs on the library primary only (clients receive ``focus`` through the
share API). It works through ``local_art`` rows that are not 16:9 (those
never need a box) and have no ``focus`` yet, one request at a time with a
pause in between. Images in a frame's TV or HA window go first, so they get
their box before they are uploaded again; the rest go oldest first.

* A provider error (rate limit, outage, key) backs off exponentially.
* A provider answer without a usable box (none, malformed or invalid JSON)
  is tried three times (counted in memory); then a "no box" marker is stored
  (``crop.no_box_marker``). A file that cannot be read (a dropped media mount,
  a file mid-sync) is never marked: it moves to the back of the queue so the
  other images go ahead; the job backs off only when every remaining
  candidate has failed to read, and a later good read clears it. Placement treats the marker like no focus, and
  the back-fill never sends that image again, unless the model setting
  changes (the marker records its model).
* Any other failure (a locked database, ...) is logged, backs off and the
  job carries on; only cancellation (unload) stops it.

There is no other state: the queue is "rows without focus", so a restart
simply resumes.
"""

from __future__ import annotations

import asyncio
import logging
import sqlite3
from collections.abc import Awaitable, Callable
from contextlib import closing
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.util import dt as dt_util

from . import library_db
from .ai import FOCUS_MAX_EDGE
from .crop import RATIO_TOLERANCE, TARGET_RATIO, no_box_marker, parse_focus
from .file_access import same_file_version
from .primary_metadata import async_commit_row, metadata_connection, read_media_row
from .primary_writer import enrolled_writes_required

_LOGGER = logging.getLogger(__name__)

SIGNAL_FOCUS_STATUS = "frame_curator_focus_status"
REQUEST_INTERVAL = 2.0
BACKOFF_START = 30.0
BACKOFF_MAX = 3600.0
IDLE_SECONDS = 3600.0
# Tries for an image the AI gives no usable box for, before the marker.
MAX_ATTEMPTS = 3


@dataclass(frozen=True)
class FocusStatus:
    """Progress for the diagnostic sensor."""

    state: str = "idle"  # idle | running | done | backoff | disabled
    pending: int = 0  # still to ask the AI
    done: int = 0  # with a box (AI or manual)
    skipped: int = 0  # the AI found no usable box (marker)
    last_error: str | None = None


def needs_focus(width: Any, height: Any) -> bool:
    """True for a known size that is not 16:9 (within 1%)."""
    if not isinstance(width, int) or not isinstance(height, int) or width <= 0 or height <= 0:
        return False
    return abs((width / height) / TARGET_RATIO - 1) > RATIO_TOLERANCE


def _scan(
    db_path: str,
    model: str | None,
    priority: list[str],
    failing: frozenset[str] = frozenset(),
    enrolled: bool = False,
) -> tuple[tuple[str, str] | None, int, int, int]:
    """Blocking: (next (name, file_path) or None, pending, done, skipped).

    A marker from another model counts as pending again.
    """
    with (metadata_connection(db_path) if enrolled else closing(sqlite3.connect(db_path))) as conn:
        rows = conn.execute(
            "SELECT name, file_path, width, height, focus FROM local_art "
            "WHERE name IS NOT NULL ORDER BY processed_at, rowid"
        ).fetchall()
    pending = done = skipped = 0
    queue: list[tuple[str, str]] = []
    for name, file_path, width, height, raw in rows:
        if not needs_focus(width, height):
            continue
        focus = parse_focus(raw) if raw else None
        if focus is not None and focus.get("none"):
            if focus.get("model") == model:
                skipped += 1
                continue
        elif raw:
            done += 1
            continue
        pending += 1
        queue.append((name, file_path))
    rank = {name: index for index, name in enumerate(priority)}
    # Unreadable names go last: a missing file must not hold up the queue.
    queue.sort(key=lambda item: (item[0] in failing, rank.get(item[0], len(rank))))
    return (queue[0] if queue else None), pending, done, skipped


def _store(db_path: str, name: str, focus: dict) -> bool:
    with closing(sqlite3.connect(db_path)) as conn, conn:
        return library_db.set_ai_focus(conn, name, focus)


def _eligible(row, model):
    raw = row["focus"]
    focus = parse_focus(raw) if raw else None
    return needs_focus(row["width"], row["height"]) and (
        not raw or (focus is not None and focus.get("none") and focus.get("model") != model)
    )


def _store_enrolled(conn, media, focus, model):
    return _eligible(media.row, model) and library_db.set_ai_focus(conn, media.name, focus)


class FocusBackfill:
    """The background job; ``run`` until cancelled (unload cancels it)."""

    idle_seconds = IDLE_SECONDS

    def __init__(
        self,
        hass: HomeAssistant,
        db_path: str,
        analyzer_factory: Callable[[], tuple[Any, str, str | None]],
        *,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        on_status: Callable[[FocusStatus], None] | None = None,
        priority: Callable[[], list[str]] | None = None,
        primary=None,
        settings: Callable[[], tuple] = tuple,
    ) -> None:
        self.hass = hass
        self.db_path = db_path
        self._analyzer_factory = analyzer_factory
        self._sleep = sleep
        self._on_status = on_status
        self._priority = priority
        self._primary = primary
        self._settings = settings
        self.status = FocusStatus()
        # Provider answers without a usable box, per image (marker at 3).
        self._attempts: dict[str, tuple[object, int]] = {}
        # Read failures, per image: logged and backed off, never marked.
        self._read_errors: dict[str, int] = {}
        self._backoff = 0.0

    def _publish(self, **changes: Any) -> None:
        self.status = replace(self.status, **changes)
        if self._on_status is not None:
            self._on_status(self.status)

    async def _read(self, file_path: str, analyzer, media=None) -> bytes:
        from .curator import _ai_payload, _analyzer_limits, _read_library_image

        image = await self.hass.async_add_executor_job(_read_library_image, self.hass, Path(file_path))
        if media is not None and not same_file_version(media.version, image.version):
            raise OSError("The registered image changed before analysis")
        return await self.hass.async_add_executor_job(_ai_payload, image.original, _analyzer_limits(analyzer), FOCUS_MAX_EDGE)

    async def _back_off(self, message: str) -> None:
        self._backoff = min(self._backoff * 2 if self._backoff else BACKOFF_START, BACKOFF_MAX)
        self._publish(state="backoff", last_error=message)
        await self._sleep(self._backoff)

    def _current(self, settings) -> bool:
        if self._settings() != settings:
            return False
        if self._primary is None:
            return not enrolled_writes_required(self.hass)
        try:
            self._primary.writer._require_current()
        except ServiceValidationError:
            return False
        return True

    async def run(self) -> None:
        while True:
            try:
                if await self._pass():
                    return
            except asyncio.CancelledError:
                raise
            except Exception as err:  # noqa: BLE001 - keep the job alive
                _LOGGER.warning("Smart crop back-fill: %r; retrying after a pause", err)
                await self._back_off(f"{type(err).__name__}: {err}")

    async def _pass(self) -> bool:
        """One step. True when the job should stop (no usable provider)."""
        if self._primary is None and enrolled_writes_required(self.hass):
            self._publish(state="disabled", last_error="Focus backfill needs the enrolled Primary runtime")
            return True
        settings = self._settings()
        analyzer, api_key, error = self._analyzer_factory()
        model = getattr(analyzer, "model_name", None)
        priority = list(self._priority()) if self._priority is not None else []
        row, pending, done, skipped = await self.hass.async_add_executor_job(
            _scan, self.db_path, model, priority, frozenset(self._read_errors), self._primary is not None,
        )
        counts = {"pending": pending, "done": done, "skipped": skipped}
        if analyzer is None or not getattr(analyzer, "supports_focus", False):
            self._publish(state="disabled", last_error=error, **counts)
            return True
        if row is None:
            self._publish(state="done", **counts)
            await self._sleep(self.idle_seconds)
            return False
        self._publish(state="running", **counts)
        name, file_path = row
        media = None
        try:
            if self._primary is None:
                data = await self._read(file_path, analyzer)
            else:
                media = await self.hass.async_add_executor_job(read_media_row, self._primary, name)
                if media is None or str(media.path) != file_path:
                    raise OSError("The registered image is unavailable")
                if not _eligible(media.row, model):
                    return False
                data = await self._read(file_path, analyzer, media)
        except Exception as err:  # noqa: BLE001 - a local problem, never a marker
            # A dropped media mount or a file mid-sync is not the AI's answer:
            # never store a marker for it; back off so the next pass waits.
            # Failing names sort last, so this one was chosen only when every
            # remaining candidate has already failed to read: then back off
            # (an unmounted library). Otherwise move on at the request pace.
            all_failing = name in self._read_errors
            self._read_errors[name] = self._read_errors.get(name, 0) + 1
            _LOGGER.debug(
                "Smart crop: cannot read %s (%d times): %s", name, self._read_errors[name], err
            )
            if all_failing:
                await self._back_off(f"cannot read {name}: {err}")
            else:
                self._publish(last_error=f"cannot read {name}: {err}")
                await self._sleep(REQUEST_INTERVAL)
            return False
        self._read_errors.pop(name, None)
        if not self._current(settings):
            self._attempts.pop(name, None)
            return True
        result = await analyzer.analyze_focus(data, api_key=api_key)
        if self._primary is None and enrolled_writes_required(self.hass):
            self._publish(state="disabled", last_error="Focus backfill needs the enrolled Primary runtime")
            return True
        if not self._current(settings):
            self._attempts.pop(name, None)
            return False

        async def store(focus):
            if media is None:
                return await self.hass.async_add_executor_job(_store, self.db_path, name, focus)
            return await async_commit_row(
                self._primary, media, _store_enrolled, focus, model,
                current=lambda: self._current(settings),
            )

        focus = result.get("focus") if isinstance(result, dict) else None
        if focus is None:
            if isinstance(result, dict) and result.get("category"):
                # The provider failed (rate limit, outage, key): back off.
                message = str(result.get("error", "provider error"))
                _LOGGER.info("Smart crop: %s; backing off", message)
                await self._back_off(message)
                return False
            version = (model, settings, media.epoch, media.row, media.file_key) if media is not None else None
            await self._failed_try(name, model, version, store)
            await self._sleep(REQUEST_INTERVAL)
            return False
        self._backoff = 0.0
        self._attempts.pop(name, None)
        if await store(focus):
            self._publish(
                state="running", pending=max(0, pending - 1), done=done + 1, skipped=skipped, last_error=None
            )
        await self._sleep(REQUEST_INTERVAL)
        return False

    async def _failed_try(self, name: str, model: str | None, version, store) -> None:
        """No usable box this time; after ``MAX_ATTEMPTS`` store the marker."""
        previous_version, previous_attempts = self._attempts.get(name, (None, 0))
        attempts = previous_attempts + 1 if version == previous_version else 1
        if attempts < MAX_ATTEMPTS:
            self._attempts[name] = (version, attempts)
            return
        marker = no_box_marker(model or "", dt_util.utcnow().isoformat())
        if await store(marker):
            _LOGGER.info("Smart crop: no usable subject box for %s after %d tries", name, attempts)
        self._attempts.pop(name, None)
