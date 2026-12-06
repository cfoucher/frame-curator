"""Tests for the REST wake gate that precedes the first websocket.

A Frame that is still booting accepts TCP but stalls the authenticated
handshake and then asks for approval. The client must wait until the TV's
REST endpoint reports PowerState "on" twice before opening any websocket.
"""

import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from custom_components.frame_curator.api import (
    DeviceUnavailableError,
    SamsungFrameClient,
)


@pytest.fixture
def client(hass):
    """conftest.py has no client fixture; build it like test_connection_lifecycle.py."""
    return SamsungFrameClient(hass, "frame.local", token="SAVED", port=8002)


async def test_wait_requires_two_ready_probes(client, monkeypatch):
    monkeypatch.setattr(
        "custom_components.frame_curator.api.WAKE_SETTLE_SECONDS", 0
    )
    monkeypatch.setattr(
        "custom_components.frame_curator.api.WAKE_POLL_SECONDS", 0
    )
    sequence = [True, False, True, True]

    async def fake_ready(port):
        return sequence.pop(0)

    monkeypatch.setattr(client, "_async_rest_ready", fake_ready)
    await client._async_wait_for_awake_tv(8002)
    assert sequence == []


async def test_wait_raises_after_deadline(client, monkeypatch):
    monkeypatch.setattr(client, "_async_rest_ready", AsyncMock(return_value=False))
    monkeypatch.setattr("custom_components.frame_curator.api.WAKE_WAIT_SECONDS", 0)
    with pytest.raises(DeviceUnavailableError):
        await client._async_wait_for_awake_tv(8002)


async def test_connect_and_pair_awaits_the_wake_gate(hass, monkeypatch):
    """The connect path runs the wake gate before its first websocket."""
    gate = AsyncMock()
    monkeypatch.setattr(SamsungFrameClient, "_async_wait_for_awake_tv", gate)

    class FakeArt:
        token = "SAVED"

        def open(self):
            return object()

        def close(self):
            return None

    class FakeTV:
        token = "SAVED"

        def __init__(self, *_args, **_kwargs):
            self._art = FakeArt()

        def open(self):
            return object()

        def art(self):
            return self._art

        def rest_device_info(self):
            return {"device": {"duid": "uuid:frame"}}

        def close(self):
            return None

    client = SamsungFrameClient(hass, "frame.local", token="SAVED", port=8002)

    with patch.dict(sys.modules, {"samsungtvws": SimpleNamespace(SamsungTVWS=FakeTV)}):
        await client.async_connect_and_pair()

    gate.assert_awaited_once_with(8002)
    assert client.is_connected is True
