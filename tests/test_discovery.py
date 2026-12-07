"""TV discovery: the scanner and the Add a frame dropdown."""

from __future__ import annotations

import json
import logging
import sys
import types
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
from homeassistant import config_entries
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers.selector import SelectSelector
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.frame_curator import discovery
from custom_components.frame_curator.bridge import PairResult
from custom_components.frame_curator.const import DOMAIN, RESULT_SUCCESS
from custom_components.frame_curator.discovery import FoundTV, async_scan_tvs, unconfigured

_CF = "custom_components.frame_curator.config_flow"
_DISC = "custom_components.frame_curator.discovery"


def _info(duid: str, name: str, model: str | None = "QN65LS03D") -> dict:
    device = {"duid": duid, "name": name}
    if model is not None:
        device["modelName"] = model
    return {"device": device}


def _probe_for(answers: dict[str, tuple]):
    async def _probe(host):
        return answers.get(host, (None, None))

    return AsyncMock(side_effect=_probe)


# --- the scanner -------------------------------------------------------------


async def test_scan_keeps_tvs_the_probe_reaches(hass):
    probe = _probe_for({"10.0.0.2": (8002, _info("uuid:B", "Bedroom"))})
    with patch(f"{_DISC}._async_browse_hosts", AsyncMock(return_value=["10.0.0.2", "10.0.0.3"])), patch(
        f"{_DISC}.async_probe_device_info", probe
    ):
        found = await async_scan_tvs(hass)
    assert found == [FoundTV(host="10.0.0.2", name="Bedroom", model="QN65LS03D", duid="uuid:B")]
    assert probe.await_count == 2


async def test_scan_sorts_by_name_and_falls_back_to_udn(hass):
    answers = {
        "10.0.0.5": (8002, {"device": {"udn": "uuid:Z", "name": "Zimmer"}}),
        "10.0.0.4": (8001, _info("uuid:A", "Attic", model=None)),
    }
    with patch(f"{_DISC}._async_browse_hosts", AsyncMock(return_value=list(answers))), patch(
        f"{_DISC}.async_probe_device_info", _probe_for(answers)
    ):
        found = await async_scan_tvs(hass)
    assert [tv.name for tv in found] == ["Attic", "Zimmer"]
    assert found[0].model is None
    assert found[1].duid == "uuid:Z"


async def test_scan_returns_empty_when_zeroconf_fails(hass):
    with patch(f"{_DISC}._async_browse_hosts", AsyncMock(side_effect=RuntimeError("no zeroconf"))):
        assert await async_scan_tvs(hass) == []


async def test_scan_returns_empty_when_a_probe_raises(hass):
    with patch(f"{_DISC}._async_browse_hosts", AsyncMock(return_value=["10.0.0.2"])), patch(
        f"{_DISC}.async_probe_device_info", AsyncMock(side_effect=OSError("boom"))
    ):
        assert await async_scan_tvs(hass) == []


async def test_scan_is_bounded_by_the_timeout(hass):
    import asyncio

    async def _slow_probe(host):
        await asyncio.sleep(10)
        return 8002, _info("uuid:S", "Slow")

    loop = asyncio.get_running_loop()
    start = loop.time()
    with patch(f"{_DISC}._async_browse_hosts", AsyncMock(return_value=["10.0.0.9"])), patch(
        f"{_DISC}.async_probe_device_info", AsyncMock(side_effect=_slow_probe)
    ):
        assert await async_scan_tvs(hass, timeout=0.2) == []
    assert loop.time() - start < 2


class _FakeInfo:
    """Stands in for zeroconf.asyncio.AsyncServiceInfo."""

    addresses = {"Living._samsungmsf._tcp.local.": ["10.0.0.7"], "Ghost._samsungmsf._tcp.local.": []}

    def __init__(self, service_type, name):
        self.name = name

    async def async_request(self, zc, timeout_ms):
        return True

    def parsed_addresses(self, *args):
        return self.addresses[self.name]


class _FakeBrowser:
    """Stands in for zeroconf.asyncio.AsyncServiceBrowser: announces two services."""

    cancelled = False

    def __init__(self, zc, service_type, handlers):
        assert service_type == discovery.SERVICE_TYPE
        for name in ("Living._samsungmsf._tcp.local.", "Ghost._samsungmsf._tcp.local."):
            for handler in handlers:
                handler(zeroconf=zc, service_type=service_type, name=name, state_change="added")

    async def async_cancel(self):
        type(self).cancelled = True


async def test_browse_resolves_services_with_the_shared_instance(hass, monkeypatch):
    zc_mod = types.ModuleType("zeroconf")
    zc_mod.IPVersion = types.SimpleNamespace(V4Only="v4")
    zc_mod.ServiceStateChange = types.SimpleNamespace(Added="added", Updated="updated", Removed="removed")
    aio_mod = types.ModuleType("zeroconf.asyncio")
    aio_mod.AsyncServiceBrowser = _FakeBrowser
    aio_mod.AsyncServiceInfo = _FakeInfo
    zc_mod.asyncio = aio_mod
    monkeypatch.setitem(sys.modules, "zeroconf", zc_mod)
    monkeypatch.setitem(sys.modules, "zeroconf.asyncio", aio_mod)
    shared = types.SimpleNamespace(zeroconf=object())
    with patch(f"{_DISC}._async_get_aiozc", AsyncMock(return_value=shared)):
        hosts = await discovery._async_browse_hosts(hass, 0.05)
    assert hosts == ["10.0.0.7"]
    assert _FakeBrowser.cancelled


# --- unconfigured ------------------------------------------------------------


def test_unconfigured_drops_configured_duid_and_host(hass):
    MockConfigEntry(domain=DOMAIN, unique_id="uuid:A", data={"kind": "frame", "host": "10.0.0.99"}).add_to_hass(hass)
    MockConfigEntry(domain=DOMAIN, unique_id="uuid:X", data={"kind": "frame", "host": "10.0.0.3"}).add_to_hass(hass)
    MockConfigEntry(domain=DOMAIN, unique_id="library", data={"kind": "library", "host": "10.0.0.4"}).add_to_hass(hass)
    found = [
        FoundTV("10.0.0.2", "A by duid", None, "uuid:A"),
        FoundTV("10.0.0.3", "B by host", None, "uuid:B"),
        FoundTV("10.0.0.4", "C new", None, "uuid:C"),
        FoundTV("10.0.0.5", "D no duid", None, None),
    ]
    assert [tv.name for tv in unconfigured(hass, found)] == ["C new", "D no duid"]


# --- the Add a frame form ----------------------------------------------------


def _add_library(hass) -> None:
    MockConfigEntry(
        domain=DOMAIN, version=4, unique_id="library", data={"kind": "library", "role": "primary"}
    ).add_to_hass(hass)


async def _start_frame_flow(hass):
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})
    return await hass.config_entries.flow.async_configure(result["flow_id"], {"next_step_id": "frame"})


def _host_field(result):
    for key, value in result["data_schema"].schema.items():
        if str(key) == "host":
            return value
    raise AssertionError("no host field")


_FOUND = [
    FoundTV("10.0.0.2", "Bedroom", "QN65LS03D", "uuid:B"),
    FoundTV("10.0.0.3", "Kitchen", None, "uuid:K"),
    FoundTV("10.0.0.4", "Living", "QE55LS03B", "uuid:L"),
]


async def test_frame_form_offers_found_tvs(hass):
    _add_library(hass)
    MockConfigEntry(domain=DOMAIN, unique_id="uuid:L", data={"kind": "frame", "host": "10.0.0.4"}).add_to_hass(hass)
    scan = AsyncMock(return_value=list(_FOUND))
    with patch(f"{_CF}.async_scan_tvs", scan):
        result = await _start_frame_flow(hass)
    assert result["type"] == FlowResultType.FORM
    assert result["step_id"] == "frame"
    field = _host_field(result)
    assert isinstance(field, SelectSelector)
    assert field.config["custom_value"] is True
    assert field.config["options"] == [
        {"value": "10.0.0.2", "label": "Bedroom (QN65LS03D, 10.0.0.2)"},
        {"value": "10.0.0.3", "label": "Kitchen (10.0.0.3)"},
    ]
    scan.assert_awaited_once()


async def test_typed_host_not_in_the_list_proceeds_to_pairing(hass, tmp_path):
    hass.config.config_dir = str(tmp_path)
    _add_library(hass)
    probe = AsyncMock(return_value=(8002, _info("uuid:T", "Typed")))
    with patch(f"{_CF}.async_scan_tvs", AsyncMock(return_value=list(_FOUND))) as scan, patch(
        f"{_CF}.async_probe_device_info", probe
    ), patch(f"{_CF}.async_try_connect", AsyncMock(return_value=PairResult(RESULT_SUCCESS, token="TOK"))), patch(
        "custom_components.frame_curator.async_setup_entry", return_value=True
    ):
        result = await _start_frame_flow(hass)
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"host": " http://192.168.9.9:8002/ ", "name": "Typed"}
        )
        assert result["type"] == FlowResultType.FORM
        assert result["step_id"] == "pairing"
        probe.assert_awaited_once_with("192.168.9.9")
        # Scanned when shown, not again on submit.
        scan.assert_awaited_once()
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert result["type"] == FlowResultType.CREATE_ENTRY
    assert result["data"]["host"] == "192.168.9.9"


async def test_picked_tv_proceeds_to_pairing(hass):
    _add_library(hass)
    probe = AsyncMock(return_value=(8002, _info("uuid:B", "Bedroom")))
    with patch(f"{_CF}.async_scan_tvs", AsyncMock(return_value=list(_FOUND))), patch(
        f"{_CF}.async_probe_device_info", probe
    ):
        result = await _start_frame_flow(hass)
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {"host": "10.0.0.2"})
    assert result["step_id"] == "pairing"
    probe.assert_awaited_once_with("10.0.0.2")


async def test_no_tvs_found_shows_a_plain_field_that_submits(hass):
    _add_library(hass)
    probe = AsyncMock(return_value=(8002, _info("uuid:T", "Typed")))
    with patch(f"{_CF}.async_scan_tvs", AsyncMock(return_value=[])), patch(f"{_CF}.async_probe_device_info", probe):
        result = await _start_frame_flow(hass)
        assert result["type"] == FlowResultType.FORM
        assert result["errors"] == {}
        assert not isinstance(_host_field(result), SelectSelector)
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {"host": "1.2.3.4"})
    assert result["step_id"] == "pairing"


async def test_cannot_connect_reshows_without_scanning_again(hass):
    _add_library(hass)
    scan = AsyncMock(return_value=list(_FOUND))
    with patch(f"{_CF}.async_scan_tvs", scan), patch(
        f"{_CF}.async_probe_device_info", AsyncMock(return_value=(None, None))
    ):
        result = await _start_frame_flow(hass)
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {"host": "10.0.0.2"})
    assert result["errors"] == {"base": "cannot_connect"}
    assert isinstance(_host_field(result), SelectSelector)
    scan.assert_awaited_once()


async def test_frame_step_leaves_the_log_level_alone(hass):
    _add_library(hass)
    names = ["custom_components.frame_curator", "custom_components.frame_curator.config_flow", "samsungtvws"]
    before = {name: logging.getLogger(name).level for name in names}
    try:
        for name in names:
            logging.getLogger(name).setLevel(logging.WARNING)
        with patch(f"{_CF}.async_scan_tvs", AsyncMock(return_value=[])):
            await _start_frame_flow(hass)
        assert {name: logging.getLogger(name).level for name in names} == dict.fromkeys(names, logging.WARNING)
    finally:
        for name, level in before.items():
            logging.getLogger(name).setLevel(level)


@pytest.mark.parametrize(
    "path",
    [
        Path("custom_components/frame_curator/strings.json"),
        Path("custom_components/frame_curator/translations/en.json"),
        Path("custom_components/frame_curator/translations/de.json"),
    ],
)
def test_host_description_mentions_picking_a_found_tv(path):
    step = json.loads(path.read_text(encoding="utf-8"))["config"]["step"]["frame"]
    text = step["data_description"]["host"].lower()
    assert ("pick" in text) or ("wähle" in text)
