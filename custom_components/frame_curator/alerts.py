"""Rules for problem messages to a phone (pure; no Home Assistant imports).

A Repair marked for the phone is a *problem*. Problems with the same group
share one message. The caller gives ``AlertEngine.step`` what it sees in the
issue registry and gets back the messages that are due now; after a message is
sent it calls ``delivered``. Until then the same message is returned again.

The engine's ``state`` is JSON-safe, so it survives a restart. Every stored
time is an ISO string in UTC.
"""
from __future__ import annotations

import hashlib
import re
from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, time, timedelta
from typing import Literal

ALERT_DATA_KEY = "frame_curator_alert"
ALERT_VERSION = 1
ALERT_DOMAINS_KEY = "frame_curator_alert_domains"
QUIET_START = time(22, 0)
QUIET_END = time(8, 0)
REMINDER_AFTER = timedelta(days=7)
END_CONFIRM = timedelta(minutes=15)
STARTUP_GRACE = timedelta(minutes=15)
INACTIVE_FORGET = timedelta(hours=24)
ENDED_FORGET = timedelta(hours=24)  # an unsent "Solved" is dropped after this time
SAME_CAUSE = timedelta(hours=24)  # a problem that joins its group this soon has the same cause
MAX_AFTER_MINUTES = 43200  # 30 days
FIXED_BODY = "Frame Curator needs your attention. Open Settings > System > Repairs to see what to do."

_GROUP = re.compile(r"[a-z0-9_:.-]{1,64}")
_TAG_PREFIX = "frame_curator_"
_TAG_LIMIT = 64  # the most Apple takes for such an ID
_BODY_LIMIT = 300

Owner = Literal["loaded", "not_loaded", "gone"]


def _is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def parse_mark(data: object) -> tuple[int, str] | None:
    """Return ``(after_minutes, group)`` of a marked Repair, or None."""
    if not isinstance(data, dict):
        return None
    version = data.get(ALERT_DATA_KEY)
    after = data.get("after_minutes")
    group = data.get("group")
    if not _is_int(version) or version != ALERT_VERSION:
        return None
    if not _is_int(after) or not 0 <= after <= MAX_AFTER_MINUTES:
        return None
    if not isinstance(group, str) or not _GROUP.fullmatch(group):
        return None
    return after, group


def is_quiet(local: datetime, start: time = QUIET_START, end: time = QUIET_END) -> bool:
    """True during quiet hours on the local wall clock."""
    at = local.time()
    if start <= end:
        return start <= at < end
    return at >= start or at < end


def first_paragraph(text: str) -> str:
    """The text up to the first blank line, at most 300 characters."""
    return re.split(r"\n\s*\n", text.strip(), maxsplit=1)[0].strip()[:_BODY_LIMIT]


@dataclass(frozen=True)
class Seen:
    """One marked Repair as the issue registry shows it now."""

    key: str  # f"{domain}|{issue_id}"
    active: bool  # False: in the registry but inactive
    group: str | None  # None when inactive
    after_minutes: int | None
    title: str
    body: str
    ignored: bool  # the Repair has dismissed_version set
    keep: bool = False  # while inactive: not forgotten as long as it is in the registry


@dataclass(frozen=True)
class Outgoing:
    """One message to send."""

    group: str
    kind: Literal["problem", "reminder", "solved"]
    title: str
    body: str
    tag: str


def _time(value: str) -> datetime:
    return datetime.fromisoformat(value)


def _is_stamp(value: object) -> bool:
    """A time as the state stores it: ISO, with a time zone."""
    if not isinstance(value, str):
        return False
    try:
        return _time(value).tzinfo is not None
    except ValueError:
        return False


def _optional_stamp(value: object) -> bool:
    return value is None or _is_stamp(value)


def _is_text(value: object) -> bool:
    return isinstance(value, str)


def _is_flag(value: object) -> bool:
    return isinstance(value, bool)


_PROBLEM_FIELDS: dict[str, Callable[[object], bool]] = {
    "first_seen": _is_stamp,
    "told": _is_flag,
    "group": _is_text,
    "after_minutes": lambda v: _is_int(v) and 0 <= v <= MAX_AFTER_MINUTES,
    "title": _is_text,
    "body": _is_text,
    "ignored": _is_flag,
    "present": _is_flag,
    "inactive_since": _optional_stamp,
    "absent_since": _optional_stamp,
}
_GROUP_FIELDS: dict[str, Callable[[object], bool]] = {
    "sent_at": _optional_stamp,
    "reminded_at": _optional_stamp,
    "title": _is_text,
    "body": _is_text,
    "pending_title": _is_text,
    "pending_body": _is_text,
    "pending": lambda v: isinstance(v, list) and all(_is_text(k) for k in v),
    "ended_at": _optional_stamp,
    "ended_keys": lambda v: isinstance(v, dict) and all(_is_stamp(t) for t in v.values()),
}


def _fits(record: object, fields: dict[str, Callable[[object], bool]]) -> bool:
    return isinstance(record, dict) and all(k in record and check(record[k]) for k, check in fields.items())


def load_state(data: object) -> dict | None:
    """The engine state in stored ``data``, or None when it cannot be used."""
    if not isinstance(data, dict):
        return None
    state = {}
    for name, fields in (("problems", _PROBLEM_FIELDS), ("groups", _GROUP_FIELDS)):
        records = data.get(name)
        if not isinstance(records, dict) or not all(_fits(r, fields) for r in records.values()):
            return None
        state[name] = records
    return state


def _ripe_at(record: dict) -> datetime:
    return _time(record["first_seen"]) + timedelta(minutes=record["after_minutes"])


def _new_group() -> dict:
    return {
        "sent_at": None,
        "reminded_at": None,
        "title": "",
        "body": "",
        "pending_title": "",
        "pending_body": "",
        "pending": [],
        "ended_at": None,
        "ended_keys": {},
    }


def _tag(group: str) -> str:
    """The tag of a group's messages: a new one replaces the old one on the phone.

    No two groups share one. A group that fits as it is keeps its plain tag;
    any other is cleaned, cut and told apart by a part of its hash.
    """
    plain = re.sub(r"[^a-z0-9_]", "_", group)
    room = _TAG_LIMIT - len(_TAG_PREFIX)
    if plain == group and len(group) <= room:
        return _TAG_PREFIX + group
    digest = hashlib.sha256(group.encode()).hexdigest()[:8]
    return f"{_TAG_PREFIX}{plain[:room - len(digest) - 1]}_{digest}"


def _outgoing(group: str, kind: Literal["problem", "reminder", "solved"], title: str, body: str) -> Outgoing:
    return Outgoing(group, kind, title, body, _tag(group))


def _combined(records: list[tuple[str, dict]]) -> tuple[str, str]:
    """Title and body for several problems, the oldest one first."""
    title, body = records[0][1]["title"], records[0][1]["body"]
    others = [t for t in dict.fromkeys(r["title"] for _, r in records) if t != title]
    if others:
        body += "\n\nAlso: " + "; ".join(others)
    return title, body


class AlertEngine:
    """Decides which messages are due. It sends nothing itself."""

    def __init__(self, state: dict | None = None) -> None:
        self.state: dict = state or {}
        self.state.setdefault("problems", {})
        self.state.setdefault("groups", {})
        self._early: set[str] = set()  # problems first seen during the startup grace

    def step(
        self,
        *,
        now: datetime,
        quiet: bool,
        started_at: datetime | None,
        seen: Mapping[str, Seen],
        owner: Callable[[str], Owner],
        can_send: bool,
    ) -> list[Outgoing]:
        """Take in what the registry shows and return the messages due now.

        At most one message per group. ``started_at`` is when Home Assistant
        finished starting; None means it has not.
        """
        now = now.astimezone(UTC)
        started = started_at.astimezone(UTC) if started_at else None
        grace = started is None or now - started < STARTUP_GRACE
        # Until the grace is over the clock may be behind (no battery, not yet
        # synchronised): change no saved time and start no count before that.
        if not grace:
            self._bring_back(now)
            self._count_early_ones_anew(now)
            self._expire(now)
        self._record_active(now, seen, grace)
        ended = self._update_missing(now, started, grace, seen, owner)
        self._update_groups(now, ended)
        return self._due(now, grace, quiet or not can_send)

    def delivered(self, group: str, kind: str, now: datetime) -> None:
        """Note that the message of this kind for the group was sent."""
        record = self.state["groups"].get(group)
        if record is None:
            return
        problems = self.state["problems"]
        stamp = now.astimezone(UTC).isoformat()
        if kind == "problem":
            # Nothing pending: the episode that was sent has been replaced.
            if not record["pending"]:
                return
            record["title"], record["body"] = record["pending_title"], record["pending_body"]
            record["sent_at"] = stamp
            record["reminded_at"] = None
            for key in record["pending"]:
                if key in problems:
                    problems[key]["told"] = True
            record["pending"] = []
        elif kind == "reminder":
            record["reminded_at"] = stamp
        elif kind == "solved":
            del self.state["groups"][group]
            # A problem that came back while "Solved" was on its way is new.
            for problem in problems.values():
                if problem["group"] == group:
                    problem["told"] = False

    def restrict(self, groups: Collection[str]) -> None:
        """Forget, without a message, everything outside ``groups``."""
        self.state["problems"] = {k: r for k, r in self.state["problems"].items() if r["group"] in groups}
        self.state["groups"] = {k: g for k, g in self.state["groups"].items() if k in groups}

    def clear(self) -> None:
        """Forget everything."""
        self.state["problems"] = {}
        self.state["groups"] = {}

    def active_problems(self) -> list[dict]:
        """The open problems, oldest first."""
        records = sorted(
            (r for r in self.state["problems"].values() if r["present"]),
            key=lambda r: _time(r["first_seen"]),
        )
        return [{"group": r["group"], "title": r["title"], "since": r["first_seen"]} for r in records]

    def _bring_back(self, now: datetime) -> None:
        """Set stored times that are later than ``now`` to ``now``.

        They were written while the clock was ahead; they would hide problems.
        """
        stamp = now.isoformat()

        def clamp(value: str | None) -> str | None:
            return stamp if value is not None and _time(value) > now else value

        for record in self.state["problems"].values():
            for name in ("first_seen", "inactive_since", "absent_since"):
                record[name] = clamp(record[name])
        for group in self.state["groups"].values():
            for name in ("sent_at", "reminded_at", "ended_at"):
                group[name] = clamp(group[name])
            group["ended_keys"] = {k: clamp(t) for k, t in group["ended_keys"].items()}

    def _count_early_ones_anew(self, now: datetime) -> None:
        """Restart the wait of a problem whose first time cannot be right.

        It was first seen during a start, but longer ago than a start lasts: the
        clock was behind then and has been corrected.
        """
        for key in self._early:
            record = self.state["problems"].get(key)
            if record and now - _time(record["first_seen"]) > 2 * STARTUP_GRACE:
                record["first_seen"] = now.isoformat()
        self._early.clear()

    def _expire(self, now: datetime) -> None:
        """Drop an old unsent "Solved" and old memory of ended problems."""
        groups = self.state["groups"]
        for name, group in list(groups.items()):
            if group["ended_at"]:
                if now - _time(group["ended_at"]) >= ENDED_FORGET:
                    del groups[name]
            else:
                group["ended_keys"] = {
                    k: t for k, t in group["ended_keys"].items() if now - _time(t) < ENDED_FORGET
                }

    def _record_active(self, now: datetime, seen: Mapping[str, Seen], grace: bool) -> None:
        """Create or update the records of the active Repairs."""
        problems = self.state["problems"]
        arrived: dict[str, list[str]] = {}
        for key, item in seen.items():
            if not item.active:
                continue
            record = problems.get(key)
            if record is None or record["group"] != item.group:  # new, or new to its group
                record = problems.setdefault(key, {})
                record.update(first_seen=now.isoformat(), told=False)
                if grace:
                    self._early.add(key)
            record.update(
                group=item.group,
                after_minutes=item.after_minutes,
                title=item.title,
                body=item.body,
                ignored=item.ignored,
                present=True,
                inactive_since=None,
                absent_since=None,
            )
            arrived.setdefault(item.group, []).append(key)

        groups = self.state["groups"]
        for name, keys in arrived.items():
            group = groups.get(name)
            if group is None:
                continue
            if not group["ended_at"]:
                for key in keys:
                    group["ended_keys"].pop(key, None)
                continue
            back = [k for k in keys if k in group["ended_keys"]]
            if back:  # the same episode goes on
                for key in back:
                    problems[key]["told"] = True
                group["ended_at"] = None
                group["ended_keys"] = {}
            else:
                groups[name] = _new_group()

    def _update_missing(
        self,
        now: datetime,
        started: datetime | None,
        grace: bool,
        seen: Mapping[str, Seen],
        owner: Callable[[str], Owner],
    ) -> dict[str, str]:
        """Handle records without an active Repair.

        Returns ``{key: group}`` of the problems that ended (absent long enough).
        """
        problems = self.state["problems"]
        ended: dict[str, str] = {}
        for key, record in list(problems.items()):
            item = seen.get(key)
            if item is not None and item.active:
                continue
            record["present"] = False
            if item is not None:
                record["absent_since"] = None
                if not (grace or item.keep):
                    record["inactive_since"] = record["inactive_since"] or now.isoformat()
                    if now - max(_time(record["inactive_since"]), started) >= INACTIVE_FORGET:
                        del problems[key]
                continue
            status = owner(key)
            # Time while Home Assistant was starting does not count as absence.
            if status == "not_loaded" or grace:
                record["absent_since"] = None
            elif status == "gone":
                del problems[key]
            else:
                record["absent_since"] = record["absent_since"] or now.isoformat()
                if now - _time(record["absent_since"]) >= END_CONFIRM:
                    ended[key] = record["group"]
                    del problems[key]
        return ended

    def _update_groups(self, now: datetime, ended: dict[str, str]) -> None:
        """Keep one group record per group that still matters."""
        groups = self.state["groups"]
        alive = {r["group"] for r in self.state["problems"].values()}
        for name in alive:
            groups.setdefault(name, _new_group())
        for key, name in ended.items():
            groups.setdefault(name, _new_group())["ended_keys"][key] = now.isoformat()
        for name, group in list(groups.items()):
            if name in alive or group["ended_at"]:
                continue
            if name in ended.values() and group["sent_at"]:
                group["ended_at"] = now.isoformat()
            else:
                del groups[name]

    def _due(self, now: datetime, grace: bool, hold: bool) -> list[Outgoing]:
        """Mark same-cause problems as told; return messages unless ``hold``."""
        messages: list[Outgoing] = []
        for name, group in sorted(self.state["groups"].items()):
            records = sorted(
                (
                    (key, r)
                    for key, r in self.state["problems"].items()
                    if r["group"] == name and r["present"]
                ),
                key=lambda pair: (_time(pair[1]["first_seen"]), pair[0]),
            )
            sent_at = _time(group["sent_at"]) if group["sent_at"] else None
            ripe = [(k, r) for k, r in records if not r["told"] and _ripe_at(r) <= now]
            if sent_at and not grace:
                for _, record in ripe:
                    if _ripe_at(record) < sent_at + SAME_CAUSE:
                        record["told"] = True
                ripe = [(k, r) for k, r in ripe if not r["told"]]
            if grace or hold:
                continue
            if group["ended_at"]:
                body = f'This problem is over: "{group["title"]}". You do not need to do anything.'
                messages.append(_outgoing(name, "solved", "Solved", body))
            elif ripe and (sent_at is None or now - sent_at >= SAME_CAUSE):
                title, body = _combined(ripe)
                # ``title`` and ``body`` change only when this one is delivered.
                group.update(pending_title=title, pending_body=body, pending=[k for k, _ in ripe])
                messages.append(_outgoing(name, "problem", title, body))
            elif sent_at and not group["reminded_at"] and now - sent_at >= REMINDER_AFTER:
                open_told = [(k, r) for k, r in records if r["told"] and not r["ignored"]]
                if open_told:
                    title, body = _combined(open_told)
                    messages.append(_outgoing(name, "reminder", f"Still not solved: {title}", body))
        return messages
