"""3.5.0: the set_rule saved_link field, the sensor attributes, and the notifications."""

# ruff: noqa: F811 - the imported fixtures are used by name as test arguments
from __future__ import annotations

import logging
from unittest.mock import patch

import pytest

from custom_components.frame_curator.const import CONF_KIND, DOMAIN, KIND_FRAME
from tests.ha_helpers import MockConfigEntry

from .test_saved_rotations import (  # noqa: F401 - fixtures
    PKG,
    _setup,
    _tv,
    _unload,
    cache_root,
    client,
    http,
    ws,
)

pytestmark = pytest.mark.no_library

REFUSED = "No pictures match"


async def _two_frames(hass):
    entries = []
    for host, title in (("living.local", "Living"), ("hall.local", "Hall")):
        entry = MockConfigEntry(
            domain=DOMAIN,
            version=4,
            title=title,
            data={CONF_KIND: KIND_FRAME, "host": host, "token": "SAVED"},
            options={},
        )
        with patch(f"{PKG}.api.SamsungFrameClient", return_value=_tv(host)):
            await _setup(hass, entry)
        runtime = entry.runtime_data.frame
        runtime.request_fill = lambda: None
        runtime.request_sync = lambda: None

        async def members(rule, *, toggle=None):
            if rule.startswith("nothing"):
                return [], REFUSED
            return ["a.jpg"], None

        runtime._members = members
        entries.append(entry)
    return entries


@pytest.fixture
async def frames(hass, client, ws):
    entries = await _two_frames(hass)
    yield entries
    await _unload(hass, *entries)


def _sensor(hass, entry):
    from homeassistant.helpers import entity_registry as er

    entity_id = er.async_get(hass).async_get_entity_id("sensor", DOMAIN, f"{entry.entry_id}_playlist")
    assert entity_id, "playlist sensor not registered"
    state = hass.states.get(entity_id)
    assert state is not None
    return entity_id, state


def _target(hass, entry):
    return _sensor(hass, entry)[0]


def _id(client, name):
    return next(i["id"] for i in client.runtime_data.saved_rotations.list() if i["name"] == name)


async def _set_rule(hass, entry, rule, **extra):
    return await hass.services.async_call(
        DOMAIN,
        "set_rule",
        {"rule": rule, "entity_id": _target(hass, entry), **extra},
        blocking=True,
        return_response=True,
    )


async def test_service_saved_link_id_keep_auto_and_unknown(hass, client, ws, frames, caplog):
    caplog.set_level(logging.INFO, logger=PKG)
    living, _hall = frames
    runtime = living.runtime_data.frame
    await ws.ok("save", name="Xmas", rule="festive")
    xmas = _id(client, "Xmas")

    # A saved id links.
    assert (await _set_rule(hass, living, "festive", saved_link=xmas))["error"] is None
    assert runtime.saved_link() == {"id": xmas, "name": "Xmas", "edited": False}

    # keep leaves the link, so the changed rule is an edit.
    assert (await _set_rule(hass, living, "festive, sea", saved_link="keep"))["error"] is None
    assert runtime.saved_link() == {"id": xmas, "name": "Xmas", "edited": True}

    # An unknown id is refused and changes nothing.
    reply = await _set_rule(hass, living, "winter", saved_link="0" * 32)
    assert reply == {"error": "No saved rotation with that ID", "count": 0}
    assert "set_rule: No saved rotation with that ID" in caplog.text
    assert runtime.rule() == "festive, sea"
    assert runtime.saved_link()["id"] == xmas

    # Left out: automations clear the link (no exact match).
    assert (await _set_rule(hass, living, "winter"))["error"] is None
    assert runtime.saved_link() is None


async def test_service_rejects_an_outdated_saved_rule_on_request(hass, client, ws, frames):
    living, _hall = frames
    runtime = living.runtime_data.frame
    await ws.ok("save", name="Xmas", rule="festive")
    xmas = _id(client, "Xmas")
    await ws.ok("save", name="Xmas", rule="sea", overwrite=True)

    before = runtime.rule()
    reply = await _set_rule(hass, living, "festive", saved_link=xmas, verify_saved_rule=True)
    assert reply == {"error": "The saved rotation changed. Review it and apply again.", "count": 0}
    assert runtime.rule() == before
    assert (await _set_rule(hass, living, "sea", saved_link=xmas, verify_saved_rule=True))["error"] is None
    assert runtime.rule() == "sea"


async def test_sensor_attributes_follow_switch_and_edit(hass, client, ws, frames):
    living, _hall = frames
    await ws.ok("save", name="Xmas", rule="festive")
    xmas = _id(client, "Xmas")

    entity_id, state = _sensor(hass, living)
    assert state.attributes["saved_rotation"] is None
    assert state.attributes["saved_rotation_edited"] is False

    await _set_rule(hass, living, "festive", saved_link=xmas)
    await hass.async_block_till_done()
    state = hass.states.get(entity_id)
    assert state.attributes["saved_rotation"] == "Xmas"
    assert state.attributes["saved_rotation_edited"] is False

    await _set_rule(hass, living, "festive, sea", saved_link="keep")
    await hass.async_block_till_done()
    state = hass.states.get(entity_id)
    assert state.attributes["saved_rotation"] == "Xmas"
    assert state.attributes["saved_rotation_edited"] is True


async def test_rename_and_delete_reach_both_frames(hass, client, ws, frames):
    living, hall = frames
    await ws.ok("save", name="Xmas", rule="festive")
    xmas = _id(client, "Xmas")
    for entry in frames:
        await _set_rule(hass, entry, "festive", saved_link=xmas)
    await hass.async_block_till_done()
    for entry in frames:
        assert _sensor(hass, entry)[1].attributes["saved_rotation"] == "Xmas"

    await ws.ok("rename", name="Xmas", new_name="Holidays")
    await hass.async_block_till_done()
    for entry in frames:
        state = _sensor(hass, entry)[1]
        assert state.attributes["saved_rotation"] == "Holidays"
        assert state.attributes["saved_rotation_edited"] is False

    await ws.ok("delete", name="Holidays")
    await hass.async_block_till_done()
    for entry in frames:
        state = _sensor(hass, entry)[1]
        assert state.attributes["saved_rotation"] is None
        assert state.attributes["saved_rotation_edited"] is False


async def test_listener_is_removed_when_the_library_unloads(hass, client, ws, frames):
    saved = client.runtime_data.saved_rotations
    assert saved._listeners  # registered by the library
    living, hall = frames
    await _unload(hass, living, hall)
    await _unload(hass, client)
    assert not saved._listeners
