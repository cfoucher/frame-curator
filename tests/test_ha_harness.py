"""Contracts for the project-owned Home Assistant test harness."""

import socket

import pytest
from aiohttp import ClientSession
from homeassistant.helpers.storage import Store
from homeassistant.loader import async_get_integration
from homeassistant.setup import async_setup_component


def test_harness_blocks_external_dns():
    with pytest.raises(RuntimeError, match="External DNS is disabled"):
        socket.getaddrinfo("source.example.invalid", 443)


@pytest.mark.parametrize(
    ("method", "path"),
    [pytest.param("POST", "/registered", id="method"), pytest.param("GET", "/unregistered", id="path")],
)
async def test_source_fixture_rejects_unmatched_requests(aioclient_mock, method, path):
    source = "https://source.example.invalid"
    aioclient_mock.get(f"{source}/registered")

    async with ClientSession() as session:
        with pytest.raises(AssertionError, match="No test HTTP response"):
            async with session.request(method, f"{source}{path}"):
                pass


async def test_harness_loads_the_integration_from_the_checkout(hass):
    integration = await async_get_integration(hass, "frame_curator")

    assert integration.pkg_path == "custom_components.frame_curator"


async def test_harness_storage_reads_real_store_writes(hass, hass_storage):
    store = Store(hass, 1, "harness_test")
    hass_storage["harness_test"] = {"version": 1, "key": "harness_test", "data": {"value": 1}}
    assert await store.async_load() == {"value": 1}

    await store.async_save({"value": 2})
    assert hass_storage["harness_test"]["data"] == {"value": 2}


async def test_harness_uses_real_http_authentication(hass, hass_client_no_auth, hass_client):
    assert await async_setup_component(hass, "api", {})

    anonymous = await hass_client_no_auth()
    authenticated = await hass_client()
    async with anonymous.get("/api/") as response:
        assert response.status == 401
    async with authenticated.get("/api/") as response:
        assert response.status == 200

    # HA can register more views after the HTTP server starts.
    assert await async_setup_component(hass, "websocket_api", {})
    async with anonymous.ws_connect("/api/websocket") as websocket:
        assert (await websocket.receive_json(timeout=5))["type"] == "auth_required"
