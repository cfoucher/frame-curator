"""Repair flows: "apply the rule now" for a migrated frame whose rule differs."""

from __future__ import annotations

from typing import Any

import voluptuous as vol
from homeassistant.components.repairs import ConfirmRepairFlow, RepairsFlow
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResult
from homeassistant.helpers import issue_registry as ir

from .const import DOMAIN
from .database import sqlite_connection
from .migration import ISSUE_RULE_DIFFERS, pending_rule


class ApplyMigratedRuleFlow(RepairsFlow):
    """Apply the rule copied from the old helper to the frame's playlist."""

    def __init__(self, entry_id: str) -> None:
        self._entry_id = entry_id

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> FlowResult:
        return await self.async_step_confirm()

    async def async_step_confirm(self, user_input: dict[str, Any] | None = None) -> FlowResult:
        if user_input is None:
            issue = ir.async_get(self.hass).async_get_issue(DOMAIN, self.issue_id)
            return self.async_show_form(
                step_id="confirm",
                data_schema=vol.Schema({}),
                description_placeholders=issue.translation_placeholders if issue else None,
            )
        entry = self.hass.config_entries.async_get_entry(self._entry_id)
        runtime = entry.runtime_data if entry is not None and entry.state is ConfigEntryState.LOADED else None
        frame = getattr(runtime, "frame", None)
        if frame is None:
            return self.async_abort(reason="frame_not_loaded")

        def _read() -> str:
            with sqlite_connection(frame.db_path) as conn:
                return pending_rule(conn)

        rule = await self.hass.async_add_executor_job(_read)
        if not rule:
            # A rule set since then superseded it: nothing is left to apply.
            ir.async_delete_issue(self.hass, DOMAIN, self.issue_id)
            return self.async_abort(reason="no_pending_rule")
        # On success set_rule also drops the pending rule and this issue.
        error = await frame.set_rule(rule)
        if error:
            # The rule keeps waiting; the issue stays.
            return self.async_abort(reason="rule_not_applied", description_placeholders={"error": error})
        return self.async_create_entry(data={})


async def async_create_fix_flow(
    hass: HomeAssistant, issue_id: str, data: dict[str, Any] | None
) -> RepairsFlow:
    """Create the fix flow for a fixable issue of this integration."""
    if issue_id.startswith(f"{ISSUE_RULE_DIFFERS}_") and data and "entry_id" in data:
        return ApplyMigratedRuleFlow(str(data["entry_id"]))
    return ConfirmRepairFlow()
