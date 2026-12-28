"""Support for outstanding rule repairs from the former frame data migration."""

import sqlite3

from .frame_store import STATE_PENDING_RULE

ISSUE_RULE_DIFFERS = "rule_differs"


def pending_rule(conn: sqlite3.Connection) -> str:
    """The migrated rule waiting for "apply the rule now" ('' when none)."""
    row = conn.execute("SELECT value FROM frame_state WHERE key = ?", (STATE_PENDING_RULE,)).fetchone()
    return (row[0] or "") if row else ""
