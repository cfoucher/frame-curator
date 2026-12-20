"""Find the Samsung TVs on the network (SSDP).

The scan takes candidate hosts from SSDP: what Home Assistant's ``ssdp``
integration has already seen, plus one active M-SEARCH, for the DIAL and
MediaRenderer search targets a Frame answers. Only Samsung answers are kept;
each host is then confirmed with the same device-info probe the pairing uses.
mDNS (``_samsungmsf._tcp``) is not used for the scan: Frames announce the
service but never answer the resolve, so it gives no address.

The scan never raises: any failure is logged at debug level and gives fewer
(or no) TVs, so a form can always fall back to a plain text field.
"""

from __future__ import annotations

import asyncio
import logging
import socket
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlparse

from homeassistant.config_entries import SOURCE_IGNORE, SOURCE_INTEGRATION_DISCOVERY
from homeassistant.const import CONF_HOST
from homeassistant.core import HomeAssistant
from homeassistant.helpers import discovery_flow

from .bridge import async_probe_device_info
from .const import DOMAIN, WEBSOCKET_NO_SSL_PORT, WEBSOCKET_SSL_PORT
from .roles import frame_entries

_LOGGER = logging.getLogger(__name__)

# The search targets a Frame answers (measured on a QN55LS03B in Art Mode);
# it does not answer urn:samsung.com:device:RemoteControlReceiver:1.
SSDP_STS = (
    "urn:dial-multiscreen-org:service:dial:1",
    "urn:schemas-upnp-org:device:MediaRenderer:1",
)
SSDP_TARGET = ("239.255.255.250", 1900)
_SSDP_MX = 1  # seconds a device may wait before it answers

# Scan timing in seconds: the one place to tune it after measuring real TVs.
# The probes always get PROBE_SECONDS, however long the search took: a Frame
# can be slow on the 8002 TLS handshake.
SEARCH_SECONDS = 1.0  # listening for M-SEARCH answers (a Frame answers in < 0.1 s; MX is 1)
# HA's cache read runs beside the search and may fetch device descriptions
# over HTTP on a miss: its own limit, so a slow one costs only its own hosts.
CACHE_SECONDS = SEARCH_SECONDS
PROBE_SECONDS = 3.0  # the device-info probes, all hosts concurrently
_SLACK_SECONDS = 0.5  # socket setup and the cache read before the search is cut off
SCAN_TIMEOUT = SEARCH_SECONDS + _SLACK_SECONDS + PROBE_SECONDS  # worst case, about 4.5 s

# A scan tries plain HTTP first: Frames answer /api/v2/ on 8001 without the
# TLS cost. Manual and discovered-flow probes keep 8002 first.
SCAN_PROBE_PORTS = (WEBSOCKET_NO_SSL_PORT, WEBSOCKET_SSL_PORT)


@dataclass(frozen=True)
class FoundTV:
    """A Samsung TV that answered the device-info probe."""

    host: str
    name: str
    model: str | None
    duid: str | None
    # From the probe's FrameTVSupport: True or False, None when not reported
    # (older models): never used to hide a TV, only to sort and label it.
    is_frame: bool | None = None


def _is_samsung(*values: Any) -> bool:
    """True when a SERVER header or UPnP manufacturer names Samsung."""
    return any(isinstance(value, str) and "samsung" in value.casefold() for value in values)


def _ipv4_host(location: Any, sender: Any) -> str | None:
    """The host from LOCATION, else the sender address; IPv4 or a name only."""
    host = None
    if isinstance(location, str) and location:
        try:
            host = urlparse(location).hostname
        except ValueError:
            host = None
    if not host and isinstance(sender, str):
        host = sender
    if not host or ":" in host:
        return None
    return host


def ssdp_info_host(info: Any) -> str | None:
    """The TV's host from an ``SsdpServiceInfo`` (LOCATION, else the sender).

    Duck-typed: the class lives in ``homeassistant.helpers.service_info.ssdp``
    on current Home Assistant and in ``homeassistant.components.ssdp`` before.
    """
    headers = getattr(info, "ssdp_headers", None) or {}
    sender = headers.get("_host") if hasattr(headers, "get") else None
    return _ipv4_host(getattr(info, "ssdp_location", None), sender)


async def _async_ssdp_infos(hass: HomeAssistant, st: str) -> list[Any]:
    """What Home Assistant's ``ssdp`` integration has seen for ``st``."""
    from homeassistant.components import ssdp

    return list(await ssdp.async_get_discovery_info_by_st(hass, st))


async def _async_cached_hosts(hass: HomeAssistant) -> list[str]:
    """Samsung hosts in Home Assistant's SSDP cache; [] when ``ssdp`` is not loaded."""
    if "ssdp" not in hass.config.components:
        return []
    hosts: list[str] = []
    for st in SSDP_STS:
        for info in await _async_ssdp_infos(hass, st):
            upnp = getattr(info, "upnp", None) or {}
            manufacturer = upnp.get("manufacturer") if hasattr(upnp, "get") else None
            if not _is_samsung(getattr(info, "ssdp_server", None), manufacturer):
                continue
            host = ssdp_info_host(info)
            if host and host not in hosts:
                hosts.append(host)
    return hosts


def _msearch(st: str) -> bytes:
    return (
        "M-SEARCH * HTTP/1.1\r\n"
        f"HOST: {SSDP_TARGET[0]}:{SSDP_TARGET[1]}\r\n"
        'MAN: "ssdp:discover"\r\n'
        f"MX: {_SSDP_MX}\r\n"
        f"ST: {st}\r\n"
        "\r\n"
    ).encode()


class _ReplyCollector(asyncio.DatagramProtocol):
    def __init__(self) -> None:
        self.replies: list[tuple[bytes, str]] = []

    def datagram_received(self, data: bytes, addr: Any) -> None:
        self.replies.append((data, str(addr[0])))

    def error_received(self, exc: Exception) -> None:
        _LOGGER.debug("TV scan: SSDP socket error: %r", exc)


async def _async_send_msearch(seconds: float) -> list[tuple[bytes, str]]:
    """Send one M-SEARCH per search target; return the (reply, sender) pairs heard in ``seconds``.

    The only code in the scan that touches the network; tests replace it.
    """
    loop = asyncio.get_running_loop()
    target = SSDP_TARGET
    transport, collector = await loop.create_datagram_endpoint(
        _ReplyCollector, family=socket.AF_INET, local_addr=("0.0.0.0", 0)
    )
    try:
        # Twice, a moment apart: UDP may drop the first.
        gap = min(0.25, seconds / 2)
        for _ in range(2):
            for st in SSDP_STS:
                transport.sendto(_msearch(st), target)
            await asyncio.sleep(gap)
        await asyncio.sleep(max(seconds - 2 * gap, 0))
    finally:
        transport.close()
    return list(collector.replies)


def _parse_ssdp_reply(data: bytes) -> dict[str, str] | None:
    """The headers of an M-SEARCH answer (lower-case keys); None if it is not one."""
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        return None
    lines = text.split("\r\n")
    if not lines or not lines[0].upper().startswith("HTTP/1.1 200"):
        return None
    headers: dict[str, str] = {}
    for line in lines[1:]:
        key, sep, value = line.partition(":")
        if sep:
            headers[key.strip().lower()] = value.strip()
    return headers


async def _async_active_hosts() -> list[str]:
    """Samsung hosts that answer an M-SEARCH within ``SEARCH_SECONDS``."""
    hosts: list[str] = []
    for data, sender in await _async_send_msearch(SEARCH_SECONDS):
        headers = _parse_ssdp_reply(data)
        if headers is None or not _is_samsung(headers.get("server")):
            continue
        host = _ipv4_host(headers.get("location"), sender)
        if host and host not in hosts:
            hosts.append(host)
    return hosts


async def _async_ssdp_hosts(hass: HomeAssistant) -> list[str]:
    """The cache and the active search, merged (cache first) without duplicates.

    One source failing, or the cache read running past ``CACHE_SECONDS``,
    keeps the other's hosts.
    """
    results = await asyncio.gather(
        asyncio.wait_for(_async_cached_hosts(hass), CACHE_SECONDS),
        _async_active_hosts(),
        return_exceptions=True,
    )
    hosts: list[str] = []
    for source, result in zip(("cache", "M-SEARCH"), results, strict=True):
        if isinstance(result, BaseException):
            if isinstance(result, asyncio.CancelledError):
                raise result
            _LOGGER.debug("TV scan: SSDP %s unavailable: %r", source, result)
            continue
        for host in result:
            if host not in hosts:
                hosts.append(host)
    return hosts


async def _async_probe(host: str) -> FoundTV | None:
    """Confirm one host with the device-info probe; None when it does not answer."""
    port, info = await async_probe_device_info(host, quiet=True, ports=SCAN_PROBE_PORTS)
    if not port:
        return None
    device = (info or {}).get("device", {}) if isinstance(info, dict) else {}
    if not isinstance(device, dict):
        device = {}
    frame_flag = device.get("FrameTVSupport")
    return FoundTV(
        host=host,
        name=str(device.get("name") or host),
        model=device.get("modelName") or None,
        duid=device.get("duid") or device.get("udn") or None,
        is_frame=None if frame_flag is None else str(frame_flag).strip().lower() == "true",
    )


async def async_scan_tvs(hass: HomeAssistant) -> list[FoundTV]:
    """Return the Samsung TVs found, sorted by name; at most about ``SCAN_TIMEOUT`` seconds."""
    try:
        hosts = await asyncio.wait_for(_async_ssdp_hosts(hass), SEARCH_SECONDS + _SLACK_SECONDS)
    except Exception as err:  # noqa: BLE001 - a scan must never fail the caller
        _LOGGER.debug("TV scan: SSDP search unavailable: %r", err)
        return []
    if not hosts:
        _LOGGER.debug("TV scan: no Samsung device answered SSDP")
        return []

    tasks = [asyncio.ensure_future(_async_probe(host)) for host in hosts]
    try:
        done, pending = await asyncio.wait(tasks, timeout=PROBE_SECONDS)
    except asyncio.CancelledError:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        raise
    for task in pending:
        task.cancel()
    if pending:
        await asyncio.gather(*pending, return_exceptions=True)
        _LOGGER.debug("TV scan: %d probe(s) timed out", len(pending))

    found: list[FoundTV] = []
    for task in done:
        try:
            tv = task.result()
        except Exception as err:  # noqa: BLE001
            _LOGGER.debug("TV scan: probe failed: %r", err)
            continue
        if tv is not None:
            found.append(tv)
    found.sort(key=lambda tv: (tv.name.casefold(), tv.host))
    _LOGGER.debug("TV scan: %d TV(s) answered: %s", len(found), [tv.host for tv in found])
    return found


def unconfigured(hass: HomeAssistant, found: list[FoundTV], *, include_ignored: bool = False) -> list[FoundTV]:
    """Drop the TVs a frame entry already has (by duid/udn, else by host).

    An ignored TV has an entry too (``source == "ignore"``), so it is dropped
    unless ``include_ignored``: Add a frame lists it (the user asked for it),
    the unasked scan-offer does not.
    """
    entries = [
        entry
        for entry in frame_entries(hass)
        if not (include_ignored and entry.source == SOURCE_IGNORE)
    ]
    duids = {entry.unique_id for entry in entries if entry.unique_id}
    hosts = {entry.data.get(CONF_HOST) for entry in entries if entry.data.get(CONF_HOST)}
    return [tv for tv in found if not (tv.duid and tv.duid in duids) and tv.host not in hosts]


async def async_offer_tvs(hass: HomeAssistant) -> None:
    """Scan once and start a discovered flow for each TV no frame has yet.

    Run when a library entry is set up: a TV announced before the library
    existed was aborted (``library_required``) and is offered here instead.
    Each flow probes again and sets the TV's unique ID, so a TV that SSDP or
    zeroconf discovery is offering already gets no second card. Never raises;
    logs at debug only.
    """
    try:
        found = unconfigured(hass, await async_scan_tvs(hass))
    except asyncio.CancelledError:
        raise
    except Exception as err:  # noqa: BLE001 - a scan must never disturb the library
        _LOGGER.debug("TV scan after library setup failed: %r", err)
        return
    for tv in found:
        _LOGGER.debug("Offering discovered TV %s (%s)", tv.name, tv.host)
        discovery_flow.async_create_flow(
            hass, DOMAIN, {"source": SOURCE_INTEGRATION_DISCOVERY}, {CONF_HOST: tv.host}
        )
