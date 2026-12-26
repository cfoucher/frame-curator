"""Phone messages on an enrolled primary, and saving the chosen phones."""

import logging
from unittest.mock import patch

import pytest
from homeassistant.exceptions import ServiceValidationError

from custom_components.frame_curator import library_runtime as setup
from custom_components.frame_curator.alert_sender import ALERT_SENDER_KEY, STORE_KEY
from custom_components.frame_curator.const import CONF_NOTIFY_ACTIONS, DOMAIN
from tests import test_primary_writer as primary_tests
from tests.test_alert_sender import PHONE, flush, mark
from tests.test_library_runtime import _client_entry, _primary, cache_root, http

__all__ = ["cache_root", "http"]  # fixtures of the library's tests

enrolled_fixture = primary_tests.enrolled_fixture
enrolled_service = primary_tests.enrolled_service
pytestmark = primary_tests.pytestmark


async def test_enrolled_primary_saves_sender_state(hass, enrolled_service, hass_storage, caplog):
    sender = hass.data[DOMAIN][ALERT_SENDER_KEY]
    mark(hass, DOMAIN, "key_refused", "key_refused")

    await sender.async_scan()
    await flush(hass)

    assert f"{DOMAIN}|key_refused" in hass_storage[STORE_KEY]["data"]["problems"]
    records = [*caplog.get_records("setup"), *caplog.records]
    assert not [r for r in records if r.levelno >= logging.ERROR]
    assert not [r for r in records if r.exc_info and issubclass(r.exc_info[0], ServiceValidationError)]
    assert not [r for r in records if "WriterBlocked" in r.getMessage() or "ServiceValidationError" in r.getMessage()]


async def assert_saving_notify_actions_keeps_the_runtime(hass, entry) -> None:
    runtime = entry.runtime_data
    assert runtime is not None
    with patch.object(hass.config_entries, "async_schedule_reload") as reload:
        hass.config_entries.async_update_entry(entry, options={**entry.options, CONF_NOTIFY_ACTIONS: [PHONE]})
        await hass.async_block_till_done()

        reload.assert_not_called()
        assert entry.runtime_data is runtime

        # The update listener does run: a setting that needs a reload asks for one.
        hass.config_entries.async_update_entry(entry, options={**entry.options, "cache_cap_gb": 7})
        await hass.async_block_till_done()

        reload.assert_called_once_with(entry.entry_id)


@pytest.mark.parametrize("role", ["primary", "client"])
async def test_saving_notify_actions_does_not_reload_the_library(
    http, hass, tmp_path, cache_root, monkeypatch, role,
):
    # No sync and no exports: nothing here talks to a source.
    monkeypatch.setattr(setup, "async_at_started", lambda *_: lambda: None)
    entry = _primary(tmp_path)[0] if role == "primary" else _client_entry()
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id), entry.reason

    await assert_saving_notify_actions_keeps_the_runtime(hass, entry)


async def test_saving_notify_actions_does_not_reload_an_enrolled_primary(hass, enrolled_service):
    _storage, entry, _original, _token = enrolled_service

    await assert_saving_notify_actions_keeps_the_runtime(hass, entry)
