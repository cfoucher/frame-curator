"""A config entry that did not start for one hour: its Repair and message."""
import asyncio
import dataclasses
from datetime import timedelta
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from homeassistant.config_entries import ConfigEntryDisabler, ConfigEntryState
from homeassistant.helpers import issue_registry as ir
from homeassistant.loader import IntegrationNotFound
from homeassistant.setup import async_setup_component

from custom_components.frame_curator import alert_sender, not_started
from custom_components.frame_curator.const import DOMAIN
from tests import test_alert_sender as helpers
from tests.ha_helpers import MockConfigEntry

PKG = "custom_components.frame_curator"
NOT_LOADED_STATES = [
    ConfigEntryState.SETUP_ERROR,
    ConfigEntryState.SETUP_RETRY,
    ConfigEntryState.MIGRATION_ERROR,
    ConfigEntryState.NOT_LOADED,
    ConfigEntryState.FAILED_UNLOAD,
    ConfigEntryState.SETUP_IN_PROGRESS,
    ConfigEntryState.UNLOAD_IN_PROGRESS,
]

clock = helpers.clock
senders = helpers.senders
start = helpers.start


@pytest.fixture
def installed(monkeypatch):
    """The companion's integration files are there, as far as the loader says."""
    loader = AsyncMock()
    monkeypatch.setattr(not_started, "async_get_integration", loader)
    return loader


def issue_of(hass, entry):
    return ir.async_get(hass).async_get_issue(DOMAIN, f"entry_not_started_{entry.entry_id}")


def not_started_issues(hass) -> list[str]:
    return sorted(i for d, i in ir.async_get(hass).issues if d == DOMAIN and i.startswith("entry_not_started_"))


def titles(phone) -> list[str]:
    return [call["title"] for call in phone.calls]


def tv(hass, state=ConfigEntryState.SETUP_RETRY, **kwargs):
    return helpers.tv_entry(hass, state=state, **kwargs)


def library(hass, role="primary", state=ConfigEntryState.LOADED):
    lib = helpers.library(hass, role)
    lib.mock_state(hass, state)
    return lib


async def watch(sender, clock, **kwargs) -> None:
    """Start the clock of the not-loaded entries, then look again later."""
    await sender.async_scan()
    await helpers.scan_after(sender, clock, **kwargs)


def test_names_and_time():
    assert alert_sender.ISSUE_NOT_STARTED == not_started.ISSUE_NOT_STARTED == "entry_not_started"
    assert alert_sender.NOT_STARTED_AFTER == not_started.NOT_STARTED_AFTER == timedelta(hours=1)


# --- the Repair and its message ---------------------------------------------


async def test_own_entry_not_loaded_for_an_hour_raises_and_sends(hass, clock, start):
    library(hass)
    frame = tv(hass)
    phone = helpers.Phone(hass)
    sender = await start()

    await watch(sender, clock, minutes=59)
    assert issue_of(hass, frame) is None
    assert phone.calls == []

    await helpers.scan_after(sender, clock, minutes=1)

    issue = issue_of(hass, frame)
    assert issue.data == {"frame_curator_alert": 1, "after_minutes": 0, "group": f"setup_{frame.entry_id.lower()}"}
    assert (issue.is_persistent, issue.is_fixable, issue.severity) == (False, False, ir.IssueSeverity.ERROR)
    assert issue.translation_key == "entry_not_started"
    assert issue.translation_placeholders == {"name": "Living room"}
    assert titles(phone) == ["Living room did not start"]
    assert phone.calls[0]["message"] == (
        "Living room has not been running for more than an hour. Restart Home Assistant. If this message "
        "comes back, open Settings > Devices & services, select Living room and read the error shown there."
    )
    assert phone.tags == [f"frame_curator_setup_{frame.entry_id.lower()}"]


@pytest.mark.parametrize("state", NOT_LOADED_STATES)
async def test_every_state_but_loaded_counts(hass, clock, start, state):
    library(hass)
    frame = tv(hass, state)
    sender = await start()

    await watch(sender, clock, minutes=60)

    assert issue_of(hass, frame) is not None


async def test_saved_domain_entry_not_loaded_raises(hass, clock, start, installed):
    library(hass)
    other = helpers.companion(hass, state=ConfigEntryState.SETUP_ERROR)
    sender = await start()
    await sender.async_scan()
    sender = await helpers.restart(hass, sender, start)  # nothing registers this time

    await watch(sender, clock, minutes=60)

    assert issue_of(hass, other) is not None


async def test_library_entry_not_loaded_still_sends(hass, clock, start):
    lib = library(hass, state=ConfigEntryState.SETUP_ERROR)
    phone = helpers.Phone(hass)
    sender = await start()

    await watch(sender, clock, minutes=60)

    assert issue_of(hass, lib) is not None
    assert len(phone.calls) == 1


async def test_other_home_gets_the_message(hass, clock, start):
    library(hass, "client")
    frame = tv(hass)
    phone = helpers.Phone(hass)
    sender = await start()

    await watch(sender, clock, minutes=60)

    assert titles(phone) == ["Living room did not start"]
    assert phone.tags == [f"frame_curator_setup_{frame.entry_id.lower()}"]


# --- what does not count ----------------------------------------------------


async def test_ignored_tv_does_not_count(hass, clock, start):
    library(hass)
    frame = tv(hass, ConfigEntryState.NOT_LOADED, source="ignore")
    sender = await start()

    await watch(sender, clock, hours=3)

    assert issue_of(hass, frame) is None


async def test_integration_files_removed_does_not_count(hass, clock, start, monkeypatch):
    library(hass)
    other = helpers.companion(hass, state=ConfigEntryState.SETUP_ERROR)
    loader = AsyncMock(side_effect=IntegrationNotFound(helpers.OTHER))
    monkeypatch.setattr(not_started, "async_get_integration", loader)
    sender = await start()

    await watch(sender, clock, hours=3)

    assert issue_of(hass, other) is None
    loader.assert_awaited_with(hass, helpers.OTHER)


async def test_integration_files_removed_after_the_message_sends_no_solved(hass, clock, start, installed):
    library(hass)
    other = helpers.companion(hass, state=ConfigEntryState.SETUP_ERROR)
    phone = helpers.Phone(hass)
    sender = await start()
    await watch(sender, clock, minutes=60)
    assert len(phone.calls) == 1

    installed.side_effect = IntegrationNotFound(helpers.OTHER)
    await watch(sender, clock, minutes=20)

    assert issue_of(hass, other) is None
    assert len(phone.calls) == 1
    assert sender.problems() == []


async def test_disabled_entry_does_not_count(hass, clock, start):
    library(hass)
    frame = tv(hass)
    await hass.config_entries.async_set_disabled_by(frame.entry_id, ConfigEntryDisabler.USER)
    assert frame.disabled_by is ConfigEntryDisabler.USER
    sender = await start()

    await watch(sender, clock, hours=3)

    assert issue_of(hass, frame) is None


async def test_reauth_entry_is_not_counted_twice(hass, clock, start):
    library(hass)
    frame = tv(hass, ConfigEntryState.SETUP_ERROR)
    helpers.reauth(hass, helpers.reauth_id(frame.entry_id))
    phone = helpers.Phone(hass)
    sender = await start()

    await watch(sender, clock, minutes=60)
    await helpers.scan_after(sender, clock, minutes=60)

    assert issue_of(hass, frame) is None
    assert phone.tags == [f"frame_curator_reauth_{frame.entry_id.lower()}"]


async def test_an_inactive_reauth_repair_does_not_hide_the_entry(hass, clock, start):
    library(hass)
    frame = tv(hass, ConfigEntryState.SETUP_ERROR)
    helpers.reauth(hass, helpers.reauth_id(frame.entry_id))
    make_inactive(hass, "homeassistant", helpers.reauth_id(frame.entry_id))
    sender = await start()

    await watch(sender, clock, minutes=60)

    assert issue_of(hass, frame) is not None


async def test_frames_are_not_counted_while_the_library_is_down(hass, clock, start):
    lib = library(hass, state=ConfigEntryState.SETUP_RETRY)
    tv(hass)
    tv(hass, title="Kitchen")
    phone = helpers.Phone(hass)
    sender = await start()

    await watch(sender, clock, minutes=60)

    assert not_started_issues(hass) == [f"entry_not_started_{lib.entry_id}"]
    assert len(phone.calls) == 1


async def test_library_not_counted_while_a_storage_repair_is_active(hass, clock, start):
    library(hass, state=ConfigEntryState.SETUP_RETRY)
    helpers.repair(hass, "cache_not_writable", placeholders={"path": "/x"})
    phone = helpers.Phone(hass)
    sender = await start()

    await watch(sender, clock, minutes=60)
    await helpers.scan_after(sender, clock, minutes=60)

    assert not_started_issues(hass) == []
    assert phone.tags == ["frame_curator_storage"]


async def test_the_other_home_counts_the_library_despite_a_storage_repair(hass, clock, start):
    lib = library(hass, "client", state=ConfigEntryState.SETUP_RETRY)
    helpers.repair(hass, "cache_not_writable", placeholders={"path": "/x"})
    sender = await start()

    await watch(sender, clock, minutes=60)

    assert issue_of(hass, lib) is not None


async def test_entry_with_tv_off_is_loaded(hass, clock, start, library_loaded, tmp_path, monkeypatch):
    assert await async_setup_component(hass, "http", {})
    hass.config.api = None
    hass.config.config_dir = str(tmp_path)
    monkeypatch.setattr(f"{PKG}.TV_PROBE_SECONDS", 0)

    async def never_answers():
        await asyncio.Event().wait()

    client = MagicMock(name="tv")
    client.host = "frame.local"
    client.token = "SAVED"
    client.tv_ready = False
    client.async_initialize_database = AsyncMock()
    client.async_connect_and_pair = AsyncMock(side_effect=never_answers)
    client.async_disconnect = AsyncMock()
    client.async_get_state = AsyncMock(return_value={"status": "off"})
    client.async_get_artmode_status = AsyncMock(return_value="off")
    client.async_get_library_data = AsyncMock(return_value={"items": []})
    library(hass)
    frame = MockConfigEntry(
        domain=DOMAIN, version=4, title="Living room", data={"kind": "frame", "host": "frame.local", "token": "SAVED"}
    )
    frame.add_to_hass(hass)
    # Before the frame: its connect task never ends, so nothing can wait for it.
    sender = await start()

    with patch(f"{PKG}.api.SamsungFrameClient", return_value=client):
        assert await hass.config_entries.async_setup(frame.entry_id)
        assert frame.state is ConfigEntryState.LOADED
        await watch(sender, clock, hours=2)
        assert issue_of(hass, frame) is None
        client.async_connect_and_pair.assert_awaited()
        assert await hass.config_entries.async_unload(frame.entry_id)


# --- the clock --------------------------------------------------------------


async def test_clock_starts_after_the_grace(hass, clock, start):
    library(hass)
    frame = tv(hass)
    sender = await start()
    sender.started_at = clock.now  # Home Assistant has just started

    await sender.async_scan()
    await helpers.scan_after(sender, clock, minutes=15)
    await helpers.scan_after(sender, clock, minutes=45)
    assert issue_of(hass, frame) is None

    await helpers.scan_after(sender, clock, minutes=15)

    assert issue_of(hass, frame) is not None


async def test_clock_restarts_after_the_entry_was_loaded(hass, clock, start):
    library(hass)
    frame = tv(hass)
    sender = await start()
    await watch(sender, clock, minutes=50)
    frame.mock_state(hass, ConfigEntryState.LOADED)
    await sender.async_scan()
    frame.mock_state(hass, ConfigEntryState.SETUP_RETRY)

    await watch(sender, clock, minutes=59)
    assert issue_of(hass, frame) is None
    await helpers.scan_after(sender, clock, minutes=1)

    assert issue_of(hass, frame) is not None


async def test_states_are_read_after_the_loader_answered(hass, clock, start, installed):
    library(hass)
    other = helpers.companion(hass, state=ConfigEntryState.SETUP_RETRY)
    sender = await start()
    await watch(sender, clock, minutes=59)

    async def loads_meanwhile(*_args):
        other.mock_state(hass, ConfigEntryState.LOADED)

    installed.side_effect = loads_meanwhile
    await helpers.scan_after(sender, clock, minutes=1)

    assert issue_of(hass, other) is None


# --- the end ----------------------------------------------------------------


async def sent(hass, clock, start):
    """A frame that did not start, its Repair raised and its message sent."""
    lib = library(hass)
    frame = tv(hass)
    phone = helpers.Phone(hass)
    sender = await start()
    await watch(sender, clock, minutes=60)
    assert titles(phone) == ["Living room did not start"]
    return sender, phone, lib, frame


async def test_entry_that_loads_clears_and_sends_solved(hass, clock, start):
    sender, phone, _lib, frame = await sent(hass, clock, start)

    frame.mock_state(hass, ConfigEntryState.LOADED)
    await watch(sender, clock, minutes=15)

    assert issue_of(hass, frame) is None
    assert titles(phone) == ["Living room did not start", "Solved"]


async def test_entry_that_stops_again_sends_no_solved(hass, clock, start):
    sender, phone, _lib, frame = await sent(hass, clock, start)

    frame.mock_state(hass, ConfigEntryState.LOADED)
    await sender.async_scan()
    assert issue_of(hass, frame) is None
    frame.mock_state(hass, ConfigEntryState.SETUP_RETRY)
    await watch(sender, clock, minutes=20)

    assert titles(phone) == ["Living room did not start"]  # no "Solved": it is down

    await helpers.scan_after(sender, clock, minutes=40)

    assert issue_of(hass, frame) is not None
    assert titles(phone) == ["Living room did not start"]  # the same episode goes on

    frame.mock_state(hass, ConfigEntryState.LOADED)
    await watch(sender, clock, minutes=15)

    assert titles(phone) == ["Living room did not start", "Solved"]


async def test_entry_disabled_after_the_message_sends_no_solved(hass, clock, start):
    sender, phone, _lib, frame = await sent(hass, clock, start)

    await hass.config_entries.async_set_disabled_by(frame.entry_id, ConfigEntryDisabler.USER)
    await watch(sender, clock, minutes=20)

    assert issue_of(hass, frame) is None
    assert len(phone.calls) == 1
    assert sender.problems() == []


async def test_removed_entry_clears_the_repair_without_a_message(hass, clock, start):
    sender, phone, _lib, frame = await sent(hass, clock, start)

    await hass.config_entries.async_remove(frame.entry_id)
    await watch(sender, clock, minutes=20)

    assert issue_of(hass, frame) is None
    assert len(phone.calls) == 1
    assert sender.problems() == []


async def test_no_library_entry_deletes_the_repairs(hass, clock, start):
    sender, phone, lib, _frame = await sent(hass, clock, start)

    await hass.config_entries.async_remove(lib.entry_id)
    await watch(sender, clock, hours=2)

    assert not_started_issues(hass) == []
    assert len(phone.calls) == 1


async def test_the_repair_stays_while_another_message_names_the_cause(hass, clock, start):
    sender, phone, lib, frame = await sent(hass, clock, start)

    lib.mock_state(hass, ConfigEntryState.SETUP_RETRY)
    await watch(sender, clock, minutes=20)

    assert issue_of(hass, frame) is not None
    assert titles(phone) == ["Living room did not start"]


def make_inactive(hass, domain, issue_id) -> None:
    """As the registry loads a Repair that is not persistent: inactive, no data."""
    registry = ir.async_get(hass)
    key = (domain, issue_id)
    registry.issues[key] = dataclasses.replace(registry.issues[key], active=False, data=None, translation_key=None)


async def test_after_a_restart_the_repair_of_a_loaded_entry_is_deleted_after_the_grace(hass, clock, start):
    sender, phone, _lib, frame = await sent(hass, clock, start)
    make_inactive(hass, DOMAIN, f"entry_not_started_{frame.entry_id}")
    frame.mock_state(hass, ConfigEntryState.LOADED)
    sender = await helpers.restart(hass, sender, start)
    sender.started_at = clock.now

    await sender.async_scan()
    assert issue_of(hass, frame) is not None  # nothing happens during the grace

    await helpers.scan_after(sender, clock, minutes=15)
    assert issue_of(hass, frame) is None
    await helpers.scan_after(sender, clock, minutes=15)

    assert titles(phone) == ["Living room did not start", "Solved"]


async def test_after_a_restart_an_entry_still_down_is_not_sent_again(hass, clock, start):
    sender, phone, _lib, frame = await sent(hass, clock, start)
    make_inactive(hass, DOMAIN, f"entry_not_started_{frame.entry_id}")
    sender = await helpers.restart(hass, sender, start)

    await watch(sender, clock, minutes=20)
    await helpers.scan_after(sender, clock, minutes=40)

    assert issue_of(hass, frame).active
    assert len(phone.calls) == 1


async def test_a_clock_set_back_does_not_delay_the_hour(hass, clock, start):
    library(hass)
    frame = tv(hass)
    sender = await start()
    sender.started_at = clock.now - timedelta(days=10)  # it has run for days
    await sender.async_scan()

    clock.forward(days=-3)
    await sender.async_scan()
    await helpers.scan_after(sender, clock, minutes=60)

    assert issue_of(hass, frame) is not None
