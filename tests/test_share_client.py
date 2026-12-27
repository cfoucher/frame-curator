"""Tests for the share API client used by every box."""

from __future__ import annotations

import asyncio
from unittest.mock import patch

import aiohttp
import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from custom_components.frame_curator.share_client import (
    ShareClient,
    SourceError,
)

BASE = "https://frameart.example.test"
PREFIX = f"{BASE}/api/frame_curator/share"
KEY = "s3cret-client-key-value"


def _client(hass, base: str = BASE) -> ShareClient:
    return ShareClient(async_get_clientsession(hass), base, KEY)


async def test_fetch_changes_304_returns_none(hass, aioclient_mock):
    aioclient_mock.get(f"{PREFIX}/library", status=304, headers={"ETag": '"e-5"'})

    result = await _client(hass).fetch_changes(5, "e", '"e-5"')

    assert result is None
    _method, url, _data, headers = aioclient_mock.mock_calls[0]
    assert url.query["since"] == "5"
    assert url.query["epoch"] == "e"
    assert headers["If-None-Match"] == '"e-5"'
    assert headers["Authorization"] == f"Bearer {KEY}"


async def test_401_raises_source_error(hass, aioclient_mock):
    aioclient_mock.get(f"{PREFIX}/library", status=401)

    with pytest.raises(SourceError) as info:
        await _client(hass).fetch_changes(None, None, None)

    assert info.value.status == 401
    assert KEY not in str(info.value)
    assert KEY not in repr(info.value)


async def test_fetch_changes_returns_body_with_etag(hass, aioclient_mock):
    body = {"epoch": "e", "revision": 7, "rows": [], "deleted": [], "full": True}
    aioclient_mock.get(f"{PREFIX}/library", json=body, headers={"ETag": '"e-7"'})

    result = await _client(hass, BASE + "/").fetch_changes(None, None, None)

    assert result == {**body, "etag": '"e-7"'}
    _method, url, _data, headers = aioclient_mock.mock_calls[0]
    assert "since" not in url.query
    assert "epoch" not in url.query
    assert "If-None-Match" not in headers


async def test_fetch_changes_non_object_body_raises(hass, aioclient_mock):
    aioclient_mock.get(f"{PREFIX}/library", json=[1, 2])

    with pytest.raises(SourceError) as info:
        await _client(hass).fetch_changes(None, None, None)
    assert info.value.status is None


@pytest.mark.parametrize(
    "exc", [TimeoutError(), aiohttp.ClientConnectionError("refused")]
)
async def test_transport_errors_raise_source_error_without_status(
    hass, aioclient_mock, exc
):
    aioclient_mock.get(f"{PREFIX}/library", exc=exc)

    with pytest.raises(SourceError) as info:
        await _client(hass).fetch_changes(1, "e", None)

    assert info.value.status is None
    assert info.value.__cause__ is exc
    assert KEY not in str(info.value)


async def test_download_streams_to_dest_and_quotes_name(
    hass, aioclient_mock, tmp_path
):
    payload = b"x" * 300_000
    aioclient_mock.get(f"{PREFIX}/image/a%20b%23c.jpg", content=payload)
    dest = tmp_path / "out.part"

    written = await _client(hass).download("image", "a b#c.jpg", dest)

    assert written == len(payload)
    assert dest.read_bytes() == payload
    _method, url, _data, headers = aioclient_mock.mock_calls[0]
    assert url.raw_path.endswith("/image/a%20b%23c.jpg")
    assert headers["Authorization"] == f"Bearer {KEY}"


async def test_image_requests_use_connect_and_read_timeouts(hass, aioclient_mock, tmp_path):
    aioclient_mock.get(f"{PREFIX}/image/a.jpg", content=b"abc")
    session = async_get_clientsession(hass)
    with patch.object(session, "get", wraps=session.get) as get:
        await _client(hass).download("image", "a.jpg", tmp_path / "a.jpg")
    timeout = get.call_args.kwargs["timeout"]
    assert timeout.total is None
    assert timeout.sock_connect > 0
    assert timeout.sock_read > 0


async def test_on_demand_image_without_size_can_download_past_one_minute(
    hass, aioclient_mock, tmp_path, monkeypatch,
):
    aioclient_mock.get(f"{PREFIX}/image/a.jpg", content=b"abcd")
    loop = asyncio.get_running_loop()
    real_time = loop.time
    elapsed = 0

    async def read_chunks(_reader, _chunk_size):
        nonlocal elapsed
        for chunk in (b"a", b"b", b"c"):
            yield chunk
            elapsed += 25
            await asyncio.sleep(0)
            await asyncio.sleep(0)
        yield b"d"

    monkeypatch.setattr(loop, "time", lambda: real_time() + elapsed)
    monkeypatch.setattr(aiohttp.StreamReader, "iter_chunked", read_chunks)
    dest = tmp_path / "a.jpg"

    assert await _client(hass).download("image", "a.jpg", dest) == 4
    assert dest.read_bytes() == b"abcd"


@pytest.mark.parametrize("operation", ["library", "stream", "download"])
async def test_share_redirect_does_not_forward_authorization(
    hass, aioclient_mock, tmp_path, operation,
):
    authorization_present = []

    async def endpoint(request):
        authorization_present.append("Authorization" in request.headers)
        return web.json_response({"ok": True})

    app = web.Application()
    app.router.add_get("/", endpoint)
    async with TestServer(app) as other_origin:
        path = "library" if operation == "library" else "image/a.jpg"
        aioclient_mock.get(
            f"{PREFIX}/{path}", status=302, headers={"Location": str(other_origin.make_url("/"))},
        )
        client = ShareClient(async_get_clientsession(hass), BASE, "unused-fixture-value")
        if operation == "library":
            assert (await client.fetch_changes(None, None, None))["ok"]
        elif operation == "stream":
            async with client.stream("image", "a.jpg") as response:
                assert (await response.json())["ok"]
        else:
            await client.download("image", "a.jpg", tmp_path / "a.jpg")
    assert authorization_present == [False]


async def test_download_non_200_raises_and_writes_nothing(
    hass, aioclient_mock, tmp_path
):
    aioclient_mock.get(f"{PREFIX}/thumb/a.jpg", status=404)
    dest = tmp_path / "a.jpg.part"

    with pytest.raises(SourceError) as info:
        await _client(hass).download("thumb", "a.jpg", dest)

    assert info.value.status == 404
    assert not dest.exists()


async def test_download_over_max_bytes_raises(hass, aioclient_mock, tmp_path):
    aioclient_mock.get(f"{PREFIX}/image/a.jpg", content=b"x" * 100)

    with pytest.raises(SourceError):
        await _client(hass).download("image", "a.jpg", tmp_path / "p", max_bytes=10)


async def test_stream_yields_the_open_response(hass, aioclient_mock):
    aioclient_mock.get(
        f"{PREFIX}/image/a%20b.jpg", content=b"abc", headers={"Content-Type": "image/jpeg"}
    )

    async with _client(hass).stream("image", "a b.jpg") as resp:
        body = b"".join([chunk async for chunk in resp.content.iter_chunked(2)])
        assert resp.headers["Content-Type"] == "image/jpeg"

    assert body == b"abc"
    _method, _url, _data, headers = aioclient_mock.mock_calls[0]
    assert headers["Authorization"] == f"Bearer {KEY}"


async def test_stream_errors_raise_source_error(hass, aioclient_mock):
    aioclient_mock.get(f"{PREFIX}/image/gone.jpg", status=404)
    aioclient_mock.get(f"{PREFIX}/image/down.jpg", exc=aiohttp.ClientConnectionError())

    with pytest.raises(SourceError) as info:
        async with _client(hass).stream("image", "gone.jpg"):
            pass
    assert info.value.status == 404
    with pytest.raises(SourceError) as info:
        async with _client(hass).stream("image", "down.jpg"):
            pass
    assert info.value.status is None
    with pytest.raises(ValueError):
        async with _client(hass).stream("library", "a.jpg"):  # type: ignore[arg-type]
            pass


async def test_download_rejects_unknown_kind(hass, aioclient_mock, tmp_path):
    with pytest.raises(ValueError):
        await _client(hass).download("library", "a.jpg", tmp_path / "p")  # type: ignore[arg-type]


# --- the minimum client version ---------------------------------------------

MIN_HEADER = "X-Frame-Curator-Min-Client"
EMPTY = {"epoch": "e", "revision": 7, "rows": [], "deleted": [], "full": True}


def _answer(aioclient_mock, status: int = 200, minimum: str | None = None) -> None:
    """Script the next ``/library`` replies."""
    headers = {"ETag": '"e-7"'}
    if minimum is not None:
        headers[MIN_HEADER] = minimum
    aioclient_mock.clear_requests()
    aioclient_mock.get(
        f"{PREFIX}/library", status=status, headers=headers, **({"json": EMPTY} if status == 200 else {}),
    )


async def _knowing(hass, aioclient_mock) -> ShareClient:
    """A client that has read 4.9.0."""
    client = _client(hass)
    _answer(aioclient_mock, minimum="4.9.0")
    await client.fetch_changes(None, None, None)
    assert client.min_client_version == "4.9.0"
    return client


async def test_client_reads_header_on_200_and_304(hass, aioclient_mock):
    for status in (200, 304):
        client = _client(hass)
        assert client.min_client_version is None
        _answer(aioclient_mock, status, "4.9.0")

        await client.fetch_changes(7, "e", '"e-7"')

        assert client.min_client_version == "4.9.0", status


@pytest.mark.parametrize("status", [200, 304])
async def test_client_without_header_reads_none(hass, aioclient_mock, status):
    client = await _knowing(hass, aioclient_mock)
    _answer(aioclient_mock, status)

    await client.fetch_changes(7, "e", '"e-7"')

    assert client.min_client_version is None


# No version has such a number, and Python refuses to read one of thousands of digits.
TOO_LONG = ["100000.0.0", "4.100000.0", "4.9.100000", "9" * 5000 + ".0.0"]


@pytest.mark.parametrize(
    "value", ["new", "", "4.9", "v4.9.0", "4.9.0b1", "4.9.0.1", *TOO_LONG],
    ids=["new", "empty", "two-parts", "v", "beta", "four-parts", "major", "minor", "patch", "huge"],
)
async def test_client_ignores_malformed_header(hass, aioclient_mock, value):
    client = await _knowing(hass, aioclient_mock)
    _answer(aioclient_mock, minimum=value)

    await client.fetch_changes(None, None, None)

    assert client.min_client_version is None


@pytest.mark.parametrize(
    "reply",
    [{"status": 401}, {"status": 503}, {"exc": TimeoutError()}],
    ids=["refused", "unavailable", "timeout"],
)
async def test_client_keeps_the_version_without_an_answer(hass, aioclient_mock, reply):
    client = await _knowing(hass, aioclient_mock)
    aioclient_mock.clear_requests()
    aioclient_mock.get(f"{PREFIX}/library", **reply)

    with pytest.raises(SourceError):
        await client.fetch_changes(None, None, None)

    assert client.min_client_version == "4.9.0"


@pytest.mark.parametrize("body", [{"content": b"<html>"}, {"json": [1, 2]}], ids=["not-json", "not-a-dict"])
@pytest.mark.parametrize("minimum", ["5.0.0", None])
async def test_client_reads_the_header_before_the_body(hass, aioclient_mock, body, minimum):
    client = await _knowing(hass, aioclient_mock)
    aioclient_mock.clear_requests()
    headers = {MIN_HEADER: minimum} if minimum else {}
    aioclient_mock.get(f"{PREFIX}/library", headers=headers, **body)

    with pytest.raises(SourceError):
        await client.fetch_changes(None, None, None)

    assert client.min_client_version == minimum


async def test_client_reads_five_digits_in_each_part(hass, aioclient_mock):
    client = _client(hass)
    _answer(aioclient_mock, minimum="99999.99999.99999")

    await client.fetch_changes(None, None, None)

    assert client.min_client_version == "99999.99999.99999"
