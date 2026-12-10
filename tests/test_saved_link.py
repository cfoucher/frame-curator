"""3.5.0: a frame stores which saved rotation it is on, and computes "edited"."""

# ruff: noqa: F811 - the imported fixtures are used by name as test arguments
from __future__ import annotations

from unittest.mock import patch

import pytest
from homeassistant.config_entries import ConfigEntryState
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.frame_curator import frame_store
from custom_components.frame_curator.const import CONF_KIND, DOMAIN, KIND_FRAME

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


@pytest.fixture
async def frame(hass, client, ws):
    entry = MockConfigEntry(
        domain=DOMAIN,
        version=4,
        title="Living",
        data={CONF_KIND: KIND_FRAME, "host": "living.local", "token": "SAVED"},
        options={},
    )
    with patch(f"{PKG}.api.SamsungFrameClient", return_value=_tv("living.local")):
        await _setup(hass, entry)
    runtime = entry.runtime_data.frame
    runtime.request_fill = lambda: None
    runtime.request_sync = lambda: None

    async def members(rule, *, toggle=None):
        if rule.startswith("nothing"):
            return [], REFUSED
        return ["a.jpg"], None

    runtime._members = members
    yield runtime, entry
    await _unload(hass, entry)


async def _ids(ws, **rules):
    for name, rule in rules.items():
        await ws.ok("save", name=name, rule=rule)


def _id(client, name):
    return next(i["id"] for i in client.runtime_data.saved_rotations.list() if i["name"] == name)


def _stored_id(runtime):
    import sqlite3

    conn = sqlite3.connect(runtime.db_path)
    try:
        return frame_store.get_saved_id(conn)
    finally:
        conn.close()


async def test_switch_links_and_auto_recognises(hass, client, ws, frame):
    runtime, _ = frame
    await _ids(ws, Xmas="festive")
    xmas = _id(client, "Xmas")

    assert await runtime.set_rule("festive", link=xmas) is None
    assert runtime.saved_link() == {"id": xmas, "name": "Xmas", "edited": False}

    assert await runtime.set_rule("winter") is None
    assert runtime.saved_link() is None

    assert await runtime.set_rule("festive") is None
    assert runtime.saved_link() == {"id": xmas, "name": "Xmas", "edited": False}


async def test_keep_shows_edited(hass, client, ws, frame):
    runtime, _ = frame
    await _ids(ws, Xmas="festive")
    xmas = _id(client, "Xmas")
    await runtime.set_rule("festive", link=xmas)

    assert await runtime.set_rule("festive, sea", link="keep") is None
    assert runtime.saved_link() == {"id": xmas, "name": "Xmas", "edited": True}


async def test_auto_prefers_current_link_among_duplicates(hass, client, ws, frame):
    runtime, _ = frame
    await _ids(ws, A="same", B="same")
    a, b = _id(client, "A"), _id(client, "B")

    await runtime.set_rule("same", link=b)
    await runtime.set_rule("other")
    await runtime.set_rule("same", link=b)
    # Auto keeps the current link when it is among the matches...
    await runtime.set_rule("same")
    assert runtime.saved_link()["id"] == b
    # ...and otherwise takes the first by name.
    await runtime.set_rule("nope")
    assert runtime.saved_link() is None
    await runtime.set_rule("same")
    assert runtime.saved_link()["id"] == a


async def test_refused_rule_keeps_link(hass, client, ws, frame):
    runtime, _ = frame
    await _ids(ws, Xmas="festive")
    xmas = _id(client, "Xmas")
    await runtime.set_rule("festive", link=xmas)

    error = await runtime.set_rule("nothing here")
    assert error == REFUSED
    assert runtime.saved_link() == {"id": xmas, "name": "Xmas", "edited": False}
    assert _stored_id(runtime) == xmas
    assert runtime.rule() == "festive"


async def test_dangling_link_counts_as_none(hass, client, ws, frame):
    runtime, _ = frame
    await _ids(ws, Xmas="festive")
    xmas = _id(client, "Xmas")
    await runtime.set_rule("festive", link=xmas)
    assert _stored_id(runtime) == xmas

    await ws.ok("delete", name="Xmas")
    assert runtime.saved_link() is None

    assert await runtime.set_rule("festive, sea", link="keep") is None
    assert runtime.saved_link() is None
    assert _stored_id(runtime) == ""


async def test_link_survives_reload(hass, client, ws, frame):
    runtime, entry = frame
    await _ids(ws, Xmas="festive")
    xmas = _id(client, "Xmas")
    await runtime.set_rule("festive", link=xmas)

    with patch(f"{PKG}.api.SamsungFrameClient", return_value=_tv("living.local")):
        assert await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED
    assert entry.runtime_data.frame.saved_link() == {"id": xmas, "name": "Xmas", "edited": False}


async def test_set_saved_link_and_saved_changed_notify(hass, client, ws, frame):
    runtime, _ = frame
    await _ids(ws, Xmas="festive")
    xmas = _id(client, "Xmas")
    await runtime.set_rule("festive")
    calls = []
    runtime.async_add_listener(lambda: calls.append(1))

    await runtime.set_saved_link("")
    assert runtime.saved_link() is None and _stored_id(runtime) == ""
    await runtime.set_saved_link(xmas)
    assert runtime.saved_link()["id"] == xmas and _stored_id(runtime) == xmas
    assert len(calls) == 2
    runtime.saved_changed()
    assert len(calls) == 3
