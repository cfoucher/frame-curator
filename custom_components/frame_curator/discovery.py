"""Find the Samsung TVs on the network (mDNS ``_samsungmsf._tcp``).

The scan browses with Home Assistant's shared zeroconf instance for a bounded
time, resolves each service to an IPv4 address and confirms it with the same
device-info probe the pairing uses. It never raises: any failure is logged at
debug level and gives fewer (or no) TVs, so a form can always fall back to a
plain text field.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from typing import Any

from homeassistant.config_entries import SOURCE_IGNORE, SOURCE_INTEGRATION_DISCOVERY
from homeassistant.const import CONF_HOST
from homeassistant.core import HomeAssistant
from homeassistant.helpers import discovery_flow

from .bridge import async_probe_device_info
from .const import DOMAIN, WEBSOCKET_NO_SSL_PORT, WEBSOCKET_SSL_PORT
from .roles import frame_entries

_LOGGER = logging.getLogger(__name__)

SERVICE_TYPE = "_samsungmsf._tcp.local."

# Scan timing in seconds: the one place to tune it after measuring real TVs.
# The probes always get PROBE_SECONDS, however long browse and resolve took:
# a Frame can be slow on the 8002 TLS handshake.
BROWSE_SECONDS = 1.2  # listening for announcements
RESOLVE_SECONDS = 0.6  # resolving each announcement to an address
PROBE_SECONDS = 3.0  # the device-info probes, all hosts concurrently
_SLACK_SECONDS = 0.2  # browse + resolve bookkeeping before the browse is cut off
SCAN_TIMEOUT = BROWSE_SECONDS + RESOLVE_SECONDS + _SLACK_SECONDS + PROBE_SECONDS  # worst case, about 5 s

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


async def _async_get_aiozc(hass: HomeAssistant) -> Any:
    """Return Home Assistant's shared async zeroconf instance."""
    from homeassistant.components import zeroconf as ha_zeroconf

    return await ha_zeroconf.async_get_async_instance(hass)


async def _async_browse_hosts(hass: HomeAssistant, browse: float, resolve: float) -> list[str]:
    """Listen for ``_samsungmsf._tcp`` for ``browse`` seconds; resolve each within ``resolve``.

    Returns their IPv4 hosts.
    """
    from zeroconf import IPVersion, ServiceStateChange
    from zeroconf.asyncio import AsyncServiceBrowser, AsyncServiceInfo

    aiozc = await _async_get_aiozc(hass)
    zc = aiozc.zeroconf
    names: list[str] = []

    def _on_change(zeroconf: Any, service_type: str, name: str, state_change: Any) -> None:
        if state_change in (ServiceStateChange.Added, ServiceStateChange.Updated) and name not in names:
            names.append(name)

    browser = AsyncServiceBrowser(zc, SERVICE_TYPE, handlers=[_on_change])
    try:
        await asyncio.sleep(browse)
    finally:
        await browser.async_cancel()

    resolve_ms = max(int(resolve * 1000), 100)

    async def _resolve(name: str) -> list[str]:
        info = AsyncServiceInfo(SERVICE_TYPE, name)
        await info.async_request(zc, resolve_ms)
        return list(info.parsed_addresses(IPVersion.V4Only))

    resolved = await asyncio.gather(*(_resolve(name) for name in names), return_exceptions=True)
    hosts: list[str] = []
    for name, addresses in zip(names, resolved, strict=True):
        if isinstance(addresses, BaseException):
            _LOGGER.debug("TV scan: could not resolve %s: %r", name, addresses)
            continue
        for address in addresses[:1]:
            if address not in hosts:
                hosts.append(address)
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
        hosts = await asyncio.wait_for(
            _async_browse_hosts(hass, BROWSE_SECONDS, RESOLVE_SECONDS),
            BROWSE_SECONDS + RESOLVE_SECONDS + _SLACK_SECONDS,
        )
    except Exception as err:  # noqa: BLE001 - a scan must never fail the caller
        _LOGGER.debug("TV scan: zeroconf browse unavailable: %r", err)
        return []
    if not hosts:
        _LOGGER.debug("TV scan: no %s services found", SERVICE_TYPE)
        return []

    tasks = [asyncio.ensure_future(_async_probe(host)) for host in hosts]
    done, pending = await asyncio.wait(tasks, timeout=PROBE_SECONDS)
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
    Each flow probes again and sets the TV's unique ID, so a TV that zeroconf
    is offering already gets no second card. Never raises; logs at debug only.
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
