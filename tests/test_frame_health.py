"""TV fault streaks from final command outcomes."""

from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from samsungtvws.async_rest import SamsungTVAsyncRest
from samsungtvws.exceptions import ConnectionFailure, ResponseError
from websocket import WebSocketTimeoutException

from custom_components.frame_curator import TV_RECONNECT_DELAYS, _async_tv_connect_loop, api
from custom_components.frame_curator.api import (
    AuthenticationRejectedError,
    DeviceUnavailableError,
    SamsungFrameClient,
    TvOperationAborted,
)
from custom_components.frame_curator.const import DOMAIN
from custom_components.frame_curator.health import FrameHealth
from custom_components.frame_curator.media_player import ensure_art_coordinator
from custom_components.frame_curator.runtime import SamsungFrameRuntimeData
from tests.ha_helpers import MockConfigEntry


class Clock:
    seconds = 0

    def monotonic(self):
        return self.seconds


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def health(clock):
    return FrameHealth(monotonic=clock.monotonic)


def _outcomes(health):
    seen = []
    health.on_outcome = lambda *outcome: seen.append(outcome)
    return seen


def test_upload_outcomes_and_breaker(health, clock):
    other = FrameHealth(monotonic=clock.monotonic)
    seen = _outcomes(health)
    health.upload("failed")
    health.upload("timeout")  # The TV's breaker counts timeouts.
    assert health.causes == set()
    health.upload("failed")
    assert health.causes == {"upload"}
    assert other.causes == set()
    health.upload("success")
    assert health.causes == set()
    health.upload("timeout")
    health.upload("paused")
    health.upload("timeout")
    assert health.causes == {"upload"}
    health.upload("success")
    assert seen == [
        ("upload", False, False),
        ("upload", False, False),
        ("upload", False, True),
        ("upload", True, False),
        ("upload", False, False),
        ("upload", False, True),
        ("upload", False, True),
        ("upload", True, False),
    ]


def test_a_pause_from_timeouts_that_were_not_recorded_is_one_failure(health):
    """The breaker also counts timeouts of a TV that was not known to be on."""
    health.upload("paused")
    assert health.causes == set()
    health.upload("paused")
    assert health.causes == {"upload"}


def test_remote_failures_far_apart_do_not_count_together(health, clock):
    health.power(True)
    health.command("remote", False)  # one key in the morning
    _awake_for(health, clock, 8 * 3600)
    health.command("remote", False)  # one in the evening
    assert health.causes == set()
    _awake_for(health, clock, 900)
    health.command("remote", False)
    assert health.causes == {"remote_connection"}


def test_a_broken_outcome_callback_does_not_reach_the_tv_command(health, caplog):
    health.on_outcome = Mock(side_effect=RuntimeError("no"))
    health.rotation(False)
    health.rotation(False)
    assert health.causes == {"rotation"}
    assert "Could not record a TV outcome" in caplog.text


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
    assert health.causes == set()
    _awake_for(health, clock, 1)
    health.command("art", False)
    assert health.causes == {"art_connection"}
    health.command("remote", False)
    assert health.causes == {"art_connection", "remote_connection"}
    health.command("art", True)
    assert health.causes == {"remote_connection"}
    health.command("remote", True)
    assert health.causes == set()


def test_rotation_outcomes(health):
    health.rotation(False)
    health.rotation(True)
    health.rotation(False)
    assert health.causes == set()
    health.rotation(False)
    assert health.causes == {"rotation"}
    health.rotation(True)
    assert health.causes == set()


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

    async def info(_rest):
        return tv.rest_device_info()

    monkeypatch.setattr(SamsungTVAsyncRest, "rest_device_info", info)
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
    assert health.causes == set()
    _awake_for(health, clock, 1)
    await art_command()
    assert health.causes == {"art_connection"}
    await remote_failure()
    assert health.causes == {"art_connection", "remote_connection"}

    assert await client.async_tv_awake()
    assert health.causes == {"art_connection", "remote_connection"}
    tv.send_key.side_effect = None
    await client.async_send_key("KEY_HOME")
    assert health.causes == {"art_connection"}
    for method in failures:
        method.side_effect = None
    if operation == "mode":
        art.get_artmode.side_effect = ["on", "off"]
    await art_command()
    assert health.causes == set()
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
    assert client.health.causes == {"art_connection"}

    await client.async_set_artmode(True)
    assert client.health.causes == set()
    assert art.set_artmode.call_count == 1
    assert art.get_artmode.call_count == 4
    assert art.select_image.call_count == 2


@pytest.mark.parametrize("gap", ["missing", "failed", "expired", "standby"])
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
    elif gap == "failed":
        client.async_get_state.side_effect = ConnectionError("poll missed")
        await coordinator.async_refresh()
        expected_polls += 1

    clock.seconds = 900
    await remote_failure()
    assert client.health.causes == set()
    client.async_get_state.side_effect = None
    client.async_get_state.return_value = fresh
    await coordinator.async_refresh()
    await remote_failure()
    assert client.health.causes == set()

    # Only the first evidence interval contributes when allowed to expire.
    remaining = 870 if gap == "expired" else 900
    _awake_for(client.health, clock, remaining - 1)
    await remote_failure()
    assert client.health.causes == set()
    _awake_for(client.health, clock, 1)
    await remote_failure()
    assert client.health.causes == {"remote_connection"}
    assert tv.rest_device_info.call_count == expected_rest_calls
    assert client.async_get_state.await_count == expected_polls + 1


@pytest.fixture
def polled_tv(hass, command_tv, clock):
    """A connected TV driven through the real Art Mode poll and client."""
    client, tv, art = command_tv
    client._tv_ready = True
    entry = MockConfigEntry(domain=DOMAIN, data={"host": "frame.local"})
    entry.add_to_hass(hass)
    entry.runtime_data = SamsungFrameRuntimeData(client=client)
    coordinator = ensure_art_coordinator(hass, entry)

    async def poll(times=1):
        for _ in range(times):
            clock.seconds += 30
            await coordinator.async_refresh()
            await hass.async_block_till_done(wait_background_tasks=True)

    return client, tv, art, poll


def _art_channel_down(art):
    art.get_artmode.side_effect = art.get_current.side_effect = ConnectionError("Art channel down")


def _art_channel_up(art):
    art.get_artmode.side_effect = art.get_current.side_effect = None


@pytest.mark.parametrize(
    ("error", "cause"),
    [
        pytest.param(TimeoutError, None, id="timeout"),
        pytest.param(WebSocketTimeoutException, None, id="websocket-timeout"),
        pytest.param(ConnectionFailure, WebSocketTimeoutException, id="wrapped-websocket-timeout"),
    ],
)
async def test_art_status_timeout_does_not_ask_for_current_art(command_tv, error, cause):
    client, _, art = command_tv
    status_error = error("Art status did not answer")
    if cause is not None:
        status_error.__cause__ = cause("Websocket did not answer")
    art.get_artmode.side_effect = status_error
    art.get_current.side_effect = error("Current art did not answer")

    with pytest.raises(DeviceUnavailableError) as raised:
        await client.async_get_state()

    assert isinstance(raised.value.__cause__, error)
    art.get_current.assert_not_called()


async def test_art_status_error_reply_still_asks_for_current_art(command_tv):
    client, _, art = command_tv
    art.get_artmode.side_effect = ResponseError("Art status error reply")

    assert await client.async_get_state() == {"status": None, "content_id": "MY_A"}
    art.get_current.assert_called_once_with()


async def test_poll_power_question_returns_evidence_without_updating_health(command_tv):
    client, _, _ = command_tv

    assert await client._async_poll_power() is True
    assert not client.health.awake


async def test_full_art_outage_is_reported_through_the_real_poll(polled_tv):
    """No command and no earlier REST evidence: the failing poll alone must report it.

    The fake clock makes the threshold exact. In production the fault opens
    after at least 15 minutes, because each poll gives at most 30 seconds.
    """
    client, tv, art, poll = polled_tv
    await poll()
    _art_channel_down(art)

    await poll()  # One missed poll is routine: no extra request.
    tv.rest_device_info.assert_not_called()

    await poll()  # The first confirmed failure starts the timer.
    await poll(29)
    assert client.health.causes == set()
    await poll()
    assert client.health.causes == {"art_connection"}

    _art_channel_up(art)
    await poll()
    assert client.health.causes == set()
    tv.send_key.assert_not_called()


@pytest.mark.parametrize(
    "rest",
    [{"device": {"PowerState": "standby"}}, {"device": {"id": "frame"}}, ConnectionError("unreachable")],
    ids=["standby", "unknown-power", "unreachable"],
)
async def test_failing_polls_do_not_count_unless_rest_confirms_the_tv_is_awake(polled_tv, rest):
    client, tv, art, poll = polled_tv
    await poll()
    _art_channel_down(art)
    if isinstance(rest, Exception):
        tv.rest_device_info.side_effect = rest
    else:
        tv.rest_device_info.return_value = rest
    await poll(70)
    assert client.health.causes == set()


async def test_single_missed_polls_are_routine(polled_tv):
    client, tv, art, poll = polled_tv
    await poll()
    for _ in range(40):
        _art_channel_down(art)
        await poll()
        _art_channel_up(art)
        await poll()
    assert client.health.causes == set()
    tv.rest_device_info.assert_not_called()


async def test_a_successful_poll_resets_the_art_failure_streak(polled_tv):
    client, _, art, poll = polled_tv
    art.get_brightness.side_effect = ConnectionError("socket closed")
    await poll()
    await client.async_get_brightness()
    await poll(31)
    await client.async_get_brightness()
    assert client.health.causes == set()


async def test_a_reset_that_stops_the_poll_is_not_a_tv_failure(polled_tv):
    _, tv, art, poll = polled_tv
    art.get_artmode.side_effect = art.get_current.side_effect = TvOperationAborted("connection reset")
    await poll(2)
    tv.rest_device_info.assert_not_called()


def _reply_error(art):
    art.get_artmode.side_effect = art.get_current.side_effect = ResponseError("request failed with error number -1")


def _reply_error_and_silence(art):
    art.get_artmode.side_effect = ResponseError("request failed with error number -1")
    art.get_current.side_effect = ConnectionError("no answer")


def _reply_empty(art):
    art.get_artmode.return_value = None
    art.get_current.return_value = {}


_REPLIES = pytest.mark.parametrize(
    "answer", [_reply_error, _reply_error_and_silence, _reply_empty], ids=["error", "partial-error", "empty"]
)


@_REPLIES
async def test_a_tv_that_answers_is_not_a_connection_outage(polled_tv, answer):
    client, tv, art, poll = polled_tv
    await poll()
    answer(art)
    await poll(32)  # At least 15 awake minutes.
    assert client.health.causes == set()
    tv.rest_device_info.assert_not_called()


@_REPLIES
async def test_an_answer_from_the_tv_clears_the_connection_fault(polled_tv, answer):
    client, _, art, poll = polled_tv
    await poll()
    _art_channel_down(art)
    await poll(32)
    assert client.health.causes == {"art_connection"}

    _art_channel_up(art)
    answer(art)
    await poll()
    assert client.health.causes == set()


@pytest.fixture
def starting_tv(hass, command_tv, clock, monkeypatch):
    """A TV that is not connected yet: the real connect loop beside the real poll."""
    client, tv, art = command_tv
    client._token = "SAVED"
    client._port = 8002
    tv.open = Mock()
    tv.rest_device_info.return_value = {"device": {"duid": "uuid:frame", "PowerState": "on"}}
    art.open = Mock()
    monkeypatch.setattr(api, "WAKE_SETTLE_SECONDS", 0)
    monkeypatch.setattr(api, "WAKE_POLL_SECONDS", 0)
    entry = MockConfigEntry(domain=DOMAIN, data={"host": "frame.local", "token": "SAVED"})
    entry.add_to_hass(hass)
    entry.runtime_data = SamsungFrameRuntimeData(client=client)
    coordinator = ensure_art_coordinator(hass, entry)

    async def connect(until):
        """Run the loop to success or ``until``; return when the fault first showed."""
        next_poll = clock.seconds + 31
        attempts = 0
        faulted_at = None

        def done():
            nonlocal faulted_at
            if faulted_at is None and client.health.causes:
                faulted_at = clock.seconds
            return faulted_at is not None or clock.seconds >= until

        class SimulationComplete(asyncio.CancelledError):
            """Model the normal connection task cancellation when the probe ends."""

        class Backoff:
            """Replace each retry delay with simulated time, polls included."""

            async def wait(self):
                nonlocal attempts, next_poll
                if done():
                    raise SimulationComplete
                end = clock.seconds + TV_RECONNECT_DELAYS[min(attempts, len(TV_RECONNECT_DELAYS) - 1)]
                attempts += 1
                while next_poll <= end:
                    clock.seconds = next_poll
                    await coordinator.async_refresh()
                    await hass.async_block_till_done(wait_background_tasks=True)
                    next_poll += 31
                clock.seconds = end
                if done():
                    raise SimulationComplete
                raise TimeoutError

            def clear(self):
                pass

        try:
            await _async_tv_connect_loop(
                hass, entry, client, {"active": False}, AuthenticationRejectedError, Backoff()
            )
        except SimulationComplete:
            pass
        return faulted_at

    return client, tv, art, coordinator, connect


@pytest.mark.parametrize("failure", ["socket", "channel-timeout", "hang"])
async def test_art_outage_present_at_startup_is_reported(starting_tv, monkeypatch, failure):
    client, tv, art, coordinator, connect = starting_tv
    if failure == "hang":
        monkeypatch.setattr(api, "CONNECTION_ATTEMPT_TIMEOUT_SECONDS", 0.02)

        def stalled_open():
            time.sleep(0.05)
            raise ConnectionError("socket shut down by the abort")

        art.open.side_effect = stalled_open
    elif failure == "channel-timeout":
        art.open.side_effect = ConnectionFailure({"event": "ms.channel.timeOut"})
    else:
        art.open.side_effect = ConnectionError("Art channel down")

    faulted_at = await connect(until=3600)

    # At least 15 awake minutes, then the next retry reports it.
    assert faulted_at is not None
    assert 900 <= faulted_at <= 900 + 2 * (TV_RECONNECT_DELAYS[-1] + 30)
    assert client.health.causes == {"art_connection"}
    assert not client.tv_ready
    art.get_artmode.assert_not_called()


@pytest.mark.parametrize("case", ["remote-fails", "art-rejects", "standby", "unknown-power", "unreachable"])
async def test_startup_failures_without_an_awake_art_outage_do_not_alert(starting_tv, monkeypatch, case):
    client, tv, art, _, connect = starting_tv
    art.open.side_effect = ConnectionError("Art channel down")
    if case == "remote-fails":
        tv.open.side_effect = ConnectionError("remote channel down")
    elif case == "art-rejects":
        art.open.side_effect = ResponseError("request failed with error number -1")
    else:
        monkeypatch.setattr(api, "WAKE_WAIT_SECONDS", 0.001)
        if case == "standby":
            tv.rest_device_info.return_value = {"device": {"PowerState": "standby"}}
        elif case == "unknown-power":
            tv.rest_device_info.return_value = {"device": {"duid": "uuid:frame"}}
        else:
            tv.rest_device_info.side_effect = ConnectionError("unreachable")

    assert await connect(until=2400) is None
    assert client.health.causes == set()


async def test_startup_outage_clears_when_the_tv_connects(starting_tv):
    client, _, art, coordinator, connect = starting_tv
    art.open.side_effect = ConnectionError("Art channel down")
    assert await connect(until=3600) is not None

    art.open.side_effect = None
    await client.async_connect_and_pair()
    assert client.tv_ready
    await coordinator.async_refresh()
    assert client.health.causes == set()
