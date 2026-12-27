"""Report a config entry that did not start for one hour.

The scan of ``alert_sender`` calls ``NotStarted.check`` before it reads the
Repairs, so a Repair raised here is sent by the same scan. The Repair is not
persistent: after a restart the registry holds it inactive until this check
raises it again or deletes it.
"""

from __future__ import annotations

import logging
from collections.abc import Collection
from datetime import datetime, timedelta

from homeassistant.config_entries import SOURCE_IGNORE, ConfigEntry, ConfigEntryState
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import issue_registry as ir
from homeassistant.loader import IntegrationNotFound, async_get_integration

from . import roles
from .alerts import ALERT_DATA_KEY, ALERT_VERSION, Owner
from .const import CONF_ROLE, DOMAIN, KIND_FRAME, KIND_LIBRARY, ROLE_CLIENT

_LOGGER = logging.getLogger(__name__)

ISSUE_NOT_STARTED = "entry_not_started"
NOT_STARTED_AFTER = timedelta(hours=1)
TV_SETUP_GROUP_PREFIX = "setup_"

_PREFIX = f"{ISSUE_NOT_STARTED}_"
_HA_DOMAIN = "homeassistant"


def _switched_off(entry: ConfigEntry) -> bool:
    return bool(entry.disabled_by) or entry.source == SOURCE_IGNORE


class NotStarted:
    """Watch the entries of Frame Curator and its companions."""

    def __init__(self, hass: HomeAssistant) -> None:
        self.hass = hass
        self._since: dict[str, datetime] = {}  # entry id -> first scan that saw it not loaded
        self._removed: set[str] = set()  # domains whose integration files are gone
        self._reported: set[str] = set()  # domains already logged as not readable

    async def async_find_removed(self, domains: Collection[str]) -> set[str]:
        """Note which of ``domains`` the user removed.

        Return those Home Assistant cannot look up at all, such as a registered
        name with a dot: they are not "removed", but have no texts to load.
        """
        removed, broken = set(), set()
        for domain in sorted(domains):
            try:
                await async_get_integration(self.hass, domain)
            except IntegrationNotFound:
                removed.add(domain)
            except Exception as err:  # noqa: BLE001 - one bad domain must not stop the messages
                broken.add(domain)
                if domain not in self._reported:
                    self._reported.add(domain)
                    _LOGGER.warning("Cannot look up the integration %s (%s)", domain, type(err).__name__)
        self._removed = removed
        return broken

    @callback
    def check(self, domains: Collection[str], *, now: datetime, in_grace: bool, storage_open: bool) -> None:
        """Raise the Repairs that are due and delete those that are over.

        ``storage_open``: a Repair about the library's storage is active.
        """
        library = roles.library_entry(self.hass)
        if library is None or in_grace:
            self._since = {}
            if library is None:  # nothing is watched
                for issue_id in self._issue_ids():
                    ir.async_delete_issue(self.hass, DOMAIN, issue_id)
            return
        self._delete_over()
        library_down = library.state is not ConfigEntryState.LOADED
        storage_named = storage_open and library.data.get(CONF_ROLE) != ROLE_CLIENT
        since: dict[str, datetime] = {}
        for domain in sorted(set(domains) - self._removed):
            for entry in self.hass.config_entries.async_entries(domain, include_ignore=False):
                if entry.disabled_by or entry.state is ConfigEntryState.LOADED or self._reauth_open(entry):
                    continue
                if domain == DOMAIN:
                    # Another message already names the cause.
                    if roles.entry_kind(entry) == KIND_LIBRARY:
                        if storage_named:
                            continue
                    elif library_down:
                        continue
                # never later than now: a clock set back must not delay the hour
                since[entry.entry_id] = first = min(self._since.get(entry.entry_id, now), now)
                if now - first >= NOT_STARTED_AFTER:
                    self._raise(entry)
        self._since = since

    def owner(self, issue_id: str) -> Owner:
        """Who an absent Repair of this check belonged to: "gone" needs no "Solved".

        "loaded" only while that entry is loaded: one that stopped again has no
        Repair for the first hour and is still a problem. The library entry
        plays no part: the end of this problem must not wait for it.
        """
        entry = self.hass.config_entries.async_get_entry(issue_id.removeprefix(_PREFIX))
        if entry is None or _switched_off(entry) or entry.domain in self._removed:
            return "gone"
        return "loaded" if entry.state is ConfigEntryState.LOADED else "not_loaded"

    def _issue_ids(self) -> list[str]:
        return [
            issue_id
            for domain, issue_id in ir.async_get(self.hass).issues
            if domain == DOMAIN and issue_id.startswith(_PREFIX)
        ]

    def _delete_over(self) -> None:
        """Delete the Repairs of entries that are loaded, switched off or gone."""
        for issue_id in self._issue_ids():
            if self.owner(issue_id) != "not_loaded":
                ir.async_delete_issue(self.hass, DOMAIN, issue_id)

    def _reauth_open(self, entry: ConfigEntry) -> bool:
        """Whether the sign-in message covers this entry."""
        issue_id = f"config_entry_reauth_{entry.domain}_{entry.entry_id}"
        issue = ir.async_get(self.hass).async_get_issue(_HA_DOMAIN, issue_id)
        return issue is not None and issue.active

    def _raise(self, entry: ConfigEntry) -> None:
        group = "setup"
        if entry.domain == DOMAIN and roles.entry_kind(entry) == KIND_FRAME:
            group = f"{TV_SETUP_GROUP_PREFIX}{entry.entry_id.lower()}"
        ir.async_create_issue(
            self.hass,
            DOMAIN,
            f"{_PREFIX}{entry.entry_id}",
            is_fixable=False,
            is_persistent=False,
            severity=ir.IssueSeverity.ERROR,
            translation_key=ISSUE_NOT_STARTED,
            translation_placeholders={"name": entry.title},
            data={ALERT_DATA_KEY: ALERT_VERSION, "after_minutes": 0, "group": group},
        )
