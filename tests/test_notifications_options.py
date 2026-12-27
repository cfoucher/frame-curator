"""The library options page "Notifications" and its test message."""
import json
import sqlite3
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from homeassistant.config_entries import ConfigEntryState
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers.selector import TimeSelector

from custom_components.frame_curator import config_flow, database
from custom_components.frame_curator.alert_sender import ALERT_SENDER_KEY, TEST_TITLE, AlertSender
from custom_components.frame_curator.const import (
    CONF_NOTIFY_ACTIONS,
    CONF_NOTIFY_PHOTO_TAGS,
    CONF_NOTIFY_PHOTOS,
    CONF_NOTIFY_QUIET_END,
    CONF_NOTIFY_QUIET_HOURS,
    CONF_NOTIFY_QUIET_START,
    CONF_NOTIFY_TV_FAULTS,
    DOMAIN,
)
from custom_components.frame_curator.primary_writer import ENROLLMENT_OPTION
from custom_components.frame_curator.roles import LIBRARY_RUNTIME_KEY
from tests.test_alert_sender import GONE, PHONE, SECOND, Phone, entry

COMPONENT = Path(__file__).parents[1] / "custom_components" / "frame_curator"
QUIET = (CONF_NOTIFY_QUIET_HOURS, CONF_NOTIFY_QUIET_START, CONF_NOTIFY_QUIET_END)


def library(hass, role="primary", **options):
    # Not loaded: the options flow does not need it, and there is nothing to unload.
    return entry(
        hass,
        state=ConfigEntryState.NOT_LOADED,
        data={"kind": "library", "role": role},
        options={"cache_cap_gb": 3, **options},
    )


@pytest.fixture
def sender(hass):
    """The sender as ``async_setup`` stores it; not started, so it only sends tests."""
    made = hass.data.setdefault(DOMAIN, {})[ALERT_SENDER_KEY] = AlertSender(hass)
    return made


async def open_page(hass, mock):
    result = await hass.config_entries.options.async_init(mock.entry_id)
    return await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": "notifications"}
    )


async def submit(hass, result, actions, send_test=False, photos=None, tv_faults=None, tags=None):
    user_input = {CONF_NOTIFY_ACTIONS: actions, "send_test": send_test}
    if photos is not None:
        user_input[CONF_NOTIFY_PHOTOS] = photos
    if tv_faults is not None:
        user_input[CONF_NOTIFY_TV_FAULTS] = tv_faults
    if tags is not None:
        user_input[CONF_NOTIFY_PHOTO_TAGS] = tags
    return await hass.config_entries.options.async_configure(result["flow_id"], user_input)


def field(result, name):
    """The marker and selector of one form field."""
    return next((key, value) for key, value in result["data_schema"].schema.items() if str(key) == name)


def shown(result) -> tuple[list[str], bool]:
    """What the form is filled with."""
    return field(result, CONF_NOTIFY_ACTIONS)[0].default(), field(result, "send_test")[0].default()


@pytest.mark.parametrize(
    ("role", "options"),
    [
        ("primary", {}),
        ("client", {}),
        ("primary", {"enrollment": {}, "frame_runtime": False}),
        ("primary", {"enrollment": {}, "frame_runtime": True}),
    ],
)
async def test_menu_has_notifications_for_primary_client_and_enrolled_primary(hass, role, options):
    from custom_components.frame_curator.enrolled_frames import FRAME_RUNTIME_OPTION
    from custom_components.frame_curator.primary_writer import ENROLLMENT_OPTION

    names = {"enrollment": ENROLLMENT_OPTION, "frame_runtime": FRAME_RUNTIME_OPTION}
    mock = library(hass, role, **{names[key]: value for key, value in options.items()})

    result = await hass.config_entries.options.async_init(mock.entry_id)

    assert result["menu_options"][-1] == "notifications"


async def test_form_lists_notify_actions_and_saved_missing_one(hass):
    Phone(hass)
    Phone(hass, "second_example")
    Phone(hass, "persistent_notification")
    Phone(hass, "send_message")
    mock = library(hass, notify_actions=[PHONE, GONE])

    result = await open_page(hass, mock)

    assert result["type"] == FlowResultType.FORM
    assert result["step_id"] == "notifications"
    selector = field(result, CONF_NOTIFY_ACTIONS)[1]
    assert selector.config["options"] == [PHONE, SECOND, GONE]
    assert selector.config["multiple"] is True
    assert selector.config["mode"] == "list"
    assert shown(result) == ([PHONE, GONE], False)


@pytest.mark.parametrize("stored", ["notify.gone_example", [7, None, GONE], 7, {"a": 1}, None])
async def test_form_survives_a_saved_value_that_is_not_a_list_of_actions(hass, stored):
    Phone(hass)
    mock = library(hass, notify_actions=stored)

    result = await open_page(hass, mock)

    assert result["type"] == FlowResultType.FORM
    chosen = shown(result)[0]
    assert all(isinstance(value, str) for value in chosen)
    assert set(chosen) <= set(field(result, CONF_NOTIFY_ACTIONS)[1].config["options"])
    # What is offered can be submitted again.
    result = await submit(hass, result, chosen)
    assert result["type"] == FlowResultType.CREATE_ENTRY


async def test_save_keeps_other_options(hass):
    Phone(hass)
    mock = library(hass)
    old_options = dict(mock.options)

    result = await submit(hass, await open_page(hass, mock), [PHONE])

    assert result["type"] == FlowResultType.CREATE_ENTRY
    assert result["data"] == {
        **old_options, "notify_actions": [PHONE], "notify_tv_faults": False, "notify_photos": False,
        "notify_photo_tags": [],
        "notify_quiet_hours": True, "notify_quiet_start": "22:00:00", "notify_quiet_end": "08:00:00",
    }


async def test_save_empty_list_stops_messages(hass):
    phone = Phone(hass)
    mock = library(hass, notify_actions=[PHONE])

    result = await submit(hass, await open_page(hass, mock), [])

    assert result["data"]["notify_actions"] == []
    assert phone.calls == []


async def test_send_test_calls_the_phone_and_saves(hass, sender):
    phone = Phone(hass)
    mock = library(hass)

    result = await submit(hass, await open_page(hass, mock), [PHONE], send_test=True)

    assert result["type"] == FlowResultType.CREATE_ENTRY
    assert [call["title"] for call in phone.calls] == [TEST_TITLE]
    assert result["data"][CONF_NOTIFY_ACTIONS] == [PHONE]
    assert "send_test" not in result["data"]


@pytest.mark.parametrize("send_test", [False, True])
async def test_tv_fault_switch_is_off_by_default_and_saved_both_ways(hass, sender, send_test):
    Phone(hass)
    mock = library(hass)
    result = await open_page(hass, mock)
    assert field(result, CONF_NOTIFY_TV_FAULTS)[0].default() is False

    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {CONF_NOTIFY_ACTIONS: [PHONE], CONF_NOTIFY_TV_FAULTS: True, "send_test": send_test}
    )

    assert result["type"] == FlowResultType.CREATE_ENTRY
    assert mock.options[CONF_NOTIFY_TV_FAULTS] is True
    assert field(await open_page(hass, mock), CONF_NOTIFY_TV_FAULTS)[0].default() is True


async def test_send_test_without_phone_is_refused(hass, sender):
    phone = Phone(hass)
    mock = library(hass, notify_actions=[PHONE])

    result = await submit(hass, await open_page(hass, mock), [], send_test=True)

    assert result["type"] == FlowResultType.FORM
    assert result["errors"] == {"base": "test_needs_phone"}
    assert shown(result) == ([], True)
    assert phone.calls == []
    assert mock.options[CONF_NOTIFY_ACTIONS] == [PHONE]


async def test_failed_test_saves_nothing(hass, sender):
    good = Phone(hass)
    Phone(hass, "second_example").failures = 1
    mock = library(hass, notify_actions=[GONE])
    old_options = dict(mock.options)

    result = await submit(hass, await open_page(hass, mock), [PHONE, SECOND, GONE], send_test=True)

    assert result["type"] == FlowResultType.FORM
    assert result["errors"] == {"base": "test_failed"}
    assert result["description_placeholders"] == {"failed": f"{SECOND}, {GONE}"}
    assert shown(result) == ([PHONE, SECOND, GONE], True)
    assert len(good.calls) == 1
    assert dict(mock.options) == old_options


async def test_send_test_without_a_sender_fails_every_phone_but_saving_works(hass):
    phone = Phone(hass)
    mock = library(hass)

    result = await submit(hass, await open_page(hass, mock), [PHONE], send_test=True)

    assert result["errors"] == {"base": "test_failed"}
    assert result["description_placeholders"] == {"failed": PHONE}
    assert shown(result) == ([PHONE], True)
    assert phone.calls == []

    result = await submit(hass, result, [PHONE])
    assert result["type"] == FlowResultType.CREATE_ENTRY
    assert mock.options[CONF_NOTIFY_ACTIONS] == [PHONE]


async def test_photos_switch_defaults_off_and_is_saved(hass):
    Phone(hass)
    mock = library(hass)
    result = await open_page(hass, mock)
    assert field(result, CONF_NOTIFY_PHOTOS)[0].default() is False

    result = await submit(hass, result, [PHONE], photos=True)

    assert result["data"][CONF_NOTIFY_PHOTOS] is True
    hass.config_entries.async_update_entry(mock, options=result["data"])
    assert field(await open_page(hass, mock), CONF_NOTIFY_PHOTOS)[0].default() is True
    hass.config_entries.async_update_entry(mock, options={**mock.options, CONF_NOTIFY_PHOTOS: "on"})
    assert field(await open_page(hass, mock), CONF_NOTIFY_PHOTOS)[0].default() is False


async def test_send_test_keeps_the_photos_switch(hass, sender):
    phone = Phone(hass)
    mock = library(hass)

    result = await submit(hass, await open_page(hass, mock), [PHONE], send_test=True, photos=True)

    assert result["type"] == FlowResultType.CREATE_ENTRY
    assert [call["title"] for call in phone.calls] == [TEST_TITLE]
    assert result["data"][CONF_NOTIFY_PHOTOS] is True
    assert "send_test" not in result["data"]


async def test_failed_test_keeps_the_ticked_photos_switch(hass, sender):
    mock = library(hass, notify_actions=[GONE])
    old_options = dict(mock.options)

    result = await submit(hass, await open_page(hass, mock), [GONE], send_test=True, photos=True)

    assert result["errors"] == {"base": "test_failed"}
    assert field(result, CONF_NOTIFY_PHOTOS)[0].default() is True
    assert dict(mock.options) == old_options


@pytest.mark.parametrize("send_test", [False, True])
async def test_both_switches_are_saved_together(hass, sender, send_test):
    Phone(hass)
    mock = library(hass)
    old_options = dict(mock.options)

    result = await submit(hass, await open_page(hass, mock), [PHONE], send_test, photos=True, tv_faults=True)

    assert result["type"] == FlowResultType.CREATE_ENTRY
    assert result["data"] == {
        **old_options, "notify_actions": [PHONE], "notify_tv_faults": True, "notify_photos": True,
        "notify_photo_tags": [],
        "notify_quiet_hours": True, "notify_quiet_start": "22:00:00", "notify_quiet_end": "08:00:00",
    }


async def test_failed_test_keeps_both_ticked_switches(hass, sender):
    mock = library(hass, notify_actions=[GONE])
    old_options = dict(mock.options)

    result = await submit(hass, await open_page(hass, mock), [GONE], send_test=True, photos=True, tv_faults=True)

    assert result["errors"] == {"base": "test_failed"}
    assert field(result, CONF_NOTIFY_TV_FAULTS)[0].default() is True
    assert field(result, CONF_NOTIFY_PHOTOS)[0].default() is True
    assert dict(mock.options) == old_options


def quiet_shown(result) -> list:
    return [field(result, name)[0].default() for name in QUIET]


async def submit_quiet(hass, mock, actions, send_test, begin="23:30:00"):
    result = await open_page(hass, mock)
    return await hass.config_entries.options.async_configure(result["flow_id"], {
        CONF_NOTIFY_ACTIONS: actions, "send_test": send_test, CONF_NOTIFY_QUIET_HOURS: False,
        CONF_NOTIFY_QUIET_START: begin, CONF_NOTIFY_QUIET_END: "06:15:00"})


async def test_quiet_hours_default_to_on_from_22_to_8(hass):
    Phone(hass)
    result = await open_page(hass, library(hass))
    assert quiet_shown(result) == [True, "22:00:00", "08:00:00"]
    assert all(isinstance(field(result, name)[1], TimeSelector) for name in QUIET[1:])


@pytest.mark.parametrize("role", ["primary", "client"])
@pytest.mark.parametrize("send_test", [False, True])
async def test_quiet_hours_are_saved_and_shown_again(hass, sender, role, send_test):
    Phone(hass)
    mock = library(hass, role)
    result = await submit_quiet(hass, mock, [PHONE], send_test, begin="23:30")
    assert result["type"] == FlowResultType.CREATE_ENTRY
    assert [mock.options[name] for name in QUIET] == [False, "23:30:00", "06:15:00"]
    assert quiet_shown(await open_page(hass, mock)) == [False, "23:30:00", "06:15:00"]


async def test_failed_test_keeps_the_quiet_hours_and_saves_nothing(hass, sender):
    mock = library(hass, notify_actions=[GONE])
    old_options = dict(mock.options)
    result = await submit_quiet(hass, mock, [GONE], True)
    assert result["errors"] == {"base": "test_failed"}
    assert quiet_shown(result) == [False, "23:30:00", "06:15:00"]
    assert dict(mock.options) == old_options


async def test_bad_saved_quiet_hours_show_the_defaults(hass):
    Phone(hass)
    mock = library(hass, notify_quiet_hours="yes", notify_quiet_start="25:00", notify_quiet_end=7)
    assert quiet_shown(await open_page(hass, mock)) == [True, "22:00:00", "08:00:00"]


@pytest.mark.parametrize(
    ("path", "language"),
    [("strings.json", "en"), ("translations/en.json", "en"), ("translations/de.json", "de")],
)
def test_page_texts(path, language):
    options = json.loads((COMPONENT / path).read_text(encoding="utf-8"))["options"]
    step = options["step"]["notifications"]
    title = {"en": "Notifications", "de": "Benachrichtigungen"}[language]

    assert options["step"]["library"]["menu_options"]["notifications"] == title
    assert step["title"] == title
    assert step["description"].strip()
    assert set(step["data"]) == {CONF_NOTIFY_ACTIONS, CONF_NOTIFY_TV_FAULTS, CONF_NOTIFY_PHOTOS, CONF_NOTIFY_PHOTO_TAGS,
                                 *QUIET, "send_test"}
    assert set(step["data_description"]) == {CONF_NOTIFY_TV_FAULTS, CONF_NOTIFY_PHOTOS, CONF_NOTIFY_PHOTO_TAGS,
                                             *QUIET, "send_test"}
    assert "City Museum" in step["data_description"][CONF_NOTIFY_PHOTO_TAGS]
    assert "Holiday" in step["data_description"][CONF_NOTIFY_PHOTO_TAGS]
    assert "22:00" in step["description"] and "08:00" in step["description"]
    assert "08:00" not in step["data_description"][CONF_NOTIFY_PHOTOS]
    assert "22:00" in step["data_description"][CONF_NOTIFY_QUIET_START]
    assert "08:00" in step["data_description"][CONF_NOTIFY_QUIET_END]
    data = json.loads((COMPONENT / path).read_text(encoding="utf-8"))
    message = {"en": "New photos: {count} in {library}", "de": "Neue Fotos: {count} in {library}"}[language]
    assert data["exceptions"]["photos_added_message"] == {"message": message}
    text = {
        "en": ("New photos: {count} — {tags}", "{count} other", "{count} other"),
        "de": ("Neue Fotos: {count} — {tags}", "{count} weitere", "{count} weiteres"),
    }[language]
    for suffix, expected in zip(("tags_message", "other", "other_one"), text, strict=True):
        assert data["exceptions"][f"photos_added_{suffix}"] == {"message": expected}
    assert options["error"]["test_needs_phone"]
    assert "{failed}" in options["error"]["test_failed"]


def test_english_page_texts_are_the_same_in_both_files():
    steps = [
        json.loads((COMPONENT / path).read_text(encoding="utf-8"))["options"]["step"]["notifications"]
        for path in ("strings.json", "translations/en.json")
    ]
    assert steps[0] == steps[1]


def offered_tags(monkeypatch, tags):
    monkeypatch.setattr(config_flow, "async_library_tags", AsyncMock(return_value=tags), raising=False)


@pytest.mark.parametrize("role", ["primary", "client"])
async def test_tags_field_lists_the_tags_of_this_home(hass, monkeypatch, role):
    tags = ["blue", "city-museum", "holiday"]
    offered_tags(monkeypatch, tags)
    marker, selector = field(await open_page(hass, library(hass, role)), CONF_NOTIFY_PHOTO_TAGS)
    assert marker.default() == []
    assert selector.config["options"] == tags
    assert selector.config["multiple"] is True
    assert selector.config["mode"] == "dropdown"


async def test_a_saved_tag_that_left_the_library_stays_listed(hass, monkeypatch):
    offered_tags(monkeypatch, ["holiday"])
    mock = library(hass, notify_photo_tags=["gone"])
    result = await open_page(hass, mock)
    marker, selector = field(result, CONF_NOTIFY_PHOTO_TAGS)
    assert marker.default() == ["gone"]
    assert selector.config["options"] == ["gone", "holiday"]
    assert (await submit(hass, result, [], tags=[]))["data"][CONF_NOTIFY_PHOTO_TAGS] == []


@pytest.mark.parametrize("send_test", [False, True])
async def test_chosen_tags_are_saved_on_both_save_paths(hass, sender, monkeypatch, send_test):
    Phone(hass)
    offered_tags(monkeypatch, ["city-museum", "holiday"])
    result = await submit(hass, await open_page(hass, library(hass)), [PHONE], send_test=send_test,
                          tags=["holiday", "city-museum"])
    assert result["data"][CONF_NOTIFY_PHOTO_TAGS] == ["holiday", "city-museum"]


async def test_empty_choice_is_saved_as_an_empty_list(hass, monkeypatch):
    offered_tags(monkeypatch, ["holiday"])
    result = await open_page(hass, library(hass, notify_photo_tags=["holiday"]))
    assert (await submit(hass, result, [], tags=[]))["data"][CONF_NOTIFY_PHOTO_TAGS] == []


async def test_unreadable_library_keeps_the_saved_tags(hass, monkeypatch):
    offered_tags(monkeypatch, None)
    result = await open_page(hass, library(hass, notify_photo_tags=["holiday"]))
    marker, selector = field(result, CONF_NOTIFY_PHOTO_TAGS)
    assert marker.default() == selector.config["options"] == ["holiday"]
    assert (await submit(hass, result, []))["data"][CONF_NOTIFY_PHOTO_TAGS] == ["holiday"]


async def test_writer_only_primary_keeps_the_saved_tags(hass, monkeypatch):
    mock = library(hass, notify_photo_tags=["holiday"], **{ENROLLMENT_OPTION: {}})
    hass.data.setdefault(DOMAIN, {})[LIBRARY_RUNTIME_KEY] = SimpleNamespace(frame_storage=None, retiring=False)
    menu = await hass.config_entries.options.async_init(mock.entry_id)
    opened = MagicMock(wraps=database.sqlite_connection)
    connects = MagicMock(wraps=sqlite3.connect)
    jobs = MagicMock(wraps=hass.async_add_executor_job)
    monkeypatch.setattr(database, "sqlite_connection", opened)
    monkeypatch.setattr(sqlite3, "connect", connects)
    monkeypatch.setattr(hass, "async_add_executor_job", jobs)
    result = await hass.config_entries.options.async_configure(menu["flow_id"], {"next_step_id": "notifications"})
    marker, selector = field(result, CONF_NOTIFY_PHOTO_TAGS)
    assert marker.default() == selector.config["options"] == ["holiday"]
    assert (await submit(hass, result, []))["data"][CONF_NOTIFY_PHOTO_TAGS] == ["holiday"]
    opened.assert_not_called()
    connects.assert_not_called()
    jobs.assert_not_called()


async def test_a_failed_test_message_keeps_the_chosen_tags(hass, sender, monkeypatch):
    offered_tags(monkeypatch, ["holiday"])
    mock = library(hass, notify_actions=[GONE])
    before = dict(mock.options)
    result = await submit(hass, await open_page(hass, mock), [GONE], send_test=True, tags=["holiday"])
    assert result["errors"] == {"base": "test_failed"}
    assert field(result, CONF_NOTIFY_PHOTO_TAGS)[0].default() == ["holiday"]
    assert dict(mock.options) == before


async def test_other_pages_keep_the_option(hass):
    mock = library(hass, "client", notify_photo_tags=["holiday"])
    result = await hass.config_entries.options.async_init(mock.entry_id)
    result = await hass.config_entries.options.async_configure(result["flow_id"], {"next_step_id": "cache"})
    result = await hass.config_entries.options.async_configure(result["flow_id"], {"cache_cap_gb": 3, "sync_interval_min": 15})
    assert result["data"][CONF_NOTIFY_PHOTO_TAGS] == ["holiday"]
