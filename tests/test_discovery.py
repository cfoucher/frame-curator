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
    async def _probe(host, **_kwargs):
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


async def test_scan_is_bounded_by_the_probe_budget(hass, monkeypatch):
    import asyncio

    async def _slow_probe(host, **_kwargs):
        await asyncio.sleep(10)
        return 8002, _info("uuid:S", "Slow")

    monkeypatch.setattr(discovery, "PROBE_SECONDS", 0.2)
    loop = asyncio.get_running_loop()
    start = loop.time()
    with patch(f"{_DISC}._async_browse_hosts", AsyncMock(return_value=["10.0.0.9"])), patch(
        f"{_DISC}.async_probe_device_info", AsyncMock(side_effect=_slow_probe)
    ):
        assert await async_scan_tvs(hass) == []
    assert loop.time() - start < 2


async def test_scan_is_bounded_when_the_browse_hangs(hass, monkeypatch):
    import asyncio

    async def _hang(*_args):
        await asyncio.sleep(10)
        return ["10.0.0.9"]

    monkeypatch.setattr(discovery, "BROWSE_SECONDS", 0.1)
    monkeypatch.setattr(discovery, "RESOLVE_SECONDS", 0.1)
    loop = asyncio.get_running_loop()
    start = loop.time()
    with patch(f"{_DISC}._async_browse_hosts", AsyncMock(side_effect=_hang)):
        assert await async_scan_tvs(hass) == []
    assert loop.time() - start < 2


def test_scan_timing_constants():
    """One place to tune; the probes always get at least 3 s; worst case about 5 s."""
    assert discovery.BROWSE_SECONDS == pytest.approx(1.2)
    assert discovery.RESOLVE_SECONDS == pytest.approx(0.6)
    assert discovery.PROBE_SECONDS >= 3.0
    assert discovery.SCAN_TIMEOUT <= 5.0


async def test_probes_keep_their_budget_after_a_slow_browse(hass):
    """A slow TLS handshake must not be cut short by the time browse and resolve used.

    Real timings: browse + resolve take 1.7 s (inside their 1.8 s share), the
    probe 2.3 s. Before 3.2.0 the probes only had what was left of 3 s.
    """
    import asyncio

    async def _slow_browse(*_args):
        await asyncio.sleep(1.7)
        return ["10.0.0.2"]

    async def _slow_probe(host, **_kwargs):
        await asyncio.sleep(2.3)
        return 8002, _info("uuid:B", "Bedroom")

    with patch(f"{_DISC}._async_browse_hosts", AsyncMock(side_effect=_slow_browse)), patch(
        f"{_DISC}.async_probe_device_info", AsyncMock(side_effect=_slow_probe)
    ):
        found = await async_scan_tvs(hass)
    assert [tv.name for tv in found] == ["Bedroom"]


async def test_scan_probes_plain_http_first(hass):
    probe = _probe_for({"10.0.0.2": (8001, _info("uuid:B", "Bedroom"))})
    with patch(f"{_DISC}._async_browse_hosts", AsyncMock(return_value=["10.0.0.2"])), patch(
        f"{_DISC}.async_probe_device_info", probe
    ):
        await async_scan_tvs(hass)
    probe.assert_awaited_once_with("10.0.0.2", quiet=True, ports=(8001, 8002))


async def test_probe_tries_the_given_port_order_and_manual_keeps_8002_first():
    from custom_components.frame_curator.bridge import async_probe_device_info

    answers = {"10.0.0.2": _info("uuid:B", "Bedroom")}
    with patch.dict(sys.modules, _fake_samsungtvws(answers)):
        assert (await async_probe_device_info("10.0.0.2", quiet=True, ports=(8001, 8002)))[0] == 8001
        assert (await async_probe_device_info("10.0.0.2"))[0] == 8002


@pytest.mark.parametrize(("flag", "expected"), [("true", True), ("false", False), (None, None)])
async def test_scan_marks_frames(hass, flag, expected):
    info = _info("uuid:B", "Bedroom")
    if flag is not None:
        info["device"]["FrameTVSupport"] = flag
    with patch(f"{_DISC}._async_browse_hosts", AsyncMock(return_value=["10.0.0.2"])), patch(
        f"{_DISC}.async_probe_device_info", _probe_for({"10.0.0.2": (8001, info)})
    ):
        (tv,) = await async_scan_tvs(hass)
    assert tv.is_frame is expected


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
        hosts = await discovery._async_browse_hosts(hass, 0.05, 0.05)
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


def _add_ignored(hass, unique_id: str = "uuid:B") -> MockConfigEntry:
    entry = MockConfigEntry(domain=DOMAIN, unique_id=unique_id, source=config_entries.SOURCE_IGNORE, data={})
    entry.add_to_hass(hass)
    return entry


def test_unconfigured_keeps_ignored_tvs_only_when_asked(hass):
    _add_ignored(hass, "uuid:A")
    found = [FoundTV("10.0.0.2", "A ignored", None, "uuid:A"), FoundTV("10.0.0.3", "B new", None, "uuid:B")]
    assert [tv.name for tv in unconfigured(hass, found)] == ["B new"]
    assert [tv.name for tv in unconfigured(hass, found, include_ignored=True)] == ["A ignored", "B new"]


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


async def test_frame_form_offers_an_ignored_tv_and_it_pairs(hass):
    """The user opened Add a frame on purpose: an ignored TV is listed and can be set up."""
    _add_library(hass)
    _add_ignored(hass, "uuid:B")
    probe = AsyncMock(return_value=(8002, _info("uuid:B", "Bedroom")))
    with patch(f"{_CF}.async_scan_tvs", AsyncMock(return_value=list(_FOUND))), patch(
        f"{_CF}.async_probe_device_info", probe
    ):
        result = await _start_frame_flow(hass)
        values = [option["value"] for option in _host_field(result).config["options"]]
        assert "10.0.0.2" in values
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {"host": "10.0.0.2"})
    assert result["step_id"] == "pairing"


async def test_frame_form_lists_frames_first_and_marks_other_tvs(hass):
    _add_library(hass)
    found = [
        FoundTV("10.0.0.2", "Attic", "UE55TU7000", "uuid:A", is_frame=False),
        FoundTV("10.0.0.3", "Bedroom", None, "uuid:B"),
        FoundTV("10.0.0.4", "Zimmer", "QE55LS03B", "uuid:Z", is_frame=True),
    ]
    with patch(f"{_CF}.async_scan_tvs", AsyncMock(return_value=found)):
        result = await _start_frame_flow(hass)
    assert _host_field(result).config["options"] == [
        {"value": "10.0.0.4", "label": "Zimmer (QE55LS03B, 10.0.0.4)"},
        {"value": "10.0.0.3", "label": "Bedroom (10.0.0.3)"},
        {"value": "10.0.0.2", "label": "Attic (UE55TU7000, 10.0.0.2) — not a Frame"},
    ]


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


# --- offering TVs once the library is set up ---------------------------------

_SHARE = "https://primary.example/api/frame_curator/share/library"
_BRIDGE = "custom_components.frame_curator.bridge"
_QUIET_LOGGERS = (_DISC, _CF, _BRIDGE)


@pytest.fixture
async def library_client(hass, tmp_path, aioclient_mock):
    """A real library client entry (not yet set up) with HTTP and its own dirs."""
    from homeassistant.setup import async_setup_component

    assert await async_setup_component(hass, "http", {})
    hass.config.api = None
    config_dir = tmp_path / "config"
    config_dir.mkdir()
    hass.config.config_dir = str(config_dir)
    aioclient_mock.get(_SHARE, status=304)
    entry = MockConfigEntry(
        domain=DOMAIN,
        version=4,
        unique_id="library",
        data={"kind": "library", "role": "client"},
        options={"source_url": "https://primary.example", "source_key": "CLIENT-SECRET"},
    )
    entry.add_to_hass(hass)
    with patch("custom_components.frame_curator.library_runtime.CACHE_DIR", tmp_path / "cache"):
        yield entry
        if entry.state is config_entries.ConfigEntryState.LOADED:
            assert await hass.config_entries.async_unload(entry.entry_id)
            await hass.async_block_till_done()


def _discovery_flows(hass) -> list:
    return [
        flow
        for flow in hass.config_entries.flow.async_progress_by_handler(DOMAIN)
        if flow["context"]["source"] == config_entries.SOURCE_INTEGRATION_DISCOVERY
    ]


@pytest.mark.no_library
async def test_library_setup_offers_an_unconfigured_tv(hass, library_client):
    probe = AsyncMock(return_value=(8002, _info("uuid:B", "Bedroom")))
    with patch(f"{_DISC}.async_scan_tvs", AsyncMock(return_value=[_FOUND[0]])), patch(
        f"{_CF}.async_probe_device_info", probe
    ):
        assert await hass.config_entries.async_setup(library_client.entry_id)
        await hass.async_block_till_done()
    assert library_client.state is config_entries.ConfigEntryState.LOADED
    flows = _discovery_flows(hass)
    assert len(flows) == 1
    assert flows[0]["step_id"] == "discovery_confirm"
    assert flows[0]["context"]["unique_id"] == "uuid:B"
    probe.assert_awaited_once_with("10.0.0.2", quiet=True)


@pytest.mark.no_library
async def test_library_setup_skips_a_configured_tv(hass, library_client):
    MockConfigEntry(
        domain=DOMAIN, version=4, unique_id="uuid:B", data={"kind": "frame", "host": "10.0.0.2"}
    ).add_to_hass(hass)
    probe = AsyncMock(return_value=(8002, _info("uuid:B", "Bedroom")))
    with patch(f"{_DISC}.async_scan_tvs", AsyncMock(return_value=[_FOUND[0]])), patch(
        f"{_CF}.async_probe_device_info", probe
    ):
        assert await hass.config_entries.async_setup(library_client.entry_id)
        await hass.async_block_till_done()
    assert _discovery_flows(hass) == []
    probe.assert_not_awaited()


@pytest.mark.no_library
async def test_library_setup_skips_a_tv_configured_under_another_host(hass, library_client):
    """Same duid, different host: the duid check alone must skip it."""
    MockConfigEntry(
        domain=DOMAIN, version=4, unique_id="uuid:B", data={"kind": "frame", "host": "10.0.0.99"}
    ).add_to_hass(hass)
    probe = AsyncMock(return_value=(8002, _info("uuid:B", "Bedroom")))
    with patch(f"{_DISC}.async_scan_tvs", AsyncMock(return_value=[_FOUND[0]])), patch(
        f"{_CF}.async_probe_device_info", probe
    ):
        assert await hass.config_entries.async_setup(library_client.entry_id)
        await hass.async_block_till_done()
    assert _discovery_flows(hass) == []
    probe.assert_not_awaited()


@pytest.mark.no_library
async def test_library_setup_skips_an_ignored_tv(hass, library_client):
    _add_ignored(hass, "uuid:B")
    probe = AsyncMock(return_value=(8002, _info("uuid:B", "Bedroom")))
    with patch(f"{_DISC}.async_scan_tvs", AsyncMock(return_value=[_FOUND[0]])), patch(
        f"{_CF}.async_probe_device_info", probe
    ):
        assert await hass.config_entries.async_setup(library_client.entry_id)
        await hass.async_block_till_done()
    assert _discovery_flows(hass) == []
    probe.assert_not_awaited()


async def test_unignoring_a_tv_offers_it_again(hass):
    """Removing an ignored entry starts an unignore flow: it scans and offers TVs."""
    _add_library(hass)
    ignored = _add_ignored(hass, "uuid:B")
    offer = AsyncMock()
    with patch(f"{_CF}.async_offer_tvs", offer):
        await hass.config_entries.async_remove(ignored.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)
    offer.assert_awaited_once_with(hass)


async def test_unignore_step_aborts_with_a_translated_reason(hass):
    _add_library(hass)
    with patch(f"{_CF}.async_offer_tvs", AsyncMock()) as offer:
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_UNIGNORE}, data={"unique_id": "uuid:B"}
        )
        await hass.async_block_till_done(wait_background_tasks=True)
    assert result["type"] == FlowResultType.ABORT
    assert result["reason"] == "unignore_scan"
    offer.assert_awaited_once_with(hass)
    for path in (
        Path("custom_components/frame_curator/strings.json"),
        Path("custom_components/frame_curator/translations/en.json"),
        Path("custom_components/frame_curator/translations/de.json"),
    ):
        assert json.loads(path.read_text(encoding="utf-8"))["config"]["abort"]["unignore_scan"]


@pytest.mark.no_library
async def test_scan_failure_still_loads_the_library(hass, library_client, caplog):
    caplog.set_level(logging.DEBUG)
    with patch(f"{_DISC}.async_scan_tvs", AsyncMock(side_effect=RuntimeError("boom"))):
        assert await hass.config_entries.async_setup(library_client.entry_id)
        await hass.async_block_till_done()
    assert library_client.state is config_entries.ConfigEntryState.LOADED
    assert hass.config_entries.flow.async_progress_by_handler(DOMAIN) == []
    loud = [r for r in caplog.records if r.name in _QUIET_LOGGERS and r.levelno > logging.DEBUG]
    assert loud == []


@pytest.mark.no_library
async def test_library_setup_with_the_tv_off_logs_nothing_above_debug(hass, library_client, caplog):
    caplog.set_level(logging.DEBUG)
    with patch(f"{_DISC}._async_browse_hosts", AsyncMock(return_value=[])):
        assert await hass.config_entries.async_setup(library_client.entry_id)
        await hass.async_block_till_done()
    assert hass.config_entries.flow.async_progress_by_handler(DOMAIN) == []
    loud = [r for r in caplog.records if r.name in _QUIET_LOGGERS and r.levelno > logging.DEBUG]
    assert loud == []


def _fake_samsungtvws(answers: dict[str, dict]):
    class FakeRest:
        def __init__(self, host, port, timeout):
            self.host = host

        def rest_device_info(self):
            return answers.get(self.host)

    pkg = types.ModuleType("samsungtvws")
    rest = types.ModuleType("samsungtvws.rest")
    rest.SamsungTVRest = FakeRest
    pkg.rest = rest
    return {"samsungtvws": pkg, "samsungtvws.rest": rest}


@pytest.mark.no_library
async def test_library_setup_with_the_tv_on_logs_nothing_above_debug(hass, library_client, caplog):
    """The scan probe and the discovered flow's probe both log at debug only."""
    caplog.set_level(logging.DEBUG)
    with patch(f"{_DISC}._async_browse_hosts", AsyncMock(return_value=["10.0.0.2"])), patch.dict(
        sys.modules, _fake_samsungtvws({"10.0.0.2": _info("uuid:B", "Bedroom")})
    ):
        assert await hass.config_entries.async_setup(library_client.entry_id)
        await hass.async_block_till_done()
    assert len(_discovery_flows(hass)) == 1
    assert any(r.name == _BRIDGE and "Probe success" in r.getMessage() for r in caplog.records)
    loud = [r for r in caplog.records if r.name in _QUIET_LOGGERS and r.levelno > logging.DEBUG]
    assert loud == []


async def test_manual_probe_still_logs_success_at_info(caplog):
    from custom_components.frame_curator.bridge import async_probe_device_info

    caplog.set_level(logging.DEBUG)
    with patch.dict(sys.modules, _fake_samsungtvws({"10.0.0.2": _info("uuid:B", "Bedroom")})):
        assert (await async_probe_device_info("10.0.0.2"))[0] == 8002
    assert [r.levelno for r in caplog.records if "Probe success" in r.getMessage()] == [logging.INFO]


@pytest.mark.no_library
async def test_unload_cancels_a_running_scan(hass, library_client):
    import asyncio

    started, cancelled = asyncio.Event(), asyncio.Event()

    async def _endless_scan(_hass):
        started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            cancelled.set()
            raise

    with patch(f"{_DISC}.async_scan_tvs", _endless_scan):
        assert await hass.config_entries.async_setup(library_client.entry_id)
        await asyncio.wait_for(started.wait(), 5)
        assert await hass.config_entries.async_unload(library_client.entry_id)
        await asyncio.wait_for(cancelled.wait(), 5)


async def test_zeroconf_and_integration_discovery_of_one_tv_give_one_flow(hass):
    _add_library(hass)
    probe = AsyncMock(return_value=(8002, _info("uuid:B", "Bedroom")))
    with patch(f"{_CF}.async_probe_device_info", probe):
        first = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": config_entries.SOURCE_ZEROCONF},
            data=types.SimpleNamespace(host="10.0.0.2", properties={}),
        )
        second = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_INTEGRATION_DISCOVERY}, data={"host": "10.0.0.2"}
        )
    assert first["type"] == FlowResultType.FORM
    assert first["step_id"] == "discovery_confirm"
    assert second["type"] == FlowResultType.ABORT
    assert second["reason"] == "already_in_progress"
    assert len(hass.config_entries.flow.async_progress_by_handler(DOMAIN)) == 1


@pytest.mark.parametrize(
    ("source", "data"),
    [
        (config_entries.SOURCE_ZEROCONF, types.SimpleNamespace(host="10.0.0.2", properties={"fn": "Ignored"})),
        (config_entries.SOURCE_INTEGRATION_DISCOVERY, {"host": "10.0.0.2"}),
    ],
)
async def test_discovered_card_shows_the_tv_name(hass, source, data):
    """The Discovered card's title is ``flow_title`` with ``{device}`` = the TV's name."""
    _add_library(hass)
    with patch(f"{_CF}.async_probe_device_info", AsyncMock(return_value=(8002, _info("uuid:B", "Bedroom")))):
        result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": source}, data=data)
    assert result["step_id"] == "discovery_confirm"
    (flow,) = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert flow["context"]["title_placeholders"] == {"device": "Bedroom"}


def test_every_title_placeholder_is_device():
    """flow_title has only ``{device}``: a step setting another key would show a raw ``{device}``.

    HA core seeds reauth and reconfigure flows with ``{"name": ...}``; each of
    those steps replaces it with ``{"device": ...}`` before showing a form.
    """
    import re

    source = Path("custom_components/frame_curator/config_flow.py").read_text(encoding="utf-8")
    assigned = re.findall(r'self\.context\["title_placeholders"\] = (\{[^}]*\})', source)
    assert assigned
    assert all(value.startswith('{"device": ') and value.count(":") == 1 for value in assigned)
    assert "title_placeholders" not in source.replace('self.context["title_placeholders"] = {"device": ', "")


async def test_integration_discovery_aborts_for_a_configured_tv(hass):
    _add_library(hass)
    frame = MockConfigEntry(domain=DOMAIN, version=4, unique_id="uuid:B", data={"kind": "frame", "host": "10.0.0.9"})
    frame.add_to_hass(hass)
    with patch(f"{_CF}.async_probe_device_info", AsyncMock(return_value=(8002, _info("uuid:B", "Bedroom")))):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_INTEGRATION_DISCOVERY}, data={"host": "10.0.0.2"}
        )
    assert result["type"] == FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert frame.data["host"] == "10.0.0.2"


async def test_integration_discovery_confirm_proceeds_to_pairing(hass):
    _add_library(hass)
    with patch(f"{_CF}.async_probe_device_info", AsyncMock(return_value=(8002, _info("uuid:B", "Bedroom")))):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_INTEGRATION_DISCOVERY}, data={"host": "10.0.0.2"}
        )
        assert result["description_placeholders"] == {"device": "Bedroom"}
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert result["step_id"] == "pairing"
