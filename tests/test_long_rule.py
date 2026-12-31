"""3.4.0: rotation rules longer than 255 characters.

The full rule lives in the frame's own storage. The Rotation rule text entity
shows it shortened past 255 characters, exposes it whole as ``full_rule`` and
refuses edits while it is long. These tests set the frame entry up for real,
platforms included, and drive it through the services.
"""

from __future__ import annotations

import sqlite3
from contextlib import closing
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from homeassistant.config_entries import ConfigEntryState
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.translation import async_get_translations
from homeassistant.setup import async_setup_component

from custom_components.frame_curator import frame_store, text
from custom_components.frame_curator.const import CONF_KIND, DOMAIN, KIND_FRAME
from custom_components.frame_curator.rules import parse_rule, picture_id
from tests.ha_helpers import MockConfigEntry

PKG = "custom_components.frame_curator"

SEA = [f"sea{index:02d}.jpg" for index in range(20)]
HILL = [f"hill{index:02d}.jpg" for index in range(20)]
# 30 exceptions: drop 15 sea pictures, add 15 hill pictures.
EXCLUDED = SEA[:15]
INCLUDED = HILL[:15]
LONG_RULE = "sea, " + ", ".join(
    [f"-#{picture_id(name)}" for name in EXCLUDED] + [f"+#{picture_id(name)}" for name in INCLUDED]
)
# Processed order: every sea picture, then every hill picture.
LONG_MEMBERS = SEA[15:] + INCLUDED
REFUSAL = (
    "This rotation rule is longer than 255 characters; edit it in the Frame Curator card, "
    "or use the `frame_curator.set_rule` action."
)


def test_the_long_rule_is_long():
    assert len(LONG_RULE) > 255
    assert LONG_RULE.count("#") == 30


@pytest.fixture
async def frame_entry(hass, tmp_path, library_loaded):
    """A frame entry set up through Home Assistant, every platform included."""
    assert await async_setup_component(hass, "http", {})
    hass.config.api = None
    config_dir = tmp_path / "config"
    config_dir.mkdir()
    hass.config.config_dir = str(config_dir)
    with closing(sqlite3.connect(library_loaded.replica_path)) as conn, conn:
        for index, name in enumerate(SEA + HILL):
            conn.execute(
                "INSERT INTO replica (name, tags, processed_at, file_size, revision) VALUES (?, ?, ?, 4, 1)",
                (name, "sea" if name in SEA else "hill", f"2026-01-01T00:{index:02d}:00"),
            )

    client = MagicMock(name="tv")
    client.host = "frame.local"
    client.token = "SAVED"
    client.tv_ready = False  # asleep: no TV reads during setup
    client.async_initialize_database = AsyncMock()
    client.async_connect_and_pair = AsyncMock()
    client.async_disconnect = AsyncMock()
    client.async_get_state = AsyncMock(return_value={"status": "off"})
    client.async_get_artmode_status = AsyncMock(return_value="off")

    entry = MockConfigEntry(
        domain=DOMAIN,
        version=4,
        title="Living",
        data={CONF_KIND: KIND_FRAME, "host": "frame.local", "token": "SAVED"},
        options={},
    )
    entry.add_to_hass(hass)
    with patch(f"{PKG}.api.SamsungFrameClient", return_value=client):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        assert entry.state is ConfigEntryState.LOADED
        # Fill and trim talk to the TV; these tests are about the rule.
        entry.runtime_data.frame.request_fill = MagicMock()
        yield entry
        if entry.state is ConfigEntryState.LOADED:
            assert await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()


def _rule_entity_id(hass, entry) -> str:
    entity_id = er.async_get(hass).async_get_entity_id("text", DOMAIN, f"{entry.entry_id}_rotation_rule")
    assert entity_id is not None
    return entity_id


def _stored_rule(entry) -> str:
    with closing(sqlite3.connect(entry.runtime_data.frame.db_path)) as conn:
        return frame_store.get_rule(conn)


async def _set_rule(hass, rule: str) -> dict:
    return await hass.services.async_call(
        DOMAIN, "set_rule", {"rule": rule}, blocking=True, return_response=True
    )


async def test_long_rule_is_stored_whole_and_the_entity_shortens_it(hass, frame_entry, caplog):
    entry = frame_entry
    response = await _set_rule(hass, LONG_RULE)
    await hass.async_block_till_done()

    assert response == {"error": None, "count": len(LONG_MEMBERS)}
    assert _stored_rule(entry) == LONG_RULE
    frame = entry.runtime_data.frame
    assert frame.rule() == LONG_RULE
    assert frame.playlist().names == LONG_MEMBERS

    state = hass.states.get(_rule_entity_id(hass, entry))
    assert state.state == LONG_RULE[:254] + "…"
    assert len(state.state) == 255
    assert state.attributes["full_rule"] == LONG_RULE
    assert state.attributes["full_length"] == len(LONG_RULE)
    shown = state.attributes["readable_rule"]
    assert shown == LONG_RULE.replace("-#", "- #").replace("+#", "+ #")
    known = {"sea", "hill"}
    assert parse_rule(shown, known) == parse_rule(LONG_RULE, known)

    # The playlist rebuild after a library change uses the full rule too: a
    # new sea picture joins, a new hill picture does not.
    with closing(sqlite3.connect(frame.library.replica_path)) as conn, conn:
        conn.executemany(
            "INSERT INTO replica (name, tags, processed_at, file_size, revision) VALUES (?, ?, ?, 4, 1)",
            [("sea20.jpg", "sea", "2026-02-01"), ("hill20.jpg", "hill", "2026-02-02")],
        )
    await frame.on_library_changed(MagicMock())
    assert frame.playlist().names == [*LONG_MEMBERS, "sea20.jpg"]
    assert frame.rule() == LONG_RULE
    # The entity wrote its state on every change without failing.
    assert "listener failed" not in caplog.text


async def test_full_rule_is_not_recorded():
    assert "full_rule" in text.FrameRotationRuleText._unrecorded_attributes
    assert "full_length" not in text.FrameRotationRuleText._unrecorded_attributes


async def test_readable_rule_is_not_recorded():
    assert "readable_rule" in text.FrameRotationRuleText._unrecorded_attributes


async def test_the_refusal_is_translated(hass):
    key = f"component.{DOMAIN}.exceptions.rule_too_long_to_edit.message"
    en = await async_get_translations(hass, "en", "exceptions", [DOMAIN])
    de = await async_get_translations(hass, "de", "exceptions", [DOMAIN])
    assert en[key] == REFUSAL
    assert "255" in de[key] and "frame_curator.set_rule" in de[key]


async def test_long_rule_survives_a_restart(hass, frame_entry):
    entry = frame_entry
    await _set_rule(hass, LONG_RULE)
    await hass.async_block_till_done()

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED

    frame = entry.runtime_data.frame
    frame.request_fill = MagicMock()
    assert frame.rule() == LONG_RULE
    assert _stored_rule(entry) == LONG_RULE
    assert frame.playlist().names == LONG_MEMBERS
    state = hass.states.get(_rule_entity_id(hass, entry))
    assert state.state == LONG_RULE[:254] + "…"
    assert state.attributes["full_rule"] == LONG_RULE


async def test_editing_the_entity_is_refused_while_the_rule_is_long(hass, frame_entry):
    entry = frame_entry
    await _set_rule(hass, LONG_RULE)
    await hass.async_block_till_done()
    entity_id = _rule_entity_id(hass, entry)

    with pytest.raises(ServiceValidationError) as caught:
        await hass.services.async_call(
            "text", "set_value", {"entity_id": entity_id, "value": "hill"}, blocking=True
        )
    assert caught.value.translation_domain == DOMAIN
    assert caught.value.translation_key == "rule_too_long_to_edit"
    # HA drops a translated message's final full stop.
    assert str(caught.value) == REFUSAL.removesuffix(".")

    # Not even the shortened state itself is written back.
    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(
            "text",
            "set_value",
            {"entity_id": entity_id, "value": hass.states.get(entity_id).state},
            blocking=True,
        )
    assert _stored_rule(entry) == LONG_RULE
    assert entry.runtime_data.frame.playlist().names == LONG_MEMBERS
    assert hass.states.get(entity_id).attributes["full_rule"] == LONG_RULE


async def test_the_entity_edits_again_once_the_rule_is_short(hass, frame_entry):
    entry = frame_entry
    entity_id = _rule_entity_id(hass, entry)

    await hass.services.async_call("text", "set_value", {"entity_id": entity_id, "value": "hill"}, blocking=True)
    await hass.async_block_till_done()
    assert _stored_rule(entry) == "hill"
    state = hass.states.get(entity_id)
    assert state.state == "hill"
    assert state.attributes["full_rule"] == "hill"
    assert state.attributes["full_length"] == 4

    # Long, then short again through the action: the entity accepts edits.
    await _set_rule(hass, LONG_RULE)
    await _set_rule(hass, "sea")
    await hass.async_block_till_done()
    await hass.services.async_call("text", "set_value", {"entity_id": entity_id, "value": "hill"}, blocking=True)
    await hass.async_block_till_done()
    assert _stored_rule(entry) == "hill"
    assert entry.runtime_data.frame.playlist().names == HILL


def _rule_of(head: str) -> str:
    """``head`` and 21 picture exceptions: len(head) + 252 characters."""
    terms = [f"-#{picture_id(name)}" for name in SEA[:10]] + [f"+#{picture_id(name)}" for name in HILL[:11]]
    return head + "".join(f", {term}" for term in terms)


async def test_a_rule_of_exactly_255_characters_stays_editable(hass, frame_entry):
    entry = frame_entry
    rule = _rule_of("sea")
    assert len(rule) == 255
    await _set_rule(hass, rule)
    await hass.async_block_till_done()
    entity_id = _rule_entity_id(hass, entry)
    state = hass.states.get(entity_id)
    assert state.state == rule
    assert state.attributes["full_length"] == 255

    await hass.services.async_call("text", "set_value", {"entity_id": entity_id, "value": "hill"}, blocking=True)
    await hass.async_block_till_done()
    assert _stored_rule(entry) == "hill"
    assert hass.states.get(entity_id).state == "hill"


async def test_a_rule_of_256_characters_is_shortened_and_refuses_edits(hass, frame_entry):
    entry = frame_entry
    rule = _rule_of("hill")
    assert len(rule) == 256
    await _set_rule(hass, rule)
    await hass.async_block_till_done()
    entity_id = _rule_entity_id(hass, entry)
    state = hass.states.get(entity_id)
    assert state.state == rule[:254] + "…"
    assert len(state.state) == 255
    assert state.attributes["full_rule"] == rule
    assert state.attributes["full_length"] == 256

    with pytest.raises(ServiceValidationError) as caught:
        await hass.services.async_call("text", "set_value", {"entity_id": entity_id, "value": "sea"}, blocking=True)
    assert caught.value.translation_key == "rule_too_long_to_edit"
    assert _stored_rule(entry) == rule


async def test_the_index_carries_the_full_rule(hass, frame_entry, hass_ws_client):
    """The card reads the rule from the index, not from the shortened entity."""
    await _set_rule(hass, LONG_RULE)
    await hass.async_block_till_done()
    ws = await hass_ws_client(hass)
    await ws.send_json({"id": 1, "type": f"{DOMAIN}/index", "entry_id": frame_entry.entry_id})
    reply = await ws.receive_json()
    assert reply["success"], reply
    assert reply["result"]["frame"]["rule"] == LONG_RULE
