"""Offline fixtures that use the installed Home Assistant runtime."""

import asyncio
import json
from contextlib import AsyncExitStack
from pathlib import Path
from unittest.mock import AsyncMock
from urllib.parse import quote

import pytest
from aiohttp import ClientConnectionError, ClientSession, web
from aiohttp.resolver import ThreadedResolver
from aiohttp.test_utils import TestServer
from homeassistant import bootstrap, loader
from homeassistant.auth import auth_manager_from_config
from homeassistant.auth.const import GROUP_ID_ADMIN, GROUP_ID_READ_ONLY
from homeassistant.auth.models import Group
from homeassistant.components.http.server import HomeAssistantHTTP
from homeassistant.config_entries import ConfigEntries, ConfigEntryState
from homeassistant.core import CoreState, HomeAssistant
from homeassistant.helpers import translation
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util
from homeassistant.util import package
from yarl import URL


def _reject_package_install(requirement, **_kwargs):
    raise AssertionError(f"Home Assistant attempted to install {requirement}. Add it to the test lock.")


async def _bind_test_http(server: HomeAssistantHTTP):
    """Bind HA's listener to an ephemeral loopback port, even under xdist."""
    return await server.hass.loop.create_server(
        server._make_protocol, "127.0.0.1", 0, start_serving=False
    )


class OfflineResolver(ThreadedResolver):
    """Use pytest's socket/DNS guard instead of HA's native mDNS resolver."""

    async def real_close(self):
        await self.close()


@pytest.fixture
async def hass(tmp_path_factory, monkeypatch):
    config_dir = tmp_path_factory.mktemp("ha-config")
    instance = HomeAssistant(str(config_dir))
    loop = instance.loop
    timezone = dt_util.get_default_time_zone()
    loop_errors = []
    previous_handler = loop.get_exception_handler()

    def record_loop_error(loop, context):
        loop_errors.append(context.get("exception") or RuntimeError(context["message"]))
        if previous_handler is None:
            loop.default_exception_handler(context)
        else:
            previous_handler(loop, context)

    loop.set_exception_handler(record_loop_error)
    monkeypatch.setattr(package, "install_package", _reject_package_install)
    monkeypatch.setattr(HomeAssistantHTTP, "_async_create_server", _bind_test_http)
    monkeypatch.setattr("homeassistant.components.http.async_get_source_ip", AsyncMock(return_value="127.0.0.1"))
    monkeypatch.setattr("homeassistant.helpers.aiohttp_client._async_make_resolver", lambda _hass: OfflineResolver())
    loader.async_setup(instance)
    instance.config_entries = ConfigEntries(instance, {})
    try:
        assert await bootstrap.async_load_base_functionality(instance)
        instance.auth = await auth_manager_from_config(instance, [], [])
        await translation.async_load_integrations(instance, {"homeassistant"})
        instance.set_state(CoreState.running)
        yield instance
    finally:
        try:
            try:
                await asyncio.gather(
                    *(
                        instance.config_entries.async_unload(entry.entry_id)
                        for entry in instance.config_entries.async_entries()
                        if entry.state is ConfigEntryState.LOADED
                    )
                )
            finally:
                await instance.async_stop(force=True)
        finally:
            loop.set_exception_handler(previous_handler)
            dt_util.set_default_time_zone(timezone)
        if loop_errors:
            raise BaseExceptionGroup("Unhandled Home Assistant loop exceptions", loop_errors)


class StorageFiles:
    """Seed and inspect HA storage documents while HA does the real I/O."""

    def __init__(self, hass):
        self.hass = hass

    def _file(self, key):
        return Path(self.hass.config.path(".storage", key))

    def __contains__(self, key):
        return self._file(key).is_file()

    def __getitem__(self, key):
        return json.loads(self._file(key).read_bytes())

    def __setitem__(self, key, value):
        path = self._file(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(value), encoding="utf-8")


@pytest.fixture
def hass_storage(hass):
    return StorageFiles(hass)


@pytest.fixture
def _http_test_urls():
    return []


class HomeAssistantClient:
    """Send requests to the ephemeral listener started by Home Assistant."""

    def __init__(self, origin, session):
        self.origin = origin
        self.session = session

    def make_url(self, path):
        return self.origin.join(URL(path))

    def get(self, path, **kwargs):
        return self.session.get(self.make_url(path), **kwargs)

    def ws_connect(self, path):
        return self.session.ws_connect(self.make_url(path))


@pytest.fixture
async def _http_client_factory(hass, _http_test_urls):
    async with AsyncExitStack() as sessions:
        async def connect(headers=None):
            http = hass.http
            if http.runner is None:
                await http.start()
            host, port = http._server.sockets[0].getsockname()
            origin = URL.build(scheme="http", host=host, port=port)
            _http_test_urls[:] = [origin]
            session = await sessions.enter_async_context(ClientSession(headers=headers))
            return HomeAssistantClient(origin, session)

        yield connect


@pytest.fixture
async def hass_access_token(hass):
    admin = await hass.auth.async_create_user("Test administrator", group_ids=[GROUP_ID_ADMIN])
    token = await hass.auth.async_create_refresh_token(admin, client_id="http://localhost")
    return hass.auth.async_create_access_token(token)


@pytest.fixture
async def hass_read_only_user(hass, hass_access_token):
    # Create the owner first so HA assigns the read-only user exactly its group.
    return await hass.auth.async_create_user("Test viewer", group_ids=[GROUP_ID_READ_ONLY])


def set_entity_policy(user, policy):
    """Set a test user's policy and let real HA resolve it on the next command."""
    user.groups = [Group(name="Test entity policy", policy=policy)]


@pytest.fixture
async def hass_read_only_access_token(hass, hass_read_only_user):
    token = await hass.auth.async_create_refresh_token(hass_read_only_user, client_id="http://localhost")
    return hass.auth.async_create_access_token(token)


@pytest.fixture
def hass_client_no_auth(_http_client_factory):
    return _http_client_factory


@pytest.fixture
def hass_client(_http_client_factory, hass_access_token):
    async def connect():
        return await _http_client_factory({"Authorization": f"Bearer {hass_access_token}"})

    return connect


@pytest.fixture
async def hass_ws_client(hass, _http_client_factory, hass_access_token):
    sockets = []

    async def connect(instance, access_token=hass_access_token):
        assert instance is hass
        assert await async_setup_component(hass, "websocket_api", {})
        client = await _http_client_factory()
        websocket = await client.ws_connect("/api/websocket")
        sockets.append(websocket)
        assert (await websocket.receive_json(timeout=5))["type"] == "auth_required"
        await websocket.send_json({"type": "auth", "access_token": access_token})
        assert (await websocket.receive_json(timeout=5))["type"] == "auth_ok"
        return websocket

    yield connect

    # Close WebSockets before their client sessions and HA shut down.
    await asyncio.gather(*(websocket.close() for websocket in sockets))


class SourceResponses:
    """Serve canned upstream responses with aiohttp over loopback."""

    def __init__(self):
        self.routes = {}
        self.mock_calls = []
        app = web.Application()
        app.router.add_get("/{route}", self._respond)
        self.server = TestServer(app)

    @property
    def call_count(self):
        return len(self.mock_calls)

    def get(self, url, *, status=200, content=b"", json=None, headers=None, exc=None):
        # Registration matches an endpoint, while recorded requests retain their query.
        url = URL(url).with_query(None)
        self.routes[url] = (status, content, json, headers, exc)

    async def _respond(self, request):
        url = URL(request.match_info["route"])
        status, content, payload, headers, _exc = self.routes[url]
        if payload is not None:
            return web.json_response(payload, status=status, headers=headers)
        return web.Response(status=status, body=content, headers=headers)

    def clear_requests(self):
        self.routes.clear()
        self.mock_calls.clear()


@pytest.fixture
async def aioclient_mock(monkeypatch, _http_test_urls):
    source = SourceResponses()
    original_request = ClientSession._request
    await source.server.start_server()

    async def request(session, method, url, **kwargs):
        url = URL(url)
        if url.absolute and url.origin() in _http_test_urls:
            return await original_request(session, method, url, **kwargs)

        url = url.update_query(kwargs.get("params") or {})
        source.mock_calls.append((method, url, kwargs.get("data"), kwargs.get("headers") or {}))
        endpoint = url.with_query(None)
        if method != "GET" or endpoint not in source.routes:
            raise ClientConnectionError(f"No test HTTP response for {method} {url}")
        *_, exc = source.routes[endpoint]
        if exc is not None:
            raise exc

        path = URL.build(path=f"/{quote(str(endpoint), safe='')}", encoded=True)
        target = source.server.make_url(path).with_query(url.query)
        kwargs.pop("params", None)
        return await original_request(session, method, target, **kwargs)

    monkeypatch.setattr(ClientSession, "_request", request)
    try:
        yield source
    finally:
        await source.server.close()
