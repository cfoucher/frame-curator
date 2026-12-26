"""Repairs on a client about its source: the key is refused."""
import asyncio
import dataclasses

import pytest
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.dispatcher import async_dispatcher_send

from custom_components.frame_curator.const import CONF_KIND, CONF_SOURCE_URL, DOMAIN, KIND_FRAME
from custom_components.frame_curator.source_health import (
    ISSUE_SOURCE_KEY_REFUSED,
    ISSUE_SOURCE_UPDATE_NEEDED,
    SourceHealth,
    async_clear_source_issues,
)
from custom_components.frame_curator.sync import SIGNAL_SYNC_STATUS, SyncStatus
from tests import test_alert_sender as sender_tests
from tests import test_library_runtime as runtime_tests
from tests.ha_helpers import MockConfigEntry

pytestmark = pytest.mark.no_library

# The other modules' fixtures.
cache_root = runtime_tests.cache_root
http = runtime_tests.http
clock = sender_tests.clock
senders = sender_tests.senders
start = sender_tests.start

TITLE = "The Frame Curator key of this home is no longer accepted"
MESSAGE = (
    "New art cannot arrive. Ask the person who runs the main home for a new Frame Curator key "
    "and enter it in Frame Curator > Configure > Primary URL and key."
)
MARK = {"frame_curator_alert": 1, "after_minutes": 60, "group": "key_refused"}


def status(code=None) -> SyncStatus:
    return SyncStatus(None, 0, 0, 0, None, error_code=code)


def health(hass) -> SourceHealth:
    return SourceHealth(hass, own_version="4.8.0")


def issue(hass, issue_id=ISSUE_SOURCE_KEY_REFUSED):
    return ir.async_get(hass).async_get_issue(DOMAIN, issue_id)


def by_hand(hass, issue_id=ISSUE_SOURCE_KEY_REFUSED) -> None:
    ir.async_create_issue(
        hass, DOMAIN, issue_id, is_fixable=False, severity=ir.IssueSeverity.ERROR, translation_key=issue_id,
    )


def observe(hass, *codes) -> None:
    source = health(hass)
    for code in codes:
        source.observe(status(code))


async def test_one_refusal_raises_nothing(hass):
    observe(hass, "key_refused")

    assert issue(hass) is None


async def test_two_refusals_raise_the_marked_repair(hass):
    observe(hass, "key_refused", "key_refused")

    raised = issue(hass)
    assert raised.data == MARK
    assert raised.translation_key == "source_key_refused"
    assert (raised.is_fixable, raised.is_persistent) == (False, False)
    assert raised.severity == ir.IssueSeverity.ERROR


@pytest.mark.parametrize("answer", [None, "file", "cache"])
async def test_answer_clears_and_resets_the_count(hass, answer):
    source = health(hass)
    source.observe(status("key_refused"))
    source.observe(status(answer))
    source.observe(status("key_refused"))
    assert issue(hass) is None

    source.observe(status("key_refused"))
    source.observe(status(answer))
    assert issue(hass) is None


@pytest.mark.parametrize("unknown", ["source", "internal"])
async def test_unreachable_keeps_the_repair(hass, unknown):
    source = health(hass)
    for code in ("key_refused", unknown, "key_refused"):  # the count is kept too
        source.observe(status(code))
    assert issue(hass) is not None

    source.observe(status(unknown))

    assert issue(hass) is not None


async def test_answer_deletes_an_inactive_repair_after_restart(hass):
    by_hand(hass)
    registry = ir.async_get(hass)
    key = (DOMAIN, ISSUE_SOURCE_KEY_REFUSED)
    # As the registry loads a Repair that is not persistent.
    registry.issues[key] = dataclasses.replace(registry.issues[key], active=False, data=None, translation_key=None)

    observe(hass, None)

    assert issue(hass) is None


async def test_clear_deletes_both_source_issues(hass):
    by_hand(hass)
    by_hand(hass, ISSUE_SOURCE_UPDATE_NEEDED)

    async_clear_source_issues(hass)

    assert issue(hass) is None
    assert issue(hass, ISSUE_SOURCE_UPDATE_NEEDED) is None


# --- the library entry ------------------------------------------------------


async def synced(hass, entry) -> None:
    """Wait for the runs that are under way."""
    await hass.async_block_till_done()
    await asyncio.gather(*list(entry.runtime_data.sync._tasks))
    await hass.async_block_till_done()


async def refusing_client(hass, aioclient_mock) -> MockConfigEntry:
    entry = runtime_tests._client_entry()
    aioclient_mock.get(entry.options[CONF_SOURCE_URL] + runtime_tests.SHARE, status=401)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await synced(hass, entry)
    return entry


async def test_reload_keeps_the_repair(http, hass, cache_root, aioclient_mock):
    entry = await refusing_client(hass, aioclient_mock)
    assert issue(hass) is None  # the first run
    await entry.runtime_data.sync.run()
    await hass.async_block_till_done()
    assert issue(hass).data == MARK

    assert await hass.config_entries.async_reload(entry.entry_id)
    await synced(hass, entry)

    assert issue(hass).active
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    assert issue(hass).active


async def test_an_unloaded_library_is_not_watched(http, hass, cache_root, aioclient_mock):
    entry = await refusing_client(hass, aioclient_mock)
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()

    for _ in range(2):
        async_dispatcher_send(hass, SIGNAL_SYNC_STATUS, status("key_refused"))
    await hass.async_block_till_done()

    assert issue(hass) is None


async def test_primary_setup_clears_source_issues(http, hass, tmp_path, cache_root, aioclient_mock):
    aioclient_mock.get(runtime_tests.LOOPBACK + runtime_tests.SHARE, status=401)
    by_hand(hass)
    by_hand(hass, ISSUE_SOURCE_UPDATE_NEEDED)
    entry, _secret, _internal = runtime_tests._primary(tmp_path)
    entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(entry.entry_id)
    await synced(hass, entry)
    assert issue(hass) is None
    assert issue(hass, ISSUE_SOURCE_UPDATE_NEEDED) is None

    # A primary whose own key is refused is not told to ask for another.
    await entry.runtime_data.sync.run()
    await hass.async_block_till_done()
    assert entry.runtime_data.sync.status.error_code == "key_refused"
    assert issue(hass) is None
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


@pytest.mark.parametrize(("kind", "kept"), [("library", False), (KIND_FRAME, True)])
async def test_only_removing_the_library_entry_clears_source_issues(hass, kind, kept):
    by_hand(hass)
    by_hand(hass, ISSUE_SOURCE_UPDATE_NEEDED)
    if kind == "library":
        entry = runtime_tests._client_entry()
    else:
        entry = MockConfigEntry(domain=DOMAIN, data={CONF_KIND: KIND_FRAME, "host": "h"})
    entry.add_to_hass(hass)

    await hass.config_entries.async_remove(entry.entry_id)
    await hass.async_block_till_done()

    assert (issue(hass) is not None) is kept
    assert (issue(hass, ISSUE_SOURCE_UPDATE_NEEDED) is not None) is kept


# --- the phone --------------------------------------------------------------


async def test_phone_message_text(hass, clock, start):
    sender_tests.library(hass, "client")
    phone = sender_tests.Phone(hass)
    sender = await start()
    observe(hass, "key_refused", "key_refused")

    await sender.async_scan()
    await sender_tests.scan_after(sender, clock, minutes=59)
    assert phone.calls == []

    await sender_tests.scan_after(sender, clock, minutes=1)

    assert [(c["title"], c["message"]) for c in phone.calls] == [(TITLE, MESSAGE)]
    assert phone.tags == ["frame_curator_key_refused"]
