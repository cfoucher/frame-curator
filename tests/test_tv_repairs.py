"""TV faults as Repairs: the 24-hour hold, restarts and the phone messages."""
from __future__ import annotations

import dataclasses
import json
import sys
from functools import partial
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
from homeassistant.config_entries import ConfigEntryDisabler, ConfigEntryState
from homeassistant.helpers import issue_registry as ir
from homeassistant.util import dt as dt_util

import custom_components.frame_curator as api_init
from custom_components.frame_curator import api
from custom_components.frame_curator.alert_sender import ALERT_SENDER_KEY, has_told
from custom_components.frame_curator.alerts import parse_mark
from custom_components.frame_curator.const import CONF_NOTIFY_TV_FAULTS, DOMAIN
from custom_components.frame_curator.health import CAUSES, FrameHealth
from custom_components.frame_curator.tv_repairs import STORE_KEY, async_start_tv_repairs, entry_id_of
from tests.ha_helpers import async_fire_time_changed
from tests.test_alert_sender import (
    OTHER,
    PHONE,
    SECOND,
    Phone,
    clock,
    companion,
    entry,
    flush,
    library,
    mark,
    repair,
    restart,
    scan_after,
    senders,
    settle,
    stored,
    title_of,
    tv_entry,
)
from tests.test_alert_sender import (
    start as start_sender,
)
from tests.test_tv_asleep import _client, _setup_patches, _until
from tests.test_upload_faults import _fake_samsungtvws, _jpeg, _UploadArt

__all__ = ["clock", "senders", "start_sender"]  # fixtures of the sender's tests

COMPONENT = Path(__file__).parents[1] / "custom_components" / "frame_curator"


@pytest.fixture
def start(hass, start_sender):
    """The sender's ``start``, registered in ``hass.data`` as the real setup does."""

    async def _start(**kwargs):
        sender = await start_sender(**kwargs)
        hass.data.setdefault(DOMAIN, {})[ALERT_SENDER_KEY] = sender
        return sender

    return _start


class Tv:
    """One TV entry with the tracker of its current load."""

    def __init__(self, hass, clock, title="Living room"):
        self.hass, self.clock = hass, clock
        self.entry = tv_entry(hass, title=title)
        self.health = self.repairs = None

    async def load(self) -> Tv:
        self.entry.mock_state(self.hass, ConfigEntryState.LOADED)
        self.health = FrameHealth()
        self.repairs = await async_start_tv_repairs(
            self.hass, self.entry, self.health, told=partial(has_told, self.hass), now=self.clock
        )
        return self

    def unload(self) -> None:
        self.repairs.stop()
        self.entry.mock_state(self.hass, ConfigEntryState.NOT_LOADED)

    def fail(self) -> None:
        """Two display changes in a row that do not work."""
        self.health.rotation(False)
        self.health.rotation(False)

    def work(self) -> None:
        self.health.rotation(True)

    def issue(self, cause="rotation"):
        return ir.async_get(self.hass).async_get_issue(DOMAIN, f"tv_{cause}_{self.entry.entry_id}")


async def later(hass, clock, **kwargs) -> None:
    """Move the clock and let every running hold timer look at it."""
    clock.forward(**kwargs)
    async_fire_time_changed(hass, dt_util.utcnow() + dt_util.dt.timedelta(hours=25))
    await settle(hass)


async def home(hass, start, *, role="primary", switch=True, phones=(PHONE,)):
    lib = library(hass, role, phones)
    hass.config_entries.async_update_entry(lib, options={**lib.options, CONF_NOTIFY_TV_FAULTS: switch})
    return await start()


def titles(phone) -> list[str]:
    return [call["title"] for call in phone.calls]


PROBLEM = "Living room: trouble changing the picture"


# -- the Repair --------------------------------------------------------------


@pytest.mark.parametrize("cause", CAUSES)
async def test_each_cause_has_its_own_marked_repair(hass, clock, cause):
    tv = await Tv(hass, clock).load()

    tv.health.on_outcome(cause, False, True)

    issue = tv.issue(cause)
    assert issue.translation_key == f"tv_{cause}"
    assert issue.translation_placeholders == {"name": "Living room"}
    assert issue.config_entry_id == tv.entry.entry_id
    assert (issue.is_fixable, issue.is_persistent, issue.active) == (False, False, True)
    assert parse_mark(issue.data) == (60, f"tv:{tv.entry.entry_id.lower()}")
    assert entry_id_of(issue.issue_id) == tv.entry.entry_id
    assert sum(domain == DOMAIN for domain, _ in ir.async_get(hass).issues) == 1


def test_other_repairs_are_not_tv_faults():
    assert entry_id_of("entry_not_started_abc") is None
    assert entry_id_of("export_failed") is None


async def test_one_failure_is_not_a_fault(hass, clock):
    tv = await Tv(hass, clock).load()
    tv.health.rotation(False)
    tv.work()
    await later(hass, clock, hours=25)
    assert tv.issue() is None


# -- the hold ----------------------------------------------------------------


async def test_the_end_is_held_until_24_hours_after_the_last_failure(hass, clock):
    tv = await Tv(hass, clock).load()
    tv.fail()
    tv.work()
    await later(hass, clock, hours=23)
    assert tv.issue() is not None

    tv.health.rotation(False)  # one failure, no new streak: still the last failure
    tv.work()
    await later(hass, clock, hours=23, minutes=59)
    assert tv.issue() is not None
    await later(hass, clock, minutes=1)
    assert tv.issue() is None


async def test_without_a_success_after_the_hold_the_repair_waits_for_one(hass, clock):
    tv = await Tv(hass, clock).load()
    tv.fail()
    await later(hass, clock, hours=72)
    assert tv.issue() is not None

    tv.work()
    assert tv.issue() is None


async def test_a_success_of_another_operation_does_not_end_a_fault(hass, clock):
    tv = await Tv(hass, clock).load()
    tv.fail()
    await later(hass, clock, hours=25)
    tv.health.upload("success")
    tv.health.command("art", True)
    assert tv.issue() is not None


async def test_a_clock_set_back_does_not_lengthen_the_hold(hass, clock):
    tv = await Tv(hass, clock).load()
    tv.fail()
    tv.work()
    await later(hass, clock, days=-30)
    assert tv.issue() is not None
    await later(hass, clock, hours=24)
    assert tv.issue() is None


async def test_unload_leaves_the_repair_and_ignores_later_outcomes(hass, clock):
    tv = await Tv(hass, clock).load()
    tv.fail()
    old = tv.health

    tv.unload()
    old.rotation(True)
    await later(hass, clock, hours=48)

    assert tv.issue().active


async def test_a_reload_keeps_the_hold(hass, clock):
    tv = await Tv(hass, clock).load()
    tv.fail()
    tv.unload()
    await later(hass, clock, hours=2)
    await tv.load()

    tv.work()
    assert tv.issue() is not None
    await later(hass, clock, hours=22)
    assert tv.issue() is None


async def restart_tv(hass, hass_storage, tv) -> None:
    """Home Assistant restarts: the Repair goes inactive and memory is lost."""
    await flush(hass)
    tv.unload()
    registry = ir.async_get(hass)
    for key, issue in list(registry.issues.items()):
        if key[0] == DOMAIN and entry_id_of(key[1]) == tv.entry.entry_id:
            registry.issues[key] = dataclasses.replace(issue, active=False, data=None, translation_key=None)
    hass.data.pop(STORE_KEY)


async def test_a_restart_inside_the_hold_raises_the_repair_again(hass, hass_storage, clock, start):
    phone = Phone(hass)
    sender = await home(hass, start)
    tv = await Tv(hass, clock).load()
    tv.fail()
    await sender.async_scan()
    await scan_after(sender, clock, minutes=61)
    assert titles(phone) == [PROBLEM]
    tv.work()

    await restart_tv(hass, hass_storage, tv)
    assert hass_storage[STORE_KEY]["data"][tv.entry.entry_id]["rotation"]["succeeded"] is True
    sender = await restart(hass, sender, start)
    await tv.load()

    assert (tv.issue().active, tv.issue().data) == (True, None)
    await sender.async_scan()
    assert sender.problems() == []
    await later(hass, clock, hours=20)
    await sender.async_scan()
    await scan_after(sender, clock, minutes=20)
    assert titles(phone) == [PROBLEM]  # no second problem message and no "Solved" yet

    await later(hass, clock, hours=3)  # 24 hours after the failure; the success was before the restart
    assert tv.issue() is None
    await sender.async_scan()
    await scan_after(sender, clock, minutes=16)
    await scan_after(sender, clock, minutes=20)
    assert titles(phone) == [PROBLEM, "Solved"]


async def test_after_a_restart_the_hold_still_needs_a_success(hass, hass_storage, clock):
    tv = await Tv(hass, clock).load()
    tv.fail()
    await restart_tv(hass, hass_storage, tv)
    await later(hass, clock, hours=30)

    await tv.load()
    assert tv.issue().data is None  # old, and nobody was told
    tv.work()
    assert tv.issue() is None
    await flush(hass)
    assert hass_storage[STORE_KEY]["data"][tv.entry.entry_id] == {}


async def test_a_repair_whose_stored_fault_is_lost_is_held_from_the_start(hass, hass_storage, clock):
    tv = await Tv(hass, clock).load()
    tv.fail()
    await restart_tv(hass, hass_storage, tv)
    Path(hass.config.path(".storage", STORE_KEY)).unlink()

    await tv.load()
    assert tv.issue().data is None  # nobody knows how old the failure is
    tv.work()  # no fault was raised in this run
    assert tv.issue().active
    await later(hass, clock, hours=24)
    assert tv.issue() is None


async def test_a_stored_file_that_is_damaged_does_not_stop_a_tv(hass, hass_storage, clock):
    hass_storage[STORE_KEY] = {
        "version": 1,
        "key": STORE_KEY,
        "data": {"one": 7, "two": {"rotation": {"last_failure": "yesterday", "succeeded": True}, "other": {}}},
    }
    tv = await Tv(hass, clock).load()
    tv.fail()
    assert tv.issue() is not None


async def test_the_hold_timer_is_set_for_the_end_of_the_hold(hass, clock):
    tv = await Tv(hass, clock).load()
    tv.fail()
    tv.work()
    clock.forward(hours=24)  # the clock says that the hold is over

    async_fire_time_changed(hass, dt_util.utcnow() + dt_util.dt.timedelta(hours=23, minutes=59))
    await settle(hass)
    assert tv.issue() is not None
    async_fire_time_changed(hass, dt_util.utcnow() + dt_util.dt.timedelta(hours=24, seconds=2))
    await settle(hass)
    assert tv.issue() is None


# -- the phone ---------------------------------------------------------------


@pytest.mark.parametrize("restarted", [False, True], ids=["running", "restart"])
async def test_a_short_fault_sends_nothing(hass, hass_storage, clock, start, restarted):
    phone = Phone(hass)
    sender = await home(hass, start)
    tv = await Tv(hass, clock).load()
    tv.fail()  # 09:00
    await sender.async_scan()
    clock.forward(minutes=1)
    tv.work()
    await sender.async_scan()
    assert sender.problems() == []
    assert tv.issue().active  # the Repair stays through the hold

    if restarted:
        await scan_after(sender, clock, hours=2)
        await restart_tv(hass, hass_storage, tv)
        sender = await restart(hass, sender, start)
        await tv.load()
        assert tv.issue().data is None
        await sender.async_scan()
    await scan_after(sender, clock, hours=2)
    assert sender.problems() == []
    await scan_after(sender, clock, hours=12)

    await later(hass, clock, hours=12)
    assert tv.issue() is None
    await sender.async_scan()
    await scan_after(sender, clock, minutes=16)
    await scan_after(sender, clock, hours=25)
    assert phone.calls == []


@pytest.mark.parametrize("sent_before", [False, True], ids=["short", "ripened"])
async def test_only_a_new_fault_marks_a_held_repair_again(hass, clock, start, sent_before):
    """One new failure says nothing. Two in a row are a fault again."""
    phone = Phone(hass)
    sender = await home(hass, start)
    tv = await Tv(hass, clock).load()
    tv.fail()
    await sender.async_scan()
    if sent_before:
        await scan_after(sender, clock, minutes=61)
    tv.work()
    await sender.async_scan()
    await scan_after(sender, clock, hours=2)
    messages = [PROBLEM] if sent_before else []
    assert titles(phone) == messages

    tv.health.rotation(False)
    assert tv.issue().data is None
    await sender.async_scan()
    await scan_after(sender, clock, hours=2)
    assert sender.problems() == []
    assert titles(phone) == messages

    tv.health.rotation(False)
    assert parse_mark(tv.issue().data) is not None
    await sender.async_scan()

    assert len(sender.problems()) == 1
    assert titles(phone) == [PROBLEM]  # at once if it was never sent, else not again


async def test_one_failure_after_a_success_is_not_marked_by_a_restart(hass, hass_storage, clock):
    tv = await Tv(hass, clock).load()
    tv.fail()
    tv.work()
    tv.health.rotation(False)

    await restart_tv(hass, hass_storage, tv)
    await tv.load()

    assert tv.issue().data is None
    tv.health.rotation(False)  # the first of this run
    assert tv.issue().data is None
    tv.health.rotation(False)
    assert parse_mark(tv.issue().data) is not None


async def test_a_fault_stays_marked_when_a_reload_restarts_the_streak(hass, clock):
    tv = await Tv(hass, clock).load()
    tv.fail()
    tv.unload()
    await tv.load()

    tv.health.rotation(False)

    assert parse_mark(tv.issue().data) is not None


async def test_a_fault_still_failing_after_a_long_stop_is_not_sent_twice(hass, hass_storage, clock, start):
    """The mark stays, the sender remembers what it sent, and the reminder works."""
    phone = Phone(hass)
    sender = await home(hass, start)
    tv = await Tv(hass, clock).load()
    tv.fail()
    await sender.async_scan()
    await scan_after(sender, clock, minutes=61)
    await restart_tv(hass, hass_storage, tv)
    sender = await restart(hass, sender, start)
    clock.forward(days=2)

    await tv.load()
    assert parse_mark(tv.issue().data) is not None
    await sender.async_scan()
    await scan_after(sender, clock, minutes=61)
    assert titles(phone) == [PROBLEM]
    assert len(sender.problems()) == 1

    await scan_after(sender, clock, days=6)
    assert titles(phone) == [PROBLEM, f"Still not solved: {PROBLEM}"]


async def test_an_old_fault_that_was_never_sent_waits_for_a_new_failure(hass, hass_storage, clock, start):
    """Home Assistant stopped before the send point: the stored fault alone says nothing."""
    phone = Phone(hass)
    sender = await home(hass, start)
    tv = await Tv(hass, clock).load()
    tv.fail()
    await sender.async_scan()
    await restart_tv(hass, hass_storage, tv)
    sender = await restart(hass, sender, start)
    clock.forward(days=2)

    await tv.load()
    assert (tv.issue().active, tv.issue().data) == (True, None)
    await sender.async_scan()
    await scan_after(sender, clock, minutes=61)
    assert phone.calls == []
    assert sender.problems() == []

    tv.health.rotation(False)  # under the streak: the stored fault is still failing
    assert parse_mark(tv.issue().data) is not None
    await sender.async_scan()

    assert titles(phone) == [PROBLEM]  # the problem is old: no new 60 minutes


async def test_an_old_fault_that_was_sent_keeps_its_mark_and_is_solved(hass, hass_storage, clock, start):
    """A regression guard, not a proof of the fix: a told fault behaved so before it."""
    phone = Phone(hass)
    sender = await home(hass, start)
    tv = await Tv(hass, clock).load()
    tv.fail()
    await sender.async_scan()
    await scan_after(sender, clock, minutes=61)
    await restart_tv(hass, hass_storage, tv)
    sender = await restart(hass, sender, start)
    clock.forward(days=2)

    await tv.load()
    assert parse_mark(tv.issue().data) is not None
    await sender.async_scan()
    await scan_after(sender, clock, minutes=61)
    assert titles(phone) == [PROBLEM]

    tv.work()
    assert tv.issue() is None  # the hold is long over
    await sender.async_scan()
    await scan_after(sender, clock, minutes=16)
    await scan_after(sender, clock, hours=25)

    assert titles(phone) == [PROBLEM, "Solved"]


async def test_a_message_about_one_cause_does_not_mark_another_old_one(hass, hass_storage, clock, start):
    """The upload fault starts days later and Home Assistant stops before its message."""
    phone = Phone(hass)
    sender = await home(hass, start)
    tv = await Tv(hass, clock).load()
    tv.fail()
    await sender.async_scan()
    await scan_after(sender, clock, minutes=61)
    await scan_after(sender, clock, days=4)
    tv.health.upload("failed")
    tv.health.upload("failed")
    await sender.async_scan()
    await restart_tv(hass, hass_storage, tv)
    sender = await restart(hass, sender, start)
    clock.forward(days=2)

    await tv.load()
    assert parse_mark(tv.issue().data) is not None
    assert tv.issue("upload").data is None
    await sender.async_scan()
    await scan_after(sender, clock, minutes=16)
    assert titles(phone) == [PROBLEM]
    assert [problem["title"] for problem in sender.problems()] == [PROBLEM]

    tv.health.upload("failed")  # under the streak
    assert parse_mark(tv.issue("upload").data) is not None
    await sender.async_scan()

    assert titles(phone) == [PROBLEM, "Living room: trouble sending new art to the TV"]


@pytest.mark.parametrize("returns", [False, True], ids=["stays away", "returns at 30h"])
async def test_one_failure_inside_the_hold_keeps_one_message_and_one_solved(hass, clock, start, returns):
    """The new failure restarts the hold, so it lasts longer than the sender's 24 hours."""
    phone = Phone(hass)
    sender = await home(hass, start)
    tv = await Tv(hass, clock).load()
    tv.fail()  # 0h
    await sender.async_scan()
    await scan_after(sender, clock, minutes=61)
    tv.work()
    await sender.async_scan()
    await scan_after(sender, clock, hours=11)
    tv.health.rotation(False)  # 12h: not a fault, no mark
    await sender.async_scan()
    tv.work()
    await sender.async_scan()
    await scan_after(sender, clock, hours=14)  # more than 24h after the first success
    assert titles(phone) == [PROBLEM]

    if returns:
        await scan_after(sender, clock, hours=4)  # 30h
        tv.fail()
        await sender.async_scan()
        await scan_after(sender, clock, minutes=61)
        assert titles(phone) == [PROBLEM]
        tv.work()
        await sender.async_scan()
    await later(hass, clock, hours=24)
    assert tv.issue() is None
    await sender.async_scan()
    await scan_after(sender, clock, minutes=16)

    assert titles(phone) == [PROBLEM, "Solved"]


async def test_a_reload_during_a_long_fault_keeps_it(hass, clock, start):
    phone = Phone(hass)
    sender = await home(hass, start)
    tv = await Tv(hass, clock).load()
    tv.fail()  # 0h
    await sender.async_scan()
    await scan_after(sender, clock, minutes=61)
    await scan_after(sender, clock, hours=39)  # 40h: the last failure is old
    tv.unload()
    await tv.load()

    assert parse_mark(tv.issue().data) is not None
    await sender.async_scan()
    await scan_after(sender, clock, hours=30)  # 70h
    assert len(sender.problems()) == 1
    tv.work()
    assert tv.issue() is None
    await sender.async_scan()
    await scan_after(sender, clock, minutes=16)
    await scan_after(sender, clock, hours=2)  # 70h is at night: sent after 08:00

    assert titles(phone) == [PROBLEM, "Solved"]


async def test_a_recovered_fault_older_than_the_hold_is_gone_after_a_restart(hass, hass_storage, clock, start):
    phone = Phone(hass)
    sender = await home(hass, start)
    tv = await Tv(hass, clock).load()
    tv.fail()
    await sender.async_scan()
    tv.work()  # before the message
    await sender.async_scan()
    await restart_tv(hass, hass_storage, tv)
    sender = await restart(hass, sender, start)
    clock.forward(hours=25)

    await tv.load()
    assert tv.issue() is None
    await sender.async_scan()
    await scan_after(sender, clock, minutes=61)
    await scan_after(sender, clock, minutes=16)

    assert phone.calls == []
    assert sender.problems() == []


async def test_an_unreadable_repair_of_a_companion_is_still_forgotten(hass, hass_storage, clock, start):
    """Only the TV Repairs of this integration are kept, whatever an id looks like."""
    sender = await home(hass, start)
    companion(hass)
    mark(hass, OTHER, "tv_rotation_example", "downloads")
    await sender.async_scan()
    assert len((await stored(hass, hass_storage))["problems"]) == 1
    repair(hass, "tv_rotation_example", domain=OTHER)  # raised again without a mark
    await sender.async_scan()

    await scan_after(sender, clock, hours=25)

    assert (await stored(hass, hass_storage))["problems"] == {}


async def test_several_causes_of_one_tv_are_one_message_and_one_solved(hass, clock, start):
    phone = Phone(hass)
    sender = await home(hass, start)
    tv = await Tv(hass, clock).load()
    tv.fail()
    tv.health.upload("failed")
    tv.health.upload("failed")
    await sender.async_scan()
    await scan_after(sender, clock, minutes=61)
    assert len(phone.calls) == 1
    text = phone.calls[0]["title"] + phone.calls[0]["message"]
    assert PROBLEM in text
    assert "Living room: trouble sending new art to the TV" in text

    tv.work()
    await later(hass, clock, hours=24)
    assert tv.issue() is None
    await sender.async_scan()
    await scan_after(sender, clock, minutes=16)
    assert len(phone.calls) == 1  # the upload has not worked yet

    tv.health.upload("success")
    await sender.async_scan()
    await scan_after(sender, clock, minutes=16)
    assert titles(phone)[1:] == ["Solved"]


async def test_no_solved_while_the_tv_entry_is_not_loaded(hass, clock, start):
    phone = Phone(hass)
    sender = await home(hass, start)
    tv = await Tv(hass, clock).load()
    tv.fail()
    await sender.async_scan()
    await scan_after(sender, clock, minutes=61)
    tv.work()
    await later(hass, clock, hours=24)
    assert tv.issue() is None

    tv.unload()  # before the sender has confirmed the end
    await sender.async_scan()
    await scan_after(sender, clock, minutes=20)
    await scan_after(sender, clock, minutes=20)
    assert titles(phone) == [PROBLEM]

    tv.entry.mock_state(hass, ConfigEntryState.LOADED)
    await sender.async_scan()
    await scan_after(sender, clock, minutes=16)
    assert titles(phone) == [PROBLEM, "Solved"]


@pytest.mark.parametrize("role", ["primary", "client"])
async def test_a_fault_is_sent_after_60_minutes_and_solved_once(hass, clock, start, role):
    phone = Phone(hass)
    sender = await home(hass, start, role=role)
    tv = await Tv(hass, clock).load()
    tv.fail()
    await sender.async_scan()
    await scan_after(sender, clock, minutes=59)
    assert phone.calls == []

    await scan_after(sender, clock, minutes=2)
    assert titles(phone) == [PROBLEM]
    assert phone.calls[0]["message"].startswith("Frame Curator has had trouble changing the picture on Living room.")
    assert phone.tags[0].startswith("frame_curator_tv_")
    assert parse_mark(tv.issue().data) is not None

    tv.work()
    assert (tv.issue().active, tv.issue().data) == (True, None)  # held, no longer marked
    await sender.async_scan()
    assert sender.problems() == []  # the Problem sensor
    await scan_after(sender, clock, minutes=20)
    assert titles(phone) == [PROBLEM]  # not "Solved" before the hold ends

    await later(hass, clock, hours=24)
    assert tv.issue() is None
    await sender.async_scan()
    await scan_after(sender, clock, minutes=16)
    await scan_after(sender, clock, hours=1)
    assert titles(phone) == [PROBLEM, "Solved"]


async def test_two_tvs_on_one_day_give_two_messages(hass, clock, start):
    phone = Phone(hass)
    sender = await home(hass, start)
    first = await Tv(hass, clock).load()
    second = await Tv(hass, clock, title="Kitchen").load()
    first.fail()
    await sender.async_scan()
    await scan_after(sender, clock, minutes=61)
    second.fail()
    await sender.async_scan()
    await scan_after(sender, clock, minutes=61)

    assert titles(phone) == [PROBLEM, "Kitchen: trouble changing the picture"]
    assert phone.tags[0] != phone.tags[1]


@pytest.mark.parametrize("change", ["unload", "reload", "remove", "disable"])
async def test_no_false_solved_when_a_tv_entry_changes(hass, clock, start, change):
    phone = Phone(hass)
    sender = await home(hass, start)
    tv = await Tv(hass, clock).load()
    tv.fail()
    await sender.async_scan()
    await scan_after(sender, clock, minutes=61)
    assert titles(phone) == [PROBLEM]

    tv.unload()
    if change == "reload":
        await tv.load()
    elif change == "remove":
        await hass.config_entries.async_remove(tv.entry.entry_id)
        assert tv.issue() is None
    elif change == "disable":
        await hass.config_entries.async_set_disabled_by(tv.entry.entry_id, ConfigEntryDisabler.USER)
    await sender.async_scan()
    await scan_after(sender, clock, minutes=20)
    await scan_after(sender, clock, hours=24)

    # A TV that stays unloaded is reported as not started, but never as solved.
    assert titles(phone)[0] == PROBLEM
    assert "Solved" not in titles(phone)
    assert (tv.issue() is None) == (change == "remove")


async def test_removing_a_tv_entry_forgets_its_stored_fault(hass, hass_storage, clock):
    tv = await Tv(hass, clock).load()
    other = await Tv(hass, clock, title="Kitchen").load()
    tv.fail()
    other.fail()
    tv.unload()

    await hass.config_entries.async_remove(tv.entry.entry_id)

    assert list(hass_storage[STORE_KEY]["data"]) == [other.entry.entry_id]
    assert tv.issue() is None
    assert other.issue() is not None


async def test_switch_off_keeps_the_repair_and_other_messages(hass, clock, start):
    phone = Phone(hass)
    sender = await home(hass, start, switch=False)
    tv = await Tv(hass, clock).load()
    tv.fail()
    repair(hass, "export_failed")
    await sender.async_scan()
    await scan_after(sender, clock, minutes=61)

    assert titles(phone) == [title_of("export_failed")]
    assert tv.issue().active
    assert PROBLEM in [problem["title"] for problem in sender.problems()]  # the problem sensor


@pytest.mark.parametrize("role", ["primary", "client"])
async def test_switch_off_sends_no_tv_message_until_it_is_on(hass, clock, start, role):
    phone = Phone(hass)
    sender = await home(hass, start, role=role, switch=False)
    tv = await Tv(hass, clock).load()
    tv.fail()
    await sender.async_scan()
    await scan_after(sender, clock, minutes=61)
    assert phone.calls == []

    lib = next(e for e in hass.config_entries.async_entries(DOMAIN) if e.data.get("kind") == "library")
    hass.config_entries.async_update_entry(lib, options={**lib.options, CONF_NOTIFY_TV_FAULTS: True})
    await sender.async_scan()
    assert titles(phone) == [PROBLEM]


async def test_switched_off_after_the_message_sends_no_solved(hass, clock, start):
    phone = Phone(hass)
    sender = await home(hass, start)
    tv = await Tv(hass, clock).load()
    tv.fail()
    await sender.async_scan()
    await scan_after(sender, clock, minutes=61)
    lib = next(e for e in hass.config_entries.async_entries(DOMAIN) if e.data.get("kind") == "library")
    hass.config_entries.async_update_entry(lib, options={**lib.options, CONF_NOTIFY_TV_FAULTS: False})

    tv.work()
    await later(hass, clock, hours=24)
    await sender.async_scan()
    await scan_after(sender, clock, minutes=16)
    await scan_after(sender, clock, hours=25)

    assert titles(phone) == [PROBLEM]


async def test_switched_off_drops_the_retry_for_the_second_phone(hass, clock, start):
    phone = Phone(hass)
    second = Phone(hass, "second_example")
    second.failures = 1
    sender = await home(hass, start, phones=(PHONE, SECOND))
    tv = await Tv(hass, clock).load()
    tv.fail()
    await sender.async_scan()
    await scan_after(sender, clock, minutes=61)
    assert (len(phone.calls), len(second.calls)) == (1, 1)
    lib = next(e for e in hass.config_entries.async_entries(DOMAIN) if e.data.get("kind") == "library")
    hass.config_entries.async_update_entry(lib, options={**lib.options, CONF_NOTIFY_TV_FAULTS: False})

    await scan_after(sender, clock, minutes=6)
    await scan_after(sender, clock, hours=3)

    assert (len(phone.calls), len(second.calls)) == (1, 1)


async def test_a_client_home_retries_the_second_phone_for_a_tv_fault(hass, clock, start):
    phone = Phone(hass)
    second = Phone(hass, "second_example")
    second.failures = 1
    sender = await home(hass, start, role="client", phones=(PHONE, SECOND))
    tv = await Tv(hass, clock).load()
    tv.fail()
    await sender.async_scan()
    await scan_after(sender, clock, minutes=61)
    assert (len(phone.calls), len(second.calls)) == (1, 1)

    await scan_after(sender, clock, minutes=6)

    assert (len(phone.calls), len(second.calls)) == (1, 2)
    assert second.calls[1] == phone.calls[0]


async def test_a_fault_that_comes_and_goes_is_one_message(hass, clock, start):
    """20 minutes bad and 40 minutes good for two days: one message and no "Solved"."""
    phone = Phone(hass)
    sender = await home(hass, start)
    tv = await Tv(hass, clock).load()
    for _ in range(48):
        tv.fail()
        await sender.async_scan()
        await scan_after(sender, clock, minutes=20)
        tv.work()
        await sender.async_scan()
        await scan_after(sender, clock, minutes=40)

    assert titles(phone) == [PROBLEM]


# -- the real entry setup ----------------------------------------------------


async def test_frame_setup_reports_outcomes_and_remove_deletes_the_repair(hass, tmp_path):
    frame = entry(hass, state=ConfigEntryState.NOT_LOADED, data={"host": "frame.local", "token": "SAVED"})
    client = _client()
    client.health = FrameHealth()
    tried = []

    async def fail_during_the_first_connection():
        tried.append(True)
        client.health.rotation(False)
        raise OSError("asleep")

    client.async_connect_and_pair.side_effect = fail_during_the_first_connection
    issue_id = f"tv_rotation_{frame.entry_id}"
    p = _setup_patches(hass, tmp_path, client)
    with p[0], p[1], p[2], p[3], p[4], p[5]:
        assert await api_init.async_setup_entry(hass, frame)
        await _until(lambda: len(tried) >= 2)
        assert ir.async_get(hass).async_get_issue(DOMAIN, issue_id) is not None
        with patch.object(hass.config_entries, "async_unload_platforms", AsyncMock(return_value=True)):
            assert await api_init.async_unload_entry(hass, frame)
        await frame._async_process_on_unload(hass)
        assert client.health.on_outcome is None
        assert ir.async_get(hass).async_get_issue(DOMAIN, issue_id) is not None

        await api_init.async_remove_entry(hass, frame)

    assert ir.async_get(hass).async_get_issue(DOMAIN, issue_id) is None


async def test_upload_timeouts_of_the_real_client_raise_the_repair(hass, clock, caplog):
    """The client's own outcomes reach the registry, on the loop."""
    tv = await Tv(hass, clock).load()
    client = api.SamsungFrameClient(hass, "frame.local")
    tv.repairs.stop()
    tv.repairs = await async_start_tv_repairs(
        hass, tv.entry, client.health, told=partial(has_told, hass), now=clock
    )

    with patch.dict(sys.modules, {"samsungtvws": _fake_samsungtvws(_UploadArt(upload_error=TimeoutError("hung")))}):
        for _ in range(2):
            with pytest.raises(api.UploadTimeoutError):
                await client.async_upload_image(_jpeg(), select=False)

    assert tv.issue("upload") is not None
    assert "Could not record a TV outcome" not in caplog.text


# -- texts -------------------------------------------------------------------


@pytest.mark.parametrize("path", ["strings.json", "translations/en.json", "translations/de.json"])
def test_repair_texts(path):
    issues = json.loads((COMPONENT / path).read_text(encoding="utf-8"))["issues"]
    for cause in CAUSES:
        texts = issues[f"tv_{cause}"]
        first = texts["description"].split("\n\n")[0]
        assert "{name}" in texts["title"]
        assert len(first) <= 280  # leaves room for a long name in the 300 of a message
