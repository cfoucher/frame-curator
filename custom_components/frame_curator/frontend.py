"""Serve the dashboard card and register it as a Lovelace resource.

The card ships inside the integration (``www/frame-curator-card.js``) and
is served from ``/frame_curator/frame-curator-card.js``. When
Lovelace keeps its resources in storage, the integration adds the resource
itself, keeps its ``?v=`` query on the manifest version, and drops the old
hand-installed ``/local/frameart`` copy and the 2.x card resource. When it
cannot (YAML mode, or the internal API fails), a repair issue tells the user
the line to add.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from homeassistant.components.http import StaticPathConfig
from homeassistant.core import HomeAssistant
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.start import async_at_started
from homeassistant.loader import async_get_integration

from .const import DOMAIN, LEGACY_CARD_URL_PATH

_LOGGER = logging.getLogger(__name__)

CARD_FILENAME = "frame-curator-card.js"
CARD_URL_PATH = f"/{DOMAIN}/{CARD_FILENAME}"
# Not "frontend/": a package there would shadow this module.
CARD_FILE = Path(__file__).parent / "www" / CARD_FILENAME
LOCAL_CARD_URL_PATH = "/local/frameart/frame-art-browser.js"
# Resources that are replaced by ours: the hand-installed copy, and 2.x's card.
OLD_CARD_URL_PATHS = (LOCAL_CARD_URL_PATH, LEGACY_CARD_URL_PATH)
ISSUE_CARD_RESOURCE_MANUAL = "card_resource_manual"
_REGISTERED_KEY = "frontend_registered"


async def async_register_frontend(hass: HomeAssistant) -> None:
    """Serve the card and, once Home Assistant has started, register it. Idempotent."""
    domain_data = hass.data.setdefault(DOMAIN, {})
    if domain_data.get(_REGISTERED_KEY):
        return
    domain_data[_REGISTERED_KEY] = True

    await hass.http.async_register_static_paths(
        [StaticPathConfig(CARD_URL_PATH, str(CARD_FILE), cache_headers=True)]
    )
    integration = await async_get_integration(hass, DOMAIN)
    url = f"{CARD_URL_PATH}?v={integration.version}"

    async def _register_resource(hass: HomeAssistant) -> None:
        await async_ensure_card_resource(hass, url)

    # Lovelace has loaded its resources by the time Home Assistant has started.
    async_at_started(hass, _register_resource)


def _resource_collection(hass: HomeAssistant) -> Any:
    """Return Lovelace's resource collection, or None.

    Newer Home Assistant keeps a dataclass with ``.resources``; older versions
    a dict with a ``"resources"`` key.
    """
    data = hass.data.get("lovelace")
    if data is None:
        return None
    resources = getattr(data, "resources", None)
    if resources is None and isinstance(data, Mapping):
        resources = data.get("resources")
    return resources


def _url_path(url: str) -> str:
    return urlsplit(str(url)).path


async def async_ensure_card_resource(hass: HomeAssistant, url: str) -> None:
    """Make Lovelace's resources hold exactly one card entry at ``url``."""
    try:
        from homeassistant.components.lovelace.resources import ResourceStorageCollection

        resources = _resource_collection(hass)
        if not isinstance(resources, ResourceStorageCollection):
            _raise_manual_issue(hass, url, "Lovelace resources are not in storage mode")
            return
        if not resources.loaded:
            await resources.async_load()
            resources.loaded = True

        ours: list[dict] = []
        for item in list(resources.async_items()):
            path = _url_path(item.get("url", ""))
            if path in OLD_CARD_URL_PATHS:
                _LOGGER.info("Removing the old card resource %s", item["url"])
                await resources.async_delete_item(item["id"])
            elif path == CARD_URL_PATH:
                ours.append(item)

        if not ours:
            await resources.async_create_item({"res_type": "module", "url": url})
            _LOGGER.info("Registered the card resource %s", url)
        else:
            first, *extra = ours
            if first.get("url") != url:
                await resources.async_update_item(first["id"], {"url": url})
                _LOGGER.info("Updated the card resource to %s", url)
            for item in extra:
                await resources.async_delete_item(item["id"])
    except Exception as err:  # noqa: BLE001 - internal API; any failure means a manual fix
        _raise_manual_issue(hass, url, f"{type(err).__name__}: {err}")
        return
    ir.async_delete_issue(hass, DOMAIN, ISSUE_CARD_RESOURCE_MANUAL)


def _raise_manual_issue(hass: HomeAssistant, url: str, reason: str) -> None:
    _LOGGER.warning(
        "Could not register the Frame Curator card as a dashboard resource (%s). "
        "Add it by hand as a JavaScript module: %s",
        reason,
        url,
    )
    ir.async_create_issue(
        hass,
        DOMAIN,
        ISSUE_CARD_RESOURCE_MANUAL,
        is_fixable=False,
        severity=ir.IssueSeverity.WARNING,
        translation_key=ISSUE_CARD_RESOURCE_MANUAL,
        translation_placeholders={"url": url},
    )
