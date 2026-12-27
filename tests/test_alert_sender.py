"""The sender of problem messages: registry scan, texts, saved state, phones."""
import asyncio
import dataclasses
import json
import logging
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from zoneinfo import ZoneInfo

import pytest
from homeassistant.config_entries import ConfigEntryDisabler, ConfigEntryState
from homeassistant.const import EVENT_HOMEASSISTANT_FINAL_WRITE, EVENT_HOMEASSISTANT_STARTED
from homeassistant.core import CoreState, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.storage import get_internal_store_manager
from homeassistant.util import dt as dt_util

from custom_components.frame_curator import alert_sender, async_setup
from custom_components.frame_curator.alert_sender import (
    ALERT_SENDER_KEY,
    ISSUE_NOTIFY_ACTION_MISSING,
    OWN_REPAIRS,
    PHOTOS_BODY,
    PHOTOS_TITLE,
    REAUTH_TITLE,
    SIGNAL_ALERTS_UPDATED,
    STORE_KEY,
    TEST_BODY,
    TEST_TITLE,
    AlertSender,
    async_setup_alert_sender,
)
from custom_components.frame_curator.alerts import ALERT_DOMAINS_KEY, FIXED_BODY, AlertEngine, Seen, load_state
from custom_components.frame_curator.const import (
    CONF_NOTIFY_ACTIONS,
    CONF_NOTIFY_PHOTO_TAGS,
    CONF_NOTIFY_PHOTOS,
    CONF_NOTIFY_QUIET_END,
    CONF_NOTIFY_QUIET_HOURS,
    CONF_NOTIFY_QUIET_START,
    DOMAIN,
)
from tests.ha_helpers import MockConfigEntry, async_fire_time_changed

OTHER = "companion_example"
PHONE = "notify.phone_example"
SECOND = "notify.second_example"
GONE = "notify.gone_example"
ZONE = ZoneInfo("Europe/Berlin")
STRINGS = Path(__file__).parents[1] / "custom_components" / "frame_curator" / "strings.json"


def title_of(translation_key: str) -> str:
    return json.loads(STRINGS.read_text(encoding="utf-8"))["issues"][translation_key]["title"]


class Clock:
    """A wall clock a test sets and moves; starts at 09:00 local time."""

    def __init__(self):
        self.at("2026-05-04T09:00")

    def __call__(self) -> datetime:
        return self.now

    def at(self, local: str) -> None:
        self.now = datetime.fromisoformat(local).replace(tzinfo=ZONE).astimezone(UTC)

    def forward(self, **kwargs) -> None:
        self.now += timedelta(**kwargs)


class Phone:
    """A notify action that records its calls and can fail or hang."""

    def __init__(self, hass, name="phone_example"):
        self.calls: list[dict] = []
        self.failures = 0  # how many of the next calls raise
        self.hang = False
        self.on_call = None
        hass.services.async_register("notify", name, self._handle)

    async def _handle(self, call):
        self.calls.append(dict(call.data))
        if self.on_call:
            self.on_call()
        if self.hang:
            await asyncio.Event().wait()
        if self.failures:
            self.failures -= 1
            raise HomeAssistantError("secret-token-in-error-text")

    @property
    def tags(self):
        return [call["data"]["tag"] for call in self.calls]


@pytest.fixture
async def clock(hass):
    await hass.config.async_set_time_zone("Europe/Berlin")
    return Clock()


@pytest.fixture
async def senders(hass):
    """The senders a test made, stopped at its end."""
    made: list[AlertSender] = []
    yield made
    for sender in made:
        sender.async_stop()
    # Entries have no real integration behind them: do not unload them.
    for entry in hass.config_entries.async_entries():
        if entry.state is not ConfigEntryState.NOT_LOADED:
            entry.mock_state(hass, ConfigEntryState.NOT_LOADED)


@pytest.fixture
def start(hass, clock, senders):
    """Start a sender whose start time is past the grace.

    Without ``triggers`` the sender scans only when the test calls
    ``async_scan``, so one call is exactly one scan.
    """

    async def _start(*, triggers: bool = False) -> AlertSender:
        sender = AlertSender(hass, now=clock)
        if not triggers:
            sender._schedule_scan = callback(lambda *_: None)
        senders.append(sender)
        await sender.async_start()
        started(sender, clock)
        await settle(hass)
        return sender

    return _start


def started(sender, clock) -> None:
    sender.started_at = clock.now - timedelta(minutes=16)


async def settle(hass) -> None:
    await asyncio.wait_for(hass.async_block_till_done(wait_background_tasks=True), 10)


async def flush(hass) -> None:
    """Write the delayed save of the Store, as Home Assistant does at a stop."""
    hass.bus.async_fire(EVENT_HOMEASSISTANT_FINAL_WRITE)
    await settle(hass)


async def restart(hass, sender, start) -> AlertSender:
    await flush(hass)
    sender.async_stop()
    hass.data.pop(ALERT_DOMAINS_KEY, None)
    return await start()


async def stored(hass, hass_storage) -> dict:
    await flush(hass)
    return hass_storage[STORE_KEY]["data"]


def entry(hass, domain=DOMAIN, *, state=ConfigEntryState.LOADED, **kwargs) -> MockConfigEntry:
    mock = MockConfigEntry(domain=domain, **kwargs)
    mock.add_to_hass(hass)
    mock.mock_state(hass, state)
    return mock


def library(hass, role="primary", actions=(PHONE,)) -> MockConfigEntry:
    return entry(hass, data={"kind": "library", "role": role}, options={CONF_NOTIFY_ACTIONS: list(actions)})


def companion(hass, *, registered=True, state=ConfigEntryState.LOADED) -> MockConfigEntry:
    mock = entry(hass, OTHER, state=state)
    if registered:
        hass.data.setdefault(ALERT_DOMAINS_KEY, set()).add(OTHER)
    return mock


def mark(hass, domain, issue_id, group, after=0, **kwargs) -> None:
    ir.async_create_issue(
        hass,
        domain,
        issue_id,
        is_fixable=False,
        is_persistent=True,
        severity=ir.IssueSeverity.WARNING,
        translation_key=issue_id,
        data={"frame_curator_alert": 1, "after_minutes": after, "group": group},
        **kwargs,
    )


def repair(hass, issue_id, translation_key=None, domain=DOMAIN, placeholders=None) -> None:
    """A Repair without a mark, as the integration raises its own."""
    ir.async_create_issue(
        hass,
        domain,
        issue_id,
        is_fixable=False,
        severity=ir.IssueSeverity.WARNING,
        translation_key=translation_key or issue_id,
        translation_placeholders=placeholders,
    )


def delete(hass, issue_id, domain=DOMAIN) -> None:
    ir.async_delete_issue(hass, domain, issue_id)


def missing_issue(hass):
    return ir.async_get(hass).async_get_issue(DOMAIN, ISSUE_NOTIFY_ACTION_MISSING)


async def scan_after(sender, clock, **kwargs) -> None:
    clock.forward(**kwargs)
    await sender.async_scan()


# --- which Repairs count ----------------------------------------------------


async def test_unknown_domain_is_ignored(hass, hass_storage, start):
    library(hass)
    companion(hass, registered=False)
    phone = Phone(hass)
    sender = await start()
    mark(hass, OTHER, "downloads_failed", "downloads")

    await sender.async_scan()
    await sender.async_scan()

    assert phone.calls == []
    data = await stored(hass, hass_storage)
    assert data["problems"] == {}
    assert data["domains"] == []


async def test_registered_domain_is_sent(hass, start):
    library(hass)
    companion(hass)
    phone = Phone(hass)
    sender = await start()
    mark(hass, OTHER, "downloads_failed", "downloads")

    await sender.async_scan()

    assert phone.calls == [
        {
            "title": "downloads_failed",
            "message": FIXED_BODY,
            "data": {"tag": "frame_curator_downloads", "url": "/config/repairs", "clickAction": "/config/repairs"},
        }
    ]
    assert sender.problems()[0]["group"] == "downloads"


@pytest.mark.parametrize("role", ["primary", "client"])
async def test_own_domain_mark_is_sent_in_both_roles(hass, start, role):
    library(hass, role)
    phone = Phone(hass)
    sender = await start()
    mark(hass, DOMAIN, "key_refused", "key_refused")

    await sender.async_scan()

    assert phone.tags == ["frame_curator_key_refused"]


async def test_saved_domain_survives_restart(hass, start):
    library(hass)
    companion(hass)
    phone = Phone(hass)
    sender = await start()
    mark(hass, OTHER, "downloads_failed", "downloads")
    await sender.async_scan()

    sender = await restart(hass, sender, start)  # nothing registers this time
    mark(hass, OTHER, "publish_failed", "publish")
    await sender.async_scan()

    assert phone.tags == ["frame_curator_downloads", "frame_curator_publish"]


async def test_saved_domain_without_config_entry_is_forgotten(hass, hass_storage, start):
    library(hass)
    other = companion(hass)
    phone = Phone(hass)
    sender = await start()
    mark(hass, OTHER, "downloads_failed", "downloads")
    await sender.async_scan()
    assert (await stored(hass, hass_storage))["domains"] == [OTHER]

    await hass.config_entries.async_remove(other.entry_id)
    await sender.async_scan()
    assert (await stored(hass, hass_storage))["domains"] == []

    sender = await restart(hass, sender, start)
    mark(hass, OTHER, "publish_failed", "publish")
    await sender.async_scan()
    assert phone.tags == ["frame_curator_downloads"]


async def test_own_repairs_watched_on_primary_after_60_minutes(hass, clock, start):
    library(hass)
    phone = Phone(hass)
    sender = await start()
    repair(hass, "import_hold", placeholders={"details": "Imports wait."})

    await sender.async_scan()
    await scan_after(sender, clock, minutes=59)
    assert phone.calls == []

    await scan_after(sender, clock, minutes=1)
    assert [(c["title"], c["message"]) for c in phone.calls] == [(title_of("import_hold"), FIXED_BODY)]


def test_own_repair_table_matches_the_contract():
    assert OWN_REPAIRS == {
        ("import_hold", "import_hold"): "import_hold",
        ("overlapping_folders", "overlapping_folders"): "overlapping_folders",
        ("bulk_delete_blocked", "bulk_delete_blocked"): "bulk_delete_blocked",
        ("export_shrank", "export_shrank"): "export_shrank",
        ("export_unreadable", "export_unreadable"): "export_unreadable",
        ("library_unreadable", "library_unreadable"): "storage",
        ("cache_not_writable", "cache_not_writable"): "storage",
        ("export_failed", "export_failed"): "storage",
    }


async def test_storage_repairs_share_one_message(hass, clock, start):
    library(hass)
    phone = Phone(hass)
    sender = await start()
    repair(hass, "library_unreadable", placeholders={"path": "/x", "reason": "y"})
    repair(hass, "export_failed", placeholders={"path": "/x", "error": "y"})

    await sender.async_scan()
    await scan_after(sender, clock, minutes=60)
    await sender.async_scan()

    assert phone.tags == ["frame_curator_storage"]


async def test_own_repairs_not_watched_on_client(hass, clock, start):
    library(hass, "client")
    phone = Phone(hass)
    sender = await start()
    repair(hass, "cache_not_writable", placeholders={"path": "/x"})

    await sender.async_scan()
    await scan_after(sender, clock, hours=2)

    assert phone.calls == []
    assert sender.problems() == []


async def test_purge_repair_is_never_sent(hass, clock, start):
    library(hass)
    phone = Phone(hass)
    sender = await start()
    repair(hass, "bulk_delete_blocked", "bulk_delete_blocked_purge")

    await sender.async_scan()
    await scan_after(sender, clock, hours=2)

    assert phone.calls == []
    assert sender.problems() == []


def tv_entry(hass, **kwargs) -> MockConfigEntry:
    kwargs.setdefault("title", "Living room")
    return entry(hass, data={"kind": "frame"}, **kwargs)


def reauth_id(entry_id: str) -> str:
    return f"config_entry_reauth_{DOMAIN}_{entry_id}"


def reauth(hass, issue_id: str) -> None:
    repair(hass, issue_id, "config_entry_reauth", domain="homeassistant")


async def test_reauth_repair_matched_exactly(hass, clock, start):
    library(hass, "client")
    frame = tv_entry(hass)
    phone = Phone(hass)
    sender = await start()
    reauth(hass, reauth_id(frame.entry_id))

    await sender.async_scan()
    await scan_after(sender, clock, minutes=60)

    assert len(phone.calls) == 1
    assert phone.calls[0]["title"] == REAUTH_TITLE
    assert "Living room" in phone.calls[0]["message"]
    assert phone.tags == [f"frame_curator_reauth_{frame.entry_id.lower()}"]


async def test_reauth_of_unknown_entry_or_other_domain_ignored(hass, clock, start):
    library(hass, "client")
    tv_entry(hass)
    other = companion(hass)
    phone = Phone(hass)
    sender = await start()
    reauth(hass, reauth_id("nope"))
    reauth(hass, f"config_entry_reauth_{OTHER}_{other.entry_id}")

    await sender.async_scan()
    await scan_after(sender, clock, minutes=60)

    assert phone.calls == []
    assert sender.problems() == []


async def test_reauth_solved_only_when_that_tv_entry_is_loaded_again(hass, clock, start):
    library(hass)
    frame = tv_entry(hass)
    frame.runtime_data = SimpleNamespace(client=SimpleNamespace(tv_ready=True))
    phone = Phone(hass)
    sender = await start()
    reauth(hass, reauth_id(frame.entry_id))
    await sender.async_scan()
    await scan_after(sender, clock, minutes=60)

    delete(hass, reauth_id(frame.entry_id), "homeassistant")
    frame.mock_state(hass, ConfigEntryState.SETUP_RETRY)
    await sender.async_scan()
    await scan_after(sender, clock, minutes=20)
    assert len(phone.calls) == 1

    frame.mock_state(hass, ConfigEntryState.LOADED)
    await sender.async_scan()
    await scan_after(sender, clock, minutes=16)
    assert [c["title"] for c in phone.calls] == [REAUTH_TITLE, "Solved"]


async def test_client_gets_only_client_groups(hass, start):
    library(hass, "client")
    companion(hass)
    phone = Phone(hass)
    sender = await start()
    for group in ("downloads", "publish", "update_needed"):
        mark(hass, OTHER, f"{group}_failed", group)

    await sender.async_scan()

    assert phone.tags == ["frame_curator_update_needed"]
    assert [p["group"] for p in sender.problems()] == ["update_needed"]


# --- texts ------------------------------------------------------------------


def translations(monkeypatch, issue_id, title, description):
    prefix = f"component.{OTHER}.issues.{issue_id}"
    texts = {f"{prefix}.title": title, f"{prefix}.description": description}
    monkeypatch.setattr(alert_sender.translation, "async_get_translations", AsyncMock(return_value=texts))


async def test_marked_repair_uses_title_and_first_paragraph(hass, start, monkeypatch):
    library(hass)
    companion(hass)
    phone = Phone(hass)
    translations(monkeypatch, "share_broken", "Sharing stopped", "Do {what}.\n\nDetails.")
    sender = await start()
    mark(hass, OTHER, "share_broken", "publish", translation_placeholders={"what": "this"})

    await sender.async_scan()

    assert [(c["title"], c["message"]) for c in phone.calls] == [("Sharing stopped", "Do this.")]


@pytest.mark.parametrize(
    ("description", "message"),
    [
        ("Do {what} for {who}.", "Do this for {who}."),
        ("A { stray brace about {what}.", "A { stray brace about {what}."),
        ("See {what.name} and {0}.", "See {what.name} and {0}."),
    ],
)
async def test_placeholders_that_cannot_be_filled_stay(hass, start, monkeypatch, description, message):
    library(hass)
    companion(hass)
    phone = Phone(hass)
    translations(monkeypatch, "share_broken", "Sharing {what}", description)
    sender = await start()
    mark(hass, OTHER, "share_broken", "publish", translation_placeholders={"what": "this"})

    await sender.async_scan()

    assert [(c["title"], c["message"]) for c in phone.calls] == [("Sharing this", message)]


async def test_translation_failure_falls_back_to_the_fixed_text(hass, start, monkeypatch, caplog):
    library(hass)
    companion(hass)
    phone = Phone(hass)
    monkeypatch.setattr(
        alert_sender.translation, "async_get_translations", AsyncMock(side_effect=RuntimeError("broken file"))
    )
    sender = await start()
    mark(hass, OTHER, "share_broken", "publish")

    await sender.async_scan()

    assert [(c["title"], c["message"]) for c in phone.calls] == [("share_broken", FIXED_BODY)]
    assert "Could not load the Repair texts" in caplog.text


# --- phones -----------------------------------------------------------------


async def test_no_phone_chosen_sends_nothing(hass, start):
    library(hass, actions=())
    companion(hass)
    phone = Phone(hass)
    sender = await start()
    mark(hass, OTHER, "downloads_failed", "downloads")

    await sender.async_scan()

    assert phone.calls == []
    assert len(sender.problems()) == 1
    assert missing_issue(hass) is None


async def test_chosen_phones_are_read_at_every_scan(hass, start):
    lib = library(hass, actions=())
    companion(hass)
    phone = Phone(hass)
    sender = await start()
    mark(hass, OTHER, "downloads_failed", "downloads")
    await sender.async_scan()

    hass.config_entries.async_update_entry(lib, options={CONF_NOTIFY_ACTIONS: [PHONE]})
    await sender.async_scan()

    assert len(phone.calls) == 1


async def test_failed_send_is_retried_and_others_not_repeated(hass, clock, start):
    library(hass, actions=(PHONE, SECOND))
    companion(hass)
    phone, second = Phone(hass), Phone(hass, "second_example")
    second.failures = 1
    sender = await start()
    mark(hass, OTHER, "downloads_failed", "downloads")

    await sender.async_scan()
    assert (len(phone.calls), len(second.calls)) == (1, 1)
    await scan_after(sender, clock, minutes=5)
    assert (len(phone.calls), len(second.calls)) == (1, 2)
    assert second.calls[1] == second.calls[0]
    await scan_after(sender, clock, minutes=30)
    assert (len(phone.calls), len(second.calls)) == (1, 2)


async def test_send_errors_are_logged_once_without_their_text(hass, clock, start, caplog):
    library(hass)
    companion(hass)
    phone = Phone(hass)
    phone.failures = 99
    sender = await start()
    mark(hass, OTHER, "downloads_failed", "downloads")

    await sender.async_scan()
    await scan_after(sender, clock, minutes=5)
    await scan_after(sender, clock, minutes=30)
    assert len(phone.calls) == 3

    warnings = [r for r in caplog.records if r.name == alert_sender.__name__ and r.levelno == logging.WARNING]
    assert len(warnings) == 1
    assert PHONE in warnings[0].getMessage()
    assert "secret-token" not in caplog.text


async def test_only_phone_is_missing_then_comes_back(hass, hass_storage, start):
    library(hass)
    companion(hass)
    sender = await start()
    mark(hass, OTHER, "downloads_failed", "downloads")

    await sender.async_scan()
    assert (await stored(hass, hass_storage))["groups"]["downloads"]["sent_at"] is None

    phone = Phone(hass)
    await sender.async_scan()
    await sender.async_scan()
    assert len(phone.calls) == 1
    assert (await stored(hass, hass_storage))["groups"]["downloads"]["sent_at"]


@pytest.mark.parametrize("how", ["unticked", "owner_removed"])
async def test_retry_dropped_when_the_phone_is_unticked_or_the_problem_forgotten(hass, clock, start, how):
    lib = library(hass, actions=(PHONE, SECOND))
    other = companion(hass)
    phone, second = Phone(hass), Phone(hass, "second_example")
    second.failures = 99
    sender = await start()
    issue_id = f"share_example_{other.entry_id}"
    mark(hass, OTHER, issue_id, "publish")
    await sender.async_scan()
    assert len(second.calls) == 1

    if how == "unticked":
        hass.config_entries.async_update_entry(lib, options={CONF_NOTIFY_ACTIONS: [PHONE]})
    else:
        await hass.config_entries.async_remove(other.entry_id)
        delete(hass, issue_id, OTHER)
    await scan_after(sender, clock, minutes=5)
    await scan_after(sender, clock, minutes=30)

    assert (len(phone.calls), len(second.calls)) == (1, 1)


async def test_retry_stops_after_three_tries_and_on_a_newer_message(hass, clock, start, caplog):
    library(hass, actions=(PHONE, SECOND))
    companion(hass)
    phone, second = Phone(hass), Phone(hass, "second_example")
    second.failures = 999
    sender = await start()
    mark(hass, OTHER, "downloads_failed", "downloads")
    await sender.async_scan()

    for wait, calls in ((4, 1), (1, 2), (29, 2), (1, 3), (119, 3), (1, 4)):
        await scan_after(sender, clock, minutes=wait)
        assert len(second.calls) == calls
    await scan_after(sender, clock, hours=2)
    assert (len(phone.calls), len(second.calls)) == (1, 4)
    assert caplog.text.count("Gave up") == 1

    mark(hass, OTHER, "publish_failed", "publish")
    await sender.async_scan()  # the problem message for "publish" waits for the second phone
    delete(hass, "publish_failed", OTHER)
    await sender.async_scan()
    await scan_after(sender, clock, minutes=16)
    assert phone.calls[-1]["title"] == "Solved"

    second.calls.clear()
    await scan_after(sender, clock, minutes=5)
    await scan_after(sender, clock, minutes=30)
    assert [c["title"] for c in second.calls] == ["Solved", "Solved"]


async def test_retry_waits_for_the_end_of_quiet_hours(hass, clock, start):
    library(hass, actions=(PHONE, SECOND))
    companion(hass)
    Phone(hass)
    second = Phone(hass, "second_example")
    second.failures = 1
    sender = await start()
    mark(hass, OTHER, "downloads_failed", "downloads")
    await sender.async_scan()

    clock.at("2026-05-04T23:00")
    await sender.async_scan()
    assert len(second.calls) == 1

    clock.at("2026-05-05T08:00")
    await sender.async_scan()
    assert len(second.calls) == 2


async def test_missing_action_raises_repair_and_others_still_send(hass, start):
    library(hass, actions=(PHONE, GONE))
    companion(hass)
    phone = Phone(hass)
    sender = await start()
    mark(hass, OTHER, "downloads_failed", "downloads")

    await sender.async_scan()

    assert len(phone.calls) == 1
    issue = missing_issue(hass)
    assert issue.translation_placeholders == {"actions": GONE}
    assert issue.translation_key == ISSUE_NOTIFY_ACTION_MISSING
    assert (issue.is_fixable, issue.is_persistent, issue.data) == (False, False, None)
    assert issue.severity == ir.IssueSeverity.WARNING

    Phone(hass, "gone_example")
    await sender.async_scan()
    assert missing_issue(hass) is None


async def test_stored_actions_that_are_not_notify_actions_count_as_missing(hass, start):
    library(hass, actions=(PHONE, 5, "light.example", None, {"a": 1}, "notify."))
    companion(hass)
    phone = Phone(hass)
    sender = await start()
    mark(hass, OTHER, "downloads_failed", "downloads")

    await sender.async_scan()

    assert len(phone.calls) == 1
    assert missing_issue(hass).translation_placeholders == {"actions": "5, light.example, None, {'a': 1}, notify."}


@pytest.mark.parametrize("value", [None, 7, "light.example"])
async def test_an_option_that_is_not_a_list_does_not_raise(hass, start, value):
    entry(hass, data={"kind": "library", "role": "primary"}, options={CONF_NOTIFY_ACTIONS: value})
    companion(hass)
    sender = await start()
    mark(hass, OTHER, "downloads_failed", "downloads")

    await sender.async_scan()

    assert len(sender.problems()) == 1
    assert (missing_issue(hass) is None) == (value is None)


async def test_nothing_before_startup_grace(hass, clock, start):
    library(hass, actions=(PHONE, GONE))
    companion(hass)
    phone = Phone(hass)
    sender = await start()
    sender.started_at = clock.now - timedelta(minutes=5)
    mark(hass, OTHER, "downloads_failed", "downloads")

    await sender.async_scan()

    assert phone.calls == []
    assert missing_issue(hass) is None
    assert len(sender.problems()) == 1


async def test_hanging_phone_counts_as_sent(hass, hass_storage, clock, start, monkeypatch, caplog):
    monkeypatch.setattr(alert_sender, "NOTIFY_TIMEOUT_SECONDS", 0.05)
    library(hass, actions=(PHONE, SECOND))
    companion(hass)
    phone = Phone(hass)
    phone.hang = True
    second = Phone(hass, "second_example")
    second.failures = 1
    sender = await start()
    mark(hass, OTHER, "downloads_failed", "downloads")

    await asyncio.wait_for(sender.async_scan(), 5)
    assert (await stored(hass, hass_storage))["groups"]["downloads"]["sent_at"]
    assert caplog.text.count("it is not known whether the message arrived") == 1

    for wait in (5, 30, 120, 24 * 60):
        await asyncio.wait_for(scan_after(sender, clock, minutes=wait), 5)

    assert len(phone.calls) == 1  # it may have arrived: never again
    assert len(second.calls) == 2  # this one failed for sure


async def test_a_timeout_inside_the_action_is_a_failure(hass, hass_storage, clock, start):
    library(hass)
    companion(hass)
    calls = []

    async def times_out(call):
        calls.append(call)
        raise TimeoutError

    hass.services.async_register("notify", "phone_example", times_out)
    sender = await start()
    mark(hass, OTHER, "downloads_failed", "downloads")

    await sender.async_scan()
    assert (await stored(hass, hass_storage))["groups"]["downloads"]["sent_at"] is None
    await scan_after(sender, clock, minutes=5)

    assert len(calls) == 2


async def test_send_test_message_reports_a_hanging_phone(hass, start, monkeypatch):
    monkeypatch.setattr(alert_sender, "NOTIFY_TIMEOUT_SECONDS", 0.05)
    Phone(hass).hang = True
    sender = await start()

    assert await asyncio.wait_for(sender.async_send_test([PHONE]), 5) == [PHONE]


# --- nobody got it ----------------------------------------------------------


async def failing(hass, start, **phone_kwargs):
    """A sender whose only phone raises, with one problem that is due."""
    lib = library(hass)
    companion(hass)
    phone = Phone(hass)
    phone.failures = 10_000
    sender = await start()
    mark(hass, OTHER, "downloads_failed", "downloads")
    return lib, phone, sender


async def test_a_message_nobody_got_waits_longer_each_time(hass, clock, start):
    """``notify.notify`` can reach phones and then raise: not every 5 minutes."""
    _lib, phone, sender = await failing(hass, start)
    began, called_at = clock.now, []
    phone.on_call = lambda: called_at.append(clock.now - began)

    for _ in range(12 * 48):  # two days of 5-minute scans
        await sender.async_scan()
        clock.forward(minutes=5)

    assert called_at == [
        timedelta(),
        timedelta(minutes=5),
        timedelta(minutes=35),
        timedelta(hours=2, minutes=35),
        timedelta(hours=26, minutes=35),
    ]


async def test_the_gaps_allow_for_a_timer_that_is_a_moment_early(hass, clock, start):
    _lib, phone, sender = await failing(hass, start)
    await sender.async_scan()

    await scan_after(sender, clock, minutes=4, seconds=59)

    assert len(phone.calls) == 2


async def test_a_try_that_falls_at_night_waits_for_the_morning(hass, clock, start):
    _lib, phone, sender = await failing(hass, start)
    clock.at("2026-05-04T21:58")
    await sender.async_scan()

    await scan_after(sender, clock, minutes=5)
    await scan_after(sender, clock, hours=9, minutes=56)  # 07:59
    assert len(phone.calls) == 1
    await scan_after(sender, clock, minutes=1)

    assert len(phone.calls) == 2


async def waited_long(sender, clock) -> None:
    """Three failed tries: the next one is 2 hours away."""
    await sender.async_scan()
    await scan_after(sender, clock, minutes=5)
    await scan_after(sender, clock, minutes=30)


async def test_a_new_problem_in_the_group_is_tried_at_once(hass, clock, start):
    _lib, phone, sender = await failing(hass, start)
    await waited_long(sender, clock)

    mark(hass, OTHER, "downloads_stopped", "downloads")
    await sender.async_scan()
    assert len(phone.calls) == 4

    await scan_after(sender, clock, minutes=5)
    assert len(phone.calls) == 5  # the waits start again


async def test_a_problem_that_comes_and_goes_does_not_reset_the_waits_twice(hass, clock, start):
    _lib, phone, sender = await failing(hass, start)
    await waited_long(sender, clock)

    for _ in range(3):
        mark(hass, OTHER, "downloads_stopped", "downloads")
        await sender.async_scan()
        delete(hass, "downloads_stopped", OTHER)
        await sender.async_scan()

    assert len(phone.calls) == 4  # once, when it was new


async def test_a_changing_text_of_the_same_problem_keeps_the_waits(hass, clock, start, monkeypatch):
    library(hass)
    companion(hass)
    phone = Phone(hass)
    phone.failures = 10_000
    translations(monkeypatch, "share_broken", "Sharing stopped", "Tried {count} times.")
    sender = await start()

    for count in range(12):  # one hour
        mark(hass, OTHER, "share_broken", "publish", translation_placeholders={"count": str(count)})
        await sender.async_scan()
        clock.forward(minutes=5)

    assert [c["message"] for c in phone.calls] == ["Tried 0 times.", "Tried 1 times.", "Tried 7 times."]


async def test_changed_phones_are_tried_at_once(hass, clock, start):
    lib, phone, sender = await failing(hass, start)
    second = Phone(hass, "second_example")
    await waited_long(sender, clock)

    hass.config_entries.async_update_entry(lib, options={CONF_NOTIFY_ACTIONS: [PHONE, SECOND]})
    await sender.async_scan()

    assert (len(phone.calls), len(second.calls)) == (4, 1)


async def test_a_problem_that_ended_and_came_back_is_tried_at_once(hass, clock, start):
    _lib, phone, sender = await failing(hass, start)
    await waited_long(sender, clock)

    delete(hass, "downloads_failed", OTHER)
    await sender.async_scan()
    await scan_after(sender, clock, minutes=16)  # over: the group is gone
    mark(hass, OTHER, "downloads_failed", "downloads")
    await sender.async_scan()

    assert len(phone.calls) == 4


async def test_delivery_is_recorded_before_the_next_phone_answers(hass, start, monkeypatch):
    monkeypatch.setattr(alert_sender, "NOTIFY_TIMEOUT_SECONDS", 0.05)
    library(hass, actions=(PHONE, SECOND))
    companion(hass)
    Phone(hass)
    second = Phone(hass, "second_example")
    second.hang = True
    sender = await start()
    seen = []
    second.on_call = lambda: seen.append(sender._engine.state["groups"]["downloads"]["sent_at"])
    mark(hass, OTHER, "downloads_failed", "downloads")

    await asyncio.wait_for(sender.async_scan(), 5)

    assert seen[0] is not None


async def test_a_later_error_does_not_lose_what_was_sent(hass, hass_storage, start, monkeypatch, caplog):
    library(hass)
    companion(hass)
    phone = Phone(hass)
    sender = await start()
    delivered = sender._engine.delivered

    def fail_for_publish(group, kind, now):
        if group == "publish":
            raise RuntimeError("unexpected")
        delivered(group, kind, now)

    monkeypatch.setattr(sender._engine, "delivered", fail_for_publish)
    mark(hass, OTHER, "downloads_failed", "downloads")
    mark(hass, OTHER, "publish_failed", "publish")

    await sender.async_scan()

    assert "Could not check the problems" in caplog.text
    assert len(phone.calls) == 2
    groups = (await stored(hass, hass_storage))["groups"]
    assert groups["downloads"]["sent_at"]
    assert groups["publish"]["sent_at"] is None


async def test_send_test_message(hass, clock, start):
    library(hass)
    phone = Phone(hass)
    sender = await start()
    clock.at("2026-05-04T23:00")

    failed = await sender.async_send_test([PHONE, GONE])

    assert failed == [GONE]
    assert [(c["title"], c["message"]) for c in phone.calls] == [(TEST_TITLE, TEST_BODY)]


async def test_send_test_message_reports_a_failing_phone(hass, start):
    phone = Phone(hass)
    phone.failures = 1
    sender = await start()

    assert await sender.async_send_test([PHONE, "light.example"]) == [PHONE, "light.example"]


# --- the end of a problem ---------------------------------------------------


async def send_import_hold(hass, clock, sender) -> None:
    repair(hass, "import_hold", placeholders={"details": "Imports wait."})
    await sender.async_scan()
    await scan_after(sender, clock, minutes=60)


async def test_client_restart_with_inactive_repair_sends_no_solved(hass, hass_storage, clock, start):
    library(hass, "client")
    phone = Phone(hass)
    sender = await start()
    mark(hass, DOMAIN, "key_refused", "key_refused")
    await sender.async_scan()

    # As the registry loads a Repair that is not persistent: inactive, no data.
    registry = ir.async_get(hass)
    key = (DOMAIN, "key_refused")
    registry.issues[key] = dataclasses.replace(registry.issues[key], active=False, data=None, translation_key=None)
    sender = await restart(hass, sender, start)
    await sender.async_scan()
    await scan_after(sender, clock, minutes=20)

    assert len(phone.calls) == 1
    assert f"{DOMAIN}|key_refused" in (await stored(hass, hass_storage))["problems"]


async def _import_hold_is_solved(hass, clock, start, tv_state):
    library(hass)
    tv_entry(hass, **tv_state)
    phone = Phone(hass)
    sender = await start()
    await send_import_hold(hass, clock, sender)

    delete(hass, "import_hold")
    await sender.async_scan()
    await scan_after(sender, clock, minutes=16)

    # A TV that stays down also gets its own "did not start" message; not this one.
    about_import = [c["title"] for c in phone.calls if c["data"]["tag"] == "frame_curator_import_hold"]
    assert about_import == [title_of("import_hold"), "Solved"]


async def test_ignored_tv_entry_does_not_block_solved(hass, clock, start):
    await _import_hold_is_solved(
        hass, clock, start, {"source": "ignore", "state": ConfigEntryState.NOT_LOADED}
    )


async def test_tv_entry_in_retry_does_not_block_solved(hass, clock, start):
    await _import_hold_is_solved(hass, clock, start, {"state": ConfigEntryState.SETUP_RETRY})


async def test_role_change_to_client_sends_no_solved(hass, hass_storage, clock, start):
    lib = library(hass)
    phone = Phone(hass)
    sender = await start()
    repair(hass, "export_failed", placeholders={"path": "/x", "error": "y"})
    await send_import_hold(hass, clock, sender)
    assert len(phone.calls) == 2

    delete(hass, "export_failed")
    clock.at("2026-05-04T22:30")
    await sender.async_scan()
    await scan_after(sender, clock, minutes=16)  # "Solved" now waits for 08:00
    hass.config_entries.async_update_entry(lib, data={"kind": "library", "role": "client"})
    await sender.async_scan()
    clock.at("2026-05-05T09:00")
    await sender.async_scan()
    await scan_after(sender, clock, minutes=20)

    assert len(phone.calls) == 2
    data = await stored(hass, hass_storage)
    assert (data["problems"], data["groups"]) == ({}, {})


async def test_role_change_to_client_drops_a_waiting_retry(hass, clock, start):
    lib = library(hass, actions=(PHONE, SECOND))
    Phone(hass)
    second = Phone(hass, "second_example")
    sender = await start()
    await send_import_hold(hass, clock, sender)
    delete(hass, "import_hold")
    second.failures = 99
    await sender.async_scan()
    await scan_after(sender, clock, minutes=16)  # "Solved" failed on the second phone
    calls = len(second.calls)

    hass.config_entries.async_update_entry(lib, data={"kind": "library", "role": "client"})
    await sender.async_scan()
    await scan_after(sender, clock, minutes=5)

    assert len(second.calls) == calls


async def companion_pair(hass, clock, start):
    """Two companion entries and a sent problem of the first one."""
    library(hass)
    first, other = companion(hass), companion(hass)
    phone = Phone(hass)
    sender = await start()
    issue_id = f"share_example_{first.entry_id}"
    mark(hass, OTHER, issue_id, "publish")
    await sender.async_scan()
    assert len(phone.calls) == 1
    return sender, phone, first, other, issue_id


async def test_removed_companion_entry_sends_no_solved(hass, clock, start):
    sender, phone, first, _other, issue_id = await companion_pair(hass, clock, start)

    await hass.config_entries.async_remove(first.entry_id)
    delete(hass, issue_id, OTHER)
    await sender.async_scan()
    await scan_after(sender, clock, minutes=20)

    assert len(phone.calls) == 1
    assert sender.problems() == []


async def test_saved_owner_survives_restart(hass, hass_storage, clock, start):
    sender, phone, first, _other, issue_id = await companion_pair(hass, clock, start)
    assert (await stored(hass, hass_storage))["owners"] == {f"{OTHER}|{issue_id}": first.entry_id}

    sender = await restart(hass, sender, start)
    await hass.config_entries.async_remove(first.entry_id)
    delete(hass, issue_id, OTHER)
    await sender.async_scan()
    await scan_after(sender, clock, minutes=20)

    assert len(phone.calls) == 1
    assert (await stored(hass, hass_storage))["owners"] == {}


async def test_companion_problem_without_a_named_entry_waits_for_a_loaded_one(hass, clock, start):
    library(hass)
    other = companion(hass)
    phone = Phone(hass)
    sender = await start()
    mark(hass, OTHER, "share_broken", "publish")
    await sender.async_scan()

    delete(hass, "share_broken", OTHER)
    other.mock_state(hass, ConfigEntryState.SETUP_RETRY)
    await sender.async_scan()
    await scan_after(sender, clock, minutes=20)
    assert len(phone.calls) == 1

    other.mock_state(hass, ConfigEntryState.LOADED)
    await sender.async_scan()
    await scan_after(sender, clock, minutes=16)
    assert [c["title"] for c in phone.calls] == ["share_broken", "Solved"]


async def test_an_ignored_companion_entry_does_not_count(hass, hass_storage, clock, start):
    library(hass)
    other = companion(hass)
    entry(hass, OTHER, source="ignore", state=ConfigEntryState.NOT_LOADED)
    phone = Phone(hass)
    sender = await start()
    mark(hass, OTHER, "share_broken", "publish")
    await sender.async_scan()

    await hass.config_entries.async_remove(other.entry_id)
    delete(hass, "share_broken", OTHER)
    await sender.async_scan()
    await scan_after(sender, clock, minutes=20)

    assert len(phone.calls) == 1
    data = await stored(hass, hass_storage)
    assert (data["problems"], data["groups"], data["domains"]) == ({}, {}, [])


async def test_reauth_of_an_ignored_entry_is_ignored(hass, clock, start):
    library(hass)
    ignored = tv_entry(hass, source="ignore", state=ConfigEntryState.NOT_LOADED)
    phone = Phone(hass)
    sender = await start()
    reauth(hass, reauth_id(ignored.entry_id))

    await sender.async_scan()
    await scan_after(sender, clock, minutes=60)

    assert phone.calls == []
    assert sender.problems() == []


async def test_no_library_entry_clears_the_state(hass, hass_storage, start):
    lib = library(hass)
    other = companion(hass)
    phone = Phone(hass)
    sender = await start()
    mark(hass, OTHER, f"share_example_{other.entry_id}", "publish")
    await sender.async_scan()

    await hass.config_entries.async_remove(lib.entry_id)
    await sender.async_scan()

    assert len(phone.calls) == 1
    data = await stored(hass, hass_storage)
    assert (data["problems"], data["groups"], data["owners"]) == ({}, {}, {})


# --- saved state ------------------------------------------------------------


async def test_sent_group_not_resent_after_restart(hass, clock, start):
    library(hass)
    companion(hass)
    phone = Phone(hass)
    sender = await start()
    mark(hass, OTHER, "downloads_failed", "downloads")
    await sender.async_scan()

    sender = await restart(hass, sender, start)
    await sender.async_scan()
    await scan_after(sender, clock, minutes=20)

    assert len(phone.calls) == 1


def count_saves(sender, monkeypatch) -> MagicMock:
    saves = MagicMock(wraps=sender._store.async_delay_save)
    monkeypatch.setattr(sender._store, "async_delay_save", saves)
    return saves


async def test_the_state_is_saved_only_when_it_changed(hass, hass_storage, start, monkeypatch):
    library(hass)
    companion(hass)
    phone = Phone(hass)
    sender = await start()
    await sender.async_scan()
    saves = count_saves(sender, monkeypatch)

    await sender.async_scan()
    await sender.async_scan()
    assert saves.call_count == 0

    mark(hass, OTHER, "downloads_failed", "downloads")
    await sender.async_scan()

    assert len(phone.calls) == 1
    assert saves.call_count == 1  # once, by the send
    assert (await stored(hass, hass_storage))["groups"]["downloads"]["sent_at"]


async def test_loaded_state_is_not_saved_again_until_it_changes(hass, start, monkeypatch):
    library(hass)
    companion(hass)
    Phone(hass)
    sender = await start()
    mark(hass, OTHER, "downloads_failed", "downloads")
    await sender.async_scan()

    sender = await restart(hass, sender, start)
    hass.data.setdefault(ALERT_DOMAINS_KEY, set()).add(OTHER)
    saves = count_saves(sender, monkeypatch)
    await sender.async_scan()

    assert saves.call_count == 0


def stored_file(data, version=1) -> dict:
    return {"version": version, "minor_version": 1, "key": STORE_KEY, "data": data}


RECORD = {
    "first_seen": "2026-05-01T00:00:00+00:00",
    "told": False,
    "group": "downloads",
    "after_minutes": 0,
    "title": "t",
    "body": "b",
    "ignored": False,
    "present": True,
    "inactive_since": None,
    "absent_since": None,
}


@pytest.mark.parametrize(
    "content",
    [
        stored_file(["not", "a", "dict"]),
        stored_file({"problems": [], "groups": {}}),
        stored_file({"problems": {"a|b": {"group": 1}}, "groups": {}}),
        stored_file({"problems": {"a|b": {**RECORD, "first_seen": "yesterday"}}, "groups": {}}),
        stored_file({"problems": {"a|b": {**RECORD, "first_seen": "2026-05-01T00:00:00"}}, "groups": {}}),
        stored_file({"problems": {}, "groups": {"downloads": {"sent_at": 5}}}),
        stored_file({"problems": {}, "groups": {}, "domains": 3}),
        stored_file({"problems": {}, "groups": {}, "owners": ["x"]}),
        stored_file({"problems": {"no_bar": RECORD}, "groups": {}}),
        stored_file({"problems": {}, "groups": {}}, version=99),
        {"data": {}},
    ],
)
async def test_unusable_stored_state_starts_empty(hass, hass_storage, start, caplog, content):
    library(hass)
    companion(hass)
    phone = Phone(hass)
    hass_storage[STORE_KEY] = content
    get_internal_store_manager(hass).async_invalidate(STORE_KEY)  # written behind HA's back

    sender = await start()
    assert "Starting with an empty state for problem messages" in caplog.text
    assert sender.problems() == []
    mark(hass, OTHER, "downloads_failed", "downloads")
    await sender.async_scan()

    assert len(phone.calls) == 1


async def test_every_state_the_engine_writes_loads_again(hass):
    engine = AlertEngine()
    at = datetime(2026, 5, 4, 9, 0, tzinfo=UTC)
    seen = {"a|b": Seen("a|b", True, "g", 0, "t", "x", False)}

    def step(minutes, items):
        now = at + timedelta(minutes=minutes)
        return engine.step(
            now=now, quiet=False, started_at=at - timedelta(hours=1), seen=items,
            owner=lambda _key: "loaded", can_send=True,
        )

    def loads():
        assert load_state(json.loads(json.dumps(engine.state))) == engine.state

    step(0, seen)
    loads()  # a message is pending
    engine.delivered("g", "problem", at)
    step(10, {"a|b": Seen("a|b", False, None, None, "", "", False)})
    loads()  # the Repair is inactive
    step(20, {})
    loads()  # the Repair is absent
    step(40, {})
    loads()  # "Solved" is due
    assert engine.state["groups"]["g"]["ended_keys"]


# --- triggers, start and stop -----------------------------------------------


def count_scans(sender, monkeypatch) -> list:
    scans: list = []
    scan = sender.async_scan

    async def counted():
        scans.append(1)
        await scan()

    monkeypatch.setattr(sender, "async_scan", counted)
    return scans


async def test_registry_event_triggers_a_scan(hass, start):
    library(hass)
    phone = Phone(hass)
    await start(triggers=True)
    mark(hass, DOMAIN, "key_refused", "key_refused")

    await settle(hass)

    assert phone.tags == ["frame_curator_key_refused"]


async def test_five_minute_timer_triggers_a_scan(hass, clock, start):
    library(hass)
    phone = Phone(hass)
    await start(triggers=True)
    mark(hass, DOMAIN, "key_refused", "key_refused", after=3)
    await settle(hass)
    assert phone.calls == []

    clock.forward(minutes=5)
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(minutes=5))
    await settle(hass)

    assert len(phone.calls) == 1


async def test_start_scans_and_scans_again_when_ha_has_started(hass, clock, senders, monkeypatch):
    library(hass)
    phone = Phone(hass)
    mark(hass, DOMAIN, "key_refused", "key_refused")
    hass.set_state(CoreState.starting)
    sender = AlertSender(hass, now=clock)
    senders.append(sender)
    scans = count_scans(sender, monkeypatch)

    await sender.async_start()
    await settle(hass)
    assert (len(scans), sender.started_at) == (1, None)
    assert len(sender.problems()) == 1  # recorded at once, nothing sent

    hass.set_state(CoreState.running)
    hass.bus.async_fire(EVENT_HOMEASSISTANT_STARTED)
    await settle(hass)

    assert (len(scans), sender.started_at) == (2, clock.now)
    assert phone.calls == []


async def test_many_events_lead_to_one_follow_up_scan(hass, start, monkeypatch):
    library(hass)
    phone = Phone(hass)
    sender = await start(triggers=True)
    scans = count_scans(sender, monkeypatch)
    sent, release = asyncio.Event(), asyncio.Event()

    async def slow(action, data):
        sent.set()
        await release.wait()

    monkeypatch.setattr(sender, "_send", slow)
    mark(hass, DOMAIN, "key_refused", "key_refused")
    await asyncio.wait_for(sent.wait(), 5)
    for number in range(10):
        mark(hass, DOMAIN, f"other_{number}", "key_refused")
    release.set()
    await settle(hass)

    assert len(scans) == 2
    assert phone.calls == []


async def test_events_at_once_lead_to_one_scan(hass, start, monkeypatch):
    library(hass)
    Phone(hass)
    sender = await start(triggers=True)
    scans = count_scans(sender, monkeypatch)

    for number in range(10):
        mark(hass, DOMAIN, f"other_{number}", "key_refused", after=60)
    await settle(hass)

    assert len(scans) == 1


async def test_the_missing_action_repair_does_not_loop(hass, start, monkeypatch):
    library(hass, actions=(GONE,))
    sender = await start(triggers=True)
    scans = count_scans(sender, monkeypatch)
    mark(hass, DOMAIN, "key_refused", "key_refused")

    await settle(hass)

    assert missing_issue(hass) is not None
    assert len(scans) <= 2


async def test_a_failed_scan_is_logged_and_the_next_one_works(hass, start, monkeypatch, caplog):
    library(hass)
    phone = Phone(hass)
    sender = await start(triggers=True)
    step, broken = sender._engine.step, [True]

    def fail_once(**kwargs):
        if broken.pop() if broken else False:
            raise RuntimeError("unexpected")
        return step(**kwargs)

    monkeypatch.setattr(sender._engine, "step", fail_once)
    mark(hass, DOMAIN, "key_refused", "key_refused")
    await settle(hass)
    assert "Could not check the problems" in caplog.text
    assert phone.calls == []

    mark(hass, DOMAIN, "other", "key_refused")
    await settle(hass)
    assert len(phone.calls) == 1


async def test_every_scan_signals_an_update(hass, start):
    sender = await start()
    updates = []
    async_dispatcher_connect(hass, SIGNAL_ALERTS_UPDATED, callback(lambda: updates.append(1)))

    await sender.async_scan()
    await hass.async_block_till_done()

    assert updates == [1]


@pytest.mark.parametrize("how", ["async_stop", "ha_stopping"])
async def test_a_stopped_sender_does_not_scan(hass, start, monkeypatch, how):
    library(hass)
    sender = await start(triggers=True)
    scans = count_scans(sender, monkeypatch)

    if how == "async_stop":
        sender.async_stop()
    else:
        hass.set_state(CoreState.stopping)
    mark(hass, DOMAIN, "key_refused", "key_refused")
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(minutes=5))
    await settle(hass)

    assert scans == []


async def test_stopping_cancels_a_running_scan(hass, start, monkeypatch):
    library(hass)
    sender = await start(triggers=True)
    sending = asyncio.Event()

    async def hang(action, data):
        sending.set()
        await asyncio.Event().wait()

    Phone(hass)
    monkeypatch.setattr(sender, "_send", hang)
    mark(hass, DOMAIN, "key_refused", "key_refused")
    await asyncio.wait_for(sending.wait(), 5)

    sender.async_stop()

    await settle(hass)


async def test_no_scan_outlives_home_assistant(hass, start, monkeypatch):
    library(hass)
    sender = await start(triggers=True)
    sending = asyncio.Event()

    async def hang(action, data):
        sending.set()
        await asyncio.Event().wait()

    Phone(hass)
    monkeypatch.setattr(sender, "_send", hang)
    mark(hass, DOMAIN, "key_refused", "key_refused")
    await asyncio.wait_for(sending.wait(), 5)

    await asyncio.wait_for(hass.async_stop(force=True), 10)

    assert sender._task.done()


async def test_setup_alert_sender_does_not_wait_for_a_scan(hass, senders, monkeypatch):
    async def never(self):
        await asyncio.Event().wait()

    monkeypatch.setattr(AlertSender, "async_scan", never)

    sender = await asyncio.wait_for(async_setup_alert_sender(hass), 5)
    senders.append(sender)

    assert hass.data[DOMAIN][ALERT_SENDER_KEY] is sender


async def test_integration_setup_starts_the_sender(hass, senders):
    hass.http = MagicMock(async_register_static_paths=AsyncMock())
    assert await async_setup(hass, {})

    sender = hass.data[DOMAIN][ALERT_SENDER_KEY]
    senders.append(sender)
    assert isinstance(sender, AlertSender)


# --- not solved, only hidden or renamed -------------------------------------


@pytest.mark.parametrize("change", ["other_key", "no_mark", "bad_mark"])
async def test_an_open_problem_that_no_longer_counts_is_not_solved(hass, clock, start, change):
    """"Purge database" raises ``bulk_delete_blocked`` again, with another key."""
    library(hass)
    phone = Phone(hass)
    sender = await start()
    if change == "other_key":
        repair(hass, "bulk_delete_blocked", placeholders={"count": "9"})
    else:
        mark(hass, DOMAIN, "bulk_delete_blocked", "bulk_delete_blocked")
    await sender.async_scan()
    await scan_after(sender, clock, minutes=60)
    assert len(phone.calls) == 1

    if change == "other_key":
        repair(hass, "bulk_delete_blocked", "bulk_delete_blocked_purge", placeholders={"count": "9"})
    else:
        delete(hass, "bulk_delete_blocked")
        data = None if change == "no_mark" else {"frame_curator_alert": 99}
        ir.async_create_issue(
            hass, DOMAIN, "bulk_delete_blocked", is_fixable=False, severity=ir.IssueSeverity.WARNING,
            translation_key="something_else", data=data,
        )
    await sender.async_scan()
    await scan_after(sender, clock, minutes=20)

    assert len(phone.calls) == 1
    delete(hass, "bulk_delete_blocked")  # now it is solved
    await sender.async_scan()
    await scan_after(sender, clock, minutes=16)
    assert [c["title"] for c in phone.calls][1:] == ["Solved"]


@pytest.mark.parametrize("owner", ["tv_reauth", "companion_named", "companion_only", "issue_entry"])
async def test_a_disabled_entry_is_forgotten_without_a_message(hass, clock, start, owner):
    """Home Assistant keeps the Repair of a disabled entry and only hides it."""
    library(hass)
    if owner == "tv_reauth":
        mock = tv_entry(hass)
        reauth(hass, reauth_id(mock.entry_id))
    elif owner == "companion_named":
        companion(hass)  # a second, enabled entry of the same integration
        mock = companion(hass)
        mark(hass, OTHER, f"downloads_failed_{mock.entry_id}", "downloads", after=30)
    elif owner == "companion_only":
        mock = companion(hass)
        mark(hass, OTHER, "downloads_failed", "downloads", after=30)
    else:
        mock = companion(hass)
        companion(hass)
        mark(hass, OTHER, "downloads_failed", "downloads", after=30, config_entry_id=mock.entry_id)
    phone = Phone(hass)
    sender = await start()
    await sender.async_scan()
    assert len(sender.problems()) == 1

    await hass.config_entries.async_set_disabled_by(mock.entry_id, ConfigEntryDisabler.USER)
    await sender.async_scan()
    assert sender.problems() == []
    await scan_after(sender, clock, minutes=120)

    assert phone.calls == []


async def test_disabling_a_told_companion_sends_no_solved(hass, clock, start):
    library(hass)
    mock = companion(hass)
    phone = Phone(hass)
    sender = await start()
    mark(hass, OTHER, "downloads_failed", "downloads")
    await sender.async_scan()

    await hass.config_entries.async_set_disabled_by(mock.entry_id, ConfigEntryDisabler.USER)
    await sender.async_scan()
    await scan_after(sender, clock, minutes=20)

    assert len(phone.calls) == 1


# --- one bad domain or clock ------------------------------------------------


async def test_a_domain_home_assistant_cannot_look_up_does_not_stop_the_messages(hass, clock, start, caplog):
    """``async_get_integration`` raises ValueError for a domain with a dot."""
    library(hass)
    companion(hass)
    hass.data[ALERT_DOMAINS_KEY].add("bad.domain")
    phone = Phone(hass)
    sender = await start()
    mark(hass, OTHER, "downloads_failed", "downloads")

    await sender.async_scan()
    await scan_after(sender, clock, minutes=5)

    assert len(phone.calls) == 1
    assert "Could not check the problems" not in caplog.text
    warnings = [r for r in caplog.records if r.levelno >= logging.WARNING and "bad.domain" in r.getMessage()]
    # ours only: Home Assistant is not asked for its texts, so it says nothing
    assert len(warnings) == 1
    assert "bad.domain" not in sender._not_started._removed


async def test_a_clock_set_back_does_not_stop_the_tries(hass, clock, start):
    _lib, phone, sender = await failing(hass, start)
    await waited_long(sender, clock)

    clock.forward(days=-3)
    started(sender, clock)
    await sender.async_scan()

    assert len(phone.calls) == 4


async def test_a_restart_with_a_clock_behind_sends_nothing_again(hass, hass_storage, clock, start):
    library(hass)
    companion(hass)
    phone = Phone(hass)
    sender = await start()
    mark(hass, OTHER, "downloads_failed", "downloads")
    await sender.async_scan()
    before = deepcopy(await stored(hass, hass_storage))
    real = clock.now + timedelta(minutes=10)

    clock.forward(days=-30)
    sender = await restart(hass, sender, start)
    sender.started_at = None  # Home Assistant is still starting
    await sender.async_scan()
    sender.started_at = clock.now
    await scan_after(sender, clock, minutes=5)
    clock.now = real  # the clock is corrected
    await sender.async_scan()

    assert len(phone.calls) == 1
    assert await stored(hass, hass_storage) == before


async def test_a_phone_that_comes_back_is_tried_at_once(hass, clock, start):
    _lib, phone, sender = await failing(hass, start)
    await sender.async_scan()
    await scan_after(sender, clock, minutes=5)
    assert len(phone.calls) == 2

    hass.services.async_remove("notify", "phone_example")
    await scan_after(sender, clock, minutes=5)
    back = Phone(hass)
    await scan_after(sender, clock, minutes=5)

    assert len(back.calls) == 1


# --- a disabled library -----------------------------------------------------


def library_repair(hass, kind: str) -> None:
    if kind == "own":
        repair(hass, "import_hold")
    else:
        mark(hass, DOMAIN, "key_refused", "key_refused")


@pytest.mark.parametrize("kind", ["own", "marked"])
@pytest.mark.parametrize("told", [False, True])
async def test_a_disabled_library_sends_nothing_about_itself(hass, clock, start, kind, told):
    lib = library(hass)
    phone = Phone(hass)
    sender = await start()
    library_repair(hass, kind)
    await sender.async_scan()
    if told:
        await scan_after(sender, clock, minutes=60)
    before = len(phone.calls)

    await hass.config_entries.async_set_disabled_by(lib.entry_id, ConfigEntryDisabler.USER)
    await sender.async_scan()
    assert sender.problems() == []
    await scan_after(sender, clock, minutes=120)
    await scan_after(sender, clock, days=8)

    assert len(phone.calls) == before


async def test_an_entry_that_did_not_start_keeps_its_own_rule(hass, clock, start):
    """Its Repair belongs to the named entry, not to the (disabled) library."""
    lib = library(hass)
    frame = tv_entry(hass, state=ConfigEntryState.SETUP_ERROR)
    phone = Phone(hass)
    sender = await start()
    await hass.config_entries.async_set_disabled_by(lib.entry_id, ConfigEntryDisabler.USER)
    mark(hass, DOMAIN, f"entry_not_started_{frame.entry_id}", "setup")

    await sender.async_scan()

    assert len(phone.calls) == 1


# --- a clock that was ahead at the start ------------------------------------


async def test_a_start_time_ahead_of_the_clock_does_not_hold_the_messages(hass, clock, start):
    library(hass)
    companion(hass)
    phone = Phone(hass)
    sender = await start()
    sender.started_at = clock.now  # taken from a clock that was 3 days ahead
    clock.forward(days=-3)
    mark(hass, OTHER, "downloads_failed", "downloads")

    await sender.async_scan()
    assert (sender.started_at, len(phone.calls)) == (clock.now, 0)  # the grace starts again
    await scan_after(sender, clock, minutes=15)

    assert len(phone.calls) == 1


# --- problems that take turns -----------------------------------------------


async def test_problems_that_take_turns_reset_the_waits_once_each(hass, clock, start):
    _lib, phone, sender = await failing(hass, start)  # "downloads_failed" is marked
    began, called_at = clock.now, []
    phone.on_call = lambda: called_at.append((clock.now - began) // timedelta(minutes=1))
    names = ("downloads_failed", "downloads_stopped")

    for number in range(24):  # two hours of 5-minute scans
        delete(hass, names[(number + 1) % 2], OTHER)
        mark(hass, OTHER, names[number % 2], "downloads")
        await sender.async_scan()
        clock.forward(minutes=5)

    # each problem is tried at once when it is new; then the waits run on
    assert called_at == [0, 5, 10, 40]


# --- a waiting retry and what is true now -----------------------------------


def titles_of(phone) -> list[str]:
    return [call["title"] for call in phone.calls]


async def two_phones(hass, start):
    library(hass, actions=(PHONE, SECOND))
    companion(hass)
    phone, second = Phone(hass), Phone(hass, "second_example")
    return phone, second, await start()


async def solved_that_one_phone_missed(hass, clock, sender, second) -> None:
    mark(hass, OTHER, "downloads_failed", "downloads")
    await sender.async_scan()
    delete(hass, "downloads_failed", OTHER)
    await sender.async_scan()
    second.failures = 1
    await scan_after(sender, clock, minutes=16)
    assert titles_of(second) == ["downloads_failed", "Solved"]


async def test_a_solved_that_failed_is_tried_again(hass, clock, start):
    _phone, second, sender = await two_phones(hass, start)
    await solved_that_one_phone_missed(hass, clock, sender, second)

    await scan_after(sender, clock, minutes=5)

    assert titles_of(second) == ["downloads_failed", "Solved", "Solved"]


@pytest.mark.parametrize("back", ["downloads_failed", "downloads_stopped"])
async def test_no_solved_is_retried_when_the_group_has_a_problem_again(hass, clock, start, back):
    phone, second, sender = await two_phones(hass, start)
    await solved_that_one_phone_missed(hass, clock, sender, second)

    mark(hass, OTHER, back, "downloads", after=60)
    await scan_after(sender, clock, minutes=5)
    assert titles_of(second) == ["downloads_failed", "Solved"]  # only the try that failed
    await scan_after(sender, clock, minutes=60)

    assert titles_of(second) == ["downloads_failed", "Solved", back]
    assert titles_of(phone) == ["downloads_failed", "Solved", back]


async def problem_that_one_phone_missed(hass, clock, sender, second) -> None:
    clock.at("2026-05-04T21:58")
    second.failures = 1
    mark(hass, OTHER, "downloads_failed", "downloads")
    await sender.async_scan()
    assert titles_of(second) == ["downloads_failed"]


async def ends_in_the_night(hass, clock, sender) -> None:
    delete(hass, "downloads_failed", OTHER)
    await scan_after(sender, clock, minutes=5)  # 22:03
    await scan_after(sender, clock, minutes=16)


async def test_no_problem_message_after_a_night_in_which_it_ended(hass, clock, start):
    phone, second, sender = await two_phones(hass, start)
    await problem_that_one_phone_missed(hass, clock, sender, second)
    await ends_in_the_night(hass, clock, sender)

    clock.at("2026-05-05T08:00")
    await sender.async_scan()
    await scan_after(sender, clock, hours=3)

    assert titles_of(second) == ["downloads_failed", "Solved"]
    assert titles_of(phone) == ["downloads_failed", "Solved"]


async def test_no_problem_retry_while_the_solved_for_it_is_held(hass, clock, start):
    """A grace holds "Solved" but not the retries, as after a clock set back."""
    phone, second, sender = await two_phones(hass, start)
    await problem_that_one_phone_missed(hass, clock, sender, second)
    await ends_in_the_night(hass, clock, sender)

    clock.at("2026-05-05T08:00")
    sender.started_at = clock.now
    await sender.async_scan()
    assert titles_of(second) == ["downloads_failed"]
    await scan_after(sender, clock, minutes=16)

    assert titles_of(second) == ["downloads_failed", "Solved"]


async def test_a_problem_retry_goes_on_until_the_end_is_confirmed(hass, clock, start):
    _phone, second, sender = await two_phones(hass, start)
    second.failures = 1
    mark(hass, OTHER, "downloads_failed", "downloads")
    await sender.async_scan()
    delete(hass, "downloads_failed", OTHER)

    await scan_after(sender, clock, minutes=5)

    assert titles_of(second) == ["downloads_failed", "downloads_failed"]


# --- a retry that is not true for now waits ---------------------------------


async def test_a_problem_retry_waits_and_goes_out_when_the_same_problem_is_back(hass, clock, start):
    phone, second, sender = await two_phones(hass, start)
    await problem_that_one_phone_missed(hass, clock, sender, second)
    await ends_in_the_night(hass, clock, sender)  # "Solved" waits for the morning

    clock.at("2026-05-04T23:00")
    mark(hass, OTHER, "downloads_failed", "downloads")  # the same episode goes on
    await sender.async_scan()
    clock.at("2026-05-05T08:00")
    await sender.async_scan()

    assert titles_of(second) == ["downloads_failed", "downloads_failed"]
    assert titles_of(phone) == ["downloads_failed"]


async def test_a_solved_retry_waits_while_another_problem_of_the_group_comes_and_goes(hass, clock, start):
    phone, second, sender = await two_phones(hass, start)
    await solved_that_one_phone_missed(hass, clock, sender, second)
    mark(hass, OTHER, "downloads_stopped", "downloads", after=600)
    await sender.async_scan()
    for _ in range(3):  # held: this uses up no try
        await scan_after(sender, clock, hours=2)
    assert titles_of(second) == ["downloads_failed", "Solved"]

    delete(hass, "downloads_stopped", OTHER)
    await sender.async_scan()
    second.failures = 2
    await scan_after(sender, clock, minutes=16)
    await scan_after(sender, clock, minutes=30)
    await scan_after(sender, clock, hours=2)

    assert titles_of(second) == ["downloads_failed", "Solved", "Solved", "Solved", "Solved"]
    assert titles_of(phone) == ["downloads_failed", "Solved"]


async def test_a_phone_that_was_away_gets_the_newer_message_not_the_old_one(hass, clock, start):
    phone, second, sender = await two_phones(hass, start)
    await solved_that_one_phone_missed(hass, clock, sender, second)
    hass.services.async_remove("notify", "second_example")
    mark(hass, OTHER, "downloads_stopped", "downloads")
    await sender.async_scan()
    delete(hass, "downloads_stopped", OTHER)
    await sender.async_scan()
    await scan_after(sender, clock, minutes=16)
    assert titles_of(phone) == ["downloads_failed", "Solved", "downloads_stopped", "Solved"]

    back = Phone(hass, "second_example")
    await scan_after(sender, clock, minutes=5)

    assert [c["message"] for c in back.calls] == [phone.calls[-1]["message"]]
    assert "downloads_stopped" in back.calls[0]["message"]


async def test_no_retry_of_an_episode_that_a_new_one_replaced(hass, clock, start):
    _phone, second, sender = await two_phones(hass, start)
    await problem_that_one_phone_missed(hass, clock, sender, second)
    await ends_in_the_night(hass, clock, sender)
    mark(hass, OTHER, "downloads_stopped", "downloads", after=720)  # before "Solved" went out
    await sender.async_scan()

    clock.at("2026-05-05T08:00")
    await sender.async_scan()  # the new one still waits
    assert titles_of(second) == ["downloads_failed"]
    await scan_after(sender, clock, hours=3)

    assert titles_of(second) == ["downloads_failed", "downloads_stopped"]


async def test_a_solved_is_not_held_for_ever(hass, clock, start):
    _phone, second, sender = await two_phones(hass, start)
    await solved_that_one_phone_missed(hass, clock, sender, second)
    hass.services.async_remove("notify", "second_example")
    await scan_after(sender, clock, days=2)

    back = Phone(hass, "second_example")
    await scan_after(sender, clock, minutes=5)

    assert back.calls == []


# --- new photos -------------------------------------------------------------

NAME = "Frame Curator library"


def photo_library(
    hass, *, photos=True, actions=(PHONE,), title=NAME, role="primary", **options
) -> MockConfigEntry:
    options = {CONF_NOTIFY_ACTIONS: list(actions), **options}
    if photos is not None:
        options[CONF_NOTIFY_PHOTOS] = photos
    return entry(hass, title=title, data={"kind": "library", "role": role}, options=options)


def new_photos(count: int) -> str:
    return f"New photos: {count} in {NAME}"


def photo_messages(phone) -> list[str]:
    return [call["message"] for call in phone.calls if call["title"] == PHOTOS_TITLE]


async def pending(hass, hass_storage) -> dict | None:
    return (await stored(hass, hass_storage)).get("photos")


def batch(count: int, clock) -> dict:
    """The stored value of a count whose one batch arrived now."""
    return {"count": count, "first_at": clock.now.isoformat(), "last_at": clock.now.isoformat()}


async def test_night_batches_give_one_message_after_eight_with_the_sum(hass, clock, start):
    photo_library(hass)
    phone = Phone(hass)
    sender = await start()
    for time, count in (("02:01", 40), ("02:03", 30), ("02:06", 20)):
        clock.at(f"2026-05-04T{time}")
        sender.async_note_photos(count)
    for time in ("02:20", "07:59"):
        clock.at(f"2026-05-04T{time}")
        await sender.async_scan()
        assert phone.calls == []

    clock.at("2026-05-04T08:00")
    await sender.async_scan()
    await scan_after(sender, clock, minutes=5)

    # One message, and no "data": no tag replaces it and there is no link.
    assert phone.calls == [{"title": PHOTOS_TITLE, "message": new_photos(90)}]
    assert ir.async_get(hass).issues == {}
    assert sender.problems() == []


async def test_a_night_import_still_running_at_eight_waits_for_the_pause(hass, clock, start):
    clock.at("2026-05-04T02:00")  # before the start: a clock set back would restart the grace
    photo_library(hass)
    phone = Phone(hass)
    sender = await start()
    clock.at("2026-05-04T02:01")
    sender.async_note_photos(40)
    clock.at("2026-05-04T07:58")
    sender.async_note_photos(10)
    clock.at("2026-05-04T08:00")
    # The first batch is 6 hours old, but the 2-hour limit counts from 08:00.
    await sender.async_scan()
    clock.at("2026-05-04T08:03")
    sender.async_note_photos(5)
    for time in ("08:05", "08:12"):
        clock.at(f"2026-05-04T{time}")
        await sender.async_scan()
    assert phone.calls == []

    clock.at("2026-05-04T08:13")
    await sender.async_scan()

    assert photo_messages(phone) == [new_photos(55)]


async def test_two_batches_two_minutes_apart_give_one_message(hass, clock, start):
    photo_library(hass)
    phone = Phone(hass)
    sender = await start()
    sender.async_note_photos(2)
    clock.forward(minutes=2)
    sender.async_note_photos(1)

    await scan_after(sender, clock, minutes=3)
    await scan_after(sender, clock, minutes=6)
    assert phone.calls == []

    await scan_after(sender, clock, minutes=1)
    assert photo_messages(phone) == [new_photos(3)]


async def test_batches_without_a_pause_send_after_two_hours(hass, clock, start):
    photo_library(hass)
    phone = Phone(hass)
    sender = await start()
    sender.async_note_photos(1)
    for _ in range(23):
        await scan_after(sender, clock, minutes=5)
        sender.async_note_photos(1)
    assert phone.calls == []

    await scan_after(sender, clock, minutes=5)
    assert photo_messages(phone) == [new_photos(24)]

    sender.async_note_photos(1)
    await scan_after(sender, clock, minutes=5)
    assert photo_messages(phone) == [new_photos(24)]
    await scan_after(sender, clock, minutes=5)
    assert photo_messages(phone) == [new_photos(24), new_photos(1)]


async def test_a_client_waits_for_its_sync_interval(hass, clock, start):
    photo_library(hass, role="client")
    phone = Phone(hass)
    sender = await start()
    sender.async_note_photos(2)
    await scan_after(sender, clock, minutes=15)
    sender.async_note_photos(3)
    await scan_after(sender, clock, minutes=15)
    sender.async_note_photos(1)
    await scan_after(sender, clock, minutes=15)
    assert phone.calls == []

    await scan_after(sender, clock, minutes=5)
    assert photo_messages(phone) == [new_photos(6)]


@pytest.mark.parametrize(("interval", "before", "at"), [(3, 9, 10), (240, 119, 120), ("x", 19, 20)])
async def test_client_wait_has_a_floor_and_a_limit(hass, clock, start, interval, before, at):
    photo_library(hass, role="client", sync_interval_min=interval)
    phone = Phone(hass)
    sender = await start()
    sender.async_note_photos(1)

    await scan_after(sender, clock, minutes=before)
    assert phone.calls == []

    await scan_after(sender, clock, minutes=at - before)
    assert photo_messages(phone) == [new_photos(1)]


async def test_no_photo_message_in_the_start_grace(hass, clock, start):
    photo_library(hass)
    phone = Phone(hass)
    sender = await start()
    sender.async_note_photos(3)
    await sender.async_scan()
    clock.forward(minutes=10)
    sender = await restart(hass, sender, start)
    sender.started_at = clock.now

    await sender.async_scan()
    await scan_after(sender, clock, minutes=14)
    assert phone.calls == []

    await scan_after(sender, clock, minutes=1)
    assert photo_messages(phone) == [new_photos(3)]


async def test_a_restart_at_three_keeps_the_count(hass, hass_storage, clock, start):
    photo_library(hass)
    phone = Phone(hass)
    sender = await start()
    clock.at("2026-05-04T02:05")
    sender.async_note_photos(90)
    expected = batch(90, clock)
    await sender.async_scan()
    assert await pending(hass, hass_storage) == expected

    clock.at("2026-05-04T03:00")
    sender = await restart(hass, sender, start)
    await sender.async_scan()
    assert phone.calls == []

    clock.at("2026-05-04T08:00")
    await sender.async_scan()
    assert photo_messages(phone) == [new_photos(90)]

    sender = await restart(hass, sender, start)
    await scan_after(sender, clock, minutes=10)
    assert photo_messages(phone) == [new_photos(90)]
    assert await pending(hass, hass_storage) is None


async def test_a_restart_does_not_shorten_the_ten_minutes(hass, clock, start):
    photo_library(hass)
    phone = Phone(hass)
    sender = await start()
    sender.async_note_photos(3)
    await sender.async_scan()
    clock.forward(minutes=4)
    sender = await restart(hass, sender, start)

    await scan_after(sender, clock, minutes=5)
    assert phone.calls == []

    await scan_after(sender, clock, minutes=1)
    assert photo_messages(phone) == [new_photos(3)]


async def test_a_noted_batch_asks_for_a_scan(hass, hass_storage, start):
    photo_library(hass)
    phone = Phone(hass)
    sender = await start(triggers=True)

    sender.async_note_photos(3)
    await settle(hass)

    assert (await pending(hass, hass_storage))["count"] == 3
    assert phone.calls == []


async def test_a_last_batch_time_in_the_future_counts_as_now(hass, hass_storage, clock, start):
    photo_library(hass)
    phone = Phone(hass)
    clock.at("2026-05-04T12:00")
    sender = await start()
    sender.async_note_photos(3)
    await sender.async_scan()
    clock.at("2026-05-04T09:00")  # the clock went back
    sender = await restart(hass, sender, start)

    await sender.async_scan()
    assert await pending(hass, hass_storage) == batch(3, clock)
    await scan_after(sender, clock, minutes=9)
    assert phone.calls == []

    await scan_after(sender, clock, minutes=1)
    assert photo_messages(phone) == [new_photos(3)]


async def test_a_count_is_dropped_24_hours_after_its_first_batch(hass, hass_storage, clock, start):
    photo_library(hass)
    sender = await start()
    first = clock.now.isoformat()
    sender.async_note_photos(3)
    clock.forward(hours=11)
    sender.async_note_photos(2)
    await sender.async_scan()
    saved = await pending(hass, hass_storage)
    assert (saved["count"], saved["first_at"]) == (5, first)

    await scan_after(sender, clock, hours=12, minutes=59)
    assert (await pending(hass, hass_storage))["count"] == 5
    await scan_after(sender, clock, minutes=1)
    assert await pending(hass, hass_storage) is None

    phone = Phone(hass)
    await scan_after(sender, clock, minutes=5)
    assert phone.calls == []


async def test_an_old_count_is_dropped_before_any_send(hass, hass_storage, clock, start):
    photo_library(hass)
    phone = Phone(hass)
    sender = await start()
    sender.async_note_photos(3)
    await sender.async_scan()
    clock.forward(hours=24)

    sender = await restart(hass, sender, start)

    await sender.async_scan()
    assert await pending(hass, hass_storage) is None
    assert phone.calls == []


async def test_a_batch_in_the_start_grace_does_not_join_an_old_count(hass, clock, start):
    photo_library(hass)
    phone = Phone(hass)
    sender = await start()
    sender.async_note_photos(90)
    await sender.async_scan()
    clock.forward(hours=25)
    sender = await restart(hass, sender, start)
    sender.started_at = clock.now

    sender.async_note_photos(2)  # the sync at the start
    await scan_after(sender, clock, minutes=16)

    assert photo_messages(phone) == [new_photos(2)]


async def test_no_saved_time_changes_in_the_start_grace(hass, hass_storage, clock, start):
    photo_library(hass)
    phone = Phone(hass)
    sender = await start()
    saved = batch(3, clock)
    sender.async_note_photos(3)
    await sender.async_scan()
    clock.at("2026-05-01T09:00")  # no battery: the clock is days behind at the start
    sender = await restart(hass, sender, start)
    sender.started_at = clock.now

    await sender.async_scan()
    assert await pending(hass, hass_storage) == saved

    clock.at("2026-05-04T09:20")  # synchronised
    await sender.async_scan()
    assert photo_messages(phone) == [new_photos(3)]


@pytest.mark.parametrize(("noted", "looked", "sent"), [("21:49", "21:59", True), ("21:50", "22:00", False)])
async def test_no_photo_message_from_22(hass, clock, start, noted, looked, sent):
    photo_library(hass)
    phone = Phone(hass)
    sender = await start()
    clock.at(f"2026-05-04T{noted}")
    sender.async_note_photos(3)

    clock.at(f"2026-05-04T{looked}")
    await sender.async_scan()
    assert photo_messages(phone) == ([new_photos(3)] if sent else [])

    clock.at("2026-05-05T08:00")
    await sender.async_scan()
    assert photo_messages(phone) == [new_photos(3)]


async def test_a_disabled_library_collects_nothing(hass, clock, start):
    mock = photo_library(hass)
    mock.mock_state(hass, ConfigEntryState.NOT_LOADED)
    await hass.config_entries.async_set_disabled_by(mock.entry_id, ConfigEntryDisabler.USER)
    Phone(hass)
    sender = await start()

    sender.async_note_photos(3)

    assert sender._photos is None


@pytest.mark.parametrize("change", [{CONF_NOTIFY_PHOTOS: False}, {CONF_NOTIFY_ACTIONS: []}])
async def test_saving_the_switch_off_drops_the_count_at_once(hass, hass_storage, start, change):
    mock = photo_library(hass)
    Phone(hass)
    sender = await start()
    sender.async_note_photos(3)
    old = dict(mock.options)

    sender.async_options_changed()  # nothing to drop: still wanted
    assert sender._photos["count"] == 3
    hass.config_entries.async_update_entry(mock, options={**old, **change})
    sender.async_options_changed()
    hass.config_entries.async_update_entry(mock, options=old)

    assert sender._photos is None


_STAMP = "2026-05-04T07:00:00+00:00"


@pytest.mark.parametrize(
    "bad",
    [
        "x",
        None,
        {"count": 3},
        {"count": 0, "first_at": _STAMP, "last_at": _STAMP},
        {"count": True, "first_at": _STAMP, "last_at": _STAMP},
        {"count": 3, "first_at": _STAMP, "last_at": "yesterday"},
        {"count": 3, "first_at": "2026-05-04T07:00:00", "last_at": _STAMP},
        {"count": 3, "first_at": 7, "last_at": _STAMP},
    ],
)
async def test_a_corrupt_photos_value_leaves_the_problem_records(
    hass, hass_storage, clock, start, caplog, bad
):
    photo_library(hass)
    companion(hass)
    phone = Phone(hass)
    sender = await start()
    mark(hass, OTHER, "downloads_failed", "downloads")
    await sender.async_scan()
    before = await stored(hass, hass_storage)
    hass_storage[STORE_KEY]["data"]["photos"] = bad
    get_internal_store_manager(hass).async_invalidate(STORE_KEY)
    sender.async_stop()

    sender = await start()
    await sender.async_scan()
    await scan_after(sender, clock, minutes=10)

    assert "Starting with an empty state" not in caplog.text
    assert len(sender.problems()) == 1
    assert len(phone.calls) == 1  # the problem is not sent again, and no count is
    after = await stored(hass, hass_storage)
    assert (after["problems"], after["groups"]) == (before["problems"], before["groups"])
    assert "photos" not in after


@pytest.mark.parametrize("change", [{CONF_NOTIFY_PHOTOS: False}, {CONF_NOTIFY_ACTIONS: []}])
async def test_switch_off_between_batch_and_send_gives_no_message(
    hass, hass_storage, clock, start, change
):
    mock = photo_library(hass)
    old = dict(mock.options)
    phone = Phone(hass)
    sender = await start()
    sender.async_note_photos(3)
    await sender.async_scan()
    hass.config_entries.async_update_entry(mock, options={**old, **change})

    await scan_after(sender, clock, minutes=10)
    assert await pending(hass, hass_storage) is None
    hass.config_entries.async_update_entry(mock, options=old)
    await scan_after(sender, clock, minutes=10)

    assert phone.calls == []


async def test_choosing_another_phone_keeps_the_count(hass, clock, start):
    mock = photo_library(hass)
    phone = Phone(hass)
    second = Phone(hass, "second_example")
    sender = await start()
    sender.async_note_photos(3)
    await sender.async_scan()
    hass.config_entries.async_update_entry(mock, options={**mock.options, CONF_NOTIFY_ACTIONS: [SECOND]})

    await scan_after(sender, clock, minutes=10)

    assert photo_messages(second) == [new_photos(3)]
    assert phone.calls == []


@pytest.mark.parametrize(
    "kwargs",
    [{"photos": False}, {"photos": None}, {"photos": "on"}, {"photos": 1}, {"actions": ()}],
)
async def test_switch_off_or_no_phone_collects_nothing(hass, hass_storage, clock, start, kwargs):
    photo_library(hass, **kwargs)
    phone = Phone(hass)
    sender = await start()
    sender.async_note_photos(3)
    assert sender._photos is None  # not even collected until the next scan
    await sender.async_scan()
    assert await pending(hass, hass_storage) is None

    await scan_after(sender, clock, minutes=10)
    assert phone.calls == []


async def test_a_removed_library_clears_the_count(hass, hass_storage, clock, start):
    mock = photo_library(hass)
    phone = Phone(hass)
    sender = await start()
    sender.async_note_photos(3)
    await sender.async_scan()
    mock.mock_state(hass, ConfigEntryState.NOT_LOADED)
    await hass.config_entries.async_remove(mock.entry_id)

    await sender.async_scan()
    assert await pending(hass, hass_storage) is None
    photo_library(hass)
    await scan_after(sender, clock, minutes=10)
    assert phone.calls == []


async def test_no_library_or_nothing_added(hass, hass_storage, clock, start):
    phone = Phone(hass)
    sender = await start()
    sender.async_note_photos(3)
    await sender.async_scan()
    photo_library(hass)
    sender.async_note_photos(0)

    await scan_after(sender, clock, minutes=10)

    assert sender._photos is None
    assert phone.calls == []


async def test_all_phones_failing_retries_on_the_gaps(hass, hass_storage, clock, start, caplog):
    photo_library(hass)
    phone = Phone(hass)
    phone.failures = 2
    sender = await start()
    sender.async_note_photos(3)

    for minutes, calls in ((10, 1), (4, 1), (1, 2), (5, 2), (25, 3), (5, 3)):
        await scan_after(sender, clock, minutes=minutes)
        assert len(phone.calls) == calls
        saved = await pending(hass, hass_storage)
        assert (saved and saved["count"]) == (3 if calls < 3 else None)

    assert photo_messages(phone)[-1] == new_photos(3)
    assert caplog.text.count("HomeAssistantError") == 1  # once for a count
    assert "secret-token-in-error-text" not in caplog.text


async def test_retries_stop_24_hours_after_the_first_batch(hass, hass_storage, clock, start):
    photo_library(hass)
    phone = Phone(hass)
    phone.failures = 100
    sender = await start()
    sender.async_note_photos(3)
    for minutes in (10, 5, 30, 120):
        await scan_after(sender, clock, minutes=minutes)
    assert len(phone.calls) == 4

    clock.at("2026-05-05T09:00")
    await sender.async_scan()
    assert await pending(hass, hass_storage) is None
    await scan_after(sender, clock, hours=3)
    assert len(phone.calls) == 4


async def test_a_phone_that_comes_back_gets_the_count(hass, hass_storage, clock, start):
    photo_library(hass)
    sender = await start()
    sender.async_note_photos(3)
    await scan_after(sender, clock, minutes=10)
    assert (await pending(hass, hass_storage))["count"] == 3

    phone = Phone(hass)
    await scan_after(sender, clock, minutes=1)

    assert photo_messages(phone) == [new_photos(3)]


async def test_one_phone_is_enough(hass, hass_storage, clock, start):
    photo_library(hass, actions=(PHONE, SECOND))
    phone = Phone(hass)
    phone.failures = 1
    second = Phone(hass, "second_example")
    sender = await start()
    sender.async_note_photos(2)

    await scan_after(sender, clock, minutes=10)
    await scan_after(sender, clock, minutes=5)

    assert photo_messages(second) == [new_photos(2)]
    assert len(phone.calls) == 1
    assert await pending(hass, hass_storage) is None


async def test_a_batch_during_the_send_is_kept(hass, hass_storage, clock, start):
    photo_library(hass)
    phone = Phone(hass)
    sender = await start()
    late = {}

    def add():
        clock.forward(seconds=20)
        sender.async_note_photos(4)
        late.update(batch(4, clock))

    phone.on_call = add
    sender.async_note_photos(3)
    await scan_after(sender, clock, minutes=10)
    assert photo_messages(phone) == [new_photos(3)]
    assert await pending(hass, hass_storage) == late

    phone.on_call = None
    await scan_after(sender, clock, minutes=10)
    assert photo_messages(phone) == [new_photos(3), new_photos(4)]


async def test_a_count_cleared_during_the_send_is_not_subtracted_from(hass, hass_storage, clock, start):
    mock = photo_library(hass)
    on = dict(mock.options)
    phone = Phone(hass)
    sender = await start()
    late = {}

    def switch_off_and_on():
        hass.config_entries.async_update_entry(mock, options={**on, CONF_NOTIFY_PHOTOS: False})
        sender.async_note_photos(1)  # clears the count that is on its way
        hass.config_entries.async_update_entry(mock, options=on)
        clock.forward(seconds=20)
        sender.async_note_photos(2)
        late.update(batch(2, clock))

    phone.on_call = switch_off_and_on
    sender.async_note_photos(3)
    await scan_after(sender, clock, minutes=10)

    assert photo_messages(phone) == [new_photos(3)]
    assert await pending(hass, hass_storage) == late


@pytest.mark.parametrize("batch_while_off", [False, True])
async def test_switched_off_during_the_send_leaves_no_count(
    hass, hass_storage, clock, start, batch_while_off
):
    mock = photo_library(hass)
    phone = Phone(hass)
    sender = await start()

    def switch_off():
        hass.config_entries.async_update_entry(mock, options={**mock.options, CONF_NOTIFY_PHOTOS: False})
        if batch_while_off:
            sender.async_note_photos(1)

    phone.on_call = switch_off
    sender.async_note_photos(3)
    await scan_after(sender, clock, minutes=10)

    assert photo_messages(phone) == [new_photos(3)]
    assert await pending(hass, hass_storage) is None


async def _scan_until_the_second_phone_hangs(sender, second) -> asyncio.Task:
    called = asyncio.Event()
    second.on_call, second.hang = called.set, True
    # Not a task of Home Assistant: flush() must not wait for it.
    scan = asyncio.get_running_loop().create_task(sender.async_scan())
    await asyncio.wait_for(called.wait(), 5)
    return scan


async def _cancel(scan: asyncio.Task) -> None:
    scan.cancel()
    with pytest.raises(asyncio.CancelledError):
        await scan


async def test_the_first_phone_ends_the_count_while_the_second_hangs(hass, hass_storage, clock, start):
    photo_library(hass, actions=(PHONE, SECOND))
    phone = Phone(hass)
    second = Phone(hass, "second_example")
    sender = await start()
    sender.async_note_photos(3)
    await sender.async_scan()
    clock.forward(minutes=10)

    scan = await _scan_until_the_second_phone_hangs(sender, second)

    assert photo_messages(phone) == [new_photos(3)]
    assert await pending(hass, hass_storage) is None  # saved before the scan ends
    await _cancel(scan)
    assert await pending(hass, hass_storage) is None


async def test_a_batch_while_the_second_phone_hangs_starts_a_new_count(hass, hass_storage, clock, start):
    photo_library(hass, actions=(PHONE, SECOND))
    Phone(hass)
    second = Phone(hass, "second_example")
    sender = await start()
    sender.async_note_photos(3)
    clock.forward(minutes=10)
    scan = await _scan_until_the_second_phone_hangs(sender, second)

    clock.forward(seconds=10)
    sender.async_note_photos(4)

    assert sender._photos == batch(4, clock)
    await _cancel(scan)
    assert await pending(hass, hass_storage) == batch(4, clock)


async def test_no_answer_counts_as_sent(hass, hass_storage, clock, start, monkeypatch):
    monkeypatch.setattr(alert_sender, "NOTIFY_TIMEOUT_SECONDS", 0.05)
    photo_library(hass)
    phone = Phone(hass)
    phone.hang = True
    sender = await start()
    sender.async_note_photos(3)

    await asyncio.wait_for(scan_after(sender, clock, minutes=10), 5)
    phone.hang = False
    await scan_after(sender, clock, minutes=5)

    assert len(phone.calls) == 1
    assert await pending(hass, hass_storage) is None


async def test_photo_message_in_german(hass, clock, start):
    hass.config.language = "de"
    photo_library(hass)
    phone = Phone(hass)
    sender = await start()
    sender.async_note_photos(3)

    await scan_after(sender, clock, minutes=10)

    assert photo_messages(phone) == [f"Neue Fotos: 3 in {NAME}"]


async def test_long_or_braced_library_name(hass, clock, start):
    photo_library(hass, title="{x} " + "L" * 400)
    phone = Phone(hass)
    sender = await start()
    sender.async_note_photos(3)

    await scan_after(sender, clock, minutes=10)

    (message,) = photo_messages(phone)
    assert len(message) <= 300
    assert message.startswith("New photos: 3 in {x} LLL")


async def test_photo_translation_failure_uses_the_fixed_text(hass, clock, start, monkeypatch):
    photo_library(hass)
    phone = Phone(hass)
    sender = await start()
    monkeypatch.setattr(
        alert_sender.translation, "async_get_translations", AsyncMock(side_effect=RuntimeError("boom"))
    )
    sender.async_note_photos(3)

    await scan_after(sender, clock, minutes=10)

    assert photo_messages(phone) == [PHOTOS_BODY.format(library=NAME, count=3)]


async def test_at_eight_the_problem_goes_first_and_its_state_is_untouched(
    hass, hass_storage, clock, start, monkeypatch
):
    clock.at("2026-05-04T02:00")
    photo_library(hass)
    companion(hass)
    phone = Phone(hass)
    sender = await start()
    sender.async_note_photos(5)
    mark(hass, OTHER, "downloads_failed", "downloads")
    await sender.async_scan()
    assert phone.calls == []

    real = sender._async_send_photos
    seen = []

    async def observed():
        state = deepcopy(sender._engine.state)
        titles = [call["title"] for call in phone.calls]
        await real()
        seen.append((titles, state == sender._engine.state))

    monkeypatch.setattr(sender, "_async_send_photos", observed)
    clock.at("2026-05-04T08:00")
    await sender.async_scan()

    assert seen == [(["downloads_failed"], True)]
    assert [call["title"] == PHOTOS_TITLE for call in phone.calls] == [False, True]
    assert "data" not in phone.calls[1]
    assert list((await stored(hass, hass_storage))["groups"]) == ["downloads"]


async def test_a_photo_error_changes_nothing_for_the_problem(
    hass, hass_storage, clock, start, monkeypatch, caplog
):
    photo_library(hass)
    companion(hass)
    phone = Phone(hass)
    sender = await start()
    sender.async_note_photos(3)
    mark(hass, OTHER, "downloads_failed", "downloads")
    monkeypatch.setattr(sender, "_async_send_photos", AsyncMock(side_effect=RuntimeError("boom")))

    await scan_after(sender, clock, minutes=10)
    await scan_after(sender, clock, minutes=5)

    assert [call["title"] for call in phone.calls] == ["downloads_failed"]
    data = await stored(hass, hass_storage)
    assert data["groups"]["downloads"]["sent_at"]
    assert data["photos"]["count"] == 3
    assert "Could not check the new photos message" in caplog.text
    assert "Could not check the problems" not in caplog.text


# --- quiet hours ------------------------------------------------------------

SENT = ["downloads_failed", PHOTOS_TITLE]


def set_quiet(hass, lib, on=True, start="22:00:00", end="08:00:00") -> None:
    hass.config_entries.async_update_entry(lib, options={
        **lib.options, CONF_NOTIFY_QUIET_HOURS: on, CONF_NOTIFY_QUIET_START: start, CONF_NOTIFY_QUIET_END: end})


async def waiting_at(hass, clock, start_sender, at, **quiet):
    """A due problem and three new photos, and one scan 15 minutes later."""
    clock.at(f"2026-05-04T{at}")
    lib = photo_library(hass)
    if quiet:
        set_quiet(hass, lib, **quiet)
    companion(hass)
    phone = Phone(hass)
    sender = await start_sender()
    mark(hass, OTHER, "downloads_failed", "downloads")
    sender.async_note_photos(3)
    await scan_after(sender, clock, minutes=15)
    return phone, sender


async def test_default_quiet_hours_hold_both_messages_until_eight(hass, clock, start):
    phone, sender = await waiting_at(hass, clock, start, "23:00")
    clock.at("2026-05-05T07:59")
    await sender.async_scan()
    assert phone.calls == []
    clock.at("2026-05-05T08:00")
    await sender.async_scan()
    assert titles_of(phone) == SENT


async def test_quiet_hours_off_sends_both_messages_at_night(hass, clock, start):
    phone, _ = await waiting_at(hass, clock, start, "23:00", on=False)
    assert titles_of(phone) == SENT


@pytest.mark.parametrize(("start_at", "end_at", "inside", "before_end", "at_end"), [
    ("23:30:00", "06:30:00", "23:40", "2026-05-05T06:29", "2026-05-05T06:30"),
    ("13:00:00", "15:00:00", "13:10", "2026-05-04T14:59", "2026-05-04T15:00"),
])
async def test_custom_window_holds_and_releases(hass, clock, start, start_at, end_at, inside, before_end, at_end):
    phone, sender = await waiting_at(hass, clock, start, inside, start=start_at, end=end_at)
    clock.at(before_end)
    await sender.async_scan()
    assert phone.calls == []
    clock.at(at_end)
    await sender.async_scan()
    assert titles_of(phone) == SENT


async def test_moving_the_end_while_both_messages_wait_sends_each_once(hass, clock, start):
    phone, sender = await waiting_at(hass, clock, start, "23:00")
    clock.at("2026-05-05T01:00")
    await sender.async_scan()
    assert phone.calls == []

    set_quiet(hass, hass.config_entries.async_entries(DOMAIN)[0], end="00:30:00")
    await sender.async_scan()
    assert titles_of(phone) == SENT

    clock.at("2026-05-05T08:00")
    await sender.async_scan()
    await scan_after(sender, clock, minutes=20)
    assert titles_of(phone) == SENT


async def test_equal_start_and_end_mean_no_quiet_hours(hass, clock, start):
    phone, _ = await waiting_at(hass, clock, start, "23:00", start="22:00:00", end="22:00:00")
    assert titles_of(phone) == SENT


async def test_bad_saved_quiet_hours_are_the_default(hass, clock, start):
    phone, _ = await waiting_at(hass, clock, start, "23:00", on="yes", start="25:00", end=7)
    assert phone.calls == []


async def test_retry_goes_out_at_night_when_quiet_hours_are_off(hass, clock, start):
    set_quiet(hass, library(hass, actions=(PHONE, SECOND)), on=False)
    companion(hass)
    Phone(hass)
    second = Phone(hass, "second_example")
    second.failures = 1
    sender = await start()
    mark(hass, OTHER, "downloads_failed", "downloads")
    await sender.async_scan()
    clock.at("2026-05-04T23:00")
    await sender.async_scan()
    assert len(second.calls) == 2


@pytest.mark.parametrize(("first", "end_at"), [
    ("13:00", "15:00:00"),  # last check at 16:55, message at 17:00
    ("21:00", "23:00:00"),  # last check at 00:55, message at 01:00
])
async def test_photos_that_never_pause_get_two_hours_from_the_last_end_of_quiet_hours(hass, clock, start, first, end_at):
    clock.at(f"2026-05-04T{first}")
    set_quiet(hass, photo_library(hass), start="13:00:00", end=end_at)
    phone = Phone(hass)
    sender = await start()
    for _ in range(47):
        sender.async_note_photos(1)
        await scan_after(sender, clock, minutes=5)
    assert phone.calls == []

    sender.async_note_photos(1)
    await scan_after(sender, clock, minutes=5)
    assert photo_messages(phone) == [new_photos(48)]


async def test_quiet_hours_are_not_in_the_store(hass, hass_storage, clock, start):
    phone, _ = await waiting_at(hass, clock, start, "23:00", start="21:00:00", end="09:00:00")
    assert phone.calls == []
    await flush(hass)
    assert hass_storage[STORE_KEY]["version"] == 1
    assert set(hass_storage[STORE_KEY]["data"]) == {"domains", "owners", "problems", "groups", "photos"}


# --- photo tag counts -------------------------------------------------------

TAGGED_BATCH = ("city-museum,blue", "holiday", "blue")
TAGGED_MESSAGE = "New photos: 3 — 1 City Museum, 1 Holiday, 1 other"


def tagged_library(hass, **kwargs):
    return photo_library(hass, **{CONF_NOTIFY_PHOTO_TAGS: ["city-museum", "holiday"]}, **kwargs)


async def test_photo_message_counts_the_chosen_tags(hass, clock, start):
    tagged_library(hass)
    phone = Phone(hass)
    sender = await start()
    sender.async_note_photos(3, TAGGED_BATCH)
    await scan_after(sender, clock, minutes=10)
    assert photo_messages(phone) == [TAGGED_MESSAGE]
    assert "data" not in phone.calls[0]


@pytest.mark.parametrize(("tags", "expected"), [
    (TAGGED_BATCH, "Neue Fotos: 3 — 1 City Museum, 1 Holiday, 1 weiteres"),
    ((*TAGGED_BATCH, "blue"), "Neue Fotos: 4 — 1 City Museum, 1 Holiday, 2 weitere"),
])
async def test_photo_message_with_tags_in_german(hass, clock, start, tags, expected):
    hass.config.language = "de"
    tagged_library(hass)
    phone = Phone(hass)
    sender = await start()
    sender.async_note_photos(len(tags), tags)
    await scan_after(sender, clock, minutes=10)
    assert photo_messages(phone) == [expected]


@pytest.mark.parametrize("options", [{}, {"notify_photo_tags": []}, {"notify_photo_tags": "holiday"}, {"notify_photo_tags": [5]}])
async def test_no_chosen_tags_is_todays_text(hass, hass_storage, clock, start, options):
    photo_library(hass, **options)
    phone = Phone(hass)
    sender = await start()
    sender.async_note_photos(3, TAGGED_BATCH)
    await sender.async_scan()
    assert await pending(hass, hass_storage) == batch(3, clock)
    await scan_after(sender, clock, minutes=10)
    assert photo_messages(phone) == [new_photos(3)]


async def test_no_photo_with_a_chosen_tag_is_todays_text(hass, clock, start):
    tagged_library(hass)
    phone = Phone(hass)
    sender = await start()
    sender.async_note_photos(3, ("blue",) * 3)
    await scan_after(sender, clock, minutes=10)
    assert photo_messages(phone) == [new_photos(3)]


async def test_a_photo_with_two_chosen_tags_counts_as_other(hass, clock, start):
    tagged_library(hass)
    phone = Phone(hass)
    sender = await start()
    sender.async_note_photos(2, ("city-museum,holiday", "holiday"))
    await scan_after(sender, clock, minutes=10)
    assert photo_messages(phone) == ["New photos: 2 — 1 Holiday, 1 other"]


async def test_one_photo_and_zero_photos(hass, hass_storage, clock, start):
    tagged_library(hass)
    phone = Phone(hass)
    sender = await start()
    sender.async_note_photos(0)
    await sender.async_scan()
    assert await pending(hass, hass_storage) is None
    assert phone.calls == []
    sender.async_note_photos(1, ("holiday",))
    await scan_after(sender, clock, minutes=10)
    assert photo_messages(phone) == ["New photos: 1 — 1 Holiday"]


async def test_counts_are_fixed_when_the_batch_arrives(hass, clock, start):
    lib = tagged_library(hass)
    phone = Phone(hass)
    sender = await start()
    sender.async_note_photos(3, TAGGED_BATCH)
    hass.config_entries.async_update_entry(lib, options={**lib.options, CONF_NOTIFY_PHOTO_TAGS: ["blue"]})
    await scan_after(sender, clock, minutes=10)
    assert photo_messages(phone) == [TAGGED_MESSAGE]


async def test_breakdown_is_saved_and_loaded(hass, hass_storage, clock, start):
    tagged_library(hass)
    phone = Phone(hass)
    sender = await start()
    sender.async_note_photos(3, TAGGED_BATCH)
    await sender.async_scan()
    assert await pending(hass, hass_storage) == {**batch(3, clock), "by_tag": {"city-museum": 1, "holiday": 1}}
    sender = await restart(hass, sender, start)
    await scan_after(sender, clock, minutes=10)
    assert photo_messages(phone) == [TAGGED_MESSAGE]


def set_stored_photo_batch(hass, hass_storage, photos):
    hass_storage[STORE_KEY] = stored_file({"problems": {}, "groups": {}, "photos": photos})
    get_internal_store_manager(hass).async_invalidate(STORE_KEY)


@pytest.mark.parametrize("chosen", [[], ["holiday"]])
async def test_a_4_9_0_store_loads_without_a_breakdown(hass, hass_storage, clock, start, chosen):
    photo_library(hass, **{CONF_NOTIFY_PHOTO_TAGS: chosen})
    phone = Phone(hass)
    set_stored_photo_batch(hass, hass_storage, batch(4, clock))
    sender = await start()
    await scan_after(sender, clock, minutes=10)
    assert photo_messages(phone) == [new_photos(4)]


async def test_invalid_stored_breakdown_keeps_the_total(hass, hass_storage, clock, start):
    tagged_library(hass)
    phone = Phone(hass)
    set_stored_photo_batch(hass, hass_storage, {**batch(90, clock), "by_tag": {"holiday": 99}})
    sender = await start()
    await scan_after(sender, clock, minutes=10)
    assert photo_messages(phone) == [new_photos(90)]


async def test_quiet_time_batches_send_one_message_with_all_tags(hass, clock, start):
    lib = tagged_library(hass, role="client")
    set_quiet(hass, lib, start="13:00:00", end="15:00:00")
    clock.at("2026-05-04T13:00")
    phone = Phone(hass)
    sender = await start()
    sender.async_note_photos(1, ("city-museum,blue",))
    await scan_after(sender, clock, minutes=30)
    sender.async_note_photos(2, ("holiday", "blue"))
    await scan_after(sender, clock, hours=1)
    assert phone.calls == []
    await scan_after(sender, clock, minutes=30)
    assert photo_messages(phone) == [TAGGED_MESSAGE]


async def test_arrivals_during_the_send_stay_pending_with_their_tags(hass, hass_storage, clock, start):
    tagged_library(hass)
    phone = Phone(hass)
    sender = await start()
    late = {}

    def add():
        clock.forward(seconds=20)
        sender.async_note_photos(3, ("holiday", "holiday", "blue"))
        late.update(batch(3, clock), by_tag={"holiday": 2})

    phone.on_call = add
    sender.async_note_photos(3, TAGGED_BATCH)
    await scan_after(sender, clock, minutes=10)
    assert photo_messages(phone) == [TAGGED_MESSAGE]
    assert await pending(hass, hass_storage) == late


async def test_snapshot_is_subtracted_once_with_two_phones(hass, hass_storage, clock, start):
    tagged_library(hass, actions=(PHONE, SECOND))
    phone, second = Phone(hass), Phone(hass, "second_example")
    sender = await start()
    sender.async_note_photos(3, TAGGED_BATCH)
    await scan_after(sender, clock, minutes=10)
    assert photo_messages(phone) == photo_messages(second) == [TAGGED_MESSAGE]
    assert await pending(hass, hass_storage) is None


async def test_no_answer_counts_as_told(hass, hass_storage, clock, start, monkeypatch):
    monkeypatch.setattr(alert_sender, "NOTIFY_TIMEOUT_SECONDS", 0.05)
    tagged_library(hass)
    phone = Phone(hass)
    phone.hang = True
    sender = await start()
    sender.async_note_photos(3, TAGGED_BATCH)
    await asyncio.wait_for(scan_after(sender, clock, minutes=10), 5)
    assert photo_messages(phone) == [TAGGED_MESSAGE]
    assert await pending(hass, hass_storage) is None


async def test_all_phones_failing_keeps_the_count_and_the_tags(hass, hass_storage, clock, start):
    tagged_library(hass, actions=(PHONE, SECOND))
    phones = Phone(hass), Phone(hass, "second_example")
    for phone in phones:
        phone.failures = 1
    sender = await start()
    sender.async_note_photos(3, TAGGED_BATCH)
    first = batch(3, clock)
    await scan_after(sender, clock, minutes=10)
    assert await pending(hass, hass_storage) == {**first, "by_tag": {"city-museum": 1, "holiday": 1}}
    await scan_after(sender, clock, minutes=5)
    for phone in phones:
        assert photo_messages(phone) == [TAGGED_MESSAGE, TAGGED_MESSAGE]
    assert await pending(hass, hass_storage) is None


@pytest.mark.parametrize("off", [True, False])
async def test_switch_off_and_expiry_drop_the_tags_too(hass, hass_storage, clock, start, off):
    lib = tagged_library(hass)
    sender = await start()
    sender.async_note_photos(3, TAGGED_BATCH)
    await sender.async_scan()
    assert (await pending(hass, hass_storage))["by_tag"] == {"city-museum": 1, "holiday": 1}
    if off:
        hass.config_entries.async_update_entry(lib, options={**lib.options, CONF_NOTIFY_PHOTOS: False})
        sender.async_options_changed()
        await sender.async_scan()
    else:
        await scan_after(sender, clock, hours=24)
    assert await pending(hass, hass_storage) is None


@pytest.mark.parametrize("prior", [False, True])
async def test_batch_without_a_chosen_tag_adds_no_by_tag_key(hass, hass_storage, clock, start, prior):
    tagged_library(hass)
    sender = await start()
    if prior:
        sender.async_note_photos(1, ("holiday",))
    sender.async_note_photos(2, ("blue", "blue"))
    await sender.async_scan()
    expected = {**batch(3, clock), "by_tag": {"holiday": 1}} if prior else batch(2, clock)
    assert await pending(hass, hass_storage) == expected


async def test_store_with_a_problem_and_waiting_photos(hass, clock, start):
    from tests.test_alert_unreachable import DOWN

    tagged_library(hass, role="client")
    Phone(hass)
    sender = await start()
    sender.async_note_sync(DOWN)
    sender.async_note_photos(3, ("holiday", "holiday", "blue"))
    await sender.async_scan()

    data = sender._data_to_save()
    assert data["photos"] == {**batch(3, clock), "by_tag": {"holiday": 2}}
    assert list(data["problems"]) == ["frame_curator|source_unreachable"]
    print("STORE: " + json.dumps(data))
