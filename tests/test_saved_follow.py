"""3.5.0: follow_saved checks inside the frame's writer; other rotations are left alone.

The websocket behaviour (Save links, Update fans out) is in test_saved_rotations.py.
"""

# ruff: noqa: F811 - the imported fixtures are used by name as test arguments
from __future__ import annotations

import pytest

from .test_saved_rotations import cache_root, client, http, ws  # noqa: F401 - fixtures
from .test_saved_wiring import _id, _set_rule, frames  # noqa: F401 - fixtures

pytestmark = pytest.mark.no_library


async def _on_xmas(hass, client, ws, frames):
    living, hall = frames
    await ws.ok("save", name="Xmas", rule="festive")
    xmas = _id(client, "Xmas")
    for entry in frames:
        assert (await _set_rule(hass, entry, "festive", saved_link=xmas))["error"] is None
    return living, hall, xmas


async def test_update_leaves_frames_on_other_rotations_alone(hass, client, ws, frames):
    living, hall, xmas = await _on_xmas(hass, client, ws, frames)
    await ws.ok("save", name="Other", rule="festive")  # same text, another rotation
    await _set_rule(hass, hall, "festive", saved_link=_id(client, "Other"))
    await _set_rule(hass, living, "festive, sea", saved_link="keep")

    result = await ws.full("update", saved_id=xmas, entry_id=living.entry_id)

    assert result["followed"] == []
    assert hall.runtime_data.frame.rule() == "festive"
    assert hall.runtime_data.frame.saved_link()["name"] == "Other"


async def test_follow_saved_checks_link_and_rule(hass, client, ws, frames):
    _living, hall, xmas = await _on_xmas(hass, client, ws, frames)
    b = hall.runtime_data.frame

    assert await b.follow_saved(xmas, "stale old rule", "festive, sea") == (b.FOLLOW_SKIPPED, None)
    assert await b.follow_saved("other-id", "festive", "festive, sea") == (b.FOLLOW_SKIPPED, None)
    assert b.rule() == "festive"

    assert await b.follow_saved(xmas, "festive", "festive, sea") == (b.FOLLOW_DONE, None)
    assert b.rule() == "festive, sea"
    assert b.saved_link() == {"id": xmas, "name": "Xmas", "edited": True}  # store still says 'festive'
