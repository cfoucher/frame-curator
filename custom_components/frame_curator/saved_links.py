"""3.5.0: Update "Xmas" makes the other frames that are on Xmas, unchanged, follow."""

from __future__ import annotations

import logging
import sqlite3
from collections.abc import Callable, Sequence

from homeassistant.auth.permissions.const import POLICY_CONTROL
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError

from . import targets
from .frame_runtime import FrameRuntime

_LOGGER = logging.getLogger(__name__)

CHANGED_MEANWHILE = "The frame's rule or saved rotation changed meanwhile, so it was not linked"


def may_control(hass: HomeAssistant, user, entry) -> bool:
    """Whether ``user`` may change this frame: an admin, or control of its media player.

    The same check Home Assistant makes before an entity service call. A frame
    without a media player entity can be changed by admins only.
    """
    if user is None or user.is_admin:
        return True
    from .index import _media_player_entity

    entity_id = _media_player_entity(hass, entry)
    return entity_id is not None and user.permissions.check_entity(entity_id, POLICY_CONTROL)


async def async_link_origin(
    target, saved_id: str, *, expect_rule: str, expect_link: str | None = None
) -> dict | None:
    """Link the frame the change came from; ``{"title", "error"}`` if that failed.

    The link is written only if, in the frame's writer, the frame still plays
    ``expect_rule`` (and, given ``expect_link``, is still linked to it): an
    automation's rule that landed meanwhile is never relabelled. The saved
    list is already written when this runs, so a failure here is reported in
    the reply, never raised.
    """
    try:
        state = await target.runtime.frame.set_saved_link(
            saved_id, expect_rule=expect_rule, expect_link=expect_link
        )
    except sqlite3.Error as err:
        return {"title": target.entry.title, "error": f"Cannot save the link: {err}"}
    if state == FrameRuntime.LINK_DONE:
        return None
    if state == FrameRuntime.LINK_CHANGED:
        return {"title": target.entry.title, "error": CHANGED_MEANWHILE}
    return {"title": target.entry.title, "error": "The frame was unloaded"}


async def async_settle_origin(
    hass: HomeAssistant,
    user,
    entry,
    saved_id: str,
    *,
    old_rule: str | None,
    new_rule: str,
    expect_link: str | None,
    may_follow: bool,
) -> tuple[bool, dict | None]:
    """Link the frame a written change came from, or make it follow: (followed, failure).

    Runs after the store write, so it reports a problem and never raises. The
    frame is looked up, and ``user``'s permission on it checked, now: the entry
    may have reloaded during the write. A reload still running is not waited for.
    A frame that cannot be linked because it went back to ``old_rule`` during
    the write follows, if ``may_follow``, by the same test as other followers.
    """
    target = targets.loaded_frame_target(hass, entry.entry_id)
    if target is None:
        return False, {"title": entry.title, "error": "The frame was unloaded"}
    if not may_control(hass, user, target.entry):
        return False, {"title": entry.title, "error": "Not permitted"}
    state, error = FrameRuntime.FOLLOW_SKIPPED, None
    try:
        problem = await async_link_origin(
            target, saved_id, expect_rule=new_rule, expect_link=expect_link
        )
        if problem and may_follow and old_rule is not None and old_rule != new_rule:
            state, error = await target.runtime.frame.follow_saved(
                saved_id, old_rule, new_rule, permitted=may_control(hass, user, target.entry)
            )
    except HomeAssistantError as err:  # enrolled storage refused the frame's database
        state, error = FrameRuntime.FOLLOW_FAILED, str(err)
    if state == FrameRuntime.FOLLOW_DONE:
        return True, None
    if state == FrameRuntime.FOLLOW_FAILED:
        _LOGGER.warning("%s did not follow the saved rotation: %s", target.entry.title, error)
        return False, {"title": entry.title, "error": error or ""}
    return False, problem


async def async_follow(
    hass: HomeAssistant,
    saved_id: str,
    old_rule: str,
    new_rule: str,
    origin_entry_id: str | None,
    permitted: Callable[[targets.FrameActionTarget], bool] | None = None,
    *,
    admitted: Sequence[targets.FrameActionTarget] = (),
) -> tuple[list[str], list[dict[str, str]]]:
    """Switch every other loaded frame on ``saved_id`` and ``old_rule`` to ``new_rule``.

    Each follower's "still on the saved rotation, unchanged" test runs inside
    that frame's own writer, in the same step as its write, so a frame whose
    rule changed meanwhile is left alone. A follower that ``permitted`` refuses
    (the user may not control it) is left alone and reported as "Not
    permitted". Returns the titles of the frames that followed and
    ``[{"title", "error"}]`` for those that could not (they keep their rule and
    so show "edited"). Edited frames, frames on another rotation and the
    origin are not reported.
    """
    followed: list[str] = []
    failed: list[dict[str, str]] = []
    if old_rule == new_rule:
        return followed, failed
    live = targets.loaded_frame_targets(hass)
    live_ids = {target.entry.entry_id for target in live}
    for target in live:
        if target.entry.entry_id == origin_entry_id:
            continue
        allowed = permitted is None or permitted(target)
        state, error = await target.runtime.frame.follow_saved(
            saved_id, old_rule, new_rule, permitted=allowed
        )
        if state == FrameRuntime.FOLLOW_DONE:
            followed.append(target.entry.title)
        elif state == FrameRuntime.FOLLOW_FAILED:
            _LOGGER.warning("%s did not follow the saved rotation: %s", target.entry.title, error)
            failed.append({"title": target.entry.title, "error": error or ""})
    for target in admitted:
        entry_id = target.entry.entry_id
        frame = target.runtime.frame
        if (
            entry_id != origin_entry_id and entry_id not in live_ids
            and frame.stored_link() == saved_id and frame.rule() == old_rule
        ):
            error = "The frame was unloaded"
            _LOGGER.warning("%s did not follow the saved rotation: %s", target.entry.title, error)
            failed.append({"title": target.entry.title, "error": error})
    return followed, failed
