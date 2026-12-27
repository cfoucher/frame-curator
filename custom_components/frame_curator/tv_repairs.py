"""Report TV faults as Repairs, one per TV and cause, and hold their end.

``FrameHealth`` decides when a TV has a fault. This module raises its Repair and
keeps it until the last failure is 24 hours old and the TV has done the same
operation correctly since then. The open faults are stored: the hold also covers
a restart, after which the Repair is raised again. An unload leaves the Repair.

A stored fault (``{"last_failure", "succeeded", "failing"}``) means that the
Repair exists. ``succeeded``: the operation has worked since the last failure,
which is needed to delete it. ``failing``: the mark for the phone is on it.

- ``failing`` True: ``FrameHealth`` called the cause a fault (its streak rule)
  and the operation has not worked since.
- ``failing`` False: not marked. The operation has worked since, or one new
  failure is not yet a fault again. The alert sender keeps what it knows of the
  problem but sends nothing and shows none; it does not count as ended until the
  Repair is deleted. The hold can last longer than the sender's 24 hours for an
  inactive problem, so the sender does not forget a TV Repair that is still in
  the registry.

A restart or a reload keeps the mark of a fault that is still failing. There is
one exception: when the last failure is older than the hold and no message covered
this cause, the Repair is raised without the mark until a new failure. So a stored
fault alone sends nothing. "Solved" does not need the mark: the sender does not
forget the Repair. A fault that a message covered keeps it for the Problem sensor
and the 7-day reminder.

So a fault that clears before it has lasted an hour sends nothing, one that
comes and goes is one message, and "Solved" follows the end of the hold only
when a message was sent. A fault without a message that returns inside the
hold, an hour or more after its first failure, sends it at once.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from copy import deepcopy
from datetime import datetime, timedelta
from functools import partial

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import CALLBACK_TYPE, HassJob, HomeAssistant, callback
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.event import async_call_later
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .alerts import ALERT_DATA_KEY, ALERT_VERSION
from .const import DOMAIN
from .health import CAUSES, FrameHealth

_LOGGER = logging.getLogger(__name__)

HOLD = timedelta(hours=24)
AFTER_MINUTES = 60
STORE_KEY = f"{DOMAIN}.tv_faults"  # also the hass.data key
STORE_VERSION = 1
SAVE_DELAY_SECONDS = 10
TV_GROUP_PREFIX = "tv:"  # one group of phone messages per TV


def issue_id(cause: str, entry_id: str) -> str:
    return f"tv_{cause}_{entry_id}"


def entry_id_of(tv_issue_id: str) -> str | None:
    """The TV entry a Repair of this module belongs to, else None."""
    for cause in CAUSES:
        if tv_issue_id.startswith(prefix := issue_id(cause, "")):
            return tv_issue_id.removeprefix(prefix)
    return None


def _usable(record: object) -> bool:
    if not isinstance(record, dict) or not all(isinstance(record.get(key), bool) for key in ("succeeded", "failing")):
        return False
    last = record.get("last_failure")
    parsed = dt_util.parse_datetime(last) if isinstance(last, str) else None
    return parsed is not None and parsed.tzinfo is not None


class _Faults:
    """The open faults of every TV: ``{entry_id: {cause: record}}``."""

    def __init__(self, hass: HomeAssistant) -> None:
        self._store: Store[dict] = Store(hass, STORE_VERSION, STORE_KEY, atomic_writes=True)
        self._lock = asyncio.Lock()
        self._entries: dict[str, dict[str, dict]] | None = None

    async def async_load(self) -> dict[str, dict[str, dict]]:
        async with self._lock:
            if self._entries is None:
                try:
                    data = await self._store.async_load()
                except Exception:  # noqa: BLE001 - a TV must still set up
                    _LOGGER.warning("The stored TV faults cannot be read", exc_info=True)
                    data = None
                self._entries = {
                    entry_id: {cause: r for cause, r in records.items() if cause in CAUSES and _usable(r)}
                    for entry_id, records in (data.items() if isinstance(data, dict) else ())
                    if isinstance(records, dict)
                }
        return self._entries

    @callback
    def save(self) -> None:
        self._store.async_delay_save(lambda: deepcopy(self._entries), SAVE_DELAY_SECONDS)

    async def async_remove(self, entry_id: str) -> None:
        entries = await self.async_load()
        if entries.pop(entry_id, None) is not None:
            await self._store.async_save(deepcopy(entries))


@callback
def _faults(hass: HomeAssistant) -> _Faults:
    """One for this Home Assistant, so that a reload sees what is not yet written."""
    if STORE_KEY not in hass.data:
        hass.data[STORE_KEY] = _Faults(hass)
    return hass.data[STORE_KEY]


class TvFaultRepairs:
    """The fault Repairs of one loaded TV entry. Use it on the loop only."""

    def __init__(
        self,
        hass: HomeAssistant,
        entry: ConfigEntry,
        faults: _Faults,
        records: dict[str, dict],
        *,
        told: Callable[[str], bool],
        now: Callable[[], datetime] = dt_util.utcnow,
    ) -> None:
        self.hass = hass
        self.entry = entry
        self._faults = faults
        self._records = records  # the open faults of this TV, by cause
        self._told = told
        self._now = now
        self._health: FrameHealth | None = None
        self._timers: dict[str, CALLBACK_TYPE] = {}

    @callback
    def start(self, health: FrameHealth) -> None:
        """Raise the open faults again and follow this client's outcomes."""
        registry = ir.async_get(self.hass)
        for cause in CAUSES:
            if cause not in self._records and registry.async_get_issue(DOMAIN, issue_id(cause, self.entry.entry_id)):
                # A Repair whose stored fault is lost: hold it from now, unmarked.
                self._note_failure(cause, failing=False)
        for cause in list(self._records):
            self._evaluate(cause)  # first: a fault that is over is not raised again
            if cause in self._records:
                self._raise(cause, marked=not self._is_old_and_untold(cause))
        self._health = health
        health.on_outcome = self._outcome

    @callback
    def stop(self) -> None:
        """Stop following the client. The Repairs stay."""
        if self._health is not None:
            self._health.on_outcome = None
            self._health = None
        for cause in list(self._timers):
            self._cancel(cause)

    @callback
    def _outcome(self, cause: str, ok: bool, failing: bool) -> None:
        record = self._records.get(cause)
        if not ok:
            if record is None and not failing:
                return
            self._note_failure(cause, failing=failing)
            self._raise(cause)  # marked only when the cause is a fault (again)
            self._evaluate(cause)
            return
        if record is None:
            return
        first = not record["succeeded"]
        if first:
            record["succeeded"], record["failing"] = True, False
            self._faults.save()
        self._evaluate(cause)
        if first and cause in self._records:
            self._raise(cause)  # held: this takes the mark off

    def _note_failure(self, cause: str, *, failing: bool) -> None:
        # A fault stays one until a success, also when a reload restarts the streak.
        failing = failing or self._records.get(cause, {}).get("failing", False)
        self._records[cause] = {"last_failure": self._now().isoformat(), "succeeded": False, "failing": failing}
        self._faults.save()

    def _is_old_and_untold(self, cause: str) -> bool:
        """Whether the hold of the last failure is over and no message covered this cause."""
        last = dt_util.parse_datetime(self._records[cause]["last_failure"])
        return last + HOLD <= self._now() and not self._told(issue_id(cause, self.entry.entry_id))

    @callback
    def _evaluate(self, cause: str) -> None:
        """Delete the Repair when its hold is over and the operation has worked since."""
        self._cancel(cause)
        if (record := self._records.get(cause)) is None:
            return
        now = self._now()
        last = dt_util.parse_datetime(record["last_failure"])
        if last > now:  # the clock was set back: the hold must not last longer for it
            record["last_failure"], last = now.isoformat(), now
            self._faults.save()
        if (left := last + HOLD - now) > timedelta():
            job = HassJob(partial(self._hold_over, cause), cancel_on_shutdown=True)
            self._timers[cause] = async_call_later(self.hass, left, job)
        elif record["succeeded"]:
            del self._records[cause]
            self._faults.save()
            ir.async_delete_issue(self.hass, DOMAIN, issue_id(cause, self.entry.entry_id))

    @callback
    def _hold_over(self, cause: str, _now: datetime) -> None:
        self._timers.pop(cause, None)
        self._evaluate(cause)

    def _cancel(self, cause: str) -> None:
        if cancel := self._timers.pop(cause, None):
            cancel()

    def _raise(self, cause: str, *, marked: bool = True) -> None:
        """Create or update the Repair of a stored fault; see the module text for the mark."""
        entry_id = self.entry.entry_id
        mark = None
        if marked and self._records[cause]["failing"]:
            # One group per TV: a second TV gets its own message.
            group = f"{TV_GROUP_PREFIX}{entry_id.lower()}"
            mark = {ALERT_DATA_KEY: ALERT_VERSION, "after_minutes": AFTER_MINUTES, "group": group}
        ir.async_create_issue(
            self.hass,
            DOMAIN,
            issue_id(cause, entry_id),
            config_entry_id=entry_id,
            is_fixable=False,
            is_persistent=False,
            severity=ir.IssueSeverity.WARNING,
            translation_key=f"tv_{cause}",
            translation_placeholders={"name": self.entry.title},
            data=mark,
        )


async def async_start_tv_repairs(
    hass: HomeAssistant,
    entry: ConfigEntry,
    health: FrameHealth,
    *,
    told: Callable[[str], bool],
    now: Callable[[], datetime] = dt_util.utcnow,
) -> TvFaultRepairs:
    """Start the fault Repairs of one TV entry. The caller stops them at unload.

    ``told`` answers whether a message covered the Repair with this issue ID.
    """
    faults = _faults(hass)
    entries = await faults.async_load()
    repairs = TvFaultRepairs(hass, entry, faults, entries.setdefault(entry.entry_id, {}), told=told, now=now)
    repairs.start(health)
    return repairs


async def async_remove_tv_repairs(hass: HomeAssistant, entry_id: str) -> None:
    """Delete the Repairs and stored faults of a removed TV entry."""
    for cause in CAUSES:
        ir.async_delete_issue(hass, DOMAIN, issue_id(cause, entry_id))
    await _faults(hass).async_remove(entry_id)
