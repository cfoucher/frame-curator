"""Repairs on a client about its library source, from the outcome of the sync.

Only the person in this home can act on them, so they are marked for the
phone. An unload leaves them: a reload is not the end of a problem.
"""

from __future__ import annotations

from awesomeversion import AwesomeVersion
from awesomeversion.exceptions import AwesomeVersionException
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import issue_registry as ir

from .alerts import ALERT_DATA_KEY, ALERT_VERSION
from .const import DOMAIN
from .sync import SyncStatus

ISSUE_SOURCE_KEY_REFUSED = "source_key_refused"
ISSUE_SOURCE_UPDATE_NEEDED = "source_update_needed"
KEY_REFUSED_TRIES = 2
ANSWERED = frozenset({None, "file", "cache"})  # the library request got an answer


class SourceHealth:
    """Watch the sync's outcomes for one load of a client's library entry."""

    def __init__(self, hass: HomeAssistant, *, own_version: str) -> None:
        self.hass = hass
        self._own_version = own_version
        self._refused = 0

    @callback
    def observe(self, status: SyncStatus) -> None:
        """Raise or clear the Repairs from one outcome of the sync."""
        if status.error_code == "key_refused":
            self._refused += 1
            if self._refused >= KEY_REFUSED_TRIES:
                ir.async_create_issue(
                    self.hass,
                    DOMAIN,
                    ISSUE_SOURCE_KEY_REFUSED,
                    is_fixable=False,
                    is_persistent=False,
                    severity=ir.IssueSeverity.ERROR,
                    translation_key=ISSUE_SOURCE_KEY_REFUSED,
                    data={ALERT_DATA_KEY: ALERT_VERSION, "after_minutes": 60, "group": "key_refused"},
                )
        elif status.error_code in ANSWERED:
            self._refused = 0
            # Also when this load never raised it: one from before a restart must go.
            ir.async_delete_issue(self.hass, DOMAIN, ISSUE_SOURCE_KEY_REFUSED)
        self._check_version(status)

    @callback
    def _check_version(self, status: SyncStatus) -> None:
        """An older box is told whatever the outcome; only an answer clears the Repair."""
        minimum = status.source_min_client
        if not self._older_than(minimum):
            if status.error_code in ANSWERED:
                ir.async_delete_issue(self.hass, DOMAIN, ISSUE_SOURCE_UPDATE_NEEDED)
            return
        ir.async_create_issue(
            self.hass,
            DOMAIN,
            ISSUE_SOURCE_UPDATE_NEEDED,
            is_fixable=False,
            is_persistent=False,
            severity=ir.IssueSeverity.ERROR,
            translation_key=ISSUE_SOURCE_UPDATE_NEEDED,
            translation_placeholders={"version": minimum},
            data={ALERT_DATA_KEY: ALERT_VERSION, "after_minutes": 60, "group": "update_needed"},
        )

    def _older_than(self, minimum: str | None) -> bool:
        if minimum is None:
            return False
        try:
            return AwesomeVersion(self._own_version) < AwesomeVersion(minimum)
        except (AwesomeVersionException, ValueError):  # ValueError: too many digits to read
            return False  # a version that cannot be compared says nothing


@callback
def async_clear_source_issues(hass: HomeAssistant) -> None:
    """Remove the Repairs about a source that this box no longer has."""
    for issue_id in (ISSUE_SOURCE_KEY_REFUSED, ISSUE_SOURCE_UPDATE_NEEDED):
        ir.async_delete_issue(hass, DOMAIN, issue_id)
