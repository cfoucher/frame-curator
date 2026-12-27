"""The problem sensor on the library device."""
import json
from pathlib import Path

import pytest
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.entity_platform import async_get_platforms

from custom_components.frame_curator import PLATFORMS, binary_sensor
from custom_components.frame_curator.alert_sender import ALERT_SENDER_KEY, SIGNAL_ALERTS_UPDATED
from custom_components.frame_curator.const import DOMAIN, KIND_FRAME, LIBRARY_UNIQUE_ID
from custom_components.frame_curator.library_runtime import LIBRARY_PLATFORMS
from tests.test_alert_sender import Phone, clock, delete, library, mark, repair, senders, settle, start

__all__ = ["clock", "senders", "start"]  # fixtures of the sender's tests

COMPONENT = Path(__file__).parents[1] / "custom_components" / "frame_curator"


@pytest.fixture
async def add_sensor(hass):
    """Set up the real binary_sensor platform for a library entry."""
    added = []

    async def _add(entry, sender=None):
        if sender:
            hass.data.setdefault(DOMAIN, {})[ALERT_SENDER_KEY] = sender
        # Marked as set up: forwarding would otherwise set the integration up.
        hass.config.components.add(DOMAIN)
        await hass.config_entries.async_forward_entry_setups(entry, ["binary_sensor"])
        await hass.async_block_till_done()
        added.append(entry)

    yield _add
    for entry in added:
        await hass.config_entries.async_unload_platforms(entry, ["binary_sensor"])


def entity_id(hass, entry) -> str | None:
    return er.async_get(hass).async_get_entity_id("binary_sensor", DOMAIN, f"{entry.entry_id}_problem")


def state(hass, entry):
    return hass.states.get(entity_id(hass, entry))


async def signal(hass, sender) -> None:
    """One scan of the sender: it ends with the signal the sensor listens to."""
    await sender.async_scan()
    await settle(hass)


async def test_sensor_off_without_problems(hass, start, add_sensor):
    entry = library(hass)
    sender = await start()
    await add_sensor(entry, sender)

    assert state(hass, entry).state == "off"
    assert state(hass, entry).attributes["problems"] == []


async def test_sensor_is_on_the_library_device(hass, start, add_sensor):
    hass.config.language = "en"
    entry = library(hass)
    await add_sensor(entry, await start())

    registered = er.async_get(hass).async_get(entity_id(hass, entry))
    assert registered.translation_key == "problem"
    assert registered.original_name == "Problem"
    assert registered.original_device_class == "problem"
    device = dr.async_get(hass).async_get(registered.device_id)
    assert device.identifiers == {(DOMAIN, LIBRARY_UNIQUE_ID)}
    (platform,) = [p for p in async_get_platforms(hass, DOMAIN) if p.domain == "binary_sensor"]
    (sensor,) = platform.entities.values()
    assert sensor.should_poll is False


async def test_sensor_on_lists_active_problems(hass, start, clock, add_sensor):
    entry = library(hass)
    phone = Phone(hass)
    sender = await start()
    await add_sensor(entry, sender)

    mark(hass, DOMAIN, "key_refused", "key_refused")
    await signal(hass, sender)

    assert state(hass, entry).state == "on"
    (row,) = state(hass, entry).attributes["problems"]
    assert row["group"] == "key_refused"
    assert row["title"]
    assert row["since"] == clock.now.isoformat()
    assert len(phone.calls) == 1


async def test_sensor_is_right_as_soon_as_it_is_added(hass, start, add_sensor):
    entry = library(hass)
    sender = await start()
    mark(hass, DOMAIN, "key_refused", "key_refused", after=600)
    await signal(hass, sender)

    await add_sensor(entry, sender)

    assert state(hass, entry).state == "on"
    assert [row["group"] for row in state(hass, entry).attributes["problems"]] == ["key_refused"]


async def test_sensor_on_before_the_message_is_due(hass, start, add_sensor):
    entry = library(hass)
    phone = Phone(hass)
    sender = await start()
    await add_sensor(entry, sender)

    mark(hass, DOMAIN, "key_refused", "key_refused", after=600)
    await signal(hass, sender)

    assert state(hass, entry).state == "on"
    assert phone.calls == []


async def test_sensor_off_again_when_the_problem_ends(hass, start, clock, add_sensor):
    entry = library(hass)
    sender = await start()
    await add_sensor(entry, sender)
    repair(hass, "import_hold")
    await signal(hass, sender)
    assert state(hass, entry).state == "on"

    delete(hass, "import_hold")
    await signal(hass, sender)
    clock.forward(minutes=16)
    await signal(hass, sender)

    assert state(hass, entry).state == "off"
    assert state(hass, entry).attributes["problems"] == []


async def test_scan_without_change_writes_no_new_state(hass, start, clock, add_sensor):
    entry = library(hass)
    sender = await start()
    await add_sensor(entry, sender)
    mark(hass, DOMAIN, "key_refused", "key_refused")
    await signal(hass, sender)
    before = state(hass, entry)

    clock.forward(minutes=5)
    await signal(hass, sender)

    assert state(hass, entry).last_updated == before.last_updated


async def test_client_sensor_ignores_main_home_groups(hass, start, add_sensor):
    entry = library(hass, "client")
    sender = await start()
    await add_sensor(entry, sender)

    mark(hass, DOMAIN, "downloads_failed", "downloads")
    await signal(hass, sender)

    assert state(hass, entry).state == "off"


async def test_sensor_without_a_sender_is_off(hass, add_sensor):
    entry = library(hass)
    await add_sensor(entry)

    async_dispatcher_send(hass, SIGNAL_ALERTS_UPDATED)
    await hass.async_block_till_done()

    assert state(hass, entry).state == "off"
    assert state(hass, entry).attributes["problems"] == []


async def test_frame_entry_gets_no_problem_sensor(hass, add_sensor):
    assert "binary_sensor" not in PLATFORMS
    assert "binary_sensor" in LIBRARY_PLATFORMS
    entry = library(hass)
    hass.config_entries.async_update_entry(entry, data={"kind": KIND_FRAME})
    added = []

    await binary_sensor.async_setup_entry(hass, entry, added.extend)

    assert added == []


@pytest.mark.parametrize("path", ["strings.json", "translations/en.json", "translations/de.json"])
def test_sensor_name_texts(path):
    texts = json.loads((COMPONENT / path).read_text(encoding="utf-8"))
    assert texts["entity"]["binary_sensor"]["problem"]["name"] == "Problem"
