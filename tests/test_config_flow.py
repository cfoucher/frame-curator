"""Tests for the config flow (user pairing, reconfigure guard)."""
import json
import os
import threading
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from homeassistant import config_entries
from homeassistant.data_entry_flow import FlowResultType

from custom_components.frame_curator.bridge import PairResult
from custom_components.frame_curator.const import DOMAIN, LEGACY_DOMAIN, RESULT_AUTH_MISSING, RESULT_SUCCESS
from custom_components.frame_curator.ip_control import (
    IPControlAuthError,
    IPControlProtocolError,
    IPControlTransportError,
    IPControlUnavailableError,
)
from tests.ha_helpers import MockConfigEntry

_CF = "custom_components.frame_curator.config_flow"


@pytest.mark.parametrize(
    "path",
    [
        Path("custom_components/frame_curator/strings.json"),
        Path(
            "custom_components/frame_curator/translations/en.json"
        ),
        Path("custom_components/frame_curator/translations/de.json"),
    ],
)
def test_flow_title_uses_only_the_device_placeholder(path):
    # HA uses flow_title only when the flow sets title_placeholders ("device" here).
    strings = json.loads(path.read_text(encoding="utf-8"))
    assert strings["config"]["flow_title"] == "Frame Curator: {device}"
    assert "{" not in strings["config"]["step"]["reconfigure"]["title"]


_ALL_STRINGS = [
    Path("custom_components/frame_curator/strings.json"),
    Path("custom_components/frame_curator/translations/en.json"),
    Path("custom_components/frame_curator/translations/de.json"),
]


@pytest.mark.parametrize("path", _ALL_STRINGS)
def test_first_run_forms_supply_help_for_each_primary_field_and_titles(path):
    steps = json.loads(path.read_text(encoding="utf-8"))["config"]["step"]
    primary = steps["library_primary"]
    assert primary["data"].keys() == primary["data_description"].keys()
    assert all(primary["data_description"].values())
    assert steps["frame"]["title"]
    assert steps["pairing"]["title"]


@pytest.mark.parametrize("path", _ALL_STRINGS)
def test_strings_use_the_product_name_and_a_source_error(path):
    strings = json.loads(path.read_text(encoding="utf-8"))
    assert strings["config"]["flow_title"].startswith("Frame Curator")
    assert "Frame Curator" in strings["config"]["step"]["discovery_confirm"]["description"]
    assert "Art" " Director" not in path.read_text(encoding="utf-8")
    # The library client step reports an unreachable primary, not a TV
    # ("primary" in English, "Primärsystem" in German).
    for section in ("config", "options"):
        text = strings[section]["error"]["cannot_reach_source"].lower()
        assert "prim" in text
        assert "tv" not in text
    assert "cannot_connect" not in strings["options"]["error"]


@pytest.mark.parametrize("path", _ALL_STRINGS)
def test_version_2_abort_strings_show_the_upgrade_path(path):
    aborts = json.loads(path.read_text(encoding="utf-8"))["config"]["abort"]
    assert "Frame Curator 4.9.0" in aborts["legacy_entries_present"]
    assert aborts["legacy_store_present"] == "{reason}"


def test_de_frame_options_do_not_mention_the_ai_key():
    strings = json.loads(_ALL_STRINGS[2].read_text(encoding="utf-8"))
    assert "KI-Schlüssel" not in strings["options"]["step"]["init"]["description"]


def _add_library(hass) -> None:
    MockConfigEntry(
        domain=DOMAIN,
        version=4,
        unique_id="library",
        data={"kind": "library", "role": "primary"},
    ).add_to_hass(hass)


async def _start_frame_flow(hass):
    """Open the add flow and take the frame branch of the menu."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] == FlowResultType.MENU
    return await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "frame"}
    )


@pytest.mark.parametrize("source", [config_entries.SOURCE_USER, config_entries.SOURCE_IGNORE])
async def test_a6_flow_aborts_while_old_entries_exist(hass, source):
    MockConfigEntry(domain=LEGACY_DOMAIN, data={}, source=source).add_to_hass(hass)
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})

    assert result["type"] == FlowResultType.ABORT
    assert result["reason"] == "legacy_entries_present"


@pytest.mark.parametrize("reauth", [False, True])
async def test_pairing_creates_the_token_directory_off_the_event_loop(hass, tmp_path, reauth):
    hass.config.config_dir = str(tmp_path)
    _add_library(hass)
    host = "frame.local"
    if reauth:
        entry = MockConfigEntry(domain=DOMAIN, data={"host": host, "port": 8002})
        entry.add_to_hass(hass)
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_REAUTH, "entry_id": entry.entry_id},
            data=dict(entry.data),
        )
    else:
        with patch(f"{_CF}.async_probe_device_info", return_value=(8002, {"device": {}})):
            result = await _start_frame_flow(hass)
            result = await hass.config_entries.flow.async_configure(result["flow_id"], {"host": host})

    loop_thread = threading.get_ident()
    mkdir_threads = []
    real_makedirs = os.makedirs

    def makedirs(path, *args, **kwargs):
        if Path(path) == tmp_path / "pairing_tokens":
            mkdir_threads.append(threading.get_ident())
        return real_makedirs(path, *args, **kwargs)

    with (
        patch(f"{_CF}.os.makedirs", side_effect=makedirs),
        patch(f"{_CF}.async_try_connect", return_value=PairResult(RESULT_AUTH_MISSING)),
    ):
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {})

    assert result["errors"] == {"base": RESULT_AUTH_MISSING}
    assert (tmp_path / "pairing_tokens").is_dir()
    assert len(mkdir_threads) == 1
    assert mkdir_threads[0] != loop_thread


async def test_user_flow_success(hass, tmp_path):
    hass.config.config_dir = str(tmp_path)
    _add_library(hass)
    with patch(
        f"{_CF}.async_probe_device_info",
        AsyncMock(return_value=(8002, {"device": {"duid": "DUID1", "name": "Frame", "modelName": "QN65LS03D"}})),
    ), patch(
        f"{_CF}.async_try_connect",
        AsyncMock(return_value=PairResult(RESULT_SUCCESS, token="TOK")),
    ), patch(
        "custom_components.frame_curator.async_setup_entry",
        return_value=True,
    ), patch(
        f"{_CF}.async_pair_ip_control",
        AsyncMock(),
    ) as ip_control_pair:
        result = await _start_frame_flow(hass)
        assert result["type"] == FlowResultType.FORM
        assert result["step_id"] == "frame"

        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"host": "1.2.3.4", "name": "Frame"}
        )
        # Pairing step shows a form (user accepts on the TV), then submits.
        assert result["type"] == FlowResultType.FORM

        result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
        assert result["type"] == FlowResultType.CREATE_ENTRY
        assert result["data"]["host"] == "1.2.3.4"
        assert result["data"]["token"] == "TOK"
        assert result["data"]["kind"] == "frame"
        assert result["result"].version == 4
        ip_control_pair.assert_not_awaited()


async def test_encrypted_pairing_preserves_entry_data(hass):
    _add_library(hass)
    with (
        patch(
            f"{_CF}.async_probe_device_info",
            return_value=(8002, {"device": {"duid": "DUID1", "modelName": "J6500"}}),
        ),
        patch(f"{_CF}.async_encrypted_start_pairing", return_value=object()),
        patch(
            f"{_CF}.async_encrypted_try_pin",
            return_value=PairResult(RESULT_SUCCESS, token="TOK", session_id="SESSION"),
        ),
        patch("custom_components.frame_curator.async_setup_entry", return_value=True),
    ):
        result = await _start_frame_flow(hass)
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"host": "1.2.3.4", "name": "Frame"}
        )
        assert result["step_id"] == "encrypted_pairing"
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {"pin": "1234"})

    assert result["type"] == FlowResultType.CREATE_ENTRY
    assert result["title"] == "Frame"
    assert result["data"] == {
        "kind": "frame",
        "host": "1.2.3.4",
        "port": 8000,
        "name": "Frame",
        "duid": "DUID1",
        "token": "TOK",
        "session_id": "SESSION",
    }


async def test_user_flow_cannot_connect(hass):
    _add_library(hass)
    with patch(f"{_CF}.async_probe_device_info", AsyncMock(return_value=(None, None))):
        result = await _start_frame_flow(hass)
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"host": "1.2.3.4", "name": "Frame"}
        )
        assert result["type"] == FlowResultType.FORM
        assert result["errors"]["base"] == "cannot_connect"


async def test_dhcp_enriches_mac_for_existing_entry(hass):
    entry = MockConfigEntry(domain=DOMAIN, unique_id="DUID1", data={"host": "1.2.3.4"}, options={})
    entry.add_to_hass(hass)

    info = SimpleNamespace(ip="1.2.3.4", hostname="samsung", macaddress="aabbccddeeff")
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": "dhcp"}, data=info
    )
    assert result["type"] == FlowResultType.ABORT
    assert entry.options.get("mac_address") == "aa:bb:cc:dd:ee:ff"


async def test_reconfigure_rejects_different_device(hass):
    entry = MockConfigEntry(domain=DOMAIN, unique_id="DUID1", data={"host": "1.2.3.4"})
    entry.add_to_hass(hass)
    with patch(
        f"{_CF}.async_probe_device_info",
        AsyncMock(return_value=(8002, {"device": {"duid": "OTHER"}})),
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={
                "source": config_entries.SOURCE_RECONFIGURE,
                "entry_id": entry.entry_id,
            },
        )
        assert result["type"] == FlowResultType.MENU
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"next_step_id": "reconfigure_connection"}
        )
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"host": "9.9.9.9", "name": "Frame"}
        )
        assert result["type"] == FlowResultType.ABORT
        assert result["reason"] == "wrong_device"


async def test_reconfigure_updates_host_when_probe_has_no_device_id(hass):
    entry = MockConfigEntry(domain=DOMAIN, unique_id="old.example", data={"host": "old.example"})
    entry.add_to_hass(hass)
    with (
        patch(f"{_CF}.async_probe_device_info", AsyncMock(return_value=(8002, {"device": {}}))),
        patch.object(hass.config_entries, "async_schedule_reload"),
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_RECONFIGURE, "entry_id": entry.entry_id},
        )
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"next_step_id": "reconfigure_connection"},
        )
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"host": "new.example"},
        )
    assert result["reason"] == "reconfigure_successful"
    assert entry.data["host"] == "new.example"
    assert entry.unique_id == "old.example"


async def test_ip_control_pairing_preserves_entry_data_and_replaces_stale_token(hass):
    entry = MockConfigEntry(
        domain=DOMAIN,
        version=4,
        unique_id="DUID1",
        data={
            "host": "1.2.3.4",
            "name": "Frame",
            "port": 8002,
            "token": "WEBSOCKET_TOKEN",
            "ip_control_token": "STALE_IP_TOKEN",
            "custom": "keep-me",
        },
    )
    entry.add_to_hass(hass)
    other_entry = MockConfigEntry(
        domain=DOMAIN,
        version=4,
        unique_id="DUID2",
        data={
            "host": "5.6.7.8",
            "ip_control_token": "OTHER_IP_TOKEN",
            "ip_control_port": 1515,
        },
    )
    other_entry.add_to_hass(hass)

    with patch(
        f"{_CF}.async_pair_ip_control",
        AsyncMock(return_value=("FRESH_IP_TOKEN", 1516)),
        create=True,
    ) as pair:
        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={
                "source": config_entries.SOURCE_RECONFIGURE,
                "entry_id": entry.entry_id,
            },
        )
        assert result["type"] == FlowResultType.MENU
        assert result["menu_options"] == ["reconfigure_connection", "ip_control"]
        assert result["description_placeholders"] == {"device": "Frame"}

        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"next_step_id": "ip_control"}
        )
        assert result["type"] == FlowResultType.FORM
        assert pair.await_count == 0

        result = await hass.config_entries.flow.async_configure(result["flow_id"], {})

    assert result["type"] == FlowResultType.ABORT
    assert result["reason"] == "ip_control_pairing_successful"
    pair.assert_awaited_once_with(hass, "1.2.3.4")
    assert entry.data == {
        "host": "1.2.3.4",
        "name": "Frame",
        "port": 8002,
        "token": "WEBSOCKET_TOKEN",
        "ip_control_token": "FRESH_IP_TOKEN",
        "ip_control_port": 1516,
        "custom": "keep-me",
    }
    assert other_entry.data == {
        "host": "5.6.7.8",
        "ip_control_token": "OTHER_IP_TOKEN",
        "ip_control_port": 1515,
    }


@pytest.mark.parametrize(
    ("error", "expected_error"),
    [
        (IPControlTransportError("SECRET transport detail"), "ip_control_cannot_connect"),
        (IPControlAuthError("SECRET rejected token"), "ip_control_rejected"),
        (IPControlUnavailableError("SECRET TV state"), "ip_control_unavailable"),
        (IPControlProtocolError("SECRET response"), "ip_control_pairing_failed"),
    ],
)
async def test_ip_control_pairing_errors_are_classified_and_redacted(
    hass, caplog, error, expected_error
):
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="DUID1",
        data={"host": "1.2.3.4", "token": "WEBSOCKET_TOKEN"},
    )
    entry.add_to_hass(hass)

    with patch(
        f"{_CF}.async_pair_ip_control", AsyncMock(side_effect=error)
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={
                "source": config_entries.SOURCE_RECONFIGURE,
                "entry_id": entry.entry_id,
            },
        )
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"next_step_id": "ip_control"}
        )
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {})

    assert result["type"] == FlowResultType.FORM
    assert result["errors"]["base"] == expected_error
    assert "SECRET" not in repr(result)
    assert "SECRET" not in caplog.text
    assert "ip_control_token" not in entry.data
    assert entry.data["token"] == "WEBSOCKET_TOKEN"


async def test_ip_control_connection_refusal_falls_back_then_shows_specific_error(
    hass,
):
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="DUID1",
        data={"host": "1.2.3.4", "token": "WEBSOCKET_TOKEN"},
    )
    entry.add_to_hass(hass)

    with patch(
        "custom_components.frame_curator.ip_control.http.client.HTTPSConnection",
        side_effect=ConnectionRefusedError,
    ) as connection:
        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={
                "source": config_entries.SOURCE_RECONFIGURE,
                "entry_id": entry.entry_id,
            },
        )
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"next_step_id": "ip_control"}
        )
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {})

    assert result["type"] == FlowResultType.FORM
    assert result["errors"]["base"] == "ip_control_cannot_connect"
    assert [item.args[1] for item in connection.call_args_list] == [1516, 1515]
    assert "ip_control_token" not in entry.data


async def test_stale_ip_control_token_opens_linked_repair_flow_without_auto_pairing(
    hass,
):
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="DUID1",
        data={
            "host": "1.2.3.4",
            "token": "WEBSOCKET_TOKEN",
            "ip_control_token": "STALE_IP_TOKEN",
            "ip_control_port": 1516,
        },
    )
    entry.add_to_hass(hass)

    with patch(
        f"{_CF}.async_pair_ip_control",
        AsyncMock(return_value=("FRESH_IP_TOKEN", 1516)),
    ) as pair:
        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={
                "source": config_entries.SOURCE_REAUTH,
                "entry_id": entry.entry_id,
            },
            data={**entry.data, "reauth_connection": "ip_control"},
        )

        assert result["type"] == FlowResultType.FORM
        assert result["step_id"] == "ip_control"
        pair.assert_not_awaited()

        result = await hass.config_entries.flow.async_configure(result["flow_id"], {})

    assert result["type"] == FlowResultType.ABORT
    assert entry.data["ip_control_token"] == "FRESH_IP_TOKEN"
    assert entry.data["token"] == "WEBSOCKET_TOKEN"
