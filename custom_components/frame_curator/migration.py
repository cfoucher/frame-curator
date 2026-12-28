"""Support for outstanding rule repairs from the former frame data migration."""

import sqlite3

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers import issue_registry as ir

from .const import DOMAIN
from .frame_store import STATE_PENDING_RULE

ISSUE_RULE_DIFFERS = "rule_differs"


def pending_rule(conn: sqlite3.Connection) -> str:
    """The migrated rule waiting for "apply the rule now" ('' when none)."""
    row = conn.execute("SELECT value FROM frame_state WHERE key = ?", (STATE_PENDING_RULE,)).fetchone()
    return (row[0] or "") if row else ""


def _issue_id(kind: str, entry: ConfigEntry) -> str:
    return f"{kind}_{entry.entry_id}"


def _register_rule_differs_issue(hass: HomeAssistant, frame_entry: ConfigEntry, result) -> None:
    """Preserve the old issue registration until its separate removal.

    The upgrade no longer produces new issues. Home Assistant still loads the
    persistent ones with these fields and sends them to the same repair flow.
    """
    if result.rule_differs:
        ir.async_create_issue(
            hass,
            DOMAIN,
            _issue_id(ISSUE_RULE_DIFFERS, frame_entry),
            is_fixable=True,
            is_persistent=True,
            severity=ir.IssueSeverity.WARNING,
            translation_key=ISSUE_RULE_DIFFERS,
            translation_placeholders={
                "frame": frame_entry.title,
                "rule": result.rule,
                "playlist_count": str(result.report.playlist),
                "rule_count": str(result.report.rule_count),
            },
            data={"entry_id": frame_entry.entry_id},
        )
