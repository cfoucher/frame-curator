"""A client home cannot reach the primary for 24 hours: one message, then Solved."""
import json
from copy import deepcopy
from datetime import timedelta
from pathlib import Path

import aiohttp
import pytest
from homeassistant.config_entries import ConfigEntryState
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.storage import get_internal_store_manager
from homeassistant.util import dt as dt_util

from custom_components.frame_curator import alert_sender
from custom_components.frame_curator.alert_sender import ALERT_SENDER_KEY, STORE_KEY, UNREACHABLE_KEY
from custom_components.frame_curator.alerts import AlertEngine
from custom_components.frame_curator.const import CONF_SOURCE_URL, DOMAIN
from custom_components.frame_curator.sync import SyncStatus
from tests import test_alert_sender as sender_tests
from tests import test_library_runtime as runtime_tests
from tests.ha_helpers import async_fire_time_changed
from tests.test_alert_sender import (
    OTHER,
    PHONE,
    RECORD,
    SECOND,
    Phone,
    companion,
    library,
    mark,
    restart,
    scan_after,
    settle,
    stored,
    stored_file,
)
from tests.test_source_health import refusing_client, synced

pytestmark = pytest.mark.no_library
cache_root, http = runtime_tests.cache_root, runtime_tests.http
clock, senders, start = sender_tests.clock, sender_tests.senders, sender_tests.start

COMPONENT = Path(__file__).parents[1] / "custom_components" / "frame_curator"
TITLE = "No connection to the main home"
BODY = "This home could not reach the main home for at least 24 hours. Photos may be out of date."
TAG = "frame_curator_source_unreachable"
KEY_REFUSED = f"{DOMAIN}|key_refused"
DOWN = SyncStatus(None, 0, 0, 0, "x", error_code="source", unreachable=True)
UP = SyncStatus(None, 0, 0, 0, None)
IMAGE_FAILED = SyncStatus(None, 0, 0, 0, "x", error_code="file")
TOO_OLD = SyncStatus(None, 0, 0, 0, None, source_min_client="999.0.0")
REFUSED = SyncStatus(None, 0, 0, 0, "x", error_code="key_refused")
ERROR = SyncStatus(None, 0, 0, 0, "x", error_code="source")
LOCAL = SyncStatus(None, 0, 0, 0, "x", error_code="internal")


def outage(data) -> dict | None:
    return data["problems"].get(UNREACHABLE_KEY)


def titles(phone) -> list[str]:
    return [call["title"] for call in phone.calls]


async def note(sender, status) -> None:
    sender.async_note_sync(status)
    await sender.async_scan()


async def told(hass, clock, start):
    lib = library(hass, "client")
    phone = Phone(hass)
    sender = await start()
    await note(sender, DOWN)
    await scan_after(sender, clock, hours=24)
    assert len(phone.calls) == 1
    return sender, phone, lib


async def test_24_hours_without_the_primary_send_one_message(hass, clock, start):
    library(hass, "client")
    phone = Phone(hass)
    sender = await start()
    await note(sender, DOWN)
    await scan_after(sender, clock, hours=23, minutes=59)
    assert phone.calls == []

    await scan_after(sender, clock, minutes=1)
    assert [(call["title"], call["message"]) for call in phone.calls] == [(TITLE, BODY)]
    assert phone.calls[0]["data"] == {"tag": TAG}
    await scan_after(sender, clock, hours=24)
    assert len(phone.calls) == 1
    assert sender.problems() == []
    assert ir.async_get(hass).async_get_issue(DOMAIN, "source_unreachable") is None


@pytest.mark.parametrize("reply", [UP, IMAGE_FAILED, TOO_OLD, REFUSED, ERROR])
async def test_one_reply_ends_an_outage_that_no_phone_heard_of(hass, hass_storage, clock, start, reply):
    library(hass, "client")
    phone = Phone(hass)
    sender = await start()
    await note(sender, DOWN)
    clock.forward(hours=12)
    await note(sender, reply)
    assert outage(await stored(hass, hass_storage)) is None

    clock.forward(minutes=10)
    await note(sender, DOWN)
    await scan_after(sender, clock, hours=23, minutes=59)
    assert phone.calls == []
    await scan_after(sender, clock, minutes=1)
    assert len(phone.calls) == 1


@pytest.mark.parametrize("status", [LOCAL, None])
@pytest.mark.parametrize("hours", [2, 30])
async def test_a_local_error_or_a_reload_keeps_the_time_and_sends_nothing(hass, clock, start, status, hours):
    library(hass, "client")
    phone = Phone(hass)
    sender = await start()
    await note(sender, DOWN)
    clock.forward(hours=23)
    await note(sender, status)

    await scan_after(sender, clock, hours=hours)
    assert phone.calls == []
    await note(sender, DOWN)
    assert len(phone.calls) == 1


async def test_the_message_waits_for_the_morning(hass, clock, start):
    library(hass, "client")
    phone = Phone(hass)
    sender = await start()
    clock.at("2026-05-04T23:00")
    await note(sender, DOWN)
    await scan_after(sender, clock, hours=24)
    assert phone.calls == []

    clock.at("2026-05-06T08:05")
    await sender.async_scan()
    assert len(phone.calls) == 1


async def test_a_sync_that_works_before_the_morning_sends_nothing(hass, clock, start):
    library(hass, "client")
    phone = Phone(hass)
    sender = await start()
    clock.at("2026-05-04T23:00")
    await note(sender, DOWN)
    await scan_after(sender, clock, hours=24)

    clock.forward(hours=2)
    await note(sender, UP)
    clock.at("2026-05-06T08:05")
    await sender.async_scan()

    assert phone.calls == []


async def test_without_a_phone_nothing_is_sent(hass, hass_storage, clock, start):
    library(hass, "client", actions=())
    sender = await start()
    await note(sender, DOWN)
    await scan_after(sender, clock, hours=24)

    assert outage(await stored(hass, hass_storage))["told"] is False


async def test_after_a_stop_of_30_hours_the_message_waits_for_a_failed_sync_and_the_grace(hass, hass_storage, clock, start):
    library(hass, "client")
    phone = Phone(hass)
    sender = await start()
    mark(hass, DOMAIN, "key_refused", "key_refused")
    await note(sender, DOWN)
    assert len(phone.calls) == 1
    first_seen = outage(await stored(hass, hass_storage))["first_seen"]

    clock.forward(hours=30)
    sender = await restart(hass, sender, start)
    sender.started_at = None
    await sender.async_scan()
    sender.started_at = clock.now
    await scan_after(sender, clock, minutes=20)
    assert len(phone.calls) == 1

    await note(sender, DOWN)
    assert titles(phone)[1:] == [TITLE]
    data = await stored(hass, hass_storage)
    assert outage(data)["first_seen"] == first_seen
    assert KEY_REFUSED in data["problems"]


async def test_a_failed_sync_in_the_first_15_minutes_after_a_start_waits(hass, clock, start):
    library(hass, "client")
    phone = Phone(hass)
    sender = await start()
    await note(sender, DOWN)
    clock.forward(hours=30)
    sender = await restart(hass, sender, start)
    sender.started_at = clock.now

    await note(sender, DOWN)
    assert phone.calls == []
    await scan_after(sender, clock, minutes=15)
    assert len(phone.calls) == 1


async def test_a_sync_that_works_after_a_stop_of_30_hours_sends_nothing(hass, hass_storage, clock, start):
    library(hass, "client")
    phone = Phone(hass)
    sender = await start()
    await note(sender, DOWN)
    clock.forward(hours=30)
    sender = await restart(hass, sender, start)
    sender.started_at = clock.now

    await note(sender, UP)
    await scan_after(sender, clock, minutes=20)

    assert phone.calls == []
    assert outage(await stored(hass, hass_storage)) is None


async def test_no_second_message_after_a_restart(hass, clock, start):
    sender, phone, _lib = await told(hass, clock, start)
    sender = await restart(hass, sender, start)
    sender.started_at = clock.now
    await note(sender, DOWN)
    await scan_after(sender, clock, minutes=20)
    assert len(phone.calls) == 1


async def test_solved_once_after_15_minutes_without_a_failure(hass, hass_storage, clock, start):
    sender, phone, _lib = await told(hass, clock, start)
    await note(sender, UP)
    await scan_after(sender, clock, minutes=14)
    assert len(phone.calls) == 1
    await scan_after(sender, clock, minutes=1)
    await scan_after(sender, clock, hours=1)

    assert titles(phone) == [TITLE, "Solved"]
    assert phone.calls[1]["data"] == {"tag": TAG}
    assert outage(await stored(hass, hass_storage)) is None


@pytest.mark.parametrize("status", [REFUSED, ERROR, LOCAL, None])
async def test_only_a_sync_that_works_gives_solved(hass, clock, start, status):
    sender, phone, _lib = await told(hass, clock, start)
    await note(sender, status)
    await scan_after(sender, clock, hours=30)
    assert len(phone.calls) == 1

    await note(sender, UP)
    await scan_after(sender, clock, minutes=15)
    assert titles(phone) == [TITLE, "Solved"]


async def test_a_failure_10_minutes_after_a_good_sync_keeps_the_outage_open(hass, clock, start):
    sender, phone, _lib = await told(hass, clock, start)
    await note(sender, UP)
    clock.forward(minutes=10)
    await note(sender, DOWN)
    await scan_after(sender, clock, hours=24)
    assert len(phone.calls) == 1

    await note(sender, UP)
    await scan_after(sender, clock, minutes=15)
    assert titles(phone) == [TITLE, "Solved"]


async def test_a_failure_at_night_drops_the_solved_that_waits_for_the_morning(hass, clock, start):
    sender, phone, _lib = await told(hass, clock, start)
    clock.at("2026-05-05T22:30")
    await note(sender, UP)
    await scan_after(sender, clock, minutes=16)

    clock.forward(hours=2)
    await note(sender, DOWN)
    clock.at("2026-05-06T08:05")
    await sender.async_scan()

    assert len(phone.calls) == 1


@pytest.mark.parametrize(("result", "expected"), [(UP, [TITLE, "Solved"]), (DOWN, [TITLE])])
async def test_a_waiting_solved_is_held_after_a_restart_until_a_sync_says_more(hass, clock, start, result, expected):
    sender, phone, _lib = await told(hass, clock, start)
    clock.at("2026-05-05T22:30")
    await note(sender, UP)
    await scan_after(sender, clock, minutes=16)

    sender = await restart(hass, sender, start)
    sender.started_at = clock.now
    clock.at("2026-05-06T09:00")
    await sender.async_scan()
    assert len(phone.calls) == 1
    await note(sender, result)
    assert titles(phone) == expected


async def test_a_retry_for_a_second_phone_waits_while_the_state_is_not_known(hass, clock, start):
    library(hass, "client", actions=(PHONE, SECOND))
    Phone(hass)
    second = Phone(hass, "second_example")
    second.failures = 1
    sender = await start()
    await note(sender, DOWN)
    await scan_after(sender, clock, hours=24)

    await note(sender, None)
    await scan_after(sender, clock, minutes=10)
    assert len(second.calls) == 1
    await note(sender, DOWN)
    assert len(second.calls) == 2


def scanner_timer(hass, clock):
    at = dt_util.utcnow()

    async def timer(**gap) -> None:
        nonlocal at
        clock.forward(**gap)
        at += timedelta(minutes=5)
        async_fire_time_changed(hass, at)
        await settle(hass)

    return timer


async def test_a_home_that_becomes_a_primary_hears_no_more_of_it(hass, hass_storage, clock, start):
    lib = library(hass, "client", actions=(PHONE, SECOND))
    phone, second = Phone(hass), Phone(hass, "second_example")
    second.failures = 99
    sender = await start(triggers=True)
    timer = scanner_timer(hass, clock)
    sender.async_note_sync(DOWN)
    await settle(hass)
    await timer(hours=24)
    calls = len(second.calls)
    assert calls == 1

    hass.config_entries.async_update_entry(lib, data={"kind": "library", "role": "primary"})
    await timer(minutes=20)

    assert len(phone.calls) == 1 and len(second.calls) == calls
    data = await stored(hass, hass_storage)
    assert (data["problems"], data["groups"]) == ({}, {})


async def test_a_primary_starts_no_outage(hass, hass_storage, clock, start):
    library(hass, "primary")
    sender = await start()
    await note(sender, DOWN)
    assert outage(await stored(hass, hass_storage)) is None


async def test_removing_the_library_forgets_the_outage(hass, hass_storage, clock, start):
    """The sender's own triggers run without calling a scan directly."""
    lib = library(hass, "client")
    phone = Phone(hass)
    sender = await start(triggers=True)
    timer = scanner_timer(hass, clock)

    sender.async_note_sync(DOWN)
    await settle(hass)
    await timer(hours=24)
    assert len(phone.calls) == 1

    lib.mock_state(hass, ConfigEntryState.NOT_LOADED)
    await hass.config_entries.async_remove(lib.entry_id)
    await timer(minutes=5)
    assert outage(await stored(hass, hass_storage)) is None

    library(hass, "client")
    sender.async_note_sync(UP)
    await settle(hass)
    await timer(minutes=20)
    assert len(phone.calls) == 1


async def test_a_companion_mark_with_this_group_is_not_sent_in_a_client_home(hass, start):
    library(hass, "client")
    companion(hass)
    phone = Phone(hass)
    sender = await start()
    mark(hass, OTHER, "anything_failed", "source_unreachable")
    await sender.async_scan()
    assert phone.calls == []


async def test_4_9_0_reads_the_store_and_drops_the_outage(hass, hass_storage, clock, start):
    library(hass, "client")
    sender = await start()
    await note(sender, DOWN)
    data = deepcopy(await stored(hass, hass_storage))

    assert set(data) == {"domains", "owners", "problems", "groups"}
    state, _domains, _owners = alert_sender._unpack(data)
    engine = AlertEngine(state)
    groups = {record["group"] for record in state["problems"].values()}
    engine.restrict({group for group in groups if alert_sender._client_group(group)})
    assert (engine.state["problems"], engine.state["groups"]) == ({}, {})


async def test_a_store_of_4_9_0_is_read_and_keeps_its_problems(hass, hass_storage, clock, start):
    library(hass, "client")
    Phone(hass)
    mark(hass, DOMAIN, "key_refused", "key_refused")
    hass_storage[STORE_KEY] = stored_file(
        {"domains": [], "owners": {}, "groups": {}, "problems": {KEY_REFUSED: {**RECORD, "group": "key_refused"}}}
    )
    get_internal_store_manager(hass).async_invalidate(STORE_KEY)

    sender = await start()
    await note(sender, DOWN)

    data = await stored(hass, hass_storage)
    assert data["problems"][KEY_REFUSED]["first_seen"] == RECORD["first_seen"]
    assert outage(data)["after_minutes"] == 1440


async def test_a_sync_that_cannot_connect_reaches_the_sender(http, hass, cache_root, aioclient_mock):
    entry = runtime_tests._client_entry()
    aioclient_mock.get(entry.options[CONF_SOURCE_URL] + runtime_tests.SHARE, exc=aiohttp.ClientConnectionError())
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await synced(hass, entry)
    sender = hass.data[DOMAIN][ALERT_SENDER_KEY]
    assert sender._reach == "down"

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert sender._reach is None


async def test_a_refused_key_is_a_reply(http, hass, cache_root, aioclient_mock):
    entry = await refusing_client(hass, aioclient_mock)
    assert hass.data[DOMAIN][ALERT_SENDER_KEY]._reach == "reply"
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)


@pytest.mark.parametrize(
    ("path", "title", "body"),
    [
        ("strings.json", TITLE, BODY),
        ("translations/en.json", TITLE, BODY),
        (
            "translations/de.json",
            "Keine Verbindung zum Haupthaushalt",
            "Dieser Haushalt konnte den Haupthaushalt mindestens 24 Stunden lang nicht erreichen. "
            "Fotos sind möglicherweise nicht aktuell.",
        ),
    ],
)
def test_message_texts(path, title, body):
    issues = json.loads((COMPONENT / path).read_text(encoding="utf-8"))["issues"]
    assert issues["source_unreachable"] == {"title": title, "description": body}


async def test_solved_says_that_the_main_home_is_reached_again(hass, clock, start):
    sender, phone, _lib = await told(hass, clock, start)
    await note(sender, UP)
    await scan_after(sender, clock, minutes=15)

    assert (phone.calls[-1]["title"], phone.calls[-1]["message"]) == (
        "Solved", "This home can reach the main home again.",
    )
    assert phone.tags == [TAG, TAG]


async def test_no_reminder_after_7_days(hass, clock, start):
    sender, phone, _lib = await told(hass, clock, start)
    await scan_after(sender, clock, days=8)
    assert len(phone.calls) == 1


@pytest.mark.parametrize(
    ("path", "title", "body"),
    [
        ("strings.json", "Solved", "This home can reach the main home again."),
        ("translations/en.json", "Solved", "This home can reach the main home again."),
        ("translations/de.json", "Behoben", "Dieser Haushalt kann den Haupthaushalt wieder erreichen."),
    ],
)
def test_solved_texts(path, title, body):
    issues = json.loads((COMPONENT / path).read_text(encoding="utf-8"))["issues"]
    assert issues["source_reached"] == {"title": title, "description": body}
