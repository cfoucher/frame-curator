"""Upload fault mitigations: chunked D2D socket and upload circuit breaker."""

from __future__ import annotations

import io
import socket
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import pytest
from PIL import Image

from custom_components.frame_curator import api


class _FakeSocket:
    def __init__(self):
        self.sends: list[bytes] = []
        self.shutdowns: list[int] = []
        self.closed = 0

    def sendall(self, data: bytes) -> None:
        self.sends.append(bytes(data))

    def shutdown(self, how: int) -> None:
        self.shutdowns.append(how)

    def close(self) -> None:
        self.closed += 1


class _FakeArt:
    def __init__(self, sock):
        self.sock = sock
        self.opened = 0

    def _open_d2d_socket(self, _conn_info):
        self.opened += 1
        return self.sock


def test_chunked_socket_splits_large_writes_and_half_closes():
    inner = _FakeSocket()
    sock = api._ChunkedSocket(inner, chunk_size=4, close_grace=0)
    sock.sendall(b"abcdefghij")
    assert inner.sends == [b"abcd", b"efgh", b"ij"]
    sock.close()
    assert inner.shutdowns == [socket.SHUT_WR]
    assert inner.closed == 1
    sock.close()
    assert inner.shutdowns == [socket.SHUT_WR]
    assert inner.closed == 1


def test_chunked_socket_sends_small_payload_in_one_chunk():
    inner = _FakeSocket()
    sock = api._ChunkedSocket(inner, chunk_size=api.UPLOAD_CHUNK_BYTES, close_grace=0)
    sock.sendall(b"small")
    assert inner.sends == [b"small"]


def test_wrap_upload_socket_wraps_the_art_open_socket():
    inner = _FakeSocket()
    art = _FakeArt(inner)
    api._wrap_upload_socket(art)
    sock = art._open_d2d_socket({})
    assert isinstance(sock, api._ChunkedSocket)
    payload = b"x" * (api.UPLOAD_CHUNK_BYTES + 1)
    sock.sendall(payload)
    assert b"".join(inner.sends) == payload
    assert [len(part) for part in inner.sends] == [api.UPLOAD_CHUNK_BYTES, 1]
    sock.close()
    assert inner.closed == 1


def _jpeg() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (64, 36), "navy").save(buf, "JPEG")
    return buf.getvalue()


class _UploadArt:
    def __init__(self, *, upload_error=None, select_error=None):
        self.upload_error = upload_error
        self.select_error = select_error
        self.upload_calls = 0

    def supported(self):
        return True

    def get_artmode(self):
        return "on"

    def upload(self, _data, **_kwargs):
        self.upload_calls += 1
        if self.upload_error is not None:
            raise self.upload_error
        return "MY_OK"

    def select_image(self, _content_id, **_kwargs):
        if self.select_error is not None:
            raise self.select_error
        return None

    def change_matte(self, *_args, **_kwargs):
        return None

    def close(self):
        return None


class _FakeTV:
    token = "token"

    def __init__(self, *_args, **_kwargs):
        self.art_obj = _FakeTV.current_art

    def art(self):
        return self.art_obj

    def close(self):
        return None


def _fake_samsungtvws(art):
    _FakeTV.current_art = art
    return SimpleNamespace(SamsungTVWS=_FakeTV)


def _client_with_art(hass, art):
    client = api.SamsungFrameClient(hass, "1.2.3.4")
    client.async_track_art = AsyncMock()
    client._fire_art_changed = Mock()
    return client


async def test_upload_timeout_trips_breaker_and_skips_tv_calls_while_paused(hass):
    art = _UploadArt(upload_error=TimeoutError("upload hung"))
    client = _client_with_art(hass, art)
    clock = [1000.0]

    with (
        patch("custom_components.frame_curator.api.monotonic", side_effect=lambda: clock[0]),
        patch.dict(sys.modules, {"samsungtvws": _fake_samsungtvws(art)}),
    ):
        with pytest.raises(api.UploadTimeoutError):
            await client.async_upload_image(_jpeg())
        assert client.uploads_paused is False
        assert client.upload_cooldown_remaining == 0

        with pytest.raises(api.UploadTimeoutError):
            await client.async_upload_image(_jpeg())
        assert art.upload_calls == 2
        assert client.uploads_paused is True
        assert client.upload_cooldown_remaining == pytest.approx(15 * 60)

        with pytest.raises(api.UploadCircuitOpen):
            await client.async_upload_image(_jpeg())
        assert art.upload_calls == 2

        clock[0] += 15 * 60 + 1
        assert client.uploads_paused is False
        with pytest.raises(api.UploadTimeoutError):
            await client.async_upload_image(_jpeg())
        assert art.upload_calls == 3
        assert client.upload_cooldown_remaining == pytest.approx(30 * 60)


async def test_upload_success_resets_breaker(hass):
    art = _UploadArt()
    client = _client_with_art(hass, art)
    clock = [1000.0]

    with (
        patch("custom_components.frame_curator.api.monotonic", side_effect=lambda: clock[0]),
        patch.dict(sys.modules, {"samsungtvws": _fake_samsungtvws(art)}),
    ):
        # One timeout, then a successful upload resets the failure count.
        art.upload_error = TimeoutError("upload hung")
        with pytest.raises(api.UploadTimeoutError):
            await client.async_upload_image(_jpeg())

        art.upload_error = None
        assert await client.async_upload_image(_jpeg(), select=False) == "MY_OK"
        assert client.uploads_paused is False

        # The next timeout is the first failure again, so it stays closed.
        art.upload_error = TimeoutError("upload hung")
        with pytest.raises(api.UploadTimeoutError):
            await client.async_upload_image(_jpeg())
        assert client.uploads_paused is False


async def test_selection_timeout_does_not_trip_upload_breaker(hass):
    art = _UploadArt(select_error=TimeoutError("selection hung"))
    client = _client_with_art(hass, art)
    clock = [1000.0]

    with (
        patch("custom_components.frame_curator.api.monotonic", side_effect=lambda: clock[0]),
        patch.dict(sys.modules, {"samsungtvws": _fake_samsungtvws(art)}),
    ):
        assert await client.async_upload_image(_jpeg()) == "MY_OK"
        assert client.uploads_paused is False
        assert art.upload_calls == 1
