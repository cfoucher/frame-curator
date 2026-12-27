"""Approval and setup messages have their own episode for each TV."""
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from homeassistant.config_entries import ConfigEntryState
from homeassistant.helpers.storage import get_internal_store_manager

from custom_components.frame_curator import alert_sender
from custom_components.frame_curator.alert_sender import REAUTH_TITLE, STORE_KEY
from custom_components.frame_curator.alerts import AlertEngine, Seen, is_quiet, load_state
from tests import test_alert_sender as helpers

clock = helpers.clock
senders = helpers.senders
start = helpers.start


def open_problem(hass, frame, kind):
    if kind == "reauth":
        helpers.reauth(hass, helpers.reauth_id(frame.entry_id))
    else:
        frame.mock_state(hass, ConfigEntryState.SETUP_RETRY)


def close_problem(hass, frame, kind):
    if kind == "reauth":
        frame.runtime_data = SimpleNamespace(client=SimpleNamespace(tv_ready=True))
        helpers.delete(hass, helpers.reauth_id(frame.entry_id), "homeassistant")
    else:
        frame.mock_state(hass, ConfigEntryState.LOADED)


def tag(frame, kind):
    return f"frame_curator_{kind}_{frame.entry_id.lower()}"


def key(frame, kind):
    if kind == "reauth":
        return f"homeassistant|{helpers.reauth_id(frame.entry_id)}"
    return f"frame_curator|entry_not_started_{frame.entry_id}"


def two_tvs(hass):
    return [helpers.tv_entry(hass, title=name) for name in ("Kitchen", "Office")]


def assert_named(phone, frames, kind):
    by_tag = {call["data"]["tag"]: call for call in phone.calls}
    assert sorted(phone.tags) == sorted(tag(frame, kind) for frame in frames)
    for frame in frames:
        text = by_tag[tag(frame, kind)]["message"]
        assert frame.title in text
        assert "Also:" not in text
        assert all(other.title not in text for other in frames if other is not frame)


@pytest.fixture(params=["reauth", "setup"])
def kind(request):
    return request.param


async def make_due(hass, sender, clock, frames, kind):
    for frame in frames:
        open_problem(hass, frame, kind)
    await sender.async_scan()
    await helpers.scan_after(sender, clock, minutes=60)


@pytest.mark.parametrize("role", ["primary", "client"])
async def test_two_tvs_due_together_get_distinct_messages(hass, clock, start, kind, role):
    helpers.library(hass, role)
    frames = two_tvs(hass)
    phone = helpers.Phone(hass)
    sender = await start()
    for frame in frames:
        open_problem(hass, frame, kind)
    if role == "client":
        helpers.repair(hass, "library_unreadable")

    await sender.async_scan()
    await helpers.scan_after(sender, clock, minutes=59)
    assert phone.calls == []
    await helpers.scan_after(sender, clock, minutes=1)

    assert_named(phone, frames, kind)
    await sender.async_scan()
    assert_named(phone, frames, kind)


async def test_second_tv_due_within_24_hours_still_sends(hass, clock, start, kind):
    helpers.library(hass)
    first, second = two_tvs(hass)
    phone = helpers.Phone(hass)
    sender = await start()
    await make_due(hass, sender, clock, [first], kind)
    assert len(phone.calls) == 1
    await make_due(hass, sender, clock, [second], kind)

    assert_named(phone, [first, second], kind)


async def test_each_tv_gets_its_own_day_seven_reminder(hass, clock, start, kind):
    helpers.library(hass, "client")
    frames = two_tvs(hass)
    phone = helpers.Phone(hass)
    sender = await start()
    await make_due(hass, sender, clock, frames, kind)
    phone.calls.clear()

    await helpers.scan_after(sender, clock, days=7, minutes=-1)
    assert phone.calls == []
    await helpers.scan_after(sender, clock, minutes=1)

    assert all(call["title"].startswith("Still not solved:") for call in phone.calls)
    assert_named(phone, frames, kind)
    await helpers.scan_after(sender, clock, days=1)
    assert_named(phone, frames, kind)


async def test_each_tv_sends_solved_even_while_the_other_is_down(hass, clock, start, kind):
    helpers.library(hass, "client")
    frames = two_tvs(hass)
    phone = helpers.Phone(hass)
    sender = await start()
    await make_due(hass, sender, clock, frames, kind)
    phone.calls.clear()

    for frame in frames:
        close_problem(hass, frame, kind)
        await sender.async_scan()
        await helpers.scan_after(sender, clock, minutes=14)
        assert phone.calls == []
        await helpers.scan_after(sender, clock, minutes=1)
        assert [call["title"] for call in phone.calls] == ["Solved"]
        assert_named(phone, [frame], kind)
        phone.calls.clear()


async def test_client_retries_only_the_tv_the_second_phone_missed(hass, clock, start, kind):
    helpers.library(hass, "client", actions=(helpers.PHONE, helpers.SECOND))
    frames = two_tvs(hass)
    phone = helpers.Phone(hass)
    second_phone = helpers.Phone(hass, "second_example")
    second_phone.failures = 1
    sender = await start()
    await make_due(hass, sender, clock, frames, kind)
    failed_tag = second_phone.tags[0]

    await helpers.scan_after(sender, clock, minutes=5)

    assert_named(phone, frames, kind)
    assert second_phone.tags == [*phone.tags, failed_tag]


async def test_same_tv_uses_a_different_tag_for_setup_and_approval(hass, clock, start):
    helpers.library(hass, "client")
    frame = helpers.tv_entry(hass)
    phone = helpers.Phone(hass)
    sender = await start()
    await make_due(hass, sender, clock, [frame], "setup")
    await make_due(hass, sender, clock, [frame], "reauth")

    assert phone.tags == [tag(frame, "setup"), tag(frame, "reauth")]


async def test_client_accepts_own_tv_group_but_not_companion_with_same_prefix(hass, clock, start, kind):
    helpers.library(hass, "client")
    helpers.companion(hass)
    frame = helpers.tv_entry(hass)
    phone = helpers.Phone(hass)
    sender = await start()
    helpers.mark(hass, helpers.OTHER, "downloads_failed", f"{kind}_downloads")
    helpers.mark(hass, helpers.OTHER, "other_failed", f"{kind}_{frame.entry_id.lower()}")

    await make_due(hass, sender, clock, [frame], kind)

    assert_named(phone, [frame], kind)


async def test_rollback_does_not_rename_or_replay_companion_with_tv_prefix(
    hass, hass_storage, clock, start, kind,
):
    helpers.library(hass)
    helpers.companion(hass)
    frame = helpers.tv_entry(hass)
    phone = helpers.Phone(hass)
    sender = await start()
    companion_group = f"{kind}_downloads"
    companion_key = f"{helpers.OTHER}|downloads_failed"
    helpers.mark(hass, helpers.OTHER, "downloads_failed", companion_group)
    await make_due(hass, sender, clock, [frame], kind)
    assert len(phone.calls) == 2

    saved = await helpers.stored(hass, hass_storage)
    old = AlertEngine(load_state(saved))
    group, after = ("tv", 60) if kind == "reauth" else ("setup", 0)
    assert set(old.state["groups"]) == {group, companion_group}
    assert old.state["problems"][companion_key]["group"] == companion_group
    now = clock.now + timedelta(minutes=5)
    assert old.step(
        now=now, quiet=is_quiet(now.astimezone(helpers.ZONE)), started_at=now - timedelta(hours=1),
        seen={
            key(frame, kind): Seen(key(frame, kind), True, group, after, "TV", "TV", False),
            companion_key: Seen(companion_key, True, companion_group, 0, "Downloads", "Downloads", False),
        },
        owner=lambda _: "loaded", can_send=True,
    ) == []


async def test_setup_fallback_names_tv_when_translation_lookup_fails(hass, clock, start, monkeypatch):
    helpers.library(hass, "client")
    frame = helpers.tv_entry(hass)
    phone = helpers.Phone(hass)
    sender = await start()
    monkeypatch.setattr(alert_sender.translation, "async_get_translations", AsyncMock(side_effect=RuntimeError("missing")))

    await make_due(hass, sender, clock, [frame], "setup")

    assert_named(phone, [frame], "setup")
    assert phone.calls[0]["title"] == f"{frame.title} did not start"


def seed_legacy(hass, hass_storage, clock, frame, kind, *, delivered):
    """Write a version-1 shared episode using the engine's original contract."""
    group = "tv" if kind == "reauth" else "setup"
    title = REAUTH_TITLE if kind == "reauth" else f"{frame.title} did not start"
    problem_key = key(frame, kind)
    engine = AlertEngine()
    first = clock.now - timedelta(hours=2)
    for now in (first, first + timedelta(hours=1)):
        engine.step(
            now=now, quiet=is_quiet(now.astimezone(helpers.ZONE)),
            started_at=first - timedelta(hours=1),
            seen={problem_key: Seen(problem_key, True, group, 60 if kind == "reauth" else 0, title, frame.title, False)},
            owner=lambda _: "loaded", can_send=True,
        )
    if delivered:
        engine.delivered(group, "problem", first + timedelta(hours=1))
        assert engine.state["problems"][problem_key]["told"]
    hass_storage[STORE_KEY] = helpers.stored_file(engine.state)
    get_internal_store_manager(hass).async_invalidate(STORE_KEY)


async def test_restart_keeps_a_pending_solved_on_its_own_tag(hass, clock, start, kind):
    helpers.library(hass, "client")
    frame = helpers.tv_entry(hass, title="Kitchen")
    phone = helpers.Phone(hass)
    sender = await start()
    await make_due(hass, sender, clock, [frame], kind)
    phone.calls.clear()
    clock.at("2026-05-04T22:00")
    close_problem(hass, frame, kind)
    await sender.async_scan()
    await helpers.scan_after(sender, clock, minutes=15)
    assert phone.calls == []

    sender = await helpers.restart(hass, sender, start)
    await helpers.scan_after(sender, clock, hours=10)

    assert [call["title"] for call in phone.calls] == ["Solved"]
    assert_named(phone, [frame], kind)
    await sender.async_scan()
    assert len(phone.calls) == 1


async def test_upgrade_keeps_old_delivery_and_solved_but_a_new_tv_has_its_own_alert(
    hass, hass_storage, clock, start, kind,
):
    helpers.library(hass, "client")
    first, second = two_tvs(hass)
    seed_legacy(hass, hass_storage, clock, first, kind, delivered=True)
    phone = helpers.Phone(hass)
    open_problem(hass, first, kind)
    sender = await start()
    await sender.async_scan()
    await helpers.scan_after(sender, clock, minutes=60)
    assert phone.calls == []

    await make_due(hass, sender, clock, [second], kind)
    assert_named(phone, [second], kind)

    sender = await helpers.restart(hass, sender, start)
    close_problem(hass, first, kind)
    await sender.async_scan()
    await helpers.scan_after(sender, clock, minutes=15)
    assert phone.calls[-1]["title"] == "Solved"
    assert phone.tags == [tag(second, kind), "frame_curator_tv" if kind == "reauth" else "frame_curator_setup"]
    assert first.title in phone.calls[-1]["message"]
    assert second.title not in phone.calls[-1]["message"]
    await helpers.scan_after(sender, clock, minutes=45)
    assert len(phone.calls) == 2


async def test_legacy_solved_retry_stops_if_approval_returns(hass, hass_storage, clock, start):
    helpers.library(hass, "client", actions=(helpers.PHONE, helpers.SECOND))
    frame = helpers.tv_entry(hass)
    seed_legacy(hass, hass_storage, clock, frame, "reauth", delivered=True)
    phone = helpers.Phone(hass)
    other = helpers.Phone(hass, "second_example")
    other.failures = 1
    open_problem(hass, frame, "reauth")
    sender = await start()
    await sender.async_scan()
    close_problem(hass, frame, "reauth")
    await sender.async_scan()
    await helpers.scan_after(sender, clock, minutes=15)
    assert phone.tags == other.tags == ["frame_curator_tv"]

    open_problem(hass, frame, "reauth")
    await helpers.scan_after(sender, clock, minutes=5)

    assert other.tags == ["frame_curator_tv"]  # only the failed attempt, no stale retry
    await helpers.scan_after(sender, clock, minutes=60)
    assert phone.tags == other.tags == ["frame_curator_tv", tag(frame, "reauth")]


async def test_legacy_solved_retry_stops_if_setup_problem_returns(hass, hass_storage, clock, start):
    helpers.library(hass, "client", actions=(helpers.PHONE, helpers.SECOND))
    frame = helpers.tv_entry(hass)
    seed_legacy(hass, hass_storage, clock, frame, "setup", delivered=True)
    phone = helpers.Phone(hass)
    other = helpers.Phone(hass, "second_example")
    other.failures = 3
    sender = await start()
    await make_due(hass, sender, clock, [frame], "setup")
    assert phone.calls == other.calls == []
    close_problem(hass, frame, "setup")
    await sender.async_scan()
    await helpers.scan_after(sender, clock, minutes=15)
    assert phone.tags == other.tags == ["frame_curator_setup"]

    open_problem(hass, frame, "setup")
    await sender.async_scan()
    await helpers.scan_after(sender, clock, minutes=5)
    await helpers.scan_after(sender, clock, minutes=30)
    assert other.tags == ["frame_curator_setup"] * 3
    await helpers.scan_after(sender, clock, minutes=25)
    assert phone.tags == ["frame_curator_setup", tag(frame, "setup")]

    await helpers.scan_after(sender, clock, minutes=95)  # two hours after the last retry
    assert other.tags == ["frame_curator_setup"] * 3 + [tag(frame, "setup")]


async def test_role_change_drops_pending_retry_with_mixed_tv_and_companion_content(hass, clock, start):
    library = helpers.library(hass, actions=(helpers.PHONE, helpers.SECOND))
    helpers.companion(hass)
    frame = helpers.tv_entry(hass)
    phone = helpers.Phone(hass)
    other = helpers.Phone(hass, "second_example")
    other.failures = 1
    sender = await start()
    open_problem(hass, frame, "setup")
    await sender.async_scan()
    clock.forward(minutes=60)
    helpers.mark(hass, helpers.OTHER, "downloads_failed", f"setup_{frame.entry_id.lower()}")
    await sender.async_scan()
    assert phone.tags == other.tags == [tag(frame, "setup")]
    assert "downloads_failed" in other.calls[0]["title"] + other.calls[0]["message"]

    hass.config_entries.async_update_entry(library, data={"kind": "library", "role": "client"})
    await helpers.scan_after(sender, clock, minutes=5)

    assert other.tags == [tag(frame, "setup")]


async def test_upgrade_moves_an_unsent_episode_without_resetting_its_age(hass, hass_storage, clock, start):
    helpers.library(hass)
    frame = helpers.tv_entry(hass)
    seed_legacy(hass, hass_storage, clock, frame, "reauth", delivered=False)
    open_problem(hass, frame, "reauth")
    phone = helpers.Phone(hass)
    sender = await start()

    await sender.async_scan()

    assert_named(phone, [frame], "reauth")


async def test_upgrade_keeps_legacy_solved_when_the_only_remaining_problem_moves(hass, hass_storage, clock, start):
    helpers.library(hass)
    first, second = two_tvs(hass)
    clock.at("2026-05-04T12:00")
    engine = AlertEngine()
    old_first, old_second = (
        Seen(key(frame, "reauth"), True, "tv", 60, REAUTH_TITLE, frame.title, False) for frame in (first, second)
    )

    def old_scan(minutes_ago, item):
        now = clock.now - timedelta(minutes=minutes_ago)
        return engine.step(
            now=now, quiet=is_quiet(now.astimezone(helpers.ZONE)), started_at=clock.now - timedelta(hours=4),
            seen={item.key: item}, owner=lambda _: "loaded", can_send=True,
        )

    old_scan(180, old_first)
    assert len(old_scan(120, old_first)) == 1
    engine.delivered("tv", "problem", clock.now - timedelta(hours=2))
    old_scan(15, old_second)
    assert old_scan(0, old_second) == []
    hass_storage[STORE_KEY] = helpers.stored_file(engine.state)
    get_internal_store_manager(hass).async_invalidate(STORE_KEY)

    open_problem(hass, second, "reauth")
    phone = helpers.Phone(hass)
    sender = await start()
    await sender.async_scan()

    assert [call["title"] for call in phone.calls] == ["Solved"]
    assert phone.tags == ["frame_curator_tv"]
    phone.calls.clear()
    await helpers.scan_after(sender, clock, minutes=45)
    assert_named(phone, [second], "reauth")


async def test_rollback_reader_keeps_told_records_without_replaying_messages(
    hass, hass_storage, clock, start, kind,
):
    helpers.library(hass, "client")
    frames = two_tvs(hass)
    phone = helpers.Phone(hass)
    sender = await start()
    await make_due(hass, sender, clock, frames, kind)
    assert_named(phone, frames, kind)

    saved = await helpers.stored(hass, hass_storage)
    assert hass_storage[STORE_KEY]["version"] == 1
    # Both older releases load only these two fields. They read active
    # approval and setup Repairs under their shared group names.
    old = AlertEngine(load_state(saved))
    group, after = ("tv", 60) if kind == "reauth" else ("setup", 0)
    assert set(old.state["groups"]) == {group}
    assert {k: r["told"] for k, r in old.state["problems"].items()} == {key(frame, kind): True for frame in frames}
    now = clock.now + timedelta(hours=1)
    assert old.step(
        now=now, quiet=is_quiet(now.astimezone(helpers.ZONE)), started_at=clock.now,
        seen={k: Seen(k, True, group, after, r["title"], r["body"], False)
              for k, r in old.state["problems"].items()},
        owner=lambda _: "loaded", can_send=True,
    ) == []


async def test_rollback_keeps_latest_delivery_reminder_due(hass, hass_storage, clock, start, kind):
    helpers.library(hass, "client")
    first, second = two_tvs(hass)
    phone = helpers.Phone(hass)
    sender = await start()
    await make_due(hass, sender, clock, [first], kind)
    await make_due(hass, sender, clock, [second], kind)
    phone.calls.clear()
    await helpers.scan_after(sender, clock, days=7, hours=-1)
    assert_named(phone, [first], kind)

    old = AlertEngine(load_state(await helpers.stored(hass, hass_storage)))
    group, after = ("tv", 60) if kind == "reauth" else ("setup", 0)
    now = clock.now + timedelta(hours=1)
    messages = old.step(
        now=now, quiet=is_quiet(now.astimezone(helpers.ZONE)), started_at=clock.now,
        seen={k: Seen(k, True, group, after, r["title"], r["body"], False)
              for k, r in old.state["problems"].items()},
        owner=lambda _: "loaded", can_send=True,
    )

    assert [(message.kind, message.group) for message in messages] == [("reminder", group)]
