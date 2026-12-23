"""The integration serves the card and registers it as a Lovelace resource."""

import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import urlsplit

from homeassistant.helpers import issue_registry as ir
from homeassistant.loader import async_get_integration
from homeassistant.setup import async_setup_component

from custom_components.frame_curator.const import DOMAIN, LEGACY_CARD_URL_PATH
from custom_components.frame_curator.frontend import (
    CARD_URL_PATH,
    ISSUE_CARD_RESOURCE_MANUAL,
    LOCAL_CARD_URL_PATH,
    _resource_collection,
    async_ensure_card_resource,
    async_register_frontend,
)

CARD_FILE = (
    Path(__file__).parent.parent
    / "custom_components"
    / DOMAIN
    / "www"
    / "frame-curator-card.js"
)


async def _expected_url(hass) -> str:
    integration = await async_get_integration(hass, DOMAIN)
    return f"{CARD_URL_PATH}?v={integration.version}"


async def _storage_resources(hass):
    assert await async_setup_component(hass, "lovelace", {})
    resources = _resource_collection(hass)
    assert resources is not None
    if not resources.loaded:
        await resources.async_load()
        resources.loaded = True
    return resources


def _items_with_path(resources, path: str) -> list[dict]:
    return [item for item in resources.async_items() if urlsplit(item["url"]).path == path]


async def test_static_path_serves_card(hass, hass_client_no_auth):
    """The card file is served from the integration's static path."""
    assert await async_setup_component(hass, "http", {})
    await async_register_frontend(hass)
    # A second call must not register the route again.
    await async_register_frontend(hass)
    await hass.async_block_till_done()
    client = await hass_client_no_auth()

    response = await client.get(CARD_URL_PATH)

    assert response.status == 200
    assert await response.read() == CARD_FILE.read_bytes()
    assert "max-age" in response.headers.get("Cache-Control", "")


async def test_resource_added_once(hass):
    """Storage-mode Lovelace gets one module resource carrying the version."""
    assert await async_setup_component(hass, "http", {})
    resources = await _storage_resources(hass)
    await async_register_frontend(hass)
    await hass.async_block_till_done()
    url = await _expected_url(hass)

    await async_ensure_card_resource(hass, url)
    await hass.async_block_till_done()

    ours = _items_with_path(resources, CARD_URL_PATH)
    assert len(ours) == 1
    assert ours[0]["url"] == url
    assert ours[0]["type"] == "module"
    assert ir.async_get(hass).async_get_issue(DOMAIN, ISSUE_CARD_RESOURCE_MANUAL) is None


async def test_resource_added_through_resources_attribute(hass):
    """Newer Home Assistant keeps the collection on ``LovelaceData.resources``."""
    assert await async_setup_component(hass, "http", {})
    resources = await _storage_resources(hass)
    hass.data["lovelace"] = SimpleNamespace(resources=resources)
    assert _resource_collection(hass) is resources
    await async_register_frontend(hass)
    await hass.async_block_till_done()
    url = await _expected_url(hass)

    await async_ensure_card_resource(hass, url)
    await hass.async_block_till_done()

    ours = _items_with_path(resources, CARD_URL_PATH)
    assert [item["url"] for item in ours] == [url]
    assert ir.async_get(hass).async_get_issue(DOMAIN, ISSUE_CARD_RESOURCE_MANUAL) is None


async def test_resource_version_updated(hass):
    """An existing resource from an older version gets the new ``v=``."""
    resources = await _storage_resources(hass)
    await resources.async_create_item({"res_type": "module", "url": f"{CARD_URL_PATH}?v=0.0.1"})
    url = await _expected_url(hass)

    await async_ensure_card_resource(hass, url)

    ours = _items_with_path(resources, CARD_URL_PATH)
    assert [item["url"] for item in ours] == [url]
    assert ours[0]["type"] == "module"


async def test_legacy_resource_removed(hass):
    """The hand-installed /local copy goes; unrelated resources stay."""
    resources = await _storage_resources(hass)
    await resources.async_create_item(
        {"res_type": "module", "url": f"{LOCAL_CARD_URL_PATH}?v=40"}
    )
    await resources.async_create_item({"res_type": "module", "url": "/local/other-card.js"})
    url = await _expected_url(hass)

    await async_ensure_card_resource(hass, url)

    urls = [item["url"] for item in resources.async_items()]
    assert _items_with_path(resources, LOCAL_CARD_URL_PATH) == []
    assert "/local/other-card.js" in urls
    assert url in urls


async def test_2x_resource_is_replaced_by_the_new_one(hass):
    """The 2.x resource is replaced with one at the current manifest version."""
    assert await async_setup_component(hass, "http", {})
    resources = await _storage_resources(hass)
    await resources.async_create_item({"res_type": "module", "url": f"{LEGACY_CARD_URL_PATH}?v=2.1.5"})
    manifest = await hass.async_add_executor_job((CARD_FILE.parents[1] / "manifest.json").read_text, "utf-8")
    version = json.loads(manifest)["version"]

    await async_register_frontend(hass)
    await hass.async_block_till_done()

    assert [item["url"] for item in resources.async_items()] == [f"/frame_curator/frame-curator-card.js?v={version}"]
    assert resources.async_items()[0]["type"] == "module"


async def test_yaml_mode_raises_repair(hass):
    """YAML-mode resources cannot be edited, so the user gets the line to add."""
    assert await async_setup_component(hass, "lovelace", {"lovelace": {"resource_mode": "yaml"}})
    url = await _expected_url(hass)

    await async_ensure_card_resource(hass, url)

    issue = ir.async_get(hass).async_get_issue(DOMAIN, ISSUE_CARD_RESOURCE_MANUAL)
    assert issue is not None
    assert issue.severity == ir.IssueSeverity.WARNING
    assert issue.is_fixable is False
    assert issue.translation_placeholders == {"url": url}


async def test_resource_api_error_raises_repair(hass):
    """A failing resource API falls back to the manual repair issue."""
    resources = await _storage_resources(hass)
    url = await _expected_url(hass)

    with patch.object(resources, "async_create_item", side_effect=RuntimeError("boom")):
        await async_ensure_card_resource(hass, url)

    issue = ir.async_get(hass).async_get_issue(DOMAIN, ISSUE_CARD_RESOURCE_MANUAL)
    assert issue is not None
    assert issue.translation_placeholders == {"url": url}


async def test_success_clears_previous_repair(hass):
    """A later successful registration removes the manual-fix issue."""
    resources = await _storage_resources(hass)
    url = await _expected_url(hass)
    with patch.object(resources, "async_create_item", side_effect=RuntimeError("boom")):
        await async_ensure_card_resource(hass, url)

    await async_ensure_card_resource(hass, url)

    assert ir.async_get(hass).async_get_issue(DOMAIN, ISSUE_CARD_RESOURCE_MANUAL) is None
    assert len(_items_with_path(resources, CARD_URL_PATH)) == 1


async def test_integration_setup_registers_card(hass, hass_client_no_auth):
    """Setting up the domain serves the card and adds the resource."""
    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done()
    client = await hass_client_no_auth()

    response = await client.get(CARD_URL_PATH)

    assert response.status == 200
    resources = _resource_collection(hass)
    assert [item["url"] for item in _items_with_path(resources, CARD_URL_PATH)] == [
        await _expected_url(hass)
    ]
