"""Exercise the TV health sensor through Home Assistant's entry lifecycle."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from threading import Event

import pytest
from homeassistant.const import EVENT_HOMEASSISTANT_FINAL_WRITE, EVENT_STATE_CHANGED
from homeassistant.core import CoreState, HomeAssistant, callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.storage import Store
from homeassistant.setup import async_setup_component
from homeassistant.util.file import WriteError
from pytest_homeassistant_custom_component.common import MockConfigEntry, async_fire_time_changed

import custom_components.frame_curator as integration
from custom_components.frame_curator.api import SamsungFrameClient
from custom_components.frame_curator.binary_sensor import FrameProblemSensor
from custom_components.frame_curator.const import CONF_DUID, CONF_KIND, DOMAIN, KIND_FRAME
from custom_components.frame_curator.health import FrameHealth, FrameHealthStore, frame_health_store


@pytest.fixture
async def connections(hass, monkeypatch):
    """Replace TV requests at the client boundary, leaving each client asleep."""
    connections = []

    async def connect(client):
        connections.append((client.host, client.health.snapshot()))
        client.health.power(False)

    async def unexpected_request(*_args, **_kwargs):
        pytest.fail("An asleep TV must not receive an extra request")

    monkeypatch.setattr(SamsungFrameClient, "async_connect_and_pair", connect)
    monkeypatch.setattr(SamsungFrameClient, "async_get_state", unexpected_request)
    monkeypatch.setattr(SamsungFrameClient, "async_upload_image", unexpected_request)
    assert await async_setup_component(hass, "http", {})
    assert await async_setup_component(hass, DOMAIN, {})
    return connections


def _tv(hass, name, *, entry_id=None):
    entry = MockConfigEntry(
        domain=DOMAIN,
        title=name,
        data={
            CONF_KIND: KIND_FRAME,
            CONF_DUID: f"uuid:{name}",
            "host": f"{name}.local",
            "token": "secret-token",
        },
        entry_id=entry_id,
        version=4,
        minor_version=2,
    )
    entry.add_to_hass(hass)
    return entry


def _problem_id(hass, entry):
    entities = er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id)
    return next(entity.entity_id for entity in entities if entity.domain == "binary_sensor")


def _observe(hass, entity_id):
    transitions = []

    @callback
    def observe(event):
        old, new = event.data["old_state"], event.data["new_state"]
        if (
            event.data["entity_id"] == entity_id
            and old is not None
            and new is not None
            and (old.state, new.state) in {("off", "on"), ("on", "off")}
        ):
            transitions.append((old.state, new.state))

    return transitions, hass.bus.async_listen(EVENT_STATE_CHANGED, observe)


async def test_active_incident_survives_reload(hass, connections):
    entry = _tv(hass, "Lounge")
    assert await hass.config_entries.async_setup(entry.entry_id)
    entity_id = _problem_id(hass, entry)
    transitions, unsubscribe = _observe(hass, entity_id)
    assert hass.states.get(entity_id).state == "off"

    health = entry.runtime_data.client.health
    health.upload("paused", datetime.now(UTC) + timedelta(minutes=10))
    health.rotation(False)
    health.rotation(False)
    before = hass.states.get(entity_id)
    assert before.state == "on"
    assert before.attributes["causes"] == ["rotation", "upload"]
    assert before.attributes["retry_at"] is not None
    since = before.attributes["incident_since"]
    assert datetime.fromisoformat(since).utcoffset() == timedelta()

    assert await hass.config_entries.async_reload(entry.entry_id)
    assert _problem_id(hass, entry) == entity_id
    assert connections == [
        ("Lounge.local", {"causes": [], "incident_since": None, "retry_at": None}),
        ("Lounge.local", {"causes": ["rotation", "upload"], "incident_since": since, "retry_at": None}),
    ]
    restored = hass.states.get(entity_id)
    assert restored.state == "on"
    assert restored.attributes["incident_since"] == since
    assert restored.attributes["retry_at"] is None

    health = entry.runtime_data.client.health
    health.rotation(True)
    partial = hass.states.get(entity_id)
    assert partial.state == "on"
    assert partial.attributes["causes"] == ["upload"]
    assert partial.attributes["incident_since"] == since

    health.upload("success")
    recovered = hass.states.get(entity_id)
    assert recovered.state == "off"
    assert recovered.attributes["causes"] == []
    assert recovered.attributes["incident_since"] is None
    assert transitions == [("off", "on"), ("on", "off")]
    unsubscribe()
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_isolated_sensor_cleanup(hass, connections, hass_storage, monkeypatch):
    writes = []
    write_state = FrameProblemSensor.async_write_ha_state

    def record(sensor):
        writes.append(sensor.entity_id)
        write_state(sensor)

    monkeypatch.setattr(FrameProblemSensor, "async_write_ha_state", record)
    first = _tv(hass, "Lounge")
    second = _tv(hass, "Bedroom")
    for entry in (first, second):
        assert await hass.config_entries.async_setup(entry.entry_id)
    first_id, second_id = _problem_id(hass, first), _problem_id(hass, second)
    original_health = first.runtime_data.client.health
    original_health.upload("storage_full")

    other_tv = hass.states.get(second_id)
    assert other_tv.state == "off"
    active = hass.states.get(first_id)
    assert set(active.attributes) == {
        "causes", "incident_since", "retry_at", "device_class", "friendly_name",
    }
    assert active.attributes["friendly_name"] == "Lounge TV problem"
    assert active.attributes["device_class"] == "problem"
    registered = er.async_get(hass).async_get(first_id)
    assert registered.entity_category == "diagnostic"
    device = dr.async_get(hass).async_get_device(identifiers={(DOMAIN, "uuid:Lounge")})
    assert registered.device_id == device.id

    assert await hass.config_entries.async_reload(first.entry_id)
    key = f"{DOMAIN}.health.{first.entry_id}"
    assert hass_storage[key]["data"] == {
        "causes": ["storage"],
        "incident_since": active.attributes["incident_since"],
    }
    writes.clear()
    original_health.upload("success")
    assert writes == []
    assert hass.states.get(first_id).state == "on"
    live_health = first.runtime_data.client.health
    live_health.rotation(False)
    live_health.rotation(False)
    assert writes == [first_id]

    assert (await hass.config_entries.async_remove(first.entry_id))["require_restart"] is False
    assert key not in hass_storage
    writes.clear()
    live_health.upload("success")
    assert writes == []
    assert hass.states.get(first_id) is None
    assert hass.states.get(second_id).state == "off"
    recreated = _tv(hass, "Lounge", entry_id=first.entry_id)
    assert await hass.config_entries.async_setup(recreated.entry_id)
    assert hass.states.get(_problem_id(hass, recreated)).state == "off"
    assert [host for host, _ in connections] == [
        "Lounge.local", "Bedroom.local", "Lounge.local", "Lounge.local",
    ]
    for entry in (recreated, second):
        assert await hass.config_entries.async_unload(entry.entry_id)


async def test_retry_expiry_updates_attributes_without_recovery(hass, connections, freezer):
    entry = _tv(hass, "Lounge")
    assert await hass.config_entries.async_setup(entry.entry_id)
    entity_id = _problem_id(hass, entry)
    health = entry.runtime_data.client.health
    retry = datetime.now(UTC) + timedelta(seconds=10)
    health.upload("paused", retry)
    assert hass.states.get(entity_id).attributes["retry_at"] == retry.isoformat()

    freezer.tick(timedelta(seconds=10))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    expired = hass.states.get(entity_id)
    assert expired.state == "on"
    assert expired.attributes["causes"] == ["upload"]
    assert expired.attributes["retry_at"] is None
    assert len(connections) == 1
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_stop_flushes_latest_incident(hass, connections, hass_storage):
    entry = _tv(hass, "Lounge")
    assert await hass.config_entries.async_setup(entry.entry_id)
    health = entry.runtime_data.client.health
    initial_state = hass.state
    try:
        hass.set_state(CoreState.stopping)
        health.upload("storage_full")
        health.rotation(False)
        health.rotation(False)
        hass.set_state(CoreState.final_write)
        hass.bus.async_fire(EVENT_HOMEASSISTANT_FINAL_WRITE)
        await hass.async_block_till_done()
    finally:
        hass.set_state(initial_state)

    # Read back before unloading, so an unload flush cannot conceal a stop bug.
    stored = hass_storage[f"{DOMAIN}.health.{entry.entry_id}"]
    assert stored["version"] == 1
    assert stored["data"]["causes"] == ["rotation", "storage"]
    assert await hass.config_entries.async_reload(entry.entry_id)
    assert connections[-1][1]["causes"] == ["rotation", "storage"]
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_cancelled_unload_does_not_leave_a_write_after_removal(hass, connections, monkeypatch):
    entry = _tv(hass, "Lounge")
    assert await hass.config_entries.async_setup(entry.entry_id)
    entity_id = _problem_id(hass, entry)
    entered, release, detaching = asyncio.Event(), asyncio.Event(), asyncio.Event()
    written = asyncio.Event()
    save = Store.async_save
    detach = FrameHealthStore.async_detach

    async def block_incident_write(store, data):
        if isinstance(data, dict) and data.get("causes") == ["storage"]:
            entered.set()
            await release.wait()
            await save(store, data)
            written.set()
        else:
            await save(store, data)

    async def observe_detach(store):
        detaching.set()
        await detach(store)

    monkeypatch.setattr(Store, "async_save", block_incident_write)
    monkeypatch.setattr(FrameHealthStore, "async_detach", observe_detach)
    entry.runtime_data.client.health.upload("storage_full")
    await asyncio.wait_for(entered.wait(), 5)
    unload = asyncio.create_task(hass.config_entries.async_unload(entry.entry_id))
    try:
        await asyncio.wait_for(detaching.wait(), 5)
        unload.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(unload, 5)
        runtime_cleared = entry.runtime_data is None
        assert hass.states.get(entity_id).state == "unavailable"
        remove = asyncio.create_task(hass.config_entries.async_remove(entry.entry_id))
    finally:
        release.set()
    await asyncio.wait_for(remove, 5)
    assert written.is_set()

    recreated = _tv(hass, "Lounge", entry_id=entry.entry_id)
    assert await hass.config_entries.async_setup(recreated.entry_id)
    assert hass.states.get(_problem_id(hass, recreated)).state == "off"
    assert await hass.config_entries.async_unload(recreated.entry_id)
    assert runtime_cleared


async def test_cancelled_setup_unloads_problem_sensor_before_retry(hass, connections, monkeypatch):
    entry = _tv(hass, "Lounge")
    registered = asyncio.Event()
    forward = hass.config_entries.async_forward_entry_setups

    async def pause_after_registration(config_entry, platforms):
        await forward(config_entry, platforms)
        registered.set()
        await asyncio.Future()

    with monkeypatch.context() as patch:
        patch.setattr(hass.config_entries, "async_forward_entry_setups", pause_after_registration)
        setup = asyncio.create_task(hass.config_entries.async_setup(entry.entry_id))
        await asyncio.wait_for(registered.wait(), 5)
        entity_id = _problem_id(hass, entry)
        old_health = entry.runtime_data.client.health
        old_health.upload("paused", datetime.now(UTC) + timedelta(minutes=10))
        assert hass.states.get(entity_id).state == "on"
        setup.cancel()
        try:
            assert await setup is False
        except asyncio.CancelledError:
            # Newer HA propagates cancellation instead of reporting setup failure.
            pass

    assert hass.states.get(entity_id).state == "unavailable"
    assert await hass.config_entries.async_reload(entry.entry_id)
    assert _problem_id(hass, entry) == entity_id
    assert hass.states.get(entity_id).state == "on"
    assert hass.states.get(entity_id).attributes["retry_at"] is None

    old_health.upload("success")
    assert hass.states.get(entity_id).state == "on"
    entry.runtime_data.client.health.upload("success")
    assert hass.states.get(entity_id).state == "off"
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_migration_failure_does_not_unload_platforms(hass, connections, monkeypatch, caplog):
    first = _tv(hass, "Lounge")
    second = _tv(hass, "Bedroom")
    assert await hass.config_entries.async_setup(first.entry_id)

    async def fail_migration(*_args):
        raise RuntimeError("entity migration failed")

    with monkeypatch.context() as patch:
        patch.setattr(integration, "async_migrate_entity_ids", fail_migration)
        assert not await hass.config_entries.async_setup(second.entry_id)

    assert "entity migration failed" in caplog.text
    assert "Config entry was never loaded!" not in caplog.text
    assert hass.states.get(_problem_id(hass, first)).state == "off"
    assert await hass.config_entries.async_reload(second.entry_id)
    assert hass.states.get(_problem_id(hass, second)).state == "off"
    for entry in (first, second):
        assert await hass.config_entries.async_unload(entry.entry_id)


@pytest.mark.parametrize("failures", [1, 3])
@pytest.mark.parametrize("swallowed", [False, True], ids=["raised", "logged-by-store"])
async def test_reload_flushes_recovery_after_save_failure(
    hass, connections, hass_storage, monkeypatch, caplog, failures, swallowed
):
    entry = _tv(hass, "Lounge")
    assert await hass.config_entries.async_setup(entry.entry_id)
    entity_id = _problem_id(hass, entry)
    health = entry.runtime_data.client.health
    health.upload("storage_full")
    await hass.async_block_till_done()
    key = f"{DOMAIN}.health.{entry.entry_id}"
    assert hass_storage[key]["data"]["causes"] == ["storage"]

    saves = []
    write = Store._async_write_data
    save = Store.async_save

    async def fail_write(store, *args):
        if store.key == key:
            saves.append(args[-1]["data"])
            if len(saves) <= failures:
                raise WriteError("temporary write failure")
        await write(store, *args)

    async def fail_save(store, data):
        if store.key == key:
            saves.append(data)
            if len(saves) <= failures:
                raise OSError("temporary write failure")
        await save(store, data)

    with monkeypatch.context() as patch:
        if swallowed:
            patch.setattr(Store, "_async_write_data", fail_write)
        else:
            patch.setattr(Store, "async_save", fail_save)
        health.upload("success")
        await hass.async_block_till_done()
        initial_saves = saves.copy()
        recovered_state = hass.states.get(entity_id).state
        initial_disk = hass_storage[key]["data"]
        assert await hass.config_entries.async_reload(entry.entry_id)
        restored_state = hass.states.get(entity_id).state
        reload_saves = saves.copy()
        reload_disk = hass_storage[key]["data"]
        assert await hass.config_entries.async_unload(entry.entry_id)

    recovered = {"causes": [], "incident_since": None}
    assert initial_saves == [recovered]
    assert (f"Error writing config for {key}" in caplog.text) is swallowed
    assert recovered_state == "off"
    assert initial_disk["causes"] == ["storage"]
    assert restored_state == "off"
    assert connections[-1][1] == {**recovered, "retry_at": None}
    assert reload_saves == [recovered] * min(3, failures + 1)
    assert reload_disk["causes"] == ([] if failures == 1 else ["storage"])
    assert hass_storage[key]["data"] == recovered


async def test_failed_incident_write_does_not_prevent_entry_removal(hass, connections, hass_storage, monkeypatch):
    entry = _tv(hass, "Lounge")
    assert await hass.config_entries.async_setup(entry.entry_id)
    health = entry.runtime_data.client.health
    health.upload("storage_full")
    await hass.async_block_till_done()
    key = f"{DOMAIN}.health.{entry.entry_id}"
    assert hass_storage[key]["data"]["causes"] == ["storage"]

    attempted = False
    save = Store.async_save

    async def fail_once(store, data):
        nonlocal attempted
        if store.key == key and not attempted:
            attempted = True
            raise OSError("temporary write failure")
        await save(store, data)

    monkeypatch.setattr(Store, "async_save", fail_once)
    health.rotation(False)
    health.rotation(False)
    await hass.async_block_till_done()
    assert attempted

    assert (await hass.config_entries.async_remove(entry.entry_id))["require_restart"] is False
    assert key not in hass_storage
    recreated = _tv(hass, "Lounge", entry_id=entry.entry_id)
    assert await hass.config_entries.async_setup(recreated.entry_id)
    assert hass.states.get(_problem_id(hass, recreated)).state == "off"
    assert await hass.config_entries.async_unload(recreated.entry_id)


async def test_immediate_stop_flushes_recovery_after_inflight_save(tmp_path, hass_storage, monkeypatch):
    ha = HomeAssistant(str(tmp_path))
    await ha.async_start()
    health = FrameHealth()
    await frame_health_store(ha, "localtest").async_attach(health)
    key = f"{DOMAIN}.health.localtest"
    health.upload("storage_full")
    health.rotation(False)
    health.rotation(False)
    await ha.async_block_till_done()
    assert hass_storage[key]["data"]["causes"] == ["rotation", "storage"]

    entered, release = asyncio.Event(), Event()
    final_write = asyncio.Event()
    save = Store.async_save

    def wait_for_final_write():
        ha.loop.call_soon_threadsafe(entered.set)
        assert release.wait(5)

    async def delay_first_save(store, data):
        if store.key == key and data["causes"] == ["rotation"]:
            try:
                await ha.async_add_executor_job(wait_for_final_write)
            except asyncio.CancelledError:
                # Keep cancellation in flight when the final writer tries to drain.
                await final_write.wait()
                raise
        await save(store, data)

    @callback
    def release_writer(_event):
        release.set()
        final_write.set()

    monkeypatch.setattr(Store, "async_save", delay_first_save)
    ha.bus.async_listen_once(EVENT_HOMEASSISTANT_FINAL_WRITE, release_writer)
    try:
        health.upload("success")
        await asyncio.wait_for(entered.wait(), 5)
        health.rotation(True)
    finally:
        await ha.async_stop(force=True)

    assert hass_storage[key]["data"] == {"causes": [], "incident_since": None}
