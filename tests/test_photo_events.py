"""Local photo addition events from committed library syncs."""

from __future__ import annotations

import asyncio
import sqlite3
from contextlib import closing
from datetime import timedelta
from unittest.mock import MagicMock

import pytest
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import EVENT_HOMEASSISTANT_STARTED, EVENT_STATE_CHANGED, STATE_UNAVAILABLE
from homeassistant.core import CoreState, callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.translation import async_get_translations
from homeassistant.setup import async_setup_component

from custom_components.frame_curator import PLATFORMS, library_runtime
from custom_components.frame_curator import event as library_event
from custom_components.frame_curator.alert_sender import ALERT_SENDER_KEY, PHOTOS_TITLE
from custom_components.frame_curator.api import SamsungFrameClient
from custom_components.frame_curator.const import (
    CONF_DUID,
    CONF_FOCUS_BACKFILL,
    CONF_KIND,
    CONF_NOTIFY_ACTIONS,
    CONF_NOTIFY_PHOTO_TAGS,
    CONF_NOTIFY_PHOTOS,
    CONF_NOTIFY_QUIET_HOURS,
    DOMAIN,
    KIND_FRAME,
    LIBRARY_UNIQUE_ID,
    ROLE_CLIENT,
    ROLE_PRIMARY,
)
from custom_components.frame_curator.roles import library_runtime as loaded_library

from .ha_helpers import MockConfigEntry
from .test_alert_sender import PHONE, Clock, Phone
from .test_library_runtime import _client_entry, _primary
from .test_sync import FakeClient, FakeFrame, _change, _replica, _row, _seed_replica, _sync

pytestmark = pytest.mark.no_library


def test_only_the_library_has_the_event_platform():
    assert "event" in library_runtime.LIBRARY_PLATFORMS
    assert "event" not in PLATFORMS


def _batches():
    return [
        _change("E", 0, [], full=True),
        _change("E", 2, [_row("a.jpg", 1), _row("a.jpg", 1), _row("b.jpg", 2)]),
        _change("E", 3, [_row("renamed.jpg", 3)], deleted=["a.jpg"]),
    ]


@pytest.mark.parametrize("frame_count", [0, 2])
async def test_additions_after_empty_baseline(hass, tmp_path, frame_count):
    client = FakeClient(_batches())
    frames = [FakeFrame([]) for _ in range(frame_count)]
    sync, _, _ = _sync(hass, tmp_path, client, frames)
    counts = []
    frames_before_notification = []

    def broken_listener(_count):
        raise RuntimeError("listener failed")

    def observe(count):
        counts.append(count)
        frames_before_notification.append([len(frame.results) for frame in frames])

    sync.add_photos_listener(broken_listener)
    unsubscribe = sync.add_photos_listener(observe)

    for _ in range(3):
        assert (await sync.run()).last_error is None

    assert counts == [2, 1]
    assert frames_before_notification == [[0] * frame_count, [1] * frame_count]
    assert all(len(frame.results) == 2 for frame in frames)

    unsubscribe()
    client.responses.append(_change("E", 4, [_row("a.jpg", 4)]))
    assert (await sync.run()).last_error is None
    assert counts == [2, 1]


@pytest.fixture
async def source(hass, tmp_path, monkeypatch):
    assert await async_setup_component(hass, "http", {})
    config_dir = tmp_path / "config"
    config_dir.mkdir()
    hass.config.config_dir = str(config_dir)
    client = FakeClient([])
    monkeypatch.setattr(library_runtime, "_build_client", lambda *_args: client)
    monkeypatch.setattr(library_runtime, "CACHE_DIR", tmp_path / "cache")
    return client


@pytest.fixture
def event_updates(hass):
    updates = []

    @callback
    def on_change(event):
        state = event.data["new_state"]
        old = event.data["old_state"]
        # Initial and restored entity state can report the last event. Only
        # retain a fresh timestamp from an entity that was already present.
        if (
            state is not None
            and state.domain == "event"
            and old is not None
            and old.state != STATE_UNAVAILABLE
            and state.state != old.state
            and "count" in state.attributes
        ):
            updates.append(state)

    unsub = hass.bus.async_listen(EVENT_STATE_CHANGED, on_change)
    yield updates
    unsub()


def _event_entry(hass, entry):
    registry = er.async_get(hass)
    event_id = registry.async_get_entity_id("event", DOMAIN, f"{entry.entry_id}_photos_added")
    assert event_id is not None
    return registry.async_get(event_id)


@pytest.mark.parametrize("state", [CoreState.not_running, CoreState.starting])
async def test_frame_setup_does_not_consume_photo_addition_before_start(
    hass, source, event_updates, monkeypatch, state
):
    async def asleep(client):
        """Answer the connect loop without opening a TV connection."""

    monkeypatch.setattr(SamsungFrameClient, "async_connect_and_pair", asleep)
    replica_path = hass.config.path("frame_curator", "library_replica.db")
    await hass.async_add_executor_job(library_runtime._prepare_replica, replica_path)
    await hass.async_add_executor_job(
        _seed_replica, replica_path, _change("E", 1, [_row("baseline.jpg", 1)], full=True)
    )
    source.responses.append(_change("E", 2, [_row("new.jpg", 2)]))
    library = _client_entry()
    assert await async_setup_component(hass, DOMAIN, {})
    library.add_to_hass(hass)

    hass.set_state(state)
    try:
        assert await hass.config_entries.async_setup(library.entry_id)
        frame = MockConfigEntry(
            domain=DOMAIN,
            title="Lounge",
            data={CONF_KIND: KIND_FRAME, CONF_DUID: "uuid:lounge", "host": "lounge.local", "token": "secret-token"},
            version=4,
            minor_version=2,
        )
        frame.add_to_hass(hass)
        assert await hass.config_entries.async_setup(frame.entry_id)
        frame.runtime_data.frame.request_sync()
        await hass.async_block_till_done(wait_background_tasks=True)
        early_calls = source.calls.copy()
        early_events = event_updates.copy()
    finally:
        hass.set_state(CoreState.running)

    hass.bus.async_fire(EVENT_HOMEASSISTANT_STARTED)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert await hass.config_entries.async_unload(frame.entry_id)
    assert await hass.config_entries.async_unload(library.entry_id)
    assert early_calls == []
    assert early_events == []
    assert source.calls == [(1, "E", None)]
    (update,) = event_updates
    assert update.entity_id == _event_entry(hass, library).entity_id
    assert update.attributes["count"] == 1


@pytest.mark.parametrize("role", [ROLE_PRIMARY, ROLE_CLIENT])
@pytest.mark.parametrize("frame_count", [0, 2])
async def test_library_event_lifecycle(hass, tmp_path, source, event_updates, role, frame_count):
    source.responses.extend(_batches())
    entry = _primary(tmp_path)[0] if role == ROLE_PRIMARY else _client_entry()
    entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        entry, options={**entry.options, CONF_FOCUS_BACKFILL: False}
    )

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    event = _event_entry(hass, entry)
    assert event.entity_id == "event.frame_curator_library_photos_added"
    device = dr.async_get(hass).async_get(event.device_id)
    assert device.identifiers == {(DOMAIN, LIBRARY_UNIQUE_ID)}
    assert hass.states.get(event.entity_id).attributes["event_types"] == ["photos_added"]
    assert event_updates == []
    assert source.calls == [(None, None, None)]
    name_key = f"component.{DOMAIN}.entity.event.photos_added.name"
    assert (await async_get_translations(hass, "en", "entity", [DOMAIN]))[name_key] == "Photos added"
    assert (await async_get_translations(hass, "de", "entity", [DOMAIN]))[name_key] == "Fotos hinzugef\u00fcgt"

    runtime = entry.runtime_data
    for index in range(frame_count):
        runtime.register_frame(str(index), FakeFrame([]))
    counts = []
    unsubscribe = runtime.sync.add_photos_listener(counts.append)
    assert (await runtime.sync.run()).last_error is None
    assert (await runtime.sync.run()).last_error is None
    await hass.async_block_till_done()

    assert counts == [2, 1]
    assert [state.entity_id for state in event_updates] == [event.entity_id] * 2
    assert [state.attributes["count"] for state in event_updates] == [2, 1]

    unsubscribe()
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    assert hass.states.get(event.entity_id).state == STATE_UNAVAILABLE


def _execute(path, sql):
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.executescript(sql)


async def test_primary_hands_over_the_tags_of_its_own_additions(hass, tmp_path, source, event_updates):
    source.responses.extend([
        _change("E", 1, [], full=True),
        _change("E", 3, [_row("a.jpg", 2, "blue"), _row("b.jpg", 3, "holiday")]),
    ])
    entry = _primary(tmp_path)[0]
    entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(entry, options={**entry.options, CONF_FOCUS_BACKFILL: False})
    await _set_up(hass, entry)
    sync = entry.runtime_data.sync
    batches = []
    sync.add_photo_tags_listener(lambda count, tags: batches.append((count, tags)))

    assert (await sync.run()).last_error is None
    await hass.async_block_till_done(wait_background_tasks=True)

    assert batches == [(2, ("blue", "holiday"))]
    (update,) = event_updates
    assert update.attributes == {
        "event_type": "photos_added",
        "count": 2,
        "event_types": ["photos_added"],
        "friendly_name": "Frame Curator library Photos added",
    }
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_no_replay_or_false_additions(hass, source, event_updates, monkeypatch):
    source.responses.append(_change("E", 1, [_row("a.jpg", 1)], full=True))
    entry = _client_entry()
    entry.add_to_hass(hass)
    counts = []
    forward = hass.config_entries.async_forward_entry_setups

    async def forward_and_listen(config_entry, platforms):
        await forward(config_entry, platforms)
        config_entry.runtime_data.sync.add_photos_listener(counts.append)

    monkeypatch.setattr(hass.config_entries, "async_forward_entry_setups", forward_and_listen)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    runtime = entry.runtime_data
    path = runtime.replica_path
    event = _event_entry(hass, entry)

    # A rebuild can keep the old epoch while losing the revision baseline.
    await hass.async_add_executor_job(
        _execute, path, "DELETE FROM replica; DELETE FROM replica_meta WHERE key = 'revision';"
    )
    source.responses.extend(
        [
            _change("E", 1, [_row("a.jpg", 1)], full=True),
            _change("E2", 2, [_row("b.jpg", 1), _row("c.jpg", 2)], full=True),
            _change("E2", 3, [_row("c.jpg", 3, tags="blue")]),
            _change("E2", 4, [], deleted=["b.jpg"]),
            None,
        ]
    )
    for _ in range(4):
        assert (await runtime.sync.run()).last_error is None
    runtime.register_frame("frame", FakeFrame(["c.jpg"]))
    assert (await runtime.sync.run()).last_error is None
    assert source.downloads == ["c.jpg"]

    await hass.async_add_executor_job(
        _execute,
        path,
        """
        CREATE TRIGGER fail_revision BEFORE INSERT ON replica_meta
        WHEN NEW.key = 'revision'
        BEGIN
            SELECT RAISE(ABORT, 'fail replica apply');
        END;
        """,
    )
    source.responses.extend([_change("E2", 5, [_row("rolled-back.jpg", 5)]), None])
    assert (await runtime.sync.run()).last_error == "sync failed: IntegrityError"
    state, rows = await hass.async_add_executor_job(_replica, path)
    assert state == ("E2", 4)
    assert [row["name"] for row in rows] == ["c.jpg"]
    await hass.async_add_executor_job(_execute, path, "DROP TRIGGER fail_revision;")
    assert (await runtime.sync.run()).last_error is None

    source.responses.append(
        _change("E2", 5, [_row("c.jpg", 3, tags="blue"), _row("b.jpg", 5)], full=True)
    )
    source.entered.clear()
    source.gate = asyncio.Event()
    runtime.sync.request_run()
    await asyncio.wait_for(source.entered.wait(), 5)
    assert await hass.config_entries.async_unload(entry.entry_id)
    source.gate.set()
    await runtime.sync.run()
    await hass.async_block_till_done()
    assert counts == []
    assert event_updates == []

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert counts == [1]
    (update,) = event_updates
    assert update.entity_id == event.entity_id
    assert update.attributes == {
        "event_type": "photos_added",
        "count": 1,
        "event_types": ["photos_added"],
        "friendly_name": "Frame Curator library Photos added",
    }
    assert type(update.attributes["count"]) is int

    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert counts == [1]
    assert event_updates == [update]
    assert _event_entry(hass, entry).entity_id == event.entity_id
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_failed_event_platform_keeps_the_library_running(hass, source, event_updates, monkeypatch, caplog):
    source.responses.extend(_batches())
    entry = _client_entry()
    entry.add_to_hass(hass)

    async def fail_event_setup(hass, entry, async_add_entities):
        raise RuntimeError("event platform failed")

    monkeypatch.setattr(library_event, "async_setup_entry", fail_event_setup)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert entry.state is ConfigEntryState.LOADED
    assert "Error while setting up frame_curator platform for event" in caplog.text
    runtime = entry.runtime_data
    assert loaded_library(hass) is runtime
    assert (await runtime.sync.run()).last_error is None
    await hass.async_block_till_done()
    state, _ = await hass.async_add_executor_job(_replica, runtime.replica_path)
    assert state == ("E", 2)
    registry = er.async_get(hass)
    problem = registry.async_get_entity_id("binary_sensor", DOMAIN, f"{entry.entry_id}_problem")
    assert hass.states.get(problem).state == "off"
    images = registry.async_get_entity_id("sensor", DOMAIN, f"{entry.entry_id}_images")
    assert hass.states.get(images).state == "2"
    assert event_updates == []

    assert await hass.config_entries.async_unload(entry.entry_id)
    assert loaded_library(hass) is None


async def test_disabled_photo_event_does_not_block_sync(hass, source, event_updates):
    entry = _client_entry()
    entry.add_to_hass(hass)
    event = er.async_get(hass).async_get_or_create(
        "event",
        DOMAIN,
        f"{entry.entry_id}_photos_added",
        config_entry=entry,
        disabled_by=er.RegistryEntryDisabler.USER,
    )
    source.responses.extend(_batches())

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    runtime = entry.runtime_data
    assert loaded_library(hass) is runtime
    assert (await runtime.sync.run()).last_error is None
    state, rows = await hass.async_add_executor_job(_replica, runtime.replica_path)
    assert state == ("E", 2)
    assert [row["name"] for row in rows] == ["a.jpg", "b.jpg"]
    assert hass.states.get(event.entity_id) is None
    assert event_updates == []
    assert await hass.config_entries.async_unload(entry.entry_id)


@pytest.mark.parametrize("role", [ROLE_PRIMARY, ROLE_CLIENT])
async def test_a_sync_requested_while_platforms_load_keeps_the_addition(
    hass, tmp_path, source, event_updates, monkeypatch, role
):
    """A frame or an action can ask for a sync before the event entity listens."""
    replica_path = hass.config.path("frame_curator", "library_replica.db")
    await hass.async_add_executor_job(library_runtime._prepare_replica, replica_path)
    await hass.async_add_executor_job(
        _seed_replica, replica_path, _change("E", 1, [_row("baseline.jpg", 1)], full=True)
    )
    source.responses.append(_change("E", 2, [_row("new.jpg", 2)]))
    entry = _primary(tmp_path)[0] if role == ROLE_PRIMARY else _client_entry()
    entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(entry, options={**entry.options, CONF_FOCUS_BACKFILL: False})
    forward = hass.config_entries.async_forward_entry_setups
    early_calls = []

    async def request_then_forward(config_entry, platforms):
        config_entry.runtime_data.sync.request_run()
        await config_entry.runtime_data.sync.run()
        await hass.async_block_till_done(wait_background_tasks=True)
        early_calls.extend(source.calls)
        await forward(config_entry, platforms)

    monkeypatch.setattr(hass.config_entries, "async_forward_entry_setups", request_then_forward)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert early_calls == []
    assert [state.attributes["count"] for state in event_updates] == [1]
    assert await hass.config_entries.async_unload(entry.entry_id)


async def _library_with_phone(hass, source, *, photos=True, seeded=True):
    """A client library whose source has one new photo."""
    await hass.config.async_set_time_zone("Europe/Berlin")
    if seeded:
        replica_path = hass.config.path("frame_curator", "library_replica.db")
        await hass.async_add_executor_job(library_runtime._prepare_replica, replica_path)
        await hass.async_add_executor_job(
            _seed_replica, replica_path, _change("E", 1, [_row("baseline.jpg", 1)], full=True)
        )
    source.responses.append(_change("E", 2, [_row("new.jpg", 2)], full=not seeded))
    assert await async_setup_component(hass, DOMAIN, {})
    phone = Phone(hass)
    entry = _client_entry()
    entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        entry, options={**entry.options, CONF_NOTIFY_ACTIONS: [PHONE], CONF_NOTIFY_PHOTOS: photos}
    )
    return entry, phone


def _fake_clock(hass):
    """09:00 local time for the sender, with the start grace over."""
    sender = hass.data[DOMAIN][ALERT_SENDER_KEY]
    sender._now = Clock()
    sender.started_at = sender._now() - timedelta(minutes=16)


async def _set_up(hass, entry):
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)


async def _sync_once(hass, entry, source, change):
    source.responses.append(change)
    assert (await entry.runtime_data.sync.run()).last_error is None
    await hass.async_block_till_done(wait_background_tasks=True)


async def _counts_after_the_wait(hass, phone):
    """What the phones have 40 minutes later: this client syncs every 30, so it waits 35."""
    sender = hass.data[DOMAIN][ALERT_SENDER_KEY]
    sender._now.forward(minutes=40)
    await sender.async_scan()
    return [call["message"].split()[2] for call in phone.calls]


async def test_batches_reach_the_sender_and_a_reload_adds_nothing(hass, source):
    entry, phone = await _library_with_phone(hass, source)
    _fake_clock(hass)
    await _set_up(hass, entry)
    assert await _counts_after_the_wait(hass, phone) == ["1"]

    for change in (
        _change("E", 4, [_row("c.jpg", 3), _row("d.jpg", 4)]),
        _change("E", 5, [_row("c.jpg", 5, tags="blue")], deleted=["d.jpg"]),
        _change("E2", 6, [_row("e.jpg", 1)], full=True),
    ):
        await _sync_once(hass, entry, source, change)
    assert await _counts_after_the_wait(hass, phone) == ["1", "2"]

    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert await _counts_after_the_wait(hass, phone) == ["1", "2"]
    assert [call["title"] for call in phone.calls] == [PHOTOS_TITLE] * 2
    assert all("data" not in call for call in phone.calls)
    registry = er.async_get(hass)
    problem = registry.async_get_entity_id("binary_sensor", DOMAIN, f"{entry.entry_id}_problem")
    assert hass.states.get(problem).state == "off"
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_no_photo_message_for_the_first_import(hass, source):
    entry, phone = await _library_with_phone(hass, source, seeded=False)
    _fake_clock(hass)
    await _set_up(hass, entry)
    assert await _counts_after_the_wait(hass, phone) == []
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_switch_off_sends_no_photo_message_but_the_event_fires(hass, source, event_updates):
    entry, phone = await _library_with_phone(hass, source, photos=False)
    _fake_clock(hass)
    await _set_up(hass, entry)
    assert await _counts_after_the_wait(hass, phone) == []
    assert [state.attributes["count"] for state in event_updates] == [1]
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_disabled_event_entity_still_sends_the_photo_message(hass, source):
    entry, phone = await _library_with_phone(hass, source)
    _fake_clock(hass)
    er.async_get(hass).async_get_or_create(
        "event",
        DOMAIN,
        f"{entry.entry_id}_photos_added",
        config_entry=entry,
        disabled_by=er.RegistryEntryDisabler.USER,
    )
    await _set_up(hass, entry)
    assert await _counts_after_the_wait(hass, phone) == ["1"]
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_missing_sender_keeps_the_sync_and_the_event(hass, source, event_updates):
    entry, phone = await _library_with_phone(hass, source)
    hass.data[DOMAIN].pop(ALERT_SENDER_KEY).async_stop()
    await _set_up(hass, entry)
    assert entry.state is ConfigEntryState.LOADED
    assert phone.calls == []
    assert [state.attributes["count"] for state in event_updates] == [1]
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_saving_the_switch_off_drops_a_waiting_count_at_once(hass, source):
    entry, phone = await _library_with_phone(hass, source)
    _fake_clock(hass)
    await _set_up(hass, entry)
    sender = hass.data[DOMAIN][ALERT_SENDER_KEY]
    assert sender._photos["count"] == 1
    old = dict(entry.options)

    hass.config_entries.async_update_entry(entry, options={**old, CONF_NOTIFY_PHOTOS: False})
    await hass.async_block_till_done()
    hass.config_entries.async_update_entry(entry, options=old)
    await hass.async_block_till_done()

    assert sender._photos is None
    assert await _counts_after_the_wait(hass, phone) == []
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_quiet_hours_switched_off_send_a_waiting_count_at_the_next_scan_without_a_reload(hass, source, monkeypatch):
    entry, phone = await _library_with_phone(hass, source)
    _fake_clock(hass)
    sender = hass.data[DOMAIN][ALERT_SENDER_KEY]
    sender._now.at("2026-05-04T23:00")
    await _set_up(hass, entry)
    assert await _counts_after_the_wait(hass, phone) == []  # 23:40: quiet
    reload = MagicMock()
    monkeypatch.setattr(hass.config_entries, "async_schedule_reload", reload)

    hass.config_entries.async_update_entry(entry, options={**entry.options, CONF_NOTIFY_QUIET_HOURS: False})
    await hass.async_block_till_done(wait_background_tasks=True)
    assert phone.calls == []  # the save does not schedule a scan
    await sender.async_scan()

    assert [call["title"] for call in phone.calls] == [PHOTOS_TITLE]
    reload.assert_not_called()
    assert await hass.config_entries.async_unload(entry.entry_id)


@pytest.mark.parametrize("role", [ROLE_PRIMARY, ROLE_CLIENT])
async def test_chosen_tags_reach_the_sender_in_each_home(hass, tmp_path, source, role):
    await hass.config.async_set_time_zone("Europe/Berlin")
    source.responses.extend([
        _change("E", 1, [], full=True),
        _change("E", 3, [_row("a.jpg", 2, "holiday"), _row("b.jpg", 3, "")]),
    ])
    assert await async_setup_component(hass, DOMAIN, {})
    _fake_clock(hass)
    Phone(hass)
    entry = _primary(tmp_path)[0] if role == ROLE_PRIMARY else _client_entry()
    entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(entry, options={
        **entry.options,
        CONF_FOCUS_BACKFILL: False,
        CONF_NOTIFY_ACTIONS: [PHONE],
        CONF_NOTIFY_PHOTOS: True,
        CONF_NOTIFY_PHOTO_TAGS: ["holiday"],
    })
    await _set_up(hass, entry)
    assert (await entry.runtime_data.sync.run()).last_error is None
    await hass.async_block_till_done(wait_background_tasks=True)

    sender = hass.data[DOMAIN][ALERT_SENDER_KEY]
    stamp = sender._now().isoformat()
    assert sender._photos == {"count": 2, "first_at": stamp, "last_at": stamp, "by_tag": {"holiday": 1}}
    assert await hass.config_entries.async_unload(entry.entry_id)
