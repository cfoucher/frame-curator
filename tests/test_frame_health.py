"""TV incident state from final command outcomes."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.frame_curator.api import SamsungFrameClient
from custom_components.frame_curator.const import DOMAIN
from custom_components.frame_curator.health import FrameHealth
from custom_components.frame_curator.media_player import ensure_art_coordinator
from custom_components.frame_curator.runtime import SamsungFrameRuntimeData

_START = datetime(2026, 1, 1, tzinfo=UTC)


class Clock:
    seconds = 0

    def monotonic(self):
        return self.seconds

    def utcnow(self):
        return _START + timedelta(seconds=self.seconds)


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def health(clock):
    return FrameHealth(monotonic=clock.monotonic, utcnow=clock.utcnow)


def test_retry_and_breaker(health, clock):
    other = FrameHealth(monotonic=clock.monotonic, utcnow=clock.utcnow)
    health.upload("failed")
    health.upload("timeout")
    assert health.snapshot()["causes"] == []
    health.upload("failed")
    assert health.snapshot()["causes"] == ["upload"]
    assert other.snapshot()["causes"] == []
    health.upload("success")
    assert health.snapshot()["causes"] == []

    retry = datetime(2026, 1, 1, 1, 15, tzinfo=timezone(timedelta(hours=1)))
    health.upload("paused", retry)
    assert health.snapshot() == {
        "causes": ["upload"],
        "incident_since": "2026-01-01T00:00:00+00:00",
        "retry_at": "2026-01-01T00:15:00+00:00",
    }
    clock.seconds = 900
    assert health.snapshot()["retry_at"] is None
    assert health.snapshot()["causes"] == ["upload"]
    health.upload("success")
    assert health.snapshot() == {"causes": [], "incident_since": None, "retry_at": None}


def _awake_for(health, clock, seconds):
    end = clock.seconds + seconds
    while clock.seconds < end:
        clock.seconds = min(clock.seconds + 30, end)
        health.power(True)


def test_channel_recovery(health, clock):
    health.power(True)
    health.command("art", False)
    health.command("remote", False)
    _awake_for(health, clock, 899)
    health.command("art", False)
    assert health.snapshot()["causes"] == []
    _awake_for(health, clock, 1)
    health.command("art", False)
    assert health.snapshot()["causes"] == ["art_connection"]
    health.command("remote", False)
    assert health.snapshot()["causes"] == ["art_connection", "remote_connection"]
    health.command("art", True)
    assert health.snapshot()["causes"] == ["remote_connection"]
    health.command("remote", True)
    assert health.snapshot()["causes"] == []


def test_rotation_outcomes(health):
    health.rotation(False)
    health.rotation(True)
    health.rotation(False)
    assert health.snapshot()["causes"] == []
    health.rotation(False)
    assert health.snapshot()["causes"] == ["rotation"]
    health.rotation(True)
    assert health.snapshot()["causes"] == []


def test_snapshot_restore_and_subscribe(health, clock):
    observations = []
    unsubscribe = health.subscribe(lambda: observations.append(health.snapshot()))
    health.upload("failed")
    health.rotation(False)
    health.rotation(False)
    clock.seconds = 5
    health.upload("storage_full")
    assert len(observations) == 2
    assert observations[-1] == {
        "causes": ["rotation", "storage"],
        "incident_since": "2026-01-01T00:00:00+00:00",
        "retry_at": None,
    }

    saved = json.loads(json.dumps(health.snapshot()))
    saved["causes"].append("private data")
    health.restore(saved)
    assert len(observations) == 2
    assert health.snapshot() == observations[-1]
    health.upload("success")
    assert health.snapshot()["causes"] == ["rotation"]
    assert health.snapshot()["incident_since"] == "2026-01-01T00:00:00+00:00"
    unsubscribe()
    unsubscribe()
    health.rotation(True)
    assert health.snapshot()["incident_since"] is None
    assert len(observations) == 3


def test_restore_preserves_the_incident_without_reinstating_the_breaker(health, clock):
    health.upload("paused", _START + timedelta(seconds=900))
    restored = FrameHealth(monotonic=clock.monotonic, utcnow=clock.utcnow)
    restored.restore(health.snapshot())
    assert restored.snapshot() == {
        "causes": ["upload"],
        "incident_since": "2026-01-01T00:00:00+00:00",
        "retry_at": None,
    }


def test_each_unsubscribe_removes_only_its_own_subscription(health):
    listener = Mock()
    unsubscribe_first = health.subscribe(listener)
    unsubscribe_second = health.subscribe(listener)
    unsubscribe_first()
    unsubscribe_first()
    health.upload("paused")
    listener.assert_called_once()
    unsubscribe_second()
    health.upload("success")
    listener.assert_called_once()


@pytest.fixture
def command_tv(hass, health, monkeypatch):
    art = SimpleNamespace(
        get_brightness=Mock(return_value=3),
        available=Mock(return_value=[{"content_id": "MY_A"}]),
        select_image=Mock(),
        get_artmode=Mock(return_value="on"),
        set_artmode=Mock(),
        get_current=Mock(return_value={"content_id": "MY_A"}),
    )
    tv = SimpleNamespace(
        send_key=Mock(),
        art=lambda: art,
        rest_device_info=Mock(return_value={"device": {"PowerState": "on"}}),
    )
    client = SamsungFrameClient(hass, "frame.local")
    client.health = health
    monkeypatch.setattr(client, "_make_tv", lambda **_: tv)
    monkeypatch.setattr(client, "async_track_art", AsyncMock())
    return client, tv, art


@pytest.mark.parametrize("operation", ["setting", "selection", "mode"])
async def test_command_channels(command_tv, clock, operation, monkeypatch):
    client, tv, art = command_tv
    health = client.health
    error = ConnectionError("socket closed")
    tv.send_key.side_effect = error
    monkeypatch.setattr("time.sleep", lambda _: None)
    failures = {
        "setting": [art.get_brightness],
        "selection": [art.select_image],
        "mode": [art.get_artmode, art.set_artmode, art.select_image],
    }[operation]
    for method in failures:
        method.side_effect = error

    async def art_command():
        if operation == "setting":
            await client.async_get_brightness()
        elif operation == "selection":
            try:
                await client.async_select_content("MY_A")
            except ConnectionError:
                pass
        else:
            await client.async_set_artmode(False)

    async def remote_failure():
        with pytest.raises(ConnectionError):
            await client.async_send_key("KEY_HOME")

    assert await client.async_tv_awake()
    await art_command()
    await remote_failure()
    _awake_for(health, clock, 899)
    await art_command()
    assert health.snapshot()["causes"] == []
    _awake_for(health, clock, 1)
    await art_command()
    assert health.snapshot()["causes"] == ["art_connection"]
    await remote_failure()
    assert health.snapshot()["causes"] == ["art_connection", "remote_connection"]

    assert await client.async_tv_awake()
    assert health.snapshot()["causes"] == ["art_connection", "remote_connection"]
    tv.send_key.side_effect = None
    await client.async_send_key("KEY_HOME")
    assert health.snapshot()["causes"] == ["art_connection"]
    for method in failures:
        method.side_effect = None
    if operation == "mode":
        art.get_artmode.side_effect = ["on", "off"]
    await art_command()
    assert health.snapshot()["causes"] == []
    assert tv.rest_device_info.call_count == 2
    assert tv.send_key.call_count == 3
    assert {
        "setting": (art.get_brightness.call_count,),
        "selection": (art.available.call_count, art.select_image.call_count),
        "mode": (art.get_artmode.call_count, art.set_artmode.call_count),
    }[operation] == {"setting": (4,), "selection": (4, 4), "mode": (14, 4)}[operation]


async def test_mode_fallback_success_confirms_art_transport(command_tv, clock, monkeypatch):
    client, _, art = command_tv
    error = ConnectionError("socket closed")
    art.set_artmode.side_effect = error
    art.get_artmode.side_effect = error
    art.get_brightness.side_effect = error
    monkeypatch.setattr("time.sleep", lambda _: None)

    assert await client.async_tv_awake()
    assert await client.async_get_brightness() is None
    _awake_for(client.health, clock, 900)
    assert await client.async_get_brightness() is None
    assert client.health.snapshot()["causes"] == ["art_connection"]

    await client.async_set_artmode(True)
    assert client.health.snapshot()["causes"] == []
    assert art.set_artmode.call_count == 1
    assert art.get_artmode.call_count == 4
    assert art.select_image.call_count == 2


@pytest.mark.parametrize("gap", ["missing", "stale", "failed", "expired", "standby"])
async def test_unknown_power_pauses_clock(hass, command_tv, clock, gap):
    client, tv, _ = command_tv
    client._tv_ready = True
    entry = MockConfigEntry(domain=DOMAIN, data={"host": "frame.local"})
    entry.add_to_hass(hass)
    entry.runtime_data = SamsungFrameRuntimeData(client=client)
    fresh = {"status": "on", "content_id": "MY_A"}
    client.async_get_state = AsyncMock(return_value=fresh)
    coordinator = ensure_art_coordinator(hass, entry)
    tv.send_key.side_effect = ConnectionError("socket closed")

    async def remote_failure():
        with pytest.raises(ConnectionError):
            await client.async_send_key("KEY_HOME")

    await coordinator.async_refresh()
    await remote_failure()
    expected_rest_calls = 0
    expected_polls = 1
    if gap in ("missing", "standby"):
        tv.rest_device_info.return_value = {"device": {"id": "frame"}}
        if gap == "standby":
            tv.rest_device_info.return_value["device"]["PowerState"] = "standby"
        assert await client.async_tv_awake() is (gap == "missing")
        expected_rest_calls += 1
    elif gap in ("stale", "failed"):
        if gap == "stale":
            client.async_get_state.return_value = {**fresh, "fresh": False}
        else:
            client.async_get_state.side_effect = ConnectionError("poll missed")
        await coordinator.async_refresh()
        expected_polls += 1

    clock.seconds = 900
    await remote_failure()
    assert client.health.snapshot()["causes"] == []
    client.async_get_state.side_effect = None
    client.async_get_state.return_value = fresh
    await coordinator.async_refresh()
    await remote_failure()
    assert client.health.snapshot()["causes"] == []

    # Only the first evidence interval contributes when allowed to expire.
    remaining = 870 if gap == "expired" else 900
    _awake_for(client.health, clock, remaining - 1)
    await remote_failure()
    assert client.health.snapshot()["causes"] == []
    _awake_for(client.health, clock, 1)
    await remote_failure()
    assert client.health.snapshot()["causes"] == ["remote_connection"]
    assert tv.rest_device_info.call_count == expected_rest_calls
    assert client.async_get_state.await_count == expected_polls + 1
