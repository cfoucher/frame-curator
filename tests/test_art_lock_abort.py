"""A timed-out TV worker cannot hold the Art lock forever (2.0.2).

Live: a preview ``get_thumbnail`` blocked inside the SDK past every per-read
deadline, and ``_async_run_blocking_contained`` waited for it while holding
``_art_lock``, so every later TV call (status poll, brightness, tick) hung.
"""

from __future__ import annotations

import asyncio
import socket
import sys
import threading
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from homeassistant.exceptions import HomeAssistantError

from custom_components.frame_curator import api as api_module
from custom_components.frame_curator import async_unload_entry, button, number, select, switch
from custom_components.frame_curator.api import SamsungFrameClient
from custom_components.frame_curator.const import DOMAIN
from custom_components.frame_curator.runtime import SamsungFrameRuntimeData
from tests.ha_helpers import MockConfigEntry


class _BlockingConnection:
    """A websocket stand-in whose ``sock`` is a real, silent socket."""

    def __init__(self, sock):
        self.sock = sock

    def close(self):
        try:
            self.sock.close()
        except OSError:
            pass


def _fake_sdk(state):
    """samsungtvws stand-in: get_thumbnail blocks in recv until the socket is shut."""

    class FakeArt:
        def __init__(self):
            self.ours, self.theirs = socket.socketpair()
            state["pairs"].append((self.ours, self.theirs))
            self.connection = _BlockingConnection(self.ours)

        def get_current(self):
            return {"content_id": "MY_F0049"}

        def get_thumbnail(self, content_id):
            state["thumbnail_started"].set()
            # No timeout and no SDK hook: only closing the socket ends this.
            data = self.connection.sock.recv(1)
            state["thumbnail_ended"] = data
            return data or None

        def set_brightness(self, value):
            state["brightness"].append(value)
            return True

        def close(self):
            self.connection.close()

    class FakeTV:
        token = None

        def __init__(self, *_args, **_kwargs):
            self._art = FakeArt()

        def art(self):
            return self._art

        def close(self):
            return None

    return SimpleNamespace(SamsungTVWS=FakeTV)


async def _art_call(client, fn, timeout=None, name="art stuck"):
    """Like ``_async_art``: one contained TV call under the Art lock; None on failure."""
    async with client._art_lock:
        try:
            return await client._async_run_blocking_contained(
                fn, timeout or api_module.ART_OPERATION_TIMEOUT_SECONDS, name=name
            )
        except Exception:  # noqa: BLE001
            return None


def _cleanup(state):
    for ours, theirs in state["pairs"]:
        for sock in (ours, theirs):
            try:
                sock.close()
            except OSError:
                pass


async def test_hung_thumbnail_is_aborted_and_releases_the_art_lock(hass):
    state = {"pairs": [], "thumbnail_started": threading.Event(), "brightness": []}
    client = SamsungFrameClient(hass, "frame.local")
    try:
        with (
            patch.dict(sys.modules, {"samsungtvws": _fake_sdk(state)}),
            patch.object(api_module, "ART_OPERATION_TIMEOUT_SECONDS", 0.3),
        ):
            preview = await asyncio.wait_for(client.async_get_current_art(), timeout=5)
            assert preview["content_id"] == "MY_F0049"
            assert preview["image"] is None
            assert state["thumbnail_started"].is_set()
            # The abort shut the socket, so the blocked recv returned.
            assert state["thumbnail_ended"] == b""
            assert not client._art_lock.locked()

            await asyncio.wait_for(client.async_set_brightness(4), timeout=5)
            assert state["brightness"] == ["4"]
    finally:
        _cleanup(state)


async def test_unabortable_worker_releases_the_lock_after_a_bounded_drain(hass, caplog):
    """A worker that ignores the abort still cannot hold the lock forever."""
    release = threading.Event()
    client = SamsungFrameClient(hass, "frame.local")

    def stuck():
        release.wait(timeout=10)
        return "late"

    try:
        with patch.object(api_module, "ABORT_DRAIN_SECONDS", 0.2):
            async with client._art_lock:
                try:
                    await asyncio.wait_for(
                        client._async_run_blocking_contained(stuck, 0.1), timeout=5
                    )
                except TimeoutError:
                    pass
                else:
                    raise AssertionError("the operation must time out")
        assert not client._art_lock.locked()
        assert "did not stop" in caplog.text
    finally:
        release.set()


async def test_finished_worker_is_still_drained_before_the_lock_is_released(hass):
    """A slow worker that ends after the abort keeps the no-overlap guarantee."""
    events = []
    client = SamsungFrameClient(hass, "frame.local")

    def slow():
        events.append("start")
        threading.Event().wait(0.3)
        events.append("end")

    async with client._art_lock:
        try:
            await client._async_run_blocking_contained(slow, 0.05)
        except TimeoutError:
            events.append("timeout-raised")
    assert events == ["start", "end", "timeout-raised"]


async def test_cap_fires_then_the_next_operation_succeeds(hass, caplog):
    """A worker past timeout + drain is abandoned; the lock is free; its late result is discarded."""
    release = threading.Event()
    client = SamsungFrameClient(hass, "frame.local")
    results = []

    def stuck():
        release.wait(timeout=10)
        results.append("late")
        return "late"

    try:
        with (
            patch.object(api_module, "ABORT_DRAIN_SECONDS", 0.2),
            patch.object(api_module, "ART_OPERATION_TIMEOUT_SECONDS", 0.1),
        ):
            first = await asyncio.wait_for(_art_call(client, stuck), timeout=5)
            assert first is None  # _async_art turns the timeout into None
            assert not client._art_lock.locked()
            assert "art stuck" in caplog.text and "did not stop" in caplog.text
            second = await asyncio.wait_for(_art_call(client, lambda: "fresh"), timeout=5)
            assert second == "fresh"
    finally:
        release.set()


async def test_reset_button_unblocks_a_stuck_operation(hass):
    """Reset TV connection frees a stuck holder at once, without a reload."""

    release = threading.Event()
    client = SamsungFrameClient(hass, "frame.local")
    entry = MockConfigEntry(domain=DOMAIN, data={"host": "frame.local"}, title="Living Room Frame")
    entry.add_to_hass(hass)
    entry.runtime_data = SamsungFrameRuntimeData(client=client, frame=None)
    add = MagicMock()
    await button.async_setup_entry(hass, entry, add)
    entities = [e for call in add.call_args_list for e in call.args[0]]
    reset = next(e for e in entities if e.unique_id == f"{entry.entry_id}_reset_tv_connection")
    assert reset.translation_key == "reset_tv_connection"
    assert reset.entity_category == "diagnostic"

    def stuck():
        release.wait(timeout=10)

    try:
        # Long timeout and drain: only the reset can end this quickly.
        stuck_op = asyncio.create_task(_art_call(client, stuck, timeout=60))
        await asyncio.sleep(0.1)
        assert client._art_lock.locked()
        waiting = asyncio.create_task(_art_call(client, lambda: "after"))
        await asyncio.sleep(0.05)
        assert not waiting.done()

        await asyncio.wait_for(reset.async_press(), timeout=5)

        assert await asyncio.wait_for(stuck_op, timeout=5) is None
        assert await asyncio.wait_for(waiting, timeout=5) == "after"
        assert not client._art_lock.locked()
    finally:
        release.set()


async def test_force_release_skips_the_old_holders_release(hass):
    """A holder freed by recovery cannot later free the next holder's lock."""
    client = SamsungFrameClient(hass, "frame.local")
    lock = client._art_lock
    entered = asyncio.Event()
    leave = asyncio.Event()

    async def old_holder():
        async with lock:
            entered.set()
            await leave.wait()

    old = asyncio.create_task(old_holder())
    await entered.wait()
    assert lock.force_release() is True
    await lock.acquire()  # the next holder
    leave.set()
    await old  # its release is skipped
    assert lock.locked()
    lock.release()
    assert not lock.locked()


async def test_select_refuses_tv_io_after_unload(hass, monkeypatch):
    client = SamsungFrameClient(hass, "frame.local")
    art = MagicMock()
    art.available.return_value = [{"content_id": "MY_1"}]
    open_art = MagicMock(return_value=art)
    monkeypatch.setattr(client, "_make_tv", MagicMock())
    monkeypatch.setattr(client, "_make_art", open_art)
    await client.async_reset_connection(close=True)

    with pytest.raises(api_module.TvOperationAborted):
        await client.async_select_content("MY_1")
    open_art.assert_not_called()


@pytest.fixture
def blocked_select(hass, monkeypatch):
    """A fake TV whose select waits for the tracked socket to close."""
    client = SamsungFrameClient(hass, "frame.local")
    started = asyncio.Event()
    closed = asyncio.Event()
    left, right = socket.socketpair()

    class Art:
        connection = _BlockingConnection(left)

        def available(self):
            return [{"content_id": "MY_1"}]

        def select_image(self, *_args, **_kwargs):
            hass.loop.call_soon_threadsafe(started.set)
            try:
                self.connection.sock.recv(1)
                raise ConnectionError("TV connection closed")
            finally:
                hass.loop.call_soon_threadsafe(closed.set)

        def close(self):
            self.connection.close()

    art = Art()
    monkeypatch.setattr(client, "_make_tv", lambda **_: SimpleNamespace(
        art=lambda: art, close=lambda: None
    ))
    with left, right:
        yield client, started, closed, right


async def test_select_times_out_and_closes_its_socket(blocked_select, monkeypatch):
    client, started, closed, peer = blocked_select
    wait_worker = client._wait_worker

    async def shorter_wait(worker, giveup, timeout):
        if timeout == 30:
            await asyncio.wait_for(started.wait(), timeout=5)
            timeout = 0.01
        return await wait_worker(worker, giveup, timeout)

    monkeypatch.setattr(client, "_wait_worker", shorter_wait)
    select = asyncio.create_task(client.async_select_content("MY_1"))
    try:
        done, _ = await asyncio.wait({select}, timeout=6)
        assert select in done, "hung select did not reach its 30-second deadline"
        with pytest.raises(TimeoutError, match="select timed out after 30 s"):
            select.result()
        await asyncio.wait_for(closed.wait(), timeout=5)
        assert not client._art_lock.locked()
    finally:
        peer.close()
        await asyncio.gather(select, return_exceptions=True)


async def test_reset_aborts_a_hung_select_and_closes_its_socket(blocked_select):
    client, started, closed, peer = blocked_select
    select = asyncio.create_task(client.async_select_content("MY_1"))
    try:
        await asyncio.wait_for(started.wait(), timeout=5)
        assert await client.async_reset_connection()
        done, _ = await asyncio.wait({select}, timeout=2)
        assert select in done, "reset did not stop the hung select"
        with pytest.raises((api_module.TvOperationAborted, ConnectionError)):
            select.result()
        await asyncio.wait_for(closed.wait(), timeout=5)
        assert not client._art_lock.locked()
    finally:
        peer.close()
        await asyncio.gather(select, return_exceptions=True)


@pytest.mark.parametrize(("entity_type", "method", "value", "sdk_method", "state"), [
    (number.SamsungFrameBrightness, "async_set_native_value", (6,), "set_brightness", "native_value"),
    (number.SamsungFrameColorTemperature, "async_set_native_value", (0,), "set_color_temperature", "native_value"),
    (number.SamsungFrameMotionSensitivity, "async_set_native_value", (3,), "set_motion_sensitivity", "native_value"),
    (select.SamsungFrameMotionTimerSelect, "async_select_option", ("15",), "set_motion_timer", "current_option"),
    (switch.SamsungFrameBrightnessSensorSwitch, "async_turn_on", (), "set_brightness_sensor_setting", "is_on"),
    (switch.SamsungFrameBrightnessSensorSwitch, "async_turn_off", (), "set_brightness_sensor_setting", "is_on"),
])
async def test_art_setting_refuses_failed_write_and_keeps_state(
    hass, monkeypatch, entity_type, method, value, sdk_method, state
):
    entry = MockConfigEntry(domain=DOMAIN, data={"host": "frame.local"})
    client = SamsungFrameClient(hass, "frame.local")
    art = SimpleNamespace(**{sdk_method: MagicMock(side_effect=TimeoutError("TV timed out"))})
    monkeypatch.setattr(client, "_make_tv", MagicMock())
    monkeypatch.setattr(client, "_make_art", MagicMock(return_value=art))
    monkeypatch.setattr(client, "_close_art_connection", MagicMock())
    entity = entity_type(entry, client)
    write_state = MagicMock()
    monkeypatch.setattr(entity, "async_write_ha_state", write_state)

    with pytest.raises(HomeAssistantError, match="TV"):
        await getattr(entity, method)(*value)
    assert getattr(entity, state) is None
    write_state.assert_not_called()

    getattr(art, sdk_method).side_effect = None
    getattr(art, sdk_method).return_value = {"event": "ok"}
    await getattr(entity, method)(*value)
    assert getattr(entity, state) == (value[0] if value else method == "async_turn_on")
    write_state.assert_called_once()


async def test_unload_with_a_stuck_worker_finishes_in_bounded_time(hass):

    release = threading.Event()
    client = SamsungFrameClient(hass, "frame.local")
    entry = MockConfigEntry(domain=DOMAIN, data={"host": "frame.local"})
    entry.add_to_hass(hass)
    entry.runtime_data = SamsungFrameRuntimeData(client=client, frame=None)

    def stuck():
        release.wait(timeout=10)

    try:
        stuck_op = asyncio.create_task(_art_call(client, stuck, timeout=60))
        await asyncio.sleep(0.1)
        with patch.object(
            hass.config_entries, "async_unload_platforms", AsyncMock(return_value=True)
        ):
            started = asyncio.get_running_loop().time()
            assert await asyncio.wait_for(async_unload_entry(hass, entry), timeout=5)
            assert asyncio.get_running_loop().time() - started < 3
        assert await asyncio.wait_for(stuck_op, timeout=5) is None
        # The unloaded client refuses new TV work instead of queueing it.
        assert await _art_call(client, lambda: "x") is None
    finally:
        release.set()


# -- review fixes --------------------------------------------------------------


def _jpeg_bytes() -> bytes:
    import io

    from PIL import Image

    buffer = io.BytesIO()
    Image.new("RGB", (64, 36), "navy").save(buffer, "JPEG")
    return buffer.getvalue()


async def test_reset_during_an_upload_stops_the_old_holder(hass):
    """Reset frees the lock; the upload holding it must start no more TV I/O.

    The upload holds the Art lock across several workers and swallows the
    priming error. Before the fix it went on to ``_upload_once`` (a worker the
    reset never saw) while the new holder's status read ran beside it.
    """
    state = {
        "active": 0,
        "max_active": 0,
        "events": [],
        "pairs": [],
        "prime_blocked": threading.Event(),
        "upload_release": threading.Event(),
        "block_prime": True,
    }
    guard = threading.Lock()

    def enter(name):
        with guard:
            state["active"] += 1
            state["max_active"] = max(state["max_active"], state["active"])
            state["events"].append(name)

    def leave():
        with guard:
            state["active"] -= 1

    class FakeArt:
        def __init__(self):
            ours, theirs = socket.socketpair()
            state["pairs"].append((ours, theirs))
            self.connection = _BlockingConnection(ours)

        def supported(self):
            return True

        def get_artmode(self):
            enter("get_artmode")
            try:
                if state["block_prime"]:
                    state["block_prime"] = False
                    state["prime_blocked"].set()
                    self.connection.sock.recv(1)  # until the reset shuts it
                    return None
                return "on"
            finally:
                leave()

        def upload(self, *_args, **_kwargs):
            enter("upload-start")
            try:
                state["upload_release"].wait(3)
                return "MY-1"
            finally:
                leave()

        def close(self):
            self.connection.close()

    class FakeTV:
        token = None

        def __init__(self, *_args, **_kwargs):
            self._art = FakeArt()

        def art(self):
            return self._art

        def close(self):
            return None

    client = SamsungFrameClient(hass, "frame.local")
    try:
        with patch.dict(sys.modules, {"samsungtvws": SimpleNamespace(SamsungTVWS=FakeTV)}):
            upload = asyncio.create_task(client.async_upload_image(_jpeg_bytes()))
            for _ in range(200):
                if state["prime_blocked"].is_set():
                    break
                await asyncio.sleep(0.01)
            assert state["prime_blocked"].is_set()

            await asyncio.wait_for(client.async_reset_connection(), timeout=5)
            status = await asyncio.wait_for(client.async_get_artmode_status(), timeout=5)
            state["upload_release"].set()
            try:
                await asyncio.wait_for(upload, timeout=5)
            except api_module.TvOperationAborted:
                pass

        assert status == "on"
        assert "upload-start" not in state["events"], state["events"]
        assert state["max_active"] == 1
        assert not client._art_lock.locked()
    finally:
        state["upload_release"].set()
        _cleanup(state)


def _websocket_server():
    """A local server that completes the websocket handshake, then stays silent."""
    import base64
    import hashlib

    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen(1)
    seen = {"closed": threading.Event()}

    def serve():
        conn, _ = server.accept()
        data = b""
        while b"\r\n\r\n" not in data:
            data += conn.recv(4096)
        key = next(
            line.split(b":", 1)[1].strip()
            for line in data.split(b"\r\n")
            if line.lower().startswith(b"sec-websocket-key")
        )
        accept = base64.b64encode(
            hashlib.sha1(key + b"258EAFA5-E914-47DA-95CA-C5AB0DC85B11").digest()
        )
        conn.sendall(
            b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\n"
            b"Connection: Upgrade\r\nSec-WebSocket-Accept: " + accept + b"\r\n\r\n"
        )
        # Silent: the client's startup loop waits for ms.channel.connect.
        conn.settimeout(10)
        try:
            if conn.recv(1) == b"":
                seen["closed"].set()
        except OSError:
            seen["closed"].set()
        conn.close()
        server.close()

    threading.Thread(target=serve, daemon=True).start()
    return server.getsockname()[1], seen


async def test_abort_reaches_a_connection_that_is_still_opening(hass, caplog):
    """Abort during samsungtvws open(): the socket is closed, the worker ends.

    ``open()`` runs create_connection and a startup recv loop and assigns
    ``self.connection`` only at the end, so closing ``client.connection``
    reached nothing in that window.
    """
    port, seen = _websocket_server()
    client = SamsungFrameClient(hass, "127.0.0.1")
    ended = threading.Event()

    def opening():
        tv = client._make_tv(port=port, timeout=30)
        try:
            tv.open()
        finally:
            ended.set()

    with patch.object(api_module, "ABORT_DRAIN_SECONDS", 3):
        started = asyncio.get_running_loop().time()
        try:
            await client._async_run_blocking_contained(opening, 0.5, name="opening")
        except TimeoutError:
            pass
        elapsed = asyncio.get_running_loop().time() - started
    assert ended.is_set(), "the worker is still blocked in open()"
    assert elapsed < 2.5
    assert "did not stop" not in caplog.text
    assert seen["closed"].wait(3)


def test_abort_closes_other_sockets_if_one_close_fails():
    from custom_components.frame_curator import io_abort

    broken = MagicMock(spec=socket.socket)
    broken.shutdown.side_effect = OSError("already shut down")
    broken.close.side_effect = OSError("already closed")
    abort = io_abort.IoAbort()
    left, right = socket.socketpair()
    with left, right:
        right.settimeout(1)
        abort.track(broken)
        abort.track(left)

        abort.abort()

        assert right.recv(1) == b""
    broken.shutdown.assert_called_once_with(socket.SHUT_RDWR)
    broken.close.assert_called_once()


def test_sdk_hook_installs_on_the_real_samsungtvws(monkeypatch):
    """Pins the SDK seam: an SDK change that bypasses the hook breaks CI.

    ``SamsungTVArt.open`` must reach ``create_connection`` through the proxy
    installed in ``samsungtvws.connection``, and the new websocket must be
    tracked by the current abort.
    """
    import samsungtvws.connection as sdk_connection
    import websocket as real_websocket
    from samsungtvws.art import SamsungTVArt

    from custom_components.frame_curator import io_abort

    io_abort.hook_sdk_connect()
    assert isinstance(sdk_connection.websocket, io_abort._TrackingWebsocket)
    assert sdk_connection.websocket._module is real_websocket

    class FakeWS:
        sock = None

        def recv(self):
            raise RuntimeError("stop after create_connection")

        def close(self):
            return None

    calls = []
    created = FakeWS()

    def fake_create_connection(url, *args, **kwargs):
        calls.append(url)
        return created

    # Through the proxy's __setattr__: the write lands on the real module.
    monkeypatch.setattr(sdk_connection.websocket, "create_connection", fake_create_connection)
    assert real_websocket.create_connection is fake_create_connection

    abort = io_abort.IoAbort("pin")
    token = io_abort.CURRENT.set(abort)
    try:
        art = SamsungTVArt("127.0.0.1", port=8001, timeout=1, name="pin")
        with pytest.raises(RuntimeError, match="stop after create_connection"):
            art.open()
    finally:
        io_abort.CURRENT.reset(token)
    assert len(calls) == 1 and "com.samsung.art-app" in calls[0]
    assert created in abort._tracked
