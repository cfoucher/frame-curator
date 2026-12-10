"""3.5.0: Update "Xmas" makes the other frames that are on Xmas, unchanged, follow."""

from __future__ import annotations

import logging
import sqlite3

from homeassistant.core import HomeAssistant

from . import targets
from .frame_runtime import FrameRuntime

_LOGGER = logging.getLogger(__name__)


async def async_link_origin(target, saved_id: str) -> dict | None:
    """Link the frame the change came from; ``{"title", "error"}`` if that failed.

    The saved list is already written when this runs, so a failure here is
    reported in the reply, never raised.
    """
    try:
        if await target.runtime.frame.set_saved_link(saved_id):
            return None
        error = "The frame was unloaded"
    except sqlite3.Error as err:
        error = f"Cannot save the link: {err}"
    return {"title": target.entry.title, "error": error}


async def async_follow(
    hass: HomeAssistant,
    saved_id: str,
    old_rule: str,
    new_rule: str,
    origin_entry_id: str | None,
) -> tuple[list[str], list[dict[str, str]]]:
    """Switch every other loaded frame on ``saved_id`` and ``old_rule`` to ``new_rule``.

    Each follower's "still on the saved rotation, unchanged" test runs inside
    that frame's own writer, in the same step as its write, so a frame whose
    rule changed meanwhile is left alone. Returns the titles of the frames that
    followed and ``[{"title", "error"}]`` for those that could not (they keep
    their rule and so show "(edited)"). Edited frames, frames on another
    rotation and the origin are not reported.
    """
    followed: list[str] = []
    failed: list[dict[str, str]] = []
    if old_rule == new_rule:
        return followed, failed
    for target in targets.loaded_frame_targets(hass):
        if target.entry.entry_id == origin_entry_id:
            continue
        state, error = await target.runtime.frame.follow_saved(saved_id, old_rule, new_rule)
        if state == FrameRuntime.FOLLOW_DONE:
            followed.append(target.entry.title)
        elif state == FrameRuntime.FOLLOW_FAILED:
            _LOGGER.warning("%s did not follow the saved rotation: %s", target.entry.title, error)
            failed.append({"title": target.entry.title, "error": error or ""})
    return followed, failed
