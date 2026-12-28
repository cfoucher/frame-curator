"""Upload fault mitigations: chunked D2D socket and upload circuit breaker."""

from __future__ import annotations

import asyncio
import io
import socket
import sys
import threading
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, call, patch

import pytest
from PIL import Image
from samsungtvws.exceptions import ConnectionFailure, ResponseError
from websocket import WebSocketConnectionClosedException, WebSocketTimeoutException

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
        self.select_calls = 0

    def supported(self):
        return True

    def get_artmode(self):
        return "on"

    def available(self):
        return [{"content_id": "MY_OK"}]

    def upload(self, _data, **_kwargs):
        self.upload_calls += 1
        if self.upload_error is not None:
            raise self.upload_error
        return "MY_OK"

    def select_image(self, _content_id, **_kwargs):
        self.select_calls += 1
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


def _client(hass):
    client = api.SamsungFrameClient(hass, "1.2.3.4")
    client.async_track_art = AsyncMock()
    client._fire_art_changed = Mock()
    return client


def _wrapped_websocket_timeout():
    # samsungtvws art._recv_frame raises this from WebSocketTimeoutException.
    err = ConnectionFailure("Websocket Time out: upload acknowledgment missing")
    err.__cause__ = WebSocketTimeoutException("upload acknowledgment missing")
    return err


async def test_upload_does_not_log_success_without_an_id(hass, caplog, monkeypatch):
    art = _UploadArt()
    monkeypatch.setattr(art, "upload", Mock(return_value=None))
    client = _client(hass)
    with (
        caplog.at_level("INFO", logger=api.__name__),
        patch.dict(sys.modules, {"samsungtvws": _fake_samsungtvws(art)}),
    ):
        assert await client.async_upload_image(_jpeg()) is None
    assert "Upload success" not in caplog.text


@pytest.mark.parametrize(
    "upload_error",
    [TimeoutError("upload hung"), WebSocketTimeoutException("upload hung"), _wrapped_websocket_timeout()],
    ids=["socket", "websocket", "sdk-wrapped-websocket"],
)
async def test_upload_timeout_trips_breaker_and_skips_tv_calls_while_paused(hass, upload_error):
    art = _UploadArt(upload_error=upload_error)
    client = _client(hass)
    clock = [1000.0]

    with (
        patch("custom_components.frame_curator.api.monotonic", side_effect=lambda: clock[0]),
        patch.dict(sys.modules, {"samsungtvws": _fake_samsungtvws(art)}),
    ):
        with pytest.raises(api.UploadTimeoutError) as caught:
            await client.async_upload_image(_jpeg())
        assert art.upload_calls == 1
        assert type(caught.value.__cause__) is type(upload_error)
        assert client.uploads_paused is False
        assert client.upload_cooldown_remaining == 0
        assert client.health.causes == set()

        with pytest.raises(api.UploadTimeoutError):
            await client.async_upload_image(_jpeg())
        assert art.upload_calls == 2
        assert client.uploads_paused is True
        assert client.upload_cooldown_remaining == pytest.approx(15 * 60)
        assert client.health.causes == {"upload"}

        with pytest.raises(api.UploadCircuitOpen):
            await client.async_upload_image(_jpeg())
        assert art.upload_calls == 2

        clock[0] += 15 * 60 + 1
        assert client.uploads_paused is False
        assert client.health.causes == {"upload"}
        with pytest.raises(api.UploadTimeoutError):
            await client.async_upload_image(_jpeg())
        assert art.upload_calls == 3
        assert client.upload_cooldown_remaining == pytest.approx(30 * 60)


async def test_upload_cooldown_caps_at_six_hours(hass):
    art = _UploadArt(upload_error=TimeoutError("upload hung"))
    client = _client(hass)
    clock = [1000.0]
    data = _jpeg()

    with (
        patch("custom_components.frame_curator.api.monotonic", side_effect=lambda: clock[0]),
        patch.dict(sys.modules, {"samsungtvws": _fake_samsungtvws(art)}),
    ):
        for attempt, delay in enumerate((0, 900, 1800, 3600, 7200, 14400, 21600, 21600), start=1):
            with pytest.raises(api.UploadTimeoutError):
                await client.async_upload_image(data)
            assert art.upload_calls == attempt
            assert client.upload_cooldown_remaining == delay
            clock[0] += delay


async def test_queued_upload_does_not_transfer_when_previous_upload_opens_breaker(hass, monkeypatch):
    art = _UploadArt(upload_error=TimeoutError("upload hung"))
    client = _client(hass)
    data = _jpeg()
    loop = asyncio.get_running_loop()
    started = asyncio.Event()
    queued = asyncio.Event()
    release = threading.Event()
    upload = art.upload
    acquire = client._art_lock.acquire

    def blocking_upload(*args, **kwargs):
        loop.call_soon_threadsafe(started.set)
        if not release.wait(timeout=5):
            raise AssertionError("test did not release the active upload")
        return upload(*args, **kwargs)

    async def signal_queued_upload():
        if client._art_lock.locked():
            queued.set()
        return await acquire()

    with patch.dict(sys.modules, {"samsungtvws": _fake_samsungtvws(art)}):
        with pytest.raises(api.UploadTimeoutError):
            await client.async_upload_image(data)
        assert client.uploads_paused is False

        monkeypatch.setattr(art, "upload", blocking_upload)
        monkeypatch.setattr(client._art_lock, "acquire", signal_queued_upload)
        async with asyncio.TaskGroup() as tasks:
            active = tasks.create_task(_upload_outcome(client, data))
            try:
                await asyncio.wait_for(started.wait(), timeout=3)
                pending = tasks.create_task(_upload_outcome(client, data))
                await asyncio.wait_for(queued.wait(), timeout=3)
            finally:
                release.set()

    assert isinstance(active.result(), api.UploadTimeoutError)
    assert isinstance(pending.result(), api.UploadCircuitOpen)
    assert art.upload_calls == 2


async def _upload_outcome(client, data):
    try:
        return await client.async_upload_image(data)
    except (api.UploadTimeoutError, api.UploadCircuitOpen, api.TvOperationAborted) as err:
        return err


async def test_upload_success_resets_breaker(hass):
    art = _UploadArt()
    client = _client(hass)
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


async def test_upload_retries_connection_failure_without_timeout(hass, monkeypatch):
    art = _UploadArt()
    client = _client(hass)
    upload = art.upload

    def fail_first_upload(*args, **kwargs):
        if art.upload_calls < 2:
            art.upload_calls += 1
            raise ConnectionFailure("Art channel failed to open")
        return upload(*args, **kwargs)

    monkeypatch.setattr(art, "upload", fail_first_upload)
    with patch.dict(sys.modules, {"samsungtvws": _fake_samsungtvws(art)}):
        assert await client.async_upload_image(_jpeg(), select=False) == "MY_OK"

    assert art.upload_calls == 3
    assert client.uploads_paused is False
    assert client.health.causes == set()


async def test_only_terminal_upload_failures_count(hass, monkeypatch):
    art = _UploadArt(upload_error=ConnectionFailure("Art channel failed to open"))
    client = _client(hass)
    other_client = api.SamsungFrameClient(hass, "1.2.3.5")
    data = _jpeg()
    sleep = AsyncMock()
    monkeypatch.setattr(api.asyncio, "sleep", sleep)

    with patch.dict(sys.modules, {"samsungtvws": _fake_samsungtvws(art)}):
        with pytest.raises(ConnectionFailure):
            await client.async_upload_image(data, select=False)
        assert art.upload_calls == 5
        assert sleep.await_args_list == [
            call(0.3), call(0.75), call(0.3), call(1.5), call(0.3), call(2.5),
            call(0.3), call(4.0), call(0.3),
        ]
        assert client.health.causes == set()

        with pytest.raises(ConnectionFailure):
            await client.async_upload_image(data, select=False)
        assert art.upload_calls == 10
        assert client.health.causes == {"upload"}
        assert other_client.health.causes == set()


@pytest.mark.parametrize(
    ("error", "attempts"),
    [(ConnectionFailure("Art channel refused"), 5), (ConnectionRefusedError("refused"), 1)],
    ids=["sdk", "socket"],
)
async def test_terminal_upload_connection_failures_open_art_incident(hass, monkeypatch, error, attempts):
    art = _UploadArt(upload_error=error)
    client = _client(hass)
    seconds = 0
    client.health = api.FrameHealth(monotonic=lambda: seconds)
    monkeypatch.setattr(api.asyncio, "sleep", AsyncMock())
    # Track calls as well as the open incident: the health timer coalesces
    # same-timestamp failures, so the cause alone cannot detect overcounting.
    command = Mock(wraps=client.health.command)
    monkeypatch.setattr(client.health, "command", command)
    data = _jpeg()

    with patch.dict(sys.modules, {"samsungtvws": _fake_samsungtvws(art)}):
        client.health.power(True)
        with pytest.raises(type(error)):
            await client.async_upload_image(data, select=False)
        assert art.upload_calls == attempts
        assert client.health.causes == set()

        for elapsed in range(30, 901, 30):
            seconds = elapsed
            client.health.power(True)
        with pytest.raises(type(error)):
            await client.async_upload_image(data, select=False)
        assert art.upload_calls == attempts * 2
        assert client.health.causes == {"art_connection", "upload"}
        assert command.call_args_list == [call("art", False)] * 2


async def test_unverified_storage_response_is_generic_upload_failure(hass):
    art = _UploadArt(upload_error=ResponseError("storage full"))
    client = _client(hass)

    with patch.dict(sys.modules, {"samsungtvws": _fake_samsungtvws(art)}):
        for _ in range(2):
            with pytest.raises(ResponseError):
                await client.async_upload_image(_jpeg(), select=False)
    assert client.health.causes == {"upload"}


async def test_art_recovery_requires_upload_acknowledgement(hass, monkeypatch):
    art = _UploadArt(upload_error=_wrapped_websocket_timeout())
    client = _client(hass)
    seconds = 0
    client.health = api.FrameHealth(monotonic=lambda: seconds)
    monkeypatch.setattr(api, "monotonic", lambda: seconds)
    monkeypatch.setattr(art, "get_brightness", Mock(side_effect=ConnectionError("socket dropped")), raising=False)
    monkeypatch.setattr(api.asyncio, "sleep", AsyncMock())

    with patch.dict(sys.modules, {"samsungtvws": _fake_samsungtvws(art)}):
        client.health.power(True)
        assert await client.async_get_brightness() is None
        for elapsed in range(30, 901, 30):
            seconds = elapsed
            client.health.power(True)
        for _ in range(2):
            with pytest.raises(api.UploadTimeoutError):
                await client.async_upload_image(_jpeg(), select=False)
        assert client.health.causes == {"upload"}
        assert art.upload_calls == 2
        assert art.select_calls == 0
        assert await client.async_get_brightness() is None
        assert client.health.causes == {"art_connection", "upload"}

        seconds += 900
        with pytest.raises(api.UploadTimeoutError):
            await client.async_upload_image(_jpeg(), select=False)
        assert client.health.causes == {"art_connection", "upload"}

        seconds += 1800
        art.upload_error = None
        assert await client.async_upload_image(_jpeg(), select=False) == "MY_OK"
        assert client.health.causes == set()
        assert art.upload_calls == 4
        assert art.select_calls == 0


@pytest.mark.parametrize(
    "select_error",
    [TimeoutError("selection hung"), _wrapped_websocket_timeout()],
    ids=["socket", "sdk-wrapped-websocket"],
)
async def test_selection_timeout_does_not_trip_upload_breaker(hass, select_error):
    art = _UploadArt(select_error=select_error)
    client = _client(hass)
    on_selected = AsyncMock()
    data = _jpeg()

    with patch.dict(sys.modules, {"samsungtvws": _fake_samsungtvws(art)}):
        client.health.upload("failed")
        client.health.upload("failed")
        assert client.health.causes == {"upload"}
        assert await client.async_upload_image(data, on_selected=on_selected) == "MY_OK"
        assert art.upload_calls == 1
        assert art.select_calls == 1
        on_selected.assert_not_awaited()
        client.async_track_art.assert_awaited_once()
        assert client.health.causes == set()

        art.upload_error = TimeoutError("upload hung")
        with pytest.raises(api.UploadTimeoutError):
            await client.async_upload_image(data)
        assert client.uploads_paused is False


@pytest.mark.parametrize("stage", ["callback", "select-track", "prefetch-track"])
@pytest.mark.parametrize("error_type", [TimeoutError, ConnectionFailure])
async def test_post_upload_error_does_not_retry_or_count_as_timeout(hass, stage, error_type):
    art = _UploadArt()
    client = _client(hass)
    data = _jpeg()
    error = error_type("post-upload failure")
    on_selected = AsyncMock(side_effect=error) if stage == "callback" else None
    if stage != "callback":
        client.async_track_art.side_effect = error

    with patch.dict(sys.modules, {"samsungtvws": _fake_samsungtvws(art)}):
        with pytest.raises(error_type) as caught:
            await client.async_upload_image(
                data, select=stage != "prefetch-track", on_selected=on_selected
            )
        assert art.upload_calls == 1
        assert caught.value is error

        art.upload_error = TimeoutError("upload hung")
        with pytest.raises(api.UploadTimeoutError):
            await client.async_upload_image(data)
        assert client.uploads_paused is False


async def test_aborted_upload_does_not_count_as_timeout(hass):
    art = _UploadArt(upload_error=api.TvOperationAborted("connection reset"))
    client = _client(hass)
    data = _jpeg()

    with patch.dict(sys.modules, {"samsungtvws": _fake_samsungtvws(art)}):
        with pytest.raises(api.TvOperationAborted):
            await client.async_upload_image(data)
        assert art.upload_calls == 1
        assert client.health.causes == set()

        art.upload_error = TimeoutError("upload hung")
        with pytest.raises(api.UploadTimeoutError):
            await client.async_upload_image(data)
        assert client.uploads_paused is False


async def test_upload_does_not_start_if_the_prime_operation_was_aborted(hass):
    art = _UploadArt()
    client = _client(hass)
    abort = api.TvOperationAborted("connection reset")
    with (
        patch.dict(sys.modules, {"samsungtvws": _fake_samsungtvws(art)}),
        patch.object(client, "_async_run_blocking_contained", side_effect=abort) as run,
        pytest.raises(api.TvOperationAborted) as caught,
    ):
        await client.async_upload_image(_jpeg())

    assert caught.value is abort
    assert run.await_count == 1
    assert art.upload_calls == 0


async def test_cancelled_upload_does_not_change_health(hass, monkeypatch):
    art = _UploadArt(upload_error=ResponseError("no acknowledgement"))
    client = _client(hass)
    client.health.upload("failed")
    loop = asyncio.get_running_loop()
    started = asyncio.Event()
    release = threading.Event()
    upload = art.upload

    def blocking_upload(*args, **kwargs):
        loop.call_soon_threadsafe(started.set)
        if not release.wait(timeout=5):
            raise AssertionError("test did not release the active upload")
        return upload(*args, **kwargs)

    monkeypatch.setattr(art, "upload", blocking_upload)
    with patch.dict(sys.modules, {"samsungtvws": _fake_samsungtvws(art)}):
        task = asyncio.create_task(client.async_upload_image(_jpeg()))
        try:
            await asyncio.wait_for(started.wait(), 3)
        finally:
            task.cancel()
            release.set()
            with pytest.raises(asyncio.CancelledError):
                await task
        assert art.upload_calls == 1
        assert client.health.causes == set()
        with pytest.raises(ResponseError):
            await client.async_upload_image(_jpeg())
    assert art.upload_calls == 2
    assert client.health.causes == {"upload"}


async def test_upload_worker_timeout_during_reset_does_not_count(hass, monkeypatch):
    art = _UploadArt(upload_error=TimeoutError("upload interrupted"))
    client = _client(hass)
    data = _jpeg()
    started = asyncio.Event()
    wait_worker = client._wait_worker
    gated = True

    async def finish_worker_after_reset(worker, giveup, timeout):
        nonlocal gated
        if gated and timeout == 120:
            gated = False
            started.set()
            await asyncio.wait_for(giveup.wait(), timeout=3)
            await asyncio.wait({worker}, timeout=3)
            return worker.done()
        return await wait_worker(worker, giveup, timeout)

    monkeypatch.setattr(client, "_wait_worker", finish_worker_after_reset)
    with patch.dict(sys.modules, {"samsungtvws": _fake_samsungtvws(art)}):
        async with asyncio.TaskGroup() as tasks:
            active = tasks.create_task(_upload_outcome(client, data))
            await asyncio.wait_for(started.wait(), timeout=3)
            assert await client.async_reset_connection()

        assert isinstance(active.result(), api.TvOperationAborted)
        art.upload_error = TimeoutError("upload hung")
        with pytest.raises(api.UploadTimeoutError):
            await client.async_upload_image(data)
        assert client.uploads_paused is False


@pytest.mark.parametrize(
    "error",
    [
        ConnectionRefusedError("refused"),
        WebSocketTimeoutException("selection hung"),
        WebSocketConnectionClosedException("closed"),
        _wrapped_websocket_timeout(),
    ],
    ids=["os", "ws-timeout", "ws-closed", "sdk-connection-failure"],
)
async def test_select_content_propagates_transport_error(hass, error):
    art = _UploadArt(select_error=error)
    client = _client(hass)

    with patch.dict(sys.modules, {"samsungtvws": _fake_samsungtvws(art)}):
        with pytest.raises(type(error)) as caught:
            await client.async_select_content("MY_OK")

    assert caught.value is error
    assert art.select_calls == 1
    client.async_track_art.assert_not_awaited()


async def test_select_content_returns_false_for_rejected_selection(hass):
    art = _UploadArt(select_error=ResponseError("TV rejected selection"))
    client = _client(hass)

    with patch.dict(sys.modules, {"samsungtvws": _fake_samsungtvws(art)}):
        assert await client.async_select_content("MY_OK") is False
    assert art.select_calls == 1
    client.async_track_art.assert_not_awaited()
