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

from homeassistant.config_entries import SOURCE_INTEGRATION_DISCOVERY
from homeassistant.const import CONF_HOST
from homeassistant.core import HomeAssistant
from homeassistant.helpers import discovery_flow

from .bridge import async_probe_device_info
from .const import DOMAIN
from .roles import frame_entries

_LOGGER = logging.getLogger(__name__)

SERVICE_TYPE = "_samsungmsf._tcp.local."
SCAN_TIMEOUT = 3.0
# Shares of the budget: listening for announcements, then resolving them;
# the rest (about 40 %) is left for the probes.
_BROWSE_SHARE = 0.4
_RESOLVE_SHARE = 0.2


@dataclass(frozen=True)
class FoundTV:
    """A Samsung TV that answered the device-info probe."""

    host: str
    name: str
    model: str | None
    duid: str | None


async def _async_get_aiozc(hass: HomeAssistant) -> Any:
    """Return Home Assistant's shared async zeroconf instance."""
    from homeassistant.components import zeroconf as ha_zeroconf

    return await ha_zeroconf.async_get_async_instance(hass)


async def _async_browse_hosts(hass: HomeAssistant, timeout: float) -> list[str]:
    """Listen for ``_samsungmsf._tcp`` for ``timeout`` seconds; return their IPv4 hosts."""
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
        await asyncio.sleep(timeout * _BROWSE_SHARE)
    finally:
        await browser.async_cancel()

    resolve_ms = max(int(timeout * _RESOLVE_SHARE * 1000), 100)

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
    port, info = await async_probe_device_info(host, quiet=True)
    if not port:
        return None
    device = (info or {}).get("device", {}) if isinstance(info, dict) else {}
    if not isinstance(device, dict):
        device = {}
    return FoundTV(
        host=host,
        name=str(device.get("name") or host),
        model=device.get("modelName") or None,
        duid=device.get("duid") or device.get("udn") or None,
    )


async def async_scan_tvs(hass: HomeAssistant, timeout: float = SCAN_TIMEOUT) -> list[FoundTV]:
    """Return the Samsung TVs found within about ``timeout`` seconds, sorted by name."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    try:
        hosts = await asyncio.wait_for(_async_browse_hosts(hass, timeout), timeout)
    except Exception as err:  # noqa: BLE001 - a scan must never fail the caller
        _LOGGER.debug("TV scan: zeroconf browse unavailable: %r", err)
        return []
    if not hosts:
        _LOGGER.debug("TV scan: no %s services found", SERVICE_TYPE)
        return []

    tasks = [asyncio.ensure_future(_async_probe(host)) for host in hosts]
    remaining = max(deadline - loop.time(), 0.05)
    done, pending = await asyncio.wait(tasks, timeout=remaining)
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


def unconfigured(hass: HomeAssistant, found: list[FoundTV]) -> list[FoundTV]:
    """Drop the TVs a frame entry already has (by duid/udn, else by host)."""
    entries = frame_entries(hass)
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
