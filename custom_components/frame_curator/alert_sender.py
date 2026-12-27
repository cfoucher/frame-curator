"""Send problem messages to phones: the Home Assistant side of ``alerts``.

The sender reads the Repairs registry, gives ``AlertEngine`` what it sees and
calls the chosen ``notify`` actions with the messages that are due. It looks
again at every registry change and every 5 minutes, and keeps the engine's
state in a Store so that a restart sends nothing twice.

New photos are not problems: they are one count in the same Store, which the
last step of a scan sends when it is due.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Iterable, Sequence
from copy import deepcopy
from dataclasses import dataclass, field, replace
from datetime import datetime, time, timedelta
from functools import partial
from typing import TYPE_CHECKING

from homeassistant.config_entries import SOURCE_IGNORE, ConfigEntry, ConfigEntryState
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers import translation
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.helpers.start import async_at_started
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from . import photo_tags, roles
from .alerts import (
    ALERT_DOMAINS_KEY,
    ENDED_FORGET,
    FIXED_BODY,
    QUIET_END,
    QUIET_START,
    STARTUP_GRACE,
    AlertEngine,
    Outgoing,
    Owner,
    Seen,
    first_paragraph,
    is_quiet,
    load_state,
    parse_mark,
)
from .const import (
    CONF_NOTIFY_ACTIONS,
    CONF_NOTIFY_PHOTO_TAGS,
    CONF_NOTIFY_PHOTOS,
    CONF_NOTIFY_QUIET_END,
    CONF_NOTIFY_QUIET_HOURS,
    CONF_NOTIFY_QUIET_START,
    CONF_NOTIFY_TV_FAULTS,
    CONF_ROLE,
    CONF_SYNC_INTERVAL,
    DEFAULT_SYNC_INTERVAL_MIN,
    DOMAIN,
    KIND_FRAME,
    ROLE_CLIENT,
)
from .not_started import ISSUE_NOT_STARTED, NOT_STARTED_AFTER, TV_SETUP_GROUP_PREFIX, NotStarted  # noqa: F401
from .source_health import ANSWERED
from .tv_repairs import TV_GROUP_PREFIX
from .tv_repairs import entry_id_of as tv_entry_id

if TYPE_CHECKING:
    from .sync import SyncStatus

_LOGGER = logging.getLogger(__name__)

ALERT_SENDER_KEY = "alert_sender"  # hass.data[DOMAIN][ALERT_SENDER_KEY]
SIGNAL_ALERTS_UPDATED = f"{DOMAIN}_alerts_updated"
STORE_KEY = f"{DOMAIN}.alerts"
STORE_VERSION = 1
SAVE_DELAY_SECONDS = 10
SCAN_INTERVAL = timedelta(minutes=5)
NOTIFY_TIMEOUT_SECONDS = 30
# How long to wait after a try that failed. Nobody got the message: the last one
# repeats. Others got it: this phone gets the first three tries only.
RETRY_GAPS = (timedelta(minutes=5), timedelta(minutes=30), timedelta(hours=2), timedelta(hours=24))
PARTIAL_RETRIES = len(RETRY_GAPS) - 1
RETRY_EARLY = timedelta(seconds=30)  # the 5-minute timer can fire a moment early
ISSUE_NOTIFY_ACTION_MISSING = "notify_action_missing"
CLIENT_GROUPS = frozenset({"key_refused", "update_needed", "tv", "setup"})
UNREACHABLE_GROUP = "source_unreachable"
UNREACHABLE_KEY = f"{DOMAIN}|{UNREACHABLE_GROUP}"
UNREACHABLE_AFTER_MINUTES = 24 * 60
UNREACHABLE_TITLE = "No connection to the main home"
UNREACHABLE_BODY = "This home could not reach the main home for at least 24 hours. Photos may be out of date."
REAUTH_GROUP_PREFIX = "reauth_"
_TV_EPISODES = "tv_episodes"  # precise state that older Store readers can ignore
REAUTH_TITLE = "The TV needs to be approved again"
REAUTH_BODY = (
    "Frame Curator can no longer control {name}. Open Settings > System > Repairs, "
    "select the Frame Curator entry and follow the steps. You may need to confirm on the TV with its remote."
)
TEST_TITLE = "Frame Curator test message"
TEST_BODY = (
    "This phone will get a message when Frame Curator needs your attention. You do not need to do anything."
)
PHOTOS_TITLE = "Frame Curator"
PHOTOS_BODY = "New photos: {count} in {library}"
PHOTOS_SETTLE = timedelta(minutes=10)  # no new batch for this long
PHOTOS_CLIENT_MARGIN = timedelta(minutes=5)  # a client home: its sync interval and this
PHOTOS_MAX_WAIT = timedelta(hours=2)  # batches that never pause
PHOTOS_FORGET = timedelta(hours=24)  # after the first batch
# (issue_id, translation_key) -> group. Watched in the main home only.
OWN_REPAIRS: dict[tuple[str, str], str] = {
    ("import_hold", "import_hold"): "import_hold",
    ("overlapping_folders", "overlapping_folders"): "overlapping_folders",
    ("bulk_delete_blocked", "bulk_delete_blocked"): "bulk_delete_blocked",
    ("export_shrank", "export_shrank"): "export_shrank",
    ("export_unreadable", "export_unreadable"): "export_unreadable",
    ("library_unreadable", "library_unreadable"): "storage",
    ("cache_not_writable", "cache_not_writable"): "storage",
    ("export_failed", "export_failed"): "storage",
}

_AFTER_MINUTES = 60  # for the Repairs that carry no mark
_HA_DOMAIN = "homeassistant"
_REAUTH_PREFIX = f"config_entry_reauth_{DOMAIN}_"
_REAUTH_KEY_PREFIX = f"{_HA_DOMAIN}|{_REAUTH_PREFIX}"
_TV_GROUPS = {
    _REAUTH_KEY_PREFIX: (REAUTH_GROUP_PREFIX, "tv"),
    f"{DOMAIN}|{ISSUE_NOT_STARTED}_": (TV_SETUP_GROUP_PREFIX, "setup"),
}
_REPAIRS_URL = "/config/repairs"
_TEST_TAG = "frame_curator_test"


def _client_group(group: str) -> bool:
    """Whether a client home accepts the group without a per-entry key check."""
    return group in CLIENT_GROUPS or group.startswith(TV_GROUP_PREFIX)


def _wanted_group(group: str, client: bool) -> bool:
    """Whether this home hears of the group without a per-TV key check."""
    if group == UNREACHABLE_GROUP:
        return client
    return not client or _client_group(group)


def _legacy_group(key: str, group: str | None) -> str | None:
    """Return the old name only for a per-TV group with the matching Repair key."""
    for repair_prefix, (group_prefix, old) in _TV_GROUPS.items():
        if key.startswith(repair_prefix) and (entry_id := key.removeprefix(repair_prefix)):
            if group == f"{group_prefix}{entry_id.lower()}":
                return old
    return None


def _tv_aliases(state: dict) -> dict[str, str]:
    """Find real per-TV groups, including those with only a pending Solved."""
    aliases = {
        record["group"]: old for key, record in state["problems"].items()
        if (old := _legacy_group(key, record["group"])) is not None
    }
    aliases.update({
        group: old for group, record in state["groups"].items() for key in record["ended_keys"]
        if (old := _legacy_group(key, group)) is not None
    })
    return aliases


class _Placeholders(dict):
    """Leave a placeholder without a value as it is."""

    def __missing__(self, key: str) -> str:
        return "{" + key + "}"


def _fill(text: str, placeholders: dict[str, str] | None) -> str:
    try:
        return text.format_map(_Placeholders(placeholders or {}))
    except (AttributeError, IndexError, KeyError, TypeError, ValueError):
        return text  # braces that are not placeholders


def _marked_texts(
    issue: ir.IssueEntry, texts: dict[str, str], fallback: tuple[str, str] | None = None,
) -> tuple[str, str]:
    """Title and first paragraph of a Repair, from its integration's texts."""
    prefix = f"component.{issue.domain}.issues.{issue.translation_key}."
    title = texts.get(f"{prefix}title")
    fallback_title, fallback_body = fallback or (issue.issue_id, FIXED_BODY)
    if title is None:
        return fallback_title, fallback_body
    body = first_paragraph(texts.get(f"{prefix}description", ""))
    placeholders = issue.translation_placeholders
    return _fill(title, placeholders), _fill(body, placeholders) or fallback_body


def _connection_texts(texts: dict[str, str], key: str, title: str, body: str) -> tuple[str, str]:
    prefix = f"component.{DOMAIN}.issues.{key}."
    return texts.get(f"{prefix}title") or title, first_paragraph(texts.get(f"{prefix}description", "")) or body


def _notify_data(title: str, body: str, tag: str, *, link: bool = True) -> dict:
    data = {"tag": tag}
    if link:
        data.update(url=_REPAIRS_URL, clickAction=_REPAIRS_URL)
    return {"title": title, "message": body, "data": data}


def _chosen_actions(library: ConfigEntry | None) -> list:
    """The notify actions chosen on the library entry, as stored."""
    stored = library.options.get(CONF_NOTIFY_ACTIONS) if library else None
    if stored is None:
        return []
    chosen: list = []
    for value in stored if isinstance(stored, list) else [stored]:
        if value not in chosen:
            chosen.append(value)
    return chosen


def _wants_photos(library: ConfigEntry | None) -> bool:
    """Whether new photos are counted for the phones."""
    if library is None or library.disabled_by:
        return False
    return library.options.get(CONF_NOTIFY_PHOTOS) is True and bool(_chosen_actions(library))


def quiet_hours(library: ConfigEntry | None) -> tuple[bool, time, time]:
    """The quiet hours saved for this home, with defaults for unusable values."""
    options = library.options if library is not None else {}
    return (
        options.get(CONF_NOTIFY_QUIET_HOURS) is not False,
        dt_util.parse_time(options.get(CONF_NOTIFY_QUIET_START)) or QUIET_START,
        dt_util.parse_time(options.get(CONF_NOTIFY_QUIET_END)) or QUIET_END,
    )


def _load_photos(data: object) -> dict | None:
    """The pending count of new photos in stored ``data``, or None."""
    if not isinstance(data, dict):
        return None
    count = data.get("count")
    if not isinstance(count, int) or isinstance(count, bool) or count < 1:
        return None
    try:
        times = [datetime.fromisoformat(data[name]) for name in ("first_at", "last_at")]
    except (KeyError, TypeError, ValueError):
        return None
    if any(stamp.tzinfo is None for stamp in times):
        return None
    photos = {"count": count, "first_at": data["first_at"], "last_at": data["last_at"]}
    if counts := photo_tags.load_counts(data.get("by_tag"), count):
        photos["by_tag"] = counts
    return photos


def _photos_pause(library: ConfigEntry) -> timedelta:
    """How long no batch must arrive. A client home gets one at each sync only."""
    if library.data.get(CONF_ROLE) != ROLE_CLIENT:
        return PHOTOS_SETTLE
    try:
        interval = timedelta(minutes=float(library.options.get(CONF_SYNC_INTERVAL, DEFAULT_SYNC_INTERVAL_MIN)))
    except (OverflowError, TypeError, ValueError):
        interval = timedelta(minutes=DEFAULT_SYNC_INTERVAL_MIN)
    return max(PHOTOS_SETTLE, interval + PHOTOS_CLIENT_MARGIN)


def _entry_state(entry: ConfigEntry | None) -> Owner:
    if entry is None or entry.disabled_by or entry.source == SOURCE_IGNORE:
        return "gone"
    return "loaded" if entry.state is ConfigEntryState.LOADED else "not_loaded"


class NoAnswer(TimeoutError):
    """The action did not finish in time: the message may still arrive."""


def _waited(now: datetime, tried_at: datetime, tries: int) -> bool:
    """Whether the gap after try number ``tries`` + 1 is over.

    A clock that was set back ends the wait too: it must not last for days.
    """
    gap = RETRY_GAPS[min(tries, len(RETRY_GAPS) - 1)]
    return not timedelta() <= now - tried_at < gap - RETRY_EARLY


@dataclass
class _Unsent:
    """A message of a group that no phone got."""

    kind: str
    keys: set[str] = field(default_factory=set)  # every problem it was tried with
    tries: int = 0  # waits used up
    tried_at: datetime | None = None


@dataclass(frozen=True)
class _Retry:
    """A delivery another phone missed, with the Repair keys at send time."""

    message: Outgoing
    keys: frozenset[str]
    tries: int
    tried_at: datetime


def _unpack(data: object) -> tuple[dict, set[str], dict[str, str]] | None:
    """Engine state, companion domains and owners from the Store, or None."""
    state = load_state(data)
    if state is None:
        return None
    domains, owners = data.get("domains", []), data.get("owners", {})
    if not isinstance(domains, list) or not all(isinstance(d, str) for d in domains):
        return None
    if not isinstance(owners, dict) or not all(isinstance(o, str) for o in owners.values()):
        return None
    if not all("|" in key for key in state["problems"]):  # "domain|issue_id"
        return None
    if (episodes := load_state(data.get(_TV_EPISODES))) is not None:
        # The version-1 view holds the same problem keys, grouped as before.
        # Restore the precise groups and remove any synthetic legacy groups.
        for old in _tv_aliases(episodes).values():
            state["groups"].pop(old, None)
        state["groups"].update(episodes["groups"])
        state["problems"].update({k: r for k, r in episodes["problems"].items() if k in state["problems"]})
    return state, set(domains), dict(owners)


def _store_state(state: dict) -> dict:
    """Write the version-1 view plus the exact state for groups split by TV.

    An older reader sees one episode per kind and does not restart a delivered
    problem just because its group name changed. Its next write drops the overlay.
    """
    groups = state["groups"]
    aliases = {name: old for name, old in _tv_aliases(state).items() if name in groups}
    if not aliases:
        return state
    problems = state["problems"]
    exact_problems = {k: r for k, r in problems.items() if r["group"] in aliases and _legacy_group(k, r["group"]) is not None}
    old_problems = {**problems, **{k: {**r, "group": aliases[r["group"]]} for k, r in exact_problems.items()}}
    alive = {r["group"] for r in old_problems.values()}
    old_groups = {name: r for name, r in groups.items() if name not in aliases or name in alive}
    exact_groups = {name: groups[name] for name in aliases}

    def latest(values: Iterable[str | None]) -> str | None:
        return max((v for v in values if v is not None), key=datetime.fromisoformat, default=None)

    for old in set(aliases.values()):
        sources = [groups[name] for name, alias in aliases.items() if alias == old]
        if old in groups:
            exact_groups[old] = groups[old]
            sources.insert(0, groups[old])
        sent_at = latest(r["sent_at"] for r in sources)
        last_sent = next(r for r in sources if r["sent_at"] == sent_at)
        old_groups[old] = {
            **last_sent,  # keep the reminder stamp with the delivery it belongs to
            "pending": [],  # the old engine computes this again from the registry
            "ended_at": None if old in alive else latest(r["ended_at"] for r in sources),
            "ended_keys": {key: stamp for r in sources for key, stamp in r["ended_keys"].items()},
        }
    return {
        "problems": old_problems,
        "groups": old_groups,
        _TV_EPISODES: {"problems": exact_problems, "groups": exact_groups},
    }


class AlertSender:
    """Watch the Repairs and send the messages that are due."""

    def __init__(self, hass: HomeAssistant, *, now: Callable[[], datetime] = dt_util.utcnow) -> None:
        self.hass = hass
        self.started_at: datetime | None = None  # when Home Assistant had started
        self._now = now
        self._store: Store[dict] = Store(hass, STORE_VERSION, STORE_KEY)
        self._saved: dict | None = None  # what was last loaded or handed to the Store
        self._engine = AlertEngine()
        self._not_started = NotStarted(hass)
        self._reach: str | None = None
        self._domains: set[str] = set()  # companions, remembered across restarts
        self._owners: dict[str, str] = {}  # problem key -> companion entry id
        # (group, action) -> a message others got, but this phone did not.
        self._retry: dict[tuple[str, str], _Retry] = {}
        self._unsent: dict[str, _Unsent] = {}  # group -> nobody got its message
        self._chosen: list = []
        self._available: list = []
        self._logged: set[tuple[str, Outgoing]] = set()
        # New photos not yet told: count, first_at, last_at and optional by_tag. Saved.
        self._photos: dict | None = None
        self._photos_tries = 0  # sends that no phone took
        self._photos_tried_at: datetime | None = None
        self._photos_logged: set[str] = set()  # phones whose failure was logged
        self._photos_sending: dict | None = None  # the count that is on its way
        self._photos_next: str | None = None  # first batch that arrived during that send
        self._lock = asyncio.Lock()
        self._task: asyncio.Task | None = None
        self._scan_wanted = False
        self._stopped = False
        self._unsubs: list[CALLBACK_TYPE] = []

    async def async_start(self) -> None:
        """Load the saved state and start watching. Sends nothing itself."""
        await self._async_load()
        self._unsubs = [
            self.hass.bus.async_listen(ir.EVENT_REPAIRS_ISSUE_REGISTRY_UPDATED, self._schedule_scan),
            async_track_time_interval(
                self.hass, self._schedule_scan, SCAN_INTERVAL, cancel_on_shutdown=True
            ),
            async_at_started(self.hass, self._on_started),
        ]
        # The saved problems count as open only after a first look.
        self._schedule_scan()

    @callback
    def async_stop(self) -> None:
        """Stop watching and drop a running scan."""
        self._stopped = True
        while self._unsubs:
            self._unsubs.pop()()
        if self._task:
            self._task.cancel()

    def has_told(self, issue_id: str) -> bool:
        """Whether a message covered the problem of this Frame Curator Repair.

        Also when it joined an earlier message of its group, which sent nothing new.
        """
        record = self._engine.state["problems"].get(f"{DOMAIN}|{issue_id}")
        return record is not None and record["told"]

    def problems(self) -> list[dict]:
        """The open problems, oldest first."""
        return [r for r in self._engine.active_problems() if r["group"] != UNREACHABLE_GROUP]

    async def async_scan(self) -> None:
        """Look at the Repairs once and send what is due. Errors are logged."""
        async with self._lock:
            try:
                await self._async_evaluate()
            except Exception:  # noqa: BLE001 - the next scan must still run
                _LOGGER.exception("Could not check the problems for phone messages")
            finally:
                self._save()
                async_dispatcher_send(self.hass, SIGNAL_ALERTS_UPDATED)

    async def async_send_test(self, actions: list[str]) -> list[str]:
        """Send the test message. Return the actions that failed."""
        data = _notify_data(TEST_TITLE, TEST_BODY, _TEST_TAG)
        failed = []
        for action in actions:
            if not self._exists(action):
                failed.append(action)
                continue
            try:
                await self._send(action, data)
            except Exception as err:  # noqa: BLE001 - reported to the caller
                _LOGGER.warning("Could not send a test message with %s (%s)", action, type(err).__name__)
                failed.append(action)
        return failed

    @callback
    def async_note_photos(self, count: int, tags: Sequence[str | None] = ()) -> None:
        """Add a committed batch of new photos to the pending count."""
        if self._stopped or count < 1:
            return
        library = roles.library_entry(self.hass)
        if not _wants_photos(library):
            self._drop_photos()
        else:
            now = self._now()
            stamp = now.isoformat()
            # An old count goes first; it must not take this batch with it. A
            # clock that is behind after a start makes no count look old.
            if self._photos and now - datetime.fromisoformat(self._photos["first_at"]) >= PHOTOS_FORGET:
                self._drop_photos()
            if self._photos is None:
                self._photos = {"count": count, "first_at": stamp, "last_at": stamp}
            else:
                self._photos["count"] += count
                self._photos["last_at"] = stamp
                if self._photos is self._photos_sending and self._photos_next is None:
                    self._photos_next = stamp
            chosen = photo_tags.clean_selection(library.options.get(CONF_NOTIFY_PHOTO_TAGS))
            if by_tag := photo_tags.load_counts(photo_tags.count_tags(tags, chosen), count):
                self._photos["by_tag"] = photo_tags.merge(self._photos.get("by_tag", {}), by_tag)
        self._schedule_scan()

    @callback
    def async_options_changed(self) -> None:
        """Drop the count at once when the switch or the last phone is taken away."""
        if self._photos and not _wants_photos(roles.library_entry(self.hass)):
            self._drop_photos()
            self._schedule_scan()

    @callback
    def async_note_sync(self, status: SyncStatus | None) -> None:
        """Take in one client library sync. None means the library unloaded."""
        if status is None or status.error_code == "internal":
            reach = None
        elif status.unreachable:
            reach = "down"
        elif status.error_code in ANSWERED:
            reach = "up"
        else:
            reach = "reply"
        if reach != self._reach:
            self._reach = reach
            self._schedule_scan()

    # --- triggers -----------------------------------------------------------

    @callback
    def _schedule_scan(self, _trigger: object = None) -> None:
        """Ask for a scan. Requests during a scan lead to one more, not a queue."""
        # Home Assistant cancels the running task when it stops; start no other.
        if self._stopped or self.hass.is_stopping:
            return
        self._scan_wanted = True
        if self._task is None or self._task.done():
            self._task = self.hass.async_create_background_task(
                self._async_run_scans(), f"{DOMAIN} problem messages", eager_start=False
            )

    async def _async_run_scans(self) -> None:
        while self._scan_wanted:
            self._scan_wanted = False
            await self.async_scan()

    @callback
    def _on_started(self, _hass: HomeAssistant) -> None:
        self.started_at = self._now()
        self._schedule_scan()

    # --- saved state --------------------------------------------------------

    async def _async_load(self) -> None:
        try:
            data = await self._store.async_load()
            if data is None:
                return
            saved = _unpack(data)
        except Exception:  # noqa: BLE001 - messages must not stop the integration
            _LOGGER.debug("The saved state cannot be read", exc_info=True)
            saved = None
        if saved is None:
            _LOGGER.warning("Starting with an empty state for problem messages: the saved one cannot be used")
            return
        state, self._domains, self._owners = saved
        self._engine = AlertEngine(state)
        self._saved = self._data_to_save()
        # Read on its own: a bad count must not cost the problem records.
        if "photos" in data:
            self._saved["photos"] = data["photos"]  # as in the file: a change is written
        self._photos = _load_photos(data.get("photos"))

    def _save(self) -> None:
        """Write the state, delayed, when it differs from what was last written."""
        data = self._data_to_save()
        if data != self._saved:
            self._saved = data
            self._store.async_delay_save(self._data_to_save, SAVE_DELAY_SECONDS)

    @callback
    def _data_to_save(self) -> dict:
        data = {"domains": sorted(self._domains), "owners": self._owners, **_store_state(self._engine.state)}
        if self._photos:  # without one the file is as before
            data["photos"] = self._photos
        return deepcopy(data)

    # --- one scan -----------------------------------------------------------

    def _is_quiet(self, now: datetime) -> bool:
        """Whether to hold messages in this home at the current time."""
        on, start, end = quiet_hours(roles.library_entry(self.hass))
        return on and is_quiet(dt_util.as_local(now), start, end)

    async def _async_evaluate(self) -> None:
        accepted = self._accepted_domains()
        broken = await self._not_started.async_find_removed(accepted - {DOMAIN})
        texts = await self._async_load_texts(accepted - broken)
        # No await from here to the messages: the registry is read in one go.
        library = roles.library_entry(self.hass)
        chosen = _chosen_actions(library)
        available = [action for action in chosen if self._exists(action)]
        # Other phones, or one that is back: try them at once.
        if chosen != self._chosen or any(action not in self._available for action in available):
            self._unsent.clear()
        self._chosen, self._available = chosen, available
        now = self._now()
        if self.started_at is not None and self.started_at > now:  # the clock was set back
            self.started_at = now  # else the startup grace would last as long as the jump
        quiet = self._is_quiet(now)
        self._not_started.check(  # first: a Repair it raises is read below
            accepted,
            now=now,
            in_grace=self.started_at is None or now - self.started_at < STARTUP_GRACE,
            storage_open=self._storage_open(),
        )
        messages: list[Outgoing] = []
        if library is None:
            self._reach = None
            self._engine.clear()
            self._owners.clear()
            self._retry.clear()
            self._unsent.clear()
        else:
            client = library.data.get(CONF_ROLE) == ROLE_CLIENT
            if client:  # no "Solved" for what only the main home watches
                self._restrict_client()
            else:
                self._reach = None
            state = self._engine.state
            episode = state["groups"].get(UNREACHABLE_GROUP, {})
            if not client or (self._reach in ("up", "reply") and not episode.get("sent_at")):
                # A reply clears an outage that nobody heard about.
                state["problems"].pop(UNREACHABLE_KEY, None)
                state["groups"].pop(UNREACHABLE_GROUP, None)
            seen = self._read_registry(accepted, texts, client)
            if client:
                self._see_unreachable(seen, texts)
            self._keep_legacy_episodes(seen)
            self._note_owners(seen)
            messages = self._engine.step(
                now=now,
                quiet=quiet,
                started_at=self.started_at,
                seen=seen,
                owner=partial(self._owner, library=library),
                can_send=bool(available),
            )
            messages = [
                prepared for message in messages if (prepared := self._prepare_message(message, texts)) is not None
            ]
            self._owners = {k: v for k, v in self._owners.items() if k in self._engine.state["problems"]}
            # Without the switch TV faults are tracked (the problem sensor) but not sent.
            tv_faults = library.options.get(CONF_NOTIFY_TV_FAULTS) is True
            if not tv_faults:
                messages = [m for m in messages if not m.group.startswith(TV_GROUP_PREFIX)]
            self._prune_retries(chosen, client, tv_faults, now)
            for group in self._unsent.keys() - self._engine.state["groups"].keys():
                del self._unsent[group]
        self._domains = {
            domain
            for domain in accepted - {DOMAIN}
            if self.hass.config_entries.async_entries(domain, include_ignore=False)
        }
        self._check_missing(chosen, available, now)
        waiting = dict(self._retry)  # not the ones this scan adds
        for message in messages:
            if self._due_again(message, now):
                await self._async_deliver(message, available, now)
        if not quiet:
            await self._async_retry(waiting, now)
        try:
            await self._async_send_photos()
        except Exception:  # noqa: BLE001 - the problem messages are done; the next scan tries again
            _LOGGER.exception("Could not check the new photos message")

    def _accepted_domains(self) -> set[str]:
        """Frame Curator, the registered companions and the remembered ones."""
        live = self.hass.data.get(ALERT_DOMAINS_KEY, set())
        return {DOMAIN} | {domain for domain in live if isinstance(domain, str)} | self._domains

    async def _async_load_texts(self, domains: set[str]) -> dict[str, str]:
        texts: dict[str, str] = {}
        for domain in sorted(domains):
            try:
                texts.update(
                    await translation.async_get_translations(
                        self.hass, self.hass.config.language, "issues", {domain}
                    )
                )
            except Exception:  # noqa: BLE001 - the fixed text is better than none
                _LOGGER.warning("Could not load the Repair texts of %s", domain, exc_info=True)
        return texts

    def _storage_open(self) -> bool:
        """Whether a Repair about the library's storage is active."""
        return any(
            domain == DOMAIN and issue.active and OWN_REPAIRS.get((issue_id, issue.translation_key)) == "storage"
            for (domain, issue_id), issue in ir.async_get(self.hass).issues.items()
        )

    def _restrict_client(self) -> None:
        """Keep client groups and only the owned Repairs in per-TV groups."""
        state = self._engine.state
        state["problems"] = {
            key: r for key, r in state["problems"].items()
            if _wanted_group(r["group"], True) or _legacy_group(key, r["group"]) is not None
        }
        groups = {*state["groups"], *(r["group"] for r in state["problems"].values())}
        self._engine.restrict({group for group in groups if _wanted_group(group, True)} | _tv_aliases(state).keys())

    def _see_unreachable(self, seen: dict[str, Seen], texts: dict[str, str]) -> None:
        """Give the engine one internal problem, with no corresponding Repair."""
        if self._reach == "down":
            title, body = _connection_texts(texts, UNREACHABLE_GROUP, UNREACHABLE_TITLE, UNREACHABLE_BODY)
            seen[UNREACHABLE_KEY] = Seen(UNREACHABLE_KEY, True, UNREACHABLE_GROUP, UNREACHABLE_AFTER_MINUTES, title, body, False)
        elif self._reach != "up" and UNREACHABLE_KEY in self._engine.state["problems"]:
            seen[UNREACHABLE_KEY] = Seen(UNREACHABLE_KEY, False, None, None, "", "", False, keep=True)

    def _prepare_message(self, message: Outgoing, texts: dict[str, str]) -> Outgoing | None:
        """Use connection-specific recovery text and hold messages that are not due."""
        if message.group != UNREACHABLE_GROUP:
            return self._name_solved_tv(message)
        if message.kind == "problem":
            return message
        if message.kind != "solved" or self._reach != "up":
            return None
        title, body = _connection_texts(texts, "source_reached", "Solved", "This home can reach the main home again.")
        return replace(message, title=title, body=body)

    def _read_registry(self, accepted: set[str], texts: dict[str, str], client: bool) -> dict[str, Seen]:
        """The Repairs that matter for the phone, keyed ``domain|issue_id``."""
        known = self._engine.state["problems"]
        registry = ir.async_get(self.hass)
        seen: dict[str, Seen] = {}
        for (domain, issue_id), issue in registry.issues.items():
            if self._switched_off(registry, issue):
                continue  # as if it were not there: nobody hears of it
            key = f"{domain}|{issue_id}"
            # An inactive Repair has no data, so nothing can be read from it.
            item = self._read_issue(key, issue, accepted, texts, client) if issue.active else None
            if key == UNREACHABLE_KEY or (item and item.group == UNREACHABLE_GROUP):
                continue  # this group can only come from the client sync
            if item and (not client or _client_group(item.group) or _legacy_group(key, item.group) is not None):
                seen[key] = item
            elif key in known:
                # Still there, but no longer readable (inactive, or raised again
                # with another key or mark): keep it, or it would look ended.
                # A TV Repair stays without its mark for longer than the engine
                # remembers an inactive one, and its end must still be told.
                tv = domain == DOMAIN and tv_entry_id(issue_id) is not None
                seen[key] = Seen(key, False, None, None, "", "", False, keep=tv)
        return seen

    def _switched_off(self, registry: ir.IssueRegistry, issue: ir.IssueEntry) -> bool:
        """Whether the Repair belongs to a config entry that is disabled.

        Home Assistant keeps such a Repair and only hides it in the panel.
        """
        if registry.async_is_hidden(issue):
            return True
        if issue.domain == _HA_DOMAIN:
            entry = self._reauth_entry(issue.issue_id)
            return entry is not None and entry.disabled_by is not None
        if entry := self._owner_entry(issue.domain, issue.issue_id):
            return entry.disabled_by is not None
        if issue.domain == DOMAIN:  # what names no entry belongs to the library
            if issue.issue_id.startswith(f"{ISSUE_NOT_STARTED}_"):
                return False  # that entry is gone: NotStarted deletes the Repair
            library = roles.library_entry(self.hass)
            return library is not None and library.disabled_by is not None
        entries = self.hass.config_entries.async_entries(issue.domain, include_ignore=False)
        return bool(entries) and all(e.disabled_by for e in entries)

    def _owner_entry(self, domain: str, issue_id: str) -> ConfigEntry | None:
        """The entry a problem belongs to: remembered, or named at the end of its id."""
        if entry_id := self._owners.get(f"{domain}|{issue_id}"):
            return self.hass.config_entries.async_get_entry(entry_id)
        for entry in self.hass.config_entries.async_entries(domain, include_ignore=False):
            if issue_id.endswith(f"_{entry.entry_id}"):
                return entry
        return None

    def _read_issue(
        self, key: str, issue: ir.IssueEntry, accepted: set[str], texts: dict[str, str], client: bool
    ) -> Seen | None:
        """What an active Repair means for the phone, or None."""
        ignored = issue.dismissed_version is not None
        if issue.domain == _HA_DOMAIN:
            if not (entry := self._reauth_entry(issue.issue_id)):
                return None
            body = REAUTH_BODY.format(name=entry.title)
            group = f"{REAUTH_GROUP_PREFIX}{entry.entry_id.lower()}"
            return Seen(key, True, group, _AFTER_MINUTES, REAUTH_TITLE, body, ignored)
        if issue.domain not in accepted:
            return None
        if mark := parse_mark(issue.data):
            after, group = mark
            fallback = None
            if _legacy_group(key, group) == "setup" and (name := (issue.translation_placeholders or {}).get("name")):
                fallback = (f"{name} did not start", f"{name}: {FIXED_BODY}")
            title, body = _marked_texts(issue, texts, fallback)
            return Seen(key, True, group, after, title, body, ignored)
        if client or issue.domain != DOMAIN:
            return None
        if not (group := OWN_REPAIRS.get((issue.issue_id, issue.translation_key))):
            return None
        title, _ = _marked_texts(issue, texts)
        return Seen(key, True, group, _AFTER_MINUTES, title, FIXED_BODY, ignored)

    def _keep_legacy_episodes(self, seen: dict[str, Seen]) -> None:
        """Let messages sent before the upgrade finish on their original tag."""
        groups, problems = self._engine.state["groups"], self._engine.state["problems"]
        split = set()
        for key, item in seen.items():
            if not item.active or (old := _legacy_group(key, item.group)) is None or old not in groups:
                continue
            episode = groups[old]
            record = problems.get(key)
            if (record and record["group"] == old and record["told"]) or (
                record is None and episode["sent_at"] and key in episode["ended_keys"]
            ):
                seen[key] = replace(item, group=old)
            elif record and record["group"] == old:
                # No delivery to keep. Change groups without starting its wait again.
                record["group"] = item.group
                split.add(old)
        for old in split - {r["group"] for r in problems.values()}:
            episode = groups[old]
            # The last unsent problem may have kept an otherwise ended legacy
            # episode open. Keep its confirmed end, not the time of the upgrade.
            if episode["sent_at"] and not episode["ended_at"] and episode["ended_keys"]:
                episode["ended_at"] = max(episode["ended_keys"].values(), key=datetime.fromisoformat)

    def _name_solved_tv(self, message: Outgoing) -> Outgoing:
        """Approval has a shared title, so name the TV in its Solved message."""
        if message.kind != "solved":
            return message
        keys = self._engine.state["groups"][message.group]["ended_keys"]
        names = dict.fromkeys(
            entry.title for key in keys
            if key.startswith(_REAUTH_KEY_PREFIX)
            and (message.group == "tv" or _legacy_group(key, message.group) == "tv")
            and (entry := self._reauth_entry(key.removeprefix(f"{_HA_DOMAIN}|"))) is not None
        )
        if names:
            return replace(message, body=f"{', '.join(names)}: {message.body}")
        return message

    def _reauth_entry(self, issue_id: str) -> ConfigEntry | None:
        """The Frame Curator entry that a reauthentication Repair is for."""
        if not issue_id.startswith(_REAUTH_PREFIX):
            return None
        entry = self.hass.config_entries.async_get_entry(issue_id.removeprefix(_REAUTH_PREFIX))
        if entry is None or entry.domain != DOMAIN or entry.source == SOURCE_IGNORE or roles.entry_kind(entry) != KIND_FRAME:
            return None
        return entry

    def _note_owners(self, seen: dict[str, Seen]) -> None:
        """Remember the companion entry of each problem, for when its Repair is gone."""
        registry = ir.async_get(self.hass)
        for key, item in seen.items():
            domain, issue_id = key.split("|", 1)
            if not item.active or domain in (DOMAIN, _HA_DOMAIN) or key in self._owners:
                continue
            issue = registry.async_get_issue(domain, issue_id)
            if issue and issue.config_entry_id:
                self._owners[key] = issue.config_entry_id
            elif entry := self._owner_entry(domain, issue_id):
                self._owners[key] = entry.entry_id

    def _owner(self, key: str, library: ConfigEntry) -> Owner:
        """Whether whoever raised a Repair that is now absent could raise it."""
        domain, issue_id = key.split("|", 1)
        registry = ir.async_get(self.hass)
        if (issue := registry.async_get_issue(domain, issue_id)) and self._switched_off(registry, issue):
            return "gone"
        if domain == _HA_DOMAIN:
            return self._reauth_owner(issue_id)
        if domain == DOMAIN:
            if issue_id.startswith(f"{ISSUE_NOT_STARTED}_"):
                return self._not_started.owner(issue_id)
            if entry_id := tv_entry_id(issue_id):  # also when that TV entry is removed
                return _entry_state(self.hass.config_entries.async_get_entry(entry_id))
            return _entry_state(library)
        if entry_id := self._owners.get(key):
            return _entry_state(self.hass.config_entries.async_get_entry(entry_id))
        entries = self.hass.config_entries.async_entries(domain, include_ignore=False, include_disabled=False)
        if not entries:
            return "gone"
        loaded = any(entry.state is ConfigEntryState.LOADED for entry in entries)
        return "loaded" if loaded else "not_loaded"

    def _reauth_owner(self, issue_id: str) -> Owner:
        """A TV is back only when it has accepted the token since its setup.

        Home Assistant drops this Repair at every reload, and the setup of a TV
        does not wait for the TV, so a loaded entry alone proves nothing.
        """
        entry = self._reauth_entry(issue_id)
        status = _entry_state(entry)
        if status == "loaded":
            client = getattr(getattr(entry, "runtime_data", None), "client", None)
            if getattr(client, "tv_ready", False) is not True:  # stays True when the TV sleeps
                return "not_loaded"
        return status

    def _check_missing(self, chosen: list, available: list, now: datetime) -> None:
        """Raise or clear the Repair for chosen phones that do not exist."""
        missing = [str(action) for action in chosen if action not in available]
        if not missing:
            ir.async_delete_issue(self.hass, DOMAIN, ISSUE_NOTIFY_ACTION_MISSING)
        elif self.started_at is not None and now - self.started_at >= STARTUP_GRACE:
            ir.async_create_issue(
                self.hass,
                DOMAIN,
                ISSUE_NOTIFY_ACTION_MISSING,
                is_fixable=False,
                is_persistent=False,
                severity=ir.IssueSeverity.WARNING,
                translation_key=ISSUE_NOTIFY_ACTION_MISSING,
                translation_placeholders={"actions": ", ".join(missing)},
            )

    # --- phones -------------------------------------------------------------

    def _exists(self, action: object) -> bool:
        """Whether ``action`` names a notify action that exists now."""
        if not isinstance(action, str) or not action.startswith("notify."):
            return False
        return self.hass.services.has_service("notify", action.removeprefix("notify."))

    async def _send(self, action: str, data: dict) -> None:
        """Call a notify action. ``NoAnswer`` when our own time limit ends it."""
        limit = asyncio.timeout(NOTIFY_TIMEOUT_SECONDS)
        try:
            async with limit:
                await self.hass.services.async_call(
                    "notify", action.removeprefix("notify."), data, blocking=True
                )
        except Exception as err:
            if limit.expired():
                raise NoAnswer from err
            raise

    async def _async_try(self, action: str, message: Outgoing) -> bool:
        """Send to one phone. False only when it surely did not get the message."""
        try:
            await self._send(action, _notify_data(
                message.title, message.body, message.tag, link=message.group != UNREACHABLE_GROUP,
            ))
        except NoAnswer:  # it may still arrive: never send it again
            _LOGGER.warning(
                "No answer from %s in %s seconds: it is not known whether the message arrived",
                action, NOTIFY_TIMEOUT_SECONDS,
            )
            return True
        except Exception as err:  # noqa: BLE001 - one phone must not stop the others
            if (action, message) not in self._logged:
                self._logged.add((action, message))
                # The type only: the text of an error can carry a token or a URL.
                _LOGGER.warning("Could not send a message with %s (%s)", action, type(err).__name__)
            return False
        self._logged.discard((action, message))
        return True

    def _due_again(self, message: Outgoing, now: datetime) -> bool:
        """Whether to try now a message the engine returns: it may have failed before."""
        if (unsent := self._unsent.get(message.group)) is None:
            return True
        keys = self._message_keys(message)
        if unsent.kind != message.kind:
            del self._unsent[message.group]
            return True
        if not keys <= unsent.keys:  # a problem not tried yet: the waits start again, once for each
            unsent.tries, unsent.tried_at = 0, None
        return unsent.tried_at is None or _waited(now, unsent.tried_at, unsent.tries)

    def _message_keys(self, message: Outgoing) -> set[str]:
        """The new problems a problem message is about."""
        if message.kind != "problem":
            return set()
        return set(self._engine.state["groups"][message.group]["pending"])

    def _note_unsent(self, message: Outgoing, now: datetime) -> None:
        unsent = self._unsent.get(message.group)
        if unsent is None:
            unsent = self._unsent[message.group] = _Unsent(message.kind)
        elif unsent.tried_at is not None:  # None: the waits have just started again
            unsent.tries += 1
        unsent.keys |= self._message_keys(message)
        unsent.tried_at = now

    async def _async_deliver(self, message: Outgoing, actions: list[str], now: datetime) -> None:
        """Send one message to every phone and note it when the first may have it."""
        if message.kind == "solved":
            keys = frozenset(self._engine.state["groups"][message.group]["ended_keys"])
        elif message.kind == "reminder":
            keys = frozenset(
                key for key, r in self._engine.state["problems"].items()
                if r["group"] == message.group and r["present"] and r["told"] and not r["ignored"]
            )
        else:
            keys = frozenset(self._message_keys(message))
        failed, sent = [], False
        for action in actions:
            self._retry.pop((message.group, action), None)  # a newer message replaces it
            if not await self._async_try(action, message):
                failed.append(action)
            elif not sent:  # note it now: the next phone may take long
                sent = True
                self._engine.delivered(message.group, message.kind, now)
                self._save()
        if sent:
            self._unsent.pop(message.group, None)
            # What still waits for this group is for a phone that is away: it is
            # old now, so that phone gets this message instead.
            away = [action for group, action in self._retry if group == message.group]
            for action in [*failed, *away]:
                self._retry[message.group, action] = _Retry(message, keys, 0, now)
        else:  # the engine returns the message again
            self._note_unsent(message, now)

    def _prune_retries(self, chosen: list, client: bool, tv_faults: bool, now: datetime) -> None:
        """Forget waiting messages that nobody should get any more."""
        groups = self._engine.state["groups"]
        problems = self._engine.state["problems"]
        for (group, action), retry in list(self._retry.items()):
            if retry.message.kind == "solved":  # as old as an unsent one that the engine drops
                outdated = now - retry.tried_at >= ENDED_FORGET
                if group in ("tv", "setup"):
                    # A TV from an old episode can return in its new group.
                    outdated |= any(
                        problem["present"] and _legacy_group(key, problem["group"]) == group
                        for key in retry.keys if (problem := problems.get(key)) is not None
                    )
            else:  # its episode is gone, or a new one that was not sent has taken its place
                record = groups.get(group)
                outdated = record is None or record["sent_at"] is None
            wanted = _wanted_group(group, client) or (
                bool(retry.keys) and all(_legacy_group(key, group) is not None for key in retry.keys)
            )
            unwanted = not wanted or (not tv_faults and group.startswith(TV_GROUP_PREFIX))
            if outdated or unwanted or action not in chosen:
                del self._retry[group, action]

    def _true_now(self, message: Outgoing) -> bool:
        """Whether a waiting message says what is the case; if not, it waits."""
        if message.group == UNREACHABLE_GROUP and self._reach != ("up" if message.kind == "solved" else "down"):
            return False
        record = self._engine.state["groups"].get(message.group)
        if message.kind == "solved":  # not while the group has a problem
            return record is None or record["ended_at"] is not None
        return record is not None and record["ended_at"] is None  # not while it is over

    async def _async_retry(
        self, waiting: dict[tuple[str, str], _Retry], now: datetime
    ) -> None:
        """Try again for the phones that did not get what others got."""
        for key, item in waiting.items():
            _, action = key
            if self._retry.get(key) is not item or not self._exists(action):
                continue  # replaced by a newer message, or the phone is away
            if not self._true_now(item.message) or not _waited(now, item.tried_at, item.tries):
                continue  # held, without using up a try
            if await self._async_try(action, item.message):
                del self._retry[key]
            elif item.tries + 1 >= PARTIAL_RETRIES:
                del self._retry[key]
                _LOGGER.warning("Gave up sending a message with %s after %s more tries", action, PARTIAL_RETRIES)
            else:
                self._retry[key] = replace(item, tries=item.tries + 1, tried_at=now)

    # --- new photos ---------------------------------------------------------

    def _drop_photos(self) -> None:
        self._photos = None
        self._photos_tries, self._photos_tried_at = 0, None
        self._photos_next = None
        self._photos_logged.clear()

    def _check_photos_age(self, now: datetime) -> None:
        """Bring back times from a clock that was ahead; drop an old count."""
        if self._photos is None:
            return
        for name in ("first_at", "last_at"):
            if datetime.fromisoformat(self._photos[name]) > now:
                self._photos[name] = now.isoformat()
        if now - datetime.fromisoformat(self._photos["first_at"]) >= PHOTOS_FORGET:
            self._drop_photos()

    def _photos_due(self, library: ConfigEntry, now: datetime) -> bool:
        """Whether the pending count should go out now, after the start grace."""
        local_now = dt_util.as_local(now)
        if self._is_quiet(now):
            return False
        if now - datetime.fromisoformat(self._photos["last_at"]) >= _photos_pause(library):
            return True
        # Batches that never pause get two hours from the end of quiet hours.
        since = datetime.fromisoformat(self._photos["first_at"])
        on, start, end = quiet_hours(library)
        if on and start != end:
            ended = datetime.combine(local_now.date(), end, tzinfo=local_now.tzinfo)
            if ended > local_now:
                ended -= timedelta(days=1)
            since = max(since, ended)
        return now - since >= PHOTOS_MAX_WAIT

    async def _async_send_photos(self) -> None:
        """Send the number of new photos when it is due. No Repair, no tag."""
        if self._photos is None:
            return
        # Read anew: the problem messages before this may have taken long.
        library = roles.library_entry(self.hass)
        if not _wants_photos(library):
            self._drop_photos()
            return
        now = self._now()
        # Until the grace is over the clock may be wrong: change no saved time.
        if self.started_at is None or now - self.started_at < STARTUP_GRACE:
            return
        self._check_photos_age(now)
        if self._photos is None or not self._photos_due(library, now):
            return
        available = [action for action in _chosen_actions(library) if self._exists(action)]
        if not available:
            return  # no try: the phone may be back soon
        if self._photos_tried_at and not _waited(now, self._photos_tried_at, self._photos_tries - 1):
            return

        sending, count = self._photos, self._photos["count"]
        told = dict(sending.get("by_tag", {}))
        self._photos_sending, self._photos_next = sending, None
        accepted = False
        try:
            payload = {"title": PHOTOS_TITLE, "message": await self._async_photos_body(count, told, library.title)}
            for action in available:
                if not await self._async_try_photos(action, payload):
                    continue
                if not accepted:  # note it now: the next phone may take long
                    accepted = True
                    self._photos_told(sending, count, told)
                    self._save()
        finally:
            self._photos_sending = None
        if not accepted and self._photos is sending:
            self._photos_tries += 1
            self._photos_tried_at = now

    def _photos_told(self, sending: dict, count: int, told: dict[str, int]) -> None:
        """Take the count that a phone has off the pending one."""
        self._photos_sending = None  # later batches are not "during the send"
        if self._photos is not sending:
            return  # cleared meanwhile: what is pending now is all new
        left, first_at = sending["count"] - count, self._photos_next
        self._drop_photos()
        if left > 0:
            self._photos = {"count": left, "first_at": first_at, "last_at": sending["last_at"]}
            if by_tag := photo_tags.subtract(sending.get("by_tag", {}), told):
                self._photos["by_tag"] = by_tag

    async def _async_photos_body(self, count: int, by_tag: dict[str, int], library: str) -> str:
        texts = {}
        try:
            texts = await translation.async_get_translations(
                self.hass, self.hass.config.language, "exceptions", {DOMAIN}
            )
        except Exception:  # noqa: BLE001 - the fixed text is better than none
            _LOGGER.warning("Could not load the text of the new photos message", exc_info=True)
        prefix = f"component.{DOMAIN}.exceptions.photos_added"
        defaults = photo_tags.ENGLISH
        words = photo_tags.PhotoTexts(
            texts.get(f"{prefix}_tags_message.message", defaults.summary),
            texts.get(f"{prefix}_other.message", defaults.other),
            texts.get(f"{prefix}_other_one.message", defaults.other_one),
        )
        if summary := photo_tags.render(count, by_tag, words):
            return summary
        text = texts.get(f"{prefix}_message.message", PHOTOS_BODY)
        return _fill(text, {"count": str(count), "library": library})[:300]

    async def _async_try_photos(self, action: str, payload: dict) -> bool:
        """Send to one phone. False only when it surely did not get the message."""
        try:
            await self._send(action, payload)
        except NoAnswer:  # it may still arrive: never send it again
            _LOGGER.warning(
                "No answer from %s in %s seconds: it is not known whether the message arrived",
                action, NOTIFY_TIMEOUT_SECONDS,
            )
        except Exception as err:  # noqa: BLE001 - one phone must not stop the others
            if action not in self._photos_logged:
                self._photos_logged.add(action)
                # The type only: the text of an error can carry a token or a URL.
                _LOGGER.warning("Could not send a message with %s (%s)", action, type(err).__name__)
            return False
        return True


@callback
def has_told(hass: HomeAssistant, issue_id: str) -> bool:
    """``AlertSender.has_told`` of the running sender; False without one."""
    sender = hass.data.get(DOMAIN, {}).get(ALERT_SENDER_KEY)
    return sender is not None and sender.has_told(issue_id)


async def async_setup_alert_sender(hass: HomeAssistant) -> AlertSender:
    """Start the sender for this Home Assistant."""
    sender = AlertSender(hass)
    await sender.async_start()
    hass.data.setdefault(DOMAIN, {})[ALERT_SENDER_KEY] = sender
    return sender
